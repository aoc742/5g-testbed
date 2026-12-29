// SPDX-License-Identifier: BSD-3-Clause-Clear
// Commercial RF & Real-Time Performance Benchmark Suite for Beam Nulling & IRC dApp
//
// Generates measured CSV datasets for plots and executive presentation:
//   1. beampattern.csv            — 8-Rx ULA spatial array factor (MRC vs Fast OAS-MVDR)
//   2. sinr_vs_jsr.csv            — Post-EQ SINR & EVM vs JSR (-5..+35 dB) across all 5 algorithms
//   3. snapshot_robustness.csv    — Finite-snapshot stability (1..16 PRBs: SMI vs Fixed vs OAS)
//   4. fcme_narrowband.csv        — Narrowband/pulsed jammer excision (5%..45% PRBs jammed)
//   5. realtime_latency.csv       — Per-slot P50/P95/P99/P99.9/Max latency (us) across 5G NR configs

#include "beam_nulling_irc/config.h"
#include "beam_nulling_irc/fast_mvdr_irc.h"
#include "beam_nulling_irc/fcme_detector.h"
#include "beam_nulling_irc/pusch_beam_nulling_pipeline.h"
#include "beam_nulling_irc/spectrum_fcme_guardian.h"
#include <algorithm>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <random>
#include <string>
#include <vector>

using namespace ocudu::dapp::beam_nulling;

