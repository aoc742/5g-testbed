// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-C FCME + Spatial Covariance Eigen-Ratio Spectrum Guardian Implementation
//
// Operates asynchronously on UL resource grids [rx_port, symbol, subcarrier]:
//   1. Masks out scheduled UE UL PRBs (when expected_ul_use plan is supplied) so
//      legitimate UE traffic is never mistaken for external interference.
//   2. Computes per-PRB mean power across all receive antennas + runs FCME to
//      localize narrowband and pulsed interferers against the true thermal floor.
//   3. For multi-antenna grids (Nr >= 2), computes per-PRB spatial coherence
//      (Frobenius off-diagonal ratio ||R - diag(R)||_F / ||R||_F) to detect
//      spatially directional wideband jammers even when energy spans the band!
//   4. Fuses FCME confidence + spatial coherence into O-RAN/OCUDU per-PRB
//      uint8_t interference confidence [0..255].

#include "beam_nulling_irc/spectrum_fcme_guardian.h"
#include "beam_nulling_irc/fast_mvdr_irc.h"
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <limits>

namespace ocudu::dapp::beam_nulling {

namespace {

bool host_tensor_spec(const ocudu_dapp_tensor_view_v1& view, uint32_t type, uint32_t rank) noexcept
{
  constexpr uint32_t minimum   = offsetof(ocudu_dapp_tensor_view_v1, reserved);
  const uint32_t     item_size = (type == OCUDU_DAPP_ELEMENT_CF32_V1) ? 8U : 1U;
  if (view.struct_size < minimum || view.abi_major != OCUDU_DAPP_ABI_MAJOR_V1 || view.element_type != type ||
      view.rank != rank || (view.access & OCUDU_DAPP_ACCESS_READ_V1) == 0 ||
      (view.access & OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1) == 0 || view.native_handle == 0 || view.byte_length == 0) {
    return false;
  }
  uint64_t extent = 0U;
  for (uint32_t d = 0U; d != rank; ++d) {
    if (view.dimensions[d] == 0U || view.byte_strides[d] == 0U) {
      return false;
    }
    extent += (view.dimensions[d] - 1U) * view.byte_strides[d];
  }
  return extent + item_size <= view.byte_length;
}

inline cf32 read_cf32(const ocudu_dapp_tensor_view_v1& v, uint32_t p, uint32_t sym, uint32_t sc) noexcept
{
  const uintptr_t addr = static_cast<uintptr_t>(v.native_handle + v.byte_offset) +
                         static_cast<uintptr_t>(p) * static_cast<uintptr_t>(v.byte_strides[0]) +
                         static_cast<uintptr_t>(sym) * static_cast<uintptr_t>(v.byte_strides[1]) +
                         static_cast<uintptr_t>(sc) * static_cast<uintptr_t>(v.byte_strides[2]);
  return *reinterpret_cast<const cf32*>(addr);
}

inline uint8_t read_u8(const ocudu_dapp_tensor_view_v1& v, uint32_t sym, uint32_t prb) noexcept
{
  const uintptr_t addr = static_cast<uintptr_t>(v.native_handle + v.byte_offset) +
                         static_cast<uintptr_t>(sym) * static_cast<uintptr_t>(v.byte_strides[0]) +
                         static_cast<uintptr_t>(prb) * static_cast<uintptr_t>(v.byte_strides[1]);
  return *reinterpret_cast<const uint8_t*>(addr);
}

} // namespace

bool analyze_ul_spectrum_fcme_spatial(const ocudu_dapp_tensor_view_v1&            rx_grid,
                                      const ocudu_dapp_tensor_view_v1*            expected_ul_use,
                                      const ocudu_dapp_spectrum_slot_metadata_v1& slot_meta,
                                      const spectrum_guardian_config&             cfg,
                                      uint8_t*                                    prb_confidence_out,
                                      uint32_t                                    confidence_capacity,
                                      spectrum_guardian_result&                   result_out,
                                      fcme_workspace&                             ws) noexcept
{
  result_out = {};
  if (prb_confidence_out == nullptr || !host_tensor_spec(rx_grid, OCUDU_DAPP_ELEMENT_CF32_V1, 3U)) {
    return false;
  }
  const uint32_t nports = static_cast<uint32_t>(rx_grid.dimensions[0]);
  const uint32_t nsym   = static_cast<uint32_t>(rx_grid.dimensions[1]);
  const uint32_t nsc    = static_cast<uint32_t>(rx_grid.dimensions[2]);
  if (nports == 0U || nsym == 0U || nsc < 12U || nports != slot_meta.rx_ports || nsym != slot_meta.symbols ||
      nsc != slot_meta.subcarriers) {
    return false;
  }

  const uint32_t nof_prbs = std::min<uint32_t>(nsc / 12U, std::min<uint32_t>(kMaxNrPrbs, confidence_capacity));
  if (nof_prbs == 0U) {
    return false;
  }

  const bool use_plan = expected_ul_use != nullptr && host_tensor_spec(*expected_ul_use, OCUDU_DAPP_ELEMENT_U8_V1, 2U) &&
                        expected_ul_use->dimensions[0] == nsym && expected_ul_use->dimensions[1] >= nof_prbs;

  const float scale = (std::isfinite(slot_meta.amplitude_scale) && slot_meta.amplitude_scale > 0.0F)
                          ? slot_meta.amplitude_scale
                          : 1.0F;
  const float scale2 = scale * scale;

  float    prb_power[kMaxNrPrbs]{};
  float    prb_coherence[kMaxNrPrbs]{};
  uint32_t prb_samples[kMaxNrPrbs]{};
  uint8_t  fcme_mask[kMaxNrPrbs]{};
  uint8_t  fcme_conf[kMaxNrPrbs]{};

  const uint32_t nr_cov = std::min<uint32_t>(nports, 8U);

  for (uint32_t prb = 0U; prb != nof_prbs; ++prb) {
    double   pwr_sum = 0.0;
    uint32_t re_cnt  = 0U;
    cf32     cov[8U * 8U]{};

    for (uint32_t sym = 0U; sym != nsym; ++sym) {
      if (use_plan) {
        const uint8_t cat = read_u8(*expected_ul_use, sym, prb);
        // Only sense planned-empty, quiet, or unknown REs so scheduled UE UL is never flagged.
        if (cat != OCUDU_DAPP_UL_USE_PLANNED_EMPTY_V1 && cat != OCUDU_DAPP_UL_USE_RESERVED_QUIET_V1 &&
            cat != OCUDU_DAPP_UL_USE_UNKNOWN_V1) {
          continue;
        }
      }
      const uint32_t sc_base = prb * 12U;
      for (uint32_t k = 0U; k != 12U; ++k) {
        cf32 y[8U]{};
        for (uint32_t p = 0U; p != nports; ++p) {
          const cf32 v = read_cf32(rx_grid, p, sym, sc_base + k);
          pwr_sum += static_cast<double>(v.real * v.real + v.imag * v.imag) * static_cast<double>(scale2);
          if (p < nr_cov) {
            y[p] = {v.real * scale, v.imag * scale};
          }
        }
        if (nr_cov >= 2U) {
          for (uint32_t i = 0U; i != nr_cov; ++i) {
            cov[i * nr_cov + i].real += y[i].real * y[i].real + y[i].imag * y[i].imag;
            for (uint32_t j = 0U; j != i; ++j) {
              cov[i * nr_cov + j].real += y[i].real * y[j].real + y[i].imag * y[j].imag;
              cov[i * nr_cov + j].imag += y[i].imag * y[j].real - y[i].real * y[j].imag;
            }
          }
        }
        ++re_cnt;
      }
    }

    prb_samples[prb] = re_cnt;
    if (re_cnt > 0U) {
      prb_power[prb] = static_cast<float>(pwr_sum / static_cast<double>(re_cnt * nports));
      if (nr_cov >= 2U) {
        double diag_sq = 0.0;
        double off_sq  = 0.0;
        for (uint32_t i = 0U; i != nr_cov; ++i) {
          const double d = static_cast<double>(cov[i * nr_cov + i].real);
          diag_sq += d * d;
          for (uint32_t j = 0U; j != i; ++j) {
            const double r = static_cast<double>(cov[i * nr_cov + j].real);
            const double im = static_cast<double>(cov[i * nr_cov + j].imag);
            off_sq += 2.0 * (r * r + im * im);
          }
        }
        const double total_sq = diag_sq + off_sq;
        // Spatial coherence metric in [0, 1]: near 0 for isotropic AWGN, near sqrt((Nr-1)/Nr) for rank-1 directional jammer.
        const float raw_coh = total_sq > 1.0e-18 ? static_cast<float>(std::sqrt(off_sq / total_sq)) : 0.0F;
        // Subtract finite-sample Wishart baseline sqrt((Nr-1) / re_cnt).
        const float wishart_floor =
            std::sqrt(static_cast<float>(nr_cov - 1U) / static_cast<float>(std::max<uint32_t>(re_cnt, 1U)));
        prb_coherence[prb] = std::clamp((raw_coh - 1.5F * wishart_floor) / std::max(0.15F, 1.0F - 1.5F * wishart_floor),
                                        0.0F, 1.0F);
      }
    }
  }

  // Average samples per PRB determines FCME complex degrees of freedom.
  uint32_t sum_re = 0U;
  for (uint32_t prb = 0U; prb != nof_prbs; ++prb) {
    sum_re += prb_samples[prb];
  }
  const uint32_t avg_re = std::max<uint32_t>(1U, sum_re / nof_prbs);
  const uint32_t dof    = std::min<uint32_t>(256U, std::max<uint32_t>(1U, nports * avg_re));

  const fcme_result fres = run_fcme(prb_power, nof_prbs, dof, cfg.fcme_pfa, cfg.fcme_init_fraction, cfg.fcme_max_iters,
                                    fcme_mask, fcme_conf, ws);

  const float w_sp   = std::clamp(cfg.spatial_corr_weight, 0.0F, 1.0F);
  uint32_t    jammed = 0U;
  uint32_t    worst  = 0U;
  uint8_t     worst_c = 0U;
  float       max_coh = 0.0F;

  for (uint32_t prb = 0U; prb != nof_prbs; ++prb) {
    max_coh = std::max(max_coh, prb_coherence[prb]);
    // Combine FCME energy confidence with spatial directional coherence confidence.
    // A strong wideband directional jammer elevates spatial coherence across ALL PRBs
    // even when FCME alone sees an elevated flat floor!
    const float energy_c  = static_cast<float>(fcme_conf[prb]);
    const float spatial_c = prb_coherence[prb] > 0.25F ? (255.0F * prb_coherence[prb]) : 0.0F;
    const float fused     = std::max(energy_c, w_sp * spatial_c + (1.0F - w_sp) * energy_c);
    const uint8_t conf_u8 = static_cast<uint8_t>(std::clamp(std::lrint(fused), 0L, 255L));
    prb_confidence_out[prb] = conf_u8;
    if (conf_u8 > 0U) {
      ++jammed;
      if (conf_u8 > worst_c) {
        worst_c = conf_u8;
        worst   = prb;
      }
    }
  }

  result_out.nof_prbs              = nof_prbs;
  result_out.jammed_prbs           = jammed;
  result_out.clean_noise_floor     = fres.clean_noise_power;
  result_out.max_spatial_coherence = max_coh;
  result_out.worst_prb             = worst;
  result_out.fcme                  = fres;
  return true;
}

} // namespace ocudu::dapp::beam_nulling
