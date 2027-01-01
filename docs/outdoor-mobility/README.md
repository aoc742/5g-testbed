# Duranta 5G NR UE Outdoor Mobility & Drift Resilience

This package hardens **Duranta UE (`nr-uesoftmodem`)** for COTS-grade outdoor and mobile 5G SA operation (vehicles, UAVs, and un-disciplined SDR TCXOs such as USRP B210 / B206mini-i on Band n78 TDD) and adds a full outdoor mobile RF channel emulation and verification suite to `tools/zmq-rf-broker`.

## Key Improvements

1. **Frequency Offset (CFO / Doppler) & AFC Hardening:**
   - Re-tuned connected-mode PBCH AFC PI controller from underdamped `P=0.01, I=0.001` ($\zeta \approx 0.16$, >6 s settling, ~60% overshoot) to critically-damped `P=0.40, I=0.015` (<300 ms settling, <5 Hz RMS tracking error on 120 km/h Doppler chirps).
   - Added per-SSB residual outlier gating (`±3500 Hz`), integrator anti-windup (`±15 kHz`), total CFO sanity clamping (`±30 kHz`), and atomic `UE->freq_offset` loads/stores across main/DL/UL threads.
   - Upgraded `nr_ue_pbch_freq_offset()` to `double`-precision accumulation (eliminating `dot_product(..., 8)` deep-fade zero underflow) and added `nr_ue_pbch_freq_offset_mimo()` for coherent multi-antenna combining.
   - Switched DL `nr_slot_fep()` digital FO compensation to continuous 64-bit frame+sample timestamps (removing 10 ms frame-boundary phase jumps), propagated active digital CFO into neighbor-cell measurement buffers, fixed multi-NID2 FO rollback and SSS residual FO compensation in `nr_initial_sync()`, and fixed `nr_rf_card_config_freq()` RX channel double-indexing (`rx_freq[i + rf_chain]`).
2. **Continuous Timing Drift, TA Accuracy, & UL Burst Integrity:**
   - Fixed `RU_write()` UL burst corruption when `writeBlockSize > maxWriteBlockSize` (negative clock drift or TA reduction): leading gap is now padded with silence (`NULL`) using burst-safe flags instead of duplicating `txp` or prematurely terminating `TX_BURST_END`.
   - Hardened `nr_adjust_synch_ue()` with 64-bit MIMO CIR energy accumulation (no `int32` overflow on 4-RX MIMO), peak-to-mean noise/fade validity gate (`max_val >= 3 * mean_val`), `nr_idft_prescale_shift()` before PBCH `freq2time()`, exact IIR shift cancellation, `±nb_prefix_samples` step clamp, anti-windup (`±8192`), and critically-damped default `time-sync-I = 0.04` (zero steady-state lag under ±5 ppm clock drift).
   - Fixed 32-bit overflow in `determine_N_TA_offset()` at ≥80 MHz (`int64_t` math), rational rounding + `>= 0` floor clamp in `ue_ta_procedures()` for 3/4 FFT sizes, 2-step RA `successRAR` 12-bit TA decoding, bidirectional `sync_offset` modulo wrapping, and clean state resets on re-sync.
3. **High-Doppler Channel Estimation (`--chest-time 2`):**
   - Added `nr_chest_time_domain_linear_interp()` for linear time-domain interpolation across DMRS symbols, reducing 120 km/h Band n78 interior-symbol phase error from >35° (ZOH) to <3° while safely clamping slot edges.
4. **USRP Hardware Resilience, Connected-Mode AGC, & Fade Recovery:**
   - Replaced fatal `AssertFatal(readBlockSize == tmp)` on hardware SDR RX overflow/short-read with zero-fill + clean re-sync recovery (preserving strict EOF exit on ZMQ/RFSim).
   - Preserved first-fragment UHD `time_spec` on multi-fragment `trx_usrp_read()`, added lower-bound RX gain clamping + multi-channel RX/TX gain updates in `trx_usrp_set_gains()` and `nrue_ru_adjust_rx_gain()`, wired hysteresis-damped connected-mode RX AGC (`--agc`), and added IDLE/RACH consecutive PBCH failure re-sync recovery.

