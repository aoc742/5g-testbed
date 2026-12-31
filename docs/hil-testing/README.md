# OCUDU Hardware-in-the-Loop (HIL), Radio Certification & Outdoor OTA Verification Suite (`O5G-RFC`)

> **Mission:** Close the #1 credibility gap in the open-source 5G ecosystem—moving OCUDU from *"works on ZMQ or a single lab bench"* to **objectively certified, reproducible, field-verified 5G NR performance across SDRs, commercial Split 7.2x O-RUs, and real outdoor RF environments.**

![O5G-RFC v0.1 4-Level Qualification Pyramid and Unified Sim-to-Field Pipeline](images/hil_fig_01_pyramid_sim_to_field.png)

---

## 1. Why the Open 5G Ecosystem Needs This Now

Today, the open-source 5G community (OCUDU, srsRAN, OAI) faces two structural bottlenecks that block enterprise and defense adoption:

1. **No Standardized Radio / SDR / O-RU Compatibility Proof:** Integrating an Ettus USRP, Epiq Sidekiq, LimeSDR, or commercial O-RAN Split 7.2x O-RU (Foxconn, Benetel, Lite-On, Pegatron, Airspan, tactical defense RUs) with OCUDU relies on tribal knowledge, anecdotal forum posts, and unverified timing-window tweaks. There is no neutral, reproducible benchmark answering: *"Does this RU sustain 100 MHz 4x4 MIMO with zero OFH late-TX drops over 24 hours, and what is its EVM, ACLR, and thermal derating under load?"*
2. **The Sim-to-Field Chasm:** Features that pass ZeroMQ virtual RF CI (`make e2e-baseline`, `make e2e-ims`) regularly degrade outdoors due to multipath fading, 60 dB near-far power imbalance, 80+ km/h Doppler shifts, PA thermal/VSWR drift, GNSS/PTP holdover skew, and adjacent-channel interference. Without millisecond-synchronized gNB + UE field telemetry, teams spend weeks guessing whether a call drop came from path loss, OFH timing, CQI feedback lag, or UE modem firmware.

This `docs/hil-testing/` suite defines the **Open 5G Radio & Field Conformance (`O5G-RFC v0.1`)** standard, the **OCUDU Radio Compatibility Scorecard**, the **`ocudu-verify` unified ZMQ → HIL → OTA harness**, reproducible **Reference Test Rig BOMs**, and a **90-day open-core commercialization roadmap** designed to establish industry leadership as the **"UL / Wi-Fi Alliance" for open 5G RAN hardware and outdoor field verification**.

---

## 2. Document Index

| # | Document | Audience | Summary |
| :-: | :--- | :--- | :--- |
| **1** | **[O5G_RFC_SPECIFICATION_v0.1.md](O5G_RFC_SPECIFICATION_v0.1.md)** | RAN Systems Engineers, Standards Bodies, Certification Labs, DoD T&E | Complete normative specification across **4 Progressive Qualification Levels** (`L1-RF`, `L2-CH`, `L3-OTA`, `L4-TAC`), 29 formal test cases (`RFC-L1-001` through `RFC-L4-005`), 3GPP TS 38.104/38.141 & O-RAN WG4 pass/fail limits, and cryptographically signed Evidence Bundle schema. |
| **2** | **[RADIO_SCORECARD_TEMPLATE.md](RADIO_SCORECARD_TEMPLATE.md)** | RU/SDR OEMs, Integrators, Procurement Officers | Objective **100-point weighted Radio Compatibility Rubric**, public OCUDU Radio/SDR/O-RU Leaderboard template (`PENDING CERTIFICATION`), Feature Qualification Badges (`[O5G-L1..L4]`), and machine-readable JSON Scorecard schema. |
| **3** | **[OCUDU_VERIFY_MVP_ARCHITECTURE.md](OCUDU_VERIFY_MVP_ARCHITECTURE.md)** | Software & Test Automation Engineers | Technical architecture for `ocudu-verify` (single YAML manifest executing across ZMQ, Cabled HIL, and Outdoor OTA), **Feature-OFF vs. Feature-ON A/B benchmarking** across all 38 YAML defense/mobile feature toggles, `ran-probe` + `ue-probe` (10 Hz RTK-GPS), millisecond `.parquet`/GeoJSON/TAK CoT correlator, and hardware instrument drivers. |
| **4** | **[REFERENCE_TEST_RIG_BOM.md](REFERENCE_TEST_RIG_BOM.md)** | Lab Builders, Field Test Teams, RF Engineers | Open, reproducible Bills of Materials for **Rig A (Benchtop Conductive/HIL Rig, $18k–$42k)** and **Rig B (Outdoor Mobile Drive-Test Rover Kit, $12k–$28k)**, mandatory RF attenuation & hardware-protection link budgets, calibration procedures, and FCC Part 5 / NTIA STA outdoor spectrum licensing checklists. |
| **5** | **[STRATEGY_AND_90_DAY_ROADMAP.md](STRATEGY_AND_90_DAY_ROADMAP.md)** | Founders, Product Leaders, BD / Capture Teams | Open-core community adoption strategy, **"OCUDU Field-Verified™"** OEM certification program, 4 commercial monetization engines (Certification, Licensed Packs, Turnkey Pelican-Case Rigs, Managed Field Trials), and a concrete week-by-week 90-day execution roadmap. |

