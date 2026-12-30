// SPDX-License-Identifier: BSD-3-Clause-Clear
// E3 / ocudu-dappctl Package Configuration Management for Beam Nulling & IRC dApp
//
// Uses DeepSig OCUDU dApp SDK shared package_config core (make_config_management).
// Supports atomic dry-run validation, generation-guarded CAS updates, and live
// hot-swapping between Hybrid FCME+Fast-MVDR, Fast MVDR, FCME-only, and Conventional MMSE.

#include "beam_nulling_irc/config.h"
#include "beam_nulling_irc/pusch_beam_nulling_pipeline.h"
#include "ocudu_dapp_sdk/package_config.h"
#include <algorithm>
#include <cmath>
#include <cstring>
#include <mutex>

using namespace ocudu::dapp::package_config;

namespace ocudu::dapp::beam_nulling {

bool parse_algorithm_mode(const char* text, algorithm_mode& out) noexcept
{
  if (text == nullptr) {
    return false;
  }
  if (std::strcmp(text, "hybrid_fcme_fast_mvdr") == 0 || std::strcmp(text, "hybrid") == 0) {
    out = algorithm_mode::hybrid_fcme_fast_mvdr;
    return true;
  }
  if (std::strcmp(text, "fast_mvdr") == 0 || std::strcmp(text, "mvdr") == 0 || std::strcmp(text, "mmse_irc") == 0) {
    out = algorithm_mode::fast_mvdr;
    return true;
  }
  if (std::strcmp(text, "fcme_excision") == 0 || std::strcmp(text, "fcme") == 0) {
    out = algorithm_mode::fcme_excision;
    return true;
  }
  if (std::strcmp(text, "conventional_mmse") == 0 || std::strcmp(text, "conventional") == 0 ||
      std::strcmp(text, "mmse") == 0) {
    out = algorithm_mode::conventional_mmse;
    return true;
  }
  return false;
}

bool parse_shrinkage_mode(const char* text, shrinkage_mode& out) noexcept
{
  if (text == nullptr) {
    return false;
  }
  if (std::strcmp(text, "oas") == 0 || std::strcmp(text, "oas_analytical") == 0) {
    out = shrinkage_mode::oas_analytical;
    return true;
  }
  if (std::strcmp(text, "fixed") == 0 || std::strcmp(text, "fixed_diagonal_loading") == 0) {
    out = shrinkage_mode::fixed_diagonal_loading;
    return true;
  }
  if (std::strcmp(text, "none") == 0 || std::strcmp(text, "smi") == 0) {
    out = shrinkage_mode::none_smi;
    return true;
  }
  return false;
}

// Forward declarations from module_support.cpp to retrieve instance-owned shared state.
beam_nulling_shared_state* shared_state_from_instance_ptr(void* instance_ptr) noexcept;

namespace {

// Fallback default store when called on a detached context.
atomic_config_store& fallback_store() noexcept
{
  static atomic_config_store s{};
  return s;
}

atomic_config_store& store_for(void* instance_ptr) noexcept
{
  if (auto* st = shared_state_from_instance_ptr(instance_ptr); st != nullptr) {
    return st->config;
  }
  return fallback_store();
}

struct update_scratch {
  runtime_config cfg{};
  bool           dirty{false};
};

void begin_update(void* instance_ptr, void* scratch) noexcept
{
  auto* u  = static_cast<update_scratch*>(scratch);
  u->cfg   = store_for(instance_ptr).load();
  u->dirty = false;
}

ocudu_dapp_status_v1 validate_update(void*, void* scratch) noexcept
{
  const auto& c = static_cast<const update_scratch*>(scratch)->cfg;
  if (!std::isfinite(c.fcme_pfa) || c.fcme_pfa < 1.0e-6F || c.fcme_pfa > 0.20F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (!std::isfinite(c.fcme_init_fraction) || c.fcme_init_fraction < 0.05F || c.fcme_init_fraction > 0.60F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.fcme_max_iters < 1U || c.fcme_max_iters > 32U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.prg_size_prbs < 1U || c.prg_size_prbs > 16U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (!std::isfinite(c.diagonal_loading_floor) || c.diagonal_loading_floor < 1.0e-7F ||
      c.diagonal_loading_floor > 1.0F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (!std::isfinite(c.temporal_forgetting) || c.temporal_forgetting < 0.0F || c.temporal_forgetting > 0.95F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (c.smw_rank_limit < 1U || c.smw_rank_limit > kMaxSmwRank) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (!std::isfinite(c.excision_inr_threshold) || c.excision_inr_threshold < 1.0F ||
      c.excision_inr_threshold > 1000.0F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 commit_update(void* instance_ptr, void* scratch) noexcept
{
  const auto* u = static_cast<const update_scratch*>(scratch);
  if (u->dirty) {
    store_for(instance_ptr).store(u->cfg);
  }
  return OCUDU_DAPP_OK_V1;
}

// --- Getters & Stagers ---
ocudu_dapp_status_v1 get_mode(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_string(mode_to_string(store_for(inst).load().mode));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_mode(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  char buf[64]{};
  if (!parse_string(*in, buf, sizeof(buf))) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u = static_cast<update_scratch*>(scratch);
  if (!parse_algorithm_mode(buf, u->cfg.mode)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  u->dirty = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_shrinkage(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_string(shrinkage_to_string(store_for(inst).load().shrinkage));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_shrinkage(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  char buf[64]{};
  if (!parse_string(*in, buf, sizeof(buf))) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u = static_cast<update_scratch*>(scratch);
  if (!parse_shrinkage_mode(buf, u->cfg.shrinkage)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  u->dirty = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_fcme_pfa(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().fcme_pfa));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_fcme_pfa(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u          = static_cast<update_scratch*>(scratch);
  u->cfg.fcme_pfa  = static_cast<float>(v);
  u->dirty         = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_fcme_init(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().fcme_init_fraction));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_fcme_init(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                   = static_cast<update_scratch*>(scratch);
  u->cfg.fcme_init_fraction = static_cast<float>(v);
  u->dirty                  = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_prg_size(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().prg_size_prbs));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_prg_size(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v) || v < 1.0 || v > 16.0) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u              = static_cast<update_scratch*>(scratch);
  u->cfg.prg_size_prbs = static_cast<uint32_t>(std::lrint(v));
  u->dirty             = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_diag_load(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().diagonal_loading_floor));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_diag_load(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                       = static_cast<update_scratch*>(scratch);
  u->cfg.diagonal_loading_floor = static_cast<float>(v);
  u->dirty                      = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_forgetting(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().temporal_forgetting));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_forgetting(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                    = static_cast<update_scratch*>(scratch);
  u->cfg.temporal_forgetting = static_cast<float>(v);
  u->dirty                   = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_smw_rank(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().smw_rank_limit));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_smw_rank(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v) || v < 1.0 || v > static_cast<double>(kMaxSmwRank)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u               = static_cast<update_scratch*>(scratch);
  u->cfg.smw_rank_limit = static_cast<uint32_t>(std::lrint(v));
  u->dirty              = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_llr_excision(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_bool(store_for(inst).load().enable_llr_excision);
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_llr_excision(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  bool v = true;
  if (!parse_bool(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                    = static_cast<update_scratch*>(scratch);
  u->cfg.enable_llr_excision = v;
  u->dirty                   = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_excision_inr(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(store_for(inst).load().excision_inr_threshold));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_excision_inr(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                       = static_cast<update_scratch*>(scratch);
  u->cfg.excision_inr_threshold = static_cast<float>(v);
  u->dirty                      = true;
  return OCUDU_DAPP_OK_V1;
}

const char* const kModeAliases[]      = {"mode", nullptr};
const char* const kShrinkageAliases[] = {"shrinkage", nullptr};

const config_key kKeys[] = {
    instance_enabled_key("Enable inline Class-A beam nulling & IRC (false => host bypasses to conventional PHY)"),
    string_key("algorithm_mode",
               "Algorithm mode: hybrid_fcme_fast_mvdr | fast_mvdr | fcme_excision | conventional_mmse", get_mode,
               stage_mode, 0, kModeAliases),
    string_key("shrinkage_mode", "Covariance regularization: oas | fixed | none", get_shrinkage, stage_shrinkage, 0,
               kShrinkageAliases),
    double_key("fcme_pfa", "FCME target false-alarm probability P_FA", 1.0e-3, 1.0e-6, 0.20, get_fcme_pfa,
               stage_fcme_pfa),
    double_key("fcme_init_fraction", "FCME initial clean quantile fraction", 0.25, 0.05, 0.60, get_fcme_init,
               stage_fcme_init),
    double_key("prg_size_prbs", "Subband PRG width (in PRBs) for spatial covariance estimation", 4.0, 1.0, 16.0,
               get_prg_size, stage_prg_size),
    double_key("diagonal_loading_floor", "Minimum fractional diagonal loading floor (or fixed rho)", 1.0e-4, 1.0e-7,
               1.0, get_diag_load, stage_diag_load),
    double_key("temporal_forgetting", "Cross-slot EWMA covariance forgetting beta (0 = stateless)", 0.0, 0.0, 0.95,
               get_forgetting, stage_forgetting),
    double_key("smw_rank_limit", "Maximum interference eigen-modes K for Massive MIMO SMW solver (Nr > 8)", 4.0, 1.0,
               static_cast<double>(kMaxSmwRank), get_smw_rank, stage_smw_rank),
    bool_key("enable_llr_excision", "Enable FCME soft LLR de-weighting when spatial DoFs are saturated", true,
             get_llr_excision, stage_llr_excision),
    double_key("excision_inr_threshold", "Residual INR threshold (linear) for FCME LLR excision", 10.0, 1.0, 1000.0,
               get_excision_inr, stage_excision_inr),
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

const ocudu_dapp_management_v1& beam_nulling_management_api() noexcept
{
  static const ocudu_dapp_management_v1& api = make_config_management(kSchema);
  return api;
}

} // namespace ocudu::dapp::beam_nulling
