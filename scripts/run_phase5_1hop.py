#!/usr/bin/env python3
"""Automated, non-interactive Phase 5 1-Hop End-to-End IAB over ZMQ runner.

Verifies:
1. 4-node RF-isolated ZMQ matrix (donor_du <-> iab_mt_1, iab_du_1 <-> access_ue_1;
   donor_du <-> access_ue_1 muted) via docker-compose.iab-1hop.yml.
2. Dual-subscriber Open5GS provisioning (001010123456780 + 001010123456781).
3. Colocated Duranta IAB-MT (iab-mt-1) <-> OCUDU IAB-DU (iab-du-1) SHM + UDS IPC
   handshake (MT_READY -> dynamic oaibap0 IP discovery -> DU_READY -> F1Setup over
   wireless BAP -> E1AP Proc 24 IAB-UPTNLAddressUpdate).
4. Standard Access-UE-1 (iab_mt=0, IMSI 001010123456781) attachment to IAB-DU-1 (PCI=2)
   -> oaitun_ue1 PDU session (10.45.x.x).
5. End-to-end data plane proof over wireless F1 backhaul:
   - ICMP ping (0% loss)
   - iperf3 TCP (-t 5, > 0.5 Mbps) and UDP (-u -b 2M -t 5, > 0.5 Mbps)
   - Zero process crashes, clean teardown, flushed OCUDU logs, and tshark PCAP
     verification (--profile phase5-1hop --allow-lab-open5gs).
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import shutil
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
    popen: subprocess.Popen[str] | None = None
    output_tail: collections.deque[str] = field(default_factory=lambda: collections.deque(maxlen=20000))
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

    def tail_text(self, max_lines: int = 40) -> str:
        with self._lock:
            lines = list(self.output_tail)[-max_lines:]
        return "\n".join(lines) if lines else "<no stdout/stderr captured>"


def run_cmd(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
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


def wait_compose_healthy(compose_file: Path, healthy_services: tuple[str, ...], running_services: tuple[str, ...], timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        services = get_compose_services(compose_file)
        ok = True
        for svc in healthy_services:
            info = services.get(svc)
            if not info or info.get("State") != "running" or info.get("Health") != "healthy":
                last_err = f"service '{svc}' state={info.get('State') if info else 'missing'} health={info.get('Health') if info else 'missing'}"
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
        tun_res = run_cmd(["docker", "exec", c, "test", "-c", "/dev/net/tun"], check=False)
        if tun_res.returncode != 0:
            raise RuntimeError(f"/dev/net/tun missing inside '{c}'.")

    for c, tool in (("open5gs", "iperf3"), ("access-ue-1", "iperf3")):
        chk = run_cmd(["docker", "exec", c, "which", tool], check=False)
        if chk.returncode != 0:
            raise RuntimeError(f"Required tool '{tool}' missing inside '{c}'.")

    print("  OK: 1-hop stack healthy; SCTP, /dev/net/tun, and iperf3 verified.")


def restore_default_stack() -> None:
    print("  Restoring default 5-container compose stack (docker-compose.yml)...")
    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_DEFAULT_FILE), "up", "-d", "--remove-orphans"],
        check=False,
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
    res = run_cmd(["docker", "compose", "-f", str(COMPOSE_1HOP_FILE), "restart", "zmq-rf-broker"], check=False)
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
    proc: ManagedProcess,
    timeout_s: float,
    poll_interval_s: float = 0.25,
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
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

    # Confirm ZMQ RF broker traffic stays on eth0 while CU-CP/CU-UP traffic takes oaibap0.
    r_broker = run_cmd(["docker", "exec", "iab-mt-1", "ip", "route", "get", "10.53.1.15"], check=True)
    if "dev eth0" not in r_broker.stdout:
        raise RuntimeError(f"Expected 10.53.1.15 to route via eth0, got: {r_broker.stdout.strip()}")
    r_cucp = run_cmd(["docker", "exec", "iab-mt-1", "ip", "route", "get", "10.53.1.10"], check=True)
    if f"dev {UE_TUN_IFACE}" not in r_cucp.stdout or f"src {iab_ip}" not in r_cucp.stdout:
        raise RuntimeError(f"Expected 10.53.1.10 to route via {UE_TUN_IFACE} src {iab_ip}, got: {r_cucp.stdout.strip()}")


def verify_broker_rf_isolation() -> None:
    py_cmd = (
        "import json, socket\n"
        "s = socket.create_connection(('10.53.1.15', 5555), timeout=5.0)\n"
        "s.sendall(b'{\"cmd\":\"status\"}\\n')\n"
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
    status = json.loads(res.stdout.strip())
    if not status.get("ok"):
        raise RuntimeError(f"Broker status failed: {status}")

    nodes = {n["name"]: n for n in status.get("nodes", [])}
    for req_node in ("donor_du", "iab_mt_1", "iab_du_1", "access_ue_1"):
        if req_node not in nodes or not nodes[req_node].get("attached"):
            raise RuntimeError(f"Expected broker node '{req_node}' attached, got: {nodes.get(req_node)}")

    active_pairs = {(l["tx"], l["rx"]) for l in status.get("links", [])}
    if ("donor_du", "access_ue_1") in active_pairs or ("access_ue_1", "donor_du") in active_pairs:
        raise RuntimeError(f"RF isolation failure: donor_du <-> access_ue_1 is unmuted: {active_pairs}")
    expected = {
        ("donor_du", "iab_mt_1"),
        ("iab_mt_1", "donor_du"),
        ("iab_du_1", "access_ue_1"),
        ("access_ue_1", "iab_du_1"),
    }
    if not expected.issubset(active_pairs):
        raise RuntimeError(f"Missing expected active RF links {expected}; got {active_pairs}")
    print(f"  OK: ZMQ RF broker verified (4 attached nodes; donor_du <-> access_ue_1 muted).")


def wait_pdu_session_user_plane_ready(timeout_s: float = 12.0) -> None:
    # nr-uesoftmodem brings up oaitun_ue1 upon NAS PDU Session Establishment Accept before
    # RRCReconfigurationComplete -> E1AP BearerContextModification -> NGAP PDUSessionResourceSetupResponse
    # -> Open5GS PFCP Session Modification finishes across the wireless backhaul.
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


def run_data_plane_proof(access_ue_ip: str) -> None:
    print(f"[7/9] Waiting for UPF/CU-UP DRB settle and running data-plane proof (oaitun_ue1 {access_ue_ip} <-> open5gs 10.45.0.1)...")
    wait_pdu_session_user_plane_ready()

    # 1. ICMP ping (strict 5/5, 0% packet loss)
    ping_cmd = f"ip -4 addr show {ACCESS_TUN_IFACE} && ping -I {ACCESS_TUN_IFACE} -c 5 -W 5 10.45.0.1"
    ping_res = run_cmd(["docker", "exec", "access-ue-1", "bash", "-lc", ping_cmd], check=False)
    print(ping_res.stdout.rstrip())
    if ping_res.returncode != 0 or not re.search(r"\b0(?:\.0+)?%\s+packet loss", ping_res.stdout):
        raise RuntimeError(
            f"ICMP ping failed (rc={ping_res.returncode}): {ping_res.stdout.strip()} {ping_res.stderr.strip()}"
        )
    print("  OK: ICMP ping passed (5/5, 0% packet loss).")

    # 2. iperf3 TCP & UDP
    iperf_srv = subprocess.Popen(
        ["docker", "exec", "open5gs", "iperf3", "-s", "-B", "10.45.0.1", "-p", "5201"],
        cwd=WORKSPACE_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if iperf_srv.poll() is not None:
                out = iperf_srv.stdout.read() if iperf_srv.stdout else ""
                raise RuntimeError(f"iperf3 server exited early ({iperf_srv.returncode}): {out}")
            if has_tcp_listen("open5gs", 5201):
                break
            time.sleep(0.2)
        else:
            raise TimeoutError("Timed out waiting for iperf3 server on open5gs:5201.")

        # TCP test (-t 5)
        tcp_res = run_cmd(
            ["docker", "exec", "access-ue-1", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5201", "-t", "5", "-J"],
            check=False,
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
        print(f"  iperf3 TCP throughput: {tcp_mbps:.2f} Mbps")
        if tcp_mbps <= 0.5:
            raise RuntimeError(f"iperf3 TCP throughput {tcp_mbps:.2f} Mbps <= 0.5 Mbps minimum.")

        # UDP test (-u -b 2M -t 5)
        udp_res = run_cmd(
            ["docker", "exec", "access-ue-1", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5201", "-u", "-b", "2M", "-t", "5", "-J"],
            check=False,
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
        print(f"  iperf3 UDP throughput: {udp_mbps:.2f} Mbps")
        if udp_mbps <= 0.5:
            raise RuntimeError(f"iperf3 UDP throughput {udp_mbps:.2f} Mbps <= 0.5 Mbps minimum.")
    finally:
        run_cmd(["docker", "exec", "open5gs", "pkill", "-TERM", "-x", "iperf3"], check=False)
        try:
            iperf_srv.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            iperf_srv.kill()
            iperf_srv.wait()

    # Verify zero process crashes across all 6 RAN/UE containers.
    for container, proc_name in RAN_UE_CONTAINERS:
        if not is_proc_running(container, proc_name):
            raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during data-plane transfer.")
    print("  OK: iperf3 TCP & UDP (> 0.5 Mbps) passed with zero process crashes.")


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


def verify_flushed_ocudu_logs() -> None:
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"
    du_hop1_log = OCUDU_LOG_DIR / "du_hop1.log"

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


def run_pcap_verification() -> None:
    print("[9/9] Running PCAP verification for profile 'phase5-1hop' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase5-1hop",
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
            "phase5-1hop",
            "--allow-lab-open5gs",
            "--pcap-dir",
            "./pcaps",
        ]

    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def build_processes() -> tuple[ManagedProcess, ManagedProcess, ManagedProcess, ManagedProcess, ManagedProcess, ManagedProcess]:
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
            "/configs/cu_cp_iab.yml",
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
    iab_mt = ManagedProcess(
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
            "/configs/du_zmq_iab_hop1.yml",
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
    )
    return cu_cp, cu_up, donor_du, iab_mt, iab_du, access_ue


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated Phase 5 1-Hop E2E IAB over ZMQ runner.")
    parser.add_argument("--ran-timeout", type=float, default=30.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / TUN timeout in seconds.")
    parser.add_argument(
        "--keep-1hop-stack",
        action="store_true",
        help="Leave docker-compose.iab-1hop.yml running instead of restoring default docker-compose.yml.",
    )
    args = parser.parse_args()

    try:
        bring_up_1hop_stack()
        try:
            prepare_clean_state()
            configure_donor_routes_and_sysctls()

            print("[3/9] Starting OCUDU Donor CU-CP, CU-UP, and Donor-DU (ocudubap0 @ 10.53.3.1/24)...")
            cu_cp, cu_up, donor_du, iab_mt, iab_du, access_ue = build_processes()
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

                print("[4/9] Starting iab-mt-1 (--iab-mt --iab-ipc-uds) and waiting for oaibap0 + /32 routes...")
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
                    lambda: (
                        iface_is_up("iab-mt-1", UE_TUN_IFACE)
                        and extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+") is not None
                        and iab_mt.output_contains_all(required_mt_logs)
                        and socket_exists("iab-mt-1", "/run/iab-ipc/iab_ctrl.sock")
                    ),
                    iab_mt,
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                if iface_exists("iab-mt-1", ACCESS_TUN_IFACE):
                    raise RuntimeError("NAS separation failure: oaitun_ue1 created for iab-mt-1.")

                iab_ip = extract_ipv4("iab-mt-1", UE_TUN_IFACE, r"10\.53\.3\.\d+")
                assert iab_ip is not None
                if iab_ip == DONOR_TUN_IP:
                    raise RuntimeError(f"TNL IP collision: oaibap0 received Donor IP {DONOR_TUN_IP}.")

                configure_iab_node_host_routes(iab_ip)
                print(f"  OK: iab-mt-1 attached; dynamically discovered oaibap0={iab_ip}; /32 routes installed.")
                time.sleep(2.0)

                print(f"[5/9] Starting colocated iab-du-1 (du_role: iab_du, dynamic bind on {iab_ip})...")
                iab_du.start()
                started_procs.append(iab_du)
                wait_until(
                    "iab-du-1 MT_READY bind, F1-C SCTP over wireless BAP, and ZMQ TX (:4558)",
                    lambda: iab_du.output_contains("started ===")
                    and has_sctp_estab("iab-du-1", "10.53.1.10:38472", local_ip=iab_ip)
                    and has_tcp_listen("iab-du-1", 4558),
                    iab_du,
                    args.ran_timeout,
                    poll_interval_s=0.5,
                )
                print(f"  OK: iab-du-1 dynamic F1Setup complete and cell PCI=2 active (ZMQ :4558).")
                time.sleep(1.5)

                print("[6/9] Starting access-ue-1 (IMSI 001010123456781, standard UE) and verifying RF isolation...")
                access_ue.start()
                started_procs.append(access_ue)
                wait_until(
                    "access-ue-1 oaitun_ue1 IPv4 (10.45.x.x)",
                    lambda: (
                        iface_is_up("access-ue-1", ACCESS_TUN_IFACE)
                        and extract_ipv4("access-ue-1", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+") is not None
                    ),
                    access_ue,
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                access_ue_ip = extract_ipv4("access-ue-1", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+")
                assert access_ue_ip is not None
                print(f"  OK: access-ue-1 registered via IAB-DU-1 (oaitun_ue1={access_ue_ip}).")
                verify_broker_rf_isolation()

                run_data_plane_proof(access_ue_ip)
            except Exception as exc:
                print(f"\nERROR: {exc}", file=sys.stderr)
                print_diagnostic_tails(started_procs)
                return 1
            finally:
                print("[8/9] Tearing down RAN/UE processes cleanly...")
                teardown_processes(started_procs)

            print("  Verifying flushed OCUDU logs (cu_cp, cu_up, du, du_hop1)...")
            verify_flushed_ocudu_logs()
            print("  OK: Flushed OCUDU logs confirmed NGAP/E1/Donor-DU/Hop-1 IAB-DU startup.")

            run_pcap_verification()
        finally:
            if not args.keep_1hop_stack:
                restore_default_stack()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 5 1-Hop End-to-End IAB over ZMQ verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
