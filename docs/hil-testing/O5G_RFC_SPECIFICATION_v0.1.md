# Open 5G Radio & Field Conformance Specification (`O5G-RFC v0.1`)

| Field | Value |
| :--- | :--- |
| **Document ID** | `O5G-RFC-SPEC-0.1` |
| **Status** | Draft for Community & OEM Review (Apache-2.0 Open Specification) |
| **Scope** | OCUDU RAN (`ocucp`/`ocuup`/`odu`/`gnb`) + SDRs + O-RAN Split 7.2x O-RUs + COTS/Tactical 5G UEs |
| **Normative References** | 3GPP TS 38.104 (BS Radio TX/RX), 3GPP TS 38.141-1/-2 (BS Conformance), 3GPP TS 38.211–38.214 (NR PHY), O-RAN.WG4.CUS.0 (Split 7.2x), O-RAN.WG4.MP.0 (M-Plane), ITU-T G.8275.1/G.8273.2 (PTP Timing), `docs/defense/*`, `docs/mobile-ops/*` |

---

## 1. Purpose & Design Philosophy

The **Open 5G Radio & Field Conformance (`O5G-RFC`)** specification defines an objective, reproducible, vendor-neutral qualification framework for validating **5G Standalone (SA) RAN software (OCUDU) paired with real radio hardware** from benchtop conductive verification through contested outdoor over-the-air (OTA) missions.

`O5G-RFC` enforces four core engineering principles:

1. **Progressive Qualification Pyramid:** A radio or RAN release must pass lower tiers (`L1-RF` → `L2-CH` → `L3-OTA` → `L4-TAC`) before claiming higher-tier compliance. Skipping conductive RF verification (`L1`) and going straight to outdoor drive tests masks deterministic hardware/timing bugs behind environmental noise.
2. **Sim-to-Field Assertion Parity:** Every test case is authored in a single `ocudu-verify` YAML manifest whose pass/fail KPI assertions execute unchanged across `ZMQ` (CI), `HIL` (conductive/emulated), and `OTA` (outdoor range), automatically computing **Sim-to-Real regression deltas**.
3. **Zero Unverified Claims:** Every PASS/FAIL verdict is backed by an immutable, SHA-256 hashed **Evidence Bundle** (`.parquet` 10 ms time-aligned telemetry, PCAPs, VSA IQ/spectrum captures, `ocudu-verify` JSON verdict, and Ed25519 signature).
4. **Honest Classification & Reproducibility:** Every test records exact DUT hardware revision, firmware/FPGA bitstream hash, OCUDU Git SHA, Linux kernel/PREEMPT_RT version, NIC/DPDK driver, ambient temperature, and antenna/attenuator calibration offsets.

---

## 2. Qualification Tier Overview

| Tier | Badge ID | Environment | Primary Purpose | Minimum Hardware Required |
| :--- | :--- | :--- | :--- | :--- |
| **Level 1** | `O5G-L1-RF` | Benchtop Conductive (Cabled + Shielded UE Box) | Prove radio RF quality, timing stability, split 7.2x / UHD transport integrity, and 24-hour thermal/soak reliability. | Rig A (Base: Attenuators, Shielded UE Box, USB VSA, PTP/GPSDO) |
| **Level 2** | `O5G-L2-CH` | Benchtop HIL Channel & Threat Emulation | Prove deterministic RAN behavior under controlled multipath, Doppler, near-far power imbalance, RF jamming, and GNSS/PTP loss. | Rig A (Full: + Programmable Attenuators, SDR Fading/Jammer Injector) |
| **Level 3** | `O5G-L3-OTA` | Controlled Outdoor Test Range (Licensed/STA) | Prove real-world propagation, 80 km/h vehicular mobility, cell-edge link budget, handover/IAB relay, VoNR MOS, and outdoor thermal/VSWR resilience. | Rig B (Outdoor gNB Mast/Vehicle + Rover Kit with 10 Hz RTK-GPS) |
| **Level 4** | `O5G-L4-TAC` | Contested / Tactical Mission Field Exercise | Prove defense & mobile-ops survivability: `<60 s` soldier `.mdl` deployment, `<3 s` convoy attrition failover, PACE transport switching, live EW anti-jam/EMCON, and DDIL operation. | Multi-Node Rig B + Tactical Core/IAB/PACE + EW Emulator |

