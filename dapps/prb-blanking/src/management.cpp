// SPDX-License-Identifier: BSD-3-Clause-Clear
// E3 / ocudu-dappctl Package Configuration Management for Class-B PRB Blanking dApp
//
// Uses DeepSig OCUDU dApp SDK shared package_config core (make_config_management).
// Supports atomic dry-run validation, optimistic generation CAS, and live hot-swap
// of static blanking zones, hysteresis thresholds, guard bands, holdover, periodic
// quiet windows, budget caps, direction, and packing modes.

#include "prb_blanking/config.h"
#include "ocudu_dapp_sdk/package_config.h"
#include <algorithm>
#include <cmath>
#include <cstring>

using namespace ocudu::dapp::package_config;

namespace ocudu::dapp::prb_blanking {

prb_blanking_shared_state* shared_state_from_instance_ptr(void* instance_ptr) noexcept;

namespace {

prb_blanking_shared_state& fallback_state() noexcept
{
  static prb_blanking_shared_state s{};
  return s;
}

prb_blanking_shared_state& state_for(void* inst) noexcept
{
  if (auto* st = shared_state_from_instance_ptr(inst); st != nullptr) {
    return *st;
  }
  return fallback_state();
}

struct update_scratch {
  runtime_config cfg{};
  bool           dirty{false};
};

void begin_update(void* inst, void* scratch) noexcept
{
  auto* u  = static_cast<update_scratch*>(scratch);
  u->cfg   = state_for(inst).snapshot();
  u->dirty = false;
}

ocudu_dapp_status_v1 validate_update(void*, void* scratch) noexcept
{
  const auto& c = static_cast<const update_scratch*>(scratch)->cfg;
  if (c.blank_exit_threshold > c.blank_enter_threshold) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.guard_band_prbs > 4U || c.holdover_slots > 2000U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (!std::isfinite(c.max_blanked_fraction) || c.max_blanked_fraction < 0.0F || c.max_blanked_fraction > 0.90F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.max_blanked_prbs > kMaxNrPrbs) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.periodic_period_slots == 0U || c.periodic_duration_slots > c.periodic_period_slots ||
      static_cast<uint32_t>(c.periodic_start_prb) + c.periodic_nof_prbs > kMaxNrPrbs) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.assumed_data_symbols < 1U || c.assumed_data_symbols > 14U || !std::isfinite(c.bytes_per_re_scale) ||
      c.bytes_per_re_scale < 0.1F || c.bytes_per_re_scale > 4.0F || c.mcs_backoff_near_blank > 6U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 commit_update(void* inst, void* scratch) noexcept
{
  const auto* u = static_cast<const update_scratch*>(scratch);
  if (u->dirty) {
    state_for(inst).update(u->cfg);
  }
  return OCUDU_DAPP_OK_V1;
}

// Thread-local string return buffer for live static_blank_ranges readback.
thread_local char g_ranges_readback[kMaxRangeStrBytes]{};

ocudu_dapp_status_v1 get_direction(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_string(direction_to_string(state_for(inst).snapshot().direction));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_direction(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  char buf[32]{};
  if (!parse_string(*in, buf, sizeof(buf))) return OCUDU_DAPP_INVALID_INPUT_V1;
  auto* u = static_cast<update_scratch*>(scratch);
  if (!parse_blank_direction(buf, u->cfg.direction)) return OCUDU_DAPP_INVALID_INPUT_V1;
  u->dirty = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_pack_mode(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_string(pack_mode_to_string(state_for(inst).snapshot().pack_mode));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_pack_mode(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  char buf[48]{};
  if (!parse_string(*in, buf, sizeof(buf))) return OCUDU_DAPP_INVALID_INPUT_V1;
  auto* u = static_cast<update_scratch*>(scratch);
  if (!parse_pack_mode(buf, u->cfg.pack_mode)) return OCUDU_DAPP_INVALID_INPUT_V1;
  u->dirty = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_static_ranges(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  const auto snap = state_for(inst).snapshot();
  std::strncpy(g_ranges_readback, snap.static_ranges_str, sizeof(g_ranges_readback) - 1U);
  g_ranges_readback[sizeof(g_ranges_readback) - 1U] = '\0';
  *out = value_string(g_ranges_readback);
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_static_ranges(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  char buf[kMaxRangeStrBytes]{};
  if (!parse_string(*in, buf, sizeof(buf))) return OCUDU_DAPP_INVALID_INPUT_V1;
  auto*                           u = static_cast<update_scratch*>(scratch);
  std::array<uint8_t, kMaxNrPrbs> mask{};
  uint32_t                        cnt = 0U;
  if (!parse_static_prb_ranges(buf, mask, cnt)) return OCUDU_DAPP_INVALID_INPUT_V1;
  std::strncpy(u->cfg.static_ranges_str, buf, sizeof(u->cfg.static_ranges_str) - 1U);
  u->cfg.static_ranges_str[sizeof(u->cfg.static_ranges_str) - 1U] = '\0';
  u->cfg.static_blank_mask                                        = mask;
  u->cfg.static_blank_count                                       = cnt;
  u->dirty                                                        = true;
  return OCUDU_DAPP_OK_V1;
}

#define DEFINE_BOOL_KNOB(NAME, FIELD)                                                                                  \
  ocudu_dapp_status_v1 get_##NAME(void* inst, ocudu_dapp_value_v1* out) noexcept                                       \
  {                                                                                                                    \
    *out = value_bool(state_for(inst).snapshot().FIELD);                                                               \
    return OCUDU_DAPP_OK_V1;                                                                                           \
  }                                                                                                                    \
  ocudu_dapp_status_v1 stage_##NAME(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept                      \
  {                                                                                                                    \
    bool v = false;                                                                                                    \
    if (!parse_bool(*in, v)) return OCUDU_DAPP_INVALID_INPUT_V1;                                                       \
    auto* u         = static_cast<update_scratch*>(scratch);                                                           \
    u->cfg.FIELD    = v;                                                                                               \
    u->dirty        = true;                                                                                            \
    return OCUDU_DAPP_OK_V1;                                                                                           \
  }

#define DEFINE_NUM_KNOB(NAME, FIELD, TYPE)                                                                             \
  ocudu_dapp_status_v1 get_##NAME(void* inst, ocudu_dapp_value_v1* out) noexcept                                       \
  {                                                                                                                    \
    *out = value_double(static_cast<double>(state_for(inst).snapshot().FIELD));                                        \
    return OCUDU_DAPP_OK_V1;                                                                                           \
  }                                                                                                                    \
  ocudu_dapp_status_v1 stage_##NAME(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept                      \
  {                                                                                                                    \
    double v = 0.0;                                                                                                    \
    if (!parse_double(*in, v) || !std::isfinite(v) || v < 0.0) return OCUDU_DAPP_INVALID_INPUT_V1;                     \
    auto* u      = static_cast<update_scratch*>(scratch);                                                              \
    u->cfg.FIELD = static_cast<TYPE>(v);                                                                               \
    u->dirty     = true;                                                                                               \
    return OCUDU_DAPP_OK_V1;                                                                                           \
  }

DEFINE_BOOL_KNOB(dyn_blank, enable_dynamic_blanking)
DEFINE_NUM_KNOB(enter_th, blank_enter_threshold, uint8_t)
DEFINE_NUM_KNOB(exit_th, blank_exit_threshold, uint8_t)
DEFINE_NUM_KNOB(holdover, holdover_slots, uint16_t)
DEFINE_NUM_KNOB(guard_band, guard_band_prbs, uint8_t)
DEFINE_BOOL_KNOB(periodic_en, enable_periodic_blanking)
DEFINE_NUM_KNOB(periodic_period, periodic_period_slots, uint16_t)
DEFINE_NUM_KNOB(periodic_dur, periodic_duration_slots, uint16_t)
DEFINE_NUM_KNOB(periodic_start, periodic_start_prb, uint16_t)
DEFINE_NUM_KNOB(periodic_nof, periodic_nof_prbs, uint16_t)
DEFINE_NUM_KNOB(max_prbs, max_blanked_prbs, uint16_t)
DEFINE_NUM_KNOB(max_frac, max_blanked_fraction, float)
DEFINE_NUM_KNOB(mcs_backoff, mcs_backoff_near_blank, uint8_t)
DEFINE_BOOL_KNOB(forbid_fail, forbid_on_pack_fail)
DEFINE_BOOL_KNOB(emit_allowed, emit_only_allowed)

#undef DEFINE_BOOL_KNOB
#undef DEFINE_NUM_KNOB

const char* const kStaticAliases[] = {"blank_zones", "static_zones", nullptr};
const char* const kDirAliases[]    = {"direction", nullptr};
const char* const kPackAliases[]   = {"pack_mode", nullptr};

const config_key kKeys[] = {
    instance_enabled_key("Enable Class-B PRB blanking (false => host bypasses to conventional scheduler)"),
    string_key("blank_direction", "Direction to enforce PRB blanking: ul | dl | both", get_direction, stage_direction,
               0, kDirAliases),
    string_key("packing_mode", "Allocation policy: avoid_mask_only | soft_clean_prefer | hard_clean_pack",
               get_pack_mode, stage_pack_mode, 0, kPackAliases),
    string_key("static_blank_ranges", "Comma-separated PRB blank zones, e.g. '0-3,24-27,48-50' (empty = none)",
               get_static_ranges, stage_static_ranges, 0, kStaticAliases),
    bool_key("enable_dynamic_blanking", "Blank PRBs dynamically from Class-C interference map", true, get_dyn_blank,
             stage_dyn_blank),
    double_key("blank_enter_threshold", "Schmitt trigger enter confidence threshold (0..255)", 96.0, 1.0, 255.0,
               get_enter_th, stage_enter_th),
    double_key("blank_exit_threshold", "Schmitt trigger exit confidence threshold (0..255, <= enter)", 48.0, 0.0,
               255.0, get_exit_th, stage_exit_th),
    double_key("holdover_slots", "Slots to keep a dynamically blanked PRB blanked after interference clears", 4.0, 0.0,
               2000.0, get_holdover, stage_holdover),
    double_key("guard_band_prbs", "Guard-band PRBs added on each side of dynamically jammed PRBs (0..4)", 1.0, 0.0,
               4.0, get_guard_band, stage_guard_band),
    bool_key("enable_periodic_blanking", "Enable SFN/slot-synchronized periodic quiet-window blanking", false,
             get_periodic_en, stage_periodic_en),
    double_key("periodic_period_slots", "Periodic blanking repeat interval in slots", 20.0, 1.0, 20480.0,
               get_periodic_period, stage_periodic_period),
    double_key("periodic_duration_slots", "Consecutive blanked slots per periodic window", 1.0, 1.0, 1024.0,
               get_periodic_dur, stage_periodic_dur),
    double_key("periodic_start_prb", "First PRB of periodic quiet window", 0.0, 0.0, 274.0, get_periodic_start,
               stage_periodic_start),
    double_key("periodic_nof_prbs", "Width in PRBs of periodic quiet window", 4.0, 0.0, 275.0, get_periodic_nof,
               stage_periodic_nof),
    double_key("max_blanked_prbs", "Hard capacity guardrail: max blanked PRBs per slot (0 = fraction cap only)", 64.0,
               0.0, 275.0, get_max_prbs, stage_max_prbs),
    double_key("max_blanked_fraction", "Hard capacity guardrail: max fraction of cell PRBs blanked (0..0.9)", 0.50,
               0.0, 0.90, get_max_frac, stage_max_frac),
    double_key("mcs_backoff_near_blank", "MCS back-off steps when UE grant touches a blanked PRB edge (0..6)", 1.0,
               0.0, 6.0, get_mcs_backoff, stage_mcs_backoff),
    bool_key("forbid_on_pack_fail", "Emit FORBID if no clean PRB island fits UE", false, get_forbid_fail,
             stage_forbid_fail),
    bool_key("emit_only_allowed", "Strictly gate output intents by host allowed_output_flags", true, get_emit_allowed,
             stage_emit_allowed),
};

const config_schema kSchema{
    kKeys,
    static_cast<uint32_t>(sizeof(kKeys) / sizeof(kKeys[0])),
    sizeof(update_scratch),
    begin_update,
    validate_update,
    commit_update,
};

} // namespace

const ocudu_dapp_management_v1& prb_blanking_management_api() noexcept
{
  static const ocudu_dapp_management_v1& api = make_config_management(kSchema);
  return api;
}

} // namespace ocudu::dapp::prb_blanking
