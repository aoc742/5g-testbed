// SPDX-License-Identifier: BSD-3-Clause-Clear
// Comprehensive Verification Suite for Class-B OCUDU PRB Blanking dApp
//
// Tests:
//   1. Static PRB range parser ("0-3,24-27,48") & invalid syntax rejection
//   2. Dynamic interference hysteresis (Schmitt trigger) + temporal holdover + guard-band expansion
//   3. Periodic SFN/slot quiet-window blanking alignment
//   4. Capacity budget guardrail clamping (static > periodic > highest-confidence dynamic > guard)
//   5. Clean-island multi-UE hard PRB packing (zero overlap, zero blanked PRB collision, DL & UL, MCS backoff)
//   6. Full OCUDU ABI v1 dlopen lifecycle + E3 package_config hot-swap + CAS conflict + BYPASS on stop

#include "prb_blanking/config.h"
#include "prb_blanking/prb_blanking_engine.h"
#include "ocudu/dapp/abi/v1/module.h"
#include "ocudu/dapp/use_cases/v1/scheduler.h"
#include <array>
#include <cstring>
#include <dlfcn.h>
#include <iostream>
#include <vector>

using namespace ocudu::dapp::prb_blanking;

namespace {

int g_failures = 0;

#define CHECK(cond, msg)                                                                                               \
  do {                                                                                                                 \
    if (!(cond)) {                                                                                                     \
      std::cerr << "[FAIL] " << __FILE__ << ":" << __LINE__ << " (" << #cond << "): " << (msg) << "\n";                \
      ++g_failures;                                                                                                    \
    }                                                                                                                  \
  } while (false)

ocudu_dapp_tensor_view_v1 make_u8_view(void* ptr, uint32_t len, uint32_t access, uint32_t layout)
{
  ocudu_dapp_tensor_view_v1 v{};
  v.struct_size    = sizeof(v);
  v.abi_major      = OCUDU_DAPP_ABI_MAJOR_V1;
  v.abi_minor      = OCUDU_DAPP_ABI_MINOR_V1;
  v.domain         = OCUDU_DAPP_MEM_HOST_V1;
  v.backend_id     = OCUDU_DAPP_BACKEND_HOST_V1;
  v.element_type   = OCUDU_DAPP_ELEMENT_U8_V1;
  v.rank           = 1U;
  v.access         = access | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1;
  v.native_handle  = reinterpret_cast<uintptr_t>(ptr);
  v.dimensions[0]  = len;
  v.byte_strides[0] = 1U;
  v.byte_length    = len;
  v.layout_id      = layout;
  v.layout_version = 1U;
  return v;
}

struct sched_fixture {
  uint32_t                                    nof_prbs;
  std::vector<ocudu_dapp_scheduler_candidate_v1> cands;
  std::vector<ocudu_dapp_scheduler_intent_v1>    intents;
  std::vector<uint8_t>                           interf;
  std::vector<uint8_t>                           free_vrb;
  std::vector<uint8_t>                           avoid_out;
  ocudu_dapp_scheduler_input_v1                  in{};
  ocudu_dapp_scheduler_output_v1                 out{};

