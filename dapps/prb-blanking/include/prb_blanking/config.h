// SPDX-License-Identifier: BSD-3-Clause-Clear
// Commercial Real-Time PRB Blanking dApp for OCUDU (Class-B Scheduler Control)
//
// Runtime configuration (E3 / ocudu-dappctl hot-swappable via package_config).
// Supports:
//   - Dynamic interference-driven PRB blanking (Schmitt hysteresis + holdover + guard bands)
//   - Static operator blanking zones (CBRS incumbents, radar notches, guard zones)
//   - Periodic slot-synchronized quiet-window blanking (ISAC / sensing / coexistence)
//   - Clean-island multi-UE contiguous PRB packing (UL and DL blanking enforcement)
//   - Operator capacity guardrails (max_blanked_prbs & max_blanked_fraction)

#pragma once

#include <array>
#include <atomic>
#include <cstdint>
#include <mutex>

namespace ocudu::dapp::prb_blanking {

/// Maximum 3GPP NR carrier width in PRBs (FR1/FR2).
inline constexpr uint32_t kMaxNrPrbs        = 275U;
inline constexpr uint32_t kMaxRangeStrBytes = 192U;

/// Direction(s) on which PRB blanking is enforced.
enum class blank_direction : uint32_t {
  ul_only = 0, ///< Apply blanking on UL scheduling opportunities only (default).
  dl_only = 1, ///< Apply blanking on DL scheduling opportunities only (via clean-island packing).
  both    = 2, ///< Apply blanking on both UL (avoid_prb_mask + packing) and DL (clean-island packing).
};

/// How the dApp enforces PRB blanking on UE resource allocations.
enum class packing_mode : uint32_t {
  /// Emit cell-wide avoid_prb_mask only (UL); preserve host conventional UE packing.
  avoid_mask_only = 0,
  /// Emit avoid_prb_mask + emit soft PRB_PREFERENCE intents pointing UEs at clean unblanked islands.
  soft_clean_prefer = 1,
  /// Emit avoid_prb_mask + deterministic non-overlapping hard PRB_ASSIGNMENT strictly in clean islands (UL & DL).
  hard_clean_pack = 2,
};

/// Immutable configuration snapshot copied once per slot on the Class-B hot path.
struct runtime_config {
  blank_direction direction{blank_direction::ul_only};
  packing_mode    pack_mode{packing_mode::hard_clean_pack};

  // --- Dynamic interference-driven blanking (consumes Class-C interference map 0..255) ---
  bool     enable_dynamic_blanking{true};
  uint8_t  blank_enter_threshold{96U}; ///< Enter blanked state when confidence >= enter_threshold (0..255).
  uint8_t  blank_exit_threshold{48U};  ///< Exit blanked state when confidence < exit_threshold (hysteresis).
  uint16_t holdover_slots{4U};         ///< Minimum slots a dynamically blanked PRB stays blanked after drop.
  uint8_t  guard_band_prbs{1U};        ///< Expand +/- guard PRBs around detected jammed bands (0..4).

  // --- Static operator blanking zones (e.g., "0-3,24-27,48-50") ---
  char                           static_ranges_str[kMaxRangeStrBytes]{};
  std::array<uint8_t, kMaxNrPrbs> static_blank_mask{};
  uint32_t                       static_blank_count{0U};

  // --- Periodic / duty-cycled quiet-window blanking (synchronized to transmission_time SFN/slot) ---
  bool     enable_periodic_blanking{false};
  uint16_t periodic_period_slots{20U};   ///< Repeat period in slots (e.g., 20 slots = 10 ms at 30 kHz SCS).
  uint16_t periodic_duration_slots{1U};  ///< Consecutive blanked slots per period.
  uint16_t periodic_start_prb{0U};       ///< First PRB of periodic quiet window.
  uint16_t periodic_nof_prbs{4U};        ///< Width in PRBs of periodic quiet window.

  // --- Commercial cell-capacity safety guardrails ---
  uint16_t max_blanked_prbs{64U};       ///< Hard cap on blanked PRBs per slot (0 = unlimited up to fraction).
  float    max_blanked_fraction{0.50F}; ///< Hard cap as fraction of cell_nof_prbs in [0.0, 0.90].

  // --- Clean-island packing & link adaptation safety ---
  uint8_t assumed_data_symbols{12U}; ///< Data OFDM symbols per slot for PRB demand sizing.
  float   bytes_per_re_scale{0.85F}; ///< Overhead scaling factor for PRB demand estimation.
  uint8_t mcs_backoff_near_blank{1U}; ///< Conservative MCS reduction when UE touches a blanked edge (0..6).
  bool    forbid_on_pack_fail{false}; ///< Mark FORBID if no clean island fits UE; false falls back to soft/host.
  bool    emit_only_allowed{true};    ///< Strictly gate every output intent bit by input.allowed_output_flags.
};

/// Parse a comma-separated PRB range specification such as "" or "0-3,24-27,48" into a
/// static_blank_mask[0..kMaxNrPrbs-1]. Returns false on malformed syntax or out-of-range PRB >= 275.
bool parse_static_prb_ranges(const char* text, std::array<uint8_t, kMaxNrPrbs>& mask_out,
                             uint32_t& count_out) noexcept;

const char* direction_to_string(blank_direction d) noexcept;
bool        parse_blank_direction(const char* text, blank_direction& out) noexcept;

const char* pack_mode_to_string(packing_mode m) noexcept;
bool        parse_pack_mode(const char* text, packing_mode& out) noexcept;

/// Live lock-free telemetry counters exposed to E3 / diagnostics.
struct telemetry_counters {
  std::atomic<uint64_t> slots_processed{0};
  std::atomic<uint64_t> slots_with_blanking{0};
  std::atomic<uint64_t> total_prbs_blanked{0};
  std::atomic<uint64_t> total_budget_clamps{0};
  std::atomic<uint64_t> total_clean_packs{0};
  std::atomic<uint64_t> total_pack_fallbacks{0};
  std::atomic<uint64_t> last_blanked_prbs{0};
  std::atomic<uint64_t> last_latency_ns{0};
  std::atomic<uint64_t> max_latency_ns{0};
};

/// Shared instance state across all scheduler worker lanes and E3 management.
struct prb_blanking_shared_state {
  mutable std::mutex config_mutex;
  runtime_config     config{};
  telemetry_counters telemetry{};

  runtime_config snapshot() const noexcept
  {
    std::lock_guard<std::mutex> lock(config_mutex);
    return config;
  }

  void update(const runtime_config& next) noexcept
  {
    std::lock_guard<std::mutex> lock(config_mutex);
    config = next;
  }
};

} // namespace ocudu::dapp::prb_blanking