## Verified Results Summary

| Verification Suite | Scope | Result |
| :--- | :--- | :--- |
| `make test-broker` | 19 `zmq-rf-broker` GTests (continuous-phase CFO/chirp, coupled TCXO `set_node_clock`, Catmull-Rom fractional delay + `clock_ppm`, 3GPP TDL-A/B/C/D Jakes fading) | **19/19 PASS** (0 warnings under `-Wall -Wextra -Wpedantic`) |
| `make test-duranta-outdoor` | 5 Duranta CTest suites w/ ASan (`test_nr_outdoor_mobility` [9 GTests], `test_nr_fo_compensation`, `test_nr_est_delay`, `test_nr_ue_ra_procedures`, `nr_rrc_iab_test`) | **5/5 PASS** (1.29 s) |
| `make e2e-ue-outdoor-mobility` | Live full-stack 5G SA (Aether 5GC + OCUDU + `zmq-rf-broker` + Duranta UE) across 6 outdoor RF stress scenarios | **6/6 PASS (110/110 pings, 0.0% loss)** |

### Live E2E Outdoor Mobility Stress Test Breakdown (`logs/ue_outdoor_mobility_e2e_results.json`)

| Scenario | RF Channel Impairment | Pings (RX/TX) | Loss | Avg RTT | Notes |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **S1** Static Baseline | `delay = 15 samples` (~200 m) | 10/10 | **0.0%** | 90.3 ms | Clean Band n78 20 MHz attach |
| **S2** Coupled TCXO `+2.5 ppm` | `+8,723.6 Hz` LO + `+57.6 samp/s` slip | 20/20 | **0.0%** | 259.6 ms | 0 RLF; continuous PI timing + AFC |
| **S3** Coupled TCXO `-2.5 ppm` | `-8,723.6 Hz` LO + `-57.6 samp/s` slip | 20/20 | **0.0%** | 142.4 ms | 0 RLF; verifies negative-drift `RU_write()` fix |
| **S4** 120 km/h Doppler Chirp | `+389 -> -389 -> +389 Hz` @ `±120 Hz/s` | 30/30 | **0.0%** | 137.8 ms | `RFC-L2-003`; 15/15 down-sweep + 15/15 up-sweep |
| **S5** 6.27 s Tunnel Blackout | 6.27 s RF cut -> RLF -> `+1.5 ppm` (`+5,234 Hz`) cold re-attach | 10/10 | **0.0%** | 116.3 ms | `RFC-L3-001`; auto-recovered in **2.28 s** (<10 s target) |
| **S6** TDL-B 70 Hz + AWGN + TCXO | `TDL_B` 100 ns @ 70 Hz + `-55 dBFS` AWGN + active `+1.5 ppm` TCXO | 20/20 | **0.0%** | 279.4 ms | `RFC-L2-001`; linear DMRS interp (`chest-time=2`) |

## Quickstart

```bash
# 1. Build Duranta UE (incremental Ninja + ccache)
make build-duranta

# 2. Run broker DSP unit tests + Duranta outdoor PHY/MAC/RRC unit tests
make test-broker
make test-duranta-outdoor

# 3. Run full 6-scenario live 5G SA outdoor mobility E2E stress test
make e2e-ue-outdoor-mobility

# Or run all three gates end-to-end:
make verify-ue-outdoor-mobility
```

## Documentation Index

- [ARCHITECTURE_AND_FIXES.md](./ARCHITECTURE_AND_FIXES.md) — Detailed root-cause analysis, mathematical control-loop tuning, and code-level changes across `src/openairinterface5g` and `tools/zmq-rf-broker`.
- [TESTING_AND_VERIFICATION_GUIDE.md](./TESTING_AND_VERIFICATION_GUIDE.md) — Test execution guide, broker JSON control API reference, and recommended field configuration for outdoor USRP deployments.