namespace {

constexpr float kPi = 3.14159265358979323846F;

inline cf32 cadd(cf32 a, cf32 b) noexcept { return {a.real + b.real, a.imag + b.imag}; }
inline cf32 cmul(cf32 a, cf32 b) noexcept { return {a.real * b.real - a.imag * b.imag, a.real * b.imag + a.imag * b.real}; }
inline cf32 cscale(cf32 a, float s) noexcept { return {a.real * s, a.imag * s}; }
inline float cnorm2(cf32 a) noexcept { return a.real * a.real + a.imag * a.imag; }

void ula_steering(uint32_t nr, float angle_deg, cf32* out)
{
  const float sin_th = std::sin(angle_deg * kPi / 180.0F);
  const float norm   = 1.0F / std::sqrt(static_cast<float>(nr));
  for (uint32_t m = 0U; m != nr; ++m) {
    const float ph = -kPi * static_cast<float>(m) * sin_th;
    out[m]         = {norm * std::cos(ph), norm * std::sin(ph)};
  }
}

ocudu_dapp_tensor_view_v1 make_view(void* ptr, uint32_t elem_type, uint32_t elem_size,
                                    std::initializer_list<uint64_t> dims, uint32_t access)
{
  ocudu_dapp_tensor_view_v1 v{};
  v.struct_size   = sizeof(v);
  v.abi_major     = OCUDU_DAPP_ABI_MAJOR_V1;
  v.abi_minor     = OCUDU_DAPP_ABI_MINOR_V1;
  v.domain        = OCUDU_DAPP_MEM_HOST_V1;
  v.backend_id    = OCUDU_DAPP_BACKEND_HOST_V1;
  v.element_type  = elem_type;
  v.rank          = static_cast<uint32_t>(dims.size());
  v.access        = access | OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1;
  v.native_handle = reinterpret_cast<uintptr_t>(ptr);
  uint64_t total  = 1U;
  uint32_t i      = 0U;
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

void run_beampattern_bench(const std::filesystem::path& out_dir)
{
  const uint32_t nr = 8U;
  cf32           h_ue[8]{}, j1[8]{}, j2[8]{};
  ula_steering(nr, +15.0F, h_ue);
  ula_steering(nr, -35.0F, j1);
  ula_steering(nr, +50.0F, j2);

  const float       sigma2 = 0.01F;
  const float       p_j1   = 10.0F; // +30 dB
  const float       p_j2   = 3.16F; // +25 dB
  std::vector<cf32> cov(nr * nr, cf32{});
  for (uint32_t i = 0U; i != nr; ++i) {
    for (uint32_t j = 0U; j != nr; ++j) {
      cf32 v1 = cscale({j1[i].real * j1[j].real + j1[i].imag * j1[j].imag,
                        j1[i].imag * j1[j].real - j1[i].real * j1[j].imag},
                       p_j1);
      cf32 v2 = cscale({j2[i].real * j2[j].real + j2[i].imag * j2[j].imag,
                        j2[i].imag * j2[j].real - j2[i].real * j2[j].imag},
                       p_j2);
      cov[i * nr + j] = cadd(v1, v2);
      if (i == j) cov[i * nr + j].real += sigma2;
    }
  }

  runtime_config   cfg{};
  spatial_whitener w{};
  factor_interference_covariance(cov.data(), nr, 96U, 1.0e-6F, cfg, w);
  cf32 w_mvdr[8]{};
  compute_mvdr_weights(w, h_ue, w_mvdr);

  std::ofstream f(out_dir / "beampattern.csv");
  f << "angle_deg,mrc_gain_db,fast_mvdr_gain_db\n";
  for (int deg_x2 = -180; deg_x2 <= 180; ++deg_x2) {
    const float deg = 0.5F * static_cast<float>(deg_x2);
    cf32        a[8]{};
    ula_steering(nr, deg, a);
    cf32 r_mrc{}, r_mvdr{};
    for (uint32_t m = 0U; m != nr; ++m) {
      r_mrc  = cadd(r_mrc, {h_ue[m].real * a[m].real + h_ue[m].imag * a[m].imag,
                            h_ue[m].real * a[m].imag - h_ue[m].imag * a[m].real});
      r_mvdr = cadd(r_mvdr, {w_mvdr[m].real * a[m].real + w_mvdr[m].imag * a[m].imag,
                             w_mvdr[m].real * a[m].imag - w_mvdr[m].imag * a[m].real});
    }
    const float db_mrc  = 10.0F * std::log10(std::max(cnorm2(r_mrc), 1.0e-9F));
    const float db_mvdr = 10.0F * std::log10(std::max(cnorm2(r_mvdr), 1.0e-9F));
    f << std::fixed << std::setprecision(2) << deg << "," << db_mrc << "," << db_mvdr << "\n";
  }
}

struct slot_harness {
  uint32_t              nr, nl, nsym, nprb, nsc;
  std::vector<cf32>     rx_grid, tx_grid, ch_out, eq_out, dmrs_refs;
  std::vector<float>    noise_out;
  std::vector<uint16_t> dmrs_coords;
  ocudu_dapp_pusch_metadata_v1   pusch{};
  ocudu_dapp_dmrs_metadata_v1    dmrs{};
  ocudu_dapp_equalizer_input_v1  in{};
  ocudu_dapp_equalizer_output_v1 out{};

  slot_harness(uint32_t nr_, uint32_t nl_, uint32_t nprb_)
      : nr(nr_), nl(nl_), nsym(14U), nprb(nprb_), nsc(nprb_ * 12U),
        rx_grid(nr * nsym * nsc), tx_grid(nl * nsym * nsc),
        ch_out(nr * nl * nsym * nsc), eq_out(nl * nsym * nsc), noise_out(nl * nsym * nsc)
  {
    for (uint32_t sym : {2U, 11U}) {
      for (uint32_t sc = 0U; sc < nsc; sc += 2U) {
        dmrs_coords.push_back(static_cast<uint16_t>(sym));
        dmrs_coords.push_back(static_cast<uint16_t>(sc));
      }
    }
    const uint32_t np = static_cast<uint32_t>(dmrs_coords.size() / 2U);
    dmrs_refs.resize(nl * np);

    pusch.struct_size          = sizeof(pusch);
    pusch.abi_major            = OCUDU_DAPP_ABI_MAJOR_V1;
    pusch.abi_minor            = OCUDU_DAPP_ABI_MINOR_V1;
    pusch.nof_rx_ports         = nr;
    pusch.nof_layers           = nl;
    pusch.modulation           = OCUDU_DAPP_MODULATION_QAM16_V1;
    pusch.nof_symbols          = nsym;
    pusch.nof_subcarriers      = nsc;
    pusch.noise_variance_floor = 1.0e-5F;
    pusch.flags                = OCUDU_DAPP_PUSCH_DATA_RE_SELECTION_COMPLETE_V1;

    dmrs.struct_size       = sizeof(dmrs);
    dmrs.abi_major         = OCUDU_DAPP_ABI_MAJOR_V1;
    dmrs.abi_minor         = OCUDU_DAPP_ABI_MINOR_V1;
    dmrs.nof_pilots        = np;
    dmrs.flags             = OCUDU_DAPP_DMRS_REFERENCE_SYMBOLS_LAYER_COMPLETE_V1 |
                             OCUDU_DAPP_DMRS_COORDINATES_SHARED_ACROSS_LAYERS_V1;
    dmrs.dmrs_type         = 1U;
    dmrs.reference_symbols = make_view(dmrs_refs.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nl, np},
                                       OCUDU_DAPP_ACCESS_READ_V1);
    dmrs.coordinates       = make_view(dmrs_coords.data(), OCUDU_DAPP_ELEMENT_U16_V1, 2U, {np, 2U},
                                       OCUDU_DAPP_ACCESS_READ_V1);

    in.rx_grid                      = make_view(rx_grid.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nr, nsym, nsc},
                                                OCUDU_DAPP_ACCESS_READ_V1);
    in.pusch.struct_size            = sizeof(in.pusch);
    in.pusch.abi_major              = OCUDU_DAPP_ABI_MAJOR_V1;
    in.pusch.metadata_schema_id     = OCUDU_DAPP_METADATA_PUSCH_V1;
    in.pusch.metadata_schema_version = 1U;
    in.pusch.metadata               = {&pusch, sizeof(pusch), 0U};
    in.dmrs.struct_size             = sizeof(in.dmrs);
    in.dmrs.abi_major               = OCUDU_DAPP_ABI_MAJOR_V1;
    in.dmrs.metadata_schema_id      = OCUDU_DAPP_METADATA_DMRS_V1;
    in.dmrs.metadata_schema_version = 1U;
    in.dmrs.metadata                = {&dmrs, sizeof(dmrs), 0U};

    out.channel_estimates       = make_view(ch_out.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nr, nl, nsym, nsc},
                                            OCUDU_DAPP_ACCESS_WRITE_V1);
    out.equalized_symbols       = make_view(eq_out.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nl, nsym, nsc},
                                            OCUDU_DAPP_ACCESS_WRITE_V1);
    out.post_equalization_noise = make_view(noise_out.data(), OCUDU_DAPP_ELEMENT_F32_V1, 4U, {nl, nsym, nsc},
                                            OCUDU_DAPP_ACCESS_WRITE_V1);
  }

  void synthesize(std::mt19937& rng, float snr_db, float jsr_db, uint32_t nof_jammers, float jam_prb_fraction = 1.0F)
  {
    cf32 h_ue[kMaxLayers][kMaxRxPorts]{};
    ula_steering(nr, +15.0F, h_ue[0]);
    if (nl >= 2U) ula_steering(nr, -25.0F, h_ue[1]);

    const float jam_angles[3] = {-35.0F, +50.0F, -65.0F};
    cf32        a_jam[3][kMaxRxPorts]{};
    for (uint32_t j = 0U; j != std::min<uint32_t>(nof_jammers, 3U); ++j) {
      ula_steering(nr, jam_angles[j], a_jam[j]);
    }

    const float snr_lin  = std::pow(10.0F, snr_db / 10.0F);
    const float sigma_n  = std::sqrt(1.0F / (2.0F * snr_lin * static_cast<float>(nr)));
    const float jsr_lin  = std::pow(10.0F, jsr_db / 10.0F);
    const float sigma_j  = nof_jammers > 0U ? std::sqrt(jsr_lin / (2.0F * static_cast<float>(nof_jammers))) : 0.0F;
    const uint32_t jam_prb_end = static_cast<uint32_t>(std::round(jam_prb_fraction * static_cast<float>(nprb)));

    std::normal_distribution<float> nd(0.0F, sigma_n);
    std::normal_distribution<float> jd(0.0F, sigma_j);

    uint32_t p_idx = 0U;
    for (uint32_t sym = 0U; sym != nsym; ++sym) {
      const bool is_dmrs = (sym == 2U || sym == 11U);
      for (uint32_t sc = 0U; sc != nsc; ++sc) {
        cf32 s_l[kMaxLayers]{};
        for (uint32_t l = 0U; l != nl; ++l) {
          s_l[l] = {(rng() & 1U) ? 0.70710678F : -0.70710678F, (rng() & 1U) ? 0.70710678F : -0.70710678F};
          // 2-layer CDM OCC on DM-RS pilots (+1, -1 on layer 1)
          if (is_dmrs && (sc % 2U == 0U) && nl == 2U && l == 1U && ((sc / 2U) & 1U) != 0U) {
            s_l[l] = {-s_l[l].real, -s_l[l].imag};
          }
          tx_grid[(l * nsym + sym) * nsc + sc] = s_l[l];
        }
        if (is_dmrs && (sc % 2U == 0U)) {
          for (uint32_t l = 0U; l != nl; ++l) {
            dmrs_refs[l * dmrs.nof_pilots + p_idx] = s_l[l];
          }
          ++p_idx;
        }
        const bool jammed_prb = (sc / 12U) < jam_prb_end;
        cf32       j_s[3]{};
        if (jammed_prb) {
          for (uint32_t j = 0U; j != std::min<uint32_t>(nof_jammers, 3U); ++j) {
            j_s[j] = {jd(rng), jd(rng)};
          }
        }
        for (uint32_t p = 0U; p != nr; ++p) {
          cf32 y{nd(rng), nd(rng)};
          for (uint32_t l = 0U; l != nl; ++l) {
            y = cadd(y, cmul(h_ue[l][p], s_l[l]));
          }
          if (jammed_prb) {
            for (uint32_t j = 0U; j != std::min<uint32_t>(nof_jammers, 3U); ++j) {
              y = cadd(y, cmul(a_jam[j][p], j_s[j]));
            }
          }
          rx_grid[(p * nsym + sym) * nsc + sc] = y;
        }
      }
    }
  }

  double measure_post_sinr_db() const
  {
    double err = 0.0;
    double sig = 0.0;
    for (uint32_t l = 0U; l != nl; ++l) {
      for (uint32_t sym = 0U; sym != nsym; ++sym) {
        if (sym == 2U || sym == 11U) continue;
        for (uint32_t sc = 0U; sc != nsc; ++sc) {
          const cf32 tx = tx_grid[(l * nsym + sym) * nsc + sc];
          const cf32 eq = eq_out[(l * nsym + sym) * nsc + sc];
          err += cnorm2({eq.real - tx.real, eq.imag - tx.imag});
          sig += cnorm2(tx);
        }
      }
    }
    return 10.0 * std::log10(sig / std::max(err, 1.0e-12));
  }
};

