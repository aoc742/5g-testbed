#!/usr/bin/env python3
"""Automated Live E2E Outdoor Mobility & Drift Resilience Suite for Duranta 5G NR UE.

Runs the full 5G SA stack (Intel Aether 5GC + OCUDU CU-CP/CU-UP/DU + ZMQ RF Broker + Duranta UE)
and validates COTS-grade resilience across 6 realistic outdoor RF stress scenarios:
  1. Static clean baseline (200-sample propagation delay ~= 2.6 km slant range)
  2. Coupled TCXO positive drift (+2.5 ppm LO = +8.72 kHz, +57.6 samp/s clock slip)
  3. Coupled TCXO negative drift (-2.5 ppm LO = -8.72 kHz, -57.6 samp/s clock slip)
  4. RFC-L2-003 120 km/h pass-by Doppler chirp (+389 Hz -> -389 Hz -> +389 Hz @ +/-120 Hz/s)
  5. RFC-L2-001 3GPP TDL-B 100 ns @ 70 Hz multipath fading + AWGN
  6. RFC-L3-001 6-second tunnel blackout -> RLF -> automatic re-attach under +1.5 ppm CFO
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
N6_PING_TARGET = "10.53.20.2"
BROKER_ADDR = "10.53.1.15"
BROKER_PORT = 5555
CARRIER_FREQ_HZ = 3489420000.0
RESULTS_PATH = WORKSPACE_ROOT / "logs" / "ue_outdoor_mobility_e2e_results.json"


@dataclass
class ManagedProcess:
    container: str
    proc_name: str
    cmd: list[str]
    popen: subprocess.Popen[str] | None = None
    output_tail: collections.deque[str] = field(default_factory=lambda: collections.deque(maxlen=600))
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
        try:
            for line in self.popen.stdout:
                with self._lock:
                    self.output_tail.append(line.rstrip("\r\n"))
        finally:
            self.popen.stdout.close()

    def exited(self) -> int | None:
        return None if self.popen is None else self.popen.poll()

    def tail_text(self, max_lines: int = 40) -> str:
        with self._lock:
            lines = list(self.output_tail)[-max_lines:]
        return "\n".join(lines) if lines else "<no stdout/stderr captured>"


def run_cmd(cmd: list[str], *, check: bool = True, timeout: float | None = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
        timeout=timeout,
    )


def du_ws_cmd(payload: dict) -> dict:
    """Send one JSON remote_control command to OCUDU DU WebSocket (10.53.1.12:8001) using stdlib only."""
    msg = json.dumps(payload, separators=(",", ":"))
    py = r'''
import base64, os, socket, struct, sys
host, port, body = "10.53.1.12", 8001, sys.argv[1].encode("utf-8")
s = socket.create_connection((host, port), timeout=5)
key = base64.b64encode(os.urandom(16)).decode()
req = (
    f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
    f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
)
s.sendall(req.encode())
buf = b""
while b"\r\n\r\n" not in buf:
    buf += s.recv(4096)
mask = os.urandom(4)
n = len(body)
if n < 126:
    hdr = bytes([0x81, 0x80 | n]) + mask
elif n < 65536:
    hdr = bytes([0x81, 0x80 | 126]) + struct.pack("!H", n) + mask
else:
    hdr = bytes([0x81, 0x80 | 127]) + struct.pack("!Q", n) + mask
masked = bytes(body[i] ^ mask[i & 3] for i in range(n))
s.sendall(hdr + masked)
def recvn(k):
    d = b""
    while len(d) < k:
        c = s.recv(k - len(d))
        if not c:
            raise RuntimeError("WS closed")
        d += c
    return d
h = recvn(2)
ln = h[1] & 0x7f
if ln == 126:
    ln = struct.unpack("!H", recvn(2))[0]
elif ln == 127:
    ln = struct.unpack("!Q", recvn(8))[0]
resp = recvn(ln).decode("utf-8", "replace")
s.close()
print(resp)
'''
    res = run_cmd(["docker", "exec", "duranta-ue", "python3", "-c", py, msg], check=True, timeout=15.0)
    return json.loads(res.stdout.strip())


def broker_cmd(payload: dict) -> dict:
    """Send a JSON control command to zmq-rf-broker:5555 via docker exec."""
    msg = json.dumps(payload, separators=(",", ":"))
    py = (
        "import socket,sys;"
        f"s=socket.create_connection(({BROKER_ADDR!r},{BROKER_PORT}),timeout=5);"
        "s.sendall((sys.argv[1]+'\\n').encode());"
        "f=s.makefile('r',encoding='utf-8');"
        "print(f.readline().strip());"
        "s.close()"
    )
    res = run_cmd(["docker", "exec", "duranta-ue", "python3", "-c", py, msg], check=True, timeout=15.0)
    line = res.stdout.strip()
    data = json.loads(line)
    if not data.get("ok", False):
        raise RuntimeError(f"Broker command failed: {payload} -> {data}")
    return data


def reset_broker_clean(delay_samples: int = 200) -> None:
    broker_cmd({"cmd": "set_node_clock", "node": "donor_du", "reset": True})
    broker_cmd({"cmd": "set_node_clock", "node": "duranta_ue", "reset": True})
    broker_cmd({"cmd": "set_noise", "node": "donor_du", "noise_dbfs": -200.0})
    broker_cmd({"cmd": "set_noise", "node": "duranta_ue", "noise_dbfs": -200.0})
    broker_cmd({"cmd": "set_impairment", "tx": "donor_du", "rx": "duranta_ue", "reset": True})
    broker_cmd({"cmd": "set_impairment", "tx": "duranta_ue", "rx": "donor_du", "reset": True})
    broker_cmd({"cmd": "set_bidir", "a": "donor_du", "b": "duranta_ue", "atten_db": 0.0, "delay_samples": delay_samples})


def cleanup_ran_and_ue() -> None:
    for container, pat in (
        ("duranta-ue", "nr-uesoftmodem"),
        ("ocudu-du", "odu"),
        ("ocudu-cu-up", "ocuup"),
        ("ocudu-cu-cp", "ocucp"),
    ):
        run_cmd(["docker", "exec", container, "bash", "-lc", f"pkill -SIGINT -f {pat} || true"], check=False)
    time.sleep(2.0)
    for container, pat in (
        ("duranta-ue", "nr-uesoftmodem"),
        ("ocudu-du", "odu"),
        ("ocudu-cu-up", "ocuup"),
        ("ocudu-cu-cp", "ocucp"),
    ):
        run_cmd(["docker", "exec", container, "bash", "-lc", f"pkill -SIGKILL -f {pat} || true"], check=False)


def wait_for(desc: str, predicate, timeout_s: float, poll_s: float = 0.5, procs: list[ManagedProcess] | None = None) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if procs:
            for p in procs:
                rc = p.exited()
                if rc is not None:
                    raise RuntimeError(f"{p.proc_name} exited unexpectedly (rc={rc}) while waiting for {desc}:\n{p.tail_text()}")
        if predicate():
            return
        time.sleep(poll_s)
    diag = ""
    if procs:
        diag = "\n".join(f"--- {p.proc_name} tail ---\n{p.tail_text(25)}" for p in procs)
    raise TimeoutError(f"Timed out after {timeout_s:.1f}s waiting for {desc}\n{diag}")


def has_sctp_estab(container: str, port: int) -> bool:
    res = run_cmd(["docker", "exec", container, "bash", "-lc", f"ss -Spn | grep -E 'ESTAB.*:{port}\\b'"], check=False)
    return res.returncode == 0 and bool(res.stdout.strip())


def has_tcp_listen(container: str, port: int) -> bool:
    res = run_cmd(["docker", "exec", container, "bash", "-lc", f"ss -ltn | grep -E ':{port}\\b'"], check=False)
    return res.returncode == 0 and bool(res.stdout.strip())


def get_ue_tun_ip() -> str | None:
    res = run_cmd(["docker", "exec", "duranta-ue", "bash", "-lc", "ip -4 -o addr show dev oaitun_ue1 2>/dev/null"], check=False)
    if res.returncode != 0:
        return None
    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", res.stdout)
    return m.group(1) if m else None


def run_ping(count: int, interval_s: float = 0.25, timeout_s: int = 2) -> dict:
    cmd = [
        "docker", "exec", "duranta-ue", "ping",
        "-I", "oaitun_ue1",
        "-c", str(count),
        "-i", f"{interval_s:.2f}",
        "-W", str(timeout_s),
        N6_PING_TARGET,
    ]
    res = run_cmd(cmd, check=False, timeout=count * (interval_s + timeout_s) + 15.0)
    out = res.stdout + "\n" + res.stderr
    tx = count
    rx = 0
    loss_pct = 100.0
    avg_rtt_ms = None
    m = re.search(r"(\d+)\s+packets transmitted,\s+(\d+)\s+received.*?([\d.]+)%\s+packet loss", out)
    if m:
        tx = int(m.group(1))
        rx = int(m.group(2))
        loss_pct = float(m.group(3))
    m_rtt = re.search(r"rtt min/avg/max/mdev = [\d.]+/([\d.]+)/", out)
    if m_rtt:
        avg_rtt_ms = float(m_rtt.group(1))
    return {
        "tx": tx,
        "rx": rx,
        "loss_pct": loss_pct,
        "avg_rtt_ms": avg_rtt_ms,
        "returncode": res.returncode,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Live E2E Outdoor Mobility Stress Test for Duranta 5G NR UE")
    parser.add_argument("--ue-config", default="/configs/ue_outdoor_mobile.conf", help="UE config inside duranta-ue")
    parser.add_argument("--skip-broker-restart", action="store_true", help="Do not restart zmq-rf-broker before running")
    args = parser.parse_args()

    results: dict = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ue_config": args.ue_config,
        "scenarios": [],
        "passed": False,
    }

    procs: list[ManagedProcess] = []
    try:
        print("[0/7] Cleaning stale RAN/UE processes and refreshing zmq-rf-broker with outdoor DSP...")
        cleanup_ran_and_ue()
        if not args.skip_broker_restart:
            run_cmd(["docker", "compose", "restart", "zmq-rf-broker"], check=True, timeout=90.0)
            wait_for(
                "zmq-rf-broker control port :5555",
                lambda: has_tcp_listen("zmq-rf-broker", BROKER_PORT),
                timeout_s=60.0,
            )
        # Verify new broker DSP commands are live
        status = broker_cmd({"cmd": "status"})
        if "lo_sign_convention" not in status:
            raise RuntimeError("zmq-rf-broker is not running the outdoor mobility DSP build (missing lo_sign_convention)")
        reset_broker_clean(delay_samples=15)
        print(f"      Broker online: sample_rate_hz={status.get('sample_rate_hz')}, lo_sign_convention={status.get('lo_sign_convention')}")

        print("[1/7] Starting OCUDU split RAN (CU-CP -> CU-UP -> DU) and Duranta outdoor mobile UE...")
        cu_cp = ManagedProcess("ocudu-cu-cp", "ocucp", ["docker", "exec", "ocudu-cu-cp", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"])
        cu_cp.start()
        procs.append(cu_cp)
        wait_for("CU-CP N2 NGAP to Aether AMF (:38412)", lambda: has_sctp_estab("ocudu-cu-cp", 38412), timeout_s=30.0, procs=procs)

        cu_up = ManagedProcess("ocudu-cu-up", "ocuup", ["docker", "exec", "ocudu-cu-up", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"])
        cu_up.start()
        procs.append(cu_up)
        wait_for("CU-UP E1AP to CU-CP (:38462)", lambda: has_sctp_estab("ocudu-cu-up", 38462), timeout_s=30.0, procs=procs)

        du = ManagedProcess(
            "ocudu-du",
            "odu",
            [
                "docker", "exec", "ocudu-du", "bash", "-lc",
                "stdbuf -oL -eL /workspace/ocudu-build/apps/du/odu -c /configs/du_zmq_outdoor_mobility.yml",
            ],
        )
        du.start()
        procs.append(du)
        wait_for("DU F1AP to CU-CP (:38472)", lambda: has_sctp_estab("ocudu-du", 38472), timeout_s=30.0, procs=procs)
        wait_for("DU ZMQ TX listener (:4556)", lambda: has_tcp_listen("ocudu-du", 4556), timeout_s=30.0, procs=procs)
        wait_for("DU remote_control WS (:8001)", lambda: has_tcp_listen("ocudu-du", 8001), timeout_s=15.0, procs=procs)
        aj_resp = du_ws_cmd({"cmd": "antijam_notch_set", "cell_index": 0, "mode": "disabled"})
        print(f"      DU anti-jam PRB notching disabled for mobility test: {aj_resp}")

        ue = ManagedProcess(
            "duranta-ue",
            "nr-uesoftmodem",
            [
                "docker", "exec", "duranta-ue", "bash", "-lc",
                f"cd /workspace/duranta-build && LD_LIBRARY_PATH=/workspace/duranta-build "
                f"/workspace/duranta-build/nr-uesoftmodem -O {args.ue_config} "
                f"> /logs/duranta/ue_outdoor_mobility.log 2>&1",
            ],
        )
        ue.start()
        procs.append(ue)
        wait_for("Duranta UE PDU session IP on oaitun_ue1", lambda: get_ue_tun_ip() is not None, timeout_s=60.0, procs=procs)
        ue_ip = get_ue_tun_ip()
        print(f"      UE attached cleanly! oaitun_ue1 IP = {ue_ip}")

        def record_scenario(name: str, passed: bool, metrics: dict) -> None:
            status_str = "PASS" if passed else "FAIL"
            print(f"      [{status_str}] {name}: {json.dumps(metrics)}")
            results["scenarios"].append({"name": name, "passed": passed, "metrics": metrics})
            if not passed:
                raise RuntimeError(f"Scenario failed: {name} -> {metrics}")

        # Scenario 1: Static Clean Baseline (delay=15 samples ~= 200 m outdoor slant range, inside PRACH B4 CP)
        print("[2/7] Scenario 1: Static Clean Outdoor Baseline (delay=15 samples ~= 200 m)...")
        p1 = run_ping(10, interval_s=0.2)
        record_scenario("S1_static_baseline_200m", p1["loss_pct"] == 0.0 and ue.exited() is None, p1)

        # Scenario 2: Coupled TCXO Positive Drift (+2.5 ppm LO = +8.72 kHz, +57.6 samp/s clock slip)
        print("[3/7] Scenario 2: Coupled TCXO Positive Drift (+2.5 ppm = +8.72 kHz LO, +57.6 samp/s slip)...")
        # Ramp CFO smoothly in 4 steps to simulate realistic TCXO thermal drift + verify full +2.5 ppm hold
        for ppm in (0.6, 1.2, 1.8, 2.5):
            broker_cmd({
                "cmd": "set_node_clock",
                "node": "duranta_ue",
                "cfo_ppm": ppm,
                "carrier_freq_hz": CARRIER_FREQ_HZ,
                "sample_clock_ppm": ppm,
            })
            time.sleep(0.6)
        p2 = run_ping(20, interval_s=0.3)
        st2 = broker_cmd({"cmd": "status"})
        record_scenario(
            "S2_tcxo_positive_2p5ppm",
            p2["loss_pct"] <= 5.0 and ue.exited() is None,
            {**p2, "ppm": 2.5, "lo_cfo_hz": round(2.5e-6 * CARRIER_FREQ_HZ, 1), "sample_slip_sps": round(2.5e-6 * 23.04e6, 2), "mix_blocks": st2.get("mix_blocks")},
        )

        # Scenario 3: Coupled TCXO Negative Drift (-2.5 ppm LO = -8.72 kHz, -57.6 samp/s clock slip)
        print("[4/7] Scenario 3: Coupled TCXO Negative Drift (-2.5 ppm = -8.72 kHz LO, -57.6 samp/s slip)...")
        for ppm in (1.5, 0.5, -0.5, -1.5, -2.5):
            broker_cmd({
                "cmd": "set_node_clock",
                "node": "duranta_ue",
                "cfo_ppm": ppm,
                "carrier_freq_hz": CARRIER_FREQ_HZ,
                "sample_clock_ppm": ppm,
            })
            time.sleep(0.6)
        p3 = run_ping(20, interval_s=0.3)
        record_scenario(
            "S3_tcxo_negative_2p5ppm",
            p3["loss_pct"] <= 5.0 and ue.exited() is None,
            {**p3, "ppm": -2.5, "lo_cfo_hz": round(-2.5e-6 * CARRIER_FREQ_HZ, 1), "sample_slip_sps": round(-2.5e-6 * 23.04e6, 2)},
        )

        # Scenario 4: RFC-L2-003 120 km/h Pass-By Doppler Chirp (+389 Hz -> -389 Hz -> +389 Hz @ +/-120 Hz/s)
        print("[5/7] Scenario 4: RFC-L2-003 120 km/h Pass-By Doppler Chirp (+389 Hz -> -389 Hz -> +389 Hz)...")
        for ppm in (-1.5, -0.5, 0.0):
            broker_cmd({
                "cmd": "set_node_clock",
                "node": "duranta_ue",
                "cfo_ppm": ppm,
                "carrier_freq_hz": CARRIER_FREQ_HZ,
                "sample_clock_ppm": ppm,
            })
            time.sleep(0.5)
        for tx, rx in (("donor_du", "duranta_ue"), ("duranta_ue", "donor_du")):
            broker_cmd({
                "cmd": "set_impairment",
                "tx": tx,
                "rx": rx,
                "doppler_hz": 389.0,
                "doppler_accel_hz_s": -120.0,
                "doppler_min_hz": -389.0,
                "doppler_max_hz": 389.0,
            })
        p4_down = run_ping(15, interval_s=0.35)
        for tx, rx in (("donor_du", "duranta_ue"), ("duranta_ue", "donor_du")):
            broker_cmd({
                "cmd": "set_impairment",
                "tx": tx,
                "rx": rx,
                "doppler_accel_hz_s": 120.0,
            })
        p4_up = run_ping(15, interval_s=0.35)
        tot_tx = p4_down["tx"] + p4_up["tx"]
        tot_rx = p4_down["rx"] + p4_up["rx"]
        tot_loss = 100.0 * (tot_tx - tot_rx) / tot_tx
        record_scenario(
            "S4_doppler_chirp_120kmh",
            tot_loss <= 5.0 and ue.exited() is None,
            {"tx": tot_tx, "rx": tot_rx, "loss_pct": round(tot_loss, 2), "down_sweep": p4_down, "up_sweep": p4_up},
        )

        # Scenario 5: RFC-L3-001 Deep Shadow Fade (6s Tunnel Blackout -> RLF -> Auto Re-Attach under +1.5 ppm CFO)
        print("[6/7] Scenario 5: RFC-L3-001 6-Second Tunnel Blackout -> RLF -> Auto Re-Attach under +1.5 ppm CFO...")
        reset_broker_clean(delay_samples=15)
        broker_cmd({"cmd": "cut_link", "a": "donor_du", "b": "duranta_ue"})
        t_cut = time.monotonic()
        time.sleep(6.0)
        # Restore RF link with active +1.5 ppm TCXO CFO (+5.23 kHz) to verify cold re-acquisition under CFO!
        broker_cmd({
            "cmd": "set_node_clock",
            "node": "duranta_ue",
            "cfo_ppm": 1.5,
            "carrier_freq_hz": CARRIER_FREQ_HZ,
            "sample_clock_ppm": 1.5,
        })
        broker_cmd({"cmd": "set_bidir", "a": "donor_du", "b": "duranta_ue", "atten_db": 0.0, "delay_samples": 15})
        t_restore = time.monotonic()

        recovered = False
        recovery_s = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if ue.exited() is not None:
                raise RuntimeError(f"Duranta UE crashed during RLF recovery (rc={ue.exited()})")
            probe = run_ping(2, interval_s=0.25, timeout_s=1)
            if probe["rx"] >= 2:
                recovered = True
                recovery_s = round(time.monotonic() - t_restore, 2)
                break
            time.sleep(0.5)

        p5_rlf = run_ping(10, interval_s=0.25) if recovered else {"tx": 10, "rx": 0, "loss_pct": 100.0, "avg_rtt_ms": None}
        record_scenario(
            "S5_blackout_rlf_auto_reattach_1p5ppm",
            recovered and p5_rlf["loss_pct"] == 0.0 and ue.exited() is None,
            {
                **p5_rlf,
                "blackout_s": round(t_restore - t_cut, 2),
                "recovery_s": recovery_s,
                "cfo_ppm_during_reattach": 1.5,
                "lo_cfo_hz": round(1.5e-6 * CARRIER_FREQ_HZ, 1),
            },
        )

        # Scenario 6: RFC-L2-001 3GPP TDL-B 100 ns @ 70 Hz Multipath Fading + AWGN (with +1.5 ppm TCXO STILL active!)
        # NOTE: Do NOT teleport frac_delay_samples while connected; engage TDL-B + AWGN in-place.
        print("[7/7] Scenario 6: RFC-L2-001 3GPP TDL-B 100 ns @ 70 Hz Multipath Fading + AWGN (+1.5 ppm TCXO active)...")
        for tx, rx, seed in (("donor_du", "duranta_ue", 42), ("duranta_ue", "donor_du", 99)):
            broker_cmd({
                "cmd": "set_impairment",
                "tx": tx,
                "rx": rx,
                "doppler_hz": 0.0,
                "doppler_accel_hz_s": 0.0,
                "fading": "TDL_B",
                "ds_ns": 100.0,
                "max_doppler_hz": 70.0,
                "seed": seed,
            })
        broker_cmd({"cmd": "set_noise", "node": "duranta_ue", "noise_dbfs": -55.0})
        time.sleep(1.0)
        p6_tdl = run_ping(20, interval_s=0.3)
        record_scenario(
            "S6_tdl_b_70hz_fading_awgn_plus_tcxo",
            p6_tdl["loss_pct"] <= 10.0 and ue.exited() is None,
            {**p6_tdl, "fading": "TDL_B", "ds_ns": 100.0, "max_doppler_hz": 70.0, "noise_dbfs": -55.0, "tcxo_ppm": 1.5},
        )

        results["passed"] = True
        print("\n=== ALL 6 OUTDOOR MOBILITY E2E SCENARIOS PASSED ===")
        return 0
    finally:
        try:
            reset_broker_clean(delay_samples=0)
        except Exception:
            pass
        cleanup_ran_and_ue()
        RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        RESULTS_PATH.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"Results written to {RESULTS_PATH}")


if __name__ == "__main__":
    sys.exit(main())
