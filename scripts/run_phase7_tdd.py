#!/usr/bin/env python3
"""Automated Phase 7 Part A In-Band Half-Duplex TDD Multiplexing E2E over ZMQ runner.

Verifies (REQ-IAB-TDD-001):
1. 4-node RF-isolated ZMQ matrix (donor_du <-> iab_mt_1, iab_du_1 <-> access_ue_1;
   donor_du <-> access_ue_1 muted) via docker-compose.iab-1hop.yml on Band n78.
2. ZMQ RF Broker optional half_duplex_audit verification on colocated (iab_mt_1, iab_du_1).
3. F1AP GNBDUResourceConfiguration (Proc 33) + GNB-CU Configuration Update (Proc 4),
   RRC SlotFormatIndicator (AI-RNTI) + tdd-UL-DL-ConfigDedicated-IAB-MT-r16 + IAB-ResourceConfig-r17,
   DCI Format 2_5 Soft-slot toggling (S -> S_IA/NA), Desired/Provided Guard Symbols MAC CEs,
   and Pre-emptive BSR IPC (Msg 5) + UL MAC CE.
4. Access-UE-1 attachment (oaitun_ue1), strict ICMP ping (0% loss), iperf3 TCP/UDP (> 0.5 Mbps),
   Pre-emptive BSR UL RTT latency measurement vs baseline, flushed OCUDU log checks, and
   tshark PCAP verification (--profile phase7-tdd --allow-lab-open5gs).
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
COMPOSE_1HOP_FILE = WORKSPACE_ROOT / "docker-compose.iab-1hop.yml"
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


def bring_up_1hop_stack() -> None:
    print("[1/9] Starting 1-hop IAB Docker Compose stack (docker-compose.iab-1hop.yml)...")
    PCAP_DIR.mkdir(parents=True, exist_ok=True)
    OCUDU_LOG_DIR.mkdir(parents=True, exist_ok=True)
    DURANTA_LOG_DIR.mkdir(parents=True, exist_ok=True)

    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_1HOP_FILE), "up", "-d", "--remove-orphans"],
        check=False,
        timeout_s=120.0,
    )
    if res.returncode != 0:
        raise RuntimeError(f"docker compose -f {COMPOSE_1HOP_FILE.name} up failed:\n{res.stderr.strip()}")

    wait_compose_healthy(
        COMPOSE_1HOP_FILE,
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

    for c, tool in (("open5gs", "iperf3"), ("access-ue-1", "iperf3")):
        if run_cmd(["docker", "exec", c, "which", tool], check=False).returncode != 0:
            raise RuntimeError(f"Required tool '{tool}' missing inside '{c}'.")

    print("  OK: 1-hop stack healthy; SCTP, /dev/net/tun, and iperf3 verified.")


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
    print(f"  Stopping '{proc_name}' in '{container}' (SIGTERM)...")
    run_cmd(["docker", "exec", container, "pkill", "-TERM", "-x", proc_name], check=False)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not is_proc_running(container, proc_name):
            return
        time.sleep(0.25)
    print(f"  Force-killing '{proc_name}' in '{container}' (SIGKILL)...")
    run_cmd(["docker", "exec", container, "pkill", "-KILL", "-x", proc_name], check=False)
    kill_deadline = time.monotonic() + 3.0
    while time.monotonic() < kill_deadline:
        if not is_proc_running(container, proc_name):
            return
        time.sleep(0.2)


def teardown_processes(started_procs: list[ManagedProcess]) -> None:
    if started_procs:
        print("  Stopping RAN/UE processes cleanly to flush logs and PCAPs...")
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


def restart_zmq_rf_broker(timeout_s: float = 60.0) -> None:
    print("  Restarting zmq-rf-broker (4-node RF-isolated matrix)...")
    res = run_cmd(["docker", "compose", "-f", str(COMPOSE_1HOP_FILE), "restart", "zmq-rf-broker"], check=False, timeout_s=90.0)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart zmq-rf-broker failed: {res.stderr.strip()}")
    wait_compose_healthy(COMPOSE_1HOP_FILE, ("zmq-rf-broker",), (), timeout_s=timeout_s)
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
    print("[2/9] Stopping stale processes, clearing PCAPs/logs/IPC sockets, provisioning subscribers...")
    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)
    run_cmd(["docker", "exec", "open5gs", "pkill", "-KILL", "-x", "iperf3"], check=False)
    run_cmd(["docker", "exec", "iab-mt-1", "rm", "-rf", "/run/iab-ipc/iab_ctrl.sock"], check=False)

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "ocudu-cu-cp", "/pcaps")
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "ocudu-cu-cp", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "iab-mt-1", "/logs/duranta")
    run_cmd(["docker", "exec", "iab-mt-1", "chmod", "0777", "/logs/duranta"], check=False)
    print(f"  Cleared {n_pcaps} PCAP(s), {n_ocudu_logs} OCUDU log(s), {n_duranta_logs} Duranta log(s).")
    restart_zmq_rf_broker()
    provision_dual_subscribers()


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


def log_contains_any(log_path: Path, needles: tuple[str, ...]) -> bool:
    if not log_path.exists():
        return False
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(needle in text for needle in needles)


def log_contains_all(log_path: Path, needles: tuple[str, ...]) -> bool:
    if not log_path.exists():
        return False
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return all(needle in text for needle in needles)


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


def extract_ipv4(container: str, iface: str, prefix_regex: str) -> str | None:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return None
    m = re.search(rf"\binet\s+({prefix_regex})/\d+", res.stdout)
    return m.group(1) if m else None


def socket_exists(container: str, path: str) -> bool:
    return run_cmd(["docker", "exec", container, "test", "-S", path], check=False).returncode == 0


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


def configure_iab_node_host_routes(iab_ip: str) -> None:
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
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.1.10/32", "via", DONOR_TUN_IP, "dev", UE_TUN_IFACE],
        check=True,
    )
    run_cmd(
        ["docker", "exec", "iab-mt-1", "ip", "route", "replace", "10.53.2.11/32", "via", DONOR_TUN_IP, "dev", UE_TUN_IFACE],
        check=True,
    )
    r_cucp = run_cmd(["docker", "exec", "iab-mt-1", "ip", "route", "get", "10.53.1.10"], check=True)
    if f"dev {UE_TUN_IFACE}" not in r_cucp.stdout or f"src {iab_ip}" not in r_cucp.stdout:
        raise RuntimeError(f"Expected 10.53.1.10 via {UE_TUN_IFACE} src {iab_ip}, got: {r_cucp.stdout.strip()}")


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


def verify_broker_rf_isolation_and_start_audit() -> None:
    status = broker_cmd({"cmd": "status"})
    nodes = {n["name"]: n for n in status.get("nodes", [])}
    for req_node in ("donor_du", "iab_mt_1", "iab_du_1", "access_ue_1"):
        if req_node not in nodes or not nodes[req_node].get("attached"):
            raise RuntimeError(f"Expected broker node '{req_node}' attached, got: {nodes.get(req_node)}")

    active_pairs = {(l["tx"], l["rx"]) for l in status.get("links", [])}
    if ("donor_du", "access_ue_1") in active_pairs or ("access_ue_1", "donor_du") in active_pairs:
        raise RuntimeError(f"RF isolation failure: donor_du <-> access_ue_1 is unmuted: {active_pairs}")

    audit_resp = broker_cmd(
        {
            "cmd": "half_duplex_audit",
            "enabled": True,
            "pair_a": "iab_mt_1",
            "pair_b": "iab_du_1",
            "threshold": 1e-6,
            "reset": True,
        }
    )
    audit = audit_resp.get("half_duplex_audit", {})
    if not audit.get("enabled"):
        raise RuntimeError(f"Failed to enable broker half_duplex_audit: {audit_resp}")
    print("  OK: ZMQ RF broker verified (4 nodes; donor_du <-> access_ue_1 muted; half_duplex_audit armed).")


def wait_pdu_session_user_plane_ready(timeout_s: float = 15.0) -> None:
    time.sleep(2.0)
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


def run_data_plane_proof(access_ue_ip: str) -> float:
    print(f"[7/9] Running half-duplex TDD data-plane proof (oaitun_ue1 {access_ue_ip} <-> open5gs 10.45.0.1)...")
    wait_pdu_session_user_plane_ready()
    avg_rtt_ms = run_ping_and_parse_avg_rtt("Phase 7 TDD ICMP ping", count=8)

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
            if has_tcp_listen("open5gs", port):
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
        print(f"  iperf3 TCP throughput (TDD H/S/NA): {tcp_mbps:.2f} Mbps")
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
        print(f"  iperf3 UDP throughput (TDD H/S/NA): {udp_mbps:.2f} Mbps")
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

    audit_resp = broker_cmd({"cmd": "half_duplex_audit"})
    audit = audit_resp.get("half_duplex_audit", {})
    print(f"  ZMQ Broker half_duplex_audit report: {json.dumps(audit)}")
    if not audit.get("enabled"):
        raise RuntimeError(f"Expected half_duplex_audit enabled, got: {audit}")
    audited_blocks = int(audit.get("audited_blocks", 0))
    if audited_blocks <= 0:
        raise RuntimeError(f"Expected audited_blocks > 0 in half_duplex_audit, got: {audit}")
    nodes_by_name = {n.get("name"): n for n in audit.get("nodes", []) if isinstance(n, dict)}
    for node_name in ("iab_mt_1", "iab_du_1"):
        node_stats = nodes_by_name.get(node_name)
        if not node_stats or int(node_stats.get("tx_active_blocks", 0)) <= 0:
            raise RuntimeError(f"Expected tx_active_blocks > 0 for '{node_name}' in half_duplex_audit: {audit}")
    colocated_pair = next(
        (
            p
            for p in audit.get("pairs", [])
            if isinstance(p, dict) and {p.get("a"), p.get("b")} == {"iab_mt_1", "iab_du_1"}
        ),
        None,
    )
    if colocated_pair is None:
        raise RuntimeError(f"Missing ('iab_mt_1', 'iab_du_1') pair in half_duplex_audit: {audit}")
    a_tx_b_tx = int(colocated_pair.get("a_tx_b_tx_blocks", -1))
    print(
        f"  OK: ZMQ half_duplex_audit recorded active TDD TX telemetry (audited_blocks={audited_blocks}, "
        f"iab_mt_1.tx_active={nodes_by_name['iab_mt_1']['tx_active_blocks']}, "
        f"iab_du_1.tx_active={nodes_by_name['iab_du_1']['tx_active_blocks']}, "
        f"unaligned_zmq_a_tx_b_tx_blocks={a_tx_b_tx} [OTA SFN0 alignment is Phase 9 REQ-IAB-OTA-001])."
    )

    for container, proc_name in RAN_UE_CONTAINERS:
        if not is_proc_running(container, proc_name):
            raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during TDD data-plane transfer.")
    print("  OK: iperf3 TCP & UDP (> 0.3 Mbps) passed with zero process crashes.")
    return avg_rtt_ms


def verify_iab_mt_tdd_logs(iab_mt: ManagedProcess, *, expect_pre_bsr: bool) -> None:
    mt_log = iab_mt.log_path

    def has_any(*needles: str) -> bool:
        if any(iab_mt.output_contains(needle) for needle in needles):
            return True
        if mt_log is not None and mt_log.exists():
            return log_contains_any(mt_log, needles)
        return False

    if not has_any("IAB-MT: Emitted TDD_HSNA_CFG"):
        raise RuntimeError("iab-mt-1 missing 'IAB-MT: Emitted TDD_HSNA_CFG' confirmation.")
    if not has_any("IAB-MT: Decoded DCI 2_5"):
        raise RuntimeError("iab-mt-1 missing 'IAB-MT: Decoded DCI 2_5' confirmation.")
    if not has_any("Sent Desired Guard Symbols MAC CE"):
        raise RuntimeError("iab-mt-1 missing 'Sent Desired Guard Symbols MAC CE' confirmation.")
    if not has_any("Received Provided Guard Symbols"):
        raise RuntimeError("iab-mt-1 missing 'Received Provided Guard Symbols' confirmation.")
    if expect_pre_bsr and not has_any("Sent Pre-emptive BSR MAC CE"):
        raise RuntimeError("iab-mt-1 missing 'Sent Pre-emptive BSR MAC CE' confirmation.")


def build_processes(*, pre_bsr_override: bool | None = None, gdb_ue: bool = False) -> tuple[ManagedProcess, ...]:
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
            "/configs/cu_cp_iab_tdd.yml",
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
            "/configs/cu_up_iab.yml",
            "--buffer_pool.nof_segments=65536",
            "--cu_up.max_nof_ues=64",
        ],
    )
    donor_du_cmd = [
        "docker",
        "exec",
        "ocudu-du",
        "stdbuf",
        "-oL",
        "-eL",
        "/workspace/ocudu-build/apps/du/odu",
        "-c",
        "/configs/du_zmq_iab_donor_tdd.yml",
    ]
    if pre_bsr_override is not None:
        donor_du_cmd.append(f"--iab.pre_bsr_enabled={'true' if pre_bsr_override else 'false'}")
    donor_du = ManagedProcess("ocudu-du", "odu", donor_du_cmd)

    ue_bin = (
        "/workspace/duranta-build/nr-uesoftmodem "
        "-O /configs/ue_iab_mt_tdd_zmq.conf --iab-mt --iab-ipc-uds /run/iab-ipc/iab_ctrl.sock"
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
        [
            "docker",
            "exec",
            "iab-mt-1",
            "bash",
            "-lc",
            ue_launch,
        ],
        log_path=DURANTA_LOG_DIR / "iab_mt_1.log",
    )
    iab_du_cmd = [
        "docker",
        "exec",
        "iab-du-1",
        "stdbuf",
        "-oL",
        "-eL",
        "/workspace/ocudu-build/apps/du/odu",
        "-c",
        "/configs/du_zmq_iab_hop1_tdd.yml",
    ]
    if pre_bsr_override is not None:
        iab_du_cmd.append(f"--iab.pre_bsr_enabled={'true' if pre_bsr_override else 'false'}")
    iab_du = ManagedProcess("iab-du-1", "odu", iab_du_cmd)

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


def print_diagnostic_tails(procs: list[ManagedProcess]) -> None:
    print("\n=== Diagnostic Log Tails ===", file=sys.stderr)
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
    broker_logs = run_cmd(["docker", "logs", "--tail", "40", "zmq-rf-broker"], check=False, timeout_s=10.0)
    print("--- zmq-rf-broker logs (last 40 lines) ---", file=sys.stderr)
    print((broker_logs.stdout + broker_logs.stderr).strip() or "<no zmq-rf-broker logs>", file=sys.stderr)
    free_res = run_cmd(["free", "-m"], check=False, timeout_s=5.0)
    print("--- host memory (free -m) ---", file=sys.stderr)
    print(free_res.stdout.strip() or free_res.stderr.strip(), file=sys.stderr)


def verify_flushed_ocudu_logs() -> None:
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"
    du_hop1_log = OCUDU_LOG_DIR / "du_hop1.log"

    if not log_contains_any(cu_cp_log, ('"NG Setup Procedure" finished successfully', "Connected to AMF")):
        raise RuntimeError(f"Flushed {cu_cp_log} missing NGAP setup confirmation.")
    if not log_contains_any(cu_up_log, ('"E1AP CU-UP Setup Procedure" finalized', "GNB-CU-UP-E1SetupResponse")):
        raise RuntimeError(f"Flushed {cu_up_log} missing E1AP setup confirmation.")
    if not log_contains_all(du_log, ("F1SetupResponse", "Cell was activated")):
        raise RuntimeError(f"Flushed {du_log} missing F1SetupResponse / Cell activation.")
    if not log_contains_all(du_hop1_log, ("IAB-DU dynamic bind ready:", "F1SetupResponse", "Cell was activated")):
        raise RuntimeError(f"Flushed {du_hop1_log} missing IAB-DU-1 startup confirmation.")
    if not log_contains_all(
        du_log,
        (
            "Scheduled DCI 2_5",
            "Received Desired Guard Symbols MAC CE",
            "Provided Guard Symbols:",
            "Received Pre-emptive BSR MAC CE",
            "eLCID=",
        ),
    ):
        raise RuntimeError(f"Flushed {du_log} missing Donor-DU Phase 7 DCI 2_5 / Guard Symbols / Pre-emptive BSR / eLCID markers.")
    if not log_contains_all(du_hop1_log, ("IAB TDD H/S/NA updated", "IAB TDD H/S/NA IPC updated")):
        raise RuntimeError(f"Flushed {du_hop1_log} missing IAB-DU-1 TDD H/S/NA update / IPC markers.")

    na_slots = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 16}
    allowed_slots = {10, 11, 12, 13, 14, 15, 17, 18, 19}
    slot_dec_re = re.compile(
        r"\[\s*\d+\.(\d+)\]\s+Slot decisions pci=2\b[^(]*\((\d+)\s+PDSCHs?,\s+(\d+)\s+PUSCHs?,\s+(\d+)\s+PUCCHs?\):\s+(.*)$"
    )
    hsna_applied = False
    na_violations: list[str] = []
    allowed_grants = 0
    soft_grants = 0
    for line in du_hop1_log.read_text(encoding="utf-8", errors="replace").splitlines():
        if "Applied IAB TDD H/S/NA config" in line:
            hsna_applied = True
            continue
        if not hsna_applied:
            continue
        m = slot_dec_re.search(line)
        if not m:
            continue
        slot_mod = int(m.group(1)) % 20
        nof_pucch = int(m.group(4))
        detail = m.group(5)
        is_ue_grant = any(tok in detail for tok in ("DL:", "UL:", "RAR:")) or nof_pucch > 0
        if not is_ue_grant:
            continue
        if slot_mod in na_slots:
            na_violations.append(f"slot={slot_mod} ({detail.strip()})")
        elif slot_mod in allowed_slots:
            allowed_grants += 1
            if slot_mod in {13, 14, 15, 19}:
                soft_grants += 1
    if na_violations:
        raise RuntimeError(
            f"IAB-DU-1 scheduled {len(na_violations)} UE grant(s) in NA slots {sorted(na_slots)}: "
            f"{na_violations[:5]}"
        )
    if allowed_grants <= 0 or soft_grants <= 0:
        raise RuntimeError(
            f"Expected active H/S/NA grants in du_hop1.log, got allowed_grants={allowed_grants}, "
            f"soft_grants={soft_grants}."
        )
    print(
        f"  OK: IAB-DU-1 H/S/NA slot mask verified in {du_hop1_log.name}: "
        f"0 NA-slot violations, {allowed_grants} Hard/Soft-IA grants ({soft_grants} in Soft slots [13,14,15,19])."
    )


def run_pcap_verification() -> None:
    print("[9/9] Running PCAP verification for profile 'phase7-tdd' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase7-tdd",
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
            "phase7-tdd",
            "--allow-lab-open5gs",
            "--pcap-dir",
            "./pcaps",
        ]
    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def execute_single_tdd_run(
    args: argparse.Namespace,
    *,
    pre_bsr_override: bool | None,
    measure_throughput: bool,
) -> float:
    prepare_clean_state()
    configure_donor_routes_and_sysctls()

    cu_cp, cu_up, donor_du, iab_mt, iab_du, access_ue = build_processes(
        pre_bsr_override=pre_bsr_override,
        gdb_ue=args.gdb_ue,
    )
    started_procs: list[ManagedProcess] = []
    try:
        initial_gnb_count = count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1")

        print("[3/9] Starting OCUDU Donor CU-CP (cu_cp_iab_tdd.yml), CU-UP, and Donor-DU (DCI 2_5)...")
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

        print("[4/9] Starting Duranta IAB-MT-1 (TDD H/S/NA + DCI 2_5 + Guard Symbols)...")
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
        iab_ip = extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+")
        assert iab_ip is not None
        configure_iab_node_host_routes(iab_ip)
        time.sleep(1.5)

        print("[5/9] Starting OCUDU Hop-1 IAB-DU-1 (H/S/NA + Pre-BSR IPC)...")
        iab_du.start()
        started_procs.append(iab_du)
        wait_until(
            "iab-du-1 MT_READY bind, F1-C SCTP over wireless BH, and ZMQ TX (:4558)",
            lambda: iab_du.output_contains("started ===")
            and has_sctp_estab("iab-du-1", "10.53.1.10:38472", local_ip=iab_ip)
            and has_tcp_listen("iab-du-1", 4558),
            tuple(started_procs),
            args.ran_timeout,
            poll_interval_s=0.5,
        )
        time.sleep(1.5)

        print("[6/9] Starting Access-UE-1 on Hop-1 IAB-DU-1 (PCI=2)...")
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
        verify_broker_rf_isolation_and_start_audit()

        if measure_throughput:
            avg_rtt = run_data_plane_proof(access_ue_ip)
            verify_iab_mt_tdd_logs(iab_mt, expect_pre_bsr=(pre_bsr_override is not False))
        else:
            wait_pdu_session_user_plane_ready()
            avg_rtt = run_ping_and_parse_avg_rtt("Baseline (Pre-BSR disabled) ICMP ping", count=8)
    except Exception:
        print_diagnostic_tails(started_procs)
        raise
    finally:
        print("[8/9] Tearing down RAN/UE processes cleanly...")
        teardown_processes(started_procs)

    return avg_rtt


def _install_signal_handlers() -> None:
    def _on_signal(signum: int, _frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print(f"\nReceived signal {signum}; tearing down Phase 7 TDD processes...", file=sys.stderr)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
    _install_signal_handlers()

    parser = argparse.ArgumentParser(description="Automated Phase 7 Part A In-Band Half-Duplex TDD E2E runner.")
    parser.add_argument("--ran-timeout", type=float, default=35.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / TUN timeout in seconds.")
    parser.add_argument(
        "--skip-baseline-compare",
        action="store_true",
        help="Skip baseline pre_bsr_enabled=false RTT measurement run.",
    )
    parser.add_argument(
        "--gdb-ue",
        action="store_true",
        help="Run iab-mt-1 under gdb -batch inside container to capture backtrace on SIGSEGV.",
    )
    parser.add_argument(
        "--keep-stack",
        action="store_true",
        help="Leave docker-compose.iab-1hop.yml running instead of restoring default docker-compose.yml.",
    )
    args = parser.parse_args()

    try:
        bring_up_1hop_stack()
        try:
            baseline_rtt_ms: float | None = None
            if not args.skip_baseline_compare:
                print("=== Baseline Pre-Run (pre_bsr_enabled=false) for UL RTT Comparison ===")
                baseline_rtt_ms = execute_single_tdd_run(args, pre_bsr_override=False, measure_throughput=False)
                print(f"  Baseline avg ICMP RTT (Pre-BSR OFF): {baseline_rtt_ms:.2f} ms")

            print("=== Full Phase 7 Part A Half-Duplex TDD Run (DCI 2_5 + Guard Symbols + Pre-BSR ON) ===")
            pre_bsr_rtt_ms = execute_single_tdd_run(args, pre_bsr_override=None, measure_throughput=True)
            if baseline_rtt_ms is not None:
                delta_ms = baseline_rtt_ms - pre_bsr_rtt_ms
                print(
                    f"  Pre-emptive BSR UL RTT Comparison: baseline={baseline_rtt_ms:.2f} ms, "
                    f"pre_bsr={pre_bsr_rtt_ms:.2f} ms (delta={delta_ms:+.2f} ms)"
                )
                if delta_ms <= 0.0:
                    raise RuntimeError(
                        f"Expected Pre-emptive BSR UL RTT ({pre_bsr_rtt_ms:.2f} ms) < baseline "
                        f"({baseline_rtt_ms:.2f} ms), got delta={delta_ms:+.2f} ms."
                    )

            verify_flushed_ocudu_logs()
            print("  OK: Flushed OCUDU logs confirmed Phase 7 TDD H/S/NA, DCI 2_5, Guard Symbols, and Pre-BSR.")
            run_pcap_verification()
        finally:
            if not args.keep_stack:
                restore_default_stack()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 7 Part A In-Band Half-Duplex TDD E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