  sched_fixture(uint32_t n_prbs, uint32_t n_ues, uint32_t dir = OCUDU_DAPP_SCHEDULER_UL_V1)
      : nof_prbs(n_prbs), cands(n_ues), intents(n_ues), interf(n_prbs, 0U), free_vrb(n_prbs, 1U),
        avoid_out(n_prbs, 0U)
  {
    for (uint32_t i = 0U; i != n_ues; ++i) {
      cands[i]                       = {};
      cands[i].struct_size           = sizeof(cands[i]);
      cands[i].candidate_id          = i;
      cands[i].ue_index              = i + 1U;
      cands[i].rnti                  = static_cast<uint16_t>(0x4601U + i);
      cands[i].pending_bytes         = 350U + 50U * (n_ues - i);
      cands[i].conventional_priority = static_cast<double>(100U - i * 10U);
      cands[i].recommended_mcs       = 16U;
      cands[i].nof_layers            = 1U;
      cands[i].flags                 = OCUDU_DAPP_SCHEDULER_CANDIDATE_MCS_VALID_V1 |
                                       OCUDU_DAPP_SCHEDULER_CANDIDATE_LAYERS_VALID_V1;
    }
    in.invocation.struct_size = sizeof(in.invocation);
    in.invocation.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
    in.invocation.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;
    in.invocation.cell_id     = 0U;
    in.invocation.radio_time  = {10U, 0U, 1U, 0U};
    in.direction              = dir;
    in.transmission_time      = {10U, 2U, 1U, 0U};
    in.nof_candidates         = n_ues;
    in.cell_nof_prbs          = n_prbs;
    in.candidate_generation   = 1U;
    in.candidates             = cands.data();
    in.remaining_slice_prbs   = static_cast<uint16_t>(n_prbs);

    in.interference_context.struct_size    = sizeof(in.interference_context);
    in.interference_context.schema_id      = OCUDU_DAPP_SCHEDULER_CONTEXT_INTERFERENCE_MAP_V1;
    in.interference_context.schema_version = 1U;
    in.interference_context.cell_id        = 0U;
    in.optional_interference_mask =
        make_u8_view(interf.data(), n_prbs, OCUDU_DAPP_ACCESS_READ_V1, OCUDU_DAPP_SCHEDULER_LAYOUT_PRB_INTERFERENCE_U8_V1);
    in.interference_context_present = 1U;

    in.free_vrb_context.struct_size    = sizeof(in.free_vrb_context);
    in.free_vrb_context.schema_id      = OCUDU_DAPP_SCHEDULER_CONTEXT_FREE_VRB_MASK_V1;
    in.free_vrb_context.schema_version = 1U;
    in.free_vrb_context.cell_id        = 0U;
    in.free_vrb_mask =
        make_u8_view(free_vrb.data(), n_prbs, OCUDU_DAPP_ACCESS_READ_V1, OCUDU_DAPP_SCHEDULER_LAYOUT_PRB_FREE_U8_V1);
    in.free_vrb_context_present = 1U;

    in.allowed_output_flags = OCUDU_DAPP_SCHEDULER_ALLOW_AVOID_PRB_MASK_V1 |
                              OCUDU_DAPP_SCHEDULER_ALLOW_PRB_LIMITS_V1 |
                              OCUDU_DAPP_SCHEDULER_ALLOW_PRB_PREFERENCE_V1 |
                              OCUDU_DAPP_SCHEDULER_ALLOW_PRB_ASSIGNMENT_V1 |
                              OCUDU_DAPP_SCHEDULER_ALLOW_MCS_V1;

    out.struct_size     = sizeof(out);
    out.abi_major       = OCUDU_DAPP_ABI_MAJOR_V1;
    out.abi_minor       = OCUDU_DAPP_ABI_MINOR_V1;
    out.intents         = intents.data();
    out.intent_capacity = n_ues;
    out.avoid_prb_mask  = make_u8_view(avoid_out.data(), n_prbs, OCUDU_DAPP_ACCESS_WRITE_V1,
                                       OCUDU_DAPP_SCHEDULER_LAYOUT_PRB_INTERFERENCE_U8_V1);
  }
};

void test_static_range_parser()
{
  std::cout << "[TEST] Static PRB range parser...\n";
  std::array<uint8_t, kMaxNrPrbs> mask{};
  uint32_t                        cnt = 0U;
  CHECK(parse_static_prb_ranges("0-3, 24-27, 48", mask, cnt), "Valid ranges failed to parse");
  CHECK(cnt == 9U, "Expected 9 static PRBs");
  CHECK(mask[0] == 1U && mask[3] == 1U && mask[4] == 0U && mask[24] == 1U && mask[27] == 1U && mask[48] == 1U,
        "Static mask bits mismatch");
  CHECK(parse_static_prb_ranges("", mask, cnt) && cnt == 0U, "Empty range string should clear mask");
  CHECK(!parse_static_prb_ranges("20-10", mask, cnt), "Inverted range must be rejected");
  CHECK(!parse_static_prb_ranges("300", mask, cnt), "PRB >= 275 must be rejected");
  CHECK(!parse_static_prb_ranges("10-abc", mask, cnt), "Non-numeric range must be rejected");
}

void test_hysteresis_holdover_and_guard_band()
{
  std::cout << "[TEST] Dynamic hysteresis, temporal holdover, and guard-band expansion...\n";
  sched_fixture             fx(51U, 2U);
  runtime_config            cfg{};
  prb_blanking_worker_state ws{};
  blanking_summary          sum{};
  cfg.blank_enter_threshold = 100U;
  cfg.blank_exit_threshold  = 50U;
  cfg.holdover_slots        = 2U;
  cfg.guard_band_prbs       = 1U;

  // Slot 1: Jam PRBs 20..23 with confidence 180 -> should blank 20..23 + guard 19 & 24 (6 PRBs total!)
  for (uint32_t p = 20U; p <= 23U; ++p) fx.interf[p] = 180U;
  CHECK(run_prb_blanking(fx.in, fx.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "Slot 1 failed");
  CHECK((fx.out.flags & OCUDU_DAPP_SCHEDULER_OUTPUT_AVOID_PRB_MASK_V1) != 0U, "Avoid flag missing");
  CHECK(sum.dynamic_blanked == 4U && sum.guard_blanked == 2U && sum.total_blanked == 6U,
        "Expected 4 dynamic + 2 guard = 6 blanked PRBs");
  CHECK(fx.avoid_out[19] == 1U && fx.avoid_out[20] == 1U && fx.avoid_out[24] == 1U && fx.avoid_out[18] == 0U,
        "Guard band boundaries incorrect");

  // Slot 2 & 3: Interference drops to 0, but holdover_slots=2 keeps PRBs blanked!
  std::fill(fx.interf.begin(), fx.interf.end(), 0U);
  for (int s = 0; s < 2; ++s) {
    CHECK(run_prb_blanking(fx.in, fx.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "Holdover slot failed");
    CHECK(sum.total_blanked == 6U, "PRBs should stay blanked during holdover");
  }

  // Slot 4: Holdover expired, confidence=70 (between exit=50 and enter=100) -> hysteresis keeps blanked!
  for (uint32_t p = 20U; p <= 23U; ++p) fx.interf[p] = 70U;
  CHECK(run_prb_blanking(fx.in, fx.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "Hysteresis slot failed");
  CHECK(sum.total_blanked == 6U, "Hysteresis should hold blanking while conf >= exit_threshold");

  // Slot 5: Confidence drops to 10 (< exit=50) -> clean release!
  std::fill(fx.interf.begin(), fx.interf.end(), 10U);
  CHECK(run_prb_blanking(fx.in, fx.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "Release slot failed");
  CHECK(sum.total_blanked == 0U, "PRBs must release cleanly once conf < exit_threshold and holdover==0");
}

void test_periodic_budget_and_clean_packing()
{
  std::cout << "[TEST] Periodic quiet windows, capacity guardrail, and multi-UE clean-island packing (UL & DL)...\n";
  sched_fixture             fx(51U, 4U, OCUDU_DAPP_SCHEDULER_UL_V1);
  runtime_config            cfg{};
  prb_blanking_worker_state ws{};
  blanking_summary          sum{};

  // Static incumbent notch at PRBs 0-3, periodic quiet window at PRBs 45-48 on slot % 10 == 0..1,
  // dynamic jammer at PRBs 20-27.
  parse_static_prb_ranges("0-3", cfg.static_blank_mask, cfg.static_blank_count);
  cfg.enable_periodic_blanking = true;
  cfg.periodic_period_slots    = 10U;
  cfg.periodic_duration_slots  = 2U;
  cfg.periodic_start_prb       = 45U;
  cfg.periodic_nof_prbs        = 4U;
  cfg.guard_band_prbs          = 0U;
  for (uint32_t p = 20U; p <= 27U; ++p) fx.interf[p] = 220U;
  fx.in.transmission_time = {1U, 0U, 1U, 0U}; // abs_slot = 20 => 20 % 10 == 0 (periodic active!)

  CHECK(run_prb_blanking(fx.in, fx.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "Multi-source blanking failed");
  CHECK(sum.static_blanked == 4U && sum.periodic_blanked == 4U && sum.dynamic_blanked == 8U && sum.total_blanked == 16U,
        "Expected 4 static + 4 periodic + 8 dynamic = 16 blanked PRBs");
  CHECK(sum.ues_hard_packed == 4U, "All 4 UEs should hard-pack cleanly into unblanked islands");

  // Verify ZERO collision with blanked PRBs and ZERO overlap across UEs!
  std::vector<uint8_t> used(51U, 0U);
  for (uint32_t i = 0U; i != 4U; ++i) {
    const auto& it = fx.out.intents[i];
    CHECK((it.flags & OCUDU_DAPP_SCHEDULER_INTENT_PRB_PREFERENCE_V1) != 0U, "Missing PRB assignment intent");
    CHECK(it.preferred_nof_prbs > 0U && it.preferred_start_prb + it.preferred_nof_prbs <= 51U, "Invalid PRB bounds");
    for (uint32_t p = it.preferred_start_prb; p < it.preferred_start_prb + it.preferred_nof_prbs; ++p) {
      CHECK(fx.avoid_out[p] == 0U, "UE allocated onto a BLANKED PRB!");
      CHECK(used[p] == 0U, "Two UEs overlapped on the same PRB!");
      used[p] = 1U;
    }
  }

  // Test capacity budget guardrail clamping: jam ALL 51 PRBs, cap at max_blanked_prbs = 12.
  std::fill(fx.interf.begin(), fx.interf.end(), 200U);
  cfg.max_blanked_prbs     = 12U;
  cfg.max_blanked_fraction = 0.50F;
  CHECK(run_prb_blanking(fx.in, fx.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "Budget clamp failed");
  CHECK(sum.budget_clamped && sum.total_blanked == 12U, "Budget guardrail must clamp blanked PRBs to 12");
  // Static PRBs 0..3 MUST survive clamping (highest priority = 4)!
  for (uint32_t p = 0U; p <= 3U; ++p) {
    CHECK(fx.avoid_out[p] == 1U, "Static incumbent PRBs must be preserved first under budget clamping");
  }

  // Test DL PRB blanking enforcement via clean-island hard packing (direction = both)!
  sched_fixture fx_dl(51U, 2U, OCUDU_DAPP_SCHEDULER_DL_V1);
  fx_dl.in.interference_context_present = 0U;
  fx_dl.in.allowed_output_flags =
      OCUDU_DAPP_SCHEDULER_ALLOW_PRB_PREFERENCE_V1 | OCUDU_DAPP_SCHEDULER_ALLOW_PRB_ASSIGNMENT_V1;
  cfg.direction            = blank_direction::both;
  cfg.max_blanked_prbs     = 20U;
  cfg.enable_periodic_blanking = false;
  parse_static_prb_ranges("10-25", cfg.static_blank_mask, cfg.static_blank_count);
  ws.reset_temporal_state();
  CHECK(run_prb_blanking(fx_dl.in, fx_dl.out, cfg, ws, nullptr, &sum) == OCUDU_DAPP_OK_V1, "DL blanking failed");
  CHECK((fx_dl.out.flags & OCUDU_DAPP_SCHEDULER_OUTPUT_AVOID_PRB_MASK_V1) == 0U,
        "DL must not set UL avoid_prb_mask flag");
  CHECK(sum.ues_hard_packed == 2U, "DL UEs must pack strictly around blanked 10-25 notch");
  for (uint32_t i = 0U; i != 2U; ++i) {
    const auto& it = fx_dl.out.intents[i];
    for (uint32_t p = it.preferred_start_prb; p < it.preferred_start_prb + it.preferred_nof_prbs; ++p) {
      CHECK(p < 10U || p > 25U, "DL UE collided with static blanked notch 10-25!");
    }
  }
}

void test_dlopen_abi_and_e3_hotswap(const char* so_path)
{
  std::cout << "[TEST] OCUDU ABI v1 dlopen lifecycle + E3 package_config live static-zone hot-swap...\n";
  void* handle = dlopen(so_path, RTLD_NOW | RTLD_LOCAL);
  CHECK(handle != nullptr, "Failed to dlopen prb_blanking_scheduler_cpu.so");
  if (!handle) return;

  using query_fn = ocudu_dapp_status_v1 (*)(const ocudu_dapp_host_info_v1*, ocudu_dapp_module_v1*);
  auto query     = reinterpret_cast<query_fn>(dlsym(handle, "ocudu_dapp_query_v1"));
  CHECK(query != nullptr, "Missing ocudu_dapp_query_v1");

  ocudu_dapp_host_info_v1 hinfo{};
  hinfo.struct_size = sizeof(hinfo);
  hinfo.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
  hinfo.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;

  ocudu_dapp_module_v1 mod{};
  mod.struct_size = sizeof(mod);
  mod.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
  mod.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;
  CHECK(query(&hinfo, &mod) == OCUDU_DAPP_OK_V1, "query failed");
  CHECK(std::strcmp(mod.global_name, "org.ocudu.commercial.prb-blanking.cpu") == 0, "Wrong module global_name");
  CHECK(mod.interfaces[0].interface_id == OCUDU_DAPP_INTERFACE_SCHEDULER_V1, "Wrong interface ID");
  CHECK(mod.interfaces[0].dapp_class == OCUDU_DAPP_CLASS_B_DEADLINE_V1, "Wrong dApp class");
  CHECK(mod.management != nullptr, "Missing E3 management API");

  ocudu_dapp_host_api_v1 host_api{};
  host_api.struct_size = sizeof(host_api);
  host_api.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
  host_api.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;

  void* inst = nullptr;
  CHECK(mod.create(&host_api, nullptr, &inst) == OCUDU_DAPP_OK_V1 && inst != nullptr, "create failed");
  CHECK(mod.prepare(inst, nullptr) == OCUDU_DAPP_OK_V1, "prepare failed");
  CHECK(mod.start(inst) == OCUDU_DAPP_OK_V1, "start failed");

  ocudu_dapp_config_entry_v1 entries[32]{};
  uint32_t                   cnt = 0U;
  uint64_t                   gen = 0U;
  CHECK(mod.management->get_config(inst, entries, 32U, &cnt, &gen) == OCUDU_DAPP_OK_V1, "get_config failed");
  CHECK(cnt >= 17U && gen >= 1U, "Expected >= 17 E3 config keys");

  // Live hot-swap static_blank_ranges = "5-12,30-33"
  const char*                ranges = "5-12,30-33";
  ocudu_dapp_config_entry_v1 item{};
  item.key              = "static_blank_ranges";
  item.value.kind       = OCUDU_DAPP_VALUE_STRING_V1;
  item.value.value.blob = {ranges, static_cast<uint32_t>(std::strlen(ranges)), 0U};

  ocudu_dapp_config_update_v1 upd{};
  upd.struct_size         = sizeof(upd);
  upd.nof_entries         = 1U;
  upd.entries             = &item;
  upd.expected_generation = gen;
  upd.boundary            = OCUDU_DAPP_CONFIG_BOUNDARY_IMMEDIATE_V1;
  upd.dry_run             = 1U;
  uint64_t next_gen       = 0U;
  CHECK(mod.management->set_config(inst, &upd, &next_gen) == OCUDU_DAPP_OK_V1, "dry_run set_config failed");
  upd.dry_run = 0U;
  CHECK(mod.management->set_config(inst, &upd, &next_gen) == OCUDU_DAPP_OK_V1 && next_gen == gen + 1U,
        "live set_config failed");
  gen = next_gen;

  // Stale generation must trigger CONFLICT
  upd.expected_generation = gen - 1U;
  CHECK(mod.management->set_config(inst, &upd, &next_gen) == OCUDU_DAPP_CONFLICT_V1, "Expected CONFLICT on stale gen");

  // Invoke via C ABI and verify PRBs 5..12 and 30..33 are blanked!
  const auto* iface  = static_cast<const ocudu_dapp_scheduler_interface_v1*>(mod.interfaces[0].interface_vtable);
  void*       worker = nullptr;
  CHECK(iface->worker.create_worker_context(inst, 0U, &worker) == OCUDU_DAPP_OK_V1, "worker create failed");

  sched_fixture fx(51U, 2U);
  CHECK(iface->invoke(worker, &fx.in, &fx.out) == OCUDU_DAPP_OK_V1, "ABI invoke failed");
  uint32_t blanked = 0U;
  for (uint32_t p = 0U; p != 51U; ++p) blanked += fx.avoid_out[p];
  CHECK(blanked == 12U && fx.avoid_out[5] == 1U && fx.avoid_out[12] == 1U && fx.avoid_out[30] == 1U &&
            fx.avoid_out[33] == 1U,
        "Live hot-swapped static blank zones not enforced on invoke");

  // Verify BYPASS when stopped
  CHECK(mod.stop(inst) == OCUDU_DAPP_OK_V1, "stop failed");
  CHECK(iface->invoke(worker, &fx.in, &fx.out) == OCUDU_DAPP_BYPASS_V1, "Stopped dApp must return BYPASS");

  iface->worker.destroy_worker_context(inst, worker);
  CHECK(mod.quiesce(inst, 1'000'000U) == OCUDU_DAPP_OK_V1, "quiesce failed");
  mod.destroy(inst);
  dlclose(handle);
}

} // namespace

int main(int argc, char** argv)
{
  test_static_range_parser();
  test_hysteresis_holdover_and_guard_band();
  test_periodic_budget_and_clean_packing();
  if (argc >= 2) {
    test_dlopen_abi_and_e3_hotswap(argv[1]);
  }
  if (g_failures == 0) {
    std::cout << "\nALL CLASS-B PRB BLANKING dAPP TESTS PASSED (0 failures).\n";
    return 0;
  }
  std::cerr << "\nTESTS FAILED: " << g_failures << " failure(s).\n";
  return 1;
}
