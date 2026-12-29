#!/usr/bin/env python3
"""Automated, non-interactive E2E baseline runner for the 5G SA stack with Intel Aether 5G Core.

Brings up OCUDU (CU-CP -> CU-UP -> DU) and Duranta UE against running Intel Aether
SD-Core (AMF/SMF/BESS-UPF/N6 DN) and ZMQ RF Broker containers, verifies PDU session
IP + ICMP ping across N3 -> BESS-UPF -> N6 Data Network (10.53.20.2), cleanly stops
all RAN/UE processes so PCAPs flush, and runs tshark PCAP verification.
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
N6_PING_TARGET = "10.53.20.2"


@dataclass
class ManagedProcess:
    container: str
    proc_name: str
    cmd: list[str]
    popen: subprocess.Popen[str] | None = None
    output_tail: collections.deque[str] = field(default_factory=lambda: collections.deque(maxlen=500))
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
    print("[1/7] Checking Docker Compose service health (Intel Aether 5GC + RAN) and kernel SCTP support...")
    services = get_compose_services()

    for required_healthy in (
        "aether-mongodb",
        "aether-webui",
        "aether-nrf",
        "aether-smf",
        "aether-amf",
        "aether-upf-bess",
        "aether-upf-pfcp",
        "aether-dn",
        "zmq-rf-broker",
    ):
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

    sctp_res = run_cmd(["docker", "exec", "aether-dn", "checksctp"], check=False)
    sctp_output = f"{sctp_res.stdout}\n{sctp_res.stderr}"
    if sctp_res.returncode != 0 or "SCTP supported" not in sctp_output:
        raise RuntimeError(
            f"SCTP check failed in aether-dn: rc={sctp_res.returncode}, "
            f"stdout={sctp_res.stdout.strip()!r}, stderr={sctp_res.stderr.strip()!r}"
        )
    print("  OK: Intel Aether 5GC & zmq-rf-broker healthy; SCTP supported.")


def is_proc_running(container: str, proc_name: str) -> bool:
    res = run_cmd(["docker", "exec", container, "pgrep", "-x", proc_name], check=False)
    return res.returncode == 0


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


def restart_aether_amf(timeout_s: float = 45.0) -> None:
    """Restart aether-amf so stale UE FSM state (e.g. DeregistrationInitiated) never blocks a rerun."""
    print("  Restarting aether-amf for clean GMM/NGAP state...")
    res = run_cmd(["docker", "compose", "restart", "aether-amf"], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart aether-amf failed: {res.stderr.strip()}")

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        info = get_compose_services().get("aether-amf")
        if info and info.get("State") == "running" and info.get("Health") == "healthy":
            logs = run_cmd(["docker", "logs", "--tail", "30", "aether-amf"], check=False)
            combined = f"{logs.stdout}\n{logs.stderr}"
            if "Access and Mobility config changed" in combined or "register AMF instance to NRF with updated profile succeeded" in combined:
                print("  OK: aether-amf restarted, healthy, and synced with webui/NRF.")
                return
        time.sleep(0.5)

    raise TimeoutError(f"Timed out after {timeout_s:.1f}s waiting for aether-amf to sync with webui/NRF.")


def prepare_clean_state() -> None:
    print("[2/7] Ensuring no stale RAN/UE processes, clearing old PCAPs/logs, and resetting broker + AMF...")
    for container, proc_name in (
        ("duranta-ue", "nr-uesoftmodem"),
        ("ocudu-du", "odu"),
        ("ocudu-cu-up", "ocuup"),
        ("ocudu-cu-cp", "ocucp"),
    ):
        stop_container_process(container, proc_name, timeout_s=5.0)

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "ocudu-cu-cp", "/pcaps")
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "ocudu-cu-cp", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "duranta-ue", "/logs/duranta")
    print(f"  Cleared {n_pcaps} PCAP(s), {n_ocudu_logs} OCUDU log(s), {n_duranta_logs} Duranta log(s).")
    restart_zmq_rf_broker()
    restart_aether_amf()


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
        log_contains_all(cu_up_log, ("E1",))
        and (
            log_contains_all(cu_up_log, ('"E1AP CU-UP Setup Procedure" finalized',))
            or log_contains_all(cu_up_log, ("GNB-CU-UP-E1SetupResponse",))
        )
    ):
        raise RuntimeError(f"Flushed {cu_up_log} missing expected E1AP setup confirmation.")
    if not log_contains_all(du_log, ("F1SetupResponse", "Cell was activated")):
        raise RuntimeError(f"Flushed {du_log} missing expected F1SetupResponse / Cell was activated.")


def has_ue_tun_ipv4(container: str = "duranta-ue", iface: str = "oaitun_ue1") -> bool:
    res = run_cmd(["docker", "exec", container, "ip", "-4", "-o", "addr", "show", "dev", iface], check=False)
    if res.returncode != 0:
        return False
    return bool(re.search(r"\binet\s+10\.45\.\d+\.\d+/", res.stdout))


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


def run_ping_test(ping_count: int) -> None:
    print(f"[6/7] Verifying oaitun_ue1 IPv4 and running {ping_count}-packet ping to Aether N6 DN ({N6_PING_TARGET})...")
    cmd_str = f"ip -4 addr show oaitun_ue1 && ping -I oaitun_ue1 -c {ping_count} {N6_PING_TARGET}"
    res = run_cmd(["docker", "exec", "duranta-ue", "bash", "-lc", cmd_str], check=False)
    print(res.stdout.rstrip())
    if res.stderr.strip():
        print(res.stderr.rstrip(), file=sys.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"Ping command failed with exit code {res.returncode}.")
    if not re.search(r"\b0(?:\.0+)?%\s+packet loss", res.stdout):
        raise RuntimeError("Ping did not report 0% packet loss.")
    print(f"  OK: 0% packet loss verified over oaitun_ue1 -> Aether BESS-UPF -> {N6_PING_TARGET}.")


def run_pcap_verification(profile: str) -> None:
    print(f"[7/7] Running PCAP verification for profile '{profile}'...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            profile,
            "--pcap-dir",
            str(PCAP_DIR),
        ]
    else:
        cmd = ["make", "verify-pcap", f"PROFILE={profile}"]

    res = subprocess.run(cmd, cwd=WORKSPACE_ROOT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"PCAP verification failed with exit code {res.returncode}.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated E2E baseline runner for OCUDU + Duranta + Intel Aether 5GC.")
    parser.add_argument("--profile", default="phase0-baseline", help="PCAP verification profile (default: phase0-baseline).")
    parser.add_argument("--ran-timeout", type=float, default=30.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / TUN IP timeout in seconds.")
    parser.add_argument("--ping-count", type=int, default=5, help="Number of ICMP echo requests (default: 5).")
    args = parser.parse_args()

    cu_cp = ManagedProcess(
        "ocudu-cu-cp",
        "ocucp",
        ["docker", "exec", "ocudu-cu-cp", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"],
    )
    cu_up = ManagedProcess(
        "ocudu-cu-up",
        "ocuup",
        ["docker", "exec", "ocudu-cu-up", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"],
    )
    du = ManagedProcess(
        "ocudu-du",
        "odu",
        ["docker", "exec", "ocudu-du", "stdbuf", "-oL", "-eL", "ocudu-dev", "run"],
    )
    ue = ManagedProcess("duranta-ue", "nr-uesoftmodem", ["docker", "exec", "duranta-ue", "duranta-dev", "run"])
    started_procs: list[ManagedProcess] = []

    cu_cp_log = OCUDU_LOG_DIR / "cu_cp.log"
    cu_up_log = OCUDU_LOG_DIR / "cu_up.log"
    du_log = OCUDU_LOG_DIR / "du.log"

    try:
        verify_prerequisites()
        prepare_clean_state()

        print("[3/7] Starting OCUDU CU-CP and waiting for NGAP setup with Aether AMF (10.53.1.2:38412)...")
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
            and has_sctp_estab("ocudu-cu-cp", "10.53.1.2:38412"),
            cu_cp,
            args.ran_timeout,
        )
        print("  OK: CU-CP NGAP setup complete.")

        print("[4/7] Starting OCUDU CU-UP and DU...")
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
            args.ran_timeout,
        )
        print("  OK: CU-UP E1 setup complete.")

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
            args.ran_timeout,
        )
        time.sleep(1.0)
        print("  OK: DU F1 setup and cell activation complete.")

        print("[5/7] Starting Duranta UE and waiting for oaitun_ue1 IPv4 (10.45.0.x)...")
        ue.start()
        started_procs.append(ue)
        wait_until(
            "oaitun_ue1 IPv4 10.45.0.x in duranta-ue",
            lambda: has_ue_tun_ipv4("duranta-ue", "oaitun_ue1"),
            ue,
            args.ue_timeout,
            poll_interval_s=0.5,
        )
        print("  OK: Duranta UE obtained 10.45.0.x on oaitun_ue1.")

        run_ping_test(args.ping_count)
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        print_diagnostic_tails(started_procs)
        return 1
    finally:
        if started_procs:
            print("Stopping RAN/UE processes cleanly to flush logs and PCAPs...")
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

    try:
        verify_flushed_ocudu_logs()
        run_pcap_verification(args.profile)
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("E2E baseline verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