void run_sinr_vs_jsr_bench(const std::filesystem::path& out_dir)
{
  std::ofstream f(out_dir / "sinr_vs_jsr.csv");
  f << "jsr_db,conv_mrc_db,fcme_only_db,naive_smi_mvdr_db,fast_oas_mvdr_db,hybrid_fcme_fast_mvdr_db\n";

  slot_harness               h(4U, 1U, 51U); // 4-Rx, 1-Layer, 20 MHz (51 PRBs)
  beam_nulling_shared_state  shared{};
  pusch_worker_workspace     ws{};
  ws.reserve_for_commercial_envelope(16U, 4U, kMaxNrPrbs);
  std::mt19937 rng(2026);

  for (int jsr = -5; jsr <= 35; jsr += 5) {
    double acc[5]{};
    const int trials = 8;
    for (int t = 0; t < trials; ++t) {
      h.synthesize(rng, 20.0F, static_cast<float>(jsr), 2U, 1.0F); // 2 simultaneous directional jammers!

      auto eval = [&](algorithm_mode m, shrinkage_mode sm, float diag_load) {
        runtime_config c{};
        c.mode                   = m;
        c.shrinkage              = sm;
        c.diagonal_loading_floor = diag_load;
        c.prg_size_prbs          = 4U;
        shared.config.store(c);
        run_pusch_beam_nulling(h.in, h.out, shared, ws);
        return h.measure_post_sinr_db();
      };

      acc[0] += eval(algorithm_mode::conventional_mmse, shrinkage_mode::oas_analytical, 1.0e-4F);
      acc[1] += eval(algorithm_mode::fcme_excision, shrinkage_mode::oas_analytical, 1.0e-4F);
      acc[2] += eval(algorithm_mode::fast_mvdr, shrinkage_mode::none_smi, 1.0e-7F);
      acc[3] += eval(algorithm_mode::fast_mvdr, shrinkage_mode::oas_analytical, 1.0e-4F);
      acc[4] += eval(algorithm_mode::hybrid_fcme_fast_mvdr, shrinkage_mode::oas_analytical, 1.0e-4F);
    }
    f << jsr;
    for (int k = 0; k < 5; ++k) {
      f << "," << std::fixed << std::setprecision(2) << (acc[k] / trials);
    }
    f << "\n";
  }
}

