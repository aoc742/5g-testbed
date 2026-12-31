# `ocudu-verify` MVP Engineering Architecture

> **Core Innovation:** Write a test case **once** in declarative YAML and run it identically across **Stage A (ZMQ Virtual RF CI)**, **Stage B (Benchtop Conductive/HIL Rig A)**, and **Stage C (Outdoor OTA Drive-Test Rig B)**—with built-in **Feature-OFF vs. Feature-ON A/B benchmarking** across all 38 OCUDU/5g-testbed YAML feature toggles and millisecond-aligned gNB + UE telemetry correlation.

![Reference Benchtop HIL Rig and Synchronized Outdoor Drive-Test Architecture](images/hil_fig_02_rig_and_probe_arch.png)

---

## 1. System Architecture Overview

`ocudu-verify` is an open-core Python + Go/C++ test orchestration and telemetry correlation framework structured into **five clean, decoupled layers**:

```text
ocudu-verify/
├── cli/                     # `ocudu-verify run|correlate|score|compare|bundle|sign`
├── engine/
│   ├── manifest_loader.py   # Validates O5G-RFC YAML manifests & expands A/B toggle matrices
│   ├── stage_adapters/      # Uniform Driver Interface: ZMQAdapter | HILAdapter | OTAAdapter
│   ├── feature_toggles.py   # Patches OCUDU + 5g-testbed YAML toggles cleanly for A/B runs
│   └── assertion_eval.py    # Evaluates normative O5G-RFC thresholds & computes 100-pt score
├── drivers/                 # Modular Hardware Instrument Drivers (SCPI / USB / SSH / NETCONF)
│   ├── attenuator_mc.py     # Mini-Circuits RCDAT programmable attenuators (USB/HTTP)
│   ├── vna_vsa_sh.py        # Signal Hound BB60D / SM200C SCPI EVM, ACLR, Mask capture
│   ├── sdr_impairment.py    # USRP/GNU Radio TDL-A/B/C fading, Doppler & narrowband jammer
│   ├── ue_controller.py     # ADB (Pixel/Samsung), AT/MBIM (Quectel RM520N), Duranta UE CLI
│   ├── oru_mplane.py        # O-RAN WG4 NETCONF/YANG Call-Home & carrier lifecycle driver
│   └── power_switch.py      # Smart PDU / IP relay for automated cold-boot & attrition kills
├── probes/
│   ├── ran_probe/           # PTP/GPS-synced OCUDU + PA/VSWR + OFH/UHD telemetry collector
│   └── ue_probe/            # 10 Hz RTK-GPS + modem DIAG/AT + iperf3/ping/VoNR MOS rover agent
└── correlator/
    ├── time_align.py        # UTC/PTP 10 ms inner/asof join -> telemetry_aligned.parquet
    ├── drop_classifier.py   # Deterministic Root-Cause Drop Classifier (RF vs PA vs OFH vs EW)
    ├── sim_to_real.py       # Cross-stage ZMQ vs. HIL vs. OTA regression delta analyzer
    └── exporters.py         # GeoJSON heatmap, TAK CoT / NTPF track, PDF report, Ed25519 sign
```

---

## 2. Unified YAML Test Manifest + Feature-Flag A/B Mode

A key differentiator of our `5g-testbed` + `OCUDU` stack is that **all 38 Defense & Mobile features are 100% YAML-toggleable** (see [`../mobile-ops/YAML_FEATURE_TOGGLES.md`](../mobile-ops/YAML_FEATURE_TOGGLES.md)). `ocudu-verify` exploits this directly via an `ab_matrix` block: it runs the exact same RF/mobility scenario twice—first with target features **OFF** (stock baseline), then **ON**—and quantifies the exact real-world dB/Mbps/uptime gain.

### Example Manifest (`tests/l2_ch/rfc_l2_005_prb_blanking_ab.yml`)