---

## 3. Normative Test Cases

### 3.1 Level 1 (`L1-RF`): Benchtop Conductive & Transport Qualification

All `L1-RF` tests run over calibrated low-loss coaxial cabling with **mandatory >= 30 dB fixed inline attenuation** between DUT TX and any UE or VSA input to prevent permanent LNA damage.

| Test ID | Test Name | Procedure | Pass/Fail Threshold (Normative) | Reference Standard |
| :--- | :--- | :--- | :--- | :--- |
| **RFC-L1-001** | **TX Output Power Accuracy & Flatness** | Sweep OCUDU TX gain / O-RU M-Plane `tx-array-carrier` across low, mid, and high target powers on n78/n48/n77; measure channel power on calibrated VSA. | Output power within `±2.0 dB` of nominal (`±2.5 dB` extreme temp); in-band flatness `<= 2.0 dB` p-p. | 3GPP TS 38.104 §6.2 |
| **RFC-L1-002** | **Modulation Quality (EVM) & Frequency Error** | Transmit 3GPP NR-FR1-TM3.1 (64QAM) and TM3.1a (256QAM) across full carrier BW (20/40/100 MHz); capture 20 frames on VSA. | RMS EVM `<= 8.0%` (64QAM), `<= 3.5%` (256QAM); carrier frequency error `<= ±0.05 ppm` (wide-area) / `<= ±0.1 ppm` (local-area). | 3GPP TS 38.104 §6.5.1–6.5.2 |
| **RFC-L1-003** | **ACLR & Operating Band Unwanted Emissions (OBUE)** | Measure adjacent channel leakage power (`±BW`, `±2*BW`) and spectral emission mask under 100% PRB load. | ACLR `>= 45 dB` (or absolute limit `-13 dBm/MHz` / Category B); zero OBUE mask violations. | 3GPP TS 38.104 §6.6.3–6.6.4 |
| **RFC-L1-004** | **TDD Transmit On/Off Time Mask & TA Calibration** | Verify TDD DL→UL switching transient on VSA zero-span and measure OCUDU `ta_offset` / `rx_to_tx_delay` across 100 random-access (RACH) attaches. | Off-power `<= -85 dBm/MHz`; transient period `<= 10 µs`; PRACH detection `>= 99%` with TA jitter `<= ±1` sample. | 3GPP TS 38.104 §6.4.2 |
| **RFC-L1-005** | **Receiver Reference Sensitivity (REFSENS) & Dynamic Range** | Step programmable attenuator down in 1 dB increments while UE transmits UL QPSK (MCS 4–9); find minimum UL input power for `>= 95%` throughput / `<= 5%` BLER. | Meets 3GPP TS 38.104 §7.2 REFSENS (`<= -101.5 dBm` @ 20 MHz, 30 kHz SCS, scaled by BW) with `<= 2.0 dB` implementation margin; zero ADC clipping up to `-25 dBm` UL input. | 3GPP TS 38.104 §7.2–7.3 |
| **RFC-L1-006** | **Fronthaul / Transport Timing Margin (Split 7.2x / UHD)** | For O-RUs: sweep `T1a_max_cp_dl`, `T1a_max_up`, and `Ta4_max` under 100% DL+UL load. For SDRs: measure UHD/Soapy late/underflow/overflow (`L`/`U`/`O`) counters over 30 min. | Zero late/early eCPRI packets (`0` drops per `10^7` slots) with `>= 50 µs` timing headroom; zero `L`/`U`/`O` events on SDR at target sample rate. | O-RAN.WG4.CUS.0 §4.3 |
| **RFC-L1-007** | **M-Plane NETCONF & Lifecycle Automation (O-RU)** | Execute cold-boot DHCP/Call-Home, YANG `ietf-hardware` inventory query, carrier activation, power change, and graceful deactivation via `ocudu-verify` M-Plane client. | Full boot-to-cell-on-air `< 180 s`; 100% schema validation on mandatory O-RAN WG4 YANG models; clean carrier restart (`10/10` cycles). | O-RAN.WG4.MP.0 |
| **RFC-L1-008** | **Peak Multi-UE Throughput & Latency Parity** | Run 1 UE and 4 simultaneous COTS UEs (DL + UL iperf3 UDP/TCP + ICMP RTT) at nominal SNR (`>= 28 dB`) for 10 minutes. | Achieves `>= 90%` of theoretical TDD slot-budget throughput for configured BW/MIMO; UL+DL BLER `< 1%`; median ping RTT `< 15 ms` (30 kHz SCS). | 3GPP TS 38.306 |
| **RFC-L1-009** | **Multi-Vendor COTS UE Interoperability Matrix** | Run attach, PDU session (`internet` + `ims`), RRC Idle→Inactive→Connected transitions, and VoNR call across >= 3 distinct modem chipsets (e.g., Qualcomm X65/X70, MediaTek/Exynos, Duranta UE). | `100%` registration success (`10/10` per UE); zero unexpected RRC Release / RLF; VoNR SIP setup `< 2.5 s`, RTP MOS `>= 3.8`. | 3GPP TS 24.501 / 38.331 |
| **RFC-L1-010** | **24-Hour Continuous Soak & Thermal Drift** | Run mixed multi-UE DL/UL traffic (70% load) + periodic UE detach/re-attach (every 15 min) continuously for 24 hours while logging PA temp, CPU load, memory RSS, and OFH/UHD drops. | Zero process crashes or watchdog resets; memory growth `< 2%` over 24 h; EVM drift `<= 1.0%`; throughput degradation `< 5%`; zero unrecovered cell outages. | `O5G-RFC` Reliability |

