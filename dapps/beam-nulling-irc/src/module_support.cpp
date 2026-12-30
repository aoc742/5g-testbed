// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-A Lifecycle & Worker Context Glue for Beam Nulling & IRC dApp
//
// Follows DeepSig OCUDU dApp SDK commercial vendor_min pattern:
//   - stateful_module_context<beam_nulling_shared_state, worker_lane>
//   - per-worker pre-allocated workspace (zero hot-path malloc)
//   - guard_algorithm_call boundary exception containment
//   - shared package_config management API attached on populate

#include "beam_nulling_irc/pusch_beam_nulling_pipeline.h"
#include "ocudu/dapp/use_cases/v1/equalizer.h"
#include "ocudu_dapp_sdk/module_support.h"

namespace ocudu::dapp::beam_nulling {
const ocudu_dapp_management_v1& beam_nulling_management_api() noexcept;
} // namespace ocudu::dapp::beam_nulling

using namespace ocudu::dapp::reference;
using namespace ocudu::dapp::beam_nulling;

namespace {

struct beam_nulling_worker_lane {
  explicit beam_nulling_worker_lane(uint32_t)
  {
    // Pre-reserve for commercial FR1 100 MHz (275 PRBs), 16 Rx ports, 4 layers.
    workspace.reserve_for_commercial_envelope(16U, 4U, kMaxNrPrbs);
  }
  ~beam_nulling_worker_lane() noexcept = default;

  pusch_worker_workspace workspace;
};

using beam_nulling_context = stateful_module_context<beam_nulling_shared_state, beam_nulling_worker_lane>;

// Vendor-private numeric telemetry counters pushed to host metric sink.
constexpr uint32_t kMetricSlotsProcessed  = 0x20001U;
constexpr uint32_t kMetricLastLatencyNs   = 0x20002U;
constexpr uint32_t kMetricExcisedPrbs     = 0x20003U;

ocudu_dapp_status_v1 invoke(void* context, const ocudu_dapp_equalizer_input_v1* input,
                            ocudu_dapp_equalizer_output_v1* output) noexcept
{
  if (input == nullptr || output == nullptr) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  const auto status = beam_nulling_context::begin_invocation(context);
  auto*      shared = beam_nulling_context::shared_state(context);
  auto*      lane   = beam_nulling_context::worker_state(context);
  if (status != OCUDU_DAPP_OK_V1 || shared == nullptr || lane == nullptr) {
    return status != OCUDU_DAPP_OK_V1 ? status : OCUDU_DAPP_INVALID_INPUT_V1;
  }

  const auto invoked =
      guard_algorithm_call([&] { return run_pusch_beam_nulling(*input, *output, *shared, lane->workspace); });

  if (invoked == OCUDU_DAPP_OK_V1 && input->pusch.metadata.data != nullptr) {
    const auto* pusch = static_cast<const ocudu_dapp_pusch_metadata_v1*>(input->pusch.metadata.data);
    beam_nulling_context::observe_input_layers(context, pusch->nof_layers);
    beam_nulling_context::add_metric(context, kMetricSlotsProcessed, 1U);
    beam_nulling_context::add_metric(context, kMetricLastLatencyNs,
                                     shared->telemetry.last_slot_latency_ns.load(std::memory_order_relaxed));
    beam_nulling_context::add_metric(context, kMetricExcisedPrbs,
                                     shared->telemetry.last_excised_prbs.load(std::memory_order_relaxed));
  }
  return invoked;
}

const ocudu_dapp_equalizer_interface_v1 kApi = {beam_nulling_context::worker_api(), invoke, {}};
// CPU profile matches OCUDU v1 reference admission contract (1 layer host-path; core DSP supports 1..4 layers).
const auto kProfile = make_pusch_profile(1U, 0U);
const auto kDescriptor =
    make_interface(OCUDU_DAPP_INTERFACE_EQUALIZER_V1, OCUDU_DAPP_CLASS_A_INLINE_V1, OCUDU_DAPP_PLACEMENT_IN_PROCESS_V1,
                   OCUDU_DAPP_THREADING_PER_WORKER_V1, &kApi, 0U, &kProfile);

} // namespace

namespace ocudu::dapp::beam_nulling {

beam_nulling_shared_state* shared_state_from_instance_ptr(void* instance_ptr) noexcept
{
  return beam_nulling_context::shared_state_from_instance(instance_ptr);
}

} // namespace ocudu::dapp::beam_nulling

ocudu_dapp_status_v1 populate_beam_nulling_irc_cpu_module(const ocudu_dapp_host_info_v1* host,
                                                          ocudu_dapp_module_v1*          output) noexcept
{
  const auto status = beam_nulling_context::populate(host, output, "org.ocudu.commercial.beam-nulling-irc.cpu",
                                                     "OCUDU Commercial AI-RAN", "1", &kDescriptor);
  if (status == OCUDU_DAPP_OK_V1 && output != nullptr) {
    output->management = &beam_nulling_management_api();
  }
  return status;
}
