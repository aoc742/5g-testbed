// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-B Real-Time PRB Blanking Engine Interface
//
// Executes synchronously inside OCUDU's MAC scheduler decision hook
// (OCUDU_DAPP_INTERFACE_SCHEDULER_V1 / 0x00010006) with a hard <100 us deadline.
// Zero dynamic allocations on the hot path: all scratch storage lives in
// per-worker `prb_blanking_worker_state`.

#pragma once

#include "prb_blanking/config.h"
#include "ocudu/dapp/use_cases/v1/scheduler.h"
#include <array>
#include <cstdint>

namespace ocudu::dapp::prb_blanking {

/// Maximum candidates sorted/packed per slot (matches OCUDU ABI limit).
inline constexpr uint32_t kMaxCandidates = OCUDU_DAPP_SCHEDULER_MAX_CANDIDATES_V1;

/// Detailed breakdown of one blanking decision (for unit tests, benchmarks, and telemetry).
struct blanking_summary {
  uint32_t static_blanked{0U};
  uint32_t periodic_blanked{0U};
  uint32_t dynamic_blanked{0U};
  uint32_t guard_blanked{0U};
  uint32_t total_blanked{0U};
  uint32_t budget_cap{0U};
  bool     budget_clamped{false};
  uint32_t clean_islands{0U};
  uint32_t largest_clean_island{0U};
  uint32_t ues_hard_packed{0U};
  uint32_t ues_soft_preferred{0U};
};

/// Pre-allocated per-worker lane state (zero malloc on hot path; no cross-worker lock needed).
struct prb_blanking_worker_state {
  /// Per-PRB hysteresis active flag (1 = currently dynamically blanked).
  std::array<uint8_t, kMaxNrPrbs> dyn_active{};
  /// Per-PRB remaining holdover slots before release is allowed.
  std::array<uint16_t, kMaxNrPrbs> holdover_rem{};

  /// Scratchpad buffers reused every slot (no heap churn).
  std::array<uint8_t, kMaxNrPrbs>  combined_blank{};
  std::array<uint8_t, kMaxNrPrbs>  blank_priority{}; ///< 4=static, 3=periodic, 2=dynamic, 1=guard, 0=clean
  std::array<uint8_t, kMaxNrPrbs>  working_free{};   ///< Free AND unblanked PRBs (1=schedulable)
  std::array<uint16_t, kMaxNrPrbs> prb_order{};

  /// Pre-allocated candidate ranking scratchpad.
  struct ranked_candidate {
    uint32_t index;
    double   score;
  };
  std::array<ranked_candidate, kMaxCandidates> ranked{};

  /// Reset temporal hysteresis/holdover state (e.g., on cell change or test reset).
  void reset_temporal_state() noexcept
  {
    dyn_active.fill(0U);
    holdover_rem.fill(0U);
  }
};

/// Execute one Class-B PRB Blanking & Clean-Island Scheduling invocation.
/// Strictly respects `input.allowed_output_flags` and OCUDU's <100 us deadline.
ocudu_dapp_status_v1 run_prb_blanking(const ocudu_dapp_scheduler_input_v1& input,
                                      ocudu_dapp_scheduler_output_v1&      output,
                                      const runtime_config&                cfg,
                                      prb_blanking_worker_state&           ws,
                                      telemetry_counters*                  telemetry   = nullptr,
                                      blanking_summary*                    summary_out = nullptr) noexcept;

} // namespace ocudu::dapp::prb_blanking