---

### 3.2 Level 2 (`L2-CH`): Benchtop HIL Channel & Threat Emulation

All `L2-CH` tests inject deterministic RF channel impairments and adversarial threats between the DUT and shielded UEs using Rig A's programmable attenuators and SDR channel/jammer emulator.

| Test ID | Test Name | Procedure | Pass/Fail Threshold (Normative) | Mapped Requirements |
| :--- | :--- | :--- | :--- | :--- |
| **RFC-L2-001** | **3GPP TDL-A / TDL-B / TDL-C Multipath Fading** | Apply 3GPP TR 38.901 TDL-A (30 ns), TDL-B (100 ns), and TDL-C (300 ns) delay profiles at 5 Hz, 70 Hz, and 300 Hz Doppler while running adaptive MCS traffic. | AMC converges cleanly without oscillation; post-HARQ residual BLER `< 1%` (initial BLER `8–12%`); zero RLF over 15 min per profile. | 3GPP TS 38.141-1 §8.2 |
| **RFC-L2-002** | **60 dB Dynamic Near-Far Multi-UE Stress** | Place UE-1 at `-55 dBm` (cell center) and step UE-2 down to `-115 dBm` (cell edge) simultaneously on adjacent PRBs to stress UL closed-loop power control and ADC dynamic range. | UE-2 maintains connected session without UL desensitization from UE-1; UE-1 throughput drop `< 10%`; TPC loop keeps UL RSSI within `±3 dB` of target. | 3GPP TS 38.213 §7.1 |
| **RFC-L2-003** | **High-Speed Doppler & CFO Tracking** | Inject frequency offsets corresponding to `30`, `80`, and `120 km/h` at 3.5 GHz (`±100 Hz` to `±400 Hz` Doppler) with rapid sign reversals. | Link stays locked at `>= 80 km/h` with `< 20%` throughput degradation vs. static TDL-B; zero PRACH/PUCCH loss. | 3GPP TS 38.104 §8.2 |
| **RFC-L2-004** | **GNSS / PTP Grandmaster Loss & Holdover (CSAC/OCXO)** | Disconnect GNSS antenna and/or PTP Grandmaster while cell carries active multi-UE + VoNR traffic; measure timing drift and TDD frame phase over 1–4 hours (or accelerated drift injection). | OCUDU `du.pnt` detects holdover within `< 2 s`; active UEs remain connected with zero VoNR drop during `< ±1.5 µs` holdover window; safe TX mute triggers cleanly upon breaching holdover ceiling. | `DEF-PNT-001`, `DEF-PNT-002`, ITU-T G.8273.2 |
| **RFC-L2-005** | **Narrowband Barrage Jammer & Adaptive PRB Blanking (A/B)** | Inject `-60 dBm` to `-40 dBm` swept/fixed narrowband CW/AWGN jammer covering 20% of carrier PRBs. Run twice: **Baseline (`defense.prb_blanking.enabled: false`)** vs. **Protected (`true`)**. | Protected mode detects jammed PRBs `< 500 ms`, blanks affected PRBs, and maintains `>= 60%` of unjammed throughput (vs. baseline collapse); logs `DEF-EW` telemetry event. | `DEF-EW-001`, `DEF-EW-003`, `dapp-prb-blanking` |
| **RFC-L2-006** | **EMCON Silence & LPI Power-Step Enforcement** | Trigger EMCON Level 1 (LPI reduced power/SSB period) and EMCON Level 3 (RF silence) via C2 API while monitoring DUT TX port on VSA. | VSA confirms RF TX attenuation to noise floor (`<= -85 dBm/MHz`) within `< 100 ms` of EMCON-3 command; zero spurious SSB/SRS leakage during silence; clean link restoration `< 5 s` on resume. | `DEF-EW-002`, `DEF-LPI-001` |
| **RFC-L2-007** | **Fronthaul / Backhaul Jitter & DDIL Disruption** | Inject `50–300 ms` latency, `2–5%` packet loss, and a `60 s` complete N2/N3 outage on backhaul via Linux `tc netem` while UE-to-UE local traffic or local breakout runs. | OCUDU DDIL / survival mode keeps local cell alive without crash; automatic NGAP/E1AP/GTP-U re-establishment `< 15 s` after backhaul restoration; zero leaked zombie UE contexts. | `DEF-DDIL-001`, `DEF-DDIL-002` |
| **RFC-L2-008** | **Emergency Zeroize & Revocation Under Active RF Load** | While 4 UEs pass encrypted traffic, issue signed `DEF-SEC` emergency zeroize / UE revocation command. | Revoked UE disconnected `< 500 ms`; emergency zeroize purges keys/state and halts RF TX `< 2 s`; verified via VSA + post-zeroize memory/disk audit. | `DEF-SEC-001`, `DEF-SEC-003` |

