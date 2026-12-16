#!/usr/bin/env python3
"""Automated, non-interactive Phase 6 2-Hop Multi-Hop, Migration & BH RLF E2E over ZMQ runner.

Verifies:
1. 6-node RF-isolated ZMQ matrix (donor_du <-> iab_mt_1, iab_du_1 <-> iab_mt_2,
   iab_du_2 <-> access_ue_2; all other pairs muted) via docker-compose.iab-2hop.yml.
2. Triple-subscriber Open5GS provisioning (001010123456780, 001010123456781, 001010123456782).
3. Stage 1 (REQ-IAB-MHOP-001): 2-hop IAB chain attach + F1Setup + F1AP Proc 32 PARENT_ROUTE_CFG +
   Access-UE-2 PDU session (oaitun_ue1) + ping (0% loss) + iperf3 TCP/UDP (> 0.3 Mbps).
4. Stage 2 (REQ-IAB-MIG-001): Live dynamic parent migration via ZMQ RF broker attenuation sweep
   (IAB-MT-2 IAB-DU-1 -> Donor-DU via Event A3 + intra-CU HO, then reverse sweep back to
   IAB-DU-1) with oaibap0 / F1-C preservation and Access-UE-2 ping continuity (0% loss).
5. Stage 3 (REQ-IAB-RLF-001): Live BH RLF link cut (donor_du <-> iab_mt_1), downstream
   BH_RLF_INDICATION propagation to IAB-MT-2, sub-T311 link restoration, recovery signaling
   (BH_RLF_RECOVERY_INDICATION / IAB_IPC_BH_RLF_NORMAL), and Access-UE-2 ping recovery (0% loss).
6. Clean teardown, flushed OCUDU log checks, tshark PCAP verification (--profile phase6-2hop
   --allow-lab-open5gs), and default 5-container stack restoration.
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
COMPOSE_2HOP_FILE = WORKSPACE_ROOT / "docker-compose.iab-2hop.yml"
COMPOSE_DEFAULT_FILE = WORKSPACE_ROOT / "docker-compose.yml"
PCAP_DIR = WORKSPACE_ROOT / "pcaps"
OCUDU_LOG_DIR = WORKSPACE_ROOT / "logs" / "ocudu"
DURANTA_LOG_DIR = WORKSPACE_ROOT / "logs" / "duranta"
AMF_LOG_PATH = WORKSPACE_ROOT / "logs" / "open5gs" / "amf.log"

RAN_UE_CONTAINERS: tuple[tuple[str, str], ...] = (
    ("access-ue-2", "nr-uesoftmodem"),
    ("iab-du-2", "odu"),
    ("iab-mt-2", "nr-uesoftmodem"),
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
IMSIS = ("001010123456780", "001010123456781", "001010123456782")


@dataclass
class ManagedProcess:
    container: str
    proc_name: str
    cmd: list[str]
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
        try:
            for line in self.popen.stdout:
                with self._lock:
                    self.output_tail.append(line.rstrip("\r\n"))
        finally:
            self.popen.stdout.close()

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

    def count_in_output(self, needle: str) -> int:
        with self._lock:
            return sum(line.count(needle) for line in self.output_tail)

    def count_any_in_output(self, needles: tuple[str, ...]) -> int:
        with self._lock:
            return sum(1 for line in self.output_tail if any(n in line for n in needles))

    def tail_text(self, max_lines: int = 40) -> str:
        with self._lock:
            lines = list(self.output_tail)[-max_lines:]
        return "\n".join(lines) if lines else "<no stdout/stderr captured>"


def run_cmd(
    cmd: list[str],
    *,
    check: bool = True,
    timeout_s: float = 30.0,
) -> subprocess.CompletedProcess[str]:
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
        return subprocess.CompletedProcess(
            cmd,
            returncode=124,
            stdout=stdout,
            stderr=f"{stderr}\n[run_cmd timeout after {timeout_s:.1f}s]".strip(),
        )


def get_compose_services(compose_file: Path) -> dict[str, dict[str, str]]:
    res = run_cmd(["docker", "compose", "-f", str(compose_file), "ps", "--format", "json"], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose ps failed: {res.stderr.strip()}")

    raw = res.stdout.strip()
    if not raw:
        return {}

    services: dict[str, dict[str, str]] = {}
    if raw.startswith("["):
        entries = json.loads(raw)
    else:
        entries = [json.loads(line) for line in raw.splitlines() if line.strip()]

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


def bring_up_2hop_stack() -> None:
    print("[1/12] Starting 2-hop IAB Docker Compose stack (docker-compose.iab-2hop.yml)...")
    PCAP_DIR.mkdir(parents=True, exist_ok=True)
    OCUDU_LOG_DIR.mkdir(parents=True, exist_ok=True)
    DURANTA_LOG_DIR.mkdir(parents=True, exist_ok=True)

    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_2HOP_FILE), "up", "-d", "--remove-orphans"],
        check=False,
        timeout_s=120.0,
    )
    if res.returncode != 0:
        raise RuntimeError(f"docker compose -f {COMPOSE_2HOP_FILE.name} up failed:\n{res.stderr.strip()}")

    wait_compose_healthy(
        COMPOSE_2HOP_FILE,
        healthy_services=("open5gs", "zmq-rf-broker"),
        running_services=(
            "ocudu-cu-cp",
            "ocudu-cu-up",
            "ocudu-du",
            "iab-mt-1",
            "iab-du-1",
            "iab-mt-2",
            "iab-du-2",
            "access-ue-2",
        ),
        timeout_s=90.0,
    )

    sctp_res = run_cmd(["docker", "exec", "open5gs", "checksctp"], check=False)
    sctp_output = f"{sctp_res.stdout}\n{sctp_res.stderr}"
    if sctp_res.returncode != 0 or "SCTP supported" not in sctp_output:
        raise RuntimeError(f"SCTP check failed in open5gs: {sctp_output.strip()}")

    for c in ("ocudu-du", "iab-mt-1", "iab-mt-2", "access-ue-2"):
        tun_res = run_cmd(["docker", "exec", c, "test", "-c", "/dev/net/tun"], check=False)
        if tun_res.returncode != 0:
            raise RuntimeError(f"/dev/net/tun missing inside '{c}'.")

    for c, tool in (("open5gs", "iperf3"), ("access-ue-2", "iperf3")):
        chk = run_cmd(["docker", "exec", c, "which", tool], check=False)
        if chk.returncode != 0:
            raise RuntimeError(f"Required tool '{tool}' missing inside '{c}'.")

    print("  OK: 2-hop stack (10 containers) healthy; SCTP, /dev/net/tun, and iperf3 verified.")


def restore_default_stack() -> None:
    print("  Stopping 2-hop stack and restoring default 5-container compose stack (docker-compose.yml)...")
    run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_2HOP_FILE), "down", "--remove-orphans"],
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
    print("  Restarting zmq-rf-broker (6-node RF-isolated matrix)...")
    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_2HOP_FILE), "restart", "zmq-rf-broker"],
        check=False,
        timeout_s=90.0,
    )
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart zmq-rf-broker failed: {res.stderr.strip()}")
    wait_compose_healthy(COMPOSE_2HOP_FILE, ("zmq-rf-broker",), (), timeout_s=timeout_s)
    print("  OK: zmq-rf-broker restarted and healthy.")


def provision_subscribers() -> None:
    print("  Provisioning 3 subscribers in Open5GS (001010123456780, 001010123456781, 001010123456782)...")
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
    print("  OK: All 3 IMSIs provisioned in Open5GS.")


def prepare_clean_state() -> None:
    print("[2/12] Stopping stale processes, clearing PCAPs/logs/IPC sockets, provisioning subscribers...")
    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)
    run_cmd(["docker", "exec", "open5gs", "pkill", "-KILL", "-x", "iperf3"], check=False)
    run_cmd(["docker", "exec", "iab-mt-1", "rm", "-rf", "/run/iab-ipc/iab_ctrl.sock"], check=False)
    run_cmd(["docker", "exec", "iab-mt-2", "rm", "-rf", "/run/iab-ipc2/iab_ctrl.sock"], check=False)

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "ocudu-cu-cp", "/pcaps")
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "ocudu-cu-cp", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "iab-mt-1", "/logs/duranta")
    print(f"  Cleared {n_pcaps} PCAP(s), {n_ocudu_logs} OCUDU log(s), {n_duranta_logs} Duranta log(s).")
    restart_zmq_rf_broker()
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
    res = run_cmd(["docker", "exec", container, "ip", "link", "show", "dev", iface], check=False)
    return res.returncode == 0


def iface_is_up(container: str, iface: str) -> bool:
    res = run_cmd(["docker", "exec", container, "ip", "-o", "link", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return False
    return "<" in res.stdout and "UP" in res.stdout.split("<", 1)[1].split(">", 1)[0].split(",")


def get_iface_ipv4(container: str, iface: str) -> str:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def extract_ipv4(container: str, iface: str, prefix_regex: str) -> str | None:
    out = get_iface_ipv4(container, iface)
    m = re.search(rf"\binet\s+({prefix_regex})/\d+", out)
    return m.group(1) if m else None


def socket_exists(container: str, path: str) -> bool:
    res = run_cmd(["docker", "exec", container, "test", "-S", path], check=False)
    return res.returncode == 0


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


def configure_iab_node_host_routes(container: str, iab_ip: str) -> None:
    run_cmd(
        [
            "docker",
            "exec",
            container,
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
        ["docker", "exec", container, "ip", "route", "replace", "10.53.1.10/32", "via", DONOR_TUN_IP, "dev", UE_TUN_IFACE],
        check=True,
    )
    run_cmd(
        ["docker", "exec", container, "ip", "route", "replace", "10.53.2.11/32", "via", DONOR_TUN_IP, "dev", UE_TUN_IFACE],
        check=True,
    )

    # Confirm ZMQ RF broker traffic stays on eth0 while CU-CP/CU-UP traffic takes oaibap0.
    r_broker = run_cmd(["docker", "exec", container, "ip", "route", "get", "10.53.1.15"], check=True)
    if "dev eth0" not in r_broker.stdout:
        raise RuntimeError(f"[{container}] Expected 10.53.1.15 to route via eth0, got: {r_broker.stdout.strip()}")
    r_cucp = run_cmd(["docker", "exec", container, "ip", "route", "get", "10.53.1.10"], check=True)
    if f"dev {UE_TUN_IFACE}" not in r_cucp.stdout or f"src {iab_ip}" not in r_cucp.stdout:
        raise RuntimeError(
            f"[{container}] Expected 10.53.1.10 to route via {UE_TUN_IFACE} src {iab_ip}, got: {r_cucp.stdout.strip()}"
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


def broker_set_bidir(a: str, b: str, atten_db: float, muted: bool = False, delay_samples: int = 0) -> None:
    broker_cmd(
        {
            "cmd": "set_bidir",
            "a": a,
            "b": b,
            "atten_db": atten_db,
            "delay_samples": delay_samples,
            "muted": muted,
        }
    )


def broker_cut_link(a: str, b: str) -> None:
    broker_cmd({"cmd": "cut_link", "a": a, "b": b})


def verify_broker_rf_isolation() -> None:
    status = broker_cmd({"cmd": "status"})
    nodes = {n["name"]: n for n in status.get("nodes", [])}
    req_nodes = ("donor_du", "iab_mt_1", "iab_du_1", "iab_mt_2", "iab_du_2", "access_ue_2")
    for req_node in req_nodes:
        if req_node not in nodes or not nodes[req_node].get("attached"):
            raise RuntimeError(f"Expected broker node '{req_node}' attached, got: {nodes.get(req_node)}")

    active_pairs = {(l["tx"], l["rx"]) for l in status.get("links", [])}
    expected = {
        ("donor_du", "iab_mt_1"),
        ("iab_mt_1", "donor_du"),
        ("iab_du_1", "iab_mt_2"),
        ("iab_mt_2", "iab_du_1"),
        ("iab_du_2", "access_ue_2"),
        ("access_ue_2", "iab_du_2"),
    }
    if active_pairs != expected:
        raise RuntimeError(f"RF isolation mismatch: expected ONLY {sorted(expected)}, got {sorted(active_pairs)}")
    print("  OK: ZMQ RF broker verified (6 attached nodes; ONLY 3 2-hop links unmuted).")


def wait_pdu_session_user_plane_ready(container: str = "access-ue-2", timeout_s: float = 15.0) -> None:
    time.sleep(2.0)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        probe = run_cmd(
            ["docker", "exec", container, "ping", "-I", ACCESS_TUN_IFACE, "-c", "1", "-W", "3", "10.45.0.1"],
            check=False,
        )
        if probe.returncode == 0:
            return
        time.sleep(0.5)
    raise TimeoutError(f"Timed out waiting for {container} UPF/CU-UP PDU session data plane readiness.")


def run_strict_ping(container: str = "access-ue-2", label: str = "ICMP ping") -> None:
    ping_cmd = f"ip -4 addr show {ACCESS_TUN_IFACE} && ping -I {ACCESS_TUN_IFACE} -c 5 -W 5 10.45.0.1"
    ping_res = run_cmd(["docker", "exec", container, "bash", "-lc", ping_cmd], check=False)
    print(ping_res.stdout.rstrip())
    if ping_res.returncode != 0 or not re.search(r"\b0(?:\.0+)?%\s+packet loss", ping_res.stdout):
        raise RuntimeError(
            f"{label} failed (rc={ping_res.returncode}): {ping_res.stdout.strip()} {ping_res.stderr.strip()}"
        )
    print(f"  OK: {label} passed (5/5, 0% packet loss).")


def run_stage1_data_plane_proof(access_ue_ip: str) -> None:
    print(
        f"[7/12] Stage 1 Data Plane Proof (2-Hop oaitun_ue1 {access_ue_ip} <-> open5gs 10.45.0.1)..."
    )
    wait_pdu_session_user_plane_ready("access-ue-2")
    run_strict_ping("access-ue-2", "Stage 1 2-hop ICMP ping")

    def start_iperf_srv(port: int) -> subprocess.Popen[str]:
        srv = subprocess.Popen(
            ["docker", "exec", "open5gs", "iperf3", "-s", "-B", "10.45.0.1", "-p", str(port)],
            cwd=WORKSPACE_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if srv.poll() is not None:
                out = srv.stdout.read() if srv.stdout else ""
                raise RuntimeError(f"iperf3 server (port {port}) exited early ({srv.returncode}): {out}")
            if has_tcp_listen("open5gs", port):
                return srv
            time.sleep(0.2)
        srv.kill()
        raise TimeoutError(f"Timed out waiting for iperf3 server on open5gs:{port}.")

    iperf_srv = start_iperf_srv(5201)
    iperf_srv_udp: subprocess.Popen[str] | None = None
    try:
        tcp_res = run_cmd(
            ["docker", "exec", "access-ue-2", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5201", "-t", "8", "-J"],
            check=False,
            timeout_s=60.0,
        )
        if tcp_res.returncode != 0:
            raise RuntimeError(f"iperf3 TCP failed (rc={tcp_res.returncode}): {tcp_res.stderr.strip()} {tcp_res.stdout.strip()}")
        tcp_json = json.loads(tcp_res.stdout)
        tcp_bps = float(
            tcp_json.get("end", {}).get("sum_received", {}).get("bits_per_second")
            or tcp_json.get("end", {}).get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        tcp_mbps = tcp_bps / 1e6
        print(f"  Stage 1 iperf3 TCP throughput: {tcp_mbps:.2f} Mbps")
        if tcp_mbps <= 0.3:
            raise RuntimeError(f"iperf3 TCP throughput {tcp_mbps:.2f} Mbps <= 0.3 Mbps minimum.")

        time.sleep(0.5)
        iperf_srv_udp = start_iperf_srv(5202)
        udp_res = run_cmd(
            [
                "docker",
                "exec",
                "access-ue-2",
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
            timeout_s=60.0,
        )
        if udp_res.returncode != 0:
            raise RuntimeError(f"iperf3 UDP failed (rc={udp_res.returncode}): {udp_res.stderr.strip()} {udp_res.stdout.strip()}")
        udp_json = json.loads(udp_res.stdout)
        udp_end = udp_json.get("end", {})
        udp_bps = float(
            udp_end.get("sum_received", {}).get("bits_per_second")
            or udp_end.get("sum", {}).get("bits_per_second")
            or udp_end.get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        udp_mbps = udp_bps / 1e6
        print(f"  Stage 1 iperf3 UDP throughput: {udp_mbps:.2f} Mbps")
        if udp_mbps <= 0.3:
            raise RuntimeError(f"iperf3 UDP throughput {udp_mbps:.2f} Mbps <= 0.3 Mbps minimum.")
    finally:
        run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
        for srv in (iperf_srv, iperf_srv_udp):
            if srv is None:
                continue
            try:
                srv.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait()

    for container, proc_name in RAN_UE_CONTAINERS:
        if not is_proc_running(container, proc_name):
            raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during Stage 1 data plane.")
    print("  OK: Stage 1 2-hop data-plane proof (ping + iperf3 TCP/UDP > 0.3 Mbps) passed.")


def run_stage2_parent_migration(
    cu_cp: ManagedProcess,
    iab_mt_2: ManagedProcess,
    iab_du_2: ManagedProcess,
    access_ue_2: ManagedProcess,
    iab2_ip: str,
    timeout_s: float = 45.0,
) -> None:
    print("[8/12] Stage 2: Dynamic Parent Migration via Broker Attenuation Sweep (IAB-DU-1 -> Donor-DU -> IAB-DU-1)...")

    base_reconf_sync = iab_mt_2.count_in_output("Processing reconfigurationWithSync")
    base_parent_donor = iab_mt_2.count_in_output("Applied PARENT_ROUTE_CFG parent=0x001")

    print("  Sweeping RF links: unmuting donor_du <-> iab_mt_2 (0 dB), ramping iab_du_1 <-> iab_mt_2 (4 -> 10 dB)...")
    broker_set_bidir("donor_du", "iab_mt_2", 0.0, muted=False)
    for atten in (4.0, 7.0, 10.0):
        broker_set_bidir("iab_du_1", "iab_mt_2", atten, muted=False)
        time.sleep(0.5)

    try:
        wait_until(
            "IAB-MT-2 Event A3 + intra-CU handover to Donor-DU (PCI=1)",
            lambda: (
                iab_mt_2.count_in_output("Processing reconfigurationWithSync") > base_reconf_sync
                and iab_mt_2.count_in_output("Applied PARENT_ROUTE_CFG parent=0x001") > base_parent_donor
            ),
            (cu_cp, iab_mt_2, iab_du_2, access_ue_2),
            timeout_s,
            poll_interval_s=0.25,
        )
    except TimeoutError:
        try:
            st = broker_cmd({"cmd": "status"})
            print("\n=== Broker status on Stage 2 timeout ===", file=sys.stderr)
            print(json.dumps(st, indent=2), file=sys.stderr)
        except Exception as exc:
            print(f"\n=== Broker status query failed: {exc} ===", file=sys.stderr)
        raise
    print("  Handover to Donor-DU completed; ramping iab_du_1 <-> iab_mt_2 to 60 dB and muting...")
    for atten in (18.0, 30.0, 45.0, 60.0):
        broker_set_bidir("iab_du_1", "iab_mt_2", atten, muted=False)
        time.sleep(0.25)
    broker_cut_link("iab_du_1", "iab_mt_2")
    time.sleep(1.5)

    if extract_ipv4("iab-mt-2", UE_TUN_IFACE, r"10\.53\.3\.\d+") != iab2_ip:
        raise RuntimeError(f"IAB-MT-2 oaibap0 IP changed across migration (expected {iab2_ip}).")
    if not has_sctp_estab("iab-du-2", "10.53.1.10:38472", local_ip=iab2_ip):
        raise RuntimeError(f"IAB-DU-2 F1-C SCTP association did not survive migration to Donor-DU.")

    print("  OK: IAB-MT-2 migrated to Donor-DU (PCI=1) with oaibap0 & IAB-DU-2 F1-C preserved.")
    run_strict_ping("access-ue-2", "Stage 2a post-migration (under Donor-DU) ICMP ping")

    # Reverse sweep back to IAB-DU-1 (PCI=2) so Stage 3 begins on active 2-hop chain
    base_reconf_sync_2 = iab_mt_2.count_in_output("Processing reconfigurationWithSync")
    base_parent_hop1 = iab_mt_2.count_in_output("Applied PARENT_ROUTE_CFG parent=0x002")

    print("  Reverse sweep: restoring iab_du_1 <-> iab_mt_2 (0 dB), ramping donor_du <-> iab_mt_2 (4 -> 10 dB)...")
    broker_set_bidir("iab_du_1", "iab_mt_2", 0.0, muted=False)
    for atten in (4.0, 7.0, 10.0):
        broker_set_bidir("donor_du", "iab_mt_2", atten, muted=False)
        time.sleep(0.5)

    wait_until(
        "IAB-MT-2 Event A3 + intra-CU handover back to IAB-DU-1 (PCI=2)",
        lambda: (
            iab_mt_2.count_in_output("Processing reconfigurationWithSync") > base_reconf_sync_2
            and iab_mt_2.count_in_output("Applied PARENT_ROUTE_CFG parent=0x002") > base_parent_hop1
        ),
        (cu_cp, iab_mt_2, iab_du_2, access_ue_2),
        timeout_s,
        poll_interval_s=0.25,
    )
    print("  Reverse handover to IAB-DU-1 completed; ramping donor_du <-> iab_mt_2 to 60 dB and muting...")
    for atten in (18.0, 30.0, 45.0, 60.0):
        broker_set_bidir("donor_du", "iab_mt_2", atten, muted=False)
        time.sleep(0.25)
    broker_cut_link("donor_du", "iab_mt_2")
    time.sleep(1.5)

    if not has_sctp_estab("iab-du-2", "10.53.1.10:38472", local_ip=iab2_ip):
        raise RuntimeError("IAB-DU-2 F1-C SCTP association did not survive reverse migration to IAB-DU-1.")
    run_strict_ping("access-ue-2", "Stage 2b reverse-migration (back to IAB-DU-1) ICMP ping")
    print("  OK: Stage 2 dynamic parent migration (round-trip) PASSED.")


def run_stage3_bh_rlf_and_recovery(
    cu_cp: ManagedProcess,
    iab_mt_1: ManagedProcess,
    iab_du_1: ManagedProcess,
    iab_mt_2: ManagedProcess,
    iab_du_2: ManagedProcess,
    access_ue_2: ManagedProcess,
    iab1_ip: str,
    iab2_ip: str,
    timeout_s: float = 45.0,
) -> None:
    print("[9/12] Stage 3: Live BH RLF Cut, Downstream Propagation & Sub-T311 Recovery...")
    verify_broker_rf_isolation()

    mt1_rlf_needles = ("Emitted BH_RLF_EVENT", "BH RLF detected on peer BAP 0x001")
    mt2_ind_needles = ("Upstream BH_RLF_INDICATION from",)
    mt1_rec_needles = ("BH RLF recovered on peer BAP 0x001",)
    mt2_rec_needles = ("Upstream BH_RLF_RECOVERY_INDICATION from", "emitted BH_RLF_NORMAL", "BH RLF recovered on peer BAP")

    base_mt1_rlf = iab_mt_1.count_any_in_output(mt1_rlf_needles)
    base_mt1_reest = iab_mt_1.count_in_output("Initiating RRC re-establishment")
    base_mt2_ind = iab_mt_2.count_any_in_output(mt2_ind_needles)
    base_mt1_rec = iab_mt_1.count_any_in_output(mt1_rec_needles)
    base_mt2_rec = iab_mt_2.count_any_in_output(mt2_rec_needles)

    print("  Cutting Hop-1 backhaul link (donor_du <-> iab_mt_1)...")
    broker_cut_link("donor_du", "iab_mt_1")

    stage3_timeout = max(timeout_s, 60.0)
    try:
        wait_until(
            "IAB-MT-1 BH_RLF_EVENT + IAB-DU-1 downstream BH_RLF_INDICATION -> IAB-MT-2",
            lambda: (
                iab_mt_1.count_any_in_output(mt1_rlf_needles) > base_mt1_rlf
                and iab_mt_1.count_in_output("Initiating RRC re-establishment") > base_mt1_reest
                and iab_mt_2.count_any_in_output(mt2_ind_needles) > base_mt2_ind
            ),
            (cu_cp, iab_mt_1, iab_du_1, iab_mt_2, iab_du_2, access_ue_2),
            timeout_s=stage3_timeout,
            poll_interval_s=0.1,
        )
        print("  OK: IAB-MT-1 detected BH RLF and IAB-DU-1 propagated BH_RLF_INDICATION downstream to IAB-MT-2.")

        # Restore within T311 (< 3000 ms) so IAB-MT-1 completes RRC Reestablishment cleanly.
        time.sleep(1.0)
        print("  Restoring Hop-1 backhaul link (donor_du <-> iab_mt_1 @ 0.0 dB) within T311...")
        broker_set_bidir("donor_du", "iab_mt_1", 0.0, muted=False)

        wait_until(
            "IAB-MT-1 RRC Reestablishment + BH_RLF_RECOVERY_INDICATION / BH_RLF_NORMAL to IAB-MT-2",
            lambda: (
                iab_mt_1.count_any_in_output(mt1_rec_needles) > base_mt1_rec
                and iab_mt_2.count_any_in_output(mt2_rec_needles) > base_mt2_rec
            ),
            (cu_cp, iab_mt_1, iab_du_1, iab_mt_2, iab_du_2, access_ue_2),
            timeout_s=stage3_timeout,
            poll_interval_s=0.25,
        )
    except TimeoutError:
        print(
            f"\n=== Stage 3 Timeout Counts: mt1_rlf={iab_mt_1.count_any_in_output(mt1_rlf_needles)}>{base_mt1_rlf}, "
            f"mt1_reest={iab_mt_1.count_in_output('Initiating RRC re-establishment')}>{base_mt1_reest}, "
            f"mt2_ind={iab_mt_2.count_any_in_output(mt2_ind_needles)}>{base_mt2_ind}, "
            f"mt1_rec={iab_mt_1.count_any_in_output(mt1_rec_needles)}>{base_mt1_rec}, "
            f"mt2_rec={iab_mt_2.count_any_in_output(mt2_rec_needles)}>{base_mt2_rec} ===",
            file=sys.stderr,
        )
        for label, proc_obj in (("iab-mt-1", iab_mt_1), ("iab-mt-2", iab_mt_2)):
            with proc_obj._lock:
                recent = [
                    ln
                    for ln in proc_obj.output_tail
                    if any(k in ln for k in ("BAP", "RLF", "RRC", "Timer", "re-establishment", "BH_RLF"))
                ][-25:]
            print(f"\n=== {label} relevant RLF/BAP/RRC lines ===", file=sys.stderr)
            for ln in recent:
                print(ln, file=sys.stderr)
        try:
            st = broker_cmd({"cmd": "status"})
            print("\n=== Broker status on Stage 3 timeout ===", file=sys.stderr)
            print(json.dumps(st, indent=2), file=sys.stderr)
        except Exception as exc:
            print(f"\n=== Broker status query failed: {exc} ===", file=sys.stderr)
        raise
    time.sleep(2.0)

    if not has_sctp_estab("iab-du-1", "10.53.1.10:38472", local_ip=iab1_ip):
        raise RuntimeError("IAB-DU-1 F1-C SCTP did not recover after BH RLF restoration.")
    if not has_sctp_estab("iab-du-2", "10.53.1.10:38472", local_ip=iab2_ip):
        raise RuntimeError("IAB-DU-2 F1-C SCTP did not recover after BH RLF restoration.")

    wait_pdu_session_user_plane_ready("access-ue-2", timeout_s=20.0)
    run_strict_ping("access-ue-2", "Stage 3 post-BH-RLF recovery ICMP ping")
    print("  OK: Stage 3 BH RLF propagation, sub-T311 recovery, and Access-UE-2 ping resumption PASSED.")


def print_diagnostic_tails(procs: list[ManagedProcess]) -> None:
    print("\n=== Diagnostic Log Tails ===", file=sys.stderr)
    for label, path in (
        ("logs/ocudu/cu_cp.log", OCUDU_LOG_DIR / "cu_cp.log"),
        ("logs/ocudu/cu_up.log", OCUDU_LOG_DIR / "cu_up.log"),
        ("logs/ocudu/du.log", OCUDU_LOG_DIR / "du.log"),
        ("logs/ocudu/du_hop1_2hop.log", OCUDU_LOG_DIR / "du_hop1_2hop.log"),
        ("logs/ocudu/du_hop2.log", OCUDU_LOG_DIR / "du_hop2.log"),
    ):
        print(f"--- {label} (last 30 lines) ---", file=sys.stderr)
        print(read_tail(path, max_lines=30), file=sys.stderr)
    for proc in procs:
        print(f"--- {proc.container} stdout/stderr (last 30 lines) ---", file=sys.stderr)
        print(proc.tail_text(max_lines=30), file=sys.stderr)


def verify_flushed_ocudu_logs() -> None:
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"
    du_hop1_log = OCUDU_LOG_DIR / "du_hop1_2hop.log"
    du_hop2_log = OCUDU_LOG_DIR / "du_hop2.log"

    if not (
        log_contains_all(cu_cp_log, ("N2: Connection", "NGAP"))
        and (
            log_contains_all(cu_cp_log, ('"NG Setup Procedure" finished successfully',))
            or log_contains_all(cu_cp_log, ("Connected to AMF",))
        )
    ):
        raise RuntimeError(f"Flushed {cu_cp_log} missing expected NGAP setup confirmation.")
    if not log_contains_all(cu_cp_log, ("Sending IAB RRCReconfiguration",)):
        raise RuntimeError(f"Flushed {cu_cp_log} missing IAB RRCReconfiguration confirmation.")
    if not (
        log_contains_all(cu_up_log, ("E1",))
        and (
            log_contains_all(cu_up_log, ('"E1AP CU-UP Setup Procedure" finalized',))
            or log_contains_all(cu_up_log, ("GNB-CU-UP-E1SetupResponse",))
        )
    ):
        raise RuntimeError(f"Flushed {cu_up_log} missing expected E1AP setup confirmation.")
    if not log_contains_all(du_log, ("F1SetupResponse", "Cell was activated")):
        raise RuntimeError(f"Flushed {du_log} missing expected F1SetupResponse / Cell was activated.")
    if not log_contains_all(du_log, (f"BAP TUN {DONOR_TUN_IFACE} configured with {DONOR_TUN_IP}/24",)):
        raise RuntimeError(f"Flushed {du_log} missing BAP TUN {DONOR_TUN_IFACE} startup confirmation.")
    if not log_contains_all(du_hop1_log, ("IAB-DU dynamic bind ready:", "F1SetupResponse", "Cell was activated")):
        raise RuntimeError(f"Flushed {du_hop1_log} missing dynamic bind / F1SetupResponse / Cell activation.")
    if not log_contains_all(du_hop2_log, ("IAB-DU dynamic bind ready:", "F1SetupResponse", "Cell was activated")):
        raise RuntimeError(f"Flushed {du_hop2_log} missing dynamic bind / F1SetupResponse / Cell activation.")


def run_pcap_verification() -> None:
    print("[12/12] Running PCAP verification for profile 'phase6-2hop' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase6-2hop",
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
            "phase6-2hop",
            "--allow-lab-open5gs",
            "--pcap-dir",
            "./pcaps",
        ]

    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def build_processes() -> tuple[ManagedProcess, ...]:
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
            "/configs/cu_cp_iab_2hop.yml",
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
            "/configs/du_zmq_iab_donor.yml",
        ],
    )
    iab_mt_1 = ManagedProcess(
        "iab-mt-1",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "iab-mt-1",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_iab_mt_zmq.conf --iab-mt --iab-ipc-uds /run/iab-ipc/iab_ctrl.sock",
        ],
    )
    iab_du_1 = ManagedProcess(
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
            "/configs/du_zmq_iab_hop1_2hop.yml",
        ],
    )
    iab_mt_2 = ManagedProcess(
        "iab-mt-2",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "iab-mt-2",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_iab_mt2_zmq.conf --iab-mt --iab-ipc-uds /run/iab-ipc2/iab_ctrl.sock",
        ],
    )
    iab_du_2 = ManagedProcess(
        "iab-du-2",
        "odu",
        [
            "docker",
            "exec",
            "iab-du-2",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/du/odu",
            "-c",
            "/configs/du_zmq_iab_hop2.yml",
        ],
    )
    access_ue_2 = ManagedProcess(
        "access-ue-2",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "access-ue-2",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_access_iab_hop2_zmq.conf",
        ],
    )
    return cu_cp, cu_up, donor_du, iab_mt_1, iab_du_1, iab_mt_2, iab_du_2, access_ue_2


def _install_signal_handlers() -> None:
    def _on_signal(signum: int, _frame: object) -> None:
        # Reset to SIG_IGN during cleanup so repeated signals do not interrupt teardown.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print(f"\nReceived signal {signum}; tearing down 2-hop RAN/UE processes...", file=sys.stderr)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
    _install_signal_handlers()

    parser = argparse.ArgumentParser(description="Automated Phase 6 2-Hop IAB E2E + Migration + BH RLF runner.")
    parser.add_argument("--ran-timeout", type=float, default=35.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / TUN timeout in seconds.")
    parser.add_argument(
        "--keep-2hop-stack",
        action="store_true",
        help="Leave docker-compose.iab-2hop.yml running instead of restoring default docker-compose.yml.",
    )
    args = parser.parse_args()

    try:
        bring_up_2hop_stack()
        try:
            prepare_clean_state()
            configure_donor_routes_and_sysctls()

            print("[3/12] Starting OCUDU Donor CU-CP, CU-UP, and Donor-DU (ocudubap0 @ 10.53.3.1/24)...")
            cu_cp, cu_up, donor_du, iab_mt_1, iab_du_1, iab_mt_2, iab_du_2, access_ue_2 = build_processes()
            started_procs: list[ManagedProcess] = []

            try:
                initial_gnb_count = count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1")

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
                print("  OK: Donor CU-CP, CU-UP, and Donor-DU active.")

                print("[4/12] Starting Hop-1 iab-mt-1 & iab-du-1 (PCI=2, iab_support=true)...")
                iab_mt_1.start()
                started_procs.append(iab_mt_1)

                required_mt_logs = (
                    "Configured BAP entity",
                    "Assigned IP",
                    "Added BH-RLC channel",
                    "Created backhaul TUN interface oaibap0",
                )
                wait_until(
                    "iab-mt-1 RRCReconfiguration, oaibap0 IPv4, and IAB IPC UDS",
                    lambda: (
                        iface_is_up("iab-mt-1", UE_TUN_IFACE)
                        and extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+") is not None
                        and iab_mt_1.output_contains_all(required_mt_logs)
                        and socket_exists("iab-mt-1", "/run/iab-ipc/iab_ctrl.sock")
                    ),
                    iab_mt_1,
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                if iface_exists("iab-mt-1", ACCESS_TUN_IFACE):
                    raise RuntimeError("NAS separation failure: oaitun_ue1 created for iab-mt-1.")

                iab1_ip = extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+")
                assert iab1_ip is not None
                if iab1_ip == DONOR_TUN_IP:
                    raise RuntimeError(f"TNL IP collision: iab-mt-1 oaibap0 received Donor IP {DONOR_TUN_IP}.")
                configure_iab_node_host_routes("iab-mt-1", iab1_ip)
                time.sleep(1.5)

                iab_du_1.start()
                started_procs.append(iab_du_1)
                wait_until(
                    "iab-du-1 MT_READY bind, F1-C SCTP over wireless BAP, and ZMQ TX (:4558)",
                    lambda: iab_du_1.output_contains("started ===")
                    and has_sctp_estab("iab-du-1", "10.53.1.10:38472", local_ip=iab1_ip)
                    and has_tcp_listen("iab-du-1", 4558),
                    (iab_mt_1, iab_du_1),
                    args.ran_timeout,
                    poll_interval_s=0.5,
                )
                print(f"  OK: Hop-1 IAB-Node-1 active (oaibap0={iab1_ip}, PCI=2).")
                time.sleep(1.5)

                print("[5/12] Starting Hop-2 iab-mt-2 & iab-du-2 (PCI=3, 2-hop wireless BAP)...")
                iab_mt_2.start()
                started_procs.append(iab_mt_2)
                wait_until(
                    "iab-mt-2 RRCReconfiguration, oaibap0 IPv4, and IAB IPC UDS (/run/iab-ipc2)",
                    lambda: (
                        iface_is_up("iab-mt-2", UE_TUN_IFACE)
                        and extract_ipv4("iab-mt-2", UE_TUN_IFACE, r"10\.53\.3\.\d+") is not None
                        and iab_mt_2.output_contains_all(required_mt_logs)
                        and socket_exists("iab-mt-2", "/run/iab-ipc2/iab_ctrl.sock")
                    ),
                    (iab_mt_1, iab_du_1, iab_mt_2),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                if iface_exists("iab-mt-2", ACCESS_TUN_IFACE):
                    raise RuntimeError("NAS separation failure: oaitun_ue1 created for iab-mt-2.")

                iab2_ip = extract_ipv4("iab-mt-2", UE_TUN_IFACE, r"10\.53\.3\.\d+")
                assert iab2_ip is not None
                if iab2_ip in (DONOR_TUN_IP, iab1_ip):
                    raise RuntimeError(
                        f"TNL IP collision: iab-mt-2 oaibap0={iab2_ip} collides with Donor={DONOR_TUN_IP} or Hop-1={iab1_ip}."
                    )
                configure_iab_node_host_routes("iab-mt-2", iab2_ip)
                time.sleep(1.5)

                iab_du_2.start()
                started_procs.append(iab_du_2)
                wait_until(
                    "iab-du-2 MT_READY bind, 2-hop F1-C SCTP, Proc 32 PARENT_ROUTE_CFG (parent=0x002), ZMQ TX (:4564)",
                    lambda: iab_du_2.output_contains("started ===")
                    and has_sctp_estab("iab-du-2", "10.53.1.10:38472", local_ip=iab2_ip)
                    and has_tcp_listen("iab-du-2", 4564)
                    and iab_mt_2.output_contains("Applied PARENT_ROUTE_CFG parent=0x002"),
                    (iab_mt_1, iab_du_1, iab_mt_2, iab_du_2),
                    args.ran_timeout,
                    poll_interval_s=0.5,
                )
                print(f"  OK: Hop-2 IAB-Node-2 active (oaibap0={iab2_ip}, parent=0x002, PCI=3).")
                time.sleep(1.5)

                print("[6/12] Starting access-ue-2 (IMSI 001010123456782) on Hop-2 IAB-DU-2 (PCI=3)...")
                access_ue_2.start()
                started_procs.append(access_ue_2)
                wait_until(
                    "access-ue-2 oaitun_ue1 IPv4 (10.45.x.x)",
                    lambda: (
                        iface_is_up("access-ue-2", ACCESS_TUN_IFACE)
                        and extract_ipv4("access-ue-2", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+") is not None
                    ),
                    (iab_mt_1, iab_du_1, iab_mt_2, iab_du_2, access_ue_2),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                access_ue_ip = extract_ipv4("access-ue-2", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+")
                assert access_ue_ip is not None
                print(f"  OK: access-ue-2 registered via Hop-2 IAB-DU-2 (oaitun_ue1={access_ue_ip}).")
                verify_broker_rf_isolation()

                # Stage 1: 2-Hop Data Plane
                run_stage1_data_plane_proof(access_ue_ip)

                # Stage 2: Dynamic Parent Migration
                run_stage2_parent_migration(cu_cp, iab_mt_2, iab_du_2, access_ue_2, iab2_ip)

                # Stage 3: BH RLF Cut, Downstream Propagation & Recovery
                run_stage3_bh_rlf_and_recovery(
                    cu_cp, iab_mt_1, iab_du_1, iab_mt_2, iab_du_2, access_ue_2, iab1_ip, iab2_ip
                )
            except Exception as exc:
                print(f"\nERROR: {exc}", file=sys.stderr)
                print_diagnostic_tails(started_procs)
                return 1
            finally:
                print("[10/12] Tearing down RAN/UE processes cleanly...")
                teardown_processes(started_procs)

            print("[11/12] Verifying flushed OCUDU logs (cu_cp, cu_up, du, du_hop1_2hop, du_hop2)...")
            verify_flushed_ocudu_logs()
            print("  OK: Flushed OCUDU logs confirmed NGAP/E1/Donor-DU/Hop-1/Hop-2 startup.")

            run_pcap_verification()
        finally:
            if not args.keep_2hop_stack:
                restore_default_stack()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 6 2-Hop End-to-End, Parent Migration & BH RLF verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
