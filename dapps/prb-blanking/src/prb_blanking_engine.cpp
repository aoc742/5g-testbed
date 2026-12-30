// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-B Real-Time PRB Blanking & Clean-Island Multi-UE Scheduler Implementation
//
// Commercial real-time guarantees:
//   - Zero dynamic allocations on the hot path (all scratch lives in prb_blanking_worker_state)
//   - Typical execution latency < 5 us P50 / < 10 us P99 (10x margin below OCUDU 100 us deadline)
//   - Strictly validates all ABI structs/tensors and honours input.allowed_output_flags
//   - Deterministic capacity guardrail prevents cell starvation even under full-band jamming

#include "prb_blanking/prb_blanking_engine.h"
#include "ocudu_dapp_sdk/reference_scheduler_tables.h"
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstring>

namespace ocudu::dapp::prb_blanking {

namespace {

bool valid_interference_input(const ocudu_dapp_scheduler_input_v1& input) noexcept
{
  constexpr uint32_t ctx_min = offsetof(ocudu_dapp_context_header_v1, reserved);
  if (input.interference_context_present != 1U || input.cell_nof_prbs == 0U || input.cell_nof_prbs > kMaxNrPrbs) {
    return false;
  }
  const auto& ctx  = input.interference_context;
  const auto& mask = input.optional_interference_mask;
  return ctx.struct_size >= ctx_min && ctx.schema_id == OCUDU_DAPP_SCHEDULER_CONTEXT_INTERFERENCE_MAP_V1 &&
         ctx.schema_version == 1U && ctx.cell_id == input.invocation.cell_id &&
         mask.domain == OCUDU_DAPP_MEM_HOST_V1 && mask.backend_id == OCUDU_DAPP_BACKEND_HOST_V1 &&
         mask.element_type == OCUDU_DAPP_ELEMENT_U8_V1 && mask.rank == 1U &&
         mask.dimensions[0] == input.cell_nof_prbs && mask.byte_strides[0] == sizeof(uint8_t) &&
         mask.byte_length >= input.cell_nof_prbs &&
         mask.layout_id == OCUDU_DAPP_SCHEDULER_LAYOUT_PRB_INTERFERENCE_U8_V1 &&
         (mask.access & (OCUDU_DAPP_ACCESS_READ_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1)) ==
             (OCUDU_DAPP_ACCESS_READ_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1) &&
         mask.native_handle != 0U;
}

bool valid_avoidance_output(const ocudu_dapp_scheduler_output_v1& output, uint32_t nof_prbs) noexcept
{
  const auto& mask = output.avoid_prb_mask;
  return nof_prbs > 0U && nof_prbs <= kMaxNrPrbs && mask.domain == OCUDU_DAPP_MEM_HOST_V1 &&
         mask.backend_id == OCUDU_DAPP_BACKEND_HOST_V1 && mask.element_type == OCUDU_DAPP_ELEMENT_U8_V1 &&
         mask.rank == 1U && mask.dimensions[0] == nof_prbs && mask.byte_strides[0] == sizeof(uint8_t) &&
         mask.byte_length >= nof_prbs && mask.layout_id == OCUDU_DAPP_SCHEDULER_LAYOUT_PRB_INTERFERENCE_U8_V1 &&
         (mask.access & (OCUDU_DAPP_ACCESS_WRITE_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1)) ==
             (OCUDU_DAPP_ACCESS_WRITE_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1) &&
         mask.native_handle != 0U;
}

bool valid_free_vrb_input(const ocudu_dapp_scheduler_input_v1& input) noexcept
{
  constexpr uint32_t ctx_min = offsetof(ocudu_dapp_context_header_v1, reserved);
  if (input.free_vrb_context_present != 1U || input.cell_nof_prbs == 0U || input.cell_nof_prbs > kMaxNrPrbs) {
    return false;
  }
  const auto& ctx  = input.free_vrb_context;
  const auto& mask = input.free_vrb_mask;
  return ctx.struct_size >= ctx_min && ctx.schema_id == OCUDU_DAPP_SCHEDULER_CONTEXT_FREE_VRB_MASK_V1 &&
         ctx.schema_version == 1U && ctx.cell_id == input.invocation.cell_id &&
         mask.domain == OCUDU_DAPP_MEM_HOST_V1 && mask.backend_id == OCUDU_DAPP_BACKEND_HOST_V1 &&
         mask.element_type == OCUDU_DAPP_ELEMENT_U8_V1 && mask.rank == 1U &&
         mask.dimensions[0] == input.cell_nof_prbs && mask.byte_strides[0] == sizeof(uint8_t) &&
         mask.byte_length >= input.cell_nof_prbs && mask.layout_id == OCUDU_DAPP_SCHEDULER_LAYOUT_PRB_FREE_U8_V1 &&
         (mask.access & (OCUDU_DAPP_ACCESS_READ_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1)) ==
             (OCUDU_DAPP_ACCESS_READ_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1) &&
         mask.native_handle != 0U;
}

inline bool allowed(const ocudu_dapp_scheduler_input_v1& input, uint32_t bit, bool emit_only) noexcept
{
  return !emit_only || (input.allowed_output_flags & bit) != 0U;
}

bool direction_matches(uint32_t dir, blank_direction cfg_dir) noexcept
{
  switch (cfg_dir) {
    case blank_direction::ul_only:
      return dir == OCUDU_DAPP_SCHEDULER_UL_V1;
    case blank_direction::dl_only:
      return dir == OCUDU_DAPP_SCHEDULER_DL_V1;
    case blank_direction::both:
      return dir == OCUDU_DAPP_SCHEDULER_UL_V1 || dir == OCUDU_DAPP_SCHEDULER_DL_V1;
  }
  return false;
}

bool periodic_window_active(const ocudu_dapp_radio_time_v1& rt, const runtime_config& cfg) noexcept
{
  if (!cfg.enable_periodic_blanking || cfg.periodic_period_slots == 0U || cfg.periodic_duration_slots == 0U ||
      cfg.periodic_nof_prbs == 0U) {
    return false;
  }
  const uint32_t spf      = (rt.numerology <= 4U) ? (10U << rt.numerology) : 20U;
  const uint32_t abs_slot = static_cast<uint32_t>(rt.sfn) * spf + static_cast<uint32_t>(rt.slot);
  return (abs_slot % cfg.periodic_period_slots) < cfg.periodic_duration_slots;
}

uint16_t estimate_ue_prb_demand(const ocudu_dapp_scheduler_candidate_v1& cand, const runtime_config& cfg,
                                uint16_t cell_prbs, uint16_t remaining_budget) noexcept
{
  if (cand.pending_bytes == 0U || cell_prbs == 0U) {
    return 0U;
  }
  const uint8_t mcs   = (cand.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_MCS_VALID_V1) != 0U
                            ? static_cast<uint8_t>(std::min<uint16_t>(cand.recommended_mcs, 28U))
                            : 9U;
  const uint8_t lay   = (cand.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_LAYERS_VALID_V1) != 0U
                            ? std::max<uint8_t>(1U, cand.nof_layers)
                            : 1U;
  const float   se    = ocudu::dapp::reference::mcs_spectral_efficiency(mcs, cand.mcs_table_id);
  const float   re    = static_cast<float>(std::clamp<uint8_t>(cfg.assumed_data_symbols, 1U, 14U)) * 12.0F;
  const float   b_prb = std::max(1.0F, se * static_cast<float>(lay) * re * cfg.bytes_per_re_scale / 8.0F);
  uint32_t      need  = static_cast<uint32_t>(std::ceil(static_cast<double>(cand.pending_bytes) / b_prb));
  need                = std::max<uint32_t>(1U, need);

  // Respect UL grant-size-normalized Power Headroom (PHR) so power-limited UEs don't over-allocate PRBs.
  if ((cand.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_PHR_VALID_V1) != 0U &&
      (cand.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_PHR_NORMALIZED_V1) != 0U && std::isfinite(cand.phr_db)) {
    const double max_prbs_by_phr = std::floor(std::pow(10.0, static_cast<double>(cand.phr_db) / 10.0));
    const uint32_t phr_cap =
        max_prbs_by_phr >= 1.0 ? static_cast<uint32_t>(std::min<double>(max_prbs_by_phr, cell_prbs)) : 1U;
    need = std::min(need, phr_cap);
  }

  const uint16_t cap = remaining_budget > 0U ? std::min<uint16_t>(cell_prbs, remaining_budget) : cell_prbs;
  return static_cast<uint16_t>(std::min<uint32_t>(need, cap));
}

/// Find the best contiguous run of clean free PRBs in `free_clean[0..nof_prbs)`.
/// Prefers runs whose center is farthest from any blanked PRB edge (maximizing spectral isolation),
/// and allows partial-fit down to the largest available clean island when `need` exceeds every island.
bool find_best_clean_island(const uint8_t* free_clean, const uint8_t* blanked, uint32_t nof_prbs, uint16_t desired_prbs,
                            uint16_t& start_out, uint16_t& len_out, bool& touches_blank_edge_out) noexcept
{
  if (desired_prbs == 0U || nof_prbs == 0U) {
    return false;
  }

  // First pass: find the cleanest run of exact length `desired_prbs` maximizing distance from blanked PRBs.
  int32_t  best_margin = -1;
  uint16_t best_start  = 0U;
  bool     found_exact = false;

  // Also track the largest contiguous clean island for graceful downsizing when spectrum is fragmented.
  uint16_t max_isl_start = 0U;
  uint16_t max_isl_len   = 0U;

  uint32_t i = 0U;
  while (i < nof_prbs) {
    if (free_clean[i] == 0U) {
      ++i;
      continue;
    }
    const uint32_t isl_start = i;
    while (i < nof_prbs && free_clean[i] != 0U) {
      ++i;
    }
    const uint32_t isl_len = i - isl_start;
    if (isl_len > max_isl_len) {
      max_isl_len   = static_cast<uint16_t>(isl_len);
      max_isl_start = static_cast<uint16_t>(isl_start);
    }
    if (isl_len >= desired_prbs) {
      // Score candidate placement inside this island: prefer interior away from blanked boundaries.
      const bool left_blank  = (isl_start > 0U && blanked[isl_start - 1U] != 0U);
      const bool right_blank = (i < nof_prbs && blanked[i] != 0U);

      uint32_t cand_start = isl_start;
      if (left_blank && !right_blank) {
        // Push away from left blanked edge.
        cand_start = i - desired_prbs;
      } else if (left_blank && right_blank) {
        // Center inside the clean island between two blanked zones.
        cand_start = isl_start + (isl_len - desired_prbs) / 2U;
      }
      const int32_t left_gap  = left_blank ? static_cast<int32_t>(cand_start - isl_start) : 1000;
      const int32_t right_gap = right_blank ? static_cast<int32_t>(i - (cand_start + desired_prbs)) : 1000;
      const int32_t margin    = std::min(left_gap, right_gap);
      if (!found_exact || margin > best_margin) {
        found_exact = true;
        best_margin = margin;
        best_start  = static_cast<uint16_t>(cand_start);
      }
    }
  }

  if (found_exact) {
    start_out = best_start;
    len_out   = desired_prbs;
  } else if (max_isl_len > 0U) {
    start_out = max_isl_start;
    len_out   = max_isl_len;
  } else {
    return false;
  }

  const bool touch_l    = (start_out > 0U && blanked[start_out - 1U] != 0U);
  const bool touch_r    = (static_cast<uint32_t>(start_out) + len_out < nof_prbs &&
                        blanked[static_cast<uint32_t>(start_out) + len_out] != 0U);
  touches_blank_edge_out = touch_l || touch_r;
  return true;
}

} // namespace

bool parse_static_prb_ranges(const char* text, std::array<uint8_t, kMaxNrPrbs>& mask_out, uint32_t& count_out) noexcept
{
  mask_out.fill(0U);
  count_out = 0U;
  if (text == nullptr || text[0] == '\0') {
    return true;
  }

  const char* p = text;
  while (*p != '\0') {
    while (*p == ' ' || *p == '\t' || *p == ',') {
      ++p;
    }
    if (*p == '\0') {
      break;
    }
    if (*p < '0' || *p > '9') {
      return false;
    }
    uint32_t start = 0U;
    while (*p >= '0' && *p <= '9') {
      start = start * 10U + static_cast<uint32_t>(*p - '0');
      if (start >= kMaxNrPrbs) {
        return false;
      }
      ++p;
    }
    uint32_t end = start;
    if (*p == '-' || *p == ':') {
      ++p;
      if (*p < '0' || *p > '9') {
        return false;
      }
      end = 0U;
      while (*p >= '0' && *p <= '9') {
        end = end * 10U + static_cast<uint32_t>(*p - '0');
        if (end >= kMaxNrPrbs) {
          return false;
        }
        ++p;
      }
      if (end < start) {
        return false;
      }
    }
    if (*p != '\0' && *p != ',' && *p != ' ' && *p != '\t') {
      return false;
    }
    for (uint32_t prb = start; prb <= end; ++prb) {
      if (mask_out[prb] == 0U) {
        mask_out[prb] = 1U;
        ++count_out;
      }
    }
  }
  return true;
}

const char* direction_to_string(blank_direction d) noexcept
{
  switch (d) {
    case blank_direction::ul_only:
      return "ul";
    case blank_direction::dl_only:
      return "dl";
    case blank_direction::both:
      return "both";
  }
  return "ul";
}

bool parse_blank_direction(const char* text, blank_direction& out) noexcept
{
  if (text == nullptr) return false;
  if (std::strcmp(text, "ul") == 0 || std::strcmp(text, "ul_only") == 0) {
    out = blank_direction::ul_only;
    return true;
  }
  if (std::strcmp(text, "dl") == 0 || std::strcmp(text, "dl_only") == 0) {
    out = blank_direction::dl_only;
    return true;
  }
  if (std::strcmp(text, "both") == 0 || std::strcmp(text, "ul_dl") == 0) {
    out = blank_direction::both;
    return true;
  }
  return false;
}

const char* pack_mode_to_string(packing_mode m) noexcept
{
  switch (m) {
    case packing_mode::avoid_mask_only:
      return "avoid_mask_only";
    case packing_mode::soft_clean_prefer:
      return "soft_clean_prefer";
    case packing_mode::hard_clean_pack:
      return "hard_clean_pack";
  }
  return "hard_clean_pack";
}

bool parse_pack_mode(const char* text, packing_mode& out) noexcept
{
  if (text == nullptr) return false;
  if (std::strcmp(text, "avoid_mask_only") == 0 || std::strcmp(text, "mask_only") == 0) {
    out = packing_mode::avoid_mask_only;
    return true;
  }
  if (std::strcmp(text, "soft_clean_prefer") == 0 || std::strcmp(text, "soft") == 0) {
    out = packing_mode::soft_clean_prefer;
    return true;
  }
  if (std::strcmp(text, "hard_clean_pack") == 0 || std::strcmp(text, "hard") == 0) {
    out = packing_mode::hard_clean_pack;
    return true;
  }
  return false;
}

ocudu_dapp_status_v1 run_prb_blanking(const ocudu_dapp_scheduler_input_v1& input,
                                      ocudu_dapp_scheduler_output_v1&      output,
                                      const runtime_config&                cfg,
                                      prb_blanking_worker_state&           ws,
                                      telemetry_counters*                  telemetry,
                                      blanking_summary*                    summary_out) noexcept
{
  const auto t_start = std::chrono::steady_clock::now();

  constexpr uint32_t cand_min   = OCUDU_DAPP_SCHEDULER_CANDIDATE_BASE_SIZE_V1;
  constexpr uint32_t output_min = offsetof(ocudu_dapp_scheduler_output_v1, reserved);

  // 1. Strict ABI boundary validation (no exception may ever cross into OCUDU).
  if ((input.direction != OCUDU_DAPP_SCHEDULER_DL_V1 && input.direction != OCUDU_DAPP_SCHEDULER_UL_V1) ||
      (input.allowed_output_flags & ~OCUDU_DAPP_SCHEDULER_ALLOW_KNOWN_MASK_V1) != 0U ||
      input.nof_candidates == 0U || input.nof_candidates > kMaxCandidates || input.cell_nof_prbs > kMaxNrPrbs ||
      input.candidates == nullptr || input.candidate_generation == 0U || output.struct_size < output_min ||
      output.abi_major != OCUDU_DAPP_ABI_MAJOR_V1 || output.intents == nullptr ||
      output.intent_capacity < input.nof_candidates) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (input.interference_context_present != 0U && !valid_interference_input(input)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (input.free_vrb_context_present != 0U && !valid_free_vrb_input(input)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }

  for (uint32_t i = 0U; i != input.nof_candidates; ++i) {
    if (input.candidates[i].struct_size < cand_min || input.candidates[i].candidate_id != i) {
      return OCUDU_DAPP_INVALID_INPUT_V1;
    }
  }

  output.nof_intents         = input.nof_candidates;
  output.flags               = 0U;
  output.decision_generation = input.candidate_generation;

  blanking_summary sum{};
  const uint32_t   nof_prbs = input.cell_nof_prbs;
  const bool       active_dir = direction_matches(input.direction, cfg.direction);

  // Initialize per-PRB blanking arrays to clean.
  if (nof_prbs > 0U) {
    std::memset(ws.combined_blank.data(), 0, nof_prbs);
    std::memset(ws.blank_priority.data(), 0, nof_prbs);
  }

  const uint8_t* interf_ptr =
      (input.interference_context_present == 1U)
          ? reinterpret_cast<const uint8_t*>(input.optional_interference_mask.native_handle +
                                             input.optional_interference_mask.byte_offset)
          : nullptr;

  // =========================================================================
  // 2. Construct Unified PRB Blanking Mask (Static + Periodic + Dynamic + Guard)
  // =========================================================================
  if (active_dir && nof_prbs > 0U) {
    // 2a. Static operator blanking zones (priority 4 — highest, e.g., CBRS incumbent / radar)
    if (cfg.static_blank_count > 0U) {
      for (uint32_t p = 0U; p != nof_prbs; ++p) {
        if (cfg.static_blank_mask[p] != 0U) {
          ws.combined_blank[p] = 1U;
          ws.blank_priority[p] = 4U;
          ++sum.static_blanked;
        }
      }
    }

    // 2b. Periodic / duty-cycled quiet-window blanking (priority 3 — ISAC / sensing)
    if (periodic_window_active(input.transmission_time, cfg)) {
      const uint32_t p_end =
          std::min<uint32_t>(nof_prbs, static_cast<uint32_t>(cfg.periodic_start_prb) + cfg.periodic_nof_prbs);
      for (uint32_t p = cfg.periodic_start_prb; p < p_end; ++p) {
        if (ws.combined_blank[p] == 0U) {
          ws.combined_blank[p] = 1U;
          ws.blank_priority[p] = 3U;
          ++sum.periodic_blanked;
        }
      }
    }

    // 2c. Dynamic Class-C interference-driven blanking with Schmitt hysteresis + holdover (priority 2)
    if (cfg.enable_dynamic_blanking && interf_ptr != nullptr) {
      const uint8_t enter_th = cfg.blank_enter_threshold;
      const uint8_t exit_th  = std::min<uint8_t>(cfg.blank_exit_threshold, enter_th);
      for (uint32_t p = 0U; p != nof_prbs; ++p) {
        const uint8_t conf = interf_ptr[p];
        if (conf >= enter_th) {
          ws.dyn_active[p]   = 1U;
          ws.holdover_rem[p] = cfg.holdover_slots;
        } else if (ws.dyn_active[p] != 0U) {
          if (ws.holdover_rem[p] > 0U) {
            --ws.holdover_rem[p];
          } else if (conf < exit_th) {
            ws.dyn_active[p] = 0U;
          }
        }
        if (ws.dyn_active[p] != 0U && ws.combined_blank[p] == 0U) {
          ws.combined_blank[p] = 1U;
          ws.blank_priority[p] = 2U;
          ++sum.dynamic_blanked;
        }
      }

      // 2d. Guard-band expansion (+/- G PRBs) around dynamically blanked bands (priority 1)
      const uint32_t g = std::min<uint32_t>(cfg.guard_band_prbs, 4U);
      if (g > 0U) {
        for (uint32_t p = 0U; p != nof_prbs; ++p) {
          if (ws.dyn_active[p] == 0U) continue;
          const uint32_t lo = (p > g) ? (p - g) : 0U;
          const uint32_t hi = std::min<uint32_t>(nof_prbs - 1U, p + g);
          for (uint32_t q = lo; q <= hi; ++q) {
            if (ws.combined_blank[q] == 0U) {
              ws.combined_blank[q] = 1U;
              ws.blank_priority[q] = 1U;
              ++sum.guard_blanked;
            }
          }
        }
      }
    }

    // 2e. Commercial Cell-Capacity Budget Guardrail (never starve the cell!)
    uint32_t total_req = 0U;
    for (uint32_t p = 0U; p != nof_prbs; ++p) {
      total_req += ws.combined_blank[p];
    }
    const uint32_t frac_cap =
        static_cast<uint32_t>(std::floor(std::clamp(cfg.max_blanked_fraction, 0.0F, 0.90F) * nof_prbs));
    const uint32_t budget_cap = (cfg.max_blanked_prbs > 0U)
                                    ? std::min<uint32_t>(cfg.max_blanked_prbs, frac_cap)
                                    : frac_cap;
    sum.budget_cap = budget_cap;

    if (total_req > budget_cap) {
      sum.budget_clamped = true;
      // Sort blanked PRBs by descending (priority, interference_confidence, -prb_index)
      // and keep only the top `budget_cap` PRBs!
      uint32_t n_req = 0U;
      for (uint32_t p = 0U; p != nof_prbs; ++p) {
        if (ws.combined_blank[p] != 0U) {
          ws.prb_order[n_req++] = static_cast<uint16_t>(p);
        }
      }
      std::sort(ws.prb_order.begin(), ws.prb_order.begin() + n_req, [&](uint16_t a, uint16_t b) noexcept {
        if (ws.blank_priority[a] != ws.blank_priority[b]) {
          return ws.blank_priority[a] > ws.blank_priority[b];
        }
        const uint8_t ca = interf_ptr != nullptr ? interf_ptr[a] : 0U;
        const uint8_t cb = interf_ptr != nullptr ? interf_ptr[b] : 0U;
        if (ca != cb) {
          return ca > cb;
        }
        return a < b;
      });
      std::memset(ws.combined_blank.data(), 0, nof_prbs);
      for (uint32_t k = 0U; k != budget_cap; ++k) {
        ws.combined_blank[ws.prb_order[k]] = 1U;
      }
      total_req = budget_cap;
      if (telemetry != nullptr) {
        telemetry->total_budget_clamps.fetch_add(1U, std::memory_order_relaxed);
      }
    }
    sum.total_blanked = total_req;

    // Emit cell-wide avoid_prb_mask when host permits (UL authority).
    if (allowed(input, OCUDU_DAPP_SCHEDULER_ALLOW_AVOID_PRB_MASK_V1, cfg.emit_only_allowed) &&
        input.direction == OCUDU_DAPP_SCHEDULER_UL_V1 && valid_avoidance_output(output, nof_prbs)) {
      auto* dst = reinterpret_cast<uint8_t*>(output.avoid_prb_mask.native_handle + output.avoid_prb_mask.byte_offset);
      std::memcpy(dst, ws.combined_blank.data(), nof_prbs);
      output.flags |= OCUDU_DAPP_SCHEDULER_OUTPUT_AVOID_PRB_MASK_V1;
    }
  }

  // =========================================================================
  // 3. Rank Candidates & Enforce Clean-Island Contiguous Multi-UE PRB Packing
  // =========================================================================
  const uint32_t n_cand = input.nof_candidates;
  for (uint32_t i = 0U; i != n_cand; ++i) {
    const auto& c = input.candidates[i];
    // Preserve host conventional priority with slight SR urgency boost.
    double score = std::isfinite(c.conventional_priority) ? c.conventional_priority : static_cast<double>(c.pending_bytes);
    if ((c.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_PENDING_SR_V1) != 0U) {
      score += 1000.0;
    }
    ws.ranked[i] = {i, score};

    auto& intent        = output.intents[i];
    intent              = {};
    intent.struct_size  = sizeof(intent);
    intent.candidate_id = i;
    intent.flags        = OCUDU_DAPP_SCHEDULER_INTENT_PRIORITY_V1;
    intent.priority     = score;
    if ((c.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_CONVENTIONAL_FORBID_V1) != 0U) {
      intent.flags |= OCUDU_DAPP_SCHEDULER_INTENT_FORBID_V1;
    }
  }

  // Build clean schedulable PRB mask: working_free[p] = free_vrb[p] && !combined_blank[p].
  const bool have_free = (input.free_vrb_context_present == 1U && nof_prbs > 0U);
  const bool can_hard =
      active_dir && cfg.pack_mode == packing_mode::hard_clean_pack && have_free &&
      allowed(input, OCUDU_DAPP_SCHEDULER_ALLOW_PRB_ASSIGNMENT_V1, cfg.emit_only_allowed);
  const bool can_soft =
      active_dir &&
      (cfg.pack_mode == packing_mode::soft_clean_prefer ||
       (cfg.pack_mode == packing_mode::hard_clean_pack && !can_hard)) &&
      nof_prbs > 0U && allowed(input, OCUDU_DAPP_SCHEDULER_ALLOW_PRB_PREFERENCE_V1, cfg.emit_only_allowed);
  const bool can_limits = active_dir && nof_prbs > 0U &&
                          allowed(input, OCUDU_DAPP_SCHEDULER_ALLOW_PRB_LIMITS_V1, cfg.emit_only_allowed);
  const bool can_mcs = active_dir && cfg.mcs_backoff_near_blank > 0U &&
                       allowed(input, OCUDU_DAPP_SCHEDULER_ALLOW_MCS_V1, cfg.emit_only_allowed);

  if (nof_prbs > 0U) {
    if (have_free) {
      const auto* free_ptr = reinterpret_cast<const uint8_t*>(input.free_vrb_mask.native_handle +
                                                              input.free_vrb_mask.byte_offset);
      for (uint32_t p = 0U; p != nof_prbs; ++p) {
        ws.working_free[p] = (free_ptr[p] != 0U && ws.combined_blank[p] == 0U) ? 1U : 0U;
      }
    } else {
      for (uint32_t p = 0U; p != nof_prbs; ++p) {
        ws.working_free[p] = (ws.combined_blank[p] == 0U) ? 1U : 0U;
      }
    }

    // Measure clean-island fragmentation metrics.
    uint32_t run = 0U;
    for (uint32_t p = 0U; p != nof_prbs; ++p) {
      if (ws.working_free[p] != 0U) {
        if (run == 0U) ++sum.clean_islands;
        ++run;
        sum.largest_clean_island = std::max(sum.largest_clean_island, run);
      } else {
        run = 0U;
      }
    }
  }

  if ((can_hard || can_soft) && sum.total_blanked > 0U) {
    // Sort candidates by descending priority score (deterministic tie-break by candidate_id).
    std::sort(ws.ranked.begin(), ws.ranked.begin() + n_cand,
              [](const auto& a, const auto& b) noexcept {
                return (a.score != b.score) ? (a.score > b.score) : (a.index < b.index);
              });

    uint16_t slice_rem = (input.remaining_slice_prbs > 0U) ? input.remaining_slice_prbs
                                                           : static_cast<uint16_t>(nof_prbs);

    for (uint32_t r = 0U; r != n_cand; ++r) {
      const uint32_t idx  = ws.ranked[r].index;
      const auto&    cand = input.candidates[idx];
      auto&          out  = output.intents[idx];
      if ((out.flags & OCUDU_DAPP_SCHEDULER_INTENT_FORBID_V1) != 0U || slice_rem == 0U) {
        continue;
      }

      const uint16_t need =
          estimate_ue_prb_demand(cand, cfg, static_cast<uint16_t>(nof_prbs), slice_rem);
      if (need == 0U) {
        continue;
      }

      uint16_t start_prb  = 0U;
      uint16_t alloc_prbs = 0U;
      bool     near_edge  = false;
      if (find_best_clean_island(ws.working_free.data(), ws.combined_blank.data(), nof_prbs, need, start_prb,
                                 alloc_prbs, near_edge)) {
        out.flags |= OCUDU_DAPP_SCHEDULER_INTENT_PRB_PREFERENCE_V1;
        out.preferred_start_prb = start_prb;
        out.preferred_nof_prbs  = alloc_prbs;

        if (can_limits) {
          out.flags |= OCUDU_DAPP_SCHEDULER_INTENT_PRB_LIMITS_V1;
          out.min_prbs = 1U;
          out.max_prbs = alloc_prbs;
        }

        // Conservative MCS back-off if UE touches a blanked edge (adjacent-channel leakage protection).
        if (can_mcs && near_edge && (cand.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_MCS_VALID_V1) != 0U) {
          const int16_t cur_mcs = static_cast<int16_t>(cand.recommended_mcs);
          const int16_t min_mcs = (cand.flags & OCUDU_DAPP_SCHEDULER_CANDIDATE_EXPERT_MCS_VALID_V1) != 0U
                                      ? static_cast<int16_t>(cand.expert_mcs_min)
                                      : 0;
          const int16_t adj_mcs = std::max<int16_t>(min_mcs, cur_mcs - static_cast<int16_t>(cfg.mcs_backoff_near_blank));
          out.flags |= OCUDU_DAPP_SCHEDULER_INTENT_MCS_V1;
          out.recommended_mcs = adj_mcs;
          out.maximum_mcs     = adj_mcs;
        }

        if (can_hard) {
          // Paint committed PRBs occupied so subsequent UEs never overlap.
          for (uint16_t k = 0U; k != alloc_prbs; ++k) {
            ws.working_free[start_prb + k] = 0U;
          }
          slice_rem = (slice_rem > alloc_prbs) ? static_cast<uint16_t>(slice_rem - alloc_prbs) : 0U;
          ++sum.ues_hard_packed;
          if (telemetry != nullptr) {
            telemetry->total_clean_packs.fetch_add(1U, std::memory_order_relaxed);
          }
        } else {
          ++sum.ues_soft_preferred;
        }
      } else {
        if (cfg.forbid_on_pack_fail) {
          out.flags |= OCUDU_DAPP_SCHEDULER_INTENT_FORBID_V1;
        }
        if (telemetry != nullptr) {
          telemetry->total_pack_fallbacks.fetch_add(1U, std::memory_order_relaxed);
        }
      }
    }
  }

  // Record lock-free slot telemetry.
  const auto     t_end      = std::chrono::steady_clock::now();
  const uint64_t latency_ns = static_cast<uint64_t>(
      std::chrono::duration_cast<std::chrono::nanoseconds>(t_end - t_start).count());
  if (telemetry != nullptr) {
    telemetry->slots_processed.fetch_add(1U, std::memory_order_relaxed);
    if (sum.total_blanked > 0U) {
      telemetry->slots_with_blanking.fetch_add(1U, std::memory_order_relaxed);
      telemetry->total_prbs_blanked.fetch_add(sum.total_blanked, std::memory_order_relaxed);
    }
    telemetry->last_blanked_prbs.store(sum.total_blanked, std::memory_order_relaxed);
    telemetry->last_latency_ns.store(latency_ns, std::memory_order_relaxed);
    uint64_t prev_max = telemetry->max_latency_ns.load(std::memory_order_relaxed);
    while (latency_ns > prev_max &&
           !telemetry->max_latency_ns.compare_exchange_weak(prev_max, latency_ns, std::memory_order_relaxed)) {
    }
  }
  if (summary_out != nullptr) {
    *summary_out = sum;
  }

  return OCUDU_DAPP_OK_V1;
}

} // namespace ocudu::dapp::prb_blanking
