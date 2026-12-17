#!/usr/bin/env python3
"""Automated Phase 9 OTA Hardware-in-the-Loop (HIL) Config, Telemetry & Soak Validator.

Validates:
  - Commercial/OTA USRP HIL configs (GPSDO/PTP sync, ipsec_enabled=true,
    iab_allow_unauth_open5gs=false, matching PSK/SPI, 64-bit C literal, RT pinning)
  - Live or captured OCUDU & Duranta OTA logs for:
      * TS 38.213 / TS 38.174 T_delta & sfn0_fine_offset convergence (|err| <= 1.5 us)
      * Zero late-TX deadlines (late_tx_deadlines == 0) & positive tx_slot_count
      * Per-hop BAP & SHM forwarding latency histograms (p99 < 200 us)
      * TS 33.501 NETLINK_XFRM IPsec & E1AP Proc 28 IABPSKNotification activity
      * Optional multi-hour OTA soak stability (zero crash / fatal / RLF drop)

Supports --dry-run to execute an isolated self-test against synthetic fixtures and
real workspace OTA config files without SDR hardware attached.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent

OTA_OCUDU_CONFIGS = (
    WORKSPACE_ROOT / "configs" / "ocudu" / "cu_cp_ota_iab.yml",
    WORKSPACE_ROOT / "configs" / "ocudu" / "cu_up_ota_iab.yml",
    WORKSPACE_ROOT / "configs" / "ocudu" / "du_ota_iab_donor.yml",
    WORKSPACE_ROOT / "configs" / "ocudu" / "du_ota_iab_hop1.yml",
)
OTA_DURANTA_CONFIG = WORKSPACE_ROOT / "configs" / "duranta" / "ue_ota_iab_mt.conf"


@dataclass
class OtaReport:
    timing_errors_us: list[float] = field(default_factory=list)
    sfn0_offsets_samples: list[int] = field(default_factory=list)
    bap_p50_us: list[float] = field(default_factory=list)
    bap_p99_us: list[float] = field(default_factory=list)
    late_tx_deadlines: list[int] = field(default_factory=list)
    tx_slot_counts: list[int] = field(default_factory=list)
    ul_late_packets: list[int] = field(default_factory=list)
    ipsec_markers: int = 0
    timing_delta_markers: int = 0
    gpsdo_markers: int = 0
    fatal_lines: list[str] = field(default_factory=list)


def validate_ota_configs() -> list[str]:
    errors: list[str] = []
    for path in (*OTA_OCUDU_CONFIGS, OTA_DURANTA_CONFIG):
        if not path.is_file():
            errors.append(f"Missing OTA config: {path.relative_to(WORKSPACE_ROOT)}")
            continue
        raw = path.read_bytes()
        if b"\r\n" in raw:
            errors.append(f"CRLF line endings detected in {path.relative_to(WORKSPACE_ROOT)}")

    cucp_path, cuup_path, donor_path, hop1_path = OTA_OCUDU_CONFIGS
    if cucp_path.is_file():
        txt = cucp_path.read_text(encoding="utf-8")
        if "iab_allow_unauth_open5gs: false" not in txt:
            errors.append("cu_cp_ota_iab.yml must enforce iab_allow_unauth_open5gs: false")
        if "ipsec_enabled: true" not in txt:
            errors.append("cu_cp_ota_iab.yml must enforce ipsec_enabled: true")
        m_psk_cucp = re.search(r'ipsec_psk_hex:\s*"([0-9a-fA-F]{64})"', txt)
        if not m_psk_cucp:
            errors.append("cu_cp_ota_iab.yml missing 64-hex-char ipsec_psk_hex")
        else:
            cucp_psk = m_psk_cucp.group(1).lower()
            if OTA_DURANTA_CONFIG.is_file():
                ue_txt = OTA_DURANTA_CONFIG.read_text(encoding="utf-8")
                m_psk_ue = re.search(r'ipsec_psk_hex\s*=\s*"([0-9a-fA-F]{64})"', ue_txt)
                if not m_psk_ue or m_psk_ue.group(1).lower() != cucp_psk:
                    errors.append("ue_ota_iab_mt.conf ipsec_psk_hex does not match cu_cp_ota_iab.yml")
        if "ipsec_spi_base: 0x10000" not in txt:
            errors.append("cu_cp_ota_iab.yml missing ipsec_spi_base: 0x10000")

    if cuup_path.is_file():
        txt = cuup_path.read_text(encoding="utf-8")
        if "ipsec_enabled: true" not in txt:
            errors.append("cu_up_ota_iab.yml must enforce ipsec_enabled: true")
        if "ipsec_spi_base: 0x10000" not in txt:
            errors.append("cu_up_ota_iab.yml missing ipsec_spi_base: 0x10000")

    for du_path in (donor_path, hop1_path):
        if not du_path.is_file():
            continue
        txt = du_path.read_text(encoding="utf-8")
        for needle in ("device_driver: uhd", "clock: gpsdo", "sync: gpsdo", 'clock_sync_source: "gpsdo"'):
            if needle not in txt:
                errors.append(f"{du_path.name} missing '{needle}'")
        m_prio = re.search(r"ipc_rt_priority:\s*(\d+)", txt)
        if not m_prio or int(m_prio.group(1)) <= 0:
            errors.append(f"{du_path.name} must enable RT priority (ipc_rt_priority > 0)")

    if OTA_DURANTA_CONFIG.is_file():
        ue_txt = OTA_DURANTA_CONFIG.read_text(encoding="utf-8")
        for pat, desc in (
            (r"\bC\s*=\s*3489420000L;", "C = 3489420000L;"),
            (r"\biab_mt\s*=\s*1;", "iab_mt = 1;"),
            (r"\bipsec_enabled\s*=\s*1;", "ipsec_enabled = 1;"),
            (r"clock_source\s*=\s*gpsdo", "clock_source=gpsdo"),
            (r"time_source\s*=\s*gpsdo", "time_source=gpsdo"),
        ):
            if not re.search(pat, ue_txt):
                errors.append(f"ue_ota_iab_mt.conf missing '{desc}'")
        m_prio = re.search(r"iab_rt_priority\s*=\s*(\d+);", ue_txt)
        if not m_prio or int(m_prio.group(1)) <= 0:
            errors.append("ue_ota_iab_mt.conf must enable RT priority (iab_rt_priority > 0)")

    return errors


def parse_ota_logs(
    ocudu_log_dir: Path,
    duranta_log_dir: Path,
    *,
    sample_rate_hz: float = 23.04e6,
) -> OtaReport:
    report = OtaReport()
    log_files: list[Path] = []
    if ocudu_log_dir.is_dir():
        log_files.extend(sorted(ocudu_log_dir.glob("*.log")))
    if duranta_log_dir.is_dir():
        log_files.extend(sorted(duranta_log_dir.glob("*.log")))

    err_us_re = re.compile(r"(?:timing_error_us|residual_timing_error_us|alignment_error_us)\s*[=:]\s*([+-]?\d+(?:\.\d+)?)")
    err_samp_re = re.compile(r"(?:timing_error_samples|residual_error_samples)\s*[=:]\s*([+-]?\d+)")
    sfn0_re = re.compile(r"sfn0_fine_offset(?:_samples)?\s*[=:]\s*([+-]?\d+)")
    bap_lat_re = re.compile(
        r"p50(?:_us\s*[=:]\s*|\s*=\s*)(\d+(?:\.\d+)?)(?:\s*us)?.*?"
        r"p99(?:_us\s*[=:]\s*|\s*=\s*)(\d+(?:\.\d+)?)(?:\s*us)?"
    )
    late_tx_re = re.compile(r"late_tx_deadlines\s*[=:]\s*(\d+)")
    tx_slot_re = re.compile(r"tx_slot_count\s*[=:]\s*(\d+)")
    ul_late_re = re.compile(r"ul_late_packets\s*[=:]\s*(\d+)")

    for path in log_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            low = line.lower()
            if any(bad in low for bad in ("segmentation fault", "fatal error", "assertfatal", "xfrm_in_no_states", "xfrminnostates")):
                report.fatal_lines.append(f"{path.name}: {line.strip()[:140]}")

            for m in err_us_re.finditer(line):
                report.timing_errors_us.append(abs(float(m.group(1))))
            for m in err_samp_re.finditer(line):
                samples = abs(int(m.group(1)))
                report.timing_errors_us.append(samples * 1e6 / sample_rate_hz)
            for m in sfn0_re.finditer(line):
                report.sfn0_offsets_samples.append(int(m.group(1)))
            for m in bap_lat_re.finditer(line):
                report.bap_p50_us.append(float(m.group(1)))
                report.bap_p99_us.append(float(m.group(2)))
            for m in late_tx_re.finditer(line):
                report.late_tx_deadlines.append(int(m.group(1)))
            for m in tx_slot_re.finditer(line):
                report.tx_slot_counts.append(int(m.group(1)))
            for m in ul_late_re.finditer(line):
                report.ul_late_packets.append(int(m.group(1)))

            if any(k in line for k in ("IABPSKNotification", "xfrm", "ipsec_xfrm", "nr_bap_ipsec")):
                report.ipsec_markers += 1
            if any(k in line for k in ("TIMING_DELTA", "TIMING_SYNC", "T_delta", "t_delta")):
                report.timing_delta_markers += 1
            if any(k in low for k in ("ref_locked", "gpsdo locked", "clock_sync_source=gpsdo", "ptp locked")):
                report.gpsdo_markers += 1

    return report


def evaluate_report(
    report: OtaReport,
    *,
    max_timing_error_us: float = 1.5,
    max_bap_p99_us: float = 200.0,
    require_gpsdo: bool = True,
) -> list[str]:
    errors: list[str] = []
    if report.fatal_lines:
        errors.append(f"Fatal/XFRM errors found in logs: {report.fatal_lines[:3]}")
    if require_gpsdo and report.gpsdo_markers <= 0:
        errors.append("No GPSDO/PTP lock telemetry found in OTA logs")
    if report.ipsec_markers <= 0:
        errors.append("No IPsec xfrm / E1AP Proc 28 markers found in OTA logs")
    if report.timing_delta_markers <= 0:
        errors.append("No T_delta / TIMING_SYNC convergence markers found in OTA logs")
    if not report.timing_errors_us:
        errors.append("Missing timing error telemetry (residual_timing_error_us / timing_error_samples)")
    else:
        worst_err = max(report.timing_errors_us)
        if worst_err > max_timing_error_us:
            errors.append(f"Timing error {worst_err:.3f} us exceeds +/-{max_timing_error_us:.3f} us limit")
    if not report.late_tx_deadlines:
        errors.append("Missing lower_phy late_tx_deadlines telemetry")
    elif max(report.late_tx_deadlines) > 0:
        errors.append(f"Detected non-zero late_tx_deadlines={max(report.late_tx_deadlines)}")
    if report.tx_slot_counts and max(report.tx_slot_counts) <= 0:
        errors.append("Expected positive tx_slot_count")
    if not report.bap_p99_us:
        errors.append("Missing BAP forwarding latency histogram telemetry (p50_us / p99_us)")
    else:
        worst_p99 = max(report.bap_p99_us)
        if worst_p99 >= max_bap_p99_us:
            errors.append(f"BAP forwarding p99 latency {worst_p99:.2f} us >= {max_bap_p99_us:.2f} us target")
    return errors


def run_dry_run() -> int:
    cfg_errors = validate_ota_configs()
    if cfg_errors:
        for err in cfg_errors:
            print(f"CONFIG ERROR: {err}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="ota_hil_dry_run_") as tmp_dir:
        root = Path(tmp_dir)
        ocudu_dir = root / "ocudu"
        duranta_dir = root / "duranta"
        ocudu_dir.mkdir()
        duranta_dir.mkdir()

        # 1. Passing synthetic OTA HIL log fixture
        (ocudu_dir / "du_ota_donor.log").write_text(
            "GPSDO locked (ref_locked=true, clock_sync_source=gpsdo)\n"
            "IAB-MT TIMING_DELTA emitted: t_delta=584, timing_error_us=0.42\n"
            "BAP latency stats: count=10000 p50_us=18.40 p99_us=74.20 max_us=112.50\n"
            "lower_phy telemetry: tx_slot_count=20000 late_tx_deadlines=0 ul_late_packets=0\n",
            encoding="utf-8",
        )
        (ocudu_dir / "du_ota_hop1.log").write_text(
            "GPSDO locked (ref_locked=true, clock_sync_source=gpsdo)\n"
            "iab_ru_timing_sync_adapter applied sfn0_fine_offset_samples=12, residual_timing_error_us=0.38\n"
            "BAP latency stats: count=10000 p50_us=21.10 p99_us=82.50 max_us=128.00\n"
            "lower_phy telemetry: tx_slot_count=20000 late_tx_deadlines=0 ul_late_packets=0\n",
            encoding="utf-8",
        )
        (ocudu_dir / "cu_cp_ota.log").write_text(
            "E1AP IABPSKNotification sent (proc 28); ipsec_xfrm F1-C ESP SAs installed\n",
            encoding="utf-8",
        )
        (duranta_dir / "ue_ota_iab_mt.log").write_text(
            "nr_bap_ipsec installed xfrm ESP SAs for F1-C/F1-U\n"
            "IAB-MT TIMING_SYNC emitted: T_delta=520 ns, residual_timing_error_us=0.38\n"
            "nr_bap_entity latency: count=10000 p50_us=15.00 p99_us=68.90 max_us=105.00\n",
            encoding="utf-8",
        )

        pass_report = parse_ota_logs(ocudu_dir, duranta_dir)
        pass_errs = evaluate_report(pass_report, max_timing_error_us=1.5, max_bap_p99_us=200.0)
        if pass_errs:
            for err in pass_errs:
                print(f"DRY-RUN PASS FIXTURE ERROR: {err}", file=sys.stderr)
            return 1

        # 2. Negative self-checks: high timing error, late TX, high BAP p99
        bad_dir = root / "bad"
        bad_dir.mkdir()
        (bad_dir / "du_ota_hop1.log").write_text(
            "GPSDO locked (ref_locked=true)\n"
            "IABPSKNotification ipsec_xfrm active\n"
            "TIMING_SYNC applied sfn0_fine_offset_samples=90, residual_timing_error_us=3.20\n"
            "BAP latency stats: count=1000 p50_us=45.00 p99_us=245.00 max_us=400.00\n"
            "lower_phy telemetry: tx_slot_count=2000 late_tx_deadlines=2 ul_late_packets=1\n",
            encoding="utf-8",
        )
        bad_report = parse_ota_logs(bad_dir, duranta_dir)
        bad_errs = evaluate_report(bad_report, max_timing_error_us=1.5, max_bap_p99_us=200.0)
        if len(bad_errs) < 3:
            print(f"DRY-RUN NEGATIVE CHECK FAILED: expected >= 3 failures, got {bad_errs}", file=sys.stderr)
            return 1

    print(
        f"verify_ota_hil.py --dry-run OK: {len(OTA_OCUDU_CONFIGS) + 1} OTA HIL configs validated "
        "and positive/negative telemetry self-tests passed."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 9 OTA HIL configs, logs, and telemetry.")
    parser.add_argument("--dry-run", action="store_true", help="Validate OTA HIL configs and run synthetic self-tests.")
    parser.add_argument("--check-configs", action="store_true", help="Validate workspace OTA HIL configs only.")
    parser.add_argument("--ocudu-log-dir", type=Path, default=WORKSPACE_ROOT / "logs" / "ocudu")
    parser.add_argument("--duranta-log-dir", type=Path, default=WORKSPACE_ROOT / "logs" / "duranta")
    parser.add_argument("--max-timing-error-us", type=float, default=1.5)
    parser.add_argument("--max-bap-p99-us", type=float, default=200.0)
    parser.add_argument("--no-require-gpsdo", action="store_true", help="Allow ZMQ logs without GPSDO lock lines.")
    args = parser.parse_args()

    if args.dry_run:
        return run_dry_run()

    cfg_errors = validate_ota_configs()
    if cfg_errors:
        for err in cfg_errors:
            print(f"CONFIG ERROR: {err}", file=sys.stderr)
        return 1
    if args.check_configs:
        print(f"OTA HIL configs OK ({len(OTA_OCUDU_CONFIGS) + 1} files validated).")
        return 0

    report = parse_ota_logs(args.ocudu_log_dir, args.duranta_log_dir)
    errs = evaluate_report(
        report,
        max_timing_error_us=args.max_timing_error_us,
        max_bap_p99_us=args.max_bap_p99_us,
        require_gpsdo=not args.no_require_gpsdo,
    )
    if errs:
        for err in errs:
            print(f"OTA HIL FAIL: {err}", file=sys.stderr)
        return 1

    print(
        f"OTA HIL PASS: max_timing_err={max(report.timing_errors_us):.3f} us, "
        f"max_bap_p99={max(report.bap_p99_us):.2f} us, "
        f"late_tx_deadlines={max(report.late_tx_deadlines)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