void run_snapshot_robustness_bench(const std::filesystem::path& out_dir)
{
  std::ofstream f(out_dir / "snapshot_robustness.csv");
  f << "prg_prbs,snapshots,naive_smi_db,fixed_dl_db,oas_fast_mvdr_db,conv_mrc_db\n";

  slot_harness              h(8U, 1U, 32U); // 8-Rx array stressed by small PRG sizes!
  beam_nulling_shared_state shared{};
  pusch_worker_workspace    ws{};
  ws.reserve_for_commercial_envelope(16U, 4U, kMaxNrPrbs);
  std::mt19937 rng(777);

  for (uint32_t prg : {1U, 2U, 4U, 8U, 16U}) {
    double acc[4]{};
    const int trials = 10;
    for (int t = 0; t < trials; ++t) {
      h.synthesize(rng, 18.0F, 25.0F, 2U, 1.0F);
      auto eval = [&](algorithm_mode m, shrinkage_mode sm, float dl) {
        runtime_config c{};
        c.mode                   = m;
        c.shrinkage              = sm;
        c.diagonal_loading_floor = dl;
        c.prg_size_prbs          = prg;
        shared.config.store(c);
        run_pusch_beam_nulling(h.in, h.out, shared, ws);
        return h.measure_post_sinr_db();
      };
      acc[0] += eval(algorithm_mode::fast_mvdr, shrinkage_mode::none_smi, 1.0e-7F);
      acc[1] += eval(algorithm_mode::fast_mvdr, shrinkage_mode::fixed_diagonal_loading, 0.05F);
      acc[2] += eval(algorithm_mode::hybrid_fcme_fast_mvdr, shrinkage_mode::oas_analytical, 1.0e-4F);
      acc[3] += eval(algorithm_mode::conventional_mmse, shrinkage_mode::oas_analytical, 1.0e-4F);
    }
    f << prg << "," << (prg * 12U) << "," << std::fixed << std::setprecision(2)
      << (acc[0] / trials) << "," << (acc[1] / trials) << "," << (acc[2] / trials) << "," << (acc[3] / trials) << "\n";
  }
}