---

### 3.3 Level 3 (`L3-OTA`): Controlled Outdoor Test Range Qualification

All `L3-OTA` tests execute outdoors under valid spectrum authorization (FCC Part 5 Experimental / STA, CBRS GAA/PAL, NTIA federal assignment, or international equivalent) using **Rig B** (`ran-probe` + `ue-probe` with 10 Hz RTK-GPS).

| Test ID | Test Name | Procedure | Pass/Fail Threshold (Normative) | Ground-Truth Artifacts |
| :--- | :--- | :--- | :--- | :--- |
| **RFC-L3-001** | **Radial Coverage & Cell-Edge Link Budget** | Drive rover radially outward from gNB along LOS and NLOS corridors from 50 m to RLF cell-edge and back (`>= 2` passes), logging 10 Hz RTK-GPS, RSRP/RSRQ/SINR, UL/DL throughput, and gNB slot KPIs. | Measured pathloss matches link-budget model within `±6 dB` RMSE; clean graceful RLF below `-120 dBm` RSRP and deterministic automatic re-attach upon re-entering coverage (`< 10 s`). | GeoJSON SINR heatmap + Range vs. Throughput curve |
| **RFC-L3-002** | **Vehicular Mobility Drive-Test (30 / 60 / 80 km/h)** | Execute 3 closed-loop vehicular runs at 30, 60, and 80 km/h carrying simultaneous UDP/TCP data + active VoNR call. | Zero call drops at 30 & 60 km/h; `<= 1` recoverable drop per 10 km at 80 km/h; VoNR RTP MOS `>= 3.5` across `>= 90%` of route. | Correlated `.parquet` + Speed vs. BLER/MOS report |
| **RFC-L3-003** | **Inter-Cell Handover & IAB Multi-Hop Outdoor Relay** | Drive rover between gNB-1 and gNB-2 (or Donor gNB → IAB-Node relay) across overlapping cell edge (`10` bidirectional crossings). | Handover execution success `>= 95%` (`>= 19/20`); user-plane interruption time `< 60 ms` (intra-CU Xn/F1 HO); IAB backhaul stays stable with `< 15%` hop penalty. | F1AP/XnAP PCAP + HO geographic plot |
| **RFC-L3-004** | **Outdoor Multi-UE Congestion & Mission QoS Preemption** | Place 8–16 UEs across near/mid/far outdoor zones saturating cell PRBs, then initiate high-priority MCPTT/VoNR (5QI=1/65) call. | High-priority bearer establishes `< 2 s` and maintains target GBR/MOS `>= 3.7` while best-effort UEs gracefully throttle without disconnects. | Per-5QI throughput + latency CDF |
| **RFC-L3-005** | **Outdoor Thermal, Solar Loading & Antenna VSWR Stress** | Operate outdoor gNB/O-RU at full rated TX power in ambient outdoor conditions for `>= 4` continuous hours (or across peak solar midday), logging enclosure temp, PA temp, and VSWR / return loss. | Zero thermal shutdowns; PA output power drift `<= ±1.5 dB`; VSWR alarm triggers safely if antenna fault injected; zero OFH/UHD timing regressions vs. indoor L1 baseline. | Thermal/VSWR vs. EVM/Throughput time-series |
| **RFC-L3-006** | **Sim-to-Field Parity Audit (ZMQ vs. HIL vs. OTA)** | Automatically compare `RFC-L3-001..004` outdoor KPIs against identical YAML runs from Stage A (`ZMQ`) and Stage B (`HIL`). | Correlator classifies `>= 95%` of all outdoor drop/BLER spikes to root cause (pathloss, blockage, Doppler, interference, thermal, or RAN bug); zero unexplained RAN software crashes. | Automated Sim-to-Real Delta Report |