```yaml
id: RFC-L2-005
title: Narrowband Jammer Survival & Adaptive PRB Blanking (A/B)
spec_version: O5G-RFC-v0.1
supported_stages: [zmq, hil, ota]
dut_requirements:
  band: n78
  min_bw_mhz: 20
  min_ues: 2

# Automated A/B benchmark leveraging OCUDU YAML feature toggles
ab_matrix:
  - label: baseline_off
    ocudu_yaml_overrides:
      du.defense.prb_blanking.enabled: false
      du.defense.ew_jammer_detect.enabled: false
  - label: protected_on
    ocudu_yaml_overrides:
      du.defense.prb_blanking.enabled: true
      du.defense.ew_jammer_detect.enabled: true
      du.defense.prb_blanking.sinr_drop_threshold_db: 8.0

scenario:
  duration_s: 120
  traffic:
    - ue: ue1
      type: iperf3_udp_dl
      target_mbps: 40
    - ue: ue2
      type: vonr_rtp
      codec: evs_wb
  timeline:
    - t_s: 0
      action: attenuator.set_db
      params: { ch1: 55, ch2: 60 }
    - t_s: 30
      action: jammer.start
      params:
        waveform: narrowband_awgn
        center_offset_mhz: +4.0
        bandwidth_mhz: 4.0
        power_dbm: -48.0
    - t_s: 90
      action: jammer.stop

assertions:
  protected_on:
    - metric: ew.jammer_detect_latency_ms
      op: "<="
      value: 500
    - metric: dl.throughput_ratio_during_jam
      op: ">="
      value: 0.60
    - metric: vonr.call_dropped
      op: "=="
      value: false
  ab_delta:
    - metric: dl.throughput_mbps_during_jam
      compare: "protected_on - baseline_off"
      op: ">="
      value: 15.0
```

### Stage Adapter Parity (`ZMQ` vs. `HIL` vs. `OTA`)

| Timeline Action | `ZMQAdapter` (Stage A) | `HILAdapter` (Stage B) | `OTAAdapter` (Stage C) |
| :--- | :--- | :--- | :--- |
| `attenuator.set_db` | Updates `zmq-rf-broker` pathloss | Drives Mini-Circuits RCDAT over USB | Logged as outdoor range waypoint (`ue-probe` geofence trigger) |
| `jammer.start` | Injects synthetic ZMQ AWGN PRB noise | Enables secondary USRP jammer TX into RF combiner | Prompts range safety officer + triggers authorized EW emitter |
| `ue.attach` | Starts `duranta-ue` container | Toggles Airplane Mode via ADB / Quectel `AT+CFUN=1` | Triggers `ue-probe` modem attach inside vehicle rover |
| `power.kill_node` | `docker kill` on target container | Opens smart PDU relay port | Prompts/triggers vehicle breaker / BMC IPMI power-off |

---

## 3. Millisecond-Aligned Ground-Truth Telemetry (`ran-probe` + `ue-probe`)

Outdoor 5G debugging fails when engineers inspect unaligned text logs from two different machines. `ocudu-verify` solves this with two lightweight, time-synchronized probes that stream structured telemetry to a **10 ms time-binned Parquet correlator**:

### 3.1 `ran-probe` (Runs on gNB / DU / O-RU Host)
- **Clock Discipline:** Locked to local PTP Grandmaster (`ptp4l`/`phc2sys`) or GNSS/CSAC 1PPS (`chronyc` offset logged in every record; warning raised if clock offset `> 1.0 ms`).
- **Telemetry Sources:**
  - **OCUDU Real-Time Metrics JSON/UDP Stream:** Per-slot / 10 ms aggregated CQI, DL/UL MCS, DL/UL BLER, PRB utilization, UL PUSCH SINR, Timing Advance (TA), PHR, active UE count, HARQ retx count, and `du.defense.*` / `du.pnt.*` state flags.
  - **Transport & Radio Health:** DPDK / O-RAN Split 7.2x OFH `late_tx`, `early_tx`, `rx_window_miss` counters OR UHD `L`/`U`/`O` counters.
  - **Hardware & RF Front-End:** O-RU M-Plane NETCONF or PA serial telemetry (PA forward/reverse power, computed VSWR, heatsink temp, fan RPM, supply voltage).

### 3.2 `ue-probe` (Runs on Rover Raspberry Pi / Rugged Laptop / Android Companion)
- **Positioning & Clock:** **10 Hz Dual-Band RTK-GPS** (u-blox ZED-F9P or equivalent) providing centimeter-grade `lat`, `lon`, `alt_m`, `speed_mps`, `heading_deg`, GPS fix quality, and UTC PPS timestamp.
- **Modem RF Ground Truth:** Polls Quectel `AT+QENG="servingcell"` / QMI / Android `TelephonyManager` / Qualcomm DIAG at 5–10 Hz for `PCI`, `NR-ARFCN`, `RSRP`, `RSRQ`, `SINR`, `TX_Power`, `RRC_State`, `5QI`, and active cell handovers.
- **Application QoE:** Embedded `iperf3` JSON stream (100 ms intervals), `fping` ICMP RTT/jitter/loss, VoNR RTP RTCP-XR packet loss/jitter/MOS estimator, and TAK CoT round-trip delivery latency.

---

