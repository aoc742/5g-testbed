# OCUDU Radio, SDR & O-RU Compatibility Scorecard (`O5G-RFC v0.1`)

> **Transparency Notice (Zero Fabricated Data):** Every hardware row in the public leaderboard template below is explicitly marked **`PENDING CERTIFICATION`** until executed on a calibrated **Rig A / Rig B** and backed by a signed `O5G-RFC` Evidence Bundle. No benchmark numbers are ever estimated or copied from datasheets.

---

## 1. Objective 100-Point Scoring Rubric

Every Software-Defined Radio (SDR), Split 7.2x O-RU, or Tactical Radio tested against a pinned OCUDU release is scored out of **100 points** across six weighted engineering dimensions derived directly from `O5G-RFC v0.1` test cases:

| Category | Max Points | Constituent `O5G-RFC` Tests | Scoring Criteria |
| :--- | :-: | :--- | :--- |
| **1. RF Signal Fidelity & Spectral Compliance** | **25 pts** | `RFC-L1-001`, `002`, `003`, `004`, `005` | 256QAM EVM margin below 3.5% (8 pts), ACLR/OBUE mask margin (6 pts), TX power flatness & TDD mask (5 pts), UL REFSENS & dynamic range (6 pts). |
| **2. Timing, Sync & Fronthaul Margin** | **20 pts** | `RFC-L1-006`, `RFC-L2-004` | Split 7.2x `T1a`/`Ta4` headroom (`>= 50 µs` = full credit) or zero UHD/Soapy `L`/`U`/`O` at max BW (12 pts); PTP/GNSS/CSAC holdover stability & clean detection (8 pts). |
| **3. Throughput, Multi-UE & COTS Interop** | **15 pts** | `RFC-L1-008`, `009` | % of theoretical TDD throughput across 1 & 4 UEs (7 pts), latency/jitter (3 pts), multi-chipset COTS UE + VoNR interop pass rate (5 pts). |
| **4. 24-Hour Soak & Thermal / VSWR Stability** | **15 pts** | `RFC-L1-010`, `RFC-L3-005` | Zero drops/crashes over 24 h soak (8 pts), EVM & TX power thermal drift `<= 1 dB` / `<= 1%` (4 pts), VSWR / PA fault protection & telemetry (3 pts). |
| **5. Channel / Mobility / Outdoor OTA Resilience** | **15 pts** | `RFC-L2-001..003`, `RFC-L3-001..004` | TDL-A/B/C & 60 dB near-far performance (6 pts), 80 km/h outdoor vehicular mobility & VoNR MOS (5 pts), inter-cell HO / IAB relay stability (4 pts). |
| **6. Automation, O-RAN M-Plane & Tactical Readiness** | **10 pts** | `RFC-L1-007`, `RFC-L2-005..008`, `RFC-L4-001..005` | Zero-touch M-Plane / driver bring-up & golden OCUDU config availability (5 pts), EMCON `< 100 ms` mute, anti-jam/hop, and soldier `< 60 s` startup readiness (5 pts). |
| **TOTAL** | **100 pts** | All Applicable Tier Tests | **Platinum:** `>= 92` \| **Gold:** `85–91` \| **Silver:** `75–84` \| **Lab-Only:** `< 75` |

### Hard Disqualifiers (Automatic Score Cap / Fail)
Regardless of weighted point total, a DUT **cannot** earn `Gold`/`Platinum` or an `O5G-L1..L4` certification badge if any hard gate fails:
- Any OBUE / ACLR regulatory emission violation (`RFC-L1-003` FAIL)
- Any unrecovered crash or cell outage during the 24-hour soak (`RFC-L1-010` FAIL)
- Persistent OFH/UHD late-TX drops (`> 10^-6` slot drop rate) at advertised carrier bandwidth (`RFC-L1-006` FAIL)
- Failure to mute RF TX below `-85 dBm/MHz` during EMCON-3 (for `L4-TAC` tactical badge only)

---

## 2. Qualification Badges

Radios earn modular, verifiable badges displayed alongside their pinned OCUDU release tag (e.g., `OCUDU v26.x / feat/unified-all-features`):

| Badge | Meaning | Required Passed Suite |
| :--- | :--- | :--- |
| **`[O5G-L1-RF]`** | Benchtop Conductive & 24h Soak Certified | `RFC-L1-001` through `RFC-L1-010` |
| **`[O5G-L2-CH]`** | HIL Multipath, Doppler, Near-Far & Threat Certified | `L1` + `RFC-L2-001` through `RFC-L2-008` |
| **`[O5G-L3-OTA]`** | Controlled Outdoor Range & 80 km/h Mobility Certified | `L2` + `RFC-L3-001` through `RFC-L3-006` |
| **`[O5G-L4-TAC]`** | Contested Mission, PACE, Attrition & EW Certified | `L3` + `RFC-L4-001` through `RFC-L4-005` |
| **`[O5G-IAB]`** | Verified Outdoor 3GPP Rel-18 IAB Donor / Relay Capable | `L3` + `RFC-L3-003` (IAB Multi-Hop Profile) |
| **`[O5G-VONR]`** | Verified Dual-PDU VoNR SIP/RTP + N5 QoS Capable | `RFC-L1-009` + `RFC-L3-002` (MOS >= 3.5) |

---

## 3. Public OCUDU Radio / SDR / O-RU Compatibility Leaderboard (Template)

This table is the public-facing **OCUDU Hardware Compatibility Matrix** published on the community portal and updated automatically from signed `scorecard.json` artifacts.

