// SPDX-License-Identifier: BSD-3-Clause-Clear
// Fast OAS-Shrinkage MVDR & Generalized MMSE-IRC Beam Nulling Engine
//
// Commercial real-time spatial interference rejection combining:
//   1. Oracle Approximating Shrinkage (OAS) analytical diagonal loading (zero tuning,
//      immune to finite-snapshot rank deficiency and signal cancellation).
//   2. Fast in-place Hermitian Cholesky (L * L^H) solver for Nr <= 8 (exact O(Nr^3/3),
//      ~21 complex MACs for 4-Rx arrays, sub-microsecond per PRG).
//   3. Fast Sherman-Morrison-Woodbury (SMW) / deflated power-iteration low-rank solver
//      for Massive MIMO (Nr > 8, K << Nr dominant interferers: O(Nr * K^2)).
//   4. Distortionless MVDR (Capon) for single-layer UL and Unbiased MMSE-IRC for
//      multi-layer MIMO (up to 4 layers), outputting exact post-EQ noise variance
//      for 5G NR LDPC LLR scaling.

#pragma once

#include "beam_nulling_irc/config.h"
#include <cstdint>

namespace ocudu::dapp::beam_nulling {

/// Lightweight complex float matching OCUDU ABI CF32 layout (8 bytes, tightly packed).
struct cf32 {
  float real{0.0F};
  float imag{0.0F};
};

inline constexpr uint32_t kMaxRxPorts     = 64U;
inline constexpr uint32_t kMaxLayers      = 4U;
inline constexpr uint32_t kCholeskyMaxNr  = 8U;
inline constexpr uint32_t kMaxSmwRank     = 6U;

/// Solver backend selected for a given subband covariance matrix.
enum class solver_kind : uint8_t {
  cholesky_llh = 0,
  woodbury_smw = 1,
  diagonal_mrc = 2,
};

/// Pre-factored spatial interference whitening operator R_in^{-1} for one PRG.
/// Stored in pre-allocated per-worker memory; zero heap allocation.
struct spatial_whitener {
  uint32_t    nr{0U};
  solver_kind kind{solver_kind::diagonal_mrc};
  float       shrinkage_rho{1.0F};
  float       trace_mean{1.0e-4F};

  /// For Cholesky solver (Nr <= 8): lower triangular factor L where L * L^H = R_tilde.
  /// Stored row-major in an [8][8] fixed tile.
  cf32 chol_l[kCholeskyMaxNr * kCholeskyMaxNr]{};

  /// For SMW low-rank solver (Nr > 8): R_tilde ≈ sigma0 * I + sum_{k=0}^{rank-1} lambda_k * u_k * u_k^H
  /// By Woodbury: R_tilde^{-1} v = (1/sigma0) * [ v - sum_k alpha_k * (u_k^H v) * u_k ]
  /// where alpha_k = lambda_k / (sigma0 + lambda_k) and {u_k} are orthonormal eigenvectors.
  uint32_t smw_rank{0U};
  float    smw_inv_sigma0{1.0F};
  float    smw_alpha[kMaxSmwRank]{};
  cf32     smw_u[kMaxSmwRank * kMaxRxPorts]{};

  /// Diagonal fallback inverse variance per port (used if Cholesky fails or Nr == 1).
  float diag_inv[kMaxRxPorts]{};
};

/// Compute Oracle Approximating Shrinkage (OAS) parameter rho in [0, 1] for a
/// Hermitian sample covariance matrix R (Nr x Nr, row-major) estimated from
/// `nof_snapshots` complex residual vectors.
///
/// Reference: Y. Chen, A. Wiesel, Y. C. Eldar, A. O. Hero III,
/// "Shrinkage Algorithms for MMSE Covariance Estimation", IEEE TSP, Oct. 2010.
float compute_oas_shrinkage(const cf32* cov_matrix, uint32_t nr, uint32_t nof_snapshots) noexcept;

/// Regularize sample covariance matrix `cov_in` (Nr x Nr, row-major) and build
/// a fast `spatial_whitener` operator (Cholesky for Nr <= 8, SMW for Nr > 8).
///
/// - `cov_in`: Hermitian Nr x Nr sample interference-plus-noise covariance.
/// - `nr`: number of receive antenna ports (1..64).
/// - `nof_snapshots`: number of residual vectors accumulated into `cov_in`.
/// - `noise_floor`: minimum diagonal loading floor (linear power).
/// - `cfg`: runtime config (shrinkage mode, fixed loading, SMW rank limit).
/// - `out`: initialized whitener ready for O(Nr^2) or O(Nr*K) solves.
void factor_interference_covariance(const cf32* cov_in, uint32_t nr, uint32_t nof_snapshots, float noise_floor,
                                    const runtime_config& cfg, spatial_whitener& out) noexcept;

/// Apply the pre-factored whitener: compute `x_out = R_tilde^{-1} * b_in`
/// for a vector `b_in` of length `whitener.nr`.
void apply_whitener(const spatial_whitener& whitener, const cf32* b_in, cf32* x_out) noexcept;

/// Single-layer Distortionless MVDR (Capon) Beam Nulling & Interference Cancellation:
///   v      = R_tilde^{-1} * h
///   denom  = Re(h^H * v)
///   x_hat  = (v^H * y) / denom
///   sigma2 = 1 / denom  (exact post-MVDR noise-plus-residual-interference variance)
///
/// Maintains exact unity gain w^H h = 1 on the desired signal while placing deep
/// spatial nulls on all correlated interferers captured in R_tilde.
void equalize_mvdr_1layer(const spatial_whitener& whitener, const cf32* h, const cf32* y, float noise_floor,
                          cf32& sym_out, float& post_noise_out) noexcept;

/// Multi-layer Unbiased MMSE-IRC (Generalized Multi-Layer MVDR) for 2..4 layers:
///   V      = R_tilde^{-1} * H           (Nr x NL)
///   G      = H^H * V + I_{NL}           (NL x NL Hermitian PD)
///   A      = G^{-1}                     (NL x NL via exact Hermitian Cholesky)
///   m      = V^H * y                    (NL x 1)
///   u      = A * m                      (NL x 1 raw MMSE estimate)
///   bias_l = 1 - Re(A_{l,l})            (exact signal bias factor = SINR_l / (1 + SINR_l))
///   x_l    = u_l / bias_l               (unbiased symbol estimate, unity desired gain)
///   n_l    = (1 - bias_l) / bias_l      (exact post-IRC noise variance = 1 / SINR_l)
void equalize_mmse_irc_nlayer(const spatial_whitener& whitener, const cf32* h_col_major, const cf32* y,
                              uint32_t nof_layers, float noise_floor, cf32* syms_out, float* post_noise_out) noexcept;

/// Compute the explicit MVDR weight vector w = R_tilde^{-1} h / (h^H R_tilde^{-1} h)
/// for diagnostics, beampattern analysis, and null-depth verification.
void compute_mvdr_weights(const spatial_whitener& whitener, const cf32* h, cf32* w_out) noexcept;

} // namespace ocudu::dapp::beam_nulling
