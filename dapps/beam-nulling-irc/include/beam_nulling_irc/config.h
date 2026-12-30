// SPDX-License-Identifier: BSD-3-Clause-Clear
// Commercial Real-Time Beam Nulling & Interference Cancellation dApp for OCUDU
//
// Runtime configuration (E3 / ocudu-dappctl hot-swappable via package_config).
// Hot-path reads use a lock-free atomic snapshot (zero mutex contention per slot).

#pragma once

#include <atomic>
#include <cstdint>

namespace ocudu::dapp::beam_nulling {

/// Selectable interference-cancellation algorithm mode (hot-swappable via E3).
enum class algorithm_mode : uint32_t {
  /// Hybrid FCME outlier screening + OAS-shrinkage Fast MVDR/MMSE-IRC + soft LLR excision (recommended).
  hybrid_fcme_fast_mvdr = 0,
  /// Pure OAS-shrinkage Fast Cholesky/SMW MVDR / MMSE-IRC without FCME excision.
  fast_mvdr = 1,
  /// Frequency-domain FCME outlier excision + MRC/MMSE (supports 1-Rx deployments).
  fcme_excision = 2,
  /// Conventional MRC / diagonal-noise MMSE baseline for A/B OTA benchmarking.
  conventional_mmse = 3,
};

/// Covariance regularization strategy.
enum class shrinkage_mode : uint32_t {
  /// Oracle Approximating Shrinkage (Chen-Wiesel-Eldar-Hero, IEEE TSP 2010) — zero tuning required.
  oas_analytical = 0,
  /// Fixed fractional diagonal loading (fixed_loading * trace(R) / Nr).
  fixed_diagonal_loading = 1,
  /// No shrinkage beyond numerical floor (naive SMI-MVDR — for benchmarking only).
  none_smi = 2,
};

/// Immutable configuration snapshot read lock-free on the Class-A PHY hot path.
struct runtime_config {
  algorithm_mode mode{algorithm_mode::hybrid_fcme_fast_mvdr};
  shrinkage_mode shrinkage{shrinkage_mode::oas_analytical};

  /// FCME false-alarm probability P_FA in [1e-6, 0.1]. Default 1e-3.
  float fcme_pfa{1.0e-3F};
  /// Initial clean quantile fraction for FCME (sorted lowest energy samples), in [0.10, 0.50].
  float fcme_init_fraction{0.25F};
  /// Maximum FCME iterations per slot (bounded for real-time determinism).
  uint32_t fcme_max_iters{8U};

  /// PRB group (PRG) width in PRBs for subband spatial covariance estimation (1..16).
  uint32_t prg_size_prbs{4U};
  /// Fixed diagonal loading factor used when shrinkage == fixed_diagonal_loading, or minimum floor in OAS.
  float diagonal_loading_floor{1.0e-4F};
  /// Cross-slot exponential forgetting factor beta in [0.0, 0.95] (0 = stateless per-slot).
  float temporal_forgetting{0.0F};
  /// Maximum dominant interference subspace rank K for SMW Massive-MIMO fast solver (Nr > 8).
  uint32_t smw_rank_limit{4U};
  /// Enable FCME soft LLR noise inflation on severely jammed PRBs when spatial DoFs are saturated.
  bool enable_llr_excision{true};
  /// Post-IRC INR threshold (linear) above which residual narrowband excision triggers when DoF-limited.
  float excision_inr_threshold{10.0F};
};

/// Lock-free single-word/versioned runtime config store for Class-A hot-path reads.
/// Writers (E3 set_config) hold management_mutex; hot-path readers never block.
class atomic_config_store {
public:
  runtime_config load() const noexcept
  {
    runtime_config cfg{};
    cfg.mode                   = static_cast<algorithm_mode>(mode_.load(std::memory_order_relaxed));
    cfg.shrinkage              = static_cast<shrinkage_mode>(shrinkage_.load(std::memory_order_relaxed));
    cfg.fcme_pfa               = fcme_pfa_.load(std::memory_order_relaxed);
    cfg.fcme_init_fraction     = fcme_init_fraction_.load(std::memory_order_relaxed);
    cfg.fcme_max_iters         = fcme_max_iters_.load(std::memory_order_relaxed);
    cfg.prg_size_prbs          = prg_size_prbs_.load(std::memory_order_relaxed);
    cfg.diagonal_loading_floor = diagonal_loading_floor_.load(std::memory_order_relaxed);
    cfg.temporal_forgetting    = temporal_forgetting_.load(std::memory_order_relaxed);
    cfg.smw_rank_limit         = smw_rank_limit_.load(std::memory_order_relaxed);
    cfg.enable_llr_excision    = enable_llr_excision_.load(std::memory_order_relaxed);
    cfg.excision_inr_threshold = excision_inr_threshold_.load(std::memory_order_relaxed);
    return cfg;
  }

