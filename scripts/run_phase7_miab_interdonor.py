#!/usr/bin/env python3
"""Automated Phase 7 Part B Rel-18 Mobile IAB (mIAB) Inter-Donor Migration over XnAP runner.

Verifies (REQ-IAB-MIAB-001):
1. 11-container Dual-Donor ZMQ Mobility Stack (docker-compose.miab-interdonor.yml) with
   zero SYS_NICE and SCTP ADDIP sysctls (addip_enable=1, addip_noauth_enable=1) on cu-cp-1 & miab-mt.
2. XnSetup handshake between F1-terminating Donor-CU 1 (gnb_id=411) and Non-F1-terminating
   Target Donor-CU 2 (gnb_id=412) + E1Setup on cu-up-1 and cu-up-2.
3. Initial attachment: mIAB-MT (IMSI 001010123456780, OAM DRB1 + oaibap0 10.53.3.x) on Donor-DU 1
   (PCI=1), anchored mIAB-DU (PCI=20, F1-C/F1-U -> cu-cp-1/cu-up-1), and Access-UE (IMSI 001010123456782)
   serving active ping + iperf3 TCP (> 0.3 Mbps).
4. Live ZMQ RF Broker trajectory sweep (donor_du_1 -> donor_du_2):
   - Event A3 MeasurementReport + XnAP HandoverPreparation + PathSwitchRequest (OAM DRB1 -> cu-up-2)
   - XnAP IABResourceCoordination (Proc 46) + IABTransportMigrationManagement (Proc 44)
   - F1AP Proc 34 (10.53.4.y) + Proc 32 non-F1-terminating routing on Donor-DU 2 + post-HO RRCReconfiguration
   - MT_UPDATE (Msg 7) -> mIAB-DU F1-U UDP + F1-C SCTP socket migration (10.53.3.x -> 10.53.4.y)
   - E1AP Proc 24 on cu-up-1 + F1AP MIABF1SetupTriggering/OutcomeNotification + XnAP Proc 45 Modification
   - Complete cut of donor_du_1 <-> miab_mt link; Access-UE continuous ping (0% loss) + iperf3 (> 0.3 Mbps).
5. Clean teardown, flushed OCUDU log checks, tshark PCAP verification (--profile phase7-miab-interdonor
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
COMPOSE_MIAB_FILE = WORKSPACE_ROOT / "docker-compose.miab-interdonor.yml"
COMPOSE_DEFAULT_FILE = WORKSPACE_ROOT / "docker-compose.yml"
PCAP_DIR = WORKSPACE_ROOT / "pcaps"
OCUDU_LOG_DIR = WORKSPACE_ROOT / "logs" / "ocudu"
DURANTA_LOG_DIR = WORKSPACE_ROOT / "logs" / "duranta"
AMF_LOG_PATH = WORKSPACE_ROOT / "logs" / "open5gs" / "amf.log"

RAN_UE_CONTAINERS: tuple[tuple[str, str], ...] = (
    ("access-ue", "nr-uesoftmodem"),
    ("miab-du", "odu"),
    ("miab-mt", "nr-uesoftmodem"),
    ("donor-du-2", "odu"),
    ("donor-du-1", "odu"),
    ("cu-up-2", "ocuup"),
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
IMSIS = ("001010123456780", "001010123456782")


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

    def output_contains_any(self, needles: tuple[str, ...]) -> bool:
        with self._lock:
            snapshot = list(self.output_tail)
        return any(any(needle in line for line in snapshot) for needle in needles)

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


def bring_up_miab_stack() -> None:
    print("[1/11] Starting 11-container Dual-Donor mIAB Compose stack (docker-compose.miab-interdonor.yml)...")
    PCAP_DIR.mkdir(parents=True, exist_ok=True)
    OCUDU_LOG_DIR.mkdir(parents=True, exist_ok=True)
    DURANTA_LOG_DIR.mkdir(parents=True, exist_ok=True)

    res = run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_MIAB_FILE), "up", "-d", "--remove-orphans"],
        check=False,
        timeout_s=120.0,
    )
    if res.returncode != 0:
        raise RuntimeError(f"docker compose -f {COMPOSE_MIAB_FILE.name} up failed:\n{res.stderr.strip()}")

    wait_compose_healthy(
        COMPOSE_MIAB_FILE,
        healthy_services=("open5gs", "zmq-rf-broker"),
        running_services=(
            "cu-cp-1",
            "cu-up-1",
            "donor-du-1",
            "cu-cp-2",
            "cu-up-2",
            "donor-du-2",
            "miab-mt",
            "miab-du",
            "access-ue",
        ),
        timeout_s=90.0,
    )

    sctp_res = run_cmd(["docker", "exec", "open5gs", "checksctp"], check=False)
    sctp_output = f"{sctp_res.stdout}\n{sctp_res.stderr}"
    if sctp_res.returncode != 0 or "SCTP supported" not in sctp_output:
        raise RuntimeError(f"SCTP check failed in open5gs: {sctp_output.strip()}")

    for c in ("cu-cp-1", "miab-mt"):
        for key in ("net.sctp.addip_enable", "net.sctp.addip_noauth_enable"):
            s_res = run_cmd(["docker", "exec", c, "sysctl", "-n", key], check=False)
            if s_res.returncode != 0 or s_res.stdout.strip() != "1":
                raise RuntimeError(f"Expected {key}=1 inside '{c}', got rc={s_res.returncode} val={s_res.stdout.strip()!r}")

    for c in ("donor-du-1", "donor-du-2", "miab-mt", "access-ue"):
        if run_cmd(["docker", "exec", c, "test", "-c", "/dev/net/tun"], check=False).returncode != 0:
            raise RuntimeError(f"/dev/net/tun missing inside '{c}'.")

    for c, tool in (("open5gs", "iperf3"), ("access-ue", "iperf3")):
        if run_cmd(["docker", "exec", c, "which", tool], check=False).returncode != 0:
            raise RuntimeError(f"Required tool '{tool}' missing inside '{c}'.")

    print("  OK: 11-container Dual-Donor stack healthy; SCTP ADDIP sysctls, /dev/net/tun, and iperf3 verified.")


def restore_default_stack() -> None:
    print("  Stopping Dual-Donor stack and restoring default 5-container stack (docker-compose.yml)...")
    run_cmd(
        ["docker", "compose", "-f", str(COMPOSE_MIAB_FILE), "down", "--remove-orphans"],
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
    print("  Restarting zmq-rf-broker (5-node Dual-Donor RF-isolated matrix)...")
    res = run_cmd(["docker", "compose", "-f", str(COMPOSE_MIAB_FILE), "restart", "zmq-rf-broker"], check=False, timeout_s=90.0)
    if res.returncode != 0:
        raise RuntimeError(f"docker compose restart zmq-rf-broker failed: {res.stderr.strip()}")
    wait_compose_healthy(COMPOSE_MIAB_FILE, ("zmq-rf-broker",), (), timeout_s=timeout_s)
    print("  OK: zmq-rf-broker restarted and healthy.")


def provision_subscribers() -> None:
    print("  Provisioning mIAB-MT & Access-UE subscribers in Open5GS (001010123456780, 001010123456782)...")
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
    print("[2/11] Stopping stale processes, clearing PCAPs/logs/IPC sockets, provisioning subscribers...")
    for container, proc_name in RAN_UE_CONTAINERS:
        stop_container_process(container, proc_name, timeout_s=5.0)
    run_cmd(["docker", "exec", "open5gs", "pkill", "-KILL", "-x", "iperf3"], check=False)
    run_cmd(["docker", "exec", "miab-mt", "rm", "-rf", "/run/iab-ipc/iab_ctrl.sock"], check=False)

    n_pcaps = clear_glob_with_unlink(PCAP_DIR, "*.pcap", "cu-cp-1", "/pcaps")
    n_ocudu_logs = clear_glob_with_unlink(OCUDU_LOG_DIR, "*.log", "cu-cp-1", "/logs/ocudu")
    n_duranta_logs = clear_glob_with_unlink(DURANTA_LOG_DIR, "*", "miab-mt", "/logs/duranta")
    run_cmd(["docker", "exec", "miab-mt", "chmod", "0777", "/logs/duranta"], check=False)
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


def configure_dual_donor_routes() -> None:
    # Per SPEC_PHASE7.md §3.2:
    #   cu-cp-1: 10.53.3.0/24 via 10.53.1.12 AND 10.53.4.0/24 via 10.53.1.32
    #   cu-up-1: 10.53.3.0/24 via 10.53.2.12 AND 10.53.4.0/24 via 10.53.2.32
    run_cmd(["docker", "exec", "cu-cp-1", "ip", "route", "replace", "10.53.3.0/24", "via", "10.53.1.12"], check=True)
    run_cmd(["docker", "exec", "cu-cp-1", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.1.32"], check=True)
    run_cmd(["docker", "exec", "cu-up-1", "ip", "route", "replace", "10.53.3.0/24", "via", "10.53.2.12"], check=True)
    run_cmd(["docker", "exec", "cu-up-1", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.2.32"], check=True)
    run_cmd(["docker", "exec", "cu-cp-2", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.1.32"], check=True)
    run_cmd(["docker", "exec", "cu-up-2", "ip", "route", "replace", "10.53.4.0/24", "via", "10.53.2.32"], check=True)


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


def configure_miab_mt_host_routes(gw_ip: str, expected_src_ip: str) -> None:
    run_cmd(
        [
            "docker",
            "exec",
            "miab-mt",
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
        [
            "docker",
            "exec",
            "miab-mt",
            "ip",
            "route",
            "replace",
            "10.53.1.10/32",
            "via",
            gw_ip,
            "dev",
            UE_TUN_IFACE,
            "src",
            expected_src_ip,
        ],
        check=True,
    )
    run_cmd(
        [
            "docker",
            "exec",
            "miab-mt",
            "ip",
            "route",
            "replace",
            "10.53.2.11/32",
            "via",
            gw_ip,
            "dev",
            UE_TUN_IFACE,
            "src",
            expected_src_ip,
        ],
        check=True,
    )
    r_broker = run_cmd(["docker", "exec", "miab-mt", "ip", "route", "get", "10.53.1.15"], check=True)
    if "dev eth0" not in r_broker.stdout:
        raise RuntimeError(f"Expected 10.53.1.15 via eth0, got: {r_broker.stdout.strip()}")
    r_cucp = run_cmd(["docker", "exec", "miab-mt", "ip", "route", "get", "10.53.1.10"], check=True)
    if f"dev {UE_TUN_IFACE}" not in r_cucp.stdout or f"src {expected_src_ip}" not in r_cucp.stdout:
        raise RuntimeError(
            f"Expected 10.53.1.10 via {UE_TUN_IFACE} (src {expected_src_ip}), got: {r_cucp.stdout.strip()}"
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
    res = run_cmd(["docker", "exec", "cu-cp-1", "python3", "-c", py_cmd], check=True)
    resp = json.loads(res.stdout.strip())
    if not resp.get("ok"):
        raise RuntimeError(f"Broker command {payload} failed: {resp}")
    return resp


def broker_set_bidir(a: str, b: str, atten_db: float, muted: bool = False) -> None:
    broker_cmd({"cmd": "set_bidir", "a": a, "b": b, "atten_db": atten_db, "delay_samples": 0, "muted": muted})


def broker_cut_link(a: str, b: str) -> None:
    broker_cmd({"cmd": "cut_link", "a": a, "b": b})


def verify_broker_rf_isolation() -> None:
    status = broker_cmd({"cmd": "status"})
    nodes = {n["name"]: n for n in status.get("nodes", [])}
    for req_node in ("donor_du_1", "donor_du_2", "miab_mt", "miab_du", "access_ue"):
        if req_node not in nodes or not nodes[req_node].get("attached"):
            raise RuntimeError(f"Expected broker node '{req_node}' attached, got: {nodes.get(req_node)}")
    active_pairs = {(l["tx"], l["rx"]) for l in status.get("links", [])}
    expected = {
        ("donor_du_1", "miab_mt"),
        ("miab_mt", "donor_du_1"),
        ("miab_du", "access_ue"),
        ("access_ue", "miab_du"),
    }
    if active_pairs != expected:
        raise RuntimeError(f"RF isolation mismatch: expected ONLY {sorted(expected)}, got {sorted(active_pairs)}")
    print("  OK: ZMQ RF broker verified (5 attached nodes; ONLY donor_du_1 <-> miab_mt and miab_du <-> access_ue active).")


def wait_pdu_session_user_plane_ready(container: str = "access-ue", timeout_s: float = 15.0) -> None:
    time.sleep(2.0)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if run_cmd(
            ["docker", "exec", container, "ping", "-I", ACCESS_TUN_IFACE, "-c", "1", "-W", "3", "10.45.0.1"],
            check=False,
        ).returncode == 0:
            return
        time.sleep(0.5)
    raise TimeoutError(f"Timed out waiting for {container} UPF/CU-UP PDU session data plane readiness.")


def run_strict_ping(container: str = "access-ue", label: str = "ICMP ping") -> None:
    ping_cmd = f"ip -4 addr show {ACCESS_TUN_IFACE} && ping -I {ACCESS_TUN_IFACE} -c 5 -W 5 10.45.0.1"
    ping_res = run_cmd(["docker", "exec", container, "bash", "-lc", ping_cmd], check=False, timeout_s=45.0)
    print(ping_res.stdout.rstrip())
    if ping_res.returncode != 0 or not re.search(r"\b0(?:\.0+)?%\s+packet loss", ping_res.stdout):
        raise RuntimeError(f"{label} failed (rc={ping_res.returncode}): {ping_res.stdout.strip()} {ping_res.stderr.strip()}")
    print(f"  OK: {label} passed (5/5, 0% packet loss).")


def run_iperf3_check(access_ue_ip: str, label: str, *, include_udp: bool) -> None:
    def start_srv(port: int) -> subprocess.Popen[str]:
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
                raise RuntimeError(f"iperf3 server ({port}) exited early: {out}")
            if has_tcp_listen("open5gs", port):
                return srv
            time.sleep(0.2)
        srv.kill()
        raise TimeoutError(f"Timed out waiting for iperf3 server on open5gs:{port}.")

    srv_tcp = start_srv(5201)
    srv_udp: subprocess.Popen[str] | None = None
    try:
        tcp_res = run_cmd(
            ["docker", "exec", "access-ue", "iperf3", "-c", "10.45.0.1", "-B", access_ue_ip, "-p", "5201", "-t", "5", "-J"],
            check=False,
            timeout_s=45.0,
        )
        if tcp_res.returncode != 0:
            raise RuntimeError(f"{label} iperf3 TCP failed: {tcp_res.stderr.strip()} {tcp_res.stdout.strip()}")
        tcp_json = json.loads(tcp_res.stdout)
        tcp_bps = float(
            tcp_json.get("end", {}).get("sum_received", {}).get("bits_per_second")
            or tcp_json.get("end", {}).get("sum_sent", {}).get("bits_per_second")
            or 0.0
        )
        tcp_mbps = tcp_bps / 1e6
        print(f"  {label} iperf3 TCP throughput: {tcp_mbps:.2f} Mbps")
        if tcp_mbps <= 0.3:
            raise RuntimeError(f"{label} iperf3 TCP throughput {tcp_mbps:.2f} Mbps <= 0.3 Mbps minimum.")

        if include_udp:
            time.sleep(0.5)
            srv_udp = start_srv(5202)
            udp_res = run_cmd(
                [
                    "docker",
                    "exec",
                    "access-ue",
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
                raise RuntimeError(f"{label} iperf3 UDP failed: {udp_res.stderr.strip()} {udp_res.stdout.strip()}")
            udp_json = json.loads(udp_res.stdout)
            udp_end = udp_json.get("end", {})
            udp_bps = float(
                udp_end.get("sum_received", {}).get("bits_per_second")
                or udp_end.get("sum", {}).get("bits_per_second")
                or udp_end.get("sum_sent", {}).get("bits_per_second")
                or 0.0
            )
            udp_mbps = udp_bps / 1e6
            print(f"  {label} iperf3 UDP throughput: {udp_mbps:.2f} Mbps")
            if udp_mbps <= 0.3:
                raise RuntimeError(f"{label} iperf3 UDP throughput {udp_mbps:.2f} Mbps <= 0.3 Mbps minimum.")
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


def build_processes() -> tuple[ManagedProcess, ...]:
    cu_cp_1 = ManagedProcess(
        "cu-cp-1",
        "ocucp",
        [
            "docker",
            "exec",
            "cu-cp-1",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/cu_cp/ocucp",
            "-c",
            "/configs/cu_cp_miab_donor1.yml",
            "--cu_cp.iab.iab_allow_unauth_open5gs=true",
        ],
    )
    cu_up_1 = ManagedProcess(
        "cu-up-1",
        "ocuup",
        [
            "docker",
            "exec",
            "cu-up-1",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/cu_up/ocuup",
            "-c",
            "/configs/cu_up_miab_donor1.yml",
        ],
    )
    cu_cp_2 = ManagedProcess(
        "cu-cp-2",
        "ocucp",
        [
            "docker",
            "exec",
            "cu-cp-2",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/cu_cp/ocucp",
            "-c",
            "/configs/cu_cp_miab_donor2.yml",
            "--cu_cp.iab.iab_allow_unauth_open5gs=true",
        ],
    )
    cu_up_2 = ManagedProcess(
        "cu-up-2",
        "ocuup",
        [
            "docker",
            "exec",
            "cu-up-2",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/cu_up/ocuup",
            "-c",
            "/configs/cu_up_miab_donor2.yml",
        ],
    )
    donor_du_1 = ManagedProcess(
        "donor-du-1",
        "odu",
        [
            "docker",
            "exec",
            "donor-du-1",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/du/odu",
            "-c",
            "/configs/du_zmq_miab_donor1.yml",
        ],
    )
    donor_du_2 = ManagedProcess(
        "donor-du-2",
        "odu",
        [
            "docker",
            "exec",
            "donor-du-2",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/du/odu",
            "-c",
            "/configs/du_zmq_miab_donor2.yml",
        ],
    )
    miab_mt = ManagedProcess(
        "miab-mt",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "miab-mt",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_miab_mt_zmq.conf --miab-mt --iab-allow-nas-pdu-session "
            "--iab-ipc-uds /run/iab-ipc/iab_ctrl.sock",
        ],
        log_path=DURANTA_LOG_DIR / "miab_mt.log",
    )
    miab_du = ManagedProcess(
        "miab-du",
        "odu",
        [
            "docker",
            "exec",
            "miab-du",
            "stdbuf",
            "-oL",
            "-eL",
            "/workspace/ocudu-build/apps/du/odu",
            "-c",
            "/configs/du_zmq_miab_du.yml",
        ],
    )
    access_ue = ManagedProcess(
        "access-ue",
        "nr-uesoftmodem",
        [
            "docker",
            "exec",
            "access-ue",
            "bash",
            "-lc",
            "cd /workspace/duranta-build && "
            "exec env LD_LIBRARY_PATH=/workspace/duranta-build:${LD_LIBRARY_PATH:-} "
            "stdbuf -oL -eL /workspace/duranta-build/nr-uesoftmodem "
            "-O /configs/ue_access_miab_zmq.conf",
        ],
        log_path=DURANTA_LOG_DIR / "access_ue.log",
    )
    return cu_cp_1, cu_up_1, cu_cp_2, cu_up_2, donor_du_1, donor_du_2, miab_mt, miab_du, access_ue


def print_diagnostic_tails(procs: list[ManagedProcess]) -> None:
    print("\n=== Diagnostic Log Tails ===", file=sys.stderr)
    for label, path in (
        ("logs/ocudu/cu_cp_1.log", OCUDU_LOG_DIR / "cu_cp_1.log"),
        ("logs/ocudu/cu_cp_2.log", OCUDU_LOG_DIR / "cu_cp_2.log"),
        ("logs/ocudu/cu_up.log", OCUDU_LOG_DIR / "cu_up.log"),
        ("logs/ocudu/cu_up_2.log", OCUDU_LOG_DIR / "cu_up_2.log"),
        ("logs/ocudu/donor_du_1.log", OCUDU_LOG_DIR / "donor_du_1.log"),
        ("logs/ocudu/donor_du_2.log", OCUDU_LOG_DIR / "donor_du_2.log"),
        ("logs/ocudu/miab_du.log", OCUDU_LOG_DIR / "miab_du.log"),
    ):
        print(f"--- {label} (last 25 lines) ---", file=sys.stderr)
        print(read_tail(path, max_lines=25), file=sys.stderr)
    for proc in procs:
        print(f"--- {proc.container} stdout/stderr (last 25 lines) ---", file=sys.stderr)
        print(proc.tail_text(max_lines=25), file=sys.stderr)
    broker_logs = run_cmd(["docker", "logs", "--tail", "40", "zmq-rf-broker"], check=False, timeout_s=10.0)
    print("--- zmq-rf-broker logs (last 40 lines) ---", file=sys.stderr)
    print((broker_logs.stdout + broker_logs.stderr).strip() or "<no zmq-rf-broker logs>", file=sys.stderr)
    free_res = run_cmd(["free", "-m"], check=False, timeout_s=5.0)
    print("--- host memory (free -m) ---", file=sys.stderr)
    print(free_res.stdout.strip() or free_res.stderr.strip(), file=sys.stderr)
    ps_res = run_cmd(["ps", "-eo", "pid,ppid,comm,rss,%mem", "--sort=-rss"], check=False, timeout_s=5.0)
    print("--- top RSS processes ---", file=sys.stderr)
    print("\n".join(ps_res.stdout.splitlines()[:20]) if ps_res.stdout else ps_res.stderr.strip(), file=sys.stderr)
    insp_res = run_cmd(
        [
            "docker",
            "inspect",
            "--format",
            "{{.Name}} OOMKilled={{.State.OOMKilled}} ExitCode={{.State.ExitCode}} Status={{.State.Status}}",
            "cu-cp-1",
            "cu-up-1",
            "donor-du-1",
            "cu-cp-2",
            "cu-up-2",
            "donor-du-2",
            "miab-mt",
            "miab-du",
            "access-ue",
        ],
        check=False,
        timeout_s=10.0,
    )
    print("--- container states ---", file=sys.stderr)
    print(insp_res.stdout.strip() or insp_res.stderr.strip(), file=sys.stderr)
    dmesg_res = run_cmd(["dmesg", "-T"], check=False, timeout_s=5.0)
    print("--- dmesg -T (last 20 lines) ---", file=sys.stderr)
    if dmesg_res.returncode == 0 and dmesg_res.stdout:
        print("\n".join(dmesg_res.stdout.splitlines()[-20:]), file=sys.stderr)
    else:
        print(f"<unavailable rc={dmesg_res.returncode}: {dmesg_res.stderr.strip()}>", file=sys.stderr)


def verify_flushed_ocudu_logs() -> None:
    for name in ("cu_cp_1.log", "cu_cp_2.log"):
        p = OCUDU_LOG_DIR / name
        if not log_contains_any(p, ('"NG Setup Procedure" finished successfully', "Connected to AMF")):
            raise RuntimeError(f"Flushed {p} missing NGAP setup confirmation.")
    for name in ("cu_up.log", "cu_up_2.log"):
        p = OCUDU_LOG_DIR / name
        if not log_contains_any(p, ('"E1AP CU-UP Setup Procedure" finalized', "GNB-CU-UP-E1SetupResponse")):
            raise RuntimeError(f"Flushed {p} missing E1AP setup confirmation.")
    for name in ("donor_du_1.log", "donor_du_2.log", "miab_du.log"):
        p = OCUDU_LOG_DIR / name
        if not log_contains_all(p, ("F1SetupResponse", "Cell was activated")):
            raise RuntimeError(f"Flushed {p} missing F1SetupResponse / Cell activation.")
    cu_cp_1_log = OCUDU_LOG_DIR / "cu_cp_1.log"
    if not log_contains_all(
        cu_cp_1_log,
        (
            "IABTransportMigrationManagement",
            "IABTransportMigrationModification",
            "MIABF1SetupTriggering",
            "MIABF1SetupOutcomeNotification",
        ),
    ):
        raise RuntimeError(f"Flushed {cu_cp_1_log} missing mIAB inter-donor migration markers.")
    miab_du_log = OCUDU_LOG_DIR / "miab_du.log"
    if not log_contains_all(
        miab_du_log,
        ("IAB IPC: received MT_UPDATE", "F1-C SCTP migrated local address", "F1-U UDP ext_bind_addr updated"),
    ):
        raise RuntimeError(f"Flushed {miab_du_log} missing mIAB-DU F1-U/F1-C socket migration markers.")


def run_pcap_verification() -> None:
    print("[11/11] Running PCAP verification for profile 'phase7-miab-interdonor' (--allow-lab-open5gs)...")
    if shutil.which("tshark"):
        cmd = [
            sys.executable,
            str(WORKSPACE_ROOT / "scripts" / "verify_iab_pcap.py"),
            "--profile",
            "phase7-miab-interdonor",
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
            "phase7-miab-interdonor",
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
        print(f"\nReceived signal {signum}; tearing down Dual-Donor mIAB processes...", file=sys.stderr)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
    _install_signal_handlers()

    parser = argparse.ArgumentParser(description="Automated Phase 7 Part B Rel-18 mIAB Inter-Donor Migration runner.")
    parser.add_argument("--ran-timeout", type=float, default=120.0, help="Per-node RAN startup timeout in seconds.")
    parser.add_argument("--ue-timeout", type=float, default=90.0, help="UE attachment / migration timeout in seconds.")
    parser.add_argument(
        "--keep-miab-stack",
        action="store_true",
        help="Leave docker-compose.miab-interdonor.yml running instead of restoring default docker-compose.yml.",
    )
    args = parser.parse_args()

    try:
        bring_up_miab_stack()
        try:
            prepare_clean_state()
            configure_dual_donor_routes()

            cu_cp_1, cu_up_1, cu_cp_2, cu_up_2, donor_du_1, donor_du_2, miab_mt, miab_du, access_ue = build_processes()
            started_procs: list[ManagedProcess] = []

            try:
                initial_gnb_count = count_occurrences(AMF_LOG_PATH, "Number of gNBs is now")

                print("[3/11] Starting Donor-1 (cu-cp-1, cu-up-1, donor-du-1) & Donor-2 (cu-cp-2, cu-up-2, donor-du-2)...")
                cu_cp_1.start()
                started_procs.append(cu_cp_1)
                wait_until(
                    "cu-cp-1 startup and N2/NGAP setup",
                    lambda: cu_cp_1.output_contains("started ===") and has_sctp_estab("cu-cp-1", "10.53.1.2:38412"),
                    cu_cp_1,
                    args.ran_timeout,
                )

                cu_up_1.start()
                started_procs.append(cu_up_1)
                wait_until(
                    "cu-up-1 startup and E1 SCTP setup",
                    lambda: cu_up_1.output_contains("started ===") and has_sctp_estab("cu-up-1", "10.53.1.10:38462"),
                    cu_up_1,
                    args.ran_timeout,
                )

                cu_cp_2.start()
                started_procs.append(cu_cp_2)
                wait_until(
                    "cu-cp-2 startup, N2/NGAP setup, and Xn-C association (10.53.1.10 <-> 10.53.1.30:38422)",
                    lambda: cu_cp_2.output_contains("started ===")
                    and has_sctp_estab("cu-cp-2", "10.53.1.2:38412")
                    and (has_sctp_estab("cu-cp-1", "10.53.1.30:38422") or has_sctp_estab("cu-cp-2", "10.53.1.10:38422")),
                    (cu_cp_1, cu_cp_2),
                    args.ran_timeout,
                )

                cu_up_2.start()
                started_procs.append(cu_up_2)
                wait_until(
                    "cu-up-2 startup and E1 SCTP setup to cu-cp-2",
                    lambda: cu_up_2.output_contains("started ===") and has_sctp_estab("cu-up-2", "10.53.1.30:38462"),
                    cu_up_2,
                    args.ran_timeout,
                )

                donor_du_1.start()
                started_procs.append(donor_du_1)
                wait_until(
                    "donor-du-1 startup, F1-C SCTP, ZMQ TX (:4556), and ocudubap0 (10.53.3.1/24)",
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
                started_procs.append(donor_du_2)
                wait_until(
                    "donor-du-2 startup, F1-C SCTP, ZMQ TX (:4560), and ocudubap0 (10.53.4.1/24)",
                    lambda: donor_du_2.output_contains("started ===")
                    and has_sctp_estab("donor-du-2", "10.53.1.30:38472")
                    and has_tcp_listen("donor-du-2", 4560)
                    and iface_is_up("donor-du-2", DONOR_TUN_IFACE)
                    and extract_ipv4("donor-du-2", DONOR_TUN_IFACE, r"10\.53\.4\.\d+") == DONOR2_TUN_IP,
                    tuple(started_procs),
                    args.ran_timeout,
                )
                configure_donor_du_sysctls("donor-du-2")
                print(f"  OK: Both Donor gNBs active & Xn-C established (AMF gNBs baseline={initial_gnb_count}).")

                print("[4/11] Starting mIAB-MT (IMSI 001010123456780, OAM DRB1 + oaibap0)...")
                miab_mt.start()
                started_procs.append(miab_mt)
                required_mt_logs = (
                    "Configured BAP entity",
                    "Assigned IP",
                    "Added BH-RLC channel",
                    "Created backhaul TUN interface oaibap0",
                )
                wait_until(
                    "miab-mt oaibap0 (10.53.3.x), OAM oaitun_ue1 (10.45.x.x), and IAB IPC UDS",
                    lambda: iface_is_up("miab-mt", UE_TUN_IFACE)
                    and extract_ipv4("miab-mt", UE_TUN_IFACE, r"10\.53\.3\.\d+") is not None
                    and iface_is_up("miab-mt", ACCESS_TUN_IFACE)
                    and extract_ipv4("miab-mt", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+") is not None
                    and miab_mt.output_contains_all(required_mt_logs)
                    and socket_exists("miab-mt", "/run/iab-ipc/iab_ctrl.sock"),
                    tuple(started_procs),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                miab_ip1 = extract_ipv4("miab-mt", UE_TUN_IFACE, r"10\.53\.3\.\d+")
                miab_oam_ip = extract_ipv4("miab-mt", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+")
                assert miab_ip1 is not None and miab_oam_ip is not None
                configure_miab_mt_host_routes(DONOR1_TUN_IP, miab_ip1)
                print(f"  OK: mIAB-MT attached on Donor-1 (oaibap0={miab_ip1}, OAM oaitun_ue1={miab_oam_ip}).")
                time.sleep(1.5)

                print("[5/11] Starting anchored mIAB-DU (PCI=20, F1-C/F1-U -> Donor-CU 1)...")
                miab_du.start()
                started_procs.append(miab_du)
                wait_until(
                    "miab-du F1-C SCTP to cu-cp-1 (10.53.1.10:38472) and ZMQ TX (:4558)",
                    lambda: miab_du.output_contains("started ===")
                    and has_sctp_estab("miab-du", "10.53.1.10:38472", local_ip=miab_ip1)
                    and has_tcp_listen("miab-du", 4558),
                    tuple(started_procs),
                    args.ran_timeout,
                    poll_interval_s=0.5,
                )
                time.sleep(1.5)

                print("[6/11] Starting Access-UE under mIAB-DU (PCI=20)...")
                access_ue.start()
                started_procs.append(access_ue)
                wait_until(
                    "access-ue oaitun_ue1 IPv4 (10.45.x.x)",
                    lambda: iface_is_up("access-ue", ACCESS_TUN_IFACE)
                    and extract_ipv4("access-ue", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+") is not None,
                    tuple(started_procs),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                access_ue_ip = extract_ipv4("access-ue", ACCESS_TUN_IFACE, r"10\.45\.\d+\.\d+")
                assert access_ue_ip is not None
                verify_broker_rf_isolation()

                print("[7/11] Pre-migration Data Plane Proof (Access-UE under Donor-1)...")
                wait_pdu_session_user_plane_ready("access-ue")
                run_strict_ping("access-ue", "Pre-migration Access-UE ICMP ping")
                run_iperf3_check(access_ue_ip, "Pre-migration", include_udp=False)

                print("[8/11] Sweeping ZMQ RF Broker (donor_du_1 -> donor_du_2) to trigger Event A3 Inter-Donor XnAP Migration...")
                for atten in (35.0, 15.0, 5.0, 0.0):
                    broker_set_bidir("donor_du_2", "miab_mt", atten, muted=False)
                    time.sleep(0.4)
                for atten in (6.0, 12.0, 18.0):
                    broker_set_bidir("donor_du_1", "miab_mt", atten, muted=False)
                    time.sleep(0.5)

                wait_until(
                    "F1AP Proc 34 new oaibap0 IPv4 (10.53.4.y) on mIAB-MT",
                    lambda: extract_ipv4("miab-mt", UE_TUN_IFACE, r"10\.53\.4\.\d+") is not None,
                    tuple(started_procs),
                    args.ue_timeout,
                    poll_interval_s=0.2,
                )
                miab_ip2 = extract_ipv4("miab-mt", UE_TUN_IFACE, r"10\.53\.4\.\d+")
                assert miab_ip2 is not None
                configure_miab_mt_host_routes(DONOR2_TUN_IP, miab_ip2)

                wait_until(
                    "Inter-donor XnAP handover, MT_UPDATE, and mIAB-DU socket migration",
                    lambda: (
                        miab_mt.output_contains("IAB-MT: Published MT_UPDATE")
                        and has_sctp_estab("miab-du", "10.53.1.10:38472", local_ip=miab_ip2)
                        and log_contains_all(
                            OCUDU_LOG_DIR / "miab_du.log",
                            (
                                "IAB IPC: received MT_UPDATE",
                                "F1-C SCTP migrated local address",
                                "F1-U UDP ext_bind_addr updated",
                                "F1SetupResponse",
                                "MIABF1SetupTriggering",
                                "MIABF1SetupOutcomeNotification",
                            ),
                        )
                    ),
                    tuple(started_procs),
                    args.ue_timeout,
                    poll_interval_s=0.5,
                )
                print(f"  OK: mIAB-MT migrated onto Donor-DU 2 (new oaibap0 IP={miab_ip2}); severing Donor-DU 1 link...")
                for atten in (30.0, 45.0, 60.0):
                    broker_set_bidir("donor_du_1", "miab_mt", atten, muted=False)
                    time.sleep(0.25)
                broker_cut_link("donor_du_1", "miab_mt")
                time.sleep(2.0)

                if not has_sctp_estab("miab-du", "10.53.1.10:38472"):
                    raise RuntimeError("mIAB-DU F1-C SCTP association to Donor-CU 1 (10.53.1.10:38472) lost after migration.")

                print("[9/11] Post-migration Data Plane Proof (Access-UE anchored to Donor-CU 1 via Donor-DU 2)...")
                wait_pdu_session_user_plane_ready("access-ue", timeout_s=20.0)
                run_strict_ping("access-ue", "Post-migration Access-UE ICMP ping")
                run_iperf3_check(access_ue_ip, "Post-migration", include_udp=True)

                for container, proc_name in RAN_UE_CONTAINERS:
                    if not is_proc_running(container, proc_name):
                        raise RuntimeError(f"Process '{proc_name}' in '{container}' crashed during inter-donor migration.")
                print("  OK: Post-migration ping (0% loss) & iperf3 TCP/UDP (> 0.3 Mbps) PASSED with zero crashes.")
            except Exception:
                print_diagnostic_tails(started_procs)
                raise
            finally:
                print("[10/11] Tearing down RAN/UE processes cleanly...")
                teardown_processes(started_procs)

            verify_flushed_ocudu_logs()
            print("  OK: Flushed OCUDU logs confirmed XnAP/F1AP/E1AP/mIAB-DU socket migration.")
            run_pcap_verification()
        finally:
            if not args.keep_miab_stack:
                restore_default_stack()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print("Phase 7 Part B Rel-18 mIAB Inter-Donor Migration over XnAP E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