| Radio / O-RU Model | Class | Interface | Target Band(s) | Target Max BW / MIMO | OCUDU Release | Score (/100) | Earned Badges | Golden Config | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :-: | :--- | :--- | :--- |
| **Ettus USRP B210** | Benchtop SDR | USB 3.0 (UHD) | n78 / n48 | 20–40 MHz / 2x2 | `TBD` | `TBD` | — | `configs/profiles/usrp_b210.yml` | `PENDING CERTIFICATION` |
| **Ettus USRP N310** | Embedded SDR | Dual 10GbE (UHD/DPDK) | n78 / n48 / n77 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/usrp_n310.yml` | `PENDING CERTIFICATION` |
| **Ettus USRP X410** | High-BW SDR | Dual 100GbE (UHD/DPDK) | n78 / n77 / n79 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/usrp_x410.yml` | `PENDING CERTIFICATION` |
| **Epiq Sidekiq X4 / NV100** | Rugged Tactical SDR | PCIe / 10GbE | n78 / n48 / Tactical | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/sidekiq_x4.yml` | `PENDING CERTIFICATION` |
| **Benetel RAN550 / RAN650** | Indoor/Outdoor O-RU | O-RAN Split 7.2x (10/25GbE) | n78 / n48 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/benetel_ran650.yml` | `PENDING CERTIFICATION` |
| **Foxconn RPQN-7801E** | Indoor O-RU | O-RAN Split 7.2x (10GbE) | n78 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/foxconn_rpqn7801.yml` | `PENDING CERTIFICATION` |
| **Lite-On FlexFi O-RU** | Indoor/Enterprise O-RU | O-RAN Split 7.2x (10/25GbE) | n78 / n48 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/liteon_flexfi.yml` | `PENDING CERTIFICATION` |
| **Pegatron / Airspan Outdoor O-RU** | High-Power Outdoor O-RU | O-RAN Split 7.2x (25GbE) | n78 / n77 / n48 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/outdoor_oru.yml` | `PENDING CERTIFICATION` |
| **Partner Tactical Defense RU** | MIL-STD Rugged O-RU | Split 7.2x + CSAC + PA | n78 / n48 / n77 | 100 MHz / 4x4 | `TBD` | `TBD` | — | `configs/profiles/tactical_ru.yml` | `PENDING CERTIFICATION` |

---

## 4. Machine-Readable Scorecard Schema (`scorecard.json`)

Every `ocudu-verify` run emits a schema-validated `scorecard.json` that feeds both the static PDF certificate and the public web leaderboard:

```json
{
  "schema_version": "0.1.0",
  "spec_version": "O5G-RFC-v0.1",
  "certification_status": "SELF_TESTED",
  "run_id": "2026-05-15T14-22-00Z_usrp-n310_l1-rf",
  "timestamp_utc": "2026-05-15T14:22:00Z",
  "dut": {
    "vendor": "NI / Ettus Research",
    "model": "USRP N310",
    "hardware_rev": "Rev G",
    "serial_redacted": "31A4***",
    "firmware_or_fpga_hash": "sha256:...",
    "interface": "uhd_dpdk_10gbe",
    "band": "n78",
    "carrier_bw_mhz": 40,
    "mimo_layers": "2x2",
    "rated_tx_power_dbm": 10.0
  },
  "ran_software": {
    "project": "OCUDU",
    "git_commit": "237ef7e363",
    "branch": "feat/unified-all-features",
    "build_type": "RelWithDebInfo",
    "kernel_version": "6.8.0-rt",
    "golden_config_sha256": "sha256:..."
  },
  "scores": {
    "rf_signal_fidelity_25": null,
    "timing_sync_fronthaul_20": null,
    "throughput_interop_15": null,
    "soak_thermal_vswr_15": null,
    "channel_mobility_ota_15": null,
    "automation_tactical_10": null,
    "total_100": null,
    "tier_rating": "PENDING"
  },
  "hard_disqualifiers": [],
  "badges_earned": [],
  "key_metrics": {
    "evm_256qam_pct": null,
    "aclr_worst_db": null,
    "refsens_dbm": null,
    "ofh_timing_margin_us": null,
    "uhd_late_underflow_events_24h": null,
    "dl_peak_mbps_pct_of_theory": null,
    "ul_peak_mbps_pct_of_theory": null,
    "soak_24h_drops": null,
    "max_outdoor_range_m": null,
    "mobility_80kmh_vonr_mos": null
  },
  "evidence_bundle": {
    "archive_sha256": "sha256:...",
    "lab_signer_key_id": "pending-lab-key",
    "signature_ed25519": null
  }
}
```

---

## 5. Vendor Submission & Re-Certification Rules

1. **Reproducibility Mandate:** To be listed on the public leaderboard, the vendor or test lab must publish the exact **Golden OCUDU YAML Config** (with sanitized site keys) and any required O-RU M-Plane XML/YANG bootstrap profile so any OCUDU user can reproduce the score on their own hardware.
2. **Continuous Regression Tracking:** Whenever OCUDU cuts a major release, the Reference Lab re-runs `L1-RF` + `L2-CH` regression checks against certified hardware and tags the leaderboard entry with the latest verified OCUDU SHA.
3. **Dispute & Retest Window:** If an OEM updates FPGA/firmware or fixes an M-Plane/timing defect, they may submit a re-test request; previous historical runs remain archived under their firmware hash for full supply-chain auditability.
