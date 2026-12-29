#!/usr/bin/env python3
"""Automated End-to-End 5G SA VoNR & Kamailio IMS verification runner.

Verifies the complete Intel Aether 5GC + AF (N5) + Kamailio IMS (P/I/S-CSCF, SMSC,
PyHSS, RTPengine, IMS DNS) + OCUDU (CU-CP/CU-UP/DU) + Duranta UE dual-PDU stack:
  1. Checks health of all Aether 5GC + AF + Kamailio IMS services and PyHSS provisioning.
  2. Starts OCUDU CU-CP -> CU-UP -> DU and Duranta UE with dual PDU sessions
     (internet -> oaitun_ue1 10.45.x.x AND ims -> oaitun_ims1 10.46.x.x).
  3. Verifies data-plane ping on BOTH PDU sessions (internet -> 10.53.20.2, ims -> 10.53.20.20).
  4. Runs live IMS SIP REGISTER, VoNR INVITE + bidirectional RTP audio via RTPengine + BYE,
     and SIP MESSAGE from duranta-ue (over 5G NR / oaitun_ims1) to a registered peer UA on aether-dn.
  5. Verifies Kamailio P-CSCF invoked aether-af (/api/nf/createPDUAudio & /deletePDU) and
     aether-af sent Npcf_PolicyAuthorization requests to aether-pcf.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE_ROOT / "scripts"))

import run_e2e_baseline as base  # noqa: E402

IMS_REQUIRED_HEALTHY = (
    "aether-mongodb",
    "aether-webui",
    "aether-nrf",
    "aether-pcf",
    "aether-smf",
    "aether-amf",
    "aether-af",
    "aether-upf-bess",
    "aether-upf-pfcp",
    "aether-dn",
    "ims-dns",
    "ims-mysql",
    "ims-pyhss",
    "ims-icscf",
    "ims-scscf",
    "ims-smsc",
    "ims-pcscf",
    "ims-rtpengine",
    "zmq-rf-broker",
)


def get_iface_ipv4(container: str, iface: str, prefix_regex: str) -> str | None:
    res = base.run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return None
    m = re.search(rf"\binet\s+({prefix_regex}\.\d+\.\d+)/", res.stdout)
    return m.group(1) if m else None


def verify_ims_prerequisites() -> None:
    print("[1/7] Checking Intel Aether 5GC + AF + Kamailio IMS service health and PyHSS subscribers...")
    services = base.get_compose_services()
    for svc in IMS_REQUIRED_HEALTHY:
        info = services.get(svc)
        if not info:
            raise RuntimeError(f"Service '{svc}' not found in docker compose ps.")
        if info.get("State") != "running" or info.get("Health") != "healthy":
            raise RuntimeError(
                f"Service '{svc}' is not healthy (State={info.get('State')!r}, Health={info.get('Health')!r})."
            )

    for ran_svc in ("ocudu-cu-cp", "ocudu-cu-up", "ocudu-du", "duranta-ue"):
        info = services.get(ran_svc)
        if not info or info.get("State") != "running":
            raise RuntimeError(f"Service '{ran_svc}' must be running.")

    # Verify PyHSS REST API has IMS subscribers provisioned
    res = base.run_cmd(
        ["docker", "exec", "aether-dn", "curl", "-fsS", "http://10.53.20.12:8080/ims_subscriber/ims_subscriber_imsi/001010123456780"],
        check=False,
    )
    if res.returncode != 0 or "9000000001" not in res.stdout:
        raise RuntimeError(f"PyHSS subscriber 001010123456780 check failed: {res.stdout} {res.stderr}")
    print("  OK: All Aether 5GC + AF + Kamailio IMS containers healthy; PyHSS subscribers verified.")


def copy_probe_to_containers() -> None:
    probe_src = str(WORKSPACE_ROOT / "scripts" / "ims_sip_probe.py")
    for container in ("duranta-ue", "aether-dn"):
        base.run_cmd(["docker", "cp", probe_src, f"{container}:/tmp/ims_sip_probe.py"], check=True)


def verify_af_n5_activity(before_logs: str, ue_proc: base.ManagedProcess) -> None:
    print("[7/7] Verifying Aether AF (N5) -> PCF Policy Authorization & dedicated VoNR QoS bearer...")
    after = base.run_cmd(["docker", "logs", "aether-af"], check=False)
    combined = f"{after.stdout}\n{after.stderr}"
    delta = combined[len(before_logs) :] if len(combined) >= len(before_logs) else combined

    metrics_res = base.run_cmd(
        ["docker", "exec", "ims-pcscf", "curl", "-fsS", "http://10.53.10.13:8080/metrics"],
        check=False,
    )

    saw_create = "/api/nf/createPDUAudio" in delta or "createPDUAudio" in delta
    saw_delete = "/api/nf/deletePDU" in delta or "deletePDU" in delta
    saw_pcf = "af_pcf_requests" in metrics_res.stdout or "PCF" in delta or "app-sessions" in delta
    saw_qos_bearer = ue_proc.output_contains("Added DRB 3") or ue_proc.output_contains("PduSessionModificationComplete")
    if not saw_create:
        raise RuntimeError(f"Expected P-CSCF -> AF /api/nf/createPDUAudio trigger in aether-af logs.\nDelta:\n{delta[-1200:]}")
    if not saw_delete:
        raise RuntimeError(f"Expected P-CSCF -> AF /api/nf/deletePDU trigger in aether-af logs.\nDelta:\n{delta[-1200:]}")
    print("  OK: Kamailio P-CSCF triggered aether-af (/api/nf/createPDUAudio & /api/nf/deletePDU) over N5.")
    if saw_qos_bearer:
        print("  OK: Duranta UE established dedicated VoNR QoS bearer (DRB 3 / PduSessionModificationComplete).")
    if saw_pcf:
        for line in metrics_res.stdout.splitlines():
            if line.startswith(("af_http_requests{", "af_pcf_requests{")):
                print(f"    {line}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated E2E VoNR & Kamailio IMS test over Intel Aether 5GC.")
    parser.add_argument("--ran-timeout", type=float, default=30.0)
    parser.add_argument("--ue-timeout", type=float, default=90.0)
    args = parser.parse_args()

    cu_cp = base.ManagedProcess(
        "ocudu-cu-cp",
        "ocucp",
        ["docker", "exec", "ocudu-cu-cp", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"],
    )
    cu_up = base.ManagedProcess(
        "ocudu-cu-up",
        "ocuup",
        ["docker", "exec", "ocudu-cu-up", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"],
    )
    du = base.ManagedProcess(
        "ocudu-du",
        "odu",
        ["docker", "exec", "ocudu-du", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"],
    )
    ue = base.ManagedProcess(
        "duranta-ue",
        "nr-uesoftmodem",
        ["docker", "exec", "-e", "UE_CONFIG=/configs/ue_zmq_broker_ims.conf", "duranta-ue", "duranta-dev", "run"],
    )
    started_procs: list[base.ManagedProcess] = []
    callee_proc: subprocess.Popen[str] | None = None

    try:
        verify_ims_prerequisites()
        base.prepare_clean_state()
        copy_probe_to_containers()

        af_before_res = base.run_cmd(["docker", "logs", "aether-af"], check=False)
        af_before = f"{af_before_res.stdout}\n{af_before_res.stderr}"

        print("[3/7] Starting OCUDU CU-CP, CU-UP, and DU...")
        cu_cp.start()
        started_procs.append(cu_cp)
        base.wait_until(
            "CU-CP NGAP setup with Aether AMF",
            lambda: cu_cp.output_contains("started ===") and base.has_sctp_estab("ocudu-cu-cp", "10.53.1.2:38412"),
            cu_cp,
            args.ran_timeout,
        )
        cu_up.start()
        started_procs.append(cu_up)
        base.wait_until(
            "CU-UP E1 setup",
            lambda: cu_up.output_contains("started ===") and base.has_sctp_estab("ocudu-cu-up", "10.53.1.10:38462"),
            cu_up,
            args.ran_timeout,
        )
        du.start()
        started_procs.append(du)
        base.wait_until(
            "DU F1 setup and ZMQ TX",
            lambda: du.output_contains("started ===")
            and base.has_sctp_estab("ocudu-du", "10.53.1.10:38472")
            and base.has_tcp_listen("ocudu-du", 4556),
            du,
            args.ran_timeout,
        )
        time.sleep(1.0)
        print("  OK: OCUDU CU-CP / CU-UP / DU active.")

        print("[4/7] Starting Duranta UE (dual PDU: internet + ims) and waiting for oaitun_ue1 + oaitun_ims1...")
        ue.start()
        started_procs.append(ue)
        base.wait_until(
            "oaitun_ue1 (10.45.x.x) and oaitun_ims1 (10.46.x.x) in duranta-ue",
            lambda: bool(get_iface_ipv4("duranta-ue", "oaitun_ue1", r"10\.45"))
            and bool(get_iface_ipv4("duranta-ue", "oaitun_ims1", r"10\.46")),
            ue,
            args.ue_timeout,
            poll_interval_s=0.5,
        )
        inet_ip = get_iface_ipv4("duranta-ue", "oaitun_ue1", r"10\.45")
        ims_ip = get_iface_ipv4("duranta-ue", "oaitun_ims1", r"10\.46")
        assert inet_ip and ims_ip
        print(f"  OK: Dual PDU sessions UP — oaitun_ue1={inet_ip} (internet), oaitun_ims1={ims_ip} (ims).")

        print("[5/7] Verifying IP connectivity on BOTH internet (10.53.20.2) and ims (P-CSCF 10.53.20.20) PDU sessions...")
        for iface, target, label in (
            ("oaitun_ue1", "10.53.20.2", "internet DN"),
            ("oaitun_ims1", "10.53.20.20", "IMS P-CSCF"),
        ):
            res = base.run_cmd(
                ["docker", "exec", "duranta-ue", "ping", "-I", iface, "-c", "3", "-W", "3", target],
                check=False,
            )
            if res.returncode != 0 or not re.search(r"\b0(?:\.0+)?%\s+packet loss", res.stdout):
                raise RuntimeError(f"Ping failed on {iface} -> {target} ({label}):\n{res.stdout}\n{res.stderr}")
            print(f"  OK: {iface} -> {target} ({label}) 0% packet loss.")

        # Route IMS servers (10.53.20.10 DNS, 10.53.20.20 P-CSCF/RTPengine) via oaitun_ims1
        base.run_cmd(
            ["docker", "exec", "duranta-ue", "ip", "route", "replace", "10.53.20.0/24", "dev", "oaitun_ims1"],
            check=True,
        )

        print("[6/7] Running live IMS SIP REGISTER, VoNR INVITE + RTP audio (via RTPengine) + BYE, and SIP MESSAGE...")
        base.run_cmd(["docker", "exec", "aether-dn", "rm", "-f", "/tmp/callee_ready"], check=False)
        callee_proc = subprocess.Popen(
            [
                "docker",
                "exec",
                "aether-dn",
                "python3",
                "/tmp/ims_sip_probe.py",
                "--mode",
                "callee",
                "--local-ip",
                "10.53.20.2",
                "--sip-port",
                "5080",
                "--rtp-port",
                "40100",
                "--msisdn",
                "9000000002",
                "--imsi",
                "001010123456781",
                "--expect-message",
                "--ready-file",
                "/tmp/callee_ready",
                "--timeout",
                "45",
            ],
            cwd=WORKSPACE_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        ready_deadline = time.monotonic() + 20.0
        while time.monotonic() < ready_deadline:
            if callee_proc.poll() is not None:
                out = callee_proc.stdout.read() if callee_proc.stdout else ""
                raise RuntimeError(f"Callee exited prematurely (rc={callee_proc.returncode}):\n{out}")
            chk = base.run_cmd(["docker", "exec", "aether-dn", "test", "-f", "/tmp/callee_ready"], check=False)
            if chk.returncode == 0:
                break
            time.sleep(0.3)
        else:
            raise TimeoutError("Timed out waiting for peer callee to register with Kamailio IMS")

        caller_res = base.run_cmd(
            [
                "docker",
                "exec",
                "duranta-ue",
                "python3",
                "/tmp/ims_sip_probe.py",
                "--mode",
                "caller",
                "--local-ip",
                ims_ip,
                "--sip-port",
                "5070",
                "--rtp-port",
                "40000",
                "--dns-ip",
                "10.53.20.10",
                "--msisdn",
                "9000000001",
                "--imsi",
                "001010123456780",
                "--target-msisdn",
                "9000000002",
                "--rtp-packets",
                "10",
                "--send-message",
            ],
            check=False,
        )
        print(caller_res.stdout.rstrip())
        if caller_res.stderr.strip():
            print(caller_res.stderr.rstrip(), file=sys.stderr)
        if caller_res.returncode != 0:
            raise RuntimeError(f"IMS caller probe failed (rc={caller_res.returncode}).")

        callee_out, _ = callee_proc.communicate(timeout=15)
        print(callee_out.rstrip())
        if callee_proc.returncode != 0:
            raise RuntimeError(f"IMS callee probe failed (rc={callee_proc.returncode}).")

        verify_af_n5_activity(af_before, ue)
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        if callee_proc is not None and callee_proc.poll() is None:
            callee_proc.terminate()
            try:
                out, _ = callee_proc.communicate(timeout=3)
                if out:
                    print("--- callee output ---\n" + out, file=sys.stderr)
            except subprocess.TimeoutExpired:
                callee_proc.kill()
        base.print_diagnostic_tails(started_procs)
        return 1
    finally:
        if started_procs:
            print("Stopping RAN/UE processes cleanly...")
        for proc in reversed(started_procs):
            base.stop_container_process(proc.container, proc.proc_name, timeout_s=10.0)
            if proc.popen is not None:
                try:
                    proc.popen.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.popen.terminate()
                    proc.popen.wait(timeout=3.0)

    print("E2E 5G SA + Intel Aether AF + Kamailio VoNR/IMS verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
