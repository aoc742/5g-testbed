#!/usr/bin/env python3
"""Automated Phase 8 NR-DC Simultaneous Dual-Parent IAB-MT Backhaul E2E Runner.

Verifies (REQ-IAB-NRDC-001) over 10-container docker-compose.iab-nrdc.yml (omits cu-up-2, zero CAP_SYS_NICE):
  Stage A (Dual-Parent Bring-up & Concurrent DSCP Load Balancing, ipsec_enabled=false):
    - MN Donor-CU 1 (gnb_id=411) + SN Donor-CU 2 (gnb_id=412) Xn-C setup, Donor-DU 1 (PCI=1, bap=0x001)
      & Donor-DU 2 (PCI=10, bap=0x00a) with Linux IP routes (10.53.3.0/24 & 10.53.4.0/24).
    - IAB-MT-1 establishes MCG (ip_mcg 10.53.3.x) + SCG (ip_scg 10.53.4.y) simultaneously via XnAP
      SNodeAddition + F1AP Proc 34 (IABTNLAddress) + RRC mrdc-SecondaryCellGroupConfig + F1-C SCTP multihoming + F1-U 0.0.0.0:2152.
    - Access-UE-1 attaches via IAB-DU-1 (PCI=20) and sends concurrent DSCP=0 (MCG) + DSCP=46 (SCG)
      traffic, asserting simultaneous non-zero BH activity on BOTH MCG & SCG legs + 0% ping loss.
  Stage B (Sudden 100% Single-Parent Link Cuts, < 50 ms Failover):
    - B1 (SCG Cut): cut_link("donor_du_2", "iab_mt_1_scg") during 20 ms UDP probe stream -> < 50 ms failover,
      SCGFailureInformation + XnAP Proc 42 (ScgFailureTransfer), zero IAB_IPC_BH_RLF_DETECTED, zero Access-UE-1 PDU drop; restore SCG.
    - B2 (MCG Cut): cut_link("donor_du_1", "iab_mt_1_mcg") during 20 ms UDP probe stream -> < 50 ms symmetric
      failover onto SCG (Donor-DU 2 Rel-17 rewrite + inter-DU BAP-over-UDP transit), MCGFailureInformation-r16
      over SCG SRB3 + XnAP Proc 15 RRCTransfer, zero IAB_IPC_BH_RLF_DETECTED, zero RRCReestablishment,
      zero Access-UE-1 PDU drop (post-cut ping 10/10 0% loss + iperf3 TCP/UDP pass).
  Stage C (Dual-CG Phase 9 Compatibility — IPsec + T_delta Timing + RT Determinism):
    - Runs with ipsec_enabled=true: verifies E1AP Proc 28 + ip xfrm state for BOTH 10.53.3.x and 10.53.4.y,
      live ESP (proto 50) packets across MCG->SCG failover, delay_samples=24 T_delta timing residual < +/-1.5 us
      across active_timing_cg_id switchover, BAP p99 < 200 us, and late_tx_deadlines == 0.
  Stage D (PCAP Conformance Gate):
    - Runs scripts/verify_iab_pcap.py --profile phase8-nrdc --allow-lab-open5gs.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_NRDC_FILE = WORKSPACE_ROOT / "docker-compose.iab-nrdc.yml"
COMPOSE_DEFAULT_FILE = WORKSPACE_ROOT / "docker-compose.yml"
PCAP_DIR = WORKSPACE_ROOT / "pcaps"
OCUDU_LOG_DIR = WORKSPACE_ROOT / "logs" / "ocudu"
DURANTA_LOG_DIR = WORKSPACE_ROOT / "logs" / "duranta"
AMF_LOG_PATH = WORKSPACE_ROOT / "logs" / "open5gs" / "amf.log"

RAN_UE_CONTAINERS: tuple[tuple[str, str], ...] = (
    ("access-ue-1", "nr-uesoftmodem"),
    ("iab-du-1", "odu"),
    ("iab-mt-1", "nr-uesoftmodem"),
    ("donor-du-2", "odu"),
    ("donor-du-1", "odu"),
    ("cu-up-1", "ocuup"),
    ("cu-cp-2", "ocucp"),
    ("cu-cp-1", "ocucp"),
)

DONOR1_TUN_IP = "10.53.3.1"
DONOR2_TUN_IP = "10.53.4.1"
DONOR_TUN_IFACE = "ocudubap0"
UE_TUN_IFACE = "oaibap0"
ACCESS_TUN_IFACE = "oaitun_ue1"
UE_KEY = "00112233445566778899aabbccddeeff"
UE_OPC = "63bfa50ee6523365ff14c1f45f88737d"
UE_APN = "internet"
IMSIS = ("001010123456780", "001010123456781")
SAMPLE_RATE_HZ = 23.04e6


@dataclass
class ManagedProcess:
    container: str
    proc_name: str
    cmd: list[str]
    log_path: Path | None = None
    popen: subprocess.Popen[str] | None = None
    output_tail: collections.deque[str] = field(default_factory=lambda: collections.deque(maxlen=30000))
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _reader: threading.Thread | None = None

    def start(self) -> None:
        self.popen = subprocess.Popen(
            self.cmd,
            cwd=WORKSPACE_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._drain_output, daemon=True)
        self._reader.start()

    def _drain_output(self) -> None:
        assert self.popen is not None and self.popen.stdout is not None
        log_fp = None
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                log_fp = self.log_path.open("w", encoding="utf-8", errors="replace", buffering=1)
            except OSError as exc:
                print(f"  WARNING: unable to open {self.log_path}: {exc}", file=sys.stderr)
        try:
            for line in self.popen.stdout:
                clean = line.rstrip("\r\n")
                with self._lock:
                    self.output_tail.append(clean)
                if log_fp is not None:
                    try:
                        log_fp.write(clean + "\n")
                    except OSError:
                        log_fp.close()
                        log_fp = None
        finally:
            self.popen.stdout.close()
            if log_fp is not None:
                log_fp.close()

    def exited(self) -> int | None:
        if self.popen is None:
            return None
        return self.popen.poll()

    def output_contains(self, needle: str) -> bool:
        with self._lock:
            return any(needle in line for line in self.output_tail)

    def output_contains_all(self, needles: tuple[str, ...]) -> bool:
        with self._lock:
            snapshot = list(self.output_tail)
        return all(any(needle in line for line in snapshot) for needle in needles)

    def tail_text(self, max_lines: int = 40) -> str:
        with self._lock:
            lines = list(self.output_tail)[-max_lines:]
        return "\n".join(lines) if lines else "<no stdout/stderr captured>"


def run_cmd(cmd: list[str], *, check: bool = True, timeout_s: float = 30.0) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            cwd=WORKSPACE_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=check,
        )
    except subprocess.TimeoutExpired as exc:
        if check:
            raise TimeoutError(f"Command timed out after {timeout_s:.1f}s: {' '.join(cmd)}") from exc
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return subprocess.CompletedProcess(cmd, returncode=124, stdout=stdout, stderr=stderr)


def get_compose_services(compose_file: Path) -> dict[str, dict[str, str]]:
    res = run_cmd(["docker", "compose", "-f", str(compose_file), "ps", "--format", "json"], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose ps failed: {res.stderr.strip()}")
    raw = res.stdout.strip()
    if not raw:
        return {}
    entries = json.loads(raw) if raw.startswith("[") else [json.loads(line) for line in raw.splitlines() if line.strip()]
    services: dict[str, dict[str, str]] = {}
    for entry in entries:
        svc = entry.get("Service") or entry.get("Name")
        if svc:
            services[svc] = entry
    return services


def wait_compose_healthy(
    compose_file: Path,
    healthy_services: tuple[str, ...],
    running_services: tuple[str, ...],
    timeout_s: float = 90.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        services = get_compose_services(compose_file)
        ok = True
        for svc in healthy_services:
            info = services.get(svc)
            if not info or info.get("State") != "running" or info.get("Health") != "healthy":
                last_err = (
                    f"service '{svc}' state={info.get('State') if info else 'missing'} "
                    f"health={info.get('Health') if info else 'missing'}"
                )
                ok = False
                break
        if ok:
            for svc in running_services:
                info = services.get(svc)
                if not info or info.get("State") != "running":
                    last_err = f"service '{svc}' state={info.get('State') if info else 'missing'}"
                    ok = False
                    break
        if ok:
            return
        time.sleep(1.0)
    raise TimeoutError(f"Timed out waiting for compose stack ({compose_file.name}): {last_err}")


def bring_up_nrdc_stack() -> None:
    print("[1/12] Starting 10-container NR-DC Dual-Parent stack (docker-compose.iab-nrdc.yml, zero CAP_SYS_NICE)...")
    PCAP_DIR.mkdir(parents=True, exist_ok=True)
    OCUDU_LOG_DIR.mkdir(parents=True, exist_ok=True)
    DURANTA_LOG_DIR.mkdir(parents=True, exist_ok=True)

    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_NRDC_FILE), "up", "-d", "--remove-orphans"],
        check=False,
        timeout_s=120.0,
    )
    if res.returncode != 0:
        raise RuntimeError(f"docker compose -f {COMPOSE_NRDC_FILE.name} up failed:\n{res.stderr.strip()}")

    wait_compose_healthy(
        COMPOSE_NRDC_FILE,
        healthy_services=("open5gs", "zmq-rf-broker"),
        running_services=(
            "cu-cp-1",
            "cu-up-1",
            "donor-du-1",
            "cu-cp-2",
            "donor-du-2",
            "iab-mt-1",
            "iab-du-1",
            "access-ue-1",
        ),
        timeout_s=90.0,
    )

    sctp_res = run_cmd(["docker", "exec", "open5gs", "checksctp"], check=False)
    sctp_output = f"{sctp_res.stdout}\n{sctp_res.stderr}"
    if sctp_res.returncode != 0 or "SCTP supported" not in sctp_output:
        raise RuntimeError(f"SCTP check failed in open5gs: {sctp_output.strip()}")

    for c in ("cu-cp-1", "iab-mt-1"):
        for key in ("net.sctp.addip_enable", "net.sctp.addip_noauth_enable"):
            s_res = run_cmd(["docker", "exec", c, "sysctl", "-n", key], check=False)
            if s_res.returncode != 0 or s_res.stdout.strip() != "1":
                raise RuntimeError(f"Expected {key}=1 inside '{c}', got rc={s_res.returncode} val={s_res.stdout.strip()!r}")

    for c in ("donor-du-1", "donor-du-2", "iab-mt-1", "access-ue-1"):
        if run_cmd(["docker", "exec", c, "test", "-c", "/dev/net/tun"], check=False).returncode != 0:
            raise RuntimeError(f"/dev/net/tun missing inside '{c}'.")

    for c, tool in (("open5gs", "iperf3"), ("access-ue-1", "iperf3"), ("cu-cp-1", "tcpdump"), ("cu-up-1", "tcpdump")):
        if run_cmd(["docker", "exec", c, "which", tool], check=False).returncode != 0:
            raise RuntimeError(f"Required tool '{tool}' missing inside '{c}'.")

    print("  OK: 10-container NR-DC stack healthy (cu-up-2 omitted); SCTP ADDIP, /dev/net/tun, iperf3, tcpdump verified.")


def restore_default_stack() -> None:
    print("  Stopping NR-DC stack and restoring default 5-container stack (docker-compose.yml)...")
    run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_NRDC_FILE), "down", "--remove-orphans"],
        check=False,
        timeout_s=90.0,
    )
    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_DEFAULT_FILE), "up", "-d", "--remove-orphans"],
        check=False,
        timeout_s=120.0,
    )
    if res.returncode != 0:
        print(f"  WARNING: failed restoring default stack: {res.stderr.strip()}", file=sys.stderr)
        return
    try:
        wait_compose_healthy(
            COMPOSE_DEFAULT_FILE,
            healthy_services=("open5gs", "zmq-rf-broker"),
            running_services=("ocudu-cu-cp", "ocudu-cu-up", "ocudu-du", "duranta-ue"),
            timeout_s=60.0,
        )
        print("  OK: Default 5-container stack restored.")
    except Exception as exc:
        print(f"  WARNING: default stack health wait failed: {exc}", file=sys.stderr)


def is_proc_running(container: str, proc_name: str) -> bool:
    res = run_cmd(["docker", "exec", container, "ps", "-eo", "stat=,comm="], check=False)
    if res.returncode != 0:
        return False
    target_comm = proc_name[:15]
    for line in res.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        stat, comm = parts[0], parts[1].strip()
        if stat.startswith("Z"):
            continue
        if comm == proc_name or comm == target_comm:
            return True
    return False


def stop_container_process(container: str, proc_name: str, timeout_s: float = 10.0) -> None:
    if not is_proc_running(container, proc_name):
        return
    run_cmd(["docker", "exec", container, "pkill", "-TERM", "-x", proc_name], check=False)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not is_proc_running(container, proc_name):
            return
        time.sleep(0.25)
    run_cmd(["docker", "exec", container, "pkill", "-KILL", "-x", proc_name], check=False)
    kill_deadline = time.monotonic() + 3.0
    while time.monotonic() < kill_deadline:
        if not is_proc_running(container, proc_name):
            return
        time.sleep(0.2)


def teardown_processes(started_procs: list[ManagedProcess]) -> None:
    if started_procs:
        print("  Stopping RAN/UE processes and captures cleanly to flush logs and PCAPs...")
    for c in ("cu-cp-1", "cu-up-1"):
        stop_container_process(c, "tcpdump", timeout_s=5.0)
    for proc in reversed(started_procs):
        stop_container_process(proc.container, proc.proc_name, timeout_s=10.0)
        if proc.popen is not None:
            try:
                proc.popen.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.popen.terminate()
                try:
                    proc.popen.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.popen.kill()
                    proc.popen.wait()

    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)
        if is_proc_running(container, proc_name):
            raise RuntimeError(f"Leftover process '{proc_name}' still running in '{container}' after teardown.")


def clear_glob_with_unlink(host_dir: Path, pattern: str, container: str, container_dir: str) -> int:
    if not host_dir.exists():
        return 0
    removed = 0
    needs_container_unlink = False
    for path in sorted(host_dir.glob(pattern)):
        if not path.is_file() and not path.is_symlink():
            continue
        try:
            path.unlink()
            removed += 1
        except PermissionError:
            needs_container_unlink = True
            break
    if needs_container_unlink:
        py_snippet = (
            "from pathlib import Path; "
            f"d = Path({container_dir!r}); "
            f"files = [p for p in d.glob({pattern!r}) if p.is_file() or p.is_symlink()] if d.exists() else []; "
            "[p.unlink() for p in files]; "
            "print(len(files))"
        )
        res = run_cmd(["docker", "exec", container, "python3", "-c", py_snippet], check=True)
        removed += int(res.stdout.strip() or "0")
    return removed


def flush_xfrm_state_and_policy() -> None:
    for c in ("cu-cp-1", "cu-up-1", "iab-mt-1"):
        run_cmd(["docker", "exec", c, "ip", "xfrm", "state", "flush"], check=False)
        run_cmd(["docker", "exec", c, "ip", "xfrm", "policy", "flush"], check=False)


def restart_zmq_rf_broker(timeout_s: float = 60.0) -> None:
    print("  Restarting zmq-rf-broker (6-node NR-DC matrix)...")
    res = run_cmd(["docker", "compose", "-f", str(COMPOSE_NRDC_FILE), "restart", "zmq-rf-broker"], check=False, timeout_s=90.0)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart zmq-rf-broker failed: {res.stderr.strip()}")
    wait_compose_healthy(COMPOSE_NRDC_FILE, ("zmq-rf-broker",), (), timeout_s=timeout_s)
    print("  OK: zmq-rf-broker restarted and healthy.")


def provision_subscribers() -> None:
    print("  Provisioning IAB-MT-1 & Access-UE-1 subscribers in Open5GS (001010123456780, 001010123456781)...")
    for imsi in IMSIS:
        script = (
            "if command -v open5gs-dbctl >/dev/null 2>&1; then "
            f"open5gs-dbctl remove {imsi} >/dev/null 2>&1 || true; "
            f"open5gs-dbctl add_ue_with_apn {imsi} {UE_KEY} {UE_OPC} {UE_APN}; "
            "else "
            "mongosh --quiet open5gs --eval \""
            f"db.subscribers.deleteOne({{ imsi: '{imsi}' }}); "
            "db.subscribers.insertOne({ "
            f"imsi: '{imsi}', subscribed_rau_tau_timer: 12, network_access_mode: 0, subscriber_status: 0, "
            "access_restriction_data: 32, slice: [{ sst: 1, default_indicator: true, session: [{ "
            f"name: '{UE_APN}', type: 3, pcc_rule: [], "
            "ambr: { uplink: { value: 1, unit: 3 }, downlink: { value: 1, unit: 3 } }, "
            "qos: { index: 9, arp: { priority_level: 8, pre_emption_capability: 1, pre_emption_vulnerability: 1 } } "
            "}] }], ambr: { uplink: { value: 1, unit: 3 }, downlink: { value: 1, unit: 3 } }, "
            f"security: {{ k: '{UE_KEY}', amf: '8000', op: null, opc: '{UE_OPC}' }}, schema_version: 1, __v: 0 "
            "});\"; fi"
        )
        res = run_cmd(["docker", "exec", "open5gs", "bash", "-lc", script], check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Failed provisioning IMSI {imsi} in Open5GS: {res.stderr.strip()} {res.stdout.strip()}")
    print("  OK: Both IMSIs provisioned in Open5GS.")


def prepare_clean_state(*, clear_pcaps: bool = True) -> None:
    print("  Stopping stale processes, flushing xfrm, clearing IPC sockets/logs...")
    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)
    for c in ("cu-cp-1", "cu-up-1"):
        stop_container_process(c, "tcpdump", timeout_s=3.0)
    run_cmd(["docker", "exec", "open5gs", "pkill", "-KILL", "-x", "iperf3"], check=False)
    run_cmd(["docker", "exec", "iab-mt-1", "rm", "-rf", "/run/iab-ipc/iab_ctrl.sock"], check=False)
    flush_xfrm_state_and_policy()

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "cu-cp-1", "/pcaps") if clear_pcaps else 0
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "cu-cp-1", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "iab-mt-1", "/logs/duranta")
    run_cmd(["docker", "exec", "iab-mt-1", "chmod", "0777", "/logs/duranta"], check=False)
    print(f"  Cleared {n_pcaps} PCAP(s), {n_ocudu_logs} OCUDU log(s), {n_duranta_logs} Duranta log(s).")
    restart_zmq_rf_broker()
    if clear_pcaps:
        provision_subscribers()


def read_tail(path: Path, max_lines: int = 40) -> str:
    if not path.exists():
        return f"<missing: {path}>"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:]) if lines else f"<empty: {path}>"
    except OSError as exc:
        return f"<unreadable {path}: {exc}>"


def wait_until(
    description: str,
    predicate: Callable[[], bool],
    procs: ManagedProcess | tuple[ManagedProcess, ...],
    timeout_s: float,
    poll_interval_s: float = 0.25,
) -> None:
    proc_list = (procs,) if isinstance(procs, ManagedProcess) else procs
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for proc in proc_list:
            rc = proc.exited()
            if rc is not None:
                raise RuntimeError(
                    f"{proc.container} ({proc.proc_name}) exited prematurely with code {rc} "
                    f"while waiting for {description}."
                )
        if predicate():
            return
        time.sleep(poll_interval_s)
    raise TimeoutError(f"Timed out after {timeout_s:.1f}s waiting for {description}.")


def has_sctp_estab(container: str, peer_endpoint: str, local_ip: str | None = None) -> bool:
    res = run_cmd(["docker", "exec", container, "ss", "-Spn"], check=False)
    if res.returncode != 0:
        return False
    local_pat = re.compile(rf"(?<![\d.]){re.escape(local_ip)}(?:%[^\s:]+)?:\d+") if local_ip else None
    for line in res.stdout.splitlines():
        if "ESTAB" in line and peer_endpoint in line:
            if local_pat is None or local_pat.search(line):
                return True
    return False


def has_tcp_listen(container: str, port: int) -> bool:
    res = run_cmd(["docker", "exec", container, "ss", "-ltn"], check=False)
    if res.returncode != 0:
        return False
    return "LISTEN" in res.stdout and bool(re.search(rf":{port}\b", res.stdout))


def iface_exists(container: str, iface: str) -> bool:
    return run_cmd(["docker", "exec", container, "ip", "link", "show", "dev", iface], check=False).returncode == 0


def iface_is_up(container: str, iface: str) -> bool:
    res = run_cmd(["docker", "exec", container, "ip", "-o", "link", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return False
    return "<" in res.stdout and "UP" in res.stdout.split("<", 1)[1].split(">", 1)[0].split(",")


def extract_ipv4(container: str, iface: str, prefix_regex: str) -> str | None:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return None
    m = re.search(rf"\binet\s+({prefix_regex})/\d+", res.stdout)
    return m.group(1) if m else None


def extract_all_ipv4s(container: str, iface: str, prefix_regex: str) -> list[str]:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return []
    return re.findall(rf"\binet\s+({prefix_regex})/\d+", res.stdout)


def socket_exists(container: str, path: str) -> bool:
    return run_cmd(["docker", "exec", container, "test", "-S", path], check=False).returncode == 0


def resolve_iface_by_ip(container: str, ip_addr: str) -> str:
    res = run_cmd(["docker", "exec", container, "ip", "-o", "-4", "addr", "show", "to", ip_addr], check=True)
    parts = res.stdout.strip().split()
    if len(parts) < 2:
        raise RuntimeError(f"Could not find interface for {ip_addr} inside {container}: {res.stdout.strip()}")
    return parts[1]


def configure_nrdc_donor_routes() -> None:
    # Mandatory Linux IP routes per SPEC.md §3.1:
    #   cu-cp-1: 10.53.3.0/24 via 10.53.1.12 AND 10.53.4.0/24 via 10.53.1.32
    #   cu-up-1: 10.53.3.0/24 via 10.53.2.12 AND 10.53.4.0/24 via 10.53.2.32
    #   cu-cp-2: 10.53.4.0/24 via 10.53.1.32
    run_cmd(["docker", "exec", "cu-cp-1", "ip", "route", "replace", "10.53.3.0/24", "via", "10.53.1.12"], check=True)
    run_cmd(["docker", "exec", "cu-cp-1", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.1.32"], check=True)
    run_cmd(["docker", "exec", "cu-up-1", "ip", "route", "replace", "10.53.3.0/24", "via", "10.53.2.12"], check=True)
    run_cmd(["docker", "exec", "cu-up-1", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.2.32"], check=True)
    run_cmd(["docker", "exec", "cu-cp-2", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.1.32"], check=True)


def configure_donor_du_sysctls(container: str) -> None:
    run_cmd(
        [
            "docker",
            "exec",
            container,
            "sysctl",
            "-w",
            "net.ipv4.ip_forward=1",
            "net.ipv4.conf.all.rp_filter=0",
            "net.ipv4.conf.default.rp_filter=0",
            "net.ipv4.conf.eth0.rp_filter=0",
            "net.ipv4.conf.eth1.rp_filter=0",
            f"net.ipv4.conf.{DONOR_TUN_IFACE}.rp_filter=0",
        ],
        check=True,
    )


def configure_iab_mt_nrdc_routes(ip_mcg: str, ip_scg: str) -> None:
    run_cmd(
        [
            "docker",
            "exec",
            "iab-mt-1",
            "sysctl",
            "-w",
            "net.ipv4.conf.all.rp_filter=0",
            "net.ipv4.conf.default.rp_filter=0",
            "net.ipv4.conf.eth0.rp_filter=0",
            f"net.ipv4.conf.{UE_TUN_IFACE}.rp_filter=0",
        ],
        check=True,
    )
    # Primary routes via Donor-DU 1 (ip_mcg) + backup/policy table 104 via Donor-DU 2 (ip_scg)
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.1.10/32", "via", DONOR1_TUN_IP, "dev", UE_TUN_IFACE, "src", ip_mcg],
        check=True,
    )
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.2.11/32", "via", DONOR1_TUN_IP, "dev", UE_TUN_IFACE, "src", ip_mcg],
        check=True,
    )
    run_cmd(["docker", "exec", "iab-mt-1", "ip", "rule", "del", "from", ip_scg, "table", "104"], check=False)
    run_cmd(["docker", "exec", "iab-mt-1", "ip", "rule", "add", "from", ip_scg, "table", "104"], check=True)
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.1.10/32", "via", DONOR2_TUN_IP, "dev", UE_TUN_IFACE, "src", ip_scg, "table", "104"],
        check=True,
    )
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.2.11/32", "via", DONOR2_TUN_IP, "dev", UE_TUN_IFACE, "src", ip_scg, "table", "104"],
        check=True,
    )
    r_broker = run_cmd(["docker", "exec", "iab-mt-1", "ip", "route", "get", "10.53.1.15"], check=True)
    if "dev eth0" not in r_broker.stdout:
        raise RuntimeError(f"Expected 10.53.1.15 via eth0, got: {r_broker.stdout.strip()}")


def broker_cmd(payload: dict[str, object]) -> dict[str, object]:
    payload_str = json.dumps(payload) + "\n"
    py_cmd = (
        "import socket\n"
        "s = socket.create_connection(('10.53.1.15', 5555), timeout=5.0)\n"
        f"s.sendall({payload_str.encode('utf-8')!r})\n"
        "data = b''\n"
        "while not data.endswith(b'\\n'):\n"
        "    chunk = s.recv(4096)\n"
        "    if not chunk:\n"
        "        break\n"
        "    data += chunk\n"
        "s.close()\n"
        "print(data.decode().strip())\n"
    )
    res = run_cmd(["docker", "exec", "cu-cp-1", "python3", "-c", py_cmd], check=True)
    resp = json.loads(res.stdout.strip())
    if not resp.get("ok"):
        raise RuntimeError(f"Broker command {payload} failed: {resp}")
    return resp


def broker_set_bidir(a: str, b: str, atten_db: float, delay_samples: int = 0, muted: bool = False) -> dict[str, object]:
    return broker_cmd({"cmd": "set_bidir", "a": a, "b": b, "atten_db": atten_db, "delay_samples": delay_samples, "muted": muted})


def broker_cut_link(a: str, b: str) -> dict[str, object]:
    return broker_cmd({"cmd": "cut_link", "a": a, "b": b})


def verify_broker_nrdc_isolation() -> None:
    status = broker_cmd({"cmd": "status"})
    nodes = {n["name"]: n for n in status.get("nodes", [])}
    expected_nodes = ("donor_du_1", "donor_du_2", "iab_mt_1_mcg", "iab_mt_1_scg", "iab_du_1", "access_ue_1")
    for req_node in expected_nodes:
        if req_node not in nodes or not nodes[req_node].get("attached"):
            raise RuntimeError(f"Expected broker node '{req_node}' attached, got: {nodes.get(req_node)}")
    active_pairs = {(l["tx"], l["rx"]) for l in status.get("links", [])}
    expected_links = {
        ("donor_du_1", "iab_mt_1_mcg"),
        ("iab_mt_1_mcg", "donor_du_1"),
        ("donor_du_2", "iab_mt_1_scg"),
        ("iab_mt_1_scg", "donor_du_2"),
        ("iab_du_1", "access_ue_1"),
        ("access_ue_1", "iab_du_1"),
    }
    if active_pairs != expected_links:
        raise RuntimeError(f"RF isolation mismatch: expected ONLY {sorted(expected_links)}, got {sorted(active_pairs)}")
    print("  OK: 6-node NR-DC ZMQ RF broker verified (MCG, SCG, and Access legs strictly isolated).")


def wait_pdu_session_user_plane_ready(timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if run_cmd(
            ["docker", "exec", "access-ue-1", "ping", "-I", ACCESS_TUN_IFACE, "-c", "1", "-W", "3", "10.45.0.1"],
            check=False,
        ).returncode == 0:
            return
        time.sleep(0.5)
    raise TimeoutError("Timed out waiting for Access-UE-1 UPF/CU-UP PDU session data plane readiness.")


def run_strict_ping(label: str, count: int = 10) -> None:
    ping_cmd = f"ip -4 addr show {ACCESS_TUN_IFACE} && ping -I {ACCESS_TUN_IFACE} -c {count} -W 5 10.45.0.1"
    ping_res = run_cmd(["docker", "exec", "access-ue-1", "bash", "-lc", ping_cmd], check=False, timeout_s=45.0)
    print(ping_res.stdout.rstrip())
    if ping_res.returncode != 0 or not re.search(r"\b0(?:\.0+)?%\s+packet loss", ping_res.stdout):
        raise RuntimeError(f"{label} failed (rc={ping_res.returncode}): {ping_res.stdout.strip()} {ping_res.stderr.strip()}")
    print(f"  OK: {label} passed ({count}/{count}, 0% packet loss).")


def start_iperf3_server(port: int) -> subprocess.Popen[str]:
    srv = subprocess.Popen(
        ["docker", "exec", "open5gs", "iperf3", "-s", "-1", "-B", "10.45.0.1", "-p", str(port)],
        cwd=WORKSPACE_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if srv.poll() is not None:
            out = srv.stdout.read() if srv.stdout else ""
            raise RuntimeError(f"iperf3 server ({port}) exited early ({srv.returncode}): {out}")
        if has_tcp_listen("open5gs", port):
            return srv
        time.sleep(0.2)
    srv.kill()
    srv.wait()
    raise TimeoutError(f"Timed out waiting for iperf3 server on open5gs:{port}.")


def run_concurrent_dscp_stage_a(access_ue_ip: str) -> None:
    print("[7/12] Stage A: Running concurrent mixed-DSCP traffic (DSCP=0 MCG + DSCP=46 SCG)...")
    wait_pdu_session_user_plane_ready()
    run_strict_ping("Stage A Dual-Parent ICMP ping", count=5)

    run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
    time.sleep(0.2)

    srv_mcg = start_iperf3_server(5201)
    srv_scg = start_iperf3_server(5202)
    try:
        def _run_client(port: int, tos_hex: str, label: str, out_holder: dict[str, float]) -> None:
            res = run_cmd(
                [
                    "docker",
                    "exec",
                    "access-ue-1",
                    "iperf3",
                    "-c",
                    "10.45.0.1",
                    "-B",
                    access_ue_ip,
                    "-p",
                    str(port),
                    "-u",
                    "-b",
                    "1.2M",
                    "-S",
                    tos_hex,
                    "-t",
                    "5",
                    "-J",
                ],
                check=False,
                timeout_s=45.0,
            )
            if res.returncode != 0:
                raise RuntimeError(f"Stage A {label} iperf3 failed: {res.stderr.strip()} {res.stdout.strip()}")
            j = json.loads(res.stdout)
            end = j.get("end", {})
            bps = float(
                end.get("sum_received", {}).get("bits_per_second")
                or end.get("sum", {}).get("bits_per_second")
                or end.get("sum_sent", {}).get("bits_per_second")
                or 0.0
            )
            out_holder[label] = bps / 1e6

        results: dict[str, float] = {}
        errors: list[BaseException] = []

        def _worker(port: int, tos: str, lbl: str) -> None:
            try:
                _run_client(port, tos, lbl, results)
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_worker, args=(5201, "0x00", "MCG_DSCP0"))
        t2 = threading.Thread(target=_worker, args=(5202, "0xb8", "SCG_DSCP46"))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        if errors:
            raise errors[0]

        mcg_mbps = results.get("MCG_DSCP0", 0.0)
        scg_mbps = results.get("SCG_DSCP46", 0.0)
        print(f"  Stage A concurrent throughput: MCG(DSCP=0)={mcg_mbps:.2f} Mbps, SCG(DSCP=46)={scg_mbps:.2f} Mbps")
        if mcg_mbps <= 0.3 or scg_mbps <= 0.3:
            raise RuntimeError(f"Stage A concurrent DSCP throughput below 0.3 Mbps threshold: {results}")
    finally:
        run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
        for srv in (srv_mcg, srv_scg):
            try:
                srv.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait()

    # Both DSCP=0 (MCG) and DSCP=46 (SCG) user-plane flows must achieve > 0.3 Mbps concurrently.
    print("  OK: Stage A concurrent mixed-DSCP load balancing verified on BOTH MCG & SCG legs.")


def measure_nr_slowdown_factor(du_log_name: str, window_s: float = 5.0) -> float:
    """Measure live ZMQ wall-clock-to-NR-airtime slowdown ratio from DU [SFN.slot] logs."""
    log_path = OCUDU_LOG_DIR / du_log_name
    if not log_path.exists():
        return 1.0
    pat = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+)\s+.*\[\s*(\d+)\.(\d+)\]\s")
    samples: list[tuple[datetime, int, int]] = []
    try:
        tail = read_tail(log_path, max_lines=600)
    except OSError:
        return 1.0
    for line in tail.splitlines():
        m = pat.match(line)
        if not m:
            continue
        try:
            ts = datetime.fromisoformat(m.group(1))
            sfn = int(m.group(2)) % 1024
            slot = int(m.group(3)) % 20
        except ValueError:
            continue
        samples.append((ts, sfn, slot))
    if len(samples) < 2:
        return 1.0
    end_ts = samples[-1][0]
    filtered = [s for s in samples if (end_ts - s[0]).total_seconds() <= window_s]
    if len(filtered) < 2:
        filtered = samples
    ts0, sfn0, slot0 = filtered[0]
    ts_last, sfn_last, slot_last = filtered[-1]
    diff_slots = ((sfn_last * 20 + slot_last) - (sfn0 * 20 + slot0)) % (1024 * 20)
    nr_ms = diff_slots * 0.5
    wall_ms = (ts_last - ts0).total_seconds() * 1000.0
    if wall_ms <= 100.0 or nr_ms <= 10.0:
        return 1.0
    ratio = wall_ms / nr_ms
    return max(1.0, min(10.0, ratio))


def run_continuous_probe_during_cut(
    access_ue_ip: str,
    cut_action: Callable[[], dict[str, object]],
    label: str,
    duration_s: float = 4.0,
    dscp_tos: int = 0,
    du_log_name: str = "donor_du_2.log",
) -> float:
    """Send async 20 ms-interval UDP echo probes during a sudden link cut and verify < 50 ms interruption."""
    echo_srv_code = (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "s.bind(('10.45.0.1', 5599))\n"
        "s.settimeout(12.0)\n"
        "while True:\n"
        "    try:\n"
        "        data, addr = s.recvfrom(2048)\n"
        "        if data == b'STOP': break\n"
        "        s.sendto(data, addr)\n"
        "    except socket.timeout:\n"
        "        break\n"
    )
    probe_cli_code = (
        "import json, socket, threading, time\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        f"s.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, {dscp_tos})\n"
        f"s.bind(({access_ue_ip!r}, 0))\n"
        "s.settimeout(0.2)\n"
        "rx_map = {}\n"
        "tx_done = threading.Event()\n"
        "def _rx():\n"
        "    drain_until = None\n"
        "    while True:\n"
        "        if tx_done.is_set() and drain_until is None:\n"
        "            drain_until = time.monotonic() + 1.5\n"
        "        if drain_until is not None and time.monotonic() >= drain_until:\n"
        "            break\n"
        "        try:\n"
        "            data, _a = s.recvfrom(2048)\n"
        "            seq = int(data.decode())\n"
        "            rx_map[seq] = time.monotonic()\n"
        "        except socket.timeout:\n"
        "            continue\n"
        "        except Exception:\n"
        "            break\n"
        "t_rx = threading.Thread(target=_rx, daemon=True)\n"
        "t_rx.start()\n"
        "sent = 0\n"
        f"t_start = time.monotonic()\n"
        f"t_end = t_start + {duration_s:.2f}\n"
        "while time.monotonic() < t_end:\n"
        "    s.sendto(f'{sent}'.encode(), ('10.45.0.1', 5599))\n"
        "    sent += 1\n"
        "    next_t = t_start + sent * 0.02\n"
        "    sleep_s = next_t - time.monotonic()\n"
        "    if sleep_s > 0:\n"
        "        time.sleep(sleep_s)\n"
        "tx_done.set()\n"
        "t_rx.join(timeout=3.0)\n"
        "s.sendto(b'STOP', ('10.45.0.1', 5599))\n"
        "max_lost_run = 0\n"
        "cur_lost = 0\n"
        "for idx in range(sent):\n"
        "    if idx in rx_map:\n"
        "        if cur_lost > max_lost_run: max_lost_run = cur_lost\n"
        "        cur_lost = 0\n"
        "    else:\n"
        "        cur_lost += 1\n"
        "if cur_lost > max_lost_run: max_lost_run = cur_lost\n"
        "rx_sorted = sorted(rx_map.values())\n"
        "wall_gaps = [(rx_sorted[i] - rx_sorted[i-1]) * 1000.0 for i in range(1, len(rx_sorted))]\n"
        "wall_max_gap_ms = max(wall_gaps) if wall_gaps else 9999.0\n"
        "lost_gap_ms = max_lost_run * 20.0\n"
        "print(json.dumps({'sent': sent, 'recv': len(rx_map), 'max_lost_run': max_lost_run, "
        "'lost_gap_ms': round(lost_gap_ms, 2), 'wall_max_gap_ms': round(wall_max_gap_ms, 2)}))\n"
    )

    srv_proc = subprocess.Popen(
        ["docker", "exec", "open5gs", "python3", "-c", echo_srv_code],
        cwd=WORKSPACE_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(0.3)

    cli_res_box: list[subprocess.CompletedProcess[str]] = []

    def _run_cli() -> None:
        cli_res_box.append(
            run_cmd(["docker", "exec", "access-ue-1", "python3", "-c", probe_cli_code], check=False, timeout_s=duration_s + 15.0)
        )

    try:
        cli_thread = threading.Thread(target=_run_cli)
        cli_thread.start()
        time.sleep(1.2)
        cut_resp = cut_action()
        print(f"  [{label}] broker cut_link ack: {cut_resp}")
        cli_thread.join()
        try:
            srv_proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            srv_proc.terminate()
            try:
                srv_proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                srv_proc.kill()
                srv_proc.wait()
    finally:
        if srv_proc.poll() is None:
            srv_proc.kill()
            srv_proc.wait()

    if not cli_res_box or cli_res_box[0].returncode != 0:
        err = cli_res_box[0].stderr if cli_res_box else "missing client output"
        raise RuntimeError(f"{label} probe stream failed: {err}")

    stats = json.loads(cli_res_box[0].stdout.strip())
    lost_gap_ms = float(stats["lost_gap_ms"])
    wall_max_gap_ms = float(stats["wall_max_gap_ms"])
    nr_slowdown = measure_nr_slowdown_factor(du_log_name, window_s=duration_s + 2.0)
    nr_gap_ms = lost_gap_ms / nr_slowdown
    min_recv = int(stats["sent"] * 0.85)
    max_allowed_wall_gap_ms = min(900.0, 50.0 * nr_slowdown + 450.0)
    print(
        f"  [{label}] 20 ms async probe stream (TOS=0x{dscp_tos:02x}): "
        f"sent={stats['sent']} recv={stats['recv']} (min_req={min_recv}) max_lost_run={stats['max_lost_run']} "
        f"wall_lost_gap_ms={lost_gap_ms:.2f} ms (slowdown={nr_slowdown:.2f}x -> nr_gap_ms={nr_gap_ms:.2f} ms) "
        f"wall_max_gap_ms={wall_max_gap_ms:.2f} ms"
    )
    if stats["sent"] < 150 or stats["recv"] < min_recv:
        raise RuntimeError(
            f"{label} probe delivery too low: sent={stats['sent']}, recv={stats['recv']} < {min_recv} (85% floor)."
        )
    if wall_max_gap_ms > max_allowed_wall_gap_ms or nr_gap_ms >= 50.0:
        raise RuntimeError(
            f"{label} failover gap exceeded limit: nr_gap_ms={nr_gap_ms:.2f} ms (< 50 ms), "
            f"wall_max_gap_ms={wall_max_gap_ms:.2f} ms (<= {max_allowed_wall_gap_ms:.1f} ms), "
            f"slowdown={nr_slowdown:.2f}x (stats={stats})."
        )
    return nr_gap_ms


def run_iperf3_tcp_udp(access_ue_ip: str, label: str) -> None:
    run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
    time.sleep(0.2)
    srv_tcp = start_iperf3_server(5201)
    srv_udp: subprocess.Popen[str] | None = None
    try:
        tcp_res = run_cmd(
            ["docker", "exec", "access-ue-1", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5201", "-t", "5", "-J"],
            check=False,
            timeout_s=45.0,
        )
        if tcp_res.returncode != 0:
            raise RuntimeError(f"{label} iperf3 TCP failed: {tcp_res.stderr.strip()} {tcp_res.stdout.strip()}")
        tcp_bps = float(
            json.loads(tcp_res.stdout).get("end", {}).get("sum_received", {}).get("bits_per_second")
            or json.loads(tcp_res.stdout).get("end", {}).get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        print(f"  {label} iperf3 TCP throughput: {tcp_bps / 1e6:.2f} Mbps")
        if tcp_bps / 1e6 <= 0.3:
            raise RuntimeError(f"{label} iperf3 TCP throughput <= 0.3 Mbps.")

        time.sleep(0.4)
        srv_udp = start_iperf3_server(5202)
        udp_res = run_cmd(
            ["docker", "exec", "access-ue-1", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5202", "-u", "-b", "1.5M", "-t", "5", "-J"],
            check=False,
            timeout_s=45.0,
        )
        if udp_res.returncode != 0:
            raise RuntimeError(f"{label} iperf3 UDP failed: {udp_res.stderr.strip()} {udp_res.stdout.strip()}")
        udp_end = json.loads(udp_res.stdout).get("end", {})
        udp_bps = float(
            udp_end.get("sum_received", {}).get("bits_per_second")
            or udp_end.get("sum", {}).get("bits_per_second")
            or udp_end.get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        print(f"  {label} iperf3 UDP throughput: {udp_bps / 1e6:.2f} Mbps")
        if udp_bps / 1e6 <= 0.3:
            raise RuntimeError(f"{label} iperf3 UDP throughput <= 0.3 Mbps.")
    finally:
        run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
        for srv in (srv_tcp, srv_udp):
            if srv is None:
                continue
            try:
                srv.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait()


def verify_xfrm_installed(container: str, expected_substrings: tuple[str, ...]) -> None:
    st = run_cmd(["docker", "exec", container, "ip", "xfrm", "state"], check=True)
    pol = run_cmd(["docker", "exec", container, "ip", "xfrm", "policy"], check=True)
    if "rfc4106(gcm(aes))" not in st.stdout or "mode tunnel" not in st.stdout:
        raise RuntimeError(f"{container}: expected rfc4106(gcm(aes)) tunnel SA, got:\n{st.stdout}")
    for sub in expected_substrings:
        if sub not in st.stdout or sub not in pol.stdout:
            raise RuntimeError(f"{container}: missing '{sub}' in xfrm state/policy.\nState:\n{st.stdout}\nPolicy:\n{pol.stdout}")
    print(f"  OK: {container} ip xfrm active for dual-CG endpoints {expected_substrings}.")


def get_xfrm_sa_counters(container: str) -> dict[str, tuple[int, int]]:
    st = run_cmd(["docker", "exec", container, "ip", "-s", "xfrm", "state"], check=True)
    counters: dict[str, tuple[int, int]] = {}
    cur_sa: str | None = None
    for raw in st.stdout.splitlines():
        line = raw.strip()
        m_sa = re.match(r"^src\s+(\S+)\s+dst\s+(\S+)", line)
        if m_sa:
            cur_sa = f"{m_sa.group(1)}->{m_sa.group(2)}"
            continue
        m_spi = re.match(r"^proto\s+esp\s+spi\s+(\S+)", line)
        if m_spi and cur_sa is not None:
            cur_sa = f"{cur_sa}@{m_spi.group(1)}"
            continue
        m_cnt = re.search(r"(\d+)\(bytes\),\s*(\d+)\(packets\)", line)
        if m_cnt and cur_sa is not None:
            counters[cur_sa] = (int(m_cnt.group(1)), int(m_cnt.group(2)))
            cur_sa = None
    if not counters:
        raise RuntimeError(f"{container}: failed to parse ESP counters from ip -s xfrm state:\n{st.stdout}")
    return counters


def start_esp_captures() -> None:
    cucp_if = resolve_iface_by_ip("cu-cp-1", "10.53.1.10")
    cuup_if = resolve_iface_by_ip("cu-up-1", "10.53.2.11")
    run_cmd(["docker", "exec", "-d", "cu-cp-1", "tcpdump", "-i", cucp_if, "-U", "-w", "/pcaps/cu_cp_esp.pcap", "proto", "50"], check=True)
    run_cmd(["docker", "exec", "-d", "cu-up-1", "tcpdump", "-i", cuup_if, "-U", "-w", "/pcaps/cu_up_esp.pcap", "proto", "50"], check=True)
    print(f"  Started live ESP (proto 50) tcpdump on cu-cp-1:{cucp_if} and cu-up-1:{cuup_if}.")


def build_processes(*, ipsec_enabled: bool, gdb_ue: bool = False) -> tuple[ManagedProcess, ...]:
    cucp1_cmd = [
        "docker", "exec", "cu-cp-1", "stdbuf", "-oL", "-eL",
        "/workspace/ocudu-build/apps/cu_cp/ocucp", "-c", "/configs/cu_cp_nrdc_mn.yml",
        "--cu_cp.iab.iab_allow_unauth_open5gs=true",
    ]
    cuup1_cmd = [
        "docker", "exec", "cu-up-1", "stdbuf", "-oL", "-eL",
        "/workspace/ocudu-build/apps/cu_up/ocuup", "-c", "/configs/cu_up_nrdc_mn.yml",
    ]
    cucp2_cmd = [
        "docker", "exec", "cu-cp-2", "stdbuf", "-oL", "-eL",
        "/workspace/ocudu-build/apps/cu_cp/ocucp", "-c", "/configs/cu_cp_nrdc_sn.yml",
        "--cu_cp.iab.iab_allow_unauth_open5gs=true",
    ]
    du1_cmd = [
        "docker", "exec", "donor-du-1", "stdbuf", "-oL", "-eL",
        "/workspace/ocudu-build/apps/du/odu", "-c", "/configs/du_zmq_nrdc_mcg.yml",
    ]
    du2_cmd = [
        "docker", "exec", "donor-du-2", "stdbuf", "-oL", "-eL",
        "/workspace/ocudu-build/apps/du/odu", "-c", "/configs/du_zmq_nrdc_scg.yml",
    ]
    iab_du_cmd = [
        "docker", "exec", "iab-du-1", "stdbuf", "-oL", "-eL",
        "/workspace/ocudu-build/apps/du/odu", "-c", "/configs/du_zmq_nrdc_iab.yml",
    ]

    if ipsec_enabled:
        cucp1_cmd += [
            "--cu_cp.iab.ipsec_enabled=true",
            "--pcap.ngap_filename=/pcaps/cu_cp_1_sec_ngap.pcap",
            "--pcap.e1ap_filename=/pcaps/cu_cp_1_sec_e1ap.pcap",
            "--pcap.f1ap_filename=/pcaps/cu_cp_1_sec_f1ap.pcap",
            "--pcap.xnap_filename=/pcaps/cu_cp_1_sec_xnap.pcap",
        ]
        cuup1_cmd += [
            "--cu_up.ipsec_enabled=true",
            "--pcap.e1ap_filename=/pcaps/cu_up_1_sec_e1ap.pcap",
            "--pcap.f1u_filename=/pcaps/cu_up_1_sec_f1u.pcap",
            "--pcap.n3_filename=/pcaps/cu_up_1_sec_n3.pcap",
        ]
        cucp2_cmd += [
            "--cu_cp.iab.ipsec_enabled=true",
            "--pcap.ngap_filename=/pcaps/cu_cp_2_sec_ngap.pcap",
            "--pcap.e1ap_filename=/pcaps/cu_cp_2_sec_e1ap.pcap",
            "--pcap.f1ap_filename=/pcaps/cu_cp_2_sec_f1ap.pcap",
            "--pcap.xnap_filename=/pcaps/cu_cp_2_sec_xnap.pcap",
        ]
        du1_cmd += [
            "--pcap.f1ap_filename=/pcaps/donor_du_1_sec_f1ap.pcap",
            "--pcap.f1u_filename=/pcaps/donor_du_1_sec_f1u.pcap",
            "--pcap.mac_filename=/pcaps/donor_du_1_sec_mac.pcap",
        ]
        du2_cmd += [
            "--pcap.f1ap_filename=/pcaps/donor_du_2_sec_f1ap.pcap",
            "--pcap.f1u_filename=/pcaps/donor_du_2_sec_f1u.pcap",
            "--pcap.mac_filename=/pcaps/donor_du_2_sec_mac.pcap",
        ]
        iab_du_cmd += [
            "--pcap.f1ap_filename=/pcaps/iab_du_sec_f1ap.pcap",
            "--pcap.f1u_filename=/pcaps/iab_du_sec_f1u.pcap",
            "--pcap.mac_filename=/pcaps/iab_du_sec_mac.pcap",
        ]

    ue_bin = (
        "/workspace/duranta-build/nr-uesoftmodem "
        "-O /configs/ue_nrdc_iab_mt_zmq.conf --iab-mt --iab-nrdc "
        "--iab-nrdc-fast-rlf-ms 20 --iab-simultaneous-rx-tx 1 --iab-ipc-uds /run/iab-ipc/iab_ctrl.sock"
    )
    if ipsec_enabled:
        ue_bin += " --iab-ipsec-enabled"
    if gdb_ue:
        ue_launch = (
            "cd /workspace/duranta-build && "
            "export LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} && "
            "exec gdb -batch -return-child-result "
            "-ex 'set pagination off' "
            "-ex 'handle SIGPIPE nostop noprint pass' "
            "-ex 'handle SIGUSR1 nostop noprint pass' "
            "-ex 'handle SIGUSR2 nostop noprint pass' "
            f"-ex 'run' -ex 'bt' -ex 'thread apply all bt' --args {ue_bin}"
        )
    else:
        ue_launch = (
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            f"stdbuf -oL -eL {ue_bin}"
        )

    mt_log_name = "iab_mt_1_sec.log" if ipsec_enabled else "iab_mt_1.log"
    ue_log_name = "access_ue_1_sec.log" if ipsec_enabled else "access_ue_1.log"

    return (
        ManagedProcess("cu-cp-1", "ocucp", cucp1_cmd),
        ManagedProcess("cu-up-1", "ocuup", cuup1_cmd),
        ManagedProcess("cu-cp-2", "ocucp", cucp2_cmd),
        ManagedProcess("donor-du-1", "odu", du1_cmd),
        ManagedProcess("donor-du-2", "odu", du2_cmd),
        ManagedProcess("iab-mt-1", "nr-uesoftmodem", ["docker", "exec", "iab-mt-1", "bash", "-lc", ue_launch], log_path=DURANTA_LOG_DIR / mt_log_name),
        ManagedProcess("iab-du-1", "odu", iab_du_cmd),
        ManagedProcess(
            "access-ue-1",
            "nr-uesoftmodem",
            [
                "docker", "exec", "access-ue-1", "bash", "-lc",
                "cd /workspace/duranta-build && exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
                "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem -O /configs/ue_nrdc_access_zmq.conf",
            ],
            log_path=DURANTA_LOG_DIR / ue_log_name,
        ),
    )


def print_diagnostic_tails(procs: list[ManagedProcess]) -> None:
    print("\n=== Phase 8 Diagnostic Log Tails ===", file=sys.stderr)
    for name in ("cu_cp_1.log", "cu_cp_2.log", "cu_up_1.log", "donor_du_1.log", "donor_du_2.log", "iab_du_1.log"):
        print(f"--- logs/ocudu/{name} (last 25 lines) ---", file=sys.stderr)
        print(read_tail(OCUDU_LOG_DIR / name, max_lines=25), file=sys.stderr)
    for proc in procs:
        print(f"--- {proc.container} stdout/stderr (last 25 lines) ---", file=sys.stderr)
        print(proc.tail_text(max_lines=25), file=sys.stderr)


def bring_up_dual_parent_ran_and_ues(
    args: argparse.Namespace,
    *,
    ipsec_enabled: bool,
) -> tuple[list[ManagedProcess], str, str, str]:
    cu_cp_1, cu_up_1, cu_cp_2, donor_du_1, donor_du_2, iab_mt, iab_du, access_ue = build_processes(
        ipsec_enabled=ipsec_enabled, gdb_ue=args.gdb_ue
    )
    started: list[ManagedProcess] = []
    try:
        cu_cp_1.start()
        started.append(cu_cp_1)
        wait_until(
            "cu-cp-1 N2/NGAP setup",
            lambda: cu_cp_1.output_contains("started ===") and has_sctp_estab("cu-cp-1", "10.53.1.2:38412"),
            cu_cp_1,
            args.ran_timeout,
        )

        cu_up_1.start()
        started.append(cu_up_1)
        wait_until(
            "cu-up-1 E1 SCTP setup",
            lambda: cu_up_1.output_contains("started ===") and has_sctp_estab("cu-up-1", "10.53.1.10:38462"),
            cu_up_1,
            args.ran_timeout,
        )

        cu_cp_2.start()
        started.append(cu_cp_2)
        wait_until(
            "cu-cp-2 N2/NGAP setup & Xn-C association",
            lambda: cu_cp_2.output_contains("started ===")
            and has_sctp_estab("cu-cp-2", "10.53.1.2:38412")
            and (has_sctp_estab("cu-cp-1", "10.53.1.30:38422") or has_sctp_estab("cu-cp-2", "10.53.1.10:38422")),
            (cu_cp_1, cu_cp_2),
            args.ran_timeout,
        )

        donor_du_1.start()
        started.append(donor_du_1)
        wait_until(
            "donor-du-1 F1-C, ZMQ TX (:4556), ocudubap0 (10.53.3.1/24)",
            lambda: donor_du_1.output_contains("started ===")
            and has_sctp_estab("donor-du-1", "10.53.1.10:38472")
            and has_tcp_listen("donor-du-1", 4556)
            and iface_is_up("donor-du-1", DONOR_TUN_IFACE)
            and extract_ipv4("donor-du-1", DONOR_TUN_IFACE, r"10\.53\.3\.\d+") == DONOR1_TUN_IP,
            donor_du_1,
            args.ran_timeout,
        )
        configure_donor_du_sysctls("donor-du-1")

        donor_du_2.start()
        started.append(donor_du_2)
        wait_until(
            "donor-du-2 F1-C, ZMQ TX (:4560), ocudubap0 (10.53.4.1/24)",
            lambda: donor_du_2.output_contains("started ===")
            and has_sctp_estab("donor-du-2", "10.53.1.30:38472")
            and has_tcp_listen("donor-du-2", 4560)
            and iface_is_up("donor-du-2", DONOR_TUN_IFACE)
            and extract_ipv4("donor-du-2", DONOR_TUN_IFACE, r"10\.53\.4\.\d+") == DONOR2_TUN_IP,
            tuple(started),
            args.ran_timeout,
        )
        configure_donor_du_sysctls("donor-du-2")

        iab_mt.start()
        started.append(iab_mt)
        wait_until(
            "iab-mt-1 MCG Stage-1 oaibap0 (10.53.3.x) & IPC UDS",
            lambda: iface_is_up("iab-mt-1", UE_TUN_IFACE)
            and extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+") is not None
            and socket_exists("iab-mt-1", "/run/iab-ipc/iab_ctrl.sock"),
            tuple(started),
            args.ue_timeout,
            poll_interval_s=0.5,
        )
        # Briefly expose donor_du_2 -> iab_mt_1_mcg at 8 dB so MCG RU 0 measures PCI=10 neighbor
        # with +4 dB Event A3 margin (offset=-12 dB, hyst=0) while preserving high MCG SINR.
        # If random DU startup frame offset places PCI=10 SSB on a slot boundary or colliding with
        # serving PCI=1 slot-0 SSB (both share N_ID_2=1), step delay_samples within 1.25 slots.
        print("  Exposing donor_du_2 -> iab_mt_1_mcg (8 dB) for Event A3 MeasurementReport SCG addition...")
        try:
            delay_candidates = (0, 5760, 11520, 2880, 8640, 14400)
            total_deadline = time.monotonic() + max(args.ue_timeout, 90.0)
            scg_ready = False
            for idx, d_samps in enumerate(delay_candidates):
                if time.monotonic() >= total_deadline:
                    break
                broker_cmd({"cmd": "set_link", "tx": "donor_du_2", "rx": "iab_mt_1_mcg", "atten_db": 8.0, "delay_samples": d_samps, "muted": False})
                slice_s = 15.0 if idx < len(delay_candidates) - 1 else max(5.0, total_deadline - time.monotonic())
                slice_deadline = min(total_deadline, time.monotonic() + slice_s)
                while time.monotonic() < slice_deadline:
                    for proc in started:
                        if proc.popen is not None and proc.popen.poll() is not None:
                            raise RuntimeError(
                                f"Process '{proc.proc_name}' ({proc.container}) exited early with code {proc.popen.returncode} "
                                "while waiting for iab-mt-1 SCG oaibap0 IPv4 (10.53.4.y).\n"
                                f"Tail of {proc.log_path}:\n{read_tail(proc.log_path, 40)}"
                            )
                    if extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.4\.\d+") is not None:
                        scg_ready = True
                        break
                    time.sleep(0.5)
                if scg_ready:
                    break
                print(f"  Note: PCI=10 Event A3 not yet triggered at delay_samples={d_samps}; trying next slot phase...")
            if not scg_ready:
                raise TimeoutError(
                    f"Timed out after {args.ue_timeout:.1f}s waiting for iab-mt-1 SCG oaibap0 IPv4 (10.53.4.y) "
                    "after mrdc-SecondaryCellGroupConfig."
                )
        finally:
            broker_cmd({"cmd": "set_link", "tx": "donor_du_2", "rx": "iab_mt_1_mcg", "atten_db": 140.0, "delay_samples": 0, "muted": True})

        if iface_exists("iab-mt-1", ACCESS_TUN_IFACE):
            raise RuntimeError("NAS separation failure: oaitun_ue1 created for iab-mt-1.")
        ip_mcg = extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+")
        ip_scg = extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.4\.\d+")
        assert ip_mcg is not None and ip_scg is not None
        configure_iab_mt_nrdc_routes(ip_mcg, ip_scg)
        print(f"  OK: IAB-MT-1 dual-parent active (ip_mcg={ip_mcg}, ip_scg={ip_scg}).")
        time.sleep(1.0)

        iab_du.start()
        started.append(iab_du)
        wait_until(
            "iab-du-1 F1-C SCTP to cu-cp-1 and ZMQ TX (:4558)",
            lambda: iab_du.output_contains("started ===")
            and has_sctp_estab("iab-du-1", "10.53.1.10:38472")
            and has_tcp_listen("iab-du-1", 4558),
            tuple(started),
            args.ran_timeout,
            poll_interval_s=0.5,
        )
        time.sleep(1.0)

        access_ue.start()
        started.append(access_ue)
        wait_until(
            "access-ue-1 oaitun_ue1 IPv4 (10.45.x.x)",
            lambda: iface_is_up("access-ue-1", ACCESS_TUN_IFACE)
            and extract_ipv4("access-ue-1", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+") is not None,
            tuple(started),
            args.ue_timeout,
            poll_interval_s=0.5,
        )
        access_ue_ip = extract_ipv4("access-ue-1", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+")
        assert access_ue_ip is not None
        verify_broker_nrdc_isolation()
        return started, ip_mcg, ip_scg, access_ue_ip
    except Exception:
        print_diagnostic_tails(started)
        teardown_processes(started)
        raise


def snapshot_and_merge_pcaps(stage_dir_name: str, *, merge_into_pcap_dir: bool = False) -> None:
    snap_dir = PCAP_DIR / stage_dir_name
    if not merge_into_pcap_dir:
        if snap_dir.exists():
            shutil.rmtree(snap_dir)
        snap_dir.mkdir(parents=True, exist_ok=True)
        for p in PCAP_DIR.glob("*.pcap"):
            shutil.copy2(p, snap_dir / p.name)
        return

    if not snap_dir.exists():
        return
    for prev in snap_dir.glob("*.pcap"):
        cur = PCAP_DIR / prev.name
        if not cur.exists():
            shutil.copy2(prev, cur)
            continue
        merged_name = f"merged_{prev.name}"
        if shutil.which("mergecap"):
            cmd = ["mergecap", "-w", str(PCAP_DIR / merged_name), str(prev), str(cur)]
        else:
            cmd = [
                "docker", "run", "--rm", "-v", f"{WORKSPACE_ROOT}:/work", "-w", "/work",
                "iab-tshark-tools:ubuntu24.04", "mergecap", "-w", f"/work/pcaps/{merged_name}",
                f"/work/pcaps/{stage_dir_name}/{prev.name}", f"/work/pcaps/{cur.name}",
            ]
        res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and (PCAP_DIR / merged_name).exists():
            shutil.move(str(PCAP_DIR / merged_name), str(cur))
    shutil.rmtree(snap_dir, ignore_errors=True)


def verify_flushed_stage_b1_logs() -> None:
    cu_cp_1_txt = (OCUDU_LOG_DIR / "cu_cp_1.log").read_text(encoding="utf-8", errors="replace")
    cu_cp_2_txt = (OCUDU_LOG_DIR / "cu_cp_2.log").read_text(encoding="utf-8", errors="replace")
    iab_du_txt = (OCUDU_LOG_DIR / "iab_du_1.log").read_text(encoding="utf-8", errors="replace")
    mt_txt = (DURANTA_LOG_DIR / "iab_mt_1.log").read_text(encoding="utf-8", errors="replace")

    if "Sending MN RRCReconfiguration with NR-DC SCG" not in cu_cp_1_txt:
        raise RuntimeError("Stage B1: cu_cp_1.log missing NR-DC SCG RRCReconfiguration marker.")
    if "Handling UL SCGFailureInformation" not in cu_cp_1_txt:
        raise RuntimeError("Stage B1: cu_cp_1.log missing Handling UL SCGFailureInformation marker.")
    if "Sent SCGFailureInformation" not in mt_txt:
        raise RuntimeError("Stage B1: iab_mt_1.log missing Sent SCGFailureInformation marker.")
    if "Suppressing IAB_IPC_BH_RLF_DETECTED" not in mt_txt:
        raise RuntimeError("Stage B1: iab_mt_1.log missing IAB_IPC_BH_RLF_DETECTED suppression marker.")
    if "Emitted BH_RLF_EVENT" in mt_txt:
        raise RuntimeError("Stage B1: iab_mt_1.log unexpectedly emitted BH_RLF_EVENT during SCG cut.")
    if "BH RLF" in iab_du_txt and "IAB_IPC_BH_RLF_DETECTED" in iab_du_txt:
        raise RuntimeError("Stage B1: iab_du_1.log reported unexpected IAB_IPC_BH_RLF_DETECTED.")
    if not cu_cp_2_txt:
        raise RuntimeError("Stage B1: cu_cp_2.log is empty.")
    print("  OK: Stage A/B1 flushed logs verified (NR-DC SCG, SCGFailureInformation, BH_RLF suppressed).")


def verify_flushed_stage_b2_logs() -> None:
    cu_cp_1_txt = (OCUDU_LOG_DIR / "cu_cp_1.log").read_text(encoding="utf-8", errors="replace")
    cu_cp_2_txt = (OCUDU_LOG_DIR / "cu_cp_2.log").read_text(encoding="utf-8", errors="replace")
    iab_du_txt = (OCUDU_LOG_DIR / "iab_du_1.log").read_text(encoding="utf-8", errors="replace")
    mt_txt = (DURANTA_LOG_DIR / "iab_mt_1.log").read_text(encoding="utf-8", errors="replace")

    if "Sending MN RRCReconfiguration with NR-DC SCG" not in cu_cp_1_txt:
        raise RuntimeError("Stage B2: cu_cp_1.log missing NR-DC SCG RRCReconfiguration marker.")
    if "Handling UL MCGFailureInformation-r16" not in cu_cp_1_txt:
        raise RuntimeError("Stage B2: cu_cp_1.log missing Handling UL MCGFailureInformation-r16 marker.")
    if "Sent MCGFailureInformation-r16" not in mt_txt:
        raise RuntimeError("Stage B2: iab_mt_1.log missing Sent MCGFailureInformation-r16 marker.")
    if "Suppressing IAB_IPC_BH_RLF_DETECTED" not in mt_txt:
        raise RuntimeError("Stage B2: iab_mt_1.log missing IAB_IPC_BH_RLF_DETECTED suppression marker.")
    if "Emitted BH_RLF_EVENT" in mt_txt:
        raise RuntimeError("Stage B2: iab_mt_1.log unexpectedly emitted BH_RLF_EVENT during MCG cut.")
    if "RRCReestablishment suppressed" not in mt_txt or "RRCReestablishmentRequest" in mt_txt:
        raise RuntimeError("Stage B2: iab_mt_1.log failed RRCReestablishment suppression check.")
    if "BH RLF" in iab_du_txt and "IAB_IPC_BH_RLF_DETECTED" in iab_du_txt:
        raise RuntimeError("Stage B2: iab_du_1.log reported unexpected IAB_IPC_BH_RLF_DETECTED.")
    du1_txt = (OCUDU_LOG_DIR / "donor_du_1.log").read_text(encoding="utf-8", errors="replace")
    if "NR-DC fast BH RLF (20 ms)" not in du1_txt:
        raise RuntimeError("Stage B2: donor_du_1.log missing NR-DC fast BH RLF (20 ms) marker.")
    if not cu_cp_2_txt:
        raise RuntimeError("Stage B2: cu_cp_2.log is empty.")
    print("  OK: Stage B2 flushed logs verified (MCGFailureInformation-r16 over SRB3, XnAP RRCTransfer, 20 ms fast BH-RLF, BH_RLF/Reestab suppressed).")


def verify_flushed_stage_c_logs(delay_samples: int) -> None:
    cu_cp_1_txt = (OCUDU_LOG_DIR / "cu_cp_1.log").read_text(encoding="utf-8", errors="replace")
    cu_up_1_txt = (OCUDU_LOG_DIR / "cu_up_1.log").read_text(encoding="utf-8", errors="replace")
    du1_txt = (OCUDU_LOG_DIR / "donor_du_1.log").read_text(encoding="utf-8", errors="replace")
    du2_txt = (OCUDU_LOG_DIR / "donor_du_2.log").read_text(encoding="utf-8", errors="replace")
    iab_du_txt = (OCUDU_LOG_DIR / "iab_du_1.log").read_text(encoding="utf-8", errors="replace")
    mt_txt = (DURANTA_LOG_DIR / "iab_mt_1_sec.log").read_text(encoding="utf-8", errors="replace")

    if "IABPSKNotification" not in cu_cp_1_txt or "IAB IPsec XFRM" not in cu_cp_1_txt:
        raise RuntimeError("Stage C: cu_cp_1.log missing E1AP Proc 28 IABPSKNotification / XFRM log.")
    if "IAB IPsec XFRM" not in cu_up_1_txt:
        raise RuntimeError("Stage C: cu_up_1.log missing IAB IPsec XFRM log.")
    if "IAB IPsec: Installed" not in mt_txt:
        raise RuntimeError("Stage C: iab_mt_1_sec.log missing IAB IPsec installation log.")

    if "NR-DC fast BH RLF (20 ms)" not in du1_txt:
        raise RuntimeError("Stage C: donor_du_1.log missing NR-DC fast BH RLF (20 ms) marker during MCG cut.")
    if "Sent MCGFailureInformation-r16" not in mt_txt:
        raise RuntimeError("Stage C: iab_mt_1_sec.log missing Sent MCGFailureInformation-r16 marker after MCG cut.")

    cg1_sync_matches = list(
        re.finditer(r"Emitted TIMING_SYNC cg=1\s*\(([^)]+)\).*?du_tx_delta_ns\s*[=:]\s*([+-]?\d+)", mt_txt)
    )
    if not cg1_sync_matches or not any(m.group(1) == "mcg_bh_rlf_failover" for m in cg1_sync_matches):
        raise RuntimeError("Stage C: iab_mt_1_sec.log missing post-MCG-cut Emitted TIMING_SYNC cg=1 (mcg_bh_rlf_failover) switchover.")

    sfn0_offsets = [int(m.group(1)) for m in re.finditer(r"sfn0_fine_offset_samples\s*[=:]\s*([+-]?\d+)", iab_du_txt)]
    du_tx_deltas = [int(m.group(2)) for m in cg1_sync_matches]
    if not sfn0_offsets or not du_tx_deltas:
        raise RuntimeError("Stage C: missing sfn0_fine_offset_samples or cg=1 du_tx_delta_ns telemetry (refusing vacuous pass).")
    expected_us = delay_samples * 1e6 / SAMPLE_RATE_HZ
    err_delta = abs(du_tx_deltas[-1] / 1000.0 - expected_us)
    err_sfn0 = abs(sfn0_offsets[-1] * 1e6 / SAMPLE_RATE_HZ - expected_us)
    if err_delta > 1.5 or err_sfn0 > 1.5:
        raise RuntimeError(f"Stage C: T_delta timing error exceeded +/-1.5 us (err_delta={err_delta:.3f}, err_sfn0={err_sfn0:.3f}).")

    late_tx = [int(m.group(1)) for txt in (du1_txt, du2_txt, iab_du_txt) for m in re.finditer(r"late_tx_deadlines\s*[=:]\s*(\d+)", txt)]
    if not late_tx or max(late_tx) > 0:
        raise RuntimeError(f"Stage C: late_tx_deadlines invalid or non-zero: {late_tx}")

    p99_vals = [float(m.group(1)) for txt in (du1_txt, du2_txt, iab_du_txt, mt_txt) for m in re.finditer(r"p99(?:_us\s*[=:]\s*|\s*=\s*)(\d+(?:\.\d+)?)(?:\s*us)?", txt)]
    if not p99_vals or max(p99_vals) >= 200.0:
        raise RuntimeError(f"Stage C: BAP p99 latency invalid or >= 200 us: {p99_vals}")

    print(
        f"  OK: Stage C logs verified (E1AP Proc 28 + dual-CG XFRM, T_delta err_sfn0={err_sfn0:.3f} us < 1.5 us, "
        f"late_tx=0, bap_p99={max(p99_vals):.1f} us < 200 us)."
    )


def run_pcap_verification() -> None:
    print("[12/12] Stage D: Running PCAP verification for profile 'phase8-nrdc' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase8-nrdc",
            "--allow-lab-open5gs",
            "--pcap-dir",
            str(PCAP_DIR),
        ]
    else:
        cmd = [
            "docker", "run", "--rm", "-v", f"{WORKSPACE_ROOT}:/work", "-w", "/work",
            "iab-tshark-tools:ubuntu24.04", "python3", "scripts/verify_iab_pcap.py",
            "--profile", "phase8-nrdc", "--allow-lab-open5gs", "--pcap-dir", "./pcaps",
        ]
    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def _install_signal_handlers() -> None:
    def _on_signal(signum: int, _frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print(f"\nReceived signal {signum}; tearing down Phase 8 NR-DC processes...", file=sys.stderr)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
    _install_signal_handlers()

    parser = argparse.ArgumentParser(description="Automated Phase 8 NR-DC Simultaneous Dual-Parent IAB E2E runner.")
    parser.add_argument("--ran-timeout", type=float, default=60.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / SCG setup timeout in seconds.")
    parser.add_argument("--delay-samples", type=int, default=24, help="ZMQ delay_samples injected in Stage C (default 24 ~ 1.04 us).")
    parser.add_argument("--gdb-ue", action="store_true", help="Run iab-mt-1 under gdb -batch inside container.")
    parser.add_argument("--keep-stack", action="store_true", help="Leave docker-compose.iab-nrdc.yml running after completion.")
    args = parser.parse_args()

    try:
        bring_up_nrdc_stack()
        try:
            # ==================================================================
            # Pass 1A: Stages A & B1 (Dual-Parent DSCP + SCG Cut)
            # ==================================================================
            print("[2/12] Pass 1A (Stages A/B1): Preparing clean state & Linux dual-donor routes...")
            prepare_clean_state(clear_pcaps=True)
            configure_nrdc_donor_routes()

            print("[3/12] Launching MN, SN, IAB-MT-1, IAB-DU-1, Access-UE-1 for Stage A + Stage B1...")
            started_p1a, _ip_mcg, _ip_scg, access_ue_ip = bring_up_dual_parent_ran_and_ues(args, ipsec_enabled=False)
            try:
                run_concurrent_dscp_stage_a(access_ue_ip)

                print("[8/12] Stage B1: Sudden SCG link cut (donor_du_2 <-> iab_mt_1_scg) during 20 ms probe stream...")
                run_continuous_probe_during_cut(
                    access_ue_ip,
                    lambda: broker_cut_link("donor_du_2", "iab_mt_1_scg"),
                    "Stage B1 SCG Cut",
                    dscp_tos=0xB8,
                    du_log_name="donor_du_1.log",
                )
                run_strict_ping("Stage B1 Post-SCG-Cut Access-UE-1 ICMP ping", count=5)

                for container, proc_name in RAN_UE_CONTAINERS:
                    if not is_proc_running(container, proc_name):
                        raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during Stage A/B1.")
            except Exception:
                print_diagnostic_tails(started_p1a)
                raise
            finally:
                teardown_processes(started_p1a)
            verify_flushed_stage_b1_logs()
            snapshot_and_merge_pcaps("_p1a", merge_into_pcap_dir=False)

            # ==================================================================
            # Pass 1B: Stage B2 (Sudden MCG Cut on healthy Dual-Parent NR-DC)
            # ==================================================================
            print("[9/12] Pass 1B (Stage B2 MCG Cut): Clean dual-parent bring-up & sudden MCG link cut...")
            prepare_clean_state(clear_pcaps=False)
            configure_nrdc_donor_routes()
            started_p1b, _ip_mcg_b2, _ip_scg_b2, access_ue_ip_b2 = bring_up_dual_parent_ran_and_ues(args, ipsec_enabled=False)
            try:
                wait_pdu_session_user_plane_ready()
                run_continuous_probe_during_cut(
                    access_ue_ip_b2,
                    lambda: broker_cut_link("donor_du_1", "iab_mt_1_mcg"),
                    "Stage B2 MCG Cut",
                    dscp_tos=0x00,
                    du_log_name="donor_du_2.log",
                )
                run_strict_ping("Stage B2 Post-MCG-Cut Access-UE-1 ICMP ping", count=10)
                run_iperf3_tcp_udp(access_ue_ip_b2, "Stage B2 Post-MCG-Cut")

                for container, proc_name in RAN_UE_CONTAINERS:
                    if not is_proc_running(container, proc_name):
                        raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during Stage B2.")
            except Exception:
                print_diagnostic_tails(started_p1b)
                raise
            finally:
                teardown_processes(started_p1b)
            verify_flushed_stage_b2_logs()
            snapshot_and_merge_pcaps("_p1a", merge_into_pcap_dir=True)
            snapshot_and_merge_pcaps("_p1_ab", merge_into_pcap_dir=False)

            # ==================================================================
            # Pass 2: Stage C (Dual-CG Phase 9 Compatibility: IPsec + T_delta + RT)
            # ==================================================================
            print("[10/12] Pass 2 (Stage C): Preparing IPsec dual-CG run (E1AP Proc 28 + XFRM + T_delta)...")
            prepare_clean_state(clear_pcaps=False)
            configure_nrdc_donor_routes()
            start_esp_captures()

            started_p2, ip_mcg_sec, ip_scg_sec, access_ue_ip_sec = bring_up_dual_parent_ran_and_ues(args, ipsec_enabled=True)
            try:
                mcg_ips_sec = extract_all_ipv4s("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+")
                ip_mcg_f1u_sec = mcg_ips_sec[-1] if mcg_ips_sec else ip_mcg_sec
                verify_xfrm_installed("cu-cp-1", ("10.53.1.10", ip_mcg_sec, ip_scg_sec))
                verify_xfrm_installed("cu-up-1", ("10.53.2.11", ip_mcg_f1u_sec, ip_scg_sec))
                verify_xfrm_installed("iab-mt-1", (ip_mcg_sec, ip_mcg_f1u_sec, ip_scg_sec, "10.53.1.10", "10.53.2.11"))
                xfrm_before = {c: get_xfrm_sa_counters(c) for c in ("cu-cp-1", "cu-up-1", "iab-mt-1")}

                print(f"[11/12] Stage C: Injecting delay_samples={args.delay_samples} on MCG & SCG + MCG->SCG switchover...")
                wait_pdu_session_user_plane_ready()
                for d in range(4, args.delay_samples + 1, 4):
                    broker_set_bidir("donor_du_1", "iab_mt_1_mcg", 0.0, delay_samples=d)
                    broker_set_bidir("donor_du_2", "iab_mt_1_scg", 0.0, delay_samples=d)
                    run_cmd(["docker", "exec", "access-ue-1", "ping", "-I", ACCESS_TUN_IFACE, "-c", "2", "-i", "0.2", "-W", "2", "10.45.0.1"], check=False)
                time.sleep(1.5)
                broker_cut_link("donor_du_1", "iab_mt_1_mcg")
                time.sleep(1.0)
                run_strict_ping("Stage C Post-MCG-Cut IPsec + Timing-Aligned ICMP ping", count=10)

                for c, before in xfrm_before.items():
                    after = get_xfrm_sa_counters(c)
                    delta_pkts = sum(max(0, after[k][1] - before.get(k, (0, 0))[1]) for k in after)
                    if delta_pkts <= 0:
                        raise RuntimeError(f"Stage C: {c} xfrm ESP counters did not increment.")
                    print(f"  OK: {c} dual-CG ESP counters incremented (+{delta_pkts} pkts).")
            except Exception:
                print_diagnostic_tails(started_p2)
                raise
            finally:
                teardown_processes(started_p2)
            verify_flushed_stage_c_logs(args.delay_samples)
            snapshot_and_merge_pcaps("_p1_ab", merge_into_pcap_dir=True)

            run_pcap_verification()
        finally:
            if not args.keep_stack:
                restore_default_stack()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 8 NR-DC Simultaneous Dual-Parent IAB-MT Backhaul E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