void run_fcme_narrowband_bench(const std::filesystem::path& out_dir)
{
  std::ofstream f(out_dir / "fcme_narrowband.csv");
  f << "jammed_pct,pd_pct,pfa_pct,noise_est_err_db,conv_sinr_db,fcme_1rx_sinr_db,hybrid_4rx_sinr_db\n";

  std::mt19937   rng(9001);
  fcme_workspace fws{};
  slot_harness   h1(1U, 1U, 51U);
  slot_harness   h4(4U, 1U, 51U);
  beam_nulling_shared_state shared{};
  pusch_worker_workspace    ws{};
  ws.reserve_for_commercial_envelope(16U, 4U, kMaxNrPrbs);

  for (int pct : {5, 10, 20, 30, 40}) {
    const uint32_t n_prb = 100U;
    const uint32_t n_jam = static_cast<uint32_t>(pct);
    uint64_t       tp = 0, fp = 0, tot_j = 0, tot_c = 0;
    double         noise_err_db = 0.0;
    const int      mc           = 40;
    std::gamma_distribution<float> clean_d(24.0F, 0.01F / 24.0F);
    std::vector<float>             pw(n_prb);
    std::vector<uint8_t>           mask(n_prb);
    for (int m = 0; m < mc; ++m) {
      for (uint32_t i = 0U; i != n_prb; ++i) pw[i] = clean_d(rng);
      for (uint32_t i = 0U; i != n_jam; ++i) pw[i] += 1.0F; // +20 dB narrowband jammer
      const auto r = run_fcme(pw.data(), n_prb, 24U, 1.0e-3F, 0.25F, 8U, mask.data(), nullptr, fws);
      noise_err_db += std::abs(10.0 * std::log10(std::max(r.clean_noise_power, 1.0e-9F) / 0.01));
      for (uint32_t i = 0U; i != n_prb; ++i) {
        if (i < n_jam) {
          ++tot_j;
          if (mask[i]) ++tp;
        } else {
          ++tot_c;
          if (mask[i]) ++fp;
        }
      }
    }

    // Measure 1-Rx FCME excision vs 4-Rx Hybrid FCME+Fast-MVDR on partial-band jamming
    const float frac = static_cast<float>(pct) / 100.0F;
    h1.synthesize(rng, 20.0F, 25.0F, 1U, frac);
    h4.synthesize(rng, 20.0F, 25.0F, 1U, frac);

    runtime_config c{};
    c.mode = algorithm_mode::conventional_mmse;
    shared.config.store(c);
    run_pusch_beam_nulling(h1.in, h1.out, shared, ws);
    const double conv_db = h1.measure_post_sinr_db();

    c.mode = algorithm_mode::fcme_excision;
    shared.config.store(c);
    run_pusch_beam_nulling(h1.in, h1.out, shared, ws);
    const double fcme1_db = h1.measure_post_sinr_db();

    c.mode = algorithm_mode::hybrid_fcme_fast_mvdr;
    shared.config.store(c);
    run_pusch_beam_nulling(h4.in, h4.out, shared, ws);
    const double hyb4_db = h4.measure_post_sinr_db();

    f << pct << "," << std::fixed << std::setprecision(2)
      << (100.0 * tp / tot_j) << "," << (100.0 * fp / tot_c) << "," << (noise_err_db / mc) << ","
      << conv_db << "," << fcme1_db << "," << hyb4_db << "\n";
  }
}

