#!/usr/bin/env python3
"""Automated, non-interactive Phase 4 Dynamic Routing & Donor-DU IP<->BAP ZMQ runner.

Verifies:
1. OCUDU Donor-DU (configs/ocudu/du_zmq_iab_donor.yml, du_role=donor_du) opens
   /dev/net/tun, creates ocudubap0 (10.53.3.1/24), advertises bap_address=1 in
   F1SetupRequest, and starts ZMQ + SIB1 iab-Support-r16.
2. Duranta IAB-MT (configs/duranta/ue_iab_mt_zmq.conf, --iab-mt) attaches under
   CU-CP dynamic topology engine (cu_cp_iab.yml + iab_allow_unauth_open5gs=true):
   - F1AP proc 34 IABTNLAddressAllocation excludes .1 and allocates 10.53.3.x
   - F1AP UEContextModification sets up BH-RLC channel 1
   - RRCReconfiguration configures BAP + oaibap0 (10.53.3.10/24); oaitun_ue1 absent
   - F1AP proc 32 BAPMappingConfiguration installs dynamic DL IP-to-L2 & routing on Donor-DU
3. Bidirectional UDP echo (multi-packet DL+UL roundtrip, 0% loss) AND
   bidirectional SCTP client/server handshake + payload echo (IPPROTO_SCTP)
   between ocudubap0 (10.53.3.1) and oaibap0 (10.53.3.x) over BH-RLC <-> MAC <-> ZMQ.
4. Clean teardown, flushed log verification, and tshark PCAP verification
   (--profile phase4-routing --allow-lab-open5gs).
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
PCAP_DIR = WORKSPACE_ROOT / "pcaps"
OCUDU_LOG_DIR = WORKSPACE_ROOT / "logs" / "ocudu"
DURANTA_LOG_DIR = WORKSPACE_ROOT / "logs" / "duranta"
AMF_LOG_PATH = WORKSPACE_ROOT / "logs" / "open5gs" / "amf.log"

RAN_UE_CONTAINERS: tuple[tuple[str, str], ...] = (
    ("duranta-ue", "nr-uesoftmodem"),
    ("ocudu-du", "odu"),
    ("ocudu-cu-up", "ocuup"),
    ("ocudu-cu-cp", "ocucp"),
)

DONOR_TUN_IFACE = "ocudubap0"
DONOR_TUN_IP = "10.53.3.1"
UE_TUN_IFACE = "oaibap0"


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


def get_compose_services() -> dict[str, dict[str, str]]:
    res = run_cmd(["docker", "compose", "ps", "--format", "json"], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose ps failed: {res.stderr.strip()}")

    raw = res.stdout.strip()
    if not raw:
        raise RuntimeError("No running services reported by 'docker compose ps'. Run 'make up' first.")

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


def verify_prerequisites() -> None:
    print("[1/8] Checking Docker Compose service health, kernel SCTP, and /dev/net/tun on ocudu-du...")
    services = get_compose_services()

    for required_healthy in ("open5gs", "zmq-rf-broker"):
        info = services.get(required_healthy)
        if not info:
            raise RuntimeError(f"Service '{required_healthy}' not found in docker compose ps.")
        state = info.get("State", "")
        health = info.get("Health", "")
        if state != "running" or health != "healthy":
            raise RuntimeError(
                f"Service '{required_healthy}' is not healthy (State={state!r}, Health={health!r})."
            )

    for required_running in ("ocudu-cu-cp", "ocudu-cu-up", "ocudu-du", "duranta-ue"):
        info = services.get(required_running)
        if not info or info.get("State") != "running":
            state = info.get("State") if info else "missing"
            raise RuntimeError(f"Service '{required_running}' must be running (State={state!r}).")

    sctp_res = run_cmd(["docker", "exec", "open5gs", "checksctp"], check=False)
    sctp_output = f"{sctp_res.stdout}\n{sctp_res.stderr}"
    if sctp_res.returncode != 0 or "SCTP supported" not in sctp_output:
        raise RuntimeError(
            f"SCTP check failed in open5gs: rc={sctp_res.returncode}, "
            f"stdout={sctp_res.stdout.strip()!r}, stderr={sctp_res.stderr.strip()!r}"
        )

    tun_res = run_cmd(["docker", "exec", "ocudu-du", "test", "-c", "/dev/net/tun"], check=False)
    if tun_res.returncode != 0:
        raise RuntimeError(
            "/dev/net/tun character device missing inside ocudu-du. "
            "Ensure docker-compose.yml maps /dev/net/tun for ocudu-du and run 'make up'."
        )
    print("  OK: open5gs & zmq-rf-broker healthy; SCTP supported; /dev/net/tun present on ocudu-du.")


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
    print("  Restarting zmq-rf-broker for clean RF/ZMQ state...")
    res = run_cmd(["docker", "compose", "restart", "zmq-rf-broker"], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart zmq-rf-broker failed: {res.stderr.strip()}")

    deadline = time.monotonic() + timeout_s
    last_state = ""
    last_health = ""
    while time.monotonic() < deadline:
        info = get_compose_services().get("zmq-rf-broker")
        if info:
            last_state = info.get("State", "")
            last_health = info.get("Health", "")
            if last_state == "running" and last_health == "healthy":
                print("  OK: zmq-rf-broker restarted and healthy.")
                return
        time.sleep(0.5)

    raise TimeoutError(
        f"Timed out after {timeout_s:.1f}s waiting for zmq-rf-broker to become healthy "
        f"(State={last_state!r}, Health={last_health!r})."
    )


def prepare_clean_state() -> None:
    print("[2/8] Ensuring no stale RAN/UE processes, clearing old PCAPs/logs, and restarting zmq-rf-broker...")
    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "ocudu-cu-cp", "/pcaps")
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "ocudu-cu-cp", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "duranta-ue", "/logs/duranta")
    print(f"  Cleared {n_pcaps} PCAP(s), {n_ocudu_logs} OCUDU log(s), {n_duranta_logs} Duranta log(s).")
    restart_zmq_rf_broker()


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


def has_sctp_estab(container: str, peer_endpoint: str) -> bool:
    res = run_cmd(["docker", "exec", container, "ss", "-Spn"], check=False)
    if res.returncode != 0:
        return False
    return "ESTAB" in res.stdout and peer_endpoint in res.stdout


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


def extract_bap_ipv4(container: str, iface: str) -> str | None:
    out = get_iface_ipv4(container, iface)
    m = re.search(r"\binet\s+(10\.53\.3\.(\d+))/\d+", out)
    return m.group(1) if m else None


def read_tun_stats(container: str, iface: str) -> tuple[int, int]:
    cmd = [
        "docker",
        "exec",
        container,
        "python3",
        "-c",
        (
            f"from pathlib import Path; b=Path('/sys/class/net/{iface}/statistics'); "
            "print(int((b/'tx_packets').read_text().strip()), int((b/'rx_packets').read_text().strip()))"
        ),
    ]
    res = run_cmd(cmd, check=True)
    tx_s, rx_s = res.stdout.strip().split()
    return int(tx_s), int(rx_s)


def print_diagnostic_tails(procs: list[ManagedProcess]) -> None:
    print("\n=== Diagnostic Log Tails ===", file=sys.stderr)
    for label, path in (
        ("logs/ocudu/cu_cp.log", OCUDU_LOG_DIR / "cu_cp.log"),
        ("logs/ocudu/cu_up.log", OCUDU_LOG_DIR / "cu_up.log"),
        ("logs/ocudu/du.log", OCUDU_LOG_DIR / "du.log"),
    ):
        print(f"--- {label} (last 30 lines) ---", file=sys.stderr)
        print(read_tail(path, max_lines=30), file=sys.stderr)
    for proc in procs:
        print(f"--- {proc.container} stdout/stderr (last 30 lines) ---", file=sys.stderr)
        print(proc.tail_text(max_lines=30), file=sys.stderr)


def build_ran_ue_procs() -> tuple[ManagedProcess, ManagedProcess, ManagedProcess, ManagedProcess]:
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
    du = ManagedProcess(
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
    ue = ManagedProcess(
        "duranta-ue",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "duranta-ue",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_iab_mt_zmq.conf --iab-mt",
        ],
    )
    return cu_cp, cu_up, du, ue


def start_ran_stack(
    cu_cp: ManagedProcess,
    cu_up: ManagedProcess,
    du: ManagedProcess,
    started_procs: list[ManagedProcess],
    ran_timeout: float,
) -> None:
    initial_gnb_count = count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1")

    cu_cp.start()
    started_procs.append(cu_cp)
    wait_until(
        "CU-CP startup banner and N2/NGAP setup",
        lambda: cu_cp.output_contains("started ===")
        and (
            count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1") > initial_gnb_count
            or has_sctp_estab("ocudu-cu-cp", "10.53.1.2:38412")
        ),
        cu_cp,
        ran_timeout,
    )

    cu_up.start()
    started_procs.append(cu_up)
    wait_until(
        "CU-UP startup banner and E1 SCTP setup",
        lambda: cu_up.output_contains("started ===") and has_sctp_estab("ocudu-cu-up", "10.53.1.10:38462"),
        cu_up,
        ran_timeout,
    )

    du.start()
    started_procs.append(du)
    wait_until(
        "Donor-DU startup banner, F1-C SCTP, ZMQ TX listener (:4556), and ocudubap0 UP",
        lambda: du.output_contains("started ===")
        and has_sctp_estab("ocudu-du", "10.53.1.10:38472")
        and has_tcp_listen("ocudu-du", 4556)
        and iface_is_up("ocudu-du", DONOR_TUN_IFACE)
        and extract_bap_ipv4("ocudu-du", DONOR_TUN_IFACE) == DONOR_TUN_IP,
        du,
        ran_timeout,
    )
    time.sleep(1.0)


def run_bidirectional_udp_echo(ue_ip: str, count: int = 5) -> None:
    def _single_direction(
        label: str,
        srv_container: str,
        srv_ip: str,
        srv_port: int,
        cli_container: str,
        cli_ip: str,
        prefix: str,
    ) -> None:
        srv_code = (
            "import socket\n"
            f"s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "s.settimeout(20.0)\n"
            f"s.bind(({srv_ip!r}, {srv_port}))\n"
            "print('READY', flush=True)\n"
            f"for _ in range({count}):\n"
            "    data, addr = s.recvfrom(2048)\n"
            "    s.sendto(b'ECHO:' + data, addr)\n"
            "s.close()\n"
        )
        cli_code = (
            "import socket, sys\n"
            f"s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "s.settimeout(5.0)\n"
            f"s.bind(({cli_ip!r}, 0))\n"
            "ok = 0\n"
            f"for i in range({count}):\n"
            f"    msg = f'{prefix}-{{i}}'.encode()\n"
            f"    s.sendto(msg, ({srv_ip!r}, {srv_port}))\n"
            "    resp, _ = s.recvfrom(2048)\n"
            "    if resp != b'ECHO:' + msg:\n"
            "        raise RuntimeError(f'Mismatched echo {resp!r} != {msg!r}')\n"
            "    ok += 1\n"
            "s.close()\n"
            "print(f'OK:{ok}')\n"
        )
        srv = subprocess.Popen(
            ["docker", "exec", srv_container, "python3", "-c", srv_code],
            cwd=WORKSPACE_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert srv.stdout is not None
            ready_line = srv.stdout.readline().strip()
            if ready_line != "READY":
                stderr = srv.stderr.read() if srv.stderr else ""
                raise RuntimeError(f"{label}: UDP server failed to start (line={ready_line!r}, err={stderr!r})")

            cli_res = run_cmd(["docker", "exec", cli_container, "python3", "-c", cli_code], check=False)
            if cli_res.returncode != 0 or f"OK:{count}" not in cli_res.stdout:
                raise RuntimeError(
                    f"{label}: UDP client failed (rc={cli_res.returncode}, "
                    f"out={cli_res.stdout.strip()!r}, err={cli_res.stderr.strip()!r})"
                )
            srv_rc = srv.wait(timeout=10.0)
            if srv_rc != 0:
                stderr = srv.stderr.read() if srv.stderr else ""
                raise RuntimeError(f"{label}: UDP server exited {srv_rc}: {stderr!r}")
        finally:
            if srv.poll() is None:
                srv.kill()
                srv.wait()

    _single_direction("DL->UL UDP echo (ocudubap0 -> oaibap0 -> ocudubap0)", "duranta-ue", ue_ip, 19001, "ocudu-du", DONOR_TUN_IP, "PHASE4-UDP-DL")
    _single_direction("UL->DL UDP echo (oaibap0 -> ocudubap0 -> oaibap0)", "ocudu-du", DONOR_TUN_IP, 19002, "duranta-ue", ue_ip, "PHASE4-UDP-UL")
    print(f"  OK: Bidirectional UDP echo passed ({count}/{count} DL->UL + {count}/{count} UL->DL, 0% loss).")


def run_bidirectional_sctp_handshake(ue_ip: str) -> None:
    def _single_sctp(
        label: str,
        srv_container: str,
        srv_ip: str,
        srv_port: int,
        cli_container: str,
        cli_ip: str,
        payload: str,
    ) -> None:
        srv_code = (
            "import socket\n"
            "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_SCTP)\n"
            "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
            "s.settimeout(20.0)\n"
            f"s.bind(({srv_ip!r}, {srv_port}))\n"
            "s.listen(1)\n"
            "print('READY', flush=True)\n"
            "conn, peer = s.accept()\n"
            "conn.settimeout(10.0)\n"
            "data = conn.recv(2048)\n"
            "conn.sendall(b'SCTP-ACK:' + data)\n"
            "conn.close()\n"
            "s.close()\n"
        )
        cli_code = (
            "import socket\n"
            "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_SCTP)\n"
            "s.settimeout(15.0)\n"
            f"s.bind(({cli_ip!r}, 0))\n"
            f"s.connect(({srv_ip!r}, {srv_port}))\n"
            f"msg = {payload!r}.encode()\n"
            "s.sendall(msg)\n"
            "resp = s.recv(2048)\n"
            "s.close()\n"
            "if resp != b'SCTP-ACK:' + msg:\n"
            "    raise RuntimeError(f'Mismatched SCTP echo {resp!r} != {msg!r}')\n"
            "print('SCTP_OK')\n"
        )
        srv = subprocess.Popen(
            ["docker", "exec", srv_container, "python3", "-c", srv_code],
            cwd=WORKSPACE_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert srv.stdout is not None
            ready_line = srv.stdout.readline().strip()
            if ready_line != "READY":
                stderr = srv.stderr.read() if srv.stderr else ""
                raise RuntimeError(f"{label}: SCTP server failed to start (line={ready_line!r}, err={stderr!r})")

            cli_res = run_cmd(["docker", "exec", cli_container, "python3", "-c", cli_code], check=False)
            if cli_res.returncode != 0 or "SCTP_OK" not in cli_res.stdout:
                raise RuntimeError(
                    f"{label}: SCTP client failed (rc={cli_res.returncode}, "
                    f"out={cli_res.stdout.strip()!r}, err={cli_res.stderr.strip()!r})"
                )
            srv_rc = srv.wait(timeout=10.0)
            if srv_rc != 0:
                stderr = srv.stderr.read() if srv.stderr else ""
                raise RuntimeError(f"{label}: SCTP server exited {srv_rc}: {stderr!r}")
        finally:
            if srv.poll() is None:
                srv.kill()
                srv.wait()

    _single_sctp(
        "UL->DL SCTP handshake (oaibap0 -> ocudubap0)",
        "ocudu-du",
        DONOR_TUN_IP,
        19010,
        "duranta-ue",
        ue_ip,
        "PHASE4-SCTP-UL-HANDSHAKE",
    )
    _single_sctp(
        "DL->UL SCTP handshake (ocudubap0 -> oaibap0)",
        "duranta-ue",
        ue_ip,
        19011,
        "ocudu-du",
        DONOR_TUN_IP,
        "PHASE4-SCTP-DL-HANDSHAKE",
    )
    print("  OK: Bidirectional SCTP handshake + payload echo passed (UL->DL and DL->UL).")


def verify_flushed_ocudu_logs() -> None:
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"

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


def run_pcap_verification() -> None:
    print("[8/8] Running PCAP verification for profile 'phase4-routing' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase4-routing",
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
            "phase4-routing",
            "--allow-lab-open5gs",
            "--pcap-dir",
            "./pcaps",
        ]

    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated Phase 4 Dynamic Routing & Donor-DU IP<->BAP ZMQ runner.")
    parser.add_argument("--ran-timeout", type=float, default=30.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="IAB-MT attachment / oaibap0 timeout in seconds.")
    args = parser.parse_args()

    try:
        verify_prerequisites()
        prepare_clean_state()

        print("[3/8] Starting OCUDU Donor CU-CP (lab-compat), CU-UP, and Donor-DU (ocudubap0 @ 10.53.3.1/24)...")
        cu_cp, cu_up, du, ue = build_ran_ue_procs()
        started_procs: list[ManagedProcess] = []

        try:
            start_ran_stack(cu_cp, cu_up, du, started_procs, args.ran_timeout)
            du_tun_info = get_iface_ipv4("ocudu-du", DONOR_TUN_IFACE)
            print(f"  OK: Donor CU-CP, CU-UP, and Donor-DU active ({du_tun_info}).")

            print("[4/8] Starting Duranta IAB-MT (--iab-mt) and waiting for oaibap0 + dynamic Proc 32 routing...")
            ue.start()
            started_procs.append(ue)

            required_ue_logs = (
                "Configured BAP entity",
                "Assigned IP",
                "Added BH-RLC channel",
                "Created backhaul TUN interface oaibap0",
            )
            wait_until(
                "IAB-MT RRCReconfiguration and oaibap0 10.53.3.x address",
                lambda: (
                    iface_is_up("duranta-ue", UE_TUN_IFACE)
                    and extract_bap_ipv4("duranta-ue", UE_TUN_IFACE) is not None
                    and ue.output_contains_all(required_ue_logs)
                ),
                ue,
                args.ue_timeout,
                poll_interval_s=0.5,
            )

            if iface_exists("duranta-ue", "oaitun_ue1"):
                raise RuntimeError("NAS separation failure: oaitun_ue1 was created for --iab-mt.")

            ue_bap_ip = extract_bap_ipv4("duranta-ue", UE_TUN_IFACE)
            assert ue_bap_ip is not None
            if ue_bap_ip == DONOR_TUN_IP:
                raise RuntimeError(f"TNL IP collision: oaibap0 received Donor TUN IP {DONOR_TUN_IP}.")

            oaibap0_info = get_iface_ipv4("duranta-ue", UE_TUN_IFACE)
            print(f"  OK: oaibap0 UP: {oaibap0_info} (oaitun_ue1 absent).")

            # Allow CU-CP async iab_route_update_routine (F1AP Proc 32) to settle on Donor-DU after RRCReconfigurationComplete.
            time.sleep(2.0)

            du_tx0, du_rx0 = read_tun_stats("ocudu-du", DONOR_TUN_IFACE)
            ue_tx0, ue_rx0 = read_tun_stats("duranta-ue", UE_TUN_IFACE)

            print(f"[5/8] Running bidirectional UDP echo & SCTP handshake over {DONOR_TUN_IP} <-> {ue_bap_ip}...")
            run_bidirectional_udp_echo(ue_bap_ip, count=5)
            run_bidirectional_sctp_handshake(ue_bap_ip)

            du_tx1, du_rx1 = read_tun_stats("ocudu-du", DONOR_TUN_IFACE)
            ue_tx1, ue_rx1 = read_tun_stats("duranta-ue", UE_TUN_IFACE)
            du_tx_delta, du_rx_delta = du_tx1 - du_tx0, du_rx1 - du_rx0
            ue_tx_delta, ue_rx_delta = ue_tx1 - ue_tx0, ue_rx1 - ue_rx0
            print(
                f"  TUN packet deltas: ocudubap0 (tx=+{du_tx_delta}, rx=+{du_rx_delta}), "
                f"oaibap0 (tx=+{ue_tx_delta}, rx=+{ue_rx_delta})."
            )
            if du_tx_delta == 0 or du_rx_delta == 0 or ue_tx_delta == 0 or ue_rx_delta == 0:
                raise RuntimeError(
                    "Expected non-zero TX and RX packet increments on both ocudubap0 and oaibap0."
                )
        except Exception as exc:
            print(f"\nERROR: {exc}", file=sys.stderr)
            print_diagnostic_tails(started_procs)
            return 1
        finally:
            print("[6/8] Tearing down RAN/UE processes cleanly...")
            teardown_processes(started_procs)

        print("[7/8] Verifying flushed OCUDU logs...")
        verify_flushed_ocudu_logs()
        print("  OK: Flushed OCUDU logs confirmed NGAP/E1/F1/ocudubap0/IAB RRCReconfiguration.")

        run_pcap_verification()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 4 Dynamic Routing & Donor-DU IP<->BAP ZMQ verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
