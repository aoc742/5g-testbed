#!/usr/bin/env python3
"""Automated Phase 9 OTA Timing Alignment, RT Hardening & TS 33.501 IPsec E2E Runner.

Verifies (REQ-IAB-OTA-001, REQ-IAB-RF-001, REQ-IAB-SEC-001) over docker-compose.iab-phase9.yml:
  Stage A (TS 33.501 NDS/IP IPsec + E1AP Proc 28):
    - Brings up 8-container Phase 9 stack (zero SYS_NICE; ipsec_enabled=true; NETLINK_XFRM).
    - Verifies E1AP Proc 28 IABPSKNotification, ip xfrm state/policy (rfc4106(gcm(aes)))
      on ocudu-cu-cp, ocudu-cu-up, and iab-mt-1, and live ESP (proto 50) captures.
    - Verifies Access-UE-1 attachment (oaitun_ue1), 0% loss ICMP ping, and iperf3 TCP/UDP
      over ESP-encrypted F1-C (SCTP) & F1-U (GTP-U).
  Stage B (OTA Timing Alignment Closed Loop via ZMQ Skew):
    - Injects propagation delay (delay_samples=24, ~1.04 us at 23.04 Msps) on
      donor_du <-> iab_mt_1 in zmq-rf-broker while running active traffic.
    - Verifies Donor-DU emits TIMING_DELTA MAC CE (eLCID 255 / mac-nr.lcid == 34),
      IAB-MT-1 emits IAB_IPC_MSG_TIMING_SYNC, and IAB-DU-1 lower_phy applies
      sfn0_fine_offset_samples converging residual error < +/-1.5 us with 0 late-TX
      deadlines and BAP p99 forwarding latency < 200 us.
  PCAP Gate:
    - Runs scripts/verify_iab_pcap.py --profile phase9-ota-sec --allow-lab-open5gs.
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
from pathlib import Path
from typing import Callable

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_PHASE9_FILE = WORKSPACE_ROOT / "docker-compose.iab-phase9.yml"
COMPOSE_DEFAULT_FILE = WORKSPACE_ROOT / "docker-compose.yml"
PCAP_DIR = WORKSPACE_ROOT / "pcaps"
OCUDU_LOG_DIR = WORKSPACE_ROOT / "logs" / "ocudu"
DURANTA_LOG_DIR = WORKSPACE_ROOT / "logs" / "duranta"
AMF_LOG_PATH = WORKSPACE_ROOT / "logs" / "open5gs" / "amf.log"

RAN_UE_CONTAINERS: tuple[tuple[str, str], ...] = (
    ("access-ue-1", "nr-uesoftmodem"),
    ("iab-du-1", "odu"),
    ("iab-mt-1", "nr-uesoftmodem"),
    ("ocudu-du", "odu"),
    ("ocudu-cu-up", "ocuup"),
    ("ocudu-cu-cp", "ocucp"),
)

DONOR_TUN_IFACE = "ocudubap0"
DONOR_TUN_IP = "10.53.3.1"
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
    output_tail: collections.deque[str] = field(default_factory=lambda: collections.deque(maxlen=25000))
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


def bring_up_phase9_stack() -> None:
    print("[1/10] Starting Phase 9 stack (docker-compose.iab-phase9.yml, zero SYS_NICE)...")
    PCAP_DIR.mkdir(parents=True, exist_ok=True)
    OCUDU_LOG_DIR.mkdir(parents=True, exist_ok=True)
    DURANTA_LOG_DIR.mkdir(parents=True, exist_ok=True)

    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_PHASE9_FILE), "up", "-d", "--remove-orphans"],
        check=False,
        timeout_s=120.0,
    )
    if res.returncode != 0:
        raise RuntimeError(f"docker compose -f {COMPOSE_PHASE9_FILE.name} up failed:\n{res.stderr.strip()}")

    wait_compose_healthy(
        COMPOSE_PHASE9_FILE,
        healthy_services=("open5gs", "zmq-rf-broker"),
        running_services=("ocudu-cu-cp", "ocudu-cu-up", "ocudu-du", "iab-mt-1", "iab-du-1", "access-ue-1"),
        timeout_s=90.0,
    )

    sctp_res = run_cmd(["docker", "exec", "open5gs", "checksctp"], check=False)
    sctp_output = f"{sctp_res.stdout}\n{sctp_res.stderr}"
    if sctp_res.returncode != 0 or "SCTP supported" not in sctp_output:
        raise RuntimeError(f"SCTP check failed in open5gs: {sctp_output.strip()}")

    for c in ("ocudu-du", "iab-mt-1", "access-ue-1"):
        if run_cmd(["docker", "exec", c, "test", "-c", "/dev/net/tun"], check=False).returncode != 0:
            raise RuntimeError(f"/dev/net/tun missing inside '{c}'.")

    for c, tool in (("open5gs", "iperf3"), ("access-ue-1", "iperf3"), ("ocudu-cu-cp", "tcpdump"), ("ocudu-cu-up", "tcpdump")):
        if run_cmd(["docker", "exec", c, "which", tool], check=False).returncode != 0:
            raise RuntimeError(f"Required tool '{tool}' missing inside '{c}'.")

    print("  OK: Phase 9 stack healthy; SCTP, /dev/net/tun, iperf3, and tcpdump verified.")


def restore_default_stack() -> None:
    print("  Restoring default 5-container compose stack (docker-compose.yml)...")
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
        print("  Stopping RAN/UE processes and tcpdump captures cleanly to flush logs and PCAPs...")
    for c in ("ocudu-cu-cp", "ocudu-cu-up"):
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
    for c in ("ocudu-cu-cp", "ocudu-cu-up", "iab-mt-1"):
        run_cmd(["docker", "exec", c, "ip", "xfrm", "state", "flush"], check=False)
        run_cmd(["docker", "exec", c, "ip", "xfrm", "policy", "flush"], check=False)


def restart_zmq_rf_broker(timeout_s: float = 60.0) -> None:
    print("  Restarting zmq-rf-broker (Phase 9 4-node matrix)...")
    res = run_cmd(["docker", "compose", "-f", str(COMPOSE_PHASE9_FILE), "restart", "zmq-rf-broker"], check=False, timeout_s=90.0)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart zmq-rf-broker failed: {res.stderr.strip()}")
    wait_compose_healthy(COMPOSE_PHASE9_FILE, ("zmq-rf-broker",), (), timeout_s=timeout_s)
    print("  OK: zmq-rf-broker restarted and healthy.")


def provision_dual_subscribers() -> None:
    print("  Provisioning dual subscribers in Open5GS (001010123456780, 001010123456781)...")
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


def prepare_clean_state() -> None:
    print("[2/10] Stopping stale processes, flushing xfrm, clearing PCAPs/logs/IPC sockets...")
    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)
    for c in ("ocudu-cu-cp", "ocudu-cu-up"):
        stop_container_process(c, "tcpdump", timeout_s=3.0)
    run_cmd(["docker", "exec", "open5gs", "pkill", "-KILL", "-x", "iperf3"], check=False)
    run_cmd(["docker", "exec", "iab-mt-1", "rm", "-rf", "/run/iab-ipc/iab_ctrl.sock"], check=False)
    flush_xfrm_state_and_policy()

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "ocudu-cu-cp", "/pcaps")
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "ocudu-cu-cp", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "iab-mt-1", "/logs/duranta")
    run_cmd(["docker", "exec", "iab-mt-1", "chmod", "0777", "/logs/duranta"], check=False)
    print(f"  Cleared {n_pcaps} PCAP(s), {n_ocudu_logs} OCUDU log(s), {n_duranta_logs} Duranta log(s).")
    restart_zmq_rf_broker()
    provision_dual_subscribers()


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


def count_occurrences(path: Path, needle: str) -> int:
    if not path.exists():
        return 0
    try:
        return path.read_text(encoding="utf-8", errors="replace").count(needle)
    except OSError:
        return 0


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


def extract_all_ipv4(container: str, iface: str, prefix_regex: str) -> list[str]:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return []
    return re.findall(rf"\binet\s+({prefix_regex})/\d+", res.stdout)


def extract_ipv4(container: str, iface: str, prefix_regex: str) -> str | None:
    ips = extract_all_ipv4(container, iface, prefix_regex)
    return ips[0] if ips else None


def socket_exists(container: str, path: str) -> bool:
    return run_cmd(["docker", "exec", container, "test", "-S", path], check=False).returncode == 0


def resolve_iface_by_ip(container: str, ip_addr: str) -> str:
    res = run_cmd(["docker", "exec", container, "ip", "-o", "-4", "addr", "show", "to", ip_addr], check=True)
    parts = res.stdout.strip().split()
    if len(parts) < 2:
        raise RuntimeError(f"Could not find interface for {ip_addr} inside {container}: {res.stdout.strip()}")
    return parts[1]


def start_esp_captures() -> None:
    cucp_if = resolve_iface_by_ip("ocudu-cu-cp", "10.53.1.10")
    cuup_if = resolve_iface_by_ip("ocudu-cu-up", "10.53.2.11")
    run_cmd(
        ["docker", "exec", "-d", "ocudu-cu-cp", "tcpdump", "-i", cucp_if, "-U", "-w", "/pcaps/cu_cp_esp.pcap", "proto", "50"],
        check=True,
    )
    run_cmd(
        ["docker", "exec", "-d", "ocudu-cu-up", "tcpdump", "-i", cuup_if, "-U", "-w", "/pcaps/cu_up_esp.pcap", "proto", "50"],
        check=True,
    )
    print(f"  Started live ESP (proto 50) tcpdump on ocudu-cu-cp:{cucp_if} and ocudu-cu-up:{cuup_if}.")


def configure_donor_routes_and_sysctls() -> None:
    run_cmd(["docker", "exec", "ocudu-cu-cp", "ip", "route", "replace", "10.53.3.0/24", "via", "10.53.1.12"], check=True)
    run_cmd(["docker", "exec", "ocudu-cu-up", "ip", "route", "replace", "10.53.3.0/24", "via", "10.53.2.12"], check=True)


def configure_donor_du_sysctls() -> None:
    run_cmd(
        [
            "docker",
            "exec",
            "ocudu-du",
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


def configure_iab_node_host_routes(f1c_ip: str, f1u_ip: str) -> None:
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
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.1.10/32", "via", DONOR_TUN_IP, "dev", UE_TUN_IFACE, "src", f1c_ip],
        check=True,
    )
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.2.11/32", "via", DONOR_TUN_IP, "dev", UE_TUN_IFACE, "src", f1u_ip],
        check=True,
    )
    r_cucp = run_cmd(["docker", "exec", "iab-mt-1", "ip", "route", "get", "10.53.1.10"], check=True)
    if f"dev {UE_TUN_IFACE}" not in r_cucp.stdout or f"src {f1c_ip}" not in r_cucp.stdout:
        raise RuntimeError(f"Expected 10.53.1.10 via {UE_TUN_IFACE} src {f1c_ip}, got: {r_cucp.stdout.strip()}")


def verify_xfrm_installed(container: str, expected_src_dst_substrings: tuple[str, ...]) -> None:
    st = run_cmd(["docker", "exec", container, "ip", "xfrm", "state"], check=True)
    pol = run_cmd(["docker", "exec", container, "ip", "xfrm", "policy"], check=True)
    if "rfc4106(gcm(aes))" not in st.stdout or "mode tunnel" not in st.stdout:
        raise RuntimeError(f"{container}: expected active rfc4106(gcm(aes)) tunnel SA in `ip xfrm state`, got:\n{st.stdout}")
    for sub in expected_src_dst_substrings:
        if sub not in st.stdout or sub not in pol.stdout:
            raise RuntimeError(f"{container}: missing '{sub}' in xfrm state/policy.\nState:\n{st.stdout}\nPolicy:\n{pol.stdout}")
    print(f"  OK: {container} ip xfrm state & policy active (rfc4106(gcm(aes)) tunnel, endpoints {expected_src_dst_substrings}).")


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
        raise RuntimeError(f"{container}: failed to parse ESP counters from `ip -s xfrm state`:\n{st.stdout}")
    return counters


def verify_xfrm_counter_increments(before_map: dict[str, dict[str, tuple[int, int]]]) -> None:
    for container, before in before_map.items():
        after = get_xfrm_sa_counters(container)
        total_delta_bytes = 0
        total_delta_pkts = 0
        active_sas = 0
        for sa_key, (b_after, p_after) in after.items():
            b_before, p_before = before.get(sa_key, (0, 0))
            db = b_after - b_before
            dp = p_after - p_before
            if dp > 0 and db > 0:
                active_sas += 1
                total_delta_bytes += db
                total_delta_pkts += dp
        if total_delta_pkts <= 0 or total_delta_bytes <= 0:
            raise RuntimeError(
                f"{container}: Stage A ESP xfrm SA counters did not increment (before={before}, after={after})."
            )
        print(
            f"  OK: {container} ip -s xfrm state counters incremented "
            f"(+{total_delta_pkts} pkts, +{total_delta_bytes} bytes across {active_sas}/{len(after)} ESP SAs)."
        )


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
    res = run_cmd(["docker", "exec", "ocudu-cu-cp", "python3", "-c", py_cmd], check=True)
    resp = json.loads(res.stdout.strip())
    if not resp.get("ok"):
        raise RuntimeError(f"Broker command {payload} failed: {resp}")
    return resp


def verify_broker_rf_isolation() -> None:
    status = broker_cmd({"cmd": "status"})
    nodes = {n["name"]: n for n in status.get("nodes", [])}
    for req_node in ("donor_du", "iab_mt_1", "iab_du_1", "access_ue_1"):
        if req_node not in nodes or not nodes[req_node].get("attached"):
            raise RuntimeError(f"Expected broker node '{req_node}' attached, got: {nodes.get(req_node)}")
    active_pairs = {(l["tx"], l["rx"]) for l in status.get("links", [])}
    if ("donor_du", "access_ue_1") in active_pairs or ("access_ue_1", "donor_du") in active_pairs:
        raise RuntimeError(f"RF isolation failure: donor_du <-> access_ue_1 is unmuted: {active_pairs}")
    print("  OK: ZMQ RF broker verified (4 nodes attached; donor_du <-> access_ue_1 muted).")


def wait_pdu_session_user_plane_ready(timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        probe = run_cmd(
            ["docker", "exec", "access-ue-1", "ping", "-I", ACCESS_TUN_IFACE, "-c", "1", "-W", "3", "10.45.0.1"],
            check=False,
        )
        if probe.returncode == 0:
            return
        time.sleep(0.5)
    raise TimeoutError("Timed out waiting for Access-UE-1 UPF/CU-UP PDU session data plane readiness.")


def run_ping_and_parse_avg_rtt(label: str, count: int = 8) -> float:
    ping_cmd = f"ip -4 addr show {ACCESS_TUN_IFACE} && ping -I {ACCESS_TUN_IFACE} -s 1400 -c {count} -W 5 10.45.0.1"
    ping_res = run_cmd(["docker", "exec", "access-ue-1", "bash", "-lc", ping_cmd], check=False, timeout_s=60.0)
    print(ping_res.stdout.rstrip())
    if ping_res.returncode != 0 or not re.search(r"\b0(?:\.0+)?%\s+packet loss", ping_res.stdout):
        raise RuntimeError(f"{label} failed (rc={ping_res.returncode}): {ping_res.stdout.strip()} {ping_res.stderr.strip()}")
    m = re.search(r"min/avg/max/(?:mdev|stddev)\s*=\s*[\d.]+/([\d.]+)/[\d.]+", ping_res.stdout)
    avg_ms = float(m.group(1)) if m else 0.0
    print(f"  OK: {label} passed ({count}/{count}, 0% loss, avg RTT = {avg_ms:.2f} ms).")
    return avg_ms


def run_stage_a_ipsec_data_plane(access_ue_ip: str, xfrm_before: dict[str, dict[str, tuple[int, int]]]) -> None:
    print("[7/10] Stage A: Running ESP-encrypted F1-C/F1-U ping + iperf3 proof...")
    wait_pdu_session_user_plane_ready()
    run_ping_and_parse_avg_rtt("Stage A IPsec ESP ICMP ping", count=8)

    def start_srv(port: int) -> subprocess.Popen[str]:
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
            res = run_cmd(["docker", "exec", "open5gs", "ss", "-ltn"], check=False)
            if f":{port}" in res.stdout:
                return srv
            time.sleep(0.2)
        srv.kill()
        srv.wait()
        raise TimeoutError(f"Timed out waiting for iperf3 server on open5gs:{port}.")

    run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
    time.sleep(0.2)
    srv_tcp = start_srv(5201)
    srv_udp: subprocess.Popen[str] | None = None
    try:
        tcp_res = run_cmd(
            ["docker", "exec", "access-ue-1", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5201", "-t", "5", "-J"],
            check=False,
            timeout_s=45.0,
        )
        if tcp_res.returncode != 0:
            raise RuntimeError(f"iperf3 TCP failed: {tcp_res.stderr.strip()} {tcp_res.stdout.strip()}")
        tcp_json = json.loads(tcp_res.stdout)
        tcp_bps = float(
            tcp_json.get("end", {}).get("sum_received", {}).get("bits_per_second")
            or tcp_json.get("end", {}).get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        tcp_mbps = tcp_bps / 1e6
        print(f"  iperf3 TCP throughput over ESP: {tcp_mbps:.2f} Mbps")
        if tcp_mbps <= 0.3:
            raise RuntimeError(f"iperf3 TCP throughput {tcp_mbps:.2f} Mbps <= 0.3 Mbps minimum.")

        time.sleep(0.5)
        srv_udp = start_srv(5202)
        udp_res = run_cmd(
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
                "5202",
                "-u",
                "-b",
                "2M",
                "-t",
                "5",
                "-J",
            ],
            check=False,
            timeout_s=45.0,
        )
        if udp_res.returncode != 0:
            raise RuntimeError(f"iperf3 UDP failed: {udp_res.stderr.strip()} {udp_res.stdout.strip()}")
        udp_json = json.loads(udp_res.stdout)
        udp_end = udp_json.get("end", {})
        udp_bps = float(
            udp_end.get("sum_received", {}).get("bits_per_second")
            or udp_end.get("sum", {}).get("bits_per_second")
            or udp_end.get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        udp_mbps = udp_bps / 1e6
        print(f"  iperf3 UDP throughput over ESP: {udp_mbps:.2f} Mbps")
        if udp_mbps <= 0.3:
            raise RuntimeError(f"iperf3 UDP throughput {udp_mbps:.2f} Mbps <= 0.3 Mbps minimum.")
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

    for container, proc_name in RAN_UE_CONTAINERS:
        if not is_proc_running(container, proc_name):
            raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during Stage A ESP transfer.")
    verify_xfrm_counter_increments(xfrm_before)
    print("  OK: Stage A IPsec ESP data-plane verified with zero process crashes.")


def run_stage_b_timing_skew_loop(delay_samples: int) -> None:
    print(f"[8/10] Stage B: Ramping ZMQ RF delay_samples 0 -> {delay_samples} (~{delay_samples * 1e6 / SAMPLE_RATE_HZ:.2f} us) on donor_du <-> iab_mt_1...")
    step = 2
    steps = list(range(step, delay_samples + 1, step)) if delay_samples > 0 else [0]
    if steps[-1] != delay_samples:
        steps.append(delay_samples)
    for d in steps:
        broker_cmd(
            {
                "cmd": "set_bidir",
                "a": "donor_du",
                "b": "iab_mt_1",
                "atten_db": 0.0,
                "delay_samples": d,
            }
        )
        # Keep UL traffic flowing within each step so Donor-DU measures N_TA above UL SINR threshold
        # and emits TA_CMD + TIMING_DELTA -> IAB-MT TIMING_SYNC -> IAB-DU sfn0_fine_offset.
        run_cmd(
            ["docker", "exec", "access-ue-1", "ping", "-I", "oaitun_ue1", "-c", "2", "-i", "0.25", "-W", "2", "10.45.0.1"],
            check=False,
            timeout_s=10.0,
        )
    time.sleep(1.0)
    # Drive UL/DL scheduling at final skew across several TA measurement windows and verify post-skew ping.
    run_ping_and_parse_avg_rtt("Stage B Post-Skew Timing-Aligned ICMP ping", count=10)
    time.sleep(2.0)

    for container, proc_name in RAN_UE_CONTAINERS:
        if not is_proc_running(container, proc_name):
            raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during Stage B timing skew.")
    print("  OK: Stage B ZMQ skew closed-loop ping passed with zero crashes.")


def build_processes(*, gdb_ue: bool = False) -> tuple[ManagedProcess, ...]:
    cu_cp = ManagedProcess(
        "ocudu-cu-cp",
        "ocucp",
        [
            "docker",
            "exec",
            "ocudu-cu-cp",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/cu_cp/ocucp",
            "-c",
            "/configs/cu_cp_iab_sec.yml",
            "--cu_cp.iab.iab_allow_unauth_open5gs=true",
        ],
    )
    cu_up = ManagedProcess(
        "ocudu-cu-up",
        "ocuup",
        [
            "docker",
            "exec",
            "ocudu-cu-up",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/cu_up/ocuup",
            "-c",
            "/configs/cu_up_iab_sec.yml",
        ],
    )
    donor_du = ManagedProcess(
        "ocudu-du",
        "odu",
        [
            "docker",
            "exec",
            "ocudu-du",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/du/odu",
            "-c",
            "/configs/du_zmq_iab_donor_sec.yml",
        ],
    )

    ue_bin = (
        "/workspace/duranta-build/nr-uesoftmodem "
        "-O /configs/ue_iab_mt_sec_zmq.conf --iab-mt --iab-ipc-uds /run/iab-ipc/iab_ctrl.sock"
    )
    if gdb_ue:
        ue_launch = (
            "cd /workspace/duranta-build && "
            "export LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} && "
            "if command -v gdb >/dev/null 2>&1; then "
            "exec gdb -batch -return-child-result "
            "-ex 'set pagination off' "
            "-ex 'handle SIGPIPE nostop noprint pass' "
            "-ex 'handle SIGUSR1 nostop noprint pass' "
            "-ex 'handle SIGUSR2 nostop noprint pass' "
            "-ex 'run' -ex 'bt' -ex 'thread apply all bt' "
            f"--args {ue_bin}; "
            "else "
            f"exec stdbuf -oL -eL {ue_bin}; "
            "fi"
        )
    else:
        ue_launch = (
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            f"stdbuf -oL -eL {ue_bin}"
        )

    iab_mt = ManagedProcess(
        "iab-mt-1",
        "nr-uesoftmodem",
        ["docker", "exec", "iab-mt-1", "bash", "-lc", ue_launch],
        log_path=DURANTA_LOG_DIR / "iab_mt_1.log",
    )
    iab_du = ManagedProcess(
        "iab-du-1",
        "odu",
        [
            "docker",
            "exec",
            "iab-du-1",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/du/odu",
            "-c",
            "/configs/du_zmq_iab_hop1_sec.yml",
        ],
    )
    access_ue = ManagedProcess(
        "access-ue-1",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "access-ue-1",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_access_iab_hop1_zmq.conf",
        ],
        log_path=DURANTA_LOG_DIR / "access_ue_1.log",
    )
    return cu_cp, cu_up, donor_du, iab_mt, iab_du, access_ue


def read_tail(path: Path, max_lines: int = 40) -> str:
    if not path.exists():
        return f"<missing: {path}>"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:]) if lines else f"<empty: {path}>"
    except OSError as exc:
        return f"<unreadable {path}: {exc}>"


def print_diagnostic_tails(procs: list[ManagedProcess]) -> None:
    print("\n=== Phase 9 Diagnostic Log Tails ===", file=sys.stderr)
    for label, path in (
        ("logs/ocudu/cu_cp.log", OCUDU_LOG_DIR / "cu_cp.log"),
        ("logs/ocudu/cu_up.log", OCUDU_LOG_DIR / "cu_up.log"),
        ("logs/ocudu/du.log", OCUDU_LOG_DIR / "du.log"),
        ("logs/ocudu/du_hop1.log", OCUDU_LOG_DIR / "du_hop1.log"),
    ):
        print(f"--- {label} (last 30 lines) ---", file=sys.stderr)
        print(read_tail(path, max_lines=30), file=sys.stderr)
    for proc in procs:
        print(f"--- {proc.container} stdout/stderr (last 30 lines) ---", file=sys.stderr)
        print(proc.tail_text(max_lines=30), file=sys.stderr)


def verify_flushed_phase9_logs(delay_samples: int) -> None:
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"
    du_hop1_log = OCUDU_LOG_DIR / "du_hop1.log"
    mt_log = DURANTA_LOG_DIR / "iab_mt_1.log"

    for path in (cu_cp_log, cu_up_log, du_log, du_hop1_log, mt_log):
        if not path.is_file():
            raise RuntimeError(f"Missing flushed log: {path}")

    cu_cp_txt = cu_cp_log.read_text(encoding="utf-8", errors="replace")
    cu_up_txt = cu_up_log.read_text(encoding="utf-8", errors="replace")
    du_txt = du_log.read_text(encoding="utf-8", errors="replace")
    du_hop1_txt = du_hop1_log.read_text(encoding="utf-8", errors="replace")
    mt_txt = mt_log.read_text(encoding="utf-8", errors="replace")

    if "F1SetupResponse" not in du_txt or "F1SetupResponse" not in du_hop1_txt:
        raise RuntimeError("Missing F1SetupResponse in Donor-DU or IAB-DU-1 log.")
    if "IAB-DU dynamic bind ready:" not in du_hop1_txt:
        raise RuntimeError("Missing 'IAB-DU dynamic bind ready:' in du_hop1.log.")
    if "IABPSKNotification" not in cu_cp_txt or "IAB IPsec XFRM" not in cu_cp_txt:
        raise RuntimeError("Missing E1AP Proc 28 IABPSKNotification / XFRM confirmation in cu_cp.log.")
    if "IAB IPsec XFRM" not in cu_up_txt:
        raise RuntimeError("Missing IAB IPsec XFRM confirmation in cu_up.log.")
    if "IAB IPsec: Installed" not in mt_txt:
        raise RuntimeError("Missing IAB IPsec XFRM tunnel installation log in iab_mt_1.log.")

    # Differentiate Timing Delta MAC CE (T_DELTA:) from Guard Symbols MAC CE (Provided Guard Symbols:)
    if "T_DELTA:" not in du_txt:
        raise RuntimeError("Donor-DU du.log missing explicit T_DELTA: MAC CE emission marker.")
    if "Provided Guard Symbols:" not in du_txt:
        raise RuntimeError("Donor-DU du.log missing explicit Provided Guard Symbols: MAC CE emission marker.")
    if "Emitted TIMING_SYNC" not in mt_txt:
        raise RuntimeError("iab_mt_1.log missing explicit Emitted TIMING_SYNC IPC marker.")
    if "IAB IPC: received TIMING_SYNC" not in du_hop1_txt:
        raise RuntimeError("du_hop1.log missing explicit 'IAB IPC: received TIMING_SYNC' marker.")

    # Zero vacuous passes: fail if any required timing, late_tx, or BAP p99 metric is absent
    sfn0_offsets = [
        int(m.group(1))
        for m in re.finditer(r"sfn0_fine_offset_samples\s*[=:]\s*([+-]?\d+)", du_hop1_txt)
    ]
    if not sfn0_offsets:
        raise RuntimeError("du_hop1.log missing sfn0_fine_offset_samples telemetry (refusing vacuous pass).")

    du_tx_delta_vals_ns = [
        int(m.group(1))
        for m in re.finditer(r"du_tx_delta_ns\s*[=:]\s*([+-]?\d+)", mt_txt)
    ]
    if not du_tx_delta_vals_ns:
        raise RuntimeError("iab_mt_1.log missing du_tx_delta_ns telemetry (refusing vacuous pass).")

    expected_skew_us = delay_samples * 1e6 / SAMPLE_RATE_HZ
    observed_delta_us = du_tx_delta_vals_ns[-1] / 1000.0
    observed_sfn0_us = sfn0_offsets[-1] * 1e6 / SAMPLE_RATE_HZ
    residual_delta_err_us = abs(observed_delta_us - expected_skew_us)
    residual_sfn0_err_us = abs(observed_sfn0_us - expected_skew_us)

    err_us_vals = [
        abs(float(m.group(1)))
        for txt in (du_hop1_txt, mt_txt, du_txt)
        for m in re.finditer(r"(?:timing_error_us|residual_timing_error_us|alignment_error_us)\s*[=:]\s*([+-]?\d+(?:\.\d+)?)", txt)
    ]
    if residual_delta_err_us > 1.5 or residual_sfn0_err_us > 1.5:
        raise RuntimeError(
            f"Stage B timing convergence error exceeded +/-1.5 us target "
            f"(expected={expected_skew_us:.3f} us, du_tx_delta={observed_delta_us:.3f} us err={residual_delta_err_us:.3f} us, "
            f"sfn0_offset={observed_sfn0_us:.3f} us err={residual_sfn0_err_us:.3f} us)."
        )
    if err_us_vals and max(err_us_vals) > 1.5:
        raise RuntimeError(f"Timing convergence error {max(err_us_vals):.3f} us exceeded +/-1.5 us target.")
    reported_err_us = err_us_vals[-1] if err_us_vals else max(residual_delta_err_us, residual_sfn0_err_us)

    # Late-TX deadline check (non-empty + zero)
    late_tx_vals = [
        int(m.group(1))
        for txt in (du_txt, du_hop1_txt)
        for m in re.finditer(r"late_tx_deadlines\s*[=:]\s*(\d+)", txt)
    ]
    if not late_tx_vals:
        raise RuntimeError("du.log / du_hop1.log missing late_tx_deadlines telemetry (refusing vacuous pass).")
    if max(late_tx_vals) > 0:
        raise RuntimeError(f"Non-zero late_tx_deadlines detected: {late_tx_vals}")

    # BAP forwarding latency p99 < 200 us check (non-empty + < 200 us; supports both p99_us=X and p99=X us)
    p99_vals = [
        float(m.group(1))
        for txt in (du_txt, du_hop1_txt, mt_txt)
        for m in re.finditer(r"p99(?:_us\s*[=:]\s*|\s*=\s*)(\d+(?:\.\d+)?)(?:\s*us)?", txt)
    ]
    if not p99_vals:
        raise RuntimeError("Missing BAP forwarding p99 latency summary in logs (refusing vacuous pass).")
    if max(p99_vals) >= 200.0:
        raise RuntimeError(f"BAP forwarding p99 latency {max(p99_vals):.2f} us >= 200.0 us target.")

    print(
        "  OK: Flushed Phase 9 logs verified (IPsec/E1AP Proc 28, T_DELTA/Guard Symbols/TIMING_SYNC/sfn0_fine_offset, "
        f"sfn0_fine_offset_samples={sfn0_offsets[-1]}, du_tx_delta_ns={du_tx_delta_vals_ns[-1]}, "
        f"timing_err_us={reported_err_us:.3f}, late_tx={max(late_tx_vals)}, "
        f"bap_p99_us={max(p99_vals):.1f})."
    )


def run_pcap_verification() -> None:
    print("[10/10] Running PCAP verification for profile 'phase9-ota-sec' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase9-ota-sec",
            "--allow-lab-open5gs",
            "--pcap-dir",
            str(PCAP_DIR),
        ]
    else:
        cmd = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{WORKSPACE_ROOT}:/work",
            "-w",
            "/work",
            "iab-tshark-tools:ubuntu24.04",
            "python3",
            "scripts/verify_iab_pcap.py",
            "--profile",
            "phase9-ota-sec",
            "--allow-lab-open5gs",
            "--pcap-dir",
            "./pcaps",
        ]
    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def _install_signal_handlers() -> None:
    def _on_signal(signum: int, _frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print(f"\nReceived signal {signum}; tearing down Phase 9 processes...", file=sys.stderr)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
    _install_signal_handlers()

    parser = argparse.ArgumentParser(description="Automated Phase 9 OTA Timing, RT & IPsec E2E runner.")
    parser.add_argument("--ran-timeout", type=float, default=35.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / TUN timeout in seconds.")
    parser.add_argument("--delay-samples", type=int, default=24, help="ZMQ delay_samples injected in Stage B (default 24 ~ 1.04 us).")
    parser.add_argument("--gdb-ue", action="store_true", help="Run iab-mt-1 under gdb -batch inside container.")
    parser.add_argument("--keep-stack", action="store_true", help="Leave docker-compose.iab-phase9.yml running after completion.")
    args = parser.parse_args()

    try:
        bring_up_phase9_stack()
        try:
            prepare_clean_state()
            configure_donor_routes_and_sysctls()
            start_esp_captures()

            cu_cp, cu_up, donor_du, iab_mt, iab_du, access_ue = build_processes(gdb_ue=args.gdb_ue)
            started_procs: list[ManagedProcess] = []
            try:
                initial_gnb_count = count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1")

                print("[3/10] Starting OCUDU Donor CU-CP, CU-UP (IPsec enabled), and Donor-DU...")
                cu_cp.start()
                started_procs.append(cu_cp)
                wait_until(
                    "CU-CP startup and N2/NGAP setup",
                    lambda: cu_cp.output_contains("started ===")
                    and (
                        count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1") > initial_gnb_count
                        or has_sctp_estab("ocudu-cu-cp", "10.53.1.2:38412")
                    ),
                    cu_cp,
                    args.ran_timeout,
                )

                cu_up.start()
                started_procs.append(cu_up)
                wait_until(
                    "CU-UP startup and E1 SCTP setup",
                    lambda: cu_up.output_contains("started ===") and has_sctp_estab("ocudu-cu-up", "10.53.1.10:38462"),
                    cu_up,
                    args.ran_timeout,
                )

                donor_du.start()
                started_procs.append(donor_du)
                wait_until(
                    "Donor-DU startup, F1-C SCTP, ZMQ TX (:4556), and ocudubap0 UP",
                    lambda: donor_du.output_contains("started ===")
                    and has_sctp_estab("ocudu-du", "10.53.1.10:38472")
                    and has_tcp_listen("ocudu-du", 4556)
                    and iface_is_up("ocudu-du", DONOR_TUN_IFACE)
                    and extract_ipv4("ocudu-du", DONOR_TUN_IFACE, r"10\.53\.3\.\d+") == DONOR_TUN_IP,
                    donor_du,
                    args.ran_timeout,
                )
                configure_donor_du_sysctls()

                print("[4/10] Starting Duranta IAB-MT-1 (NETLINK_XFRM IPsec + T_delta Timing Sync)...")
                iab_mt.start()
                started_procs.append(iab_mt)
                required_mt_logs = (
                    "Configured BAP entity",
                    "Assigned IP",
                    "Added BH-RLC channel",
                    "Created backhaul TUN interface oaibap0",
                )
                wait_until(
                    "iab-mt-1 RRCReconfiguration, oaibap0 IPv4, and IAB IPC UDS",
                    lambda: iface_is_up("iab-mt-1", UE_TUN_IFACE)
                    and extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+") is not None
                    and iab_mt.output_contains_all(required_mt_logs)
                    and socket_exists("iab-mt-1", "/run/iab-ipc/iab_ctrl.sock"),
                    tuple(started_procs),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                if iface_exists("iab-mt-1", ACCESS_TUN_IFACE):
                    raise RuntimeError("NAS separation failure: oaitun_ue1 created for iab-mt-1.")
                iab_ips = extract_all_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+")
                assert iab_ips
                iab_ip = iab_ips[0]
                iab_f1u_ip = iab_ips[1] if len(iab_ips) > 1 else iab_ips[0]
                configure_iab_node_host_routes(iab_ip, iab_f1u_ip)

                verify_xfrm_installed("ocudu-cu-cp", ("10.53.1.10", iab_ip))
                verify_xfrm_installed("ocudu-cu-up", ("10.53.2.11", iab_f1u_ip))
                verify_xfrm_installed("iab-mt-1", (iab_ip, iab_f1u_ip, "10.53.1.10", "10.53.2.11"))
                xfrm_before = {
                    c: get_xfrm_sa_counters(c) for c in ("ocudu-cu-cp", "ocudu-cu-up", "iab-mt-1")
                }
                time.sleep(1.0)

                print("[5/10] Starting OCUDU Hop-1 IAB-DU-1 (F1-C/F1-U over ESP + SFN0 fine offset)...")
                iab_du.start()
                started_procs.append(iab_du)
                wait_until(
                    "iab-du-1 MT_READY bind, ESP F1-C SCTP over wireless BH, and ZMQ TX (:4558)",
                    lambda: iab_du.output_contains("started ===")
                    and has_sctp_estab("iab-du-1", "10.53.1.10:38472", local_ip=iab_ip)
                    and has_tcp_listen("iab-du-1", 4558),
                    tuple(started_procs),
                    args.ran_timeout,
                    poll_interval_s=0.5,
                )
                time.sleep(1.5)

                print("[6/10] Starting Access-UE-1 on Hop-1 IAB-DU-1 (PCI=2)...")
                access_ue.start()
                started_procs.append(access_ue)
                wait_until(
                    "access-ue-1 oaitun_ue1 IPv4 (10.45.x.x)",
                    lambda: iface_is_up("access-ue-1", ACCESS_TUN_IFACE)
                    and extract_ipv4("access-ue-1", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+") is not None,
                    tuple(started_procs),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                access_ue_ip = extract_ipv4("access-ue-1", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+")
                assert access_ue_ip is not None
                verify_broker_rf_isolation()

                run_stage_a_ipsec_data_plane(access_ue_ip, xfrm_before)
                run_stage_b_timing_skew_loop(args.delay_samples)
            except Exception:
                print_diagnostic_tails(started_procs)
                raise
            finally:
                print("[9/10] Tearing down RAN/UE processes and tcpdump cleanly...")
                teardown_processes(started_procs)

            verify_flushed_phase9_logs(args.delay_samples)
            run_pcap_verification()
        finally:
            if not args.keep_stack:
                restore_default_stack()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 9 OTA Timing Alignment, RT Hardening & TS 33.501 IPsec E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