---

### 3.4 Level 4 (`L4-TAC`): Contested & Mobile Tactical Mission Field Qualification

All `L4-TAC` tests validate end-to-end soldier-operated mobility, PACE redundancy, attrition survival, and live EW resilience (`docs/mobile-ops/*` + `docs/defense/*`) using the **Feature-OFF vs. Feature-ON A/B protocol**.

| Test ID | Test Name | Procedure | Pass/Fail Threshold (Normative) | Mapped Requirements |
| :--- | :--- | :--- | :--- | :--- |
| **RFC-L4-001** | **Non-Engineer Soldier Cold-Start (`.mdl` Deployment)** | Non-engineer operator powers on cold ruggedized node, inserts signed Mission Data Load (`.mdl`), and verifies bubble-up via soldier tablet/LED status without CLI access. | Cold power-on to UE attached & TAK situational awareness live in `< 60 s` (from OS ready) / `< 180 s` (cold hardware boot); zero CLI commands issued. | `MOB-UX-001`, `MOB-UX-002` |
| **RFC-L4-002** | **Convoy Attrition Failover & Mesh Self-Healing** | Operate 3-vehicle mobile 5G mesh (`Leader` + `2 Followers`); hard-power-kill the primary CU/Core leader vehicle mid-mission while vehicles move and carry VoNR/TAK traffic. | Remaining nodes elect new leader and restore mesh/local 5G service within `< 3 s` control failover (`< 10 s` full UE session continuity); DTN queues zero-loss tactical CoT messages across gap. | `MOB-ATT-001`, `MOB-ATT-002`, `MOB-DTN-001` |
| **RFC-L4-003** | **PACE Multi-Transport Backhaul Failover** | Sequentially sever Primary (5G/Fiber) → Alternate (LEO SATCOM) → Contingency (MANET/HF) → Emergency (Local Island/DTN) backhaul links outdoors while monitoring MCPTT/TAK traffic. | Each PACE tier transitions automatically within configured SLA (`< 5 s` P→A, `< 10 s` A→C) with zero gNB crash and automatic failback when primary recovers. | `MOB-PACE-001`, `MOB-PACE-002` |
| **RFC-L4-004** | **Outdoor Live EW Anti-Jam & Dynamic Frequency Hop (A/B)** | On an authorized EW test range, radiate narrowband interference into active n78/n48 band. Compare Feature-OFF baseline vs. Feature-ON (`prb_blanking` + `autonomous_rf_hop` + `beam_nulling`). | Feature-ON sustains C2/TAK + VoNR link through jamming or executes coordinated frequency hop `< 2 s` with UE re-acquisition `< 5 s`; quantifiable A/B SINR/throughput gain logged in Evidence Bundle. | `DEF-EW-001`, `MOB-RF-001`, `MOB-RF-002` |
| **RFC-L4-005** | **Disconnected Multi-Bubble Federation & Re-Sync** | Split two tactical 5G bubbles (disconnect inter-site WAN for 15 min) while both operate independently, then reconnect WAN. | Both bubbles operate with `100%` local autonomy during islanding; upon reconnect, subscriber/HSS/TAK/OAM state reconciles cleanly within `< 30 s` without dropping active UEs. | `MOB-ATT-003`, `OAM-FED-001` |