  void store(const runtime_config& cfg) noexcept
  {
    mode_.store(static_cast<uint32_t>(cfg.mode), std::memory_order_relaxed);
    shrinkage_.store(static_cast<uint32_t>(cfg.shrinkage), std::memory_order_relaxed);
    fcme_pfa_.store(cfg.fcme_pfa, std::memory_order_relaxed);
    fcme_init_fraction_.store(cfg.fcme_init_fraction, std::memory_order_relaxed);
    fcme_max_iters_.store(cfg.fcme_max_iters, std::memory_order_relaxed);
    prg_size_prbs_.store(cfg.prg_size_prbs, std::memory_order_relaxed);
    diagonal_loading_floor_.store(cfg.diagonal_loading_floor, std::memory_order_relaxed);
    temporal_forgetting_.store(cfg.temporal_forgetting, std::memory_order_relaxed);
    smw_rank_limit_.store(cfg.smw_rank_limit, std::memory_order_relaxed);
    enable_llr_excision_.store(cfg.enable_llr_excision, std::memory_order_relaxed);
    excision_inr_threshold_.store(cfg.excision_inr_threshold, std::memory_order_relaxed);
  }

private:
  std::atomic<uint32_t> mode_{static_cast<uint32_t>(algorithm_mode::hybrid_fcme_fast_mvdr)};
  std::atomic<uint32_t> shrinkage_{static_cast<uint32_t>(shrinkage_mode::oas_analytical)};
  std::atomic<float>    fcme_pfa_{1.0e-3F};
  std::atomic<float>    fcme_init_fraction_{0.25F};
  std::atomic<uint32_t> fcme_max_iters_{8U};
  std::atomic<uint32_t> prg_size_prbs_{4U};
  std::atomic<float>    diagonal_loading_floor_{1.0e-4F};
  std::atomic<float>    temporal_forgetting_{0.0F};
  std::atomic<uint32_t> smw_rank_limit_{4U};
  std::atomic<bool>     enable_llr_excision_{true};
  std::atomic<float>    excision_inr_threshold_{10.0F};
};

/// Convert algorithm_mode enum to canonical E3 string.
inline const char* mode_to_string(algorithm_mode mode) noexcept
{
  switch (mode) {
    case algorithm_mode::hybrid_fcme_fast_mvdr:
      return "hybrid_fcme_fast_mvdr";
    case algorithm_mode::fast_mvdr:
      return "fast_mvdr";
    case algorithm_mode::fcme_excision:
      return "fcme_excision";
    case algorithm_mode::conventional_mmse:
      return "conventional_mmse";
  }
  return "hybrid_fcme_fast_mvdr";
}

/// Parse E3 string into algorithm_mode. Returns false if unrecognized.
bool parse_algorithm_mode(const char* text, algorithm_mode& out) noexcept;

/// Convert shrinkage_mode enum to canonical E3 string.
inline const char* shrinkage_to_string(shrinkage_mode mode) noexcept
{
  switch (mode) {
    case shrinkage_mode::oas_analytical:
      return "oas";
    case shrinkage_mode::fixed_diagonal_loading:
      return "fixed";
    case shrinkage_mode::none_smi:
      return "none";
  }
  return "oas";
}

/// Parse E3 string into shrinkage_mode. Returns false if unrecognized.
bool parse_shrinkage_mode(const char* text, shrinkage_mode& out) noexcept;

/// Live lock-free telemetry counters exposed to E3 / ocudu-dappctl.
struct telemetry_counters {
  std::atomic<uint64_t> slots_processed{0};
  std::atomic<uint64_t> prbs_excised_total{0};
  std::atomic<uint64_t> smw_solver_invocations{0};
  std::atomic<uint64_t> cholesky_solver_invocations{0};
  std::atomic<uint64_t> cholesky_fallback_count{0};
  std::atomic<uint64_t> last_slot_latency_ns{0};
  std::atomic<uint64_t> max_slot_latency_ns{0};
  /// Scaled by 1000 (milli-dB) for atomic reporting.
  std::atomic<int64_t>  last_sinr_gain_mdb{0};
  std::atomic<uint64_t> last_excised_prbs{0};
};

} // namespace ocudu::dapp::beam_nulling
