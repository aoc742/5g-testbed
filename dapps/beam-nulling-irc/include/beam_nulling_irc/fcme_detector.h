// SPDX-License-Identifier: BSD-3-Clause-Clear
// Forward Consecutive Mean Excision (FCME) Real-Time Interference Detector
//
// Implements statistically calibrated FCME (Henttu & Aromaa, IEEE MILCOM 2002)
// generalized to M-antenna complex receive vectors (chi-square with 2*M DoF,
// i.e., Erlang(M) distributed sample power).
//
// Zero dynamic allocations on the hot path: callers supply pre-allocated
// scratch buffers in per-worker state.

#pragma once

#include <cstddef>
#include <cstdint>

namespace ocudu::dapp::beam_nulling {

/// Maximum PRBs in 3GPP NR FR1/FR2 (275 PRBs).
inline constexpr uint32_t kMaxNrPrbs = 275U;

/// Pre-allocated per-worker scratchpad for zero-malloc FCME execution.
struct fcme_workspace {
  float    sorted_powers[kMaxNrPrbs * 12U]{};
  uint32_t sorted_indices[kMaxNrPrbs * 12U]{};
};

/// Result of one FCME pass over N frequency bins (PRBs or subcarriers).
struct fcme_result {
  /// Estimated clean thermal noise power per sample (mean of non-excised bins).
  float clean_noise_power{0.0F};
  /// Final FCME decision threshold (T_CME * clean_noise_power).
  float threshold{0.0F};
  /// Number of bins classified as interference / outliers.
  uint32_t excised_count{0U};
  /// Number of iterations executed before convergence.
  uint32_t iterations{0U};
  /// Fraction of bins excised in [0.0, 1.0].
  float excised_fraction{0.0F};
};

/// Compute the statistically calibrated FCME threshold multiplier T_CME for
/// complex energy samples summed across `dof_complex` independent complex
/// Gaussian dimensions (i.e. chi-square with 2 * dof_complex real DoF) at
/// target false-alarm probability `pfa`.
///
/// Specifically, for X = (1 / dof_complex) * sum_{m=1}^{dof_complex} |n_m|^2
/// with E[X] = 1, solves P(X > T_CME) = pfa via exact Erlang tail inversion
/// (Newton-Raphson on regularized upper incomplete gamma Q(k, k * T) = pfa).
float compute_fcme_threshold_factor(uint32_t dof_complex, float pfa) noexcept;

/// Run Forward Consecutive Mean Excision (FCME) on `count` non-negative power
/// samples in `powers[0..count-1]`.
///
/// - `dof_complex`: number of complex dimensions averaged into each power value
///   (e.g., `nof_rx_ports * samples_per_bin`).
/// - `pfa`: target false-alarm rate (e.g., 1e-3).
/// - `init_fraction`: initial clean quantile fraction (e.g., 0.25).
/// - `max_iters`: hard iteration cap for real-time determinism (e.g., 8).
/// - `excised_mask_out`: optional caller-owned output array of length `count`
///   where 1 = interference detected (excised), 0 = clean noise.
/// - `confidence_out`: optional caller-owned uint8_t array [0..255] mapping
///   excess INR above the clean floor to O-RAN/OCUDU spectrum confidence.
/// - `ws`: per-worker pre-allocated scratchpad (capacity >= count).
fcme_result run_fcme(const float* powers, uint32_t count, uint32_t dof_complex, float pfa, float init_fraction,
                     uint32_t max_iters, uint8_t* excised_mask_out, uint8_t* confidence_out,
                     fcme_workspace& ws) noexcept;

} // namespace ocudu::dapp::beam_nulling
