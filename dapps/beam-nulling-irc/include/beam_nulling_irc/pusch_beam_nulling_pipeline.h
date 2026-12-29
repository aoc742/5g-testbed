// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-A PUSCH Beam Nulling & Interference Cancellation Pipeline
//
// Full OCUDU ABI v1 Class-A Equalizer (OCUDU_DAPP_INTERFACE_EQUALIZER_V1) pipeline
// with pre-allocated per-worker scratchpad (zero malloc on hot path) and optional
// cross-slot temporal covariance tracking.

#pragma once

#include "beam_nulling_irc/config.h"
#include "beam_nulling_irc/fast_mvdr_irc.h"
#include "beam_nulling_irc/fcme_detector.h"
#include "ocudu/dapp/use_cases/v1/equalizer.h"
#include <cstdint>
#include <vector>

namespace ocudu::dapp::beam_nulling {

/// Maximum PRGs supported across 275 PRBs (up to 275 when prg_size=1).
inline constexpr uint32_t kMaxPrgs = 275U;

/// Per-worker pre-allocated workspace (one per OCUDU PHY worker thread; no locking needed).
struct pusch_worker_workspace {
  static constexpr uint32_t kMaxSubcarriers = kMaxNrPrbs * 12U;
  static constexpr uint32_t kMaxPilots      = kMaxSubcarriers * 4U;

  /// Pre-sized containers allocated once during worker creation (never reallocated on hot path).
  std::vector<cf32>     plane;            ///< [port][layer][sc]
  std::vector<float>    port_noise;       ///< [port]
  std::vector<float>    phase_slope;      ///< [port][layer]
  std::vector<uint8_t>  pilot_sc_mask;    ///< [sc]
  std::vector<uint16_t> pilot_scs_sorted; ///< unique sorted pilot SCs
  std::vector<cf32>     pilot_h;          ///< [layer][pilot]
  std::vector<cf32>     sc_sum;           ///< [layer][sc]
  std::vector<float>    sc_count;         ///< [sc]
  std::vector<cf32>     fd_extended;      ///< FD smoothing scratch
  std::vector<cf32>     fd_filtered;      ///< FD smoothing scratch

  /// Per-PRB FCME residual power buffers.
  float   prb_res_power[kMaxNrPrbs]{};
  uint32_t prb_res_count[kMaxNrPrbs]{};
  uint8_t prb_excised[kMaxNrPrbs]{};
  float   prb_inr[kMaxNrPrbs]{};

  /// Per-PRG covariance accumulators and pre-factored whiteners.
  std::vector<cf32>             prg_cov;        ///< [prg][nr * nr]
  std::vector<cf32>             prev_prg_cov;   ///< [prg][nr * nr] for cross-slot EWMA
  std::vector<uint32_t>         prg_snapshots;  ///< [prg]
  std::vector<spatial_whitener> prg_whiteners;  ///< [prg]
  uint32_t                      prev_nr{0U};
  uint32_t                      prev_nprg{0U};

  /// Hot-path acceleration caches (zero heap alloc after reserve):
  /// 1. Precomputed per-(port, layer, sym) CFO rotation phasors (eliminates 68k cos/sin per slot).
  std::vector<cf32>  sym_phasor;    ///< [port][layer][sym]
  /// 2. Precomputed symbol-invariant per-subcarrier MVDR/MMSE-IRC spatial weights W^H[sc][layer][port]
  ///    and exact post-EQ noise variance [sc][layer] (14x fewer Cholesky/SMW solves per slot!).
  std::vector<cf32>  sc_weights;    ///< [sc][layer][port]
  std::vector<float> sc_post_noise; ///< [sc][layer]

  fcme_workspace fcme_ws{};

  /// Pre-reserve all buffers for up to 16 Rx ports, 4 layers, 275 PRBs (3300 SCs)
  /// so the real-time hot path executes with zero heap allocations.
  void reserve_for_commercial_envelope(uint32_t max_ports = 16U, uint32_t max_layers = 4U,
                                       uint32_t max_prbs = kMaxNrPrbs);
};

/// Shared instance state visible to all worker lanes and E3 management.
struct beam_nulling_shared_state {
  atomic_config_store config;
  telemetry_counters  telemetry;
};

/// Execute one Class-A PUSCH Beam Nulling & Interference Cancellation invocation.
ocudu_dapp_status_v1 run_pusch_beam_nulling(const ocudu_dapp_equalizer_input_v1& input,
                                            ocudu_dapp_equalizer_output_v1&      output,
                                            beam_nulling_shared_state&           shared,
                                            pusch_worker_workspace&              ws) noexcept;

} // namespace ocudu::dapp::beam_nulling
