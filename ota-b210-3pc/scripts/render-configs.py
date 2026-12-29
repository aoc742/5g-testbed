#!/usr/bin/env python3
"""Render bare-metal 3-PC USRP B210 configs from ota-b210-3pc/.env and configs/*.tmpl.

Validates:
  - LF line endings in all rendered files
  - Mandatory 'L' 64-bit integer suffix on C = <freq>L; in Duranta configs
  - Valid clock/time sources (external | gpsdo | internal)
  - Valid RF_MODE (inband | outofband)
  - Distinct USRP B210 serials on PC2 (IAB_MT_USRP_SERIAL != IAB_DU_USRP_SERIAL)
  - Valid 64-hex-char IPsec PSK
  - Zero unreplaced __PLACEHOLDER__ tokens
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

OTA_DIR = Path(__file__).resolve().parent.parent
TMPL_DIR = OTA_DIR / "configs"
OUT_DIR = OTA_DIR / "runtime" / "configs"

OAI_CLOCK_ENUM = {
    "internal": "0",
    "external": "1",
    "gpsdo": "2",
}

TEMPLATES: tuple[tuple[str, str], ...] = (
    ("open5gs/amf.yaml.tmpl", "open5gs/amf.yaml"),
    ("open5gs/smf.yaml.tmpl", "open5gs/smf.yaml"),
    ("open5gs/upf.yaml.tmpl", "open5gs/upf.yaml"),
    ("ocudu/cu_cp_donor.yml.tmpl", "ocudu/cu_cp_donor.yml"),
    ("ocudu/cu_up_donor.yml.tmpl", "ocudu/cu_up_donor.yml"),
    ("ocudu/du_donor_b210.yml.tmpl", "ocudu/du_donor_b210.yml"),
    ("ocudu/du_iab_hop1_b210.yml.tmpl", "ocudu/du_iab_hop1_b210.yml"),
    ("duranta/ue_iab_mt_b210.conf.tmpl", "duranta/ue_iab_mt_b210.conf"),
    ("duranta/ue_access_b210.conf.tmpl", "duranta/ue_access_b210.conf"),
)


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def parse_bool(val: str, name: str) -> bool:
    low = val.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"Invalid boolean for {name}: {val!r}")


def build_uhd_args(serial: str, *, recv_frames: int = 64, send_frames: int = 64) -> str:
    parts = ["type=b200"]
    if serial.strip():
        parts.append(f"serial={serial.strip()}")
    parts.extend([f"num_recv_frames={recv_frames}", f"num_send_frames={send_frames}"])
    return ",".join(parts)


def build_ssb_cfg(dl_arfcn: str) -> str:
    # For our standard Band n78 20 MHz cell (ARFCN 632628 = 3489.42 MHz), SSB sits at
    # GSCN 7836 (ssb_start_subcarrier = 48). Locking directly avoids 8-GSCN scan USB RX overflows.
    if dl_arfcn.strip() == "632628":
        return "ssb             = 48;\nue-scan-carrier = 0;"
    return "ue-scan-carrier = 1;"


def main() -> int:
    parser = argparse.ArgumentParser(description="Render 3-PC B210 OTA configs from .env.")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Path to .env file (defaults to ota-b210-3pc/.env, falling back to .env.example).",
    )
    parser.add_argument(
        "--role",
        choices=("all", "donor", "iab-node", "access-ue"),
        default="all",
        help="Host role for strict serial validation (iab-node requires both MT and DU serials).",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate rendering without writing files to disk.",
    )
    args = parser.parse_args()

    defaults = parse_env_file(OTA_DIR / ".env.example")
    env_path = args.env_file or (OTA_DIR / ".env")
    env = dict(defaults)
    if env_path.is_file():
        env.update(parse_env_file(env_path))
    else:
        print(f"[render] {env_path} not found; rendering with .env.example defaults.", file=sys.stderr)

    clock_src = env["CLOCK_SOURCE"].strip().lower()
    time_src = env["TIME_SOURCE"].strip().lower()
    if clock_src not in OAI_CLOCK_ENUM:
        print(f"ERROR: Invalid CLOCK_SOURCE={clock_src!r} (expected external|gpsdo|internal).", file=sys.stderr)
        return 1
    if time_src not in OAI_CLOCK_ENUM:
        print(f"ERROR: Invalid TIME_SOURCE={time_src!r} (expected external|gpsdo|internal).", file=sys.stderr)
        return 1

    rf_mode = env["RF_MODE"].strip().lower()
    if rf_mode not in ("inband", "outofband"):
        print(f"ERROR: Invalid RF_MODE={rf_mode!r} (expected inband|outofband).", file=sys.stderr)
        return 1

    donor_arfcn = env["DONOR_DL_ARFCN"].strip()
    donor_freq = env["DONOR_FREQ_HZ"].strip()
    if rf_mode == "inband":
        access_arfcn = donor_arfcn
        access_freq = donor_freq
    else:
        access_arfcn = env["ACCESS_OOB_DL_ARFCN"].strip()
        access_freq = env["ACCESS_OOB_FREQ_HZ"].strip()

    for label, freq in (("DONOR_FREQ_HZ", donor_freq), ("ACCESS_FREQ_HZ", access_freq)):
        if not freq.isdigit() or int(freq) < 1_000_000_000:
            print(f"ERROR: Invalid {label}={freq!r} (expected Hz integer, e.g. 3489420000).", file=sys.stderr)
            return 1

    mt_serial = env.get("IAB_MT_USRP_SERIAL", "").strip()
    du_serial = env.get("IAB_DU_USRP_SERIAL", "").strip()
    if mt_serial and du_serial and mt_serial == du_serial:
        print(
            f"ERROR: IAB_MT_USRP_SERIAL and IAB_DU_USRP_SERIAL are identical ({mt_serial!r}). "
            "PC2 has two USRP B210s and each process must bind a distinct serial.",
            file=sys.stderr,
        )
        return 1
    if args.role == "iab-node" and (not mt_serial or not du_serial):
        print(
            "ERROR: Role 'iab-node' (PC2) requires BOTH IAB_MT_USRP_SERIAL and IAB_DU_USRP_SERIAL "
            "in ota-b210-3pc/.env (discover via: uhd_find_devices --args='type=b200').",
            file=sys.stderr,
        )
        return 1

    psk_hex = env["IAB_IPSEC_PSK_HEX"].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", psk_hex):
        print("ERROR: IAB_IPSEC_PSK_HEX must be exactly 64 hex characters.", file=sys.stderr)
        return 1

    spi_base_int = int(env["IAB_IPSEC_SPI_BASE"].strip(), 0)
    allow_unauth = parse_bool(env["IAB_ALLOW_UNAUTH_OPEN5GS"], "IAB_ALLOW_UNAUTH_OPEN5GS")
    tdd_hsna = parse_bool(env["IAB_TDD_HSNA_ENABLED"], "IAB_TDD_HSNA_ENABLED")
    ipsec_enabled = parse_bool(env["IAB_IPSEC_ENABLED"], "IAB_IPSEC_ENABLED")
    pusch_tp = parse_bool(env.get("PUSCH_TRANSFORM_PRECODING", "false"), "PUSCH_TRANSFORM_PRECODING")

    mcs_table = env.get("MCS_TABLE", "qam64").strip().lower() or "qam64"
    if mcs_table not in ("qam64", "qam256", "qam64lowse"):
        print(f"ERROR: Invalid MCS_TABLE={mcs_table!r} (expected qam64|qam256|qam64lowse).", file=sys.stderr)
        return 1
    max_table_mcs = 27 if mcs_table == "qam256" else 28
    max_dl_mcs = min(int(env.get("MAX_DL_MCS", str(max_table_mcs)).strip() or str(max_table_mcs)), max_table_mcs)
    max_ul_mcs = min(int(env.get("MAX_UL_MCS", str(max_table_mcs)).strip() or str(max_table_mcs)), max_table_mcs)

    ce_td_raw = env.get("PUSCH_CE_TD_STRATEGY", "auto").strip().lower() or "auto"
    if ce_td_raw == "auto":
        pusch_ce_td = "interpolate" if clock_src in ("external", "gpsdo") else "average"
    elif ce_td_raw in ("interpolate", "average"):
        pusch_ce_td = ce_td_raw
    else:
        print(f"ERROR: Invalid PUSCH_CE_TD_STRATEGY={ce_td_raw!r} (expected auto|interpolate|average).", file=sys.stderr)
        return 1

    ce_cfo_raw = env.get("PUSCH_CE_CFO_COMP", "auto").strip().lower() or "auto"
    if ce_cfo_raw == "auto":
        pusch_ce_cfo = "false" if clock_src in ("external", "gpsdo") else "true"
    else:
        pusch_ce_cfo = "true" if parse_bool(ce_cfo_raw, "PUSCH_CE_CFO_COMP") else "false"

    replacements = {
        "__LOG_DIR__": str(OTA_DIR / "logs"),
        "__PCAP_DIR__": str(OTA_DIR / "pcaps"),
        "__PLMN__": env["PLMN"].strip(),
        "__TAC__": env["TAC"].strip(),
        "__SST__": env["SST"].strip(),
        "__UE_APN__": env["UE_APN"].strip(),
        "__UE_KEY__": env["UE_KEY"].strip(),
        "__UE_OPC__": env["UE_OPC"].strip(),
        "__MT_IMSI__": env["MT_IMSI"].strip(),
        "__ACCESS_UE_IMSI__": env["ACCESS_UE_IMSI"].strip(),
        "__DONOR_AMF_IP__": env["DONOR_AMF_IP"].strip(),
        "__DONOR_CU_CP_IP__": env["DONOR_CU_CP_IP"].strip(),
        "__DONOR_CU_UP_E1_IP__": env["DONOR_CU_UP_E1_IP"].strip(),
        "__DONOR_CU_UP_F1U_IP__": env["DONOR_CU_UP_F1U_IP"].strip(),
        "__DONOR_DU_F1C_IP__": env["DONOR_DU_F1C_IP"].strip(),
        "__DONOR_DU_F1U_IP__": env["DONOR_DU_F1U_IP"].strip(),
        "__DONOR_BAP_TUN_IFACE__": env["DONOR_BAP_TUN_IFACE"].strip(),
        "__DONOR_BAP_TUN_IP__": env["DONOR_BAP_TUN_IP"].strip(),
        "__DONOR_BAP_POOL_PREFIX__": env["DONOR_BAP_POOL_PREFIX"].strip(),
        "__UPF_UE_GATEWAY_IP__": env["UPF_UE_GATEWAY_IP"].strip(),
        "__IAB_IPC_UDS_PATH__": env["IAB_IPC_UDS_PATH"].strip(),
        "__CLOCK_SOURCE__": clock_src,
        "__TIME_SOURCE__": time_src,
        "__OAI_CLOCK_SOURCE_ENUM__": OAI_CLOCK_ENUM[clock_src],
        "__OAI_TIME_SOURCE_ENUM__": OAI_CLOCK_ENUM[time_src],
        "__DONOR_DL_ARFCN__": donor_arfcn,
        "__DONOR_FREQ_HZ__": donor_freq,
        "__DONOR_SSB_CFG__": build_ssb_cfg(donor_arfcn),
        "__ACCESS_DL_ARFCN__": access_arfcn,
        "__ACCESS_FREQ_HZ__": access_freq,
        "__ACCESS_SSB_CFG__": build_ssb_cfg(access_arfcn),
        "__DONOR_USRP_ARGS__": build_uhd_args(env.get("DONOR_USRP_SERIAL", "")),
        "__IAB_MT_USRP_ARGS__": build_uhd_args(mt_serial, recv_frames=512, send_frames=256),
        "__IAB_DU_USRP_ARGS__": build_uhd_args(du_serial),
        "__ACCESS_UE_USRP_ARGS__": build_uhd_args(env.get("ACCESS_UE_USRP_SERIAL", ""), recv_frames=512, send_frames=256),
        "__DONOR_TX_GAIN__": env["DONOR_TX_GAIN"].strip(),
        "__DONOR_RX_GAIN__": env["DONOR_RX_GAIN"].strip(),
        "__DU_TX_GAIN_BACKOFF__": env.get("DU_TX_GAIN_BACKOFF", "14.0").strip() or "14.0",
        "__DONOR_TIME_ALIGNMENT_CAL__": env.get("DONOR_TIME_ALIGNMENT_CAL", "auto").strip() or "auto",
        "__IAB_DU_TX_GAIN__": env["IAB_DU_TX_GAIN"].strip(),
        "__IAB_DU_RX_GAIN__": env["IAB_DU_RX_GAIN"].strip(),
        "__IAB_DU_TIME_ALIGNMENT_CAL__": env.get("IAB_DU_TIME_ALIGNMENT_CAL", "auto").strip() or "auto",
        "__IAB_MT_RX_GAIN__": env["IAB_MT_RX_GAIN"].strip(),
        "__IAB_MT_TX_GAIN__": env["IAB_MT_TX_GAIN"].strip(),
        "__ACCESS_UE_RX_GAIN__": env["ACCESS_UE_RX_GAIN"].strip(),
        "__ACCESS_UE_TX_GAIN__": env["ACCESS_UE_TX_GAIN"].strip(),
        "__UE_CONT_FO_COMP__": env.get("UE_CONT_FO_COMP", "1").strip() or "1",
        "__UE_MAX_LDPC_ITERATIONS__": env.get("UE_MAX_LDPC_ITERATIONS", "16").strip() or "16",
        "__MCS_TABLE__": mcs_table,
        "__MAX_DL_MCS__": str(max_dl_mcs),
        "__MAX_UL_MCS__": str(max_ul_mcs),
        "__PUSCH_CE_TD_STRATEGY__": pusch_ce_td,
        "__PUSCH_CE_CFO_COMP__": pusch_ce_cfo,
        "__PUSCH_TRANSFORM_PRECODING__": "true" if pusch_tp else "false",
        "__IAB_ALLOW_UNAUTH_OPEN5GS__": "true" if allow_unauth else "false",
        "__TDD_HSNA_ENABLED__": "true" if tdd_hsna else "false",
        "__IPSEC_ENABLED__": "true" if ipsec_enabled else "false",
        "__IPSEC_ENABLED_INT__": "1" if ipsec_enabled else "0",
        "__IPSEC_PSK_HEX__": psk_hex,
        "__IPSEC_SPI_BASE_HEX__": hex(spi_base_int),
        "__IPSEC_SPI_BASE_DEC__": str(spi_base_int),
        "__IPC_RT_PRIORITY__": env["IPC_RT_PRIORITY"].strip(),
        "__DONOR_IPC_CPU_CORE__": env["DONOR_IPC_CPU_CORE"].strip(),
        "__IAB_DU_IPC_CPU_CORE__": env["IAB_DU_IPC_CPU_CORE"].strip(),
        "__IAB_MT_IPC_CPU_CORE__": env["IAB_MT_IPC_CPU_CORE"].strip(),
    }

    placeholder_re = re.compile(r"__[A-Z0-9_]+__")
    for rel_tmpl, rel_out in TEMPLATES:
        tmpl_path = TMPL_DIR / rel_tmpl
        if not tmpl_path.is_file():
            print(f"ERROR: Missing template: {tmpl_path}", file=sys.stderr)
            return 1
        content = tmpl_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for key, val in replacements.items():
            content = content.replace(key, val)
        leftover = placeholder_re.findall(content)
        if leftover:
            print(f"ERROR: Unreplaced placeholder(s) in {rel_tmpl}: {leftover}", file=sys.stderr)
            return 1
        if rel_out.endswith(".conf"):
            if not re.search(r"\bC\s*=\s*\d+L;", content):
                print(f"ERROR: Rendered {rel_out} missing mandatory 64-bit 'L' suffix on C = <freq>L;.", file=sys.stderr)
                return 1
        if not args.check_only:
            out_path = OUT_DIR / rel_out
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content.encode("utf-8"))

    mode_note = "checked" if args.check_only else f"rendered into {OUT_DIR}"
    print(
        f"[render] OK ({len(TEMPLATES)} configs {mode_note}): "
        f"RF_MODE={rf_mode} (Donor ARFCN={donor_arfcn}/{donor_freq}Hz, Access ARFCN={access_arfcn}/{access_freq}Hz), "
        f"clock/sync={clock_src}/{time_src}, tdd_hsna={tdd_hsna}, ipsec={ipsec_enabled}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
