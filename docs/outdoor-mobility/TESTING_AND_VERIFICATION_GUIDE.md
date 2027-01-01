# Duranta UE Outdoor Mobility: Testing & Verification Guide

## 1. Automated Verification Gates

### A. ZMQ RF Broker Outdoor Channel DSP Unit Tests (19 GTests)
```bash
make test-broker
```
Validates continuous-phase CFO/Doppler across block boundaries, Doppler acceleration chirp + clamping, physical TCXO DL/UL reciprocity (`set_node_clock`), 4-tap Catmull-Rom fractional delay + continuous `clock_ppm` sample slip, 3GPP TDL-A/B/C/D power preservation & determinism, and JSON control API validation.

### B. Duranta UE PHY / MAC / RRC Unit Tests (ASan Enabled)
```bash
make test-duranta-outdoor
```
Builds and executes 5 CTest suites inside `duranta-ue` with AddressSanitizer:
- `test_nr_outdoor_mobility` (9 GTests covering low-amplitude & 4-RX MIMO PBCH FO estimation, 4-RX `int64` CIR peak search, noise-only CIR validity gate, closed-loop ±5 ppm clock-drift tracking, anti-windup/step clamping, 120 km/h linear time-domain DMRS interpolation, AFC PI step/chirp/outlier dynamics, and 100 MHz `N_TA_offset` + 3/4-FFT TA math)
- `test_nr_fo_compensation`
- `test_nr_est_delay`
- `test_nr_ue_ra_procedures`
- `nr_rrc_iab_test`

### C. Live 6-Scenario Full-Stack 5G SA Outdoor Mobility E2E Suite
```bash
make e2e-ue-outdoor-mobility
```
Requires the default Docker Compose stack (`make up`) with Intel Aether 5GC, OCUDU, `zmq-rf-broker`, and `duranta-ue` running. Writes structured results to `logs/ue_outdoor_mobility_e2e_results.json`.

> **Note on OCUDU Anti-Jam Monitor:** `scripts/run_e2e_ue_outdoor_mobility.py` launches `odu` with `configs/ocudu/du_zmq_outdoor_mobility.yml` and disables OCUDU's EW UL anti-jam PRB notching (`antijam_notch_set mode=disabled`) so intentional UL CRC misses during high-Doppler/TDL-B stress tests do not notch common PUCCH PRB 0 prior to RLF recovery testing.

---

## 2. `zmq-rf-broker` Outdoor Control JSON API (TCP `:5555`)

### Coupled Node TCXO Clock Offset
```json
{"cmd":"set_node_clock","node":"duranta_ue","cfo_ppm":2.5,"carrier_freq_hz":3489420000,"sample_clock_ppm":2.5}
{"cmd":"set_node_clock","node":"duranta_ue","reset":true}
```
Sign convention (`tx_plus_rx_minus`): a `+2.5 ppm` fast UE crystal shifts DL (`donor_du -> duranta_ue`) by `-8723.6 Hz` and UL (`duranta_ue -> donor_du`) by `+8723.6 Hz`, while advancing DL fractional arrival delay by `+57.6 samples/s` at 23.04 Msps.

### Per-Link Doppler Chirp, Fractional Delay & 3GPP TDL Fading
```json
{"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","doppler_hz":389,"doppler_accel_hz_s":-120,"doppler_min_hz":-389,"doppler_max_hz":389}
{"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","fading":"TDL_B","ds_ns":100,"max_doppler_hz":70,"seed":42}
{"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","reset":true}
```
Supported fading profiles: `"none"`, `"TDL_A"`, `"TDL_B"`, `"TDL_C"`, `"TDL_D"`.

---

## 3. Recommended Field Configuration (USRP B210 / B206mini-i Outdoor OTA)

For live outdoor RF deployments on Band n78 TDD (`3489.42 MHz`, 20 MHz, 30 kHz SCS), include the following flags/parameters (mirrored in `configs/duranta/ue_outdoor_mobile.conf`):

```ini
ue-fo-compensation = 1;
cont-fo-comp       = 1;      # Digital DL tracking + LO-reciprocal UL pre-compensation
chest-time         = 2;      # Linear time-domain DMRS interpolation for mobile Doppler
time-sync-P        = 0.5;
time-sync-I        = 0.04;   # Critically damped; zero steady-state lag under +/-5 ppm TCXO drift
freq-sync-P        = 0.40;
freq-sync-I        = 0.015;  # Critically damped AFC PI (<300 ms step settle, <5 Hz chirp RMS)
```

For real USRP hardware with varying outdoor path loss, also pass `--agc` to enable the hysteresis-damped connected-mode RX gain loop (`±6 dB` deadband, `±4 dB` max step, `>= 200 ms` cadence) with both upper and lower hardware gain clamping.