void run_realtime_latency_bench(const std::filesystem::path& out_dir)
{
  std::ofstream f(out_dir / "realtime_latency.csv");
  f << "profile,nr,nl,prbs,solver,p50_us,p95_us,p99_us,p999_us,max_us,slot_budget_us\n";

  struct bench_case {
    const char* name;
    uint32_t    nr;
    uint32_t    nl;
    uint32_t    prbs;
    const char* solver;
    double      budget_us;
  };
  const bench_case cases[] = {
      {"20MHz_4Rx_1L", 4U, 1U, 51U, "Cholesky", 500.0},
      {"20MHz_4Rx_2L", 4U, 2U, 51U, "Cholesky", 500.0},
      {"40MHz_8Rx_1L", 8U, 1U, 106U, "Cholesky", 500.0},
      {"40MHz_8Rx_2L", 8U, 2U, 106U, "Cholesky", 500.0},
      {"100MHz_4Rx_1L", 4U, 1U, 273U, "Cholesky", 500.0},
      {"20MHz_16Rx_1L_mMIMO", 16U, 1U, 51U, "Woodbury_SMW", 500.0},
  };

  beam_nulling_shared_state shared{};
  pusch_worker_workspace    ws{};
  ws.reserve_for_commercial_envelope(16U, 4U, kMaxNrPrbs);
  std::mt19937 rng(4242);

  for (const auto& bc : cases) {
    slot_harness h(bc.nr, bc.nl, bc.prbs);
    h.synthesize(rng, 20.0F, 25.0F, 2U, 1.0F);
    runtime_config c{};
    c.mode          = algorithm_mode::hybrid_fcme_fast_mvdr;
    c.prg_size_prbs = 4U;
    shared.config.store(c);

    // Warmup 20 slots so caches & branch predictors stabilize (matches OCUDU warmup()).
    for (int i = 0; i < 20; ++i) {
      run_pusch_beam_nulling(h.in, h.out, shared, ws);
    }

    const uint32_t      iters = 300U;
    std::vector<double> us(iters);
    for (uint32_t i = 0U; i != iters; ++i) {
      const auto t0 = std::chrono::steady_clock::now();
      run_pusch_beam_nulling(h.in, h.out, shared, ws);
      const auto t1 = std::chrono::steady_clock::now();
      us[i]         = std::chrono::duration<double, std::micro>(t1 - t0).count();
    }
    std::sort(us.begin(), us.end());
    auto pct = [&](double q) { return us[std::min<size_t>(iters - 1U, static_cast<size_t>(q * iters))]; };

    f << bc.name << "," << bc.nr << "," << bc.nl << "," << bc.prbs << "," << bc.solver << ","
      << std::fixed << std::setprecision(2)
      << pct(0.50) << "," << pct(0.95) << "," << pct(0.99) << "," << pct(0.999) << "," << us.back() << ","
      << bc.budget_us << "\n";

    std::cout << "  Latency [" << bc.name << "] P50=" << pct(0.50) << " us, P99=" << pct(0.99)
              << " us, Max=" << us.back() << " us (budget " << bc.budget_us << " us)\n";
  }

  // Class-C FCME + Spatial Coherence Spectrum Guardian latency (8-Rx, 106 PRBs)
  const uint32_t    nr = 8U, nsym = 14U, nprb = 106U, nsc = nprb * 12U;
  std::vector<cf32> grid(nr * nsym * nsc, cf32{0.01F, -0.01F});
  ocudu_dapp_spectrum_slot_metadata_v1 meta{};
  meta.struct_size     = sizeof(meta);
  meta.abi_major       = OCUDU_DAPP_ABI_MAJOR_V1;
  meta.rx_ports        = nr;
  meta.symbols         = nsym;
  meta.subcarriers     = nsc;
  meta.amplitude_scale = 1.0F;
  auto view = make_view(grid.data(), OCUDU_DAPP_ELEMENT_CF32_V1, 8U, {nr, nsym, nsc}, OCUDU_DAPP_ACCESS_READ_V1);

  std::vector<uint8_t>     conf(nprb, 0U);
  spectrum_guardian_config scfg{};
  spectrum_guardian_result sres{};
  fcme_workspace           fws{};
  for (int i = 0; i < 10; ++i) {
    analyze_ul_spectrum_fcme_spatial(view, nullptr, meta, scfg, conf.data(), nprb, sres, fws);
  }
  const uint32_t      iters = 200U;
  std::vector<double> us(iters);
  for (uint32_t i = 0U; i != iters; ++i) {
    const auto t0 = std::chrono::steady_clock::now();
    analyze_ul_spectrum_fcme_spatial(view, nullptr, meta, scfg, conf.data(), nprb, sres, fws);
    const auto t1 = std::chrono::steady_clock::now();
    us[i]         = std::chrono::duration<double, std::micro>(t1 - t0).count();
  }
  std::sort(us.begin(), us.end());
  auto pct = [&](double q) { return us[std::min<size_t>(iters - 1U, static_cast<size_t>(q * iters))]; };
  f << "ClassC_Spectrum_8Rx_106PRB,8,0,106,FCME+Spatial," << std::fixed << std::setprecision(2)
    << pct(0.50) << "," << pct(0.95) << "," << pct(0.99) << "," << pct(0.999) << "," << us.back() << ",1000.0\n";
  std::cout << "  Latency [ClassC_Spectrum_8Rx_106PRB] P50=" << pct(0.50) << " us, P99=" << pct(0.99) << " us\n";
}

} // namespace

int main(int argc, char** argv)
{
  const std::filesystem::path out_dir = argc > 1 ? std::filesystem::path(argv[1]) : std::filesystem::path("bench_out");
  std::filesystem::create_directories(out_dir);
  std::cout << "Running Commercial Beam Nulling & IRC Benchmarks -> " << out_dir << "\n";
  run_beampattern_bench(out_dir);
  run_sinr_vs_jsr_bench(out_dir);
  run_snapshot_robustness_bench(out_dir);
  run_fcme_narrowband_bench(out_dir);
  run_realtime_latency_bench(out_dir);
  std::cout << "Benchmarks complete.\n";
  return 0;
}
