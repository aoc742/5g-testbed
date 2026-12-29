// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-C FCME + Spatial Covariance Spectrum Guardian Engine
//
// Runs asynchronously on full UL resource grids via OCUDU_DAPP_INTERFACE_SPECTRUM_V1
// (0x00010001), combining:
//   - Multi-antenna FCME energy outlier excision across all PRBs
//   - Spatial correlation ratio (dominant eigenvalue / trace) to detect
//     directional wideband jammers even at low JSR
//   - Publishes per-PRB interference confidence maps + bounded quiet-period intents

#pragma once

#include "beam_nulling_irc/fcme_detector.h"
#include "ocudu/dapp/use_cases/v1/spectrum.h"
#include <atomic>
#include <cstdint>

namespace ocudu::dapp::beam_nulling {

struct spectrum_guardian_config {
  float    fcme_pfa{1.0e-3F};
  float    fcme_init_fraction{0.25F};
  uint32_t fcme_max_iters{8U};
  float    spatial_corr_weight{0.35F};
  bool     emit_quiet_intents{true};
};

struct spectrum_guardian_store {
  std::atomic<float>    fcme_pfa{1.0e-3F};
  std::atomic<float>    fcme_init_fraction{0.25F};
  std::atomic<uint32_t> fcme_max_iters{8U};
  std::atomic<float>    spatial_corr_weight{0.35F};
  std::atomic<bool>     emit_quiet_intents{true};

  std::atomic<uint64_t> grids_analyzed{0};
  std::atomic<uint64_t> jammed_prbs_detected{0};
  std::atomic<uint64_t> quiet_intents_published{0};

  spectrum_guardian_config load() const noexcept
  {
    spectrum_guardian_config c{};
    c.fcme_pfa            = fcme_pfa.load(std::memory_order_relaxed);
    c.fcme_init_fraction  = fcme_init_fraction.load(std::memory_order_relaxed);
    c.fcme_max_iters      = fcme_max_iters.load(std::memory_order_relaxed);
    c.spatial_corr_weight = spatial_corr_weight.load(std::memory_order_relaxed);
    c.emit_quiet_intents  = emit_quiet_intents.load(std::memory_order_relaxed);
    return c;
  }
};

struct spectrum_guardian_result {
  uint32_t    nof_prbs{0U};
  uint32_t    jammed_prbs{0U};
  float       clean_noise_floor{0.0F};
  float       max_spatial_coherence{0.0F};
  uint32_t    worst_prb{0U};
  fcme_result fcme{};
};

/// Analyze a host-visible UL resource grid [rx_port, symbol, subcarrier] using
/// FCME + multi-antenna spatial coherence scoring. Writes per-PRB confidence
/// [0..255] into `prb_confidence_out[0..nof_prbs-1]`.
bool analyze_ul_spectrum_fcme_spatial(const ocudu_dapp_tensor_view_v1&            rx_grid,
                                      const ocudu_dapp_tensor_view_v1*            expected_ul_use,
                                      const ocudu_dapp_spectrum_slot_metadata_v1& slot_meta,
                                      const spectrum_guardian_config&             cfg,
                                      uint8_t*                                    prb_confidence_out,
                                      uint32_t                                    confidence_capacity,
                                      spectrum_guardian_result&                   result_out,
                                      fcme_workspace&                             ws) noexcept;

} // namespace ocudu::dapp::beam_nulling
