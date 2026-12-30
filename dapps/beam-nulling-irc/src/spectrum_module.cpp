// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-C FCME + Spatial Coherence Spectrum Guardian dApp Module
//
// Implements OCUDU_DAPP_INTERFACE_SPECTRUM_V1 (0x00010001):
//   - Non-blocking asynchronous UL resource grid observer
//   - Publishes per-PRB interference maps to OCUDU scheduler (PRB avoidance)
//   - Issues operator-bounded quiet-period intents via spectrum_quiet_authority

#include "beam_nulling_irc/spectrum_fcme_guardian.h"
#include "ocudu/dapp/use_cases/v1/coordination.h"
#include "ocudu/dapp/use_cases/v1/spectrum.h"
#include "ocudu_dapp_sdk/module_support.h"
#include "ocudu_dapp_sdk/reference_spectrum_policy.h"
#include <algorithm>
#include <array>

namespace ocudu::dapp::beam_nulling {
const ocudu_dapp_management_v1& spectrum_guardian_management_api() noexcept;
} // namespace ocudu::dapp::beam_nulling

using namespace ocudu::dapp::reference;
using namespace ocudu::dapp::beam_nulling;

namespace {

struct guardian_shared_state {
  spectrum_quiet_authority quiet_authority;
  spectrum_guardian_store  store;
};

struct guardian_lane_state {
  fcme_workspace                                                                       fcme_ws{};
  uint64_t                                                                             latest_plan_generation{};
  uint32_t                                                                             nof_plan_spans{};
  uint16_t                                                                             cell_nof_prbs{};
  bool                                                                                 plan_complete{};
  std::array<ocudu_dapp_ul_resource_span_v1, OCUDU_DAPP_UL_RESOURCE_PLAN_MAX_SPANS_V1> plan_spans{};
};

using guardian_context = stateful_module_context<guardian_shared_state, guardian_lane_state>;

const ocudu_dapp_spectrum_slot_metadata_v1* parse_slot_meta(const ocudu_dapp_spectrum_input_v1& input) noexcept
{
  constexpr uint32_t wrapper_min = offsetof(ocudu_dapp_typed_metadata_v1, metadata) + sizeof(ocudu_dapp_blob_view_v1);
  constexpr uint32_t value_min   = offsetof(ocudu_dapp_spectrum_slot_metadata_v1, reserved);
  const auto&        w           = input.slot_metadata;
  if (w.struct_size < wrapper_min || w.abi_major != OCUDU_DAPP_ABI_MAJOR_V1 ||
      w.metadata_schema_id != OCUDU_DAPP_METADATA_SPECTRUM_SLOT_V1 || w.metadata_schema_version != 1U ||
      w.metadata.data == nullptr || w.metadata.size < value_min) {
    return nullptr;
  }
  const auto* val = static_cast<const ocudu_dapp_spectrum_slot_metadata_v1*>(w.metadata.data);
  return val->struct_size >= value_min && val->abi_major == OCUDU_DAPP_ABI_MAJOR_V1 ? val : nullptr;
}

bool add_slots(const ocudu_dapp_radio_time_v1& in, uint32_t delta, ocudu_dapp_radio_time_v1& out) noexcept
{
  if (in.numerology > 4U || in.sfn >= 1024U || in.reserved != 0U) {
    return false;
  }
  const uint32_t spf = 10U << in.numerology;
  if (in.slot >= spf) {
    return false;
  }
  const uint32_t cycle = 1024U * spf;
  const uint32_t val   = (static_cast<uint32_t>(in.sfn) * spf + in.slot + delta) % cycle;
  out                  = {static_cast<uint16_t>(val / spf), static_cast<uint16_t>(val % spf), in.numerology, 0U};
  return true;
}

ocudu_dapp_status_v1 publish(void* context, const ocudu_dapp_spectrum_input_v1* input) noexcept
{
  if (input == nullptr) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  const auto* slot = parse_slot_meta(*input);
  if (slot == nullptr || (slot->flags & ~OCUDU_DAPP_SPECTRUM_FLAG_EXPECTED_UL_USE_COMPLETE_V1) != 0U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  const bool plan_present = (slot->flags & OCUDU_DAPP_SPECTRUM_FLAG_EXPECTED_UL_USE_COMPLETE_V1) != 0U;
  if (!plan_present && slot->source_plan_generation != 0U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }

  const auto status = guardian_context::begin_invocation(context);
  auto*      shared = guardian_context::shared_state(context);
  auto*      lane   = guardian_context::worker_state(context);
  if (status != OCUDU_DAPP_OK_V1 || shared == nullptr || lane == nullptr) {
    return status != OCUDU_DAPP_OK_V1 ? status : OCUDU_DAPP_INVALID_INPUT_V1;
  }
  if (input->source_sequence == 0U || input->source_sequence != input->invocation.input_generation) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }

  std::array<uint8_t, OCUDU_DAPP_SPECTRUM_MAX_PRBS_V1> confidence{};
  spectrum_guardian_result                             res{};
  const spectrum_guardian_config                       cfg = shared->store.load();

  const auto detected = guard_algorithm_call([&] {
    const ocudu_dapp_tensor_view_v1* plan_ptr = plan_present ? &input->scheduled_re_mask : nullptr;
    const bool ok = analyze_ul_spectrum_fcme_spatial(input->uplink_resource_grid, plan_ptr, *slot, cfg,
                                                     confidence.data(), static_cast<uint32_t>(confidence.size()), res,
                                                     lane->fcme_ws);
    return ok ? OCUDU_DAPP_OK_V1 : OCUDU_DAPP_INVALID_INPUT_V1;
  });
  if (detected != OCUDU_DAPP_OK_V1) {
    return detected;
  }

  shared->store.grids_analyzed.fetch_add(1U, std::memory_order_relaxed);
  shared->store.jammed_prbs_detected.fetch_add(res.jammed_prbs, std::memory_order_relaxed);

  constexpr uint32_t kMetricJammedPrbs    = 0x21001U;
  constexpr uint32_t kMetricCoherencePpm  = 0x21002U;
  guardian_context::add_metric(context, kMetricJammedPrbs, res.jammed_prbs);
  guardian_context::add_metric(context, kMetricCoherencePpm,
                               static_cast<uint64_t>(res.max_spatial_coherence * 1'000'000.0F));

  const auto* host = guardian_context::host_api(context);
  if (host == nullptr || host->publish_prepared == nullptr) {
    return OCUDU_DAPP_OK_V1;
  }

  ocudu_dapp_spectrum_interference_map_v1 map{};
  map.struct_size             = sizeof(map);
  map.abi_major               = OCUDU_DAPP_ABI_MAJOR_V1;
  map.abi_minor               = OCUDU_DAPP_ABI_MINOR_V1;
  map.context.struct_size     = sizeof(map.context);
  map.context.schema_id       = OCUDU_DAPP_CONTEXT_INTERFERENCE_MAP_V1;
  map.context.schema_version  = 1U;
  map.context.source_sequence = input->source_sequence;
  map.context.cell_id         = input->invocation.cell_id;
  map.context.confidence_q16  = 1U << 16U;
  map.context.created         = input->invocation.radio_time;
  if (!add_slots(map.context.created, 1U, map.context.valid_from) ||
      !add_slots(map.context.created, 4U, map.context.valid_until)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  map.prb_confidence.struct_size           = sizeof(map.prb_confidence);
  map.prb_confidence.abi_major             = OCUDU_DAPP_ABI_MAJOR_V1;
  map.prb_confidence.abi_minor             = OCUDU_DAPP_ABI_MINOR_V1;
  map.prb_confidence.domain                = OCUDU_DAPP_MEM_HOST_V1;
  map.prb_confidence.backend_id            = OCUDU_DAPP_BACKEND_HOST_V1;
  map.prb_confidence.element_type          = OCUDU_DAPP_ELEMENT_U8_V1;
  map.prb_confidence.rank                  = 1U;
  map.prb_confidence.access                = OCUDU_DAPP_ACCESS_READ_V1 | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1;
  map.prb_confidence.allocation_id         = input->source_sequence;
  map.prb_confidence.allocation_generation = input->invocation.input_generation;
  map.prb_confidence.native_handle         = reinterpret_cast<uintptr_t>(confidence.data());
  map.prb_confidence.byte_length           = res.nof_prbs;
  map.prb_confidence.dimensions[0]         = res.nof_prbs;
  map.prb_confidence.byte_strides[0]       = sizeof(uint8_t);
  map.prb_confidence.layout_id             = OCUDU_DAPP_LAYOUT_PRB_INTERFERENCE_U8_V1;
  map.prb_confidence.layout_version        = 1U;
  map.prb_confidence.lease_token           = input->source_sequence;
  map.source_grid_sequence                 = input->source_sequence;
  map.source_plan_generation               = slot->source_plan_generation;
  map.nof_prbs                             = res.nof_prbs;

  const auto pub = host->publish_prepared(host->host_context, OCUDU_DAPP_SPECTRUM_OUTPUT_INTERFERENCE_MAP_V1,
                                          OCUDU_DAPP_CONTEXT_INTERFERENCE_MAP_V1, &map, sizeof(map));
  if (pub != OCUDU_DAPP_OK_V1) {
    return pub;
  }

  if (!cfg.emit_quiet_intents || res.jammed_prbs == 0U || host->monotonic_ns == nullptr) {
    return OCUDU_DAPP_OK_V1;
  }

  const uint64_t now = host->monotonic_ns(host->host_context);
  if (!shared->quiet_authority.try_admit(input->invocation.cell_id, now)) {
    return OCUDU_DAPP_OK_V1;
  }

  ocudu_dapp_quiet_period_intent_v1 intent{};
  intent.struct_size   = sizeof(intent);
  intent.abi_major     = OCUDU_DAPP_ABI_MAJOR_V1;
  intent.abi_minor     = OCUDU_DAPP_ABI_MINOR_V1;
  intent.request_id[0] = input->source_sequence;
  intent.request_id[1] = UINT64_C(0x46434D4551); // "FCMEQ"
  if (!add_slots(input->invocation.radio_time, 4U, intent.earliest_start)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  intent.latest_start        = intent.earliest_start;
  intent.duration_slots      = 1U;
  intent.repeat_count        = 1U;
  intent.first_prb           = static_cast<uint16_t>(res.worst_prb);
  intent.nof_prbs            = 1U;
  intent.requested_level     = OCUDU_DAPP_QUIET_NO_NEW_PUSCH_V1;
  intent.budget_class        = 1U;
  intent.confidence_q16      = 1U << 15U;
  intent.expiry_monotonic_ns = spectrum_quiet_authority::expiry(now);
  const auto q_pub = host->publish_prepared(host->host_context, OCUDU_DAPP_SPECTRUM_OUTPUT_QUIET_PERIOD_INTENT_V1,
                                            OCUDU_DAPP_SPECTRUM_OUTPUT_QUIET_PERIOD_INTENT_V1, &intent, sizeof(intent));
  if (q_pub == OCUDU_DAPP_OK_V1) {
    shared->store.quiet_intents_published.fetch_add(1U, std::memory_order_relaxed);
  }
  return q_pub;
}

ocudu_dapp_status_v1 publish_plan(void* context, const ocudu_dapp_ul_resource_plan_v1* plan) noexcept
{
  constexpr uint32_t minimum = offsetof(ocudu_dapp_ul_resource_plan_v1, reserved);
  if (plan == nullptr || plan->struct_size < minimum || plan->abi_major != OCUDU_DAPP_ABI_MAJOR_V1 ||
      plan->plan_generation == 0U || plan->nof_spans > OCUDU_DAPP_UL_RESOURCE_PLAN_MAX_SPANS_V1 ||
      (plan->nof_spans != 0U && plan->spans == nullptr) || plan->cell_nof_prbs == 0U ||
      plan->cell_nof_prbs > OCUDU_DAPP_SPECTRUM_MAX_PRBS_V1 ||
      (plan->flags & ~OCUDU_DAPP_UL_RESOURCE_PLAN_COMPLETE_V1) != 0U) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  const auto status = guardian_context::begin_invocation(context);
  auto*      lane   = guardian_context::worker_state(context);
  if (status != OCUDU_DAPP_OK_V1 || lane == nullptr) {
    return status != OCUDU_DAPP_OK_V1 ? status : OCUDU_DAPP_INTERNAL_ERROR_V1;
  }
  for (uint32_t i = 0U; i != plan->nof_spans; ++i) {
    const auto& sp = plan->spans[i];
    if (sp.struct_size < offsetof(ocudu_dapp_ul_resource_span_v1, reserved) || sp.symbol_count == 0U ||
        sp.symbol_start + sp.symbol_count > 14U || sp.nof_prbs == 0U ||
        static_cast<uint32_t>(sp.first_prb) + sp.nof_prbs > plan->cell_nof_prbs ||
        sp.use_category > OCUDU_DAPP_UL_USE_RESERVED_QUIET_V1) {
      return OCUDU_DAPP_INVALID_INPUT_V1;
    }
  }
  lane->latest_plan_generation = plan->plan_generation;
  lane->nof_plan_spans         = plan->nof_spans;
  lane->cell_nof_prbs          = static_cast<uint16_t>(plan->cell_nof_prbs);
  lane->plan_complete          = (plan->flags & OCUDU_DAPP_UL_RESOURCE_PLAN_COMPLETE_V1) != 0U;
  if (plan->nof_spans != 0U) {
    std::copy_n(plan->spans, plan->nof_spans, lane->plan_spans.begin());
  }
  return OCUDU_DAPP_OK_V1;
}

const ocudu_dapp_spectrum_interface_v1 kApi = {guardian_context::worker_api(), publish, publish_plan, {}};
const auto kDescriptor =
    make_interface(OCUDU_DAPP_INTERFACE_SPECTRUM_V1, OCUDU_DAPP_CLASS_C_OPEN_LOOP_V1,
                   OCUDU_DAPP_PLACEMENT_IN_PROCESS_V1 | OCUDU_DAPP_PLACEMENT_OUT_OF_PROCESS_V1,
                   OCUDU_DAPP_THREADING_PER_WORKER_V1, &kApi,
                   OCUDU_DAPP_SPECTRUM_CAP_INTERFERENCE_MAP_V1 | OCUDU_DAPP_SPECTRUM_CAP_QUIET_PERIOD_INTENT_V1 |
                       OCUDU_DAPP_SPECTRUM_CAP_FUTURE_UL_PLAN_V1);

} // namespace

namespace ocudu::dapp::beam_nulling {

spectrum_guardian_store* spectrum_store_from_instance(void* inst) noexcept
{
  auto* st = guardian_context::shared_state_from_instance(inst);
  return st != nullptr ? &st->store : nullptr;
}

} // namespace ocudu::dapp::beam_nulling

extern "C" OCUDU_DAPP_EXPORT_V1 ocudu_dapp_status_v1 ocudu_dapp_query_v1(const ocudu_dapp_host_info_v1* host,
                                                                         ocudu_dapp_module_v1*          output)
{
  const auto status = guardian_context::populate(host, output, "org.ocudu.commercial.fcme-spectrum-guardian.cpu",
                                                 "OCUDU Commercial AI-RAN", "1", &kDescriptor);
  if (status == OCUDU_DAPP_OK_V1 && output != nullptr) {
    output->management = &spectrum_guardian_management_api();
  }
  return status;
}