## 4. Time-Aligned Correlator & Deterministic Root-Cause Drop Classifier

After a benchtop or outdoor run finishes (or live in streaming mode), `ocudu-verify correlate` performs a deterministic UTC/PTP join across `ran-probe`, `ue-probe`, and VSA/instrument logs into a single **`telemetry_aligned.parquet`** dataset (`10 ms` bin resolution).

### Automated Root-Cause Drop Classifier
Whenever BLER spikes `> 10%`, throughput drops `> 40%`, or an RLF/call drop occurs at timestamp $t_0$, the classifier inspects the `[-2.0 s, +1.0 s]` window around $t_0$ and assigns an evidence-backed root cause:

| Classified Root Cause | Deterministic Telemetry Signature (in `telemetry_aligned.parquet`) |
| :--- | :--- |
| **`RF_PATHLOSS_CELL_EDGE`** | `ue.rsrp < -118 dBm` AND `ue.sinr < -2 dB` while `ran.ofh_late == 0` and `ran.pa_temp < limit`. |
| **`OBSTRUCTION_SHADOW_FADE`** | Sudden `> 15 dB` RSRP drop over `< 300 ms` correlated with non-LOS terrain/building vector on RTK-GPS track. |
| **`FRONTHAUL_OR_SDR_TIMING`** | `ran.ofh_late_tx > 0` or `ran.uhd_L_U_O > 0` within `±100 ms` of BLER spike while `ue.rsrp > -95 dBm`. |
| **`PA_THERMAL_OR_VSWR_DERATE`** | `ran.pa_vswr > 2.0` or `ran.pa_temp > thresh` accompanied by `> 3 dB` drop in `ran.tx_fwd_pwr` / `ue.rsrp`. |
| **`DOPPLER_MOBILITY_LAG`** | `ue.speed_mps > 18.0` (`65+ km/h`) AND `ran.ul_cfo_hz` spike + HARQ retx surge despite `ue.rsrp > -100 dBm`. |
| **`EXTERNAL_INTERFERENCE_OR_JAMMER`** | `ue.rsrp` unchanged (`> -95 dBm`) while `ran.ul_rssi` or `ue.sinr` degrades sharply (`> 8 dB` drop) on specific PRBs. |
| **`RAN_SOFTWARE_OR_UE_MODEM_BUG`** | Healthy RF (`ue.rsrp > -90 dBm`, `sinr > 15 dB`), zero OFH/UHD drops, normal PA temp, yet RRC Release / RLF / gNB assert occurred → **auto-flags GitHub/GitLab issue bundle with PCAP slice!** |

### Native Integration with `5g-testbed` Ecosystem
- **TAK Server & NTPF 3D Replay:** `exporters.py` converts `telemetry_aligned.parquet` into TAK Cursor-on-Target (`.cot`) tracks and GeoJSON heatmaps consumable directly by our existing `services/ntpf/` and `services/tak-server/` containers.
- **Prometheus / Grafana / Loki:** `ran-probe` exposes `/metrics` in Prometheus format so Rig A & Rig B telemetry appears natively on the Deployable OAM dashboards defined in [`../oam/DEPLOYABLE_OAM_AND_SCALING_GUIDE.md`](../oam/DEPLOYABLE_OAM_AND_SCALING_GUIDE.md).
- **CI/CD Sim-to-Real Gate:** `ocudu-verify compare --baseline zmq_run.json --candidate hil_run.json` exits non-zero in GitHub Actions / GitLab CI if hardware throughput, latency, or BLER regresses beyond configured tolerances.

---

## 5. Minimal CLI Developer Experience

```bash
# 1. Run Level 1 Conductive Qualification on an Ettus USRP N310 (Benchtop Rig A)
ocudu-verify run --suite o5g-rfc-l1 --stage hil --dut configs/duts/usrp_n310.yml --out runs/n310_l1

# 2. Run Feature-OFF vs. Feature-ON A/B Anti-Jamming Benchmark (Benchtop Rig A)
ocudu-verify run --manifest tests/l2_ch/rfc_l2_005_prb_blanking_ab.yml --stage hil --out runs/n310_aj_ab

# 3. Correlate Outdoor Drive-Test (Rig B) & Generate GeoJSON + TAK CoT + Signed Scorecard
ocudu-verify correlate --ran runs/ota_day1/ran_probe.jsonl --ue runs/ota_day1/ue_probe.jsonl --out runs/ota_day1
ocudu-verify bundle --run runs/ota_day1 --redact def-sec-002 --sign-key /etc/o5g/lab_ed25519.key
```
