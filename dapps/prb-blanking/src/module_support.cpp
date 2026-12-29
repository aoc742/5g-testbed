// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-B Lifecycle & Per-Worker Context Glue for OCUDU PRB Blanking dApp

#include "prb_blanking/prb_blanking_engine.h"
#include "ocudu/dapp/use_cases/v1/scheduler.h"
#include "ocudu_dapp_sdk/module_support.h"

namespace ocudu::dapp::prb_blanking {
const ocudu_dapp_management_v1& prb_blanking_management_api() noexcept;
} // namespace ocudu::dapp::prb_blanking

using namespace ocudu::dapp::reference;
using namespace ocudu::dapp::prb_blanking;

namespace {

struct blanking_worker_lane {
  explicit blanking_worker_lane(uint32_t) noexcept {}
  ~blanking_worker_lane() noexcept                 = default;

  prb_blanking_worker_state ws{};
};

using blanking_context = stateful_module_context<prb_blanking_shared_state, blanking_worker_lane>;

constexpr uint32_t kMetricSlotsProcessed = 0x30001U;
constexpr uint32_t kMetricBlankedPrbs    = 0x30002U;
constexpr uint32_t kMetricLatencyNs      = 0x30003U;

ocudu_dapp_status_v1 invoke(void* context, const ocudu_dapp_scheduler_input_v1* input,
                            ocudu_dapp_scheduler_output_v1* output) noexcept
{
  if (input == nullptr || output == nullptr) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }
  const auto status = blanking_context::begin_invocation(context);
  auto*      shared = blanking_context::shared_state(context);
  auto*      lane   = blanking_context::worker_state(context);
  if (status != OCUDU_DAPP_OK_V1 || shared == nullptr || lane == nullptr) {
    return status != OCUDU_DAPP_OK_V1 ? status : OCUDU_DAPP_INTERNAL_ERROR_V1;
  }

  const runtime_config cfg = shared->snapshot();
  const auto           res = guard_algorithm_call([&] {
    return run_prb_blanking(*input, *output, cfg, lane->ws, &shared->telemetry, nullptr);
  });

  if (res == OCUDU_DAPP_OK_V1) {
    blanking_context::add_metric(context, kMetricSlotsProcessed, 1U);
    blanking_context::add_metric(context, kMetricBlankedPrbs,
                                 shared->telemetry.last_blanked_prbs.load(std::memory_order_relaxed));
    blanking_context::add_metric(context, kMetricLatencyNs,
                                 shared->telemetry.last_latency_ns.load(std::memory_order_relaxed));
  }
  return res;
}

const ocudu_dapp_scheduler_interface_v1 kApi = {blanking_context::worker_api(), invoke, {}};
const auto kDescriptor =
    make_interface(OCUDU_DAPP_INTERFACE_SCHEDULER_V1, OCUDU_DAPP_CLASS_B_DEADLINE_V1,
                   OCUDU_DAPP_PLACEMENT_IN_PROCESS_V1, OCUDU_DAPP_THREADING_PER_WORKER_V1, &kApi);

} // namespace

namespace ocudu::dapp::prb_blanking {

prb_blanking_shared_state* shared_state_from_instance_ptr(void* instance_ptr) noexcept
{
  return blanking_context::shared_state_from_instance(instance_ptr);
}

} // namespace ocudu::dapp::prb_blanking

ocudu_dapp_status_v1 populate_prb_blanking_scheduler_cpu_module(const ocudu_dapp_host_info_v1* host,
                                                                ocudu_dapp_module_v1*          output) noexcept
{
  const auto status = blanking_context::populate(host, output, "org.ocudu.commercial.prb-blanking.cpu",
                                                 "OCUDU Commercial AI-RAN", "1", &kDescriptor);
  if (status == OCUDU_DAPP_OK_V1 && output != nullptr) {
    output->management = &prb_blanking_management_api();
  }
  return status;
}
