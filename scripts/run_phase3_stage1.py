#!/usr/bin/env python3
"""Automated, non-interactive Stage-1 IAB integration runner over ZMQ.

Verifies:
1. Strict TS 38.413 default (iab_allow_unauth_open5gs: false in cu_cp_iab.yml)
   rejects an IAB-MT when Open5GS AMF omits IAB-Supported / IAB-Authorized.
2. Lab-compat Stage-1 integration (--cu_cp.iab.iab_allow_unauth_open5gs=true):
   - OCUDU Donor DU broadcasts SIB1 iab-Support-r16
   - Duranta IAB-MT (--iab-mt) camps, completes 5GS Registration without
     creating oaitun_ue1, triggers Stage-1 F1AP IABTNLAddressAllocation (proc 34)
     + UEContextModification (BH-RLC), and processes RRCReconfiguration
     (bap-Config-r16, iab-IP-AddressConfigurationList-r16, bh-RLC-ChannelToAddModList-r16)
   - oaibap0 exists with allocated 10.53.3.x IPv4 and oaitun_ue1 does NOT exist
   - PCAP conformance passes via verify_iab_pcap.py --profile phase3-stage1 --allow-lab-open5gs
3. Clean teardown with zero leftover RAN/UE processes.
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
    print("[1/8] Checking Docker Compose service health and kernel SCTP support...")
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
    print("  OK: open5gs & zmq-rf-broker healthy; SCTP supported.")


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

    # Safety sweep to guarantee zero leftover processes even if a wrapper spawned early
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


def prepare_clean_state(step_label: str) -> None:
    print(f"{step_label} Ensuring no stale RAN/UE processes, clearing old PCAPs/logs, and restarting zmq-rf-broker...")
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


def get_iface_ipv4(container: str, iface: str) -> str:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def has_bap_tun_ipv4(container: str = "duranta-ue", iface: str = "oaibap0") -> bool:
    out = get_iface_ipv4(container, iface)
    return bool(re.search(r"\binet\s+10\.53\.3\.\d+/", out))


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


def build_ran_ue_procs(*, allow_lab_open5gs: bool) -> tuple[ManagedProcess, ManagedProcess, ManagedProcess, ManagedProcess]:
    cu_cp_cmd = [
        "docker",
        "exec",
        "ocudu-cu-cp",
        "stdbuf",
        "-oL",
        "-eL",
        "/workspace/ocudu-build/apps/cu_cp/ocucp",
        "-c",
        "/configs/cu_cp_iab.yml",
    ]
    if allow_lab_open5gs:
        cu_cp_cmd.append("--cu_cp.iab.iab_allow_unauth_open5gs=true")

    cu_cp = ManagedProcess("ocudu-cu-cp", "ocucp", cu_cp_cmd)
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
            "/configs/du_zmq_iab.yml",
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
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"

    initial_gnb_count = count_occurrences(AMF_LOG_PATH, "Number of gNBs is now 1")

    cu_cp.start()
    started_procs.append(cu_cp)
    wait_until(
        "CU-CP startup banner and N2/NGAP setup",
        lambda: (
            cu_cp.output_contains("started ===")
            or (
                log_contains_all(cu_cp_log, ("N2: Connection", "NGAP"))
                and (
                    log_contains_all(cu_cp_log, ('"NG Setup Procedure" finished successfully',))
                    or log_contains_all(cu_cp_log, ("Connected to AMF",))
                )
            )
        )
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
        lambda: (
            cu_up.output_contains("started ===")
            or (
                log_contains_all(cu_up_log, ("E1",))
                and (
                    log_contains_all(cu_up_log, ('"E1AP CU-UP Setup Procedure" finalized',))
                    or log_contains_all(cu_up_log, ("GNB-CU-UP-E1SetupResponse",))
                )
            )
        )
        and has_sctp_estab("ocudu-cu-up", "10.53.1.10:38462"),
        cu_up,
        ran_timeout,
    )

    du.start()
    started_procs.append(du)
    wait_until(
        "DU startup banner, F1-C SCTP, and ZMQ TX listener (:4556)",
        lambda: (
            du.output_contains("started ===")
            or log_contains_all(du_log, ("F1SetupResponse", "Cell was activated"))
        )
        and has_sctp_estab("ocudu-du", "10.53.1.10:38472")
        and has_tcp_listen("ocudu-du", 4556),
        du,
        ran_timeout,
    )
    time.sleep(1.0)


def verify_strict_default_rejection(ran_timeout: float, ue_timeout: float) -> None:
    print("[3/8] Verifying strict default (iab_allow_unauth_open5gs: false) rejects IAB-MT cleanly...")
    cu_cp, cu_up, du, ue = build_ran_ue_procs(allow_lab_open5gs=False)
    started_procs: list[ManagedProcess] = []
    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    failed = False

    try:
        start_ran_stack(cu_cp, cu_up, du, started_procs, ran_timeout)
        ue.start()
        started_procs.append(ue)

        wait_until(
            "Duranta IAB-MT RRCRelease/RRCReject upon strict CU-CP rejection",
            lambda: (
                ue.output_contains("Received RRCRelease")
                or ue.output_contains("Received RRCReject")
            ),
            ue,
            ue_timeout,
            poll_interval_s=0.25,
        )
        if iface_exists("duranta-ue", "oaibap0"):
            raise RuntimeError("Strict mode regression: oaibap0 was created despite iab_allow_unauth_open5gs=false.")
        if iface_exists("duranta-ue", "oaitun_ue1"):
            raise RuntimeError("Strict mode regression: oaitun_ue1 was created for rejected IAB-MT.")
    except Exception:
        failed = True
        print_diagnostic_tails(started_procs)
        raise
    finally:
        teardown_processes(started_procs)

    if not failed:
        if not log_contains_all(cu_cp_log, ("Rejecting IAB-MT", "iab_allow_unauth_open5gs=false")):
            print(f"--- Flushed {cu_cp_log} (last 40 lines) ---", file=sys.stderr)
            print(read_tail(cu_cp_log, max_lines=40), file=sys.stderr)
            raise RuntimeError(
                f"Flushed {cu_cp_log} missing strict rejection confirmation "
                "('Rejecting IAB-MT' / 'iab_allow_unauth_open5gs=false')."
            )
        print("  OK: Strict default rejected unauthorized IAB-MT (no oaibap0, no oaitun_ue1).")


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
    if not (
        log_contains_all(cu_cp_log, ("Sending IAB RRCReconfiguration",))
        or log_contains_all(cu_cp_log, ("Sending Stage-1 IAB RRCReconfiguration",))
    ):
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


def run_pcap_verification() -> None:
    print("[8/8] Running PCAP verification for profile 'phase3-stage1' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase3-stage1",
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
            "phase3-stage1",
            "--allow-lab-open5gs",
            "--pcap-dir",
            "./pcaps",
        ]

    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated Phase 3 Stage-1 IAB ZMQ integration runner.")
    parser.add_argument("--ran-timeout", type=float, default=30.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="IAB-MT attachment / oaibap0 timeout in seconds.")
    parser.add_argument(
        "--skip-strict-check",
        action="store_true",
        help="Skip the initial strict-default (iab_allow_unauth_open5gs=false) rejection sub-check.",
    )
    args = parser.parse_args()

    try:
        verify_prerequisites()
        prepare_clean_state("[2/8]")

        if not args.skip_strict_check:
            verify_strict_default_rejection(args.ran_timeout, args.ue_timeout)
            prepare_clean_state("[3b/8]")

        print("[4/8] Starting OCUDU Donor CU-CP (lab-compat), CU-UP, and Donor DU (SIB1 iab-Support-r16)...")
        cu_cp, cu_up, du, ue = build_ran_ue_procs(allow_lab_open5gs=True)
        started_procs: list[ManagedProcess] = []
        cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"

        try:
            start_ran_stack(cu_cp, cu_up, du, started_procs, args.ran_timeout)
            print("  OK: Donor CU-CP, CU-UP, and DU active with SIB1 iab-Support-r16.")

            print("[5/8] Starting Duranta IAB-MT (--iab-mt) and waiting for Stage-1 RRCReconfiguration + oaibap0...")
            ue.start()
            started_procs.append(ue)

            required_ue_logs = (
                "Configured BAP entity",
                "Assigned IP",
                "Added BH-RLC channel",
                "Created backhaul TUN interface oaibap0",
            )
            wait_until(
                "Stage-1 IAB-MT RRCReconfiguration and oaibap0 10.53.3.x address",
                lambda: (
                    has_bap_tun_ipv4("duranta-ue", "oaibap0")
                    and ue.output_contains_all(required_ue_logs)
                ),
                ue,
                args.ue_timeout,
                poll_interval_s=0.5,
            )

            if iface_exists("duranta-ue", "oaitun_ue1"):
                raise RuntimeError("NAS separation failure: oaitun_ue1 was created for --iab-mt.")

            oaibap0_info = get_iface_ipv4("duranta-ue", "oaibap0")
            print(f"  OK: oaibap0 configured: {oaibap0_info}")
            print("  OK: oaitun_ue1 does NOT exist (NAS PDU session suppressed cleanly).")
            time.sleep(1.0)
        except Exception as exc:
            print(f"\nERROR: {exc}", file=sys.stderr)
            print_diagnostic_tails(started_procs)
            return 1
        finally:
            print("[6/8] Tearing down RAN/UE processes cleanly...")
            teardown_processes(started_procs)

        print("[7/8] Verifying flushed OCUDU logs...")
        verify_flushed_ocudu_logs()
        print("  OK: Flushed OCUDU logs confirmed NGAP/E1/F1/Stage-1 RRCReconfiguration.")

        run_pcap_verification()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 3 Stage-1 IAB ZMQ verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
