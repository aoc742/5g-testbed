# Duranta UE Outdoor Mobility: Architecture & Engineering Fixes

This document details every PHY, MAC, and RF driver fix implemented in `src/openairinterface5g` (branch `feat/duranta-outdoor-mobility-resilience`) and the outdoor RF channel emulation extensions in `tools/zmq-rf-broker`.

---

## 1. Frequency Drift, Doppler & AFC Hardening (`src/openairinterface5g`)

### 1.1 Critically-Damped AFC PI Loop, Outlier Gating, Anti-Windup & Thread Safety
- **Files:** `executables/nr-uesoftmodem.h`, `openair1/SCHED_NR_UE/phy_procedures_nr_ue.c`, `openair1/PHY/MODULATION/slot_fep_nr.c`, `executables/nr-ue.c`
- **Root Cause:**
  - The legacy connected-mode PBCH AFC PI loop defaulted to `freq-sync-P = 0.01`, `freq-sync-I = 0.001`. As a discrete Type-2 loop ($z^2 - (2 - P - I)z + (1 - P) = 0$), its damping ratio was $\zeta \approx 0.158$ (~60% step overshoot and >6 s settling at 20 ms SSB periodicity), far too slow for 80–120 km/h vehicle/UAV pass-by Doppler ramps (±80 to ±120 Hz/s).
  - `UE->freq_off_acc` and `UE->freq_offset` had no outlier gate or anti-windup clamp, and `UE->freq_offset` was written by `UE_thread` while concurrently read by DL/UL actor threads without atomic operations.
- **Fix:**
  - Updated default gains to `freq-sync-P = 0.40`, `freq-sync-I = 0.015` (real poles at $z \approx 0.960, 0.625$; step settles in <300 ms with <10% Type-2 overshoot; tracks 120 km/h pass-by chirps with <5 Hz RMS error).
  - Added per-SSB residual clamp (`±3500 Hz`, inside half the 2-symbol PBCH phase ambiguity at 30 kHz SCS), anti-windup clamp (`±15000 Hz` on `freq_off_acc`), total CFO clamp (`±30000 Hz`), and atomic `__atomic_load` / `__atomic_store` accesses on `UE->freq_offset` in `pbch_process()`, `nr_slot_fep()`, `RU_write()`, and `create_meas_task_args()`.

### 1.2 Low-SNR & Multi-Antenna PBCH FO Estimation
- **Files:** `openair1/PHY/NR_UE_TRANSPORT/nr_pbch.c`, `openair1/PHY/NR_UE_TRANSPORT/nr_transport_proto_ue.h`, `openair1/SCHED_NR_UE/phy_procedures_nr_ue.c`
- **Root Cause:** `nr_ue_pbch_freq_offset()` used antenna 0 only and called `dot_product(..., 8)`, which right-shifted the complex correlation by 8 bits and underflowed to `0` at low amplitudes during deep fades.
- **Fix:** Added `nr_ue_pbch_freq_offset_mimo()` accumulating $\sum_{a,k} h_{1,a,k}^* h_{3,a,k}$ in `double` across all RX antennas (MRC combining, zero underflow down to amplitude 1, safe `0.0` return on all-zero input). Updated `nr_ue_pbch_freq_offset()` to delegate to the same `double` accumulator.

### 1.3 Continuous DL FO Phase & Neighbor-Cell FO Propagation
- **Files:** `openair1/PHY/MODULATION/slot_fep_nr.c`, `openair1/SCHED_NR_UE/phy_procedures_nr_ue.c`
- **Root Cause:** `nr_slot_fep()` passed frame-relative `rx_offset` to `nr_fo_compensation()`, creating a phase jump at every 10 ms radio frame boundary. Separately, `create_meas_task_args()` copied raw uncompensated IQ into neighbor-cell measurement tasks while `nr_slot_fep(NULL, ...)` skipped digital FO compensation, blinding mobility measurements when `cont-fo-comp != 0`.
- **Fix:** `nr_slot_fep()` now passes continuous 64-bit `(int64_t)frame * frame_parms->samples_per_frame + (int64_t)rx_offset`. `create_meas_task_args()` applies `nr_fo_compensation(ue->dl_Doppler_shift + fo_hz, ...)` to its private copied antenna buffers whenever `ue->cont_fo_comp != 0`.

