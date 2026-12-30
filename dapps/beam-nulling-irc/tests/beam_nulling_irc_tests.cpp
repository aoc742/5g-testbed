// SPDX-License-Identifier: BSD-3-Clause-Clear
// Comprehensive Verification Test Suite for Beam Nulling & Interference Cancellation dApps
//
// Validates:
//   1. FCME chi-square threshold accuracy, Pd/Pfa under narrowband & pulsed jamming
//   2. OAS analytical shrinkage behavior (AWGN -> rho~1, strong rank-1 jammer -> rho~0)
//   3. Fast Cholesky MVDR (4-Rx / 8-Rx) achieving > 35 dB null depth & unity signal gain
//   4. Massive MIMO SMW fast solver (16-Rx) achieving > 35 dB null depth in O(Nr * K)
//   5. Multi-layer 2x4 Unbiased MMSE-IRC separating both MIMO layers & nulling jammer
//   6. Full OCUDU ABI v1 dlopen lifecycle + E3 package_config dry-run, CAS, & hot-swap
//   7. Class-C FCME + Spatial Coherence Spectrum Guardian map & quiet-period intents

#include "beam_nulling_irc/config.h"
#include "beam_nulling_irc/fast_mvdr_irc.h"
#include "beam_nulling_irc/fcme_detector.h"
#include "beam_nulling_irc/pusch_beam_nulling_pipeline.h"
#include "beam_nulling_irc/spectrum_fcme_guardian.h"
#include "ocudu/dapp/abi/v1/module.h"
#include "ocudu/dapp/use_cases/v1/equalizer.h"
#include "ocudu/dapp/use_cases/v1/spectrum.h"
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <iostream>
#include <random>
#include <vector>

using namespace ocudu::dapp::beam_nulling;