---

## 4. Standardized Evidence Bundle & Cryptographic Signing Format

Every `ocudu-verify` qualification run outputs an immutable, self-contained directory archive (`<run_id>_o5g_rfc_bundle.tar.zst`) with the following normative layout:

```text
<run_id>_o5g_rfc_bundle/
├── manifest.json              # DUT hardware, FPGA/FW hashes, OCUDU SHA, kernel, ambient env, test YAML SHA
├── verdict.json               # Per-test PASS/FAIL/SKIP verdicts, measured values vs. O5G-RFC thresholds
├── scorecard.json             # Computed 100-point Radio Compatibility Scorecard & earned badges
├── telemetry_aligned.parquet  # 10 ms UTC/PTP-joined ran-probe + ue-probe + PA/VSA ground-truth table
├── geo/
│   ├── coverage_heatmap.geojson
│   └── tak_replay.cot         # Cursor-on-Target replay track for TAK Server / NTPF 3D visualizer
├── rf_captures/
│   ├── evm_tm31a.png          # VSA constellation & EVM summary plot
│   ├── aclr_mask.png          # Spectral emission mask & ACLR plot
│   └── vswr_thermal.png       # 4h/24h thermal & VSWR stability plot
├── pcaps/                     # Optional redacted NGAP/F1AP/E1AP/MAC/OFH PCAPs (DEF-SEC-002 compliant)
├── report.pdf                 # Human-readable Executive & Engineering Conformance Report
├── SHA256SUMS                 # SHA-256 digest of every file in the bundle
└── SHA256SUMS.sig             # Detached Ed25519 signature (lab/auditor signing key)
```

### Redaction & Export Control (`DEF-SEC-002` Compliance)
Before generating shareable community or customer bundles, `ocudu-verify --redact` automatically strips IMSI/SUPI, permanent K/OPc keys, absolute classified GPS coordinates (optional relative-offset transform `(dx_m, dy_m)` for sensitive test ranges), and host IP addresses while preserving full RF/PHY/protocol verifiability.

---

## 5. Governance & Versioning

- **License:** `O5G-RFC` specification documents and JSON schemas are published under **Apache-2.0** so radio OEMs, universities, carriers, and defense labs can adopt and reference test IDs freely.
- **Versioning:** Semantic versioning (`v0.1` community draft → `v1.0` frozen certification baseline). Any threshold tightening increments the minor/major version so historical scorecards remain permanently comparable against their specification tag.
- **Certification Authority:** Anyone may run `ocudu-verify` self-tests (`SELF-TESTED` watermark). Only runs witnessed or reproduced on a calibrated accredited **Rig A / Rig B** and signed by an authorized laboratory key receive the official **"OCUDU Field-Verified™ (`O5G-L1..L4`)"** certification badge.