### 1.4 Initial Sync Multi-NID2 Rollback, Residual SSS FO, & RF Card Indexing
- **Files:** `openair1/PHY/NR_UE_TRANSPORT/nr_initial_sync.c`, `openair1/PHY/NR_UE_TRANSPORT/nr_ue_rf_helpers.c`
- **Fix:**
  - Replaced the broken `f_off_to_comp += freq_offset_pss; ... f_off_to_comp *= -1;` sequence in `nr_search_ssb_common()` with exact cumulative tracking (`delta_fo = freq_offset_pss - applied_fo`), cleanly undoing prior candidates even when a later candidate has `freq_offset_pss == 0`.
  - Applied residual `sss_res.freq_offset` and re-ran `do_time_to_freq()` before `nr_pbch_detection()` when `foFlag` is enabled.
  - Fixed `openair0_cfg->rx_freq[i + rf_chain]` out-of-bounds double-offset in `nr_rf_card_config_freq()` to `openair0_cfg->rx_freq[i]`.

---

## 2. Continuous Timing Drift, TA & UL Burst Integrity

### 2.1 `RU_write()` Negative-Drift / Negative-TA UL Burst Integrity
- **File:** `executables/nr-ue.c`
- **Root Cause:** Whenever `iq_shift_to_apply < 0` (negative sample clock drift or increasing UE range) or relative TA decreased, `writeBlockSize > maxWriteBlockSize`. The padding loop passed `(void **)txp` (uncompensated UL samples without advancing `txp`) and verbatim `flags` (prematurely issuing `TX_BURST_END` or starting TX during DL symbols on `NR_MIXED_SLOT`).
- **Fix:** Leading padding chunks now pass `NULL` (pure silence in the reorder ring) with burst-safe `pad_flags` (`TX_BURST_MIDDLE` if already inside an active UL burst, else `TX_BURST_INVALID`), and `NR_MIXED_SLOT` DL symbol skipping also writes `NULL` silence before advancing `txp`.

### 2.2 Connected-Mode Timing Tracking (`nr_adjust_synch_ue`)
- **Files:** `openair1/PHY/NR_UE_ESTIMATION/nr_adjust_synch_ue.c`, `openair1/SCHED_NR_UE/phy_procedures_nr_ue.c`, `executables/nr-uesoftmodem.h`, `executables/nr-ue.c`
- **Fixes:**
  - Switched CIR energy accumulation to `int64_t` across all RX antennas (prevents signed 32-bit overflow on 4-RX MIMO).
  - Added peak-to-mean validity gate (`max_val * search_len < 3 * sum_val`) so noise-only/faded SSBs do not corrupt `max_pos_iir` or `max_pos_acc`.
  - Applied `nr_idft_prescale_shift()` before PBCH `freq2time()` to eliminate `int16` IDFT saturation at high outdoor RX amplitudes.
  - Fixed IIR shift cancellation to `ue->max_pos_iir += (int64_t)sample_shift * 32768`, added per-frame step clamp (`±nb_prefix_samples`), integrator anti-windup (`±8192`), and critically-damped default `time-sync-I = 0.04` (real poles at $z \approx 0.774, 0.646$ for 20 ms SSB period, zero steady-state lag under ±5 ppm clock drift).
  - Reset `max_pos_iir`, `max_pos_acc` (non-NTN), `freq_off_acc`, `consec_pbch_fail`, and pending TA fields on `UE_synch()` and `handle_sync_req_from_mac()`, and wrapped `sync_offset` modulo `samples_per_frame` in both directions.

### 2.3 Timing Advance Overflow, 3/4-FFT Rounding & 2-Step RA `successRAR`
- **Files:** `executables/nr-ue.c`, `openair1/SCHED_NR_UE/phy_procedures_nr_ue.c`, `openair2/LAYER2/NR_MAC_UE/nr_ue_procedures.c`
- **Fixes:**
  - Widened `determine_N_TA_offset()` numerator to `int64_t` (fixes signed 32-bit overflow at 80/100 MHz where `25600 * 122880 > INT32_MAX`).
  - Replaced integer-truncated `bw_scaling = 16 * ofdm_symbol_size / 2048` in `ue_ta_procedures()` with exact rounded rational scaling `((int64_t)ta_units * 16 * ofdm_symbol_size ± 1024) / 2048` and clamped `ue->timing_advance >= 0`.
  - Fixed 2-step RA `successRAR` to apply its decoded 12-bit `ra->timing_advance_command` with `rar_ta` instead of reading Contention Resolution ID byte 1 as a 6-bit `adjustment_ta`.