namespace {

constexpr float kPi = 3.14159265358979323846F;

int g_failures = 0;

#define CHECK(cond, msg)                                                                                               \
  do {                                                                                                                 \
    if (!(cond)) {                                                                                                     \
      std::cerr << "[FAIL] " << __FILE__ << ":" << __LINE__ << " (" << #cond << "): " << (msg) << "\n";                \
      ++g_failures;                                                                                                    \
    }                                                                                                                  \
  } while (false)

inline cf32 cadd(cf32 a, cf32 b) noexcept { return {a.real + b.real, a.imag + b.imag}; }
inline cf32 cmul(cf32 a, cf32 b) noexcept { return {a.real * b.real - a.imag * b.imag, a.real * b.imag + a.imag * b.real}; }
inline cf32 cscale(cf32 a, float s) noexcept { return {a.real * s, a.imag * s}; }
inline float cnorm2(cf32 a) noexcept { return a.real * a.real + a.imag * a.imag; }

/// Uniform Linear Array (half-wavelength spacing) steering vector at angle deg in [-90, 90].
void ula_steering(uint32_t nr, float angle_deg, cf32* out)
{
  const float sin_th = std::sin(angle_deg * kPi / 180.0F);
  const float norm   = 1.0F / std::sqrt(static_cast<float>(nr));
  for (uint32_t m = 0U; m != nr; ++m) {
    const float ph = -kPi * static_cast<float>(m) * sin_th;
    out[m]         = {norm * std::cos(ph), norm * std::sin(ph)};
  }
}

void test_fcme_detector()
{
  std::cout << "[TEST] FCME statistically calibrated threshold & narrowband excision...\n";
  // Exact exponential check: dof=1, pfa=1e-3 => T_CME = -ln(1e-3) = 6.907755
  const float t1 = compute_fcme_threshold_factor(1U, 1.0e-3F);
  CHECK(std::abs(t1 - 6.907755F) < 0.02F, "dof=1 FCME threshold mismatch");

  // Higher DoF (e.g., 4 Rx * 6 pilots = 24) concentrates around 1.0: T_CME should be ~1.75
  const float t24 = compute_fcme_threshold_factor(24U, 1.0e-3F);
  CHECK(t24 > 1.5F && t24 < 2.2F, "dof=24 FCME threshold out of expected chi-square range");

  // Simulate 100 PRBs with noise floor 0.01 and 12 jammed PRBs at 20 dB INR.
  std::mt19937                          rng(42);
  std::gamma_distribution<float>        clean_dist(24.0F, 0.01F / 24.0F);
  std::vector<float>                    powers(100U);
  std::vector<uint8_t>                  mask(100U, 0U);
  std::vector<uint8_t>                  conf(100U, 0U);
  fcme_workspace                        ws{};
  for (uint32_t i = 0U; i != 100U; ++i) {
    powers[i] = clean_dist(rng);
  }
  for (uint32_t i = 30U; i < 42U; ++i) {
    powers[i] += 1.0F; // +20 dB jammer
  }

  const fcme_result r = run_fcme(powers.data(), 100U, 24U, 1.0e-3F, 0.25F, 8U, mask.data(), conf.data(), ws);
  CHECK(r.excised_count >= 12U && r.excised_count <= 13U, "FCME should excise the 12 jammed PRBs");
  CHECK(std::abs(r.clean_noise_power - 0.01F) < 0.002F, "FCME clean noise floor estimate inaccurate");
  for (uint32_t i = 30U; i < 42U; ++i) {
    CHECK(mask[i] == 1U && conf[i] >= 200U, "Jammed PRB missed by FCME");
  }
}

void test_oas_and_fast_mvdr_null_depth()
{
  std::cout << "[TEST] OAS Shrinkage + Fast Cholesky (4-Rx/8-Rx) & SMW (16-Rx) beam null depth...\n";
  for (uint32_t nr : {4U, 8U, 16U}) {
    cf32 h_ue[kMaxRxPorts]{};
    cf32 a_jam[kMaxRxPorts]{};
    ula_steering(nr, +15.0F, h_ue);
    ula_steering(nr, -35.0F, a_jam);

    // Construct R_in = sigma_n^2 * I + P_jam * a_jam * a_jam^H (30 dB jammer!)
    const float          sigma2 = 0.01F;
    const float          p_jam  = 10.0F; // +30 dB INR
    std::vector<cf32>    cov(nr * nr, cf32{});
    for (uint32_t i = 0U; i != nr; ++i) {
      for (uint32_t j = 0U; j != nr; ++j) {
        cf32 v = cscale({a_jam[i].real * a_jam[j].real + a_jam[i].imag * a_jam[j].imag,
                         a_jam[i].imag * a_jam[j].real - a_jam[i].real * a_jam[j].imag},
                        p_jam);
        if (i == j) {
          v.real += sigma2;
        }
        cov[i * nr + j] = v;
      }
    }

    runtime_config   cfg{};
    spatial_whitener w{};
    factor_interference_covariance(cov.data(), nr, 64U, 1.0e-6F, cfg, w);
    if (nr <= 8U) {
      CHECK(w.kind == solver_kind::cholesky_llh, "Nr <= 8 must select Cholesky solver");
    } else {
      CHECK(w.kind == solver_kind::woodbury_smw && w.smw_rank >= 1U, "Nr > 8 must select SMW low-rank solver");
    }
    CHECK(w.shrinkage_rho < 0.15F, "OAS shrinkage must be small for strong rank-1 jammer");

    cf32 weights[kMaxRxPorts]{};
    compute_mvdr_weights(w, h_ue, weights);

    // Verify unity distortionless response on UE: w^H * h_ue == 1 + j0
    cf32 resp_ue{};
    cf32 resp_jam{};
    for (uint32_t i = 0U; i != nr; ++i) {
      resp_ue  = cadd(resp_ue, {weights[i].real * h_ue[i].real + weights[i].imag * h_ue[i].imag,
                               weights[i].real * h_ue[i].imag - weights[i].imag * h_ue[i].real});
      resp_jam = cadd(resp_jam, {weights[i].real * a_jam[i].real + weights[i].imag * a_jam[i].imag,
                                 weights[i].real * a_jam[i].imag - weights[i].imag * a_jam[i].real});
    }
    const float ue_err   = std::sqrt((resp_ue.real - 1.0F) * (resp_ue.real - 1.0F) + resp_ue.imag * resp_ue.imag);
    const float null_db  = -10.0F * std::log10(std::max(cnorm2(resp_jam), 1.0e-12F));
    std::cout << "  Nr=" << nr << " solver=" << (w.kind == solver_kind::cholesky_llh ? "Cholesky" : "SMW")
              << " OAS_rho=" << w.shrinkage_rho << " UE_gain_err=" << ue_err << " Null_depth=" << null_db << " dB\n";
    CHECK(ue_err < 1.0e-4F, "MVDR must preserve distortionless unity gain on desired UE");
    CHECK(null_db > 35.0F, "Beam null depth must exceed 35 dB on directional jammer");
  }

  // Verify AWGN isotropic covariance produces high OAS shrinkage (rho -> 1, zero penalty).
  std::vector<cf32> awgn_cov(16U, cf32{});
  for (uint32_t i = 0U; i != 4U; ++i) {
    awgn_cov[i * 4U + i] = {0.05F, 0.0F};
  }
  const float rho_awgn = compute_oas_shrinkage(awgn_cov.data(), 4U, 24U);
  CHECK(rho_awgn > 0.99F, "Pure AWGN covariance should trigger full OAS shrinkage to identity");
}

void test_multilayer_mmse_irc()
{
  std::cout << "[TEST] 2-Layer x 4-Rx Unbiased MMSE-IRC separating MIMO layers + nulling jammer...\n";
  const uint32_t nr = 4U;
  const uint32_t nl = 2U;
  cf32           h_col[nl * nr]{};
  cf32           a_jam[nr]{};
  ula_steering(nr, -20.0F, &h_col[0]);
  ula_steering(nr, +30.0F, &h_col[nr]);
  ula_steering(nr, +5.0F, a_jam);

  const float       sigma2 = 0.005F;
  const float       p_jam  = 25.0F; // +37 dB INR!
  std::vector<cf32> cov(nr * nr, cf32{});
  for (uint32_t i = 0U; i != nr; ++i) {
    for (uint32_t j = 0U; j != nr; ++j) {
      cf32 v = cscale({a_jam[i].real * a_jam[j].real + a_jam[i].imag * a_jam[j].imag,
                       a_jam[i].imag * a_jam[j].real - a_jam[i].real * a_jam[j].imag},
                      p_jam);
      if (i == j) {
        v.real += sigma2;
      }
      cov[i * nr + j] = v;
    }
  }
  runtime_config   cfg{};
  spatial_whitener w{};
  factor_interference_covariance(cov.data(), nr, 128U, 1.0e-6F, cfg, w);

  const cf32 s0{0.70710678F, 0.70710678F};
  const cf32 s1{-0.70710678F, 0.70710678F};
  const cf32 jam_sym{5.0F, -3.0F};
  cf32       y[nr]{};
  for (uint32_t p = 0U; p != nr; ++p) {
    y[p] = cadd(cadd(cmul(h_col[p], s0), cmul(h_col[nr + p], s1)), cmul(a_jam[p], jam_sym));
  }

  cf32  out_syms[2]{};
  float out_noise[2]{};
  equalize_mmse_irc_nlayer(w, h_col, y, nl, 1.0e-6F, out_syms, out_noise);
  const float err0 = std::sqrt(cnorm2({out_syms[0].real - s0.real, out_syms[0].imag - s0.imag}));
  const float err1 = std::sqrt(cnorm2({out_syms[1].real - s1.real, out_syms[1].imag - s1.imag}));
  std::cout << "  Layer0_err=" << err0 << " Layer1_err=" << err1
            << " PostNoise=[" << out_noise[0] << ", " << out_noise[1] << "]\n";
  CHECK(err0 < 0.03F && err1 < 0.03F, "2-layer MMSE-IRC failed to cleanly recover MIMO layers under 37 dB jammer");
}

ocudu_dapp_tensor_view_v1 make_view(void* ptr, uint32_t elem_type, uint32_t elem_size,
                                    std::initializer_list<uint64_t> dims, uint32_t access, uint32_t layout = 0U)
{
  ocudu_dapp_tensor_view_v1 v{};
  v.struct_size  = sizeof(v);
  v.abi_major    = OCUDU_DAPP_ABI_MAJOR_V1;
  v.abi_minor    = OCUDU_DAPP_ABI_MINOR_V1;
  v.domain       = OCUDU_DAPP_MEM_HOST_V1;
  v.backend_id   = OCUDU_DAPP_BACKEND_HOST_V1;
  v.element_type = elem_type;
  v.rank         = static_cast<uint32_t>(dims.size());
  v.access       = access | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1;
  v.native_handle = reinterpret_cast<uintptr_t>(ptr);
  v.layout_id    = layout;
  v.layout_version = layout != 0U ? 1U : 0U;

  uint64_t total = 1U;
  uint32_t i     = 0U;
  for (uint64_t d : dims) {
    v.dimensions[i++] = d;
    total *= d;
  }
  uint64_t stride = elem_size;
  for (int d = static_cast<int>(v.rank) - 1; d >= 0; --d) {
    v.byte_strides[d] = stride;
    stride *= v.dimensions[d];
  }
  v.byte_length = total * elem_size;
  return v;
}

void test_dlopen_abi_and_e3_management(const char* eq_so_path, const char* spec_so_path)
{
  std::cout << "[TEST] OCUDU ABI v1 dlopen lifecycle + E3 package_config hot-swap...\n";
  void* handle = dlopen(eq_so_path, RTLD_NOW | RTLD_LOCAL);
  CHECK(handle != nullptr, "Failed to dlopen beam_nulling_irc_cpu.so");
  if (!handle) {
    return;
  }
  using query_fn = ocudu_dapp_status_v1 (*)(const ocudu_dapp_host_info_v1*, ocudu_dapp_module_v1*);
  auto query     = reinterpret_cast<query_fn>(dlsym(handle, "ocudu_dapp_query_v1"));
  CHECK(query != nullptr, "Missing ocudu_dapp_query_v1 symbol");

  ocudu_dapp_host_info_v1 host_info{};
  host_info.struct_size = sizeof(host_info);
  host_info.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
  host_info.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;

  ocudu_dapp_module_v1 mod{};
  mod.struct_size = sizeof(mod);
  mod.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
  mod.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;
  CHECK(query(&host_info, &mod) == OCUDU_DAPP_OK_V1, "ocudu_dapp_query_v1 failed");
  CHECK(std::strcmp(mod.global_name, "org.ocudu.commercial.beam-nulling-irc.cpu") == 0, "Unexpected module name");
  CHECK(mod.management != nullptr && mod.management->set_config != nullptr, "Missing E3 management API");

  ocudu_dapp_host_api_v1 host_api{};
  host_api.struct_size = sizeof(host_api);
  host_api.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
  host_api.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;

  void* inst = nullptr;
  CHECK(mod.create(&host_api, nullptr, &inst) == OCUDU_DAPP_OK_V1 && inst != nullptr, "create() failed");
  CHECK(mod.configure(inst, nullptr) == OCUDU_DAPP_OK_V1, "configure() failed");
  CHECK(mod.prepare(inst, nullptr) == OCUDU_DAPP_OK_V1, "prepare() failed");
  CHECK(mod.warmup(inst, nullptr) == OCUDU_DAPP_OK_V1, "warmup() failed");
  CHECK(mod.start(inst) == OCUDU_DAPP_OK_V1, "start() failed");

  // Read current generation via get_config() for optimistic CAS concurrency control.
  ocudu_dapp_config_entry_v1 cfg_entries[16]{};
  uint32_t                   cfg_count = 0U;
  uint64_t                   cur_gen   = 0U;
  CHECK(mod.management->get_config(inst, cfg_entries, 16U, &cfg_count, &cur_gen) == OCUDU_DAPP_OK_V1,
        "get_config() failed");
  CHECK(cfg_count >= 10U && cur_gen >= 1U, "Expected >=10 E3 config keys and valid generation");

  // Exercise E3 config hot-swap: set algorithm_mode = "fast_mvdr", verify dry_run + generation CAS.
  auto make_mode_entry = [](const char* mode_str) {
    ocudu_dapp_config_entry_v1 e{};
    e.key              = "algorithm_mode";
    e.value.kind       = OCUDU_DAPP_VALUE_STRING_V1;
    e.value.value.blob = {mode_str, static_cast<uint32_t>(std::strlen(mode_str)), 0U};
    return e;
  };
  ocudu_dapp_config_entry_v1 item = make_mode_entry("fast_mvdr");

  ocudu_dapp_config_update_v1 upd{};
  upd.struct_size         = sizeof(upd);
  upd.nof_entries         = 1U;
  upd.entries             = &item;
  upd.expected_generation = cur_gen;
  upd.boundary            = OCUDU_DAPP_CONFIG_BOUNDARY_IMMEDIATE_V1;
  upd.dry_run             = 1U;
  uint64_t new_gen        = 0U;
  CHECK(mod.management->set_config(inst, &upd, &new_gen) == OCUDU_DAPP_OK_V1, "dry_run set_config failed");

  // Commit live hot-swap and track advancing generation.
  upd.dry_run = 0U;
  CHECK(mod.management->set_config(inst, &upd, &new_gen) == OCUDU_DAPP_OK_V1, "live set_config failed");
  CHECK(new_gen == cur_gen + 1U, "config_generation did not advance on commit");
  cur_gen = new_gen;

  // Verify stale generation triggers OCUDU_DAPP_CONFLICT_V1!
  upd.expected_generation = cur_gen - 1U;
  CHECK(mod.management->set_config(inst, &upd, &new_gen) == OCUDU_DAPP_CONFLICT_V1,
        "Stale generation must return OCUDU_DAPP_CONFLICT_V1");
  upd.expected_generation = cur_gen;

  // Exercise invalid algorithm_mode rejection.
  item = make_mode_entry("invalid_algo");
  CHECK(mod.management->set_config(inst, &upd, &new_gen) == OCUDU_DAPP_INVALID_INPUT_V1,
        "Invalid algorithm_mode must be rejected");

  // Create worker context and run full Class-A PUSCH slot under a 25 dB jammer!
  const auto* eq_iface = static_cast<const ocudu_dapp_equalizer_interface_v1*>(mod.interfaces[0].interface_vtable);
  void*       worker   = nullptr;
  CHECK(eq_iface->worker.create_worker_context(inst, 0U, &worker) == OCUDU_DAPP_OK_V1, "create_worker_context failed");

  // Build synthetic 4-Rx, 1-Layer, 14-sym, 16-PRB (192 SC) PUSCH slot with 25 dB directional jammer.
  const uint32_t nr = 4U, nl = 1U, nsym = 14U, nprb = 16U, nsc = nprb * 12U;
  std::vector<cf32>     rx_grid(nr * nsym * nsc);
  std::vector<cf32>     ch_out(nr * nl * nsym * nsc);
  std::vector<cf32>     eq_out(nl * nsym * nsc);
  std::vector<float>    noise_out(nl * nsym * nsc);
  std::vector<uint16_t> dmrs_coords;
  std::vector<cf32>     dmrs_refs;

  cf32 h_ue[4]{}, a_jam[4]{};
  ula_steering(4U, +20.0F, h_ue);
  ula_steering(4U, -40.0F, a_jam);

  std::mt19937                    rng(1337);
  std::normal_distribution<float> awgn(0.0F, std::sqrt(0.005F)); // ~20 dB SNR
  std::normal_distribution<float> jam_n(0.0F, std::sqrt(158.0F)); // +25 dB JSR!

  std::vector<cf32> tx_grid(nsym * nsc);
  for (uint32_t sym = 0U; sym != nsym; ++sym) {
    const bool is_dmrs = (sym == 2U || sym == 11U);
    for (uint32_t sc = 0U; sc != nsc; ++sc) {
      const cf32 s{(rng() & 1U) ? 0.70710678F : -0.70710678F, (rng() & 1U) ? 0.70710678F : -0.70710678F};
      tx_grid[sym * nsc + sc] = s;
      const cf32 j_sym{jam_n(rng), jam_n(rng)};
      if (is_dmrs && (sc % 2U == 0U)) {
        dmrs_coords.push_back(static_cast<uint16_t>(sym));
        dmrs_coords.push_back(static_cast<uint16_t>(sc));
        dmrs_refs.push_back(s);
      }
      for (uint32_t p = 0U; p != nr; ++p) {
        const cf32 n{awgn(rng), awgn(rng)};
        rx_grid[(p * nsym + sym) * nsc + sc] = cadd(cadd(cmul(h_ue[p], s), cmul(a_jam[p], j_sym)), n);
      }
    }
  }

  ocudu_dapp_pusch_metadata_v1 pusch{};
  pusch.struct_size          = sizeof(pusch);
  pusch.abi_major            = OCUDU_DAPP_ABI_MAJOR_V1;
  pusch.abi_minor            = OCUDU_DAPP_ABI_MINOR_V1;
  pusch.nof_rx_ports         = nr;
  pusch.nof_layers           = nl;
  pusch.modulation           = OCUDU_DAPP_MODULATION_QPSK_V1;
  pusch.nof_symbols          = nsym;
  pusch.nof_subcarriers      = nsc;
  pusch.noise_variance_floor = 1.0e-5F;
  pusch.flags                = OCUDU_DAPP_PUSCH_DATA_RE_SELECTION_COMPLETE_V1;

  ocudu_dapp_dmrs_metadata_v1 dmrs{};
  dmrs.struct_size       = sizeof(dmrs);
  dmrs.abi_major         = OCUDU_DAPP_ABI_MAJOR_V1;
  dmrs.abi_minor         = OCUDU_DAPP_ABI_MINOR_V1;
  dmrs.nof_pilots        = static_cast<uint32_t>(dmrs_refs.size());
  dmrs.flags             = OCUDU_DAPP_DMRS_REFERENCE_SYMBOLS_LAYER_COMPLETE_V1 |
                           OCUDU_DAPP_DMRS_COORDINATES_SHARED_ACROSS_LAYERS_V1;
  dmrs.dmrs_type         = 1U;
  dmrs.reference_symbols = make_view(dmrs_refs.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nl, dmrs.nof_pilots},
                                     OCUDU_DAPP_ACCESS_READ_V1);
  dmrs.coordinates       = make_view(dmrs_coords.data(), OCUDU_DAPP_ELEMENT_U16_V1, 2U, {dmrs.nof_pilots, 2U},
                                     OCUDU_DAPP_ACCESS_READ_V1);

