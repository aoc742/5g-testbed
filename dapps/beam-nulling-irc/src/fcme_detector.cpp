// SPDX-License-Identifier: BSD-3-Clause-Clear
// Forward Consecutive Mean Excision (FCME) Implementation
//
// References:
//   - P. Henttu & S. Aromaa, "Consecutive Mean Excision Algorithm", IEEE ISSSTA 2002.
//   - J. Vartiainen et al., "Localization of Multiple Narrowband Signals Based on the
//     FCME Algorithm", IEEE Trans. Signal Processing / EURASIP JASP.

#include "beam_nulling_irc/fcme_detector.h"
#include <algorithm>
#include <cmath>
#include <cstring>

namespace ocudu::dapp::beam_nulling {

namespace {

/// Upper regularized incomplete gamma Q(k, x) for integer shape k >= 1:
///   Q(k, x) = exp(-x) * sum_{j=0}^{k-1} (x^j / j!)
/// Computed in log-space for numerical stability across large k (up to 1024).
double erlang_tail_prob(uint32_t k, double x) noexcept
{
  if (x <= 0.0) {
    return 1.0;
  }
  if (k == 1U) {
    return std::exp(-x);
  }
  // For large k where Wilson-Hilferty is accurate and sum is long, use log-sum-exp.
  double log_term = -x;
  double sum      = std::exp(log_term);
  for (uint32_t j = 1U; j < k; ++j) {
    log_term += std::log(x) - std::log(static_cast<double>(j));
    if (log_term > -700.0) {
      sum += std::exp(log_term);
    }
  }
  return std::clamp(sum, 0.0, 1.0);
}

/// Derivative d/dx Q(k, x) = -x^{k-1} exp(-x) / (k-1)!
double erlang_pdf(uint32_t k, double x) noexcept
{
  if (x <= 0.0) {
    return k == 1U ? 1.0 : 0.0;
  }
  const double log_p = (static_cast<double>(k) - 1.0) * std::log(x) - x - std::lgamma(static_cast<double>(k));
  return log_p > -700.0 ? std::exp(log_p) : 0.0;
}

/// Fast inverse standard normal approximation (Acklam / Beasley-Springer-Moro) for initial guess.
double normal_inv_upper(double pfa) noexcept
{
  // Rational approximation accurate to ~1e-4 for pfa in [1e-8, 0.5].
  const double t = std::sqrt(-2.0 * std::log(std::clamp(pfa, 1.0e-12, 0.499999)));
  constexpr double c0 = 2.515517;
  constexpr double c1 = 0.802853;
  constexpr double c2 = 0.010328;
  constexpr double d1 = 1.432788;
  constexpr double d2 = 0.189269;
  constexpr double d3 = 0.001308;
  return t - (c0 + c1 * t + c2 * t * t) / (1.0 + d1 * t + d2 * t * t + d3 * t * t * t);
}

} // namespace

float compute_fcme_threshold_factor(uint32_t dof_complex, float pfa) noexcept
{
  const double p = std::clamp(static_cast<double>(pfa), 1.0e-7, 0.25);
  const uint32_t k = std::max<uint32_t>(1U, dof_complex);
  if (k == 1U) {
    // Exact exponential distribution: P(X > T) = exp(-T) = pfa => T = -ln(pfa).
    return static_cast<float>(-std::log(p));
  }

  // Initial guess via Wilson-Hilferty cube-root chi-square approximation.
  const double z   = normal_inv_upper(p);
  const double df  = 2.0 * static_cast<double>(k);
  const double a   = 2.0 / (9.0 * df);
  const double wh  = 1.0 - a + z * std::sqrt(a);
  double       x   = std::max(1.0e-3, static_cast<double>(k) * wh * wh * wh);

  // Refine with safeguarded Newton-Raphson for moderate k (exact to 1e-6 in <= 6 iters).
  if (k <= 256U) {
    for (uint32_t iter = 0U; iter < 8U; ++iter) {
      const double f  = erlang_tail_prob(k, x) - p;
      const double df_dx = -erlang_pdf(k, x);
      if (std::abs(f) < 1.0e-7 * p || std::abs(df_dx) < 1.0e-30) {
        break;
      }
      const double step = std::clamp(f / df_dx, -0.5 * x, 2.0 * static_cast<double>(k));
      x                 = std::max(1.0e-3, x - step);
    }
  }

  return static_cast<float>(std::max(1.05, x / static_cast<double>(k)));
}

fcme_result run_fcme(const float* powers, uint32_t count, uint32_t dof_complex, float pfa, float init_fraction,
                     uint32_t max_iters, uint8_t* excised_mask_out, uint8_t* confidence_out,
                     fcme_workspace& ws) noexcept
{
  fcme_result res{};
  if (powers == nullptr || count == 0U) {
    return res;
  }
  const uint32_t n = std::min<uint32_t>(count, static_cast<uint32_t>(sizeof(ws.sorted_powers) / sizeof(float)));

  for (uint32_t i = 0U; i != n; ++i) {
    const float p       = std::isfinite(powers[i]) && powers[i] > 0.0F ? powers[i] : 0.0F;
    ws.sorted_powers[i] = p;
    ws.sorted_indices[i] = i;
  }

  // Sort indices by ascending power (in-place, zero heap allocation).
  std::sort(ws.sorted_indices, ws.sorted_indices + n,
            [&](uint32_t a, uint32_t b) noexcept { return ws.sorted_powers[a] < ws.sorted_powers[b]; });

  const float    t_cme   = compute_fcme_threshold_factor(dof_complex, pfa);
  const float    frac    = std::clamp(init_fraction, 0.05F, 0.60F);
  uint32_t       q_size  = std::max<uint32_t>(1U, static_cast<uint32_t>(std::floor(frac * static_cast<float>(n))));
  if (q_size > n) {
    q_size = n;
  }

  double clean_sum = 0.0;
  for (uint32_t i = 0U; i != q_size; ++i) {
    clean_sum += static_cast<double>(ws.sorted_powers[ws.sorted_indices[i]]);
  }

  // Iterative forward inclusion: absorb sorted samples below T_CME * mean(Q).
  const uint32_t cap_iters = std::clamp(max_iters, 1U, 32U);
  float          threshold = 0.0F;
  uint32_t       iters     = 0U;
  for (; iters != cap_iters; ++iters) {
    const double mean_clean = clean_sum / static_cast<double>(q_size);
    threshold               = static_cast<float>(static_cast<double>(t_cme) * mean_clean);

    // Advance q_size over sorted samples <= threshold (monotone O(N) total across all iterations!).
    uint32_t next_q = q_size;
    while (next_q < n && ws.sorted_powers[ws.sorted_indices[next_q]] <= threshold) {
      clean_sum += static_cast<double>(ws.sorted_powers[ws.sorted_indices[next_q]]);
      ++next_q;
    }
    if (next_q == q_size || next_q == n) {
      q_size = next_q;
      ++iters;
      break;
    }
    q_size = next_q;
  }

  const float clean_mean =
      q_size > 0U ? static_cast<float>(clean_sum / static_cast<double>(q_size)) : 0.0F;
  threshold = t_cme * clean_mean;

  res.clean_noise_power = clean_mean;
  res.threshold         = threshold;
  res.excised_count     = n - q_size;
  res.iterations        = iters;
  res.excised_fraction  = static_cast<float>(res.excised_count) / static_cast<float>(n);

  if (excised_mask_out != nullptr) {
    std::memset(excised_mask_out, 0, count);
    for (uint32_t rank = q_size; rank != n; ++rank) {
      excised_mask_out[ws.sorted_indices[rank]] = 1U;
    }
  }

  if (confidence_out != nullptr) {
    std::memset(confidence_out, 0, count);
    const float denom = std::max(threshold, 1.0e-12F);
    for (uint32_t rank = q_size; rank != n; ++rank) {
      const uint32_t idx   = ws.sorted_indices[rank];
      const float    ratio = ws.sorted_powers[idx] / denom;
      // Map ratio in [1, 16] (0..12 dB above FCME threshold) smoothly into [96..255].
      const float db_over = ratio > 1.0F ? 10.0F * std::log10(ratio) : 0.0F;
      const float conf    = std::clamp(96.0F + db_over * (159.0F / 12.0F), 96.0F, 255.0F);
      confidence_out[idx] = static_cast<uint8_t>(std::lrint(conf));
    }
  }

  return res;
}

} // namespace ocudu::dapp::beam_nulling