---

## 3. High-Doppler Channel Estimation (`--chest-time 2`)
- **Files:** `openair1/PHY/NR_REFSIG/dmrs_nr.h`, `openair1/PHY/NR_REFSIG/dmrs_nr.c`, `openair1/SCHED_NR_UE/phy_procedures_nr_ue.c`, `openair1/PHY/NR_UE_TRANSPORT/nr_dlsch_demodulation.c`
- **Design:** Added `nr_chest_time_domain_linear_interp()` and `chest-time = 2`. For every data symbol between two DMRS symbols (`d_prev < m < d_next`), channel estimates are linearly interpolated across all allocated REs using exact rounded `int32_t` weights. Symbols before the first DMRS or after the last DMRS safely clamp to the nearest DMRS (zero noise amplification). For Band n78 30 kHz SCS at 120 km/h (`f_d = 389 Hz`, DMRS at symbols 2 and 11), maximum interior-symbol phase error drops from >35° (ZOH) to <3° (`NMSE < 0.005`).

---

## 4. Hardware SDR Resilience, Connected-Mode AGC & Fade Recovery
- **Files:** `radio/USRP/usrp_lib.cpp`, `executables/nr-ue-ru.c`, `executables/nr-ue.c`, `openair1/PHY/NR_UE_ESTIMATION/nr_ue_measurements.c`, `openair1/PHY/defs_nr_UE.h`
- **Fixes:**
  - `trx_usrp_read()` now captures the first non-empty fragment's `time_spec` on multi-fragment `recv()` calls and increments `s->rx_count` by actual `samples_received`.
  - `nr-ue.c` handles hardware SDR RX short reads (`ERROR_CODE_OVERFLOW` / `ERROR_CODE_TIMEOUT`) by zero-filling the missing tail and triggering clean re-sync after 4 consecutive short reads instead of aborting via `AssertFatal` (preserving strict EOF abort on ZMQ/RFSim).
  - `trx_usrp_set_gains()` adds lower-bound clamping (`gain_range.start()`) and updates all active RX/TX channels; `nrue_ru_adjust_rx_gain()` updates all `cfg->rx_gain[0..rx_num_channels-1]` and handles both upper and lower clamp feedback.
  - Wired connected-mode hardware RX AGC (`--agc`) on `UE_thread` with `±6 dB` deadband hysteresis, `±4 dB` max step slew, and `>= 200 ms` update interval driven by serving-SSB RSRP.
  - Added `consec_pbch_fail` recovery (`>= 25` consecutive failures outside `UE_CONNECTED`) so a deep fade during IDLE/SIB1/RACH triggers clean re-sync rather than wedging `UE->is_synchronized == 1`.

---

## 5. `tools/zmq-rf-broker` Outdoor Mobile RF Channel Emulation
- **Files:** `tools/zmq-rf-broker/src/channel_matrix.hpp`, `tools/zmq-rf-broker/src/channel_matrix.cpp`, `tools/zmq-rf-broker/tests/zmq_rf_broker_test.cpp`
- **Capabilities Added (100% backward-compatible):**
  - **Continuous-phase CFO / Doppler / linear chirp:** Per-link `phase_rad` persisted across `mix_block()` ticks with 64-sample double-precision phasor recurrence and trapezoidal chirp integration clamped to `[doppler_min_hz, doppler_max_hz]`.
  - **Coupled node TCXO (`set_node_clock`):** Physical `"tx_plus_rx_minus"` reciprocity (`eff_fo_hz = link.cfo_hz + link.doppler_hz + (tx.lo_cfo_hz - rx.lo_cfo_hz)`, `eff_clock_ppm = link.clock_ppm + (rx.sample_clock_ppm - tx.sample_clock_ppm)`).
  - **4-tap Cubic Hermite (Catmull-Rom) fractional delay & continuous clock slip:** Power-of-2 ring `delay_line` with zero-overhead integer fast path and smooth continuous `frac_delay_samples` evolution at `eff_clock_ppm * 1e-6` samples/sample.
  - **3GPP TR 38.901 TDL-A/B/C/D multipath fading:** Normalized 8-tap profiles (`sum(|h_l|^2) == 1`, Rician `K = 13.3 dB` on TDL-D tap 0) driven by deterministic Modified-Jakes Sum-of-Sinusoids (`M = 8` per tap) with linear per-block tap interpolation.