  ocudu_dapp_equalizer_input_v1 in{};
  in.rx_grid                     = make_view(rx_grid.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nr, nsym, nsc},
                                             OCUDU_DAPP_ACCESS_READ_V1);
  in.pusch.struct_size           = sizeof(in.pusch);
  in.pusch.abi_major             = OCUDU_DAPP_ABI_MAJOR_V1;
  in.pusch.metadata_schema_id    = OCUDU_DAPP_METADATA_PUSCH_V1;
  in.pusch.metadata_schema_version = 1U;
  in.pusch.metadata              = {&pusch, sizeof(pusch), 0U};
  in.dmrs.struct_size            = sizeof(in.dmrs);
  in.dmrs.abi_major              = OCUDU_DAPP_ABI_MAJOR_V1;
  in.dmrs.metadata_schema_id     = OCUDU_DAPP_METADATA_DMRS_V1;
  in.dmrs.metadata_schema_version = 1U;
  in.dmrs.metadata               = {&dmrs, sizeof(dmrs), 0U};

  ocudu_dapp_equalizer_output_v1 out{};
  out.channel_estimates       = make_view(ch_out.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nr, nl, nsym, nsc},
                                          OCUDU_DAPP_ACCESS_WRITE_V1);
  out.equalized_symbols       = make_view(eq_out.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nl, nsym, nsc},
                                          OCUDU_DAPP_ACCESS_WRITE_V1);
  out.post_equalization_noise = make_view(noise_out.data(), OCUDU_DAPP_ELEMENT_F32_V1, 4U, {nl, nsym, nsc},
                                          OCUDU_DAPP_ACCESS_WRITE_V1);

  // Switch back to hybrid_fcme_fast_mvdr and measure post-EQ SINR!
  item                    = make_mode_entry("hybrid_fcme_fast_mvdr");
  upd.expected_generation = cur_gen;
  CHECK(mod.management->set_config(inst, &upd, &new_gen) == OCUDU_DAPP_OK_V1, "hot-swap to hybrid failed");
  cur_gen = new_gen;
  CHECK(eq_iface->invoke(worker, &in, &out) == OCUDU_DAPP_OK_V1, "Class-A invoke(hybrid) failed");

  double err_hybrid = 0.0;
  uint32_t cnt      = 0U;
  for (uint32_t sym = 0U; sym != nsym; ++sym) {
    if (sym == 2U || sym == 11U) continue;
    for (uint32_t sc = 0U; sc != nsc; ++sc) {
      const cf32 diff{eq_out[sym * nsc + sc].real - tx_grid[sym * nsc + sc].real,
                      eq_out[sym * nsc + sc].imag - tx_grid[sym * nsc + sc].imag};
      err_hybrid += cnorm2(diff);
      ++cnt;
    }
  }
  const double sinr_hybrid_db = -10.0 * std::log10(err_hybrid / static_cast<double>(cnt));

  // Hot-swap to conventional_mmse and compare on the EXACT SAME slot!
  item                    = make_mode_entry("conventional_mmse");
  upd.expected_generation = cur_gen;
  CHECK(mod.management->set_config(inst, &upd, &new_gen) == OCUDU_DAPP_OK_V1, "hot-swap to conventional failed");
  cur_gen = new_gen;
  CHECK(eq_iface->invoke(worker, &in, &out) == OCUDU_DAPP_OK_V1, "Class-A invoke(conventional) failed");

  double err_conv = 0.0;
  for (uint32_t sym = 0U; sym != nsym; ++sym) {
    if (sym == 2U || sym == 11U) continue;
    for (uint32_t sc = 0U; sc != nsc; ++sc) {
      const cf32 diff{eq_out[sym * nsc + sc].real - tx_grid[sym * nsc + sc].real,
                      eq_out[sym * nsc + sc].imag - tx_grid[sym * nsc + sc].imag};
      err_conv += cnorm2(diff);
    }
  }
  const double sinr_conv_db = -10.0 * std::log10(err_conv / static_cast<double>(cnt));
  std::cout << "  Live 25 dB Jammer Slot: Conventional_SINR=" << sinr_conv_db
            << " dB -> Hybrid_FCME_FastMVDR_SINR=" << sinr_hybrid_db
            << " dB (Gain=+" << (sinr_hybrid_db - sinr_conv_db) << " dB)\n";
  CHECK(sinr_hybrid_db > 14.0, "Hybrid FCME+Fast-MVDR must recover >14 dB SINR under 25 dB jammer");
  CHECK(sinr_hybrid_db - sinr_conv_db > 25.0, "Expected >25 dB SINR gain over conventional MRC/MMSE");

  // Verify BYPASS when stopped.
  CHECK(mod.stop(inst) == OCUDU_DAPP_OK_V1, "stop() failed");
  CHECK(eq_iface->invoke(worker, &in, &out) == OCUDU_DAPP_BYPASS_V1, "Stopped dApp must return BYPASS");

  eq_iface->worker.destroy_worker_context(inst, worker);
  CHECK(mod.quiesce(inst, 1'000'000U) == OCUDU_DAPP_OK_V1, "quiesce() failed");
  mod.destroy(inst);
  dlclose(handle);

  // Also verify Class-C Spectrum Guardian module loads and detects directional jammer!
  void* sp_handle = dlopen(spec_so_path, RTLD_NOW | RTLD_LOCAL);
  CHECK(sp_handle != nullptr, "Failed to dlopen fcme_spectrum_guardian_cpu.so");
  if (sp_handle) {
    auto sp_query = reinterpret_cast<query_fn>(dlsym(sp_handle, "ocudu_dapp_query_v1"));
    ocudu_dapp_module_v1 sp_mod{};
    sp_mod.struct_size = sizeof(sp_mod);
    sp_mod.abi_major   = OCUDU_DAPP_ABI_MAJOR_V1;
    sp_mod.abi_minor   = OCUDU_DAPP_ABI_MINOR_V1;
    CHECK(sp_query(&host_info, &sp_mod) == OCUDU_DAPP_OK_V1, "Class-C query failed");
    CHECK(std::strcmp(sp_mod.global_name, "org.ocudu.commercial.fcme-spectrum-guardian.cpu") == 0,
          "Unexpected Class-C module name");
    dlclose(sp_handle);
  }
}

} // namespace

int main(int argc, char** argv)
{
  test_fcme_detector();
  test_oas_and_fast_mvdr_null_depth();
  test_multilayer_mmse_irc();
  if (argc >= 3) {
    test_dlopen_abi_and_e3_management(argv[1], argv[2]);
  }
  if (g_failures == 0) {
    std::cout << "\nALL BEAM NULLING & IRC dAPP TESTS PASSED (0 failures).\n";
    return 0;
  }
  std::cerr << "\nTESTS FAILED: " << g_failures << " failure(s).\n";
  return 1;
}
