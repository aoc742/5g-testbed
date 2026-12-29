// SPDX-License-Identifier: BSD-3-Clause-Clear
// E3 Package Config Management for Class-C FCME Spectrum Guardian dApp

#include "beam_nulling_irc/spectrum_fcme_guardian.h"
#include "ocudu_dapp_sdk/package_config.h"
#include <cmath>

using namespace ocudu::dapp::package_config;

namespace ocudu::dapp::beam_nulling {

spectrum_guardian_store* spectrum_store_from_instance(void* inst) noexcept;

namespace {

spectrum_guardian_store& fallback_spec_store() noexcept
{
  static spectrum_guardian_store s{};
  return s;
}

spectrum_guardian_store& spec_store(void* inst) noexcept
{
  if (auto* st = spectrum_store_from_instance(inst); st != nullptr) {
    return *st;
  }
  return fallback_spec_store();
}

struct spec_scratch {
  spectrum_guardian_config cfg{};
  bool                     dirty{false};
};

void begin_spec(void* inst, void* scratch) noexcept
{
  auto* u  = static_cast<spec_scratch*>(scratch);
  u->cfg   = spec_store(inst).load();
  u->dirty = false;
}

ocudu_dapp_status_v1 validate_spec(void*, void* scratch) noexcept
{
  const auto& c = static_cast<const spec_scratch*>(scratch)->cfg;
  if (!std::isfinite(c.fcme_pfa) || c.fcme_pfa < 1.0e-6F || c.fcme_pfa > 0.20F ||
      !std::isfinite(c.fcme_init_fraction) || c.fcme_init_fraction < 0.05F || c.fcme_init_fraction > 0.60F ||
      !std::isfinite(c.spatial_corr_weight) || c.spatial_corr_weight < 0.0F || c.spatial_corr_weight > 1.0F) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 commit_spec(void* inst, void* scratch) noexcept
{
  const auto* u = static_cast<const spec_scratch*>(scratch);
  if (u->dirty) {
    auto& st = spec_store(inst);
    st.fcme_pfa.store(u->cfg.fcme_pfa, std::memory_order_relaxed);
    st.fcme_init_fraction.store(u->cfg.fcme_init_fraction, std::memory_order_relaxed);
    st.spatial_corr_weight.store(u->cfg.spatial_corr_weight, std::memory_order_relaxed);
    st.emit_quiet_intents.store(u->cfg.emit_quiet_intents, std::memory_order_relaxed);
  }
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_pfa(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(spec_store(inst).load().fcme_pfa));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_pfa(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u          = static_cast<spec_scratch*>(scratch);
  u->cfg.fcme_pfa  = static_cast<float>(v);
  u->dirty         = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_spatial_w(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_double(static_cast<double>(spec_store(inst).load().spatial_corr_weight));
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_spatial_w(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  double v = 0.0;
  if (!parse_double(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                    = static_cast<spec_scratch*>(scratch);
  u->cfg.spatial_corr_weight = static_cast<float>(v);
  u->dirty                   = true;
  return OCUDU_DAPP_OK_V1;
}

ocudu_dapp_status_v1 get_quiet(void* inst, ocudu_dapp_value_v1* out) noexcept
{
  *out = value_bool(spec_store(inst).load().emit_quiet_intents);
  return OCUDU_DAPP_OK_V1;
}
ocudu_dapp_status_v1 stage_quiet(void*, const ocudu_dapp_value_v1* in, void* scratch) noexcept
{
  bool v = true;
  if (!parse_bool(*in, v)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  auto* u                   = static_cast<spec_scratch*>(scratch);
  u->cfg.emit_quiet_intents = v;
  u->dirty                  = true;
  return OCUDU_DAPP_OK_V1;
}

const config_key kSpecKeys[] = {
    instance_enabled_key("Enable Class-C FCME + spatial coherence spectrum sensing"),
    double_key("fcme_pfa", "FCME false-alarm probability P_FA", 1.0e-3, 1.0e-6, 0.20, get_pfa, stage_pfa),
    double_key("spatial_corr_weight", "Fusion weight for multi-antenna spatial coherence detector", 0.35, 0.0, 1.0,
               get_spatial_w, stage_spatial_w),
    bool_key("emit_quiet_intents", "Request bounded quiet windows when persistent jamming is detected", true,
             get_quiet, stage_quiet),
};

const config_schema kSpecSchema{
    kSpecKeys,
    static_cast<uint32_t>(sizeof(kSpecKeys) / sizeof(kSpecKeys[0])),
    sizeof(spec_scratch),
    begin_spec,
    validate_spec,
    commit_spec,
};

} // namespace

const ocudu_dapp_management_v1& spectrum_guardian_management_api() noexcept
{
  static const ocudu_dapp_management_v1& api = make_config_management(kSpecSchema);
  return api;
}

} // namespace ocudu::dapp::beam_nulling