### Diagrams (`docs/hil-testing/images/`)

- `hil_fig_01_pyramid_sim_to_field.png` — 4-Level `O5G-RFC` Qualification Pyramid + Unified `ocudu-verify` Sim→HIL→OTA Pipeline.
- `hil_fig_02_rig_and_probe_arch.png` — Reference Benchtop HIL Rig A (`$18k–$42k`) and Synchronized Outdoor Drive-Test Rig B (`ran-probe` + `ue-probe` + Correlator Engine).

---

## 3. Existing `5g-testbed` Foundation We Build On Immediately

Rather than starting from scratch, this initiative leverages production-verified infrastructure already built inside `5g-testbed` and `OCUDU` (`feat/unified-all-features`):

| Existing Capability in Workspace | Path | Direct Role in `ocudu-verify` & `O5G-RFC` |
| :--- | :--- | :--- |
| **38 100%-YAML Feature Toggles** (`23 DEF-*` + `15 MOB-*`) | [`../mobile-ops/YAML_FEATURE_TOGGLES.md`](../mobile-ops/YAML_FEATURE_TOGGLES.md) | Powers automated **Feature-OFF vs. Feature-ON A/B field deltas** in `ocudu-verify` without recompiling binaries. |
| **Automated E2E & VoNR/IMS Runners** | `scripts/run_e2e_baseline.py`, `scripts/run_e2e_ims.py` | Stage A (`ZMQ`) baseline execution engine and assertion patterns. |
| **Traceability Verification Harnesses** | `scripts/verify_defense_traceability.py`, `scripts/verify_mobile_ops_traceability.py` | Machine-readable JSON/Markdown evidence report generation linking requirement IDs to pass/fail proofs. |
| **3-PC USRP B210 OTA Harness** | `ota-b210-3pc/` | Starting point for SDR hardware-backed L1/L3 OTA test profiles and multi-node IAB field runs. |
| **NTPF & TAK Server / TAKX** | `services/ntpf/`, `services/tak-server/`, `services/tak-bridge/` | Geospatial 3D RF topology replay and TAK Cursor-on-Target (CoT) field drive-test visualization. |
| **Deployable OAM & Multi-Network Stack** | [`../oam/DEPLOYABLE_OAM_AND_SCALING_GUIDE.md`](../oam/DEPLOYABLE_OAM_AND_SCALING_GUIDE.md) | Prometheus/Grafana/Loki telemetry ingestion, PTP/GPS monitoring, and multi-site federation for L4 tests. |
| **Defense & Mobile Feature Guides** | `docs/defense/01..06_*.md`, `docs/mobile-ops/01..05_*.md` | Source requirements (`DEF-*`, `MOB-*`) mapped into `L2-CH` and `L4-TAC` conformance assertions. |

---

## 4. Quick Positioning Pitch (For OCUDU Community, OEMs & Customers)

> **"If it hasn't passed `O5G-RFC`, it's a lab demo—not a deployable 5G radio."**
>
> - **For OCUDU / Open-Source Maintainers:** Free, Apache-2.0 `O5G-RFC` spec and `ocudu-verify` core harness that catch real-hardware regressions before release.
> - **For SDR & O-RU Vendors:** Independent, vendor-neutral **"OCUDU Field-Verified™"** certification badge, reproducible public scorecard, and golden OCUDU config profiles that shorten customer integration cycles from months to days.
> - **For Defense & Enterprise Buyers:** Cryptographically signed, millisecond-correlated RF + protocol + GPS evidence bundles proving exactly how far, how fast, and under what EW/thermal/mobility stress a 5G bubble performs before field deployment.
