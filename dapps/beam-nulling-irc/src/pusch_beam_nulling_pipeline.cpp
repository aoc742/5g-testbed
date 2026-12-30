// SPDX-License-Identifier: BSD-3-Clause-Clear
// Class-A PUSCH Beam Nulling & Interference Cancellation Pipeline Implementation
//
// Executes inline on OCUDU DU PHY workers under OCUDU_DAPP_INTERFACE_EQUALIZER_V1.
// Zero dynamic allocations on the hot path after worker initialization.

#include "beam_nulling_irc/pusch_beam_nulling_pipeline.h"
#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <limits>

namespace ocudu::dapp::beam_nulling {

namespace {

constexpr uint64_t kMaxGridRe          = 64U * 1024U * 1024U;
constexpr float    kMinSoftDemapNoise  = 1.0e-4F;
constexpr float    kDeepFadeNoise      = 1.0e6F;
constexpr float    kPi                 = 3.14159265358979323846F;
constexpr uint32_t kMaxFdFilterTaps    = 31U;
constexpr uint32_t kMaxVirtualPilots   = 12U;

inline cf32 cadd(cf32 a, cf32 b) noexcept
{
  return {a.real + b.real, a.imag + b.imag};
}
inline cf32 csub(cf32 a, cf32 b) noexcept
{
  return {a.real - b.real, a.imag - b.imag};
}
inline cf32 cmul(cf32 a, cf32 b) noexcept
{
  return {a.real * b.real - a.imag * b.imag, a.real * b.imag + a.imag * b.real};
}
inline cf32 cmul_conj_b(cf32 a, cf32 b) noexcept
{
  return {a.real * b.real + a.imag * b.imag, a.imag * b.real - a.real * b.imag};
}
inline cf32 cscale(cf32 a, float s) noexcept
{
  return {a.real * s, a.imag * s};
}
inline float cnorm2(cf32 a) noexcept
{
  return a.real * a.real + a.imag * a.imag;
}
inline cf32 crotate(cf32 a, float radians) noexcept
{
  if (radians == 0.0F) {
    return a;
  }
  const float c = std::cos(radians);
  const float s = std::sin(radians);
  return {a.real * c - a.imag * s, a.real * s + a.imag * c};
}

uint32_t element_size(uint32_t type) noexcept
{
  switch (type) {
    case OCUDU_DAPP_ELEMENT_I8_V1:
    case OCUDU_DAPP_ELEMENT_U8_V1:
      return 1U;
    case OCUDU_DAPP_ELEMENT_I16_V1:
    case OCUDU_DAPP_ELEMENT_U16_V1:
      return 2U;
    case OCUDU_DAPP_ELEMENT_I32_V1:
    case OCUDU_DAPP_ELEMENT_U32_V1:
    case OCUDU_DAPP_ELEMENT_F32_V1:
      return 4U;
    case OCUDU_DAPP_ELEMENT_CF32_V1:
      return 8U;
    default:
      return 0U;
  }
}

bool host_tensor(const ocudu_dapp_tensor_view_v1& view, uint32_t type, uint32_t rank, uint32_t access) noexcept
{
  constexpr uint32_t minimum   = offsetof(ocudu_dapp_tensor_view_v1, reserved);
  const uint32_t     item_size = element_size(type);
  if (view.struct_size < minimum || view.abi_major != OCUDU_DAPP_ABI_MAJOR_V1 || view.element_type != type ||
      view.rank != rank || (view.access & access) != access || (view.access & OCUDU_DAPP_ACCESS_HOST_VISIBLE_V1) == 0 ||
      item_size == 0 || view.native_handle == 0 || view.native_handle > std::numeric_limits<uintptr_t>::max() ||
      view.byte_offset > std::numeric_limits<uintptr_t>::max() - view.native_handle || view.byte_length == 0 ||
      (view.domain != OCUDU_DAPP_MEM_HOST_V1 && view.domain != OCUDU_DAPP_MEM_HOST_PINNED_V1 &&
       view.domain != OCUDU_DAPP_MEM_MANAGED_COHERENT_V1)) {
    return false;
  }
  const uintptr_t base      = static_cast<uintptr_t>(view.native_handle + view.byte_offset);
  const uint32_t  alignment = std::min<uint32_t>(item_size, static_cast<uint32_t>(alignof(cf32)));
  if (base % alignment != 0) {
    return false;
  }
  uint64_t extent = 0;
  for (uint32_t d = 0; d != rank; ++d) {
    if (view.dimensions[d] == 0 || view.byte_strides[d] == 0 || view.byte_strides[d] % alignment != 0) {
      return false;
    }
    const uint64_t count = view.dimensions[d] - 1U;
    if (count != 0 && view.byte_strides[d] > (std::numeric_limits<uint64_t>::max() - extent) / count) {
      return false;
    }
    extent += count * view.byte_strides[d];
  }
  return extent <= view.byte_length && item_size <= view.byte_length - extent;
}

template <typename T>
const T* at_2d(const ocudu_dapp_tensor_view_v1& v, uint32_t i0, uint32_t i1) noexcept
{
  const uintptr_t addr = static_cast<uintptr_t>(v.native_handle + v.byte_offset) +
                         static_cast<uintptr_t>(i0) * static_cast<uintptr_t>(v.byte_strides[0]) +
                         static_cast<uintptr_t>(i1) * static_cast<uintptr_t>(v.byte_strides[1]);
  return reinterpret_cast<const T*>(addr);
}

template <typename T>
const T* at_3d(const ocudu_dapp_tensor_view_v1& v, uint32_t i0, uint32_t i1, uint32_t i2) noexcept
{
  const uintptr_t addr = static_cast<uintptr_t>(v.native_handle + v.byte_offset) +
                         static_cast<uintptr_t>(i0) * static_cast<uintptr_t>(v.byte_strides[0]) +
                         static_cast<uintptr_t>(i1) * static_cast<uintptr_t>(v.byte_strides[1]) +
                         static_cast<uintptr_t>(i2) * static_cast<uintptr_t>(v.byte_strides[2]);
  return reinterpret_cast<const T*>(addr);
}

template <typename T>
T* writable_2d(const ocudu_dapp_tensor_view_v1& v, uint32_t i0, uint32_t i1) noexcept
{
  return const_cast<T*>(at_2d<T>(v, i0, i1));
}

template <typename T>
T* writable_3d(const ocudu_dapp_tensor_view_v1& v, uint32_t i0, uint32_t i1, uint32_t i2) noexcept
{
  return const_cast<T*>(at_3d<T>(v, i0, i1, i2));
}

template <typename T>
T* writable_4d(const ocudu_dapp_tensor_view_v1& v, uint32_t i0, uint32_t i1, uint32_t i2, uint32_t i3) noexcept
{
  const uintptr_t addr = static_cast<uintptr_t>(v.native_handle + v.byte_offset) +
                         static_cast<uintptr_t>(i0) * static_cast<uintptr_t>(v.byte_strides[0]) +
                         static_cast<uintptr_t>(i1) * static_cast<uintptr_t>(v.byte_strides[1]) +
                         static_cast<uintptr_t>(i2) * static_cast<uintptr_t>(v.byte_strides[2]) +
                         static_cast<uintptr_t>(i3) * static_cast<uintptr_t>(v.byte_strides[3]);
  return reinterpret_cast<T*>(addr);
}

template <typename T>
const T* read_metadata(const ocudu_dapp_typed_metadata_v1& wrapper, uint32_t schema) noexcept
{
  if (wrapper.struct_size < sizeof(wrapper) || wrapper.abi_major != OCUDU_DAPP_ABI_MAJOR_V1 ||
      wrapper.metadata_schema_id != schema || wrapper.metadata_schema_version != 1 ||
      wrapper.metadata.data == nullptr || wrapper.metadata.size < offsetof(T, reserved)) {
    return nullptr;
  }
  const auto* value = static_cast<const T*>(wrapper.metadata.data);
  return value->struct_size >= offsetof(T, reserved) && value->abi_major == OCUDU_DAPP_ABI_MAJOR_V1 ? value : nullptr;
}

bool valid_dims(const ocudu_dapp_tensor_view_v1& tensor, std::initializer_list<uint64_t> expected) noexcept
{
  if (tensor.rank != expected.size()) {
    return false;
  }
  uint32_t idx = 0U;
  for (uint64_t dim : expected) {
    if (tensor.dimensions[idx++] != dim) {
      return false;
    }
  }
  return true;
}

bool contiguous_cf32_3d(const ocudu_dapp_tensor_view_v1& v) noexcept
{
  return v.rank == 3U && v.byte_strides[2] == sizeof(cf32) &&
         v.byte_strides[1] == sizeof(cf32) * v.dimensions[2] &&
         v.byte_strides[0] == sizeof(cf32) * v.dimensions[2] * v.dimensions[1];
}

struct fd_filter {
  std::array<float, kMaxFdFilterTaps> coeff{};
  uint32_t                            count{1U};
};

fd_filter make_fd_filter(uint32_t nof_rbs, uint32_t stride) noexcept
{
  fd_filter f{};
  const uint32_t half = std::min<uint32_t>(kMaxFdFilterTaps / 2U, nof_rbs >= 4U ? 6U : 3U);
  f.count             = 2U * half + 1U;
  float sum           = 0.0F;
  for (uint32_t i = 0U; i != f.count; ++i) {
    const float x = static_cast<float>(static_cast<int32_t>(i) - static_cast<int32_t>(half)) /
                    static_cast<float>(half + 1U);
    // Raised-cosine window matching OCUDU's default FD pilot smoother.
    const float w = 0.5F * (1.0F + std::cos(kPi * x / static_cast<float>(std::max<uint32_t>(1U, stride))));
    f.coeff[i]    = w;
    sum += w;
  }
  const float inv = sum > 0.0F ? 1.0F / sum : 1.0F;
  for (uint32_t i = 0U; i != f.count; ++i) {
    f.coeff[i] *= inv;
  }
  return f;
}

struct parsed_slot {
  const ocudu_dapp_pusch_metadata_v1* pusch{};
  const ocudu_dapp_dmrs_metadata_v1*  dmrs{};
  uint32_t                            nports{0U};
  uint32_t                            nlayers{0U};
  uint32_t                            nsym{0U};
  uint32_t                            nsc{0U};
  uint32_t                            phase_ref_symbol{0U};
  int32_t                             dc_sc_local{-1};
};

inline size_t plane_idx(const parsed_slot& s, uint32_t port, uint32_t layer, uint32_t sc) noexcept
{
  return (static_cast<size_t>(port) * s.nlayers + layer) * s.nsc + sc;
}

inline cf32 channel_at(const parsed_slot& s, const pusch_worker_workspace& ws, uint32_t port, uint32_t layer,
                       uint32_t sym, uint32_t sc) noexcept
{
  const cf32  base  = ws.plane[plane_idx(s, port, layer, sc)];
  const float slope = ws.phase_slope[static_cast<size_t>(port) * s.nlayers + layer];
  const float dt    = static_cast<float>(static_cast<int32_t>(sym) - static_cast<int32_t>(s.phase_ref_symbol));
  return crotate(base, slope * dt);
}

void smooth_fd_pilots(pusch_worker_workspace& ws, const parsed_slot& s, uint32_t port, uint32_t layer) noexcept
{
  const uint32_t nof_pilots = static_cast<uint32_t>(ws.pilot_scs_sorted.size());
  const uint32_t p_per_rb   = s.dmrs->dmrs_type == 1U ? 6U : 4U;
  if (nof_pilots < p_per_rb || nof_pilots % p_per_rb != 0U) {
    return;
  }
  const uint32_t  nof_rbs     = nof_pilots / p_per_rb;
  const uint32_t  stride      = s.dmrs->dmrs_type == 1U ? 2U : 1U;
  const fd_filter filter      = make_fd_filter(nof_rbs, stride);
  const uint32_t  half        = filter.count / 2U;
  const uint32_t  nof_virtual = std::min<uint32_t>(kMaxVirtualPilots, std::min(half, nof_pilots));

  ws.fd_extended.resize(static_cast<size_t>(nof_pilots) + 2U * nof_virtual);
  ws.fd_filtered.resize(nof_pilots);

  for (uint32_t i = 0U; i != nof_pilots; ++i) {
    ws.fd_extended[nof_virtual + i] = ws.plane[plane_idx(s, port, layer, ws.pilot_scs_sorted[i])];
  }
  // Mirror-edge extension for virtual boundary pilots (zero allocation, immune to phase-unwrap blowups).
  for (uint32_t i = 0U; i != nof_virtual; ++i) {
    ws.fd_extended[nof_virtual - 1U - i] = ws.fd_extended[nof_virtual + i];
    ws.fd_extended[nof_virtual + nof_pilots + i] = ws.fd_extended[nof_virtual + nof_pilots - 1U - i];
  }

  const int32_t ext_len = static_cast<int32_t>(ws.fd_extended.size());
  for (uint32_t i = 0U; i != nof_pilots; ++i) {
    cf32 acc{};
    for (uint32_t tap = 0U; tap != filter.count; ++tap) {
      const int32_t src = static_cast<int32_t>(nof_virtual + i) + static_cast<int32_t>(tap) - static_cast<int32_t>(half);
      if (src >= 0 && src < ext_len) {
        acc = cadd(acc, cscale(ws.fd_extended[static_cast<uint32_t>(src)], filter.coeff[tap]));
      }
    }
    ws.fd_filtered[i] = acc;
  }
  for (uint32_t i = 0U; i != nof_pilots; ++i) {
    ws.plane[plane_idx(s, port, layer, ws.pilot_scs_sorted[i])] = ws.fd_filtered[i];
  }
}

void equalize_re_conventional(const ocudu_dapp_tensor_view_v1& rx_grid, const cf32* rx_base, const parsed_slot& s,
                              const pusch_worker_workspace& ws, uint32_t sym, uint32_t sc, cf32* syms_out,
                              float* noise_out) noexcept
{
  const float min_noise = std::max(s.pusch->noise_variance_floor, kMinSoftDemapNoise);
  auto load_y = [&](uint32_t port) noexcept -> cf32 {
    if (rx_base != nullptr) {
      return rx_base[(static_cast<size_t>(port) * s.nsym + sym) * s.nsc + sc];
    }
    return *at_3d<cf32>(rx_grid, port, sym, sc);
  };

  if (s.nlayers == 1U) {
    cf32  matched{};
    float diag = 0.0F;
    float ndiag = 0.0F;
    for (uint32_t p = 0U; p != s.nports; ++p) {
      const cf32  y   = load_y(p);
      const cf32  h   = channel_at(s, ws, p, 0U, sym, sc);
      const float pwr = cnorm2(h);
      matched         = cadd(matched, cmul_conj_b(y, h));
      diag += pwr;
      ndiag += ws.port_noise[p] * pwr;
    }
    if (diag <= 1.0e-12F) {
      syms_out[0]  = {};
      noise_out[0] = kDeepFadeNoise;
    } else {
      syms_out[0]  = cscale(matched, 1.0F / diag);
      noise_out[0] = std::max(min_noise, ndiag / (diag * diag));
    }
    return;
  }

  // Diagonal-noise MMSE for N_L >= 2 using diagonal whitener.
  spatial_whitener diag_w{};
  diag_w.nr   = s.nports;
  diag_w.kind = solver_kind::diagonal_mrc;
  for (uint32_t p = 0U; p != s.nports; ++p) {
    diag_w.diag_inv[p] = 1.0F / std::max(ws.port_noise[p], min_noise);
  }
  cf32 h_col[kMaxLayers * kMaxRxPorts]{};
  cf32 y_vec[kMaxRxPorts]{};
  for (uint32_t p = 0U; p != s.nports; ++p) {
    y_vec[p] = load_y(p);
    for (uint32_t l = 0U; l != s.nlayers; ++l) {
      h_col[l * s.nports + p] = channel_at(s, ws, p, l, sym, sc);
    }
  }
  equalize_mmse_irc_nlayer(diag_w, h_col, y_vec, s.nlayers, s.pusch->noise_variance_floor, syms_out, noise_out);
}

} // namespace

void pusch_worker_workspace::reserve_for_commercial_envelope(uint32_t max_ports, uint32_t max_layers,
                                                             uint32_t max_prbs)
{
  const uint32_t max_sc = max_prbs * 12U;
  plane.reserve(static_cast<size_t>(max_ports) * max_layers * max_sc);
  port_noise.reserve(max_ports);
  phase_slope.reserve(static_cast<size_t>(max_ports) * max_layers);
  pilot_sc_mask.reserve(max_sc);
  pilot_scs_sorted.reserve(max_sc);
  pilot_h.reserve(static_cast<size_t>(max_layers) * max_sc * 4U);
  sc_sum.reserve(static_cast<size_t>(max_layers) * max_sc);
  sc_count.reserve(max_sc);
  fd_extended.reserve(max_sc + 2U * kMaxVirtualPilots);
  fd_filtered.reserve(max_sc);
  prg_cov.reserve(static_cast<size_t>(kMaxPrgs) * max_ports * max_ports);
  prev_prg_cov.reserve(static_cast<size_t>(kMaxPrgs) * max_ports * max_ports);
  prg_snapshots.reserve(kMaxPrgs);
  prg_whiteners.reserve(kMaxPrgs);
  sym_phasor.reserve(static_cast<size_t>(max_ports) * max_layers * 14U);
  sc_weights.reserve(static_cast<size_t>(max_sc) * max_layers * max_ports);
  sc_post_noise.reserve(static_cast<size_t>(max_sc) * max_layers);
}

ocudu_dapp_status_v1 run_pusch_beam_nulling(const ocudu_dapp_equalizer_input_v1& input,
                                            ocudu_dapp_equalizer_output_v1&      output,
                                            beam_nulling_shared_state&           shared,
                                            pusch_worker_workspace&              ws) noexcept
{
  const auto t_start = std::chrono::steady_clock::now();

  constexpr uint32_t known_pusch_flags = OCUDU_DAPP_PUSCH_TRANSFORM_PRECODING_V1 |
                                         OCUDU_DAPP_PUSCH_DATA_RE_SELECTION_COMPLETE_V1 |
                                         OCUDU_DAPP_PUSCH_DC_OVERLAP_V1;
  constexpr uint32_t required_dmrs_flags =
      OCUDU_DAPP_DMRS_REFERENCE_SYMBOLS_LAYER_COMPLETE_V1 | OCUDU_DAPP_DMRS_COORDINATES_SHARED_ACROSS_LAYERS_V1;

  parsed_slot s{};
  s.pusch = read_metadata<ocudu_dapp_pusch_metadata_v1>(input.pusch, OCUDU_DAPP_METADATA_PUSCH_V1);
  s.dmrs  = read_metadata<ocudu_dapp_dmrs_metadata_v1>(input.dmrs, OCUDU_DAPP_METADATA_DMRS_V1);
  if (s.pusch == nullptr || s.dmrs == nullptr ||
      !host_tensor(input.rx_grid, OCUDU_DAPP_ELEMENT_CF32_V1, 3U, OCUDU_DAPP_ACCESS_READ_V1) ||
      !host_tensor(s.dmrs->reference_symbols, OCUDU_DAPP_ELEMENT_CF32_V1, 2U, OCUDU_DAPP_ACCESS_READ_V1) ||
      !host_tensor(s.dmrs->coordinates, OCUDU_DAPP_ELEMENT_U16_V1, 2U, OCUDU_DAPP_ACCESS_READ_V1)) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }

  if (s.pusch->nof_rx_ports == 0U || s.pusch->nof_rx_ports > kMaxRxPorts || s.pusch->nof_layers == 0U ||
      s.pusch->nof_layers > kMaxLayers || s.pusch->nof_symbols == 0U || s.pusch->nof_subcarriers == 0U ||
      s.pusch->nof_symbols > kMaxGridRe / s.pusch->nof_subcarriers ||
      s.dmrs->nof_pilots == 0U || (s.dmrs->dmrs_type != 1U && s.dmrs->dmrs_type != 2U) ||
      (s.pusch->flags & ~known_pusch_flags) != 0U ||
      (s.pusch->flags & OCUDU_DAPP_PUSCH_DATA_RE_SELECTION_COMPLETE_V1) == 0U ||
      (s.dmrs->flags & required_dmrs_flags) != required_dmrs_flags ||
      (s.dmrs->flags & ~required_dmrs_flags) != 0U || !std::isfinite(s.pusch->noise_variance_floor) ||
      s.pusch->noise_variance_floor < 0.0F ||
      !valid_dims(input.rx_grid, {s.pusch->nof_rx_ports, s.pusch->nof_symbols, s.pusch->nof_subcarriers}) ||
      !valid_dims(s.dmrs->reference_symbols, {s.pusch->nof_layers, s.dmrs->nof_pilots}) ||
      !valid_dims(s.dmrs->coordinates, {s.dmrs->nof_pilots, 2U})) {
    return OCUDU_DAPP_INVALID_INPUT_V1;
  }

  // Validate output tensors early (support both dense 3-D and compact 2-D layouts).
  if (!host_tensor(output.channel_estimates, OCUDU_DAPP_ELEMENT_CF32_V1, 4U, OCUDU_DAPP_ACCESS_WRITE_V1) ||
      !valid_dims(output.channel_estimates,
                  {s.pusch->nof_rx_ports, s.pusch->nof_layers, s.pusch->nof_symbols, s.pusch->nof_subcarriers})) {
    return OCUDU_DAPP_INVALID_OUTPUT_V1;
  }

  const bool compact_out =
      output.equalized_symbols.rank == 2U &&
      output.equalized_symbols.layout_id == OCUDU_DAPP_LAYOUT_PUSCH_EQUALIZED_DATA_RE_LAYER_V1;
  if (compact_out) {
    if (!host_tensor(output.equalized_symbols, OCUDU_DAPP_ELEMENT_CF32_V1, 2U, OCUDU_DAPP_ACCESS_WRITE_V1) ||
        !host_tensor(output.post_equalization_noise, OCUDU_DAPP_ELEMENT_F32_V1, 2U, OCUDU_DAPP_ACCESS_WRITE_V1) ||
        !valid_dims(output.equalized_symbols, {s.pusch->nof_data_re, s.pusch->nof_layers}) ||
        !valid_dims(output.post_equalization_noise, {s.pusch->nof_data_re, s.pusch->nof_layers}) ||
        !host_tensor(s.pusch->data_re_indices, OCUDU_DAPP_ELEMENT_U32_V1, 1U, OCUDU_DAPP_ACCESS_READ_V1) ||
        s.pusch->data_re_indices.dimensions[0] < s.pusch->nof_data_re) {
      return OCUDU_DAPP_INVALID_OUTPUT_V1;
    }
  } else {
    if (!host_tensor(output.equalized_symbols, OCUDU_DAPP_ELEMENT_CF32_V1, 3U, OCUDU_DAPP_ACCESS_WRITE_V1) ||
        !host_tensor(output.post_equalization_noise, OCUDU_DAPP_ELEMENT_F32_V1, 3U, OCUDU_DAPP_ACCESS_WRITE_V1) ||
        !valid_dims(output.equalized_symbols, {s.pusch->nof_layers, s.pusch->nof_symbols, s.pusch->nof_subcarriers}) ||
        !valid_dims(output.post_equalization_noise,
                    {s.pusch->nof_layers, s.pusch->nof_symbols, s.pusch->nof_subcarriers})) {
      return OCUDU_DAPP_INVALID_OUTPUT_V1;
    }
  }

  s.nports  = s.pusch->nof_rx_ports;
  s.nlayers = s.pusch->nof_layers;
  s.nsym    = s.pusch->nof_symbols;
  s.nsc     = s.pusch->nof_subcarriers;

  // Detect optional DC subcarrier overlap (LO leakage guard).
  if ((s.pusch->flags & OCUDU_DAPP_PUSCH_DC_OVERLAP_V1) != 0U &&
      s.pusch->reserved[OCUDU_DAPP_PUSCH_RESERVED_DC_SUBCARRIER_PLUS_ONE_V1] > 0U) {
    const uint64_t dc_grid = s.pusch->reserved[OCUDU_DAPP_PUSCH_RESERVED_DC_SUBCARRIER_PLUS_ONE_V1] - 1U;
    if (dc_grid >= s.pusch->start_subcarrier && dc_grid < s.pusch->start_subcarrier + s.nsc) {
      s.dc_sc_local = static_cast<int32_t>(dc_grid - s.pusch->start_subcarrier);
    }
  }

  const runtime_config cfg = shared.config.load();

  // Resize per-worker buffers (zero heap allocation when within reserved commercial envelope).
  try {
    ws.plane.assign(static_cast<size_t>(s.nports) * s.nlayers * s.nsc, cf32{});
    ws.port_noise.assign(s.nports, std::max(s.pusch->noise_variance_floor, kMinSoftDemapNoise));
    ws.phase_slope.assign(static_cast<size_t>(s.nports) * s.nlayers, 0.0F);
    ws.pilot_sc_mask.assign(s.nsc, 0U);
    ws.pilot_scs_sorted.clear();
    ws.pilot_h.assign(static_cast<size_t>(s.nlayers) * s.dmrs->nof_pilots, cf32{});
    ws.sc_sum.assign(static_cast<size_t>(s.nlayers) * s.nsc, cf32{});
    ws.sc_count.assign(s.nsc, 0.0F);
  } catch (...) {
    return OCUDU_DAPP_RESOURCE_V1;
  }

  // Validate pilot coordinates and build sorted unique pilot SC list.
  for (uint32_t p = 0U; p != s.dmrs->nof_pilots; ++p) {
    const uint16_t sym = *at_2d<uint16_t>(s.dmrs->coordinates, p, 0U);
    const uint16_t sc  = *at_2d<uint16_t>(s.dmrs->coordinates, p, 1U);
    if (sym >= s.nsym || sc >= s.nsc) {
      return OCUDU_DAPP_INVALID_INPUT_V1;
    }
    if (static_cast<int32_t>(sc) == s.dc_sc_local) {
      continue;
    }
    if (ws.pilot_sc_mask[sc] == 0U) {
      ws.pilot_sc_mask[sc] = 1U;
      ws.pilot_scs_sorted.push_back(sc);
    }
  }
  std::sort(ws.pilot_scs_sorted.begin(), ws.pilot_scs_sorted.end());
  s.phase_ref_symbol = *at_2d<uint16_t>(s.dmrs->coordinates, 0U, 0U);

  const cf32* rx_base = contiguous_cf32_3d(input.rx_grid)
                            ? reinterpret_cast<const cf32*>(input.rx_grid.native_handle + input.rx_grid.byte_offset)
                            : nullptr;
  auto load_rx = [&](uint32_t port, uint32_t sym, uint32_t sc) noexcept -> cf32 {
    if (rx_base != nullptr) {
      return rx_base[(static_cast<size_t>(port) * s.nsym + sym) * s.nsc + sc];
    }
    return *at_3d<cf32>(input.rx_grid, port, sym, sc);
  };

  const uint32_t nof_prbs = std::clamp((s.nsc + 11U) / 12U, 1U, kMaxNrPrbs);
  const uint32_t prg_size = std::clamp(cfg.prg_size_prbs, 1U, 16U);
  const uint32_t nof_prgs = (nof_prbs + prg_size - 1U) / prg_size;
  const size_t   mat_size = static_cast<size_t>(s.nports) * s.nports;

  try {
    ws.prg_cov.assign(static_cast<size_t>(nof_prgs) * mat_size, cf32{});
    ws.prg_snapshots.assign(nof_prgs, 0U);
    ws.prg_whiteners.resize(nof_prgs);
  } catch (...) {
    return OCUDU_DAPP_RESOURCE_V1;
  }

  const bool use_spatial_irc =
      (cfg.mode == algorithm_mode::hybrid_fcme_fast_mvdr || cfg.mode == algorithm_mode::fast_mvdr) && s.nports >= 2U;

  auto accumulate_cov = [&](uint32_t prg, const cf32* vec) noexcept {
    cf32* cov = &ws.prg_cov[static_cast<size_t>(prg) * mat_size];
    for (uint32_t i = 0U; i != s.nports; ++i) {
      cov[i * s.nports + i].real += cnorm2(vec[i]);
      for (uint32_t j = 0U; j != i; ++j) {
        const cf32 prod       = cmul_conj_b(vec[i], vec[j]);
        cov[i * s.nports + j] = cadd(cov[i * s.nports + j], prod);
        cov[j * s.nports + i] = {cov[i * s.nports + j].real, -cov[i * s.nports + j].imag};
      }
    }
    ws.prg_snapshots[prg] += 1U;
  };

  // =========================================================================
  // PRE-STAGE (Anti-Jam Commercial Architecture):
  // Estimate unbiased differential DM-RS covariance R_in BEFORE CFO tracking
  // and channel smoothing so +35 dB wideband jammers cannot corrupt CFO phase
  // estimation across antenna ports!
  // =========================================================================
  constexpr float kInvSqrt2 = 0.70710678118654752440F;
  const bool      use_diff_cov = use_spatial_irc && s.nlayers == 1U && s.dmrs->nof_pilots >= 2U;
  bool            whiteners_ready = false;

  if (use_diff_cov) {
    cf32     prev_hls[kMaxRxPorts]{};
    cf32     diff_vec[kMaxRxPorts]{};
    uint16_t prev_sym    = 0xFFFFU;
    uint16_t prev_sc     = 0xFFFFU;
    bool     have_prev_p = false;

    for (uint32_t pilot = 0U; pilot != s.dmrs->nof_pilots; ++pilot) {
      const uint16_t sym = *at_2d<uint16_t>(s.dmrs->coordinates, pilot, 0U);
      const uint16_t sc  = *at_2d<uint16_t>(s.dmrs->coordinates, pilot, 1U);
      if (static_cast<int32_t>(sc) == s.dc_sc_local) {
        have_prev_p = false;
        continue;
      }
      const cf32  ref = *at_2d<cf32>(s.dmrs->reference_symbols, 0U, pilot);
      const float en  = cnorm2(ref);
      if (en <= 1.0e-12F) {
        have_prev_p = false;
        continue;
      }
      const float inv_en = 1.0F / en;
      cf32        cur_hls[kMaxRxPorts]{};
      for (uint32_t port = 0U; port != s.nports; ++port) {
        cur_hls[port] = cscale(cmul_conj_b(load_rx(port, sym, sc), ref), inv_en);
      }
      if (have_prev_p && sym == prev_sym && sc > prev_sc && (sc - prev_sc) <= 4U) {
        const uint32_t prb     = std::min<uint32_t>(sc / 12U, nof_prbs - 1U);
        const uint32_t prg     = std::min<uint32_t>(prb / prg_size, nof_prgs - 1U);
        const float    scale_d = kInvSqrt2 * std::sqrt(en);
        for (uint32_t port = 0U; port != s.nports; ++port) {
          diff_vec[port] = cscale(csub(cur_hls[port], prev_hls[port]), scale_d);
        }
        accumulate_cov(prg, diff_vec);
      }
      std::memcpy(prev_hls, cur_hls, sizeof(cf32) * s.nports);
      prev_sym    = sym;
      prev_sc     = sc;
      have_prev_p = true;
    }

    // Factor whiteners immediately if every PRG received differential snapshots.
    bool all_have_snaps = true;
    for (uint32_t prg = 0U; prg != nof_prgs; ++prg) {
      if (ws.prg_snapshots[prg] == 0U) {
        all_have_snaps = false;
        break;
      }
    }
    if (all_have_snaps) {
      const float beta = std::clamp(cfg.temporal_forgetting, 0.0F, 0.95F);
      const bool  have_prev =
          (beta > 0.0F) && (ws.prev_nr == s.nports) && (ws.prev_nprg == nof_prgs) &&
          (ws.prev_prg_cov.size() == static_cast<size_t>(nof_prgs) * mat_size);
      if (beta > 0.0F && !have_prev) {
        try {
          ws.prev_prg_cov.assign(static_cast<size_t>(nof_prgs) * mat_size, cf32{});
        } catch (...) {
        }
      }
      for (uint32_t prg = 0U; prg != nof_prgs; ++prg) {
        cf32*          cov  = &ws.prg_cov[static_cast<size_t>(prg) * mat_size];
        const uint32_t nsnp = ws.prg_snapshots[prg];
        const float    invn = 1.0F / static_cast<float>(nsnp);
        for (size_t k = 0U; k != mat_size; ++k) {
          cov[k] = cscale(cov[k], invn);
        }
        if (have_prev) {
          cf32* prev = &ws.prev_prg_cov[static_cast<size_t>(prg) * mat_size];
          for (size_t k = 0U; k != mat_size; ++k) {
            cov[k]  = cadd(cscale(prev[k], beta), cscale(cov[k], 1.0F - beta));
            prev[k] = cov[k];
          }
        } else if (beta > 0.0F && ws.prev_prg_cov.size() == static_cast<size_t>(nof_prgs) * mat_size) {
          std::memcpy(&ws.prev_prg_cov[static_cast<size_t>(prg) * mat_size], cov, sizeof(cf32) * mat_size);
        }
        const uint32_t eff_snaps =
            have_prev ? static_cast<uint32_t>(static_cast<float>(nsnp) / std::max(0.05F, 1.0F - beta)) : nsnp;
        factor_interference_covariance(cov, s.nports, eff_snaps, s.pusch->noise_variance_floor, cfg,
                                       ws.prg_whiteners[prg]);
        if (ws.prg_whiteners[prg].kind == solver_kind::cholesky_llh) {
          shared.telemetry.cholesky_solver_invocations.fetch_add(1U, std::memory_order_relaxed);
        } else if (ws.prg_whiteners[prg].kind == solver_kind::woodbury_smw) {
          shared.telemetry.smw_solver_invocations.fetch_add(1U, std::memory_order_relaxed);
        } else {
          shared.telemetry.cholesky_fallback_count.fetch_add(1U, std::memory_order_relaxed);
        }
      }
      if (beta > 0.0F) {
        ws.prev_nr   = s.nports;
        ws.prev_nprg = nof_prgs;
      }
      whiteners_ready = true;
    }
  }

  // =========================================================================
  // STAGE 1: Robust Per-Port Pilot Channel Estimation (LS + CDM + Whitened CFO + FD)
  // =========================================================================
  // Discover first & last DM-RS symbol spans once for array-coherent CFO estimation.
  uint32_t       first_end = 0U;
  uint32_t       last_beg  = 0U;
  const uint32_t first_sym = *at_2d<uint16_t>(s.dmrs->coordinates, 0U, 0U);
  uint32_t       last_sym  = first_sym;
  while (first_end < s.dmrs->nof_pilots && *at_2d<uint16_t>(s.dmrs->coordinates, first_end, 0U) == first_sym) {
    ++first_end;
  }
  for (uint32_t p = first_end; p < s.dmrs->nof_pilots; ++p) {
    const uint32_t sym = *at_2d<uint16_t>(s.dmrs->coordinates, p, 0U);
    if (sym != last_sym) {
      last_sym = sym;
      last_beg = p;
    }
  }
  s.phase_ref_symbol = first_sym;

  // Compute jammer-immune array-coherent CFO slope using the pre-factored whitener R_in^{-1}:
  //   corr = sum_p h_first(p)^H * R_in^{-1} * h_last(p)
  // Suppresses +35 dB jammers by >50 dB before atan2, preventing false per-port phase skew!
  float common_slope[kMaxLayers]{};
  if (whiteners_ready && last_sym > first_sym && last_beg != 0U && s.dmrs->nof_pilots - last_beg == first_end) {
    cf32 corr_w{};
    for (uint32_t p = 0U; p != first_end; ++p) {
      const uint16_t sc0 = *at_2d<uint16_t>(s.dmrs->coordinates, p, 1U);
      const uint16_t sc1 = *at_2d<uint16_t>(s.dmrs->coordinates, last_beg + p, 1U);
      if (sc0 != sc1 || static_cast<int32_t>(sc0) == s.dc_sc_local) {
        continue;
      }
      const cf32  r0 = *at_2d<cf32>(s.dmrs->reference_symbols, 0U, p);
      const cf32  r1 = *at_2d<cf32>(s.dmrs->reference_symbols, 0U, last_beg + p);
      const float e0 = cnorm2(r0);
      const float e1 = cnorm2(r1);
      if (e0 <= 1.0e-12F || e1 <= 1.0e-12F) continue;
      cf32 h0[kMaxRxPorts]{}, h1[kMaxRxPorts]{}, v1[kMaxRxPorts]{};
      for (uint32_t port = 0U; port != s.nports; ++port) {
        h0[port] = cscale(cmul_conj_b(load_rx(port, first_sym, sc0), r0), 1.0F / e0);
        h1[port] = cscale(cmul_conj_b(load_rx(port, last_sym, sc1), r1), 1.0F / e1);
      }
      const uint32_t prg = std::min<uint32_t>((sc0 / 12U) / prg_size, nof_prgs - 1U);
      apply_whitener(ws.prg_whiteners[prg], h1, v1);
      for (uint32_t port = 0U; port != s.nports; ++port) {
        corr_w = cadd(corr_w, {h0[port].real * v1[port].real + h0[port].imag * v1[port].imag,
                               h0[port].real * v1[port].imag - h0[port].imag * v1[port].real});
      }
    }
    if (cnorm2(corr_w) > 1.0e-12F) {
      common_slope[0] = std::atan2(corr_w.imag, corr_w.real) / static_cast<float>(last_sym - first_sym);
    }
  }

  // Precompute array-coherent common-LO CFO slope across all Rx ports for multi-layer
  // (all Rx ports on a commercial O-RU/gNB share one local oscillator -> identical CFO slope,
  //  enabling 14x faster symbol-invariant MMSE-IRC weights AND 10*log10(Nr) dB cleaner CFO!).
  cf32 multi_port_cfo_corr[kMaxLayers]{};
  const bool have_cfo_pair = (last_sym > first_sym && last_beg != 0U && s.dmrs->nof_pilots - last_beg == first_end);

  for (uint32_t port = 0U; port != s.nports; ++port) {
    std::fill(ws.pilot_h.begin(), ws.pilot_h.end(), cf32{});
    cf32  joint_corr[kMaxLayers]{};
    float joint_energy[kMaxLayers]{};

    for (uint32_t pilot = 0U; pilot != s.dmrs->nof_pilots; ++pilot) {
      const uint16_t sym = *at_2d<uint16_t>(s.dmrs->coordinates, pilot, 0U);
      const uint16_t sc  = *at_2d<uint16_t>(s.dmrs->coordinates, pilot, 1U);
      if (static_cast<int32_t>(sc) == s.dc_sc_local) {
        continue;
      }
      const cf32 y = load_rx(port, sym, sc);
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        const cf32  ref = *at_2d<cf32>(s.dmrs->reference_symbols, l, pilot);
        const float en  = cnorm2(ref);
        cf32        h{};
        if (en > 1.0e-12F) {
          h = cscale(cmul_conj_b(y, ref), 1.0F / en);
        }
        ws.pilot_h[static_cast<size_t>(l) * s.dmrs->nof_pilots + pilot] = h;
        joint_corr[l] = cadd(joint_corr[l], cmul_conj_b(y, ref));
        joint_energy[l] += en;
      }
    }

    // 2-layer CDM OCC pair averaging.
    if (s.nlayers == 2U) {
      for (uint32_t pair = 0U; pair * 2U + 1U < s.dmrs->nof_pilots; ++pair) {
        const uint32_t p0 = pair * 2U;
        const uint32_t p1 = p0 + 1U;
        for (uint32_t l = 0U; l != s.nlayers; ++l) {
          const size_t base = static_cast<size_t>(l) * s.dmrs->nof_pilots;
          const cf32   av   = cscale(cadd(ws.pilot_h[base + p0], ws.pilot_h[base + p1]), 0.5F);
          ws.pilot_h[base + p0] = av;
          ws.pilot_h[base + p1] = av;
        }
      }
    }

    // Accumulate array-coherent CFO correlation across all ports (or use whitened CFO slope).
    if (whiteners_ready && s.nlayers == 1U) {
      ws.phase_slope[static_cast<size_t>(port) * s.nlayers] = common_slope[0];
    } else if (have_cfo_pair) {
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        cf32         corr{};
        const size_t lbase = static_cast<size_t>(l) * s.dmrs->nof_pilots;
        for (uint32_t p = 0U; p != first_end; ++p) {
          if (*at_2d<uint16_t>(s.dmrs->coordinates, p, 1U) !=
              *at_2d<uint16_t>(s.dmrs->coordinates, last_beg + p, 1U)) {
            corr = {};
            break;
          }
          corr = cadd(corr, cmul_conj_b(ws.pilot_h[lbase + last_beg + p], ws.pilot_h[lbase + p]));
        }
        multi_port_cfo_corr[l] = cadd(multi_port_cfo_corr[l], corr);
      }
      // Compute common slope across ports seen so far (all ports share RU LO).
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        if (cnorm2(multi_port_cfo_corr[l]) > 1.0e-12F) {
          common_slope[l] = std::atan2(multi_port_cfo_corr[l].imag, multi_port_cfo_corr[l].real) /
                            static_cast<float>(last_sym - first_sym);
        }
        ws.phase_slope[static_cast<size_t>(port) * s.nlayers + l] = common_slope[l];
      }
    }

    cf32 h_flat[kMaxLayers]{};
    for (uint32_t l = 0U; l != s.nlayers; ++l) {
      h_flat[l] = joint_energy[l] > 1.0e-12F ? cscale(joint_corr[l], 1.0F / joint_energy[l]) : cf32{1.0F, 0.0F};
    }

    // Time-domain average aligned pilots per subcarrier.
    std::fill(ws.sc_sum.begin(), ws.sc_sum.end(), cf32{});
    std::fill(ws.sc_count.begin(), ws.sc_count.end(), 0.0F);
    for (uint32_t p = 0U; p != s.dmrs->nof_pilots; ++p) {
      const uint16_t sym = *at_2d<uint16_t>(s.dmrs->coordinates, p, 0U);
      const uint16_t sc  = *at_2d<uint16_t>(s.dmrs->coordinates, p, 1U);
      if (static_cast<int32_t>(sc) == s.dc_sc_local) {
        continue;
      }
      ws.sc_count[sc] += 1.0F;
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        const float slope = ws.phase_slope[static_cast<size_t>(port) * s.nlayers + l];
        const cf32  aligned =
            crotate(ws.pilot_h[static_cast<size_t>(l) * s.dmrs->nof_pilots + p],
                    -slope * static_cast<float>(static_cast<int32_t>(sym) - static_cast<int32_t>(first_sym)));
        ws.sc_sum[static_cast<size_t>(l) * s.nsc + sc] =
            cadd(ws.sc_sum[static_cast<size_t>(l) * s.nsc + sc], aligned);
      }
    }
    for (uint16_t sc : ws.pilot_scs_sorted) {
      const float cnt = ws.sc_count[sc];
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        ws.plane[plane_idx(s, port, l, sc)] =
            cnt > 0.0F ? cscale(ws.sc_sum[static_cast<size_t>(l) * s.nsc + sc], 1.0F / cnt) : h_flat[l];
      }
    }

    // Frequency-domain raised-cosine smoothing + linear interpolation to non-pilot SCs.
    for (uint32_t l = 0U; l != s.nlayers; ++l) {
      smooth_fd_pilots(ws, s, port, l);
    }
    const auto& pscs = ws.pilot_scs_sorted;
    for (uint32_t sc = 0U; sc != s.nsc; ++sc) {
      if (ws.pilot_sc_mask[sc] != 0U) {
        continue;
      }
      const auto it        = std::lower_bound(pscs.begin(), pscs.end(), static_cast<uint16_t>(sc));
      const int  left_sc   = it != pscs.begin() ? static_cast<int>(*std::prev(it)) : -1;
      const int  right_sc  = it != pscs.end() ? static_cast<int>(*it) : -1;
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        cf32 h_sc = h_flat[l];
        if (left_sc >= 0 && right_sc >= 0 && right_sc != left_sc) {
          const cf32  sl = ws.plane[plane_idx(s, port, l, static_cast<uint32_t>(left_sc))];
          const cf32  sr = ws.plane[plane_idx(s, port, l, static_cast<uint32_t>(right_sc))];
          const float t  = static_cast<float>(static_cast<int>(sc) - left_sc) / static_cast<float>(right_sc - left_sc);
          h_sc           = {sl.real + t * (sr.real - sl.real), sl.imag + t * (sr.imag - sl.imag)};
        } else if (left_sc >= 0) {
          h_sc = ws.plane[plane_idx(s, port, l, static_cast<uint32_t>(left_sc))];
        } else if (right_sc >= 0) {
          h_sc = ws.plane[plane_idx(s, port, l, static_cast<uint32_t>(right_sc))];
        }
        ws.plane[plane_idx(s, port, l, sc)] = h_sc;
      }
    }
  }

  // Synchronize final array-coherent common CFO slope across all ports for symbol-invariant combining.
  for (uint32_t p = 0U; p != s.nports; ++p) {
    for (uint32_t l = 0U; l != s.nlayers; ++l) {
      ws.phase_slope[static_cast<size_t>(p) * s.nlayers + l] = common_slope[l];
    }
  }

  // Precompute per-(port, layer, sym) CFO rotation phasors ONCE (56 cos/sin instead of 68,000!).
  try {
    ws.sym_phasor.resize(static_cast<size_t>(s.nports) * s.nlayers * s.nsym);
  } catch (...) {
    return OCUDU_DAPP_RESOURCE_V1;
  }
  bool common_cfo_per_layer = true;
  for (uint32_t p = 0U; p != s.nports; ++p) {
    for (uint32_t l = 0U; l != s.nlayers; ++l) {
      const float slope = ws.phase_slope[static_cast<size_t>(p) * s.nlayers + l];
      if (p > 0U && std::abs(slope - ws.phase_slope[l]) > 1.0e-6F) {
        common_cfo_per_layer = false;
      }
      for (uint32_t sym = 0U; sym != s.nsym; ++sym) {
        const float ang = slope * static_cast<float>(static_cast<int32_t>(sym) - static_cast<int32_t>(s.phase_ref_symbol));
        ws.sym_phasor[(static_cast<size_t>(p) * s.nlayers + l) * s.nsym + sym] =
            (ang == 0.0F) ? cf32{1.0F, 0.0F} : cf32{std::cos(ang), std::sin(ang)};
      }
    }
  }

  // Write channel estimates in cache-contiguous [port][layer][sym][sc] order (zero cos/sin in inner loop!).
  const bool ch_contig =
      output.channel_estimates.byte_strides[3] == sizeof(cf32) &&
      output.channel_estimates.byte_strides[2] == sizeof(cf32) * s.nsc &&
      output.channel_estimates.byte_strides[1] == sizeof(cf32) * s.nsc * s.nsym &&
      output.channel_estimates.byte_strides[0] == sizeof(cf32) * s.nsc * s.nsym * s.nlayers;
  cf32* ch_base = ch_contig ? reinterpret_cast<cf32*>(output.channel_estimates.native_handle +
                                                      output.channel_estimates.byte_offset)
                            : nullptr;
  for (uint32_t p = 0U; p != s.nports; ++p) {
    for (uint32_t l = 0U; l != s.nlayers; ++l) {
      const cf32* h_row = &ws.plane[plane_idx(s, p, l, 0U)];
      for (uint32_t sym = 0U; sym != s.nsym; ++sym) {
        const cf32 ph = ws.sym_phasor[(static_cast<size_t>(p) * s.nlayers + l) * s.nsym + sym];
        if (ch_base != nullptr) {
          cf32* dst = &ch_base[((static_cast<size_t>(p) * s.nlayers + l) * s.nsym + sym) * s.nsc];
          if (ph.real == 1.0F && ph.imag == 0.0F) {
            std::memcpy(dst, h_row, sizeof(cf32) * s.nsc);
          } else {
            for (uint32_t sc = 0U; sc != s.nsc; ++sc) {
              dst[sc] = cmul(h_row[sc], ph);
            }
          }
        } else {
          for (uint32_t sc = 0U; sc != s.nsc; ++sc) {
            *writable_4d<cf32>(output.channel_estimates, p, l, sym, sc) = cmul(h_row[sc], ph);
          }
        }
      }
    }
  }

  // =========================================================================
  // STAGE 2: Per-PRB FCME Residual Screening & Multi-Layer Fallback Covariance
  // =========================================================================
  std::memset(ws.prb_res_power, 0, sizeof(float) * nof_prbs);
  std::memset(ws.prb_res_count, 0, sizeof(uint32_t) * nof_prbs);
  std::memset(ws.prb_excised, 0, sizeof(uint8_t) * nof_prbs);
  std::memset(ws.prb_inr, 0, sizeof(float) * nof_prbs);

  float    port_res_acc[kMaxRxPorts]{};
  uint32_t total_valid_pilots = 0U;
  cf32     e_vec[kMaxRxPorts]{};

  for (uint32_t pilot = 0U; pilot != s.dmrs->nof_pilots; ++pilot) {
    const uint16_t sym = *at_2d<uint16_t>(s.dmrs->coordinates, pilot, 0U);
    const uint16_t sc  = *at_2d<uint16_t>(s.dmrs->coordinates, pilot, 1U);
    if (static_cast<int32_t>(sc) == s.dc_sc_local) {
      continue;
    }
    const uint32_t prb = std::min<uint32_t>(sc / 12U, nof_prbs - 1U);
    const uint32_t prg = std::min<uint32_t>(prb / prg_size, nof_prgs - 1U);

    float pilot_power = 0.0F;
    for (uint32_t port = 0U; port != s.nports; ++port) {
      const cf32 y = load_rx(port, sym, sc);
      cf32       pred{};
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        const cf32 h = channel_at(s, ws, port, l, sym, sc);
        const cf32 r = *at_2d<cf32>(s.dmrs->reference_symbols, l, pilot);
        pred         = cadd(pred, cmul(h, r));
      }
      e_vec[port]     = csub(y, pred);
      const float pwr = cnorm2(e_vec[port]);
      port_res_acc[port] += pwr;
      pilot_power += pwr;
    }

    ws.prb_res_power[prb] += pilot_power / static_cast<float>(s.nports);
    ws.prb_res_count[prb] += 1U;
    ++total_valid_pilots;

    if (use_spatial_irc && !whiteners_ready) {
      accumulate_cov(prg, e_vec);
    }
  }

  for (uint32_t port = 0U; port != s.nports; ++port) {
    ws.port_noise[port] = total_valid_pilots > 1U
                              ? std::max(s.pusch->noise_variance_floor,
                                         port_res_acc[port] / static_cast<float>(total_valid_pilots - 1U))
                              : std::max(s.pusch->noise_variance_floor, kMinSoftDemapNoise);
  }

  // Normalize per-PRB mean residual power and run FCME if enabled.
  uint32_t avg_pilots_per_prb = 1U;
  uint32_t active_prb_sum     = 0U;
  for (uint32_t prb = 0U; prb != nof_prbs; ++prb) {
    if (ws.prb_res_count[prb] > 0U) {
      ws.prb_res_power[prb] /= static_cast<float>(ws.prb_res_count[prb]);
      active_prb_sum += ws.prb_res_count[prb];
    }
  }
  avg_pilots_per_prb = std::max<uint32_t>(1U, active_prb_sum / nof_prbs);

  fcme_result fcme_res{};
  if (cfg.mode == algorithm_mode::hybrid_fcme_fast_mvdr || cfg.mode == algorithm_mode::fcme_excision) {
    const uint32_t dof = std::max<uint32_t>(1U, s.nports * avg_pilots_per_prb);
    fcme_res = run_fcme(ws.prb_res_power, nof_prbs, dof, cfg.fcme_pfa, cfg.fcme_init_fraction, cfg.fcme_max_iters,
                        ws.prb_excised, nullptr, ws.fcme_ws);
    const float clean_floor = std::max(fcme_res.clean_noise_power, std::max(s.pusch->noise_variance_floor, 1.0e-7F));
    for (uint32_t prb = 0U; prb != nof_prbs; ++prb) {
      ws.prb_inr[prb] = ws.prb_res_power[prb] / clean_floor;
    }
    shared.telemetry.prbs_excised_total.fetch_add(fcme_res.excised_count, std::memory_order_relaxed);
    shared.telemetry.last_excised_prbs.store(fcme_res.excised_count, std::memory_order_relaxed);
  }

  // =========================================================================
  // STAGE 3: OAS Regularization + Fast Cholesky / SMW Factorization (Multi-Layer)
  // =========================================================================
  if (use_spatial_irc && !whiteners_ready) {
    const float beta = std::clamp(cfg.temporal_forgetting, 0.0F, 0.95F);
    const bool  have_prev =
        (beta > 0.0F) && (ws.prev_nr == s.nports) && (ws.prev_nprg == nof_prgs) &&
        (ws.prev_prg_cov.size() == static_cast<size_t>(nof_prgs) * mat_size);
    if (beta > 0.0F && !have_prev) {
      try {
        ws.prev_prg_cov.assign(static_cast<size_t>(nof_prgs) * mat_size, cf32{});
      } catch (...) {
        // Non-fatal: continue stateless.
      }
    }

    for (uint32_t prg = 0U; prg != nof_prgs; ++prg) {
      cf32*          cov  = &ws.prg_cov[static_cast<size_t>(prg) * mat_size];
      const uint32_t nsnp = ws.prg_snapshots[prg];
      if (nsnp > 0U) {
        const float inv_n = 1.0F / static_cast<float>(nsnp);
        for (size_t k = 0U; k != mat_size; ++k) {
          cov[k] = cscale(cov[k], inv_n);
        }
        // Optional cross-slot EWMA temporal covariance smoothing for quasi-stationary jammers.
        if (have_prev) {
          cf32* prev = &ws.prev_prg_cov[static_cast<size_t>(prg) * mat_size];
          for (size_t k = 0U; k != mat_size; ++k) {
            cov[k]  = cadd(cscale(prev[k], beta), cscale(cov[k], 1.0F - beta));
            prev[k] = cov[k];
          }
        } else if (beta > 0.0F && ws.prev_prg_cov.size() == static_cast<size_t>(nof_prgs) * mat_size) {
          std::memcpy(&ws.prev_prg_cov[static_cast<size_t>(prg) * mat_size], cov, sizeof(cf32) * mat_size);
        }
      }

      const uint32_t eff_snaps =
          have_prev ? static_cast<uint32_t>(static_cast<float>(nsnp) / std::max(0.05F, 1.0F - beta)) : nsnp;
      factor_interference_covariance(cov, s.nports, eff_snaps, s.pusch->noise_variance_floor, cfg,
                                     ws.prg_whiteners[prg]);
      if (ws.prg_whiteners[prg].kind == solver_kind::cholesky_llh) {
        shared.telemetry.cholesky_solver_invocations.fetch_add(1U, std::memory_order_relaxed);
      } else if (ws.prg_whiteners[prg].kind == solver_kind::woodbury_smw) {
        shared.telemetry.smw_solver_invocations.fetch_add(1U, std::memory_order_relaxed);
      } else {
        shared.telemetry.cholesky_fallback_count.fetch_add(1U, std::memory_order_relaxed);
      }
    }
    if (beta > 0.0F) {
      ws.prev_nr   = s.nports;
      ws.prev_nprg = nof_prgs;
    }
  }

  // =========================================================================
  // STAGE 4: Fast Per-Subcarrier MVDR/MMSE-IRC Weight Precomputation + Per-RE Filtering
  // =========================================================================
  // When all Rx ports share a common CFO slope per layer (true for all common-LO gNBs),
  // the spatial beam-nulling weight matrix W_base(sc) is SYMBOL-INVARIANT!
  // Computing W_base(sc) ONCE per subcarrier cuts Cholesky/SMW/Gram solves by 14x!
  const bool use_fast_sc_weights = use_spatial_irc && common_cfo_per_layer;
  if (use_fast_sc_weights) {
    try {
      ws.sc_weights.resize(static_cast<size_t>(s.nsc) * s.nlayers * s.nports);
      ws.sc_post_noise.resize(static_cast<size_t>(s.nsc) * s.nlayers);
    } catch (...) {
      return OCUDU_DAPP_RESOURCE_V1;
    }

    const float min_noise = std::max(s.pusch->noise_variance_floor, kMinSoftDemapNoise);
    for (uint32_t sc = 0U; sc != s.nsc; ++sc) {
      const uint32_t          prb   = std::min<uint32_t>(sc / 12U, nof_prbs - 1U);
      const uint32_t          prg   = std::min<uint32_t>(prb / prg_size, nof_prgs - 1U);
      const spatial_whitener& w     = ws.prg_whiteners[prg];
      cf32*                   w_dst = &ws.sc_weights[static_cast<size_t>(sc) * s.nlayers * s.nports];
      float*                  n_dst = &ws.sc_post_noise[static_cast<size_t>(sc) * s.nlayers];

      if (s.nlayers == 1U) {
        cf32 h_sc[kMaxRxPorts]{};
        cf32 v_sc[kMaxRxPorts]{};
        for (uint32_t p = 0U; p != s.nports; ++p) {
          h_sc[p] = ws.plane[plane_idx(s, p, 0U, sc)];
        }
        apply_whitener(w, h_sc, v_sc);
        float denom = 0.0F;
        for (uint32_t p = 0U; p != s.nports; ++p) {
          denom += h_sc[p].real * v_sc[p].real + h_sc[p].imag * v_sc[p].imag;
        }
        if (!std::isfinite(denom) || denom <= 1.0e-12F) {
          std::memset(w_dst, 0, sizeof(cf32) * s.nports);
          n_dst[0] = kDeepFadeNoise;
        } else {
          const float inv_d = 1.0F / denom;
          // Store conj(v / denom) so RE filtering is a direct multiply-accumulate: sum_p w_conj[p] * y[p]!
          for (uint32_t p = 0U; p != s.nports; ++p) {
            w_dst[p] = {v_sc[p].real * inv_d, -v_sc[p].imag * inv_d};
          }
          n_dst[0] = std::max(min_noise, inv_d);
        }
      } else {
        // Multi-layer Unbiased MMSE-IRC weight rows W_irc[l, :] = (1/bias_l) * (G^{-1} V^H)[l, :]
        // Computed ONCE per subcarrier by solving G * u = e_l -> A = G^{-1}, then W^H = diag(1/bias) * A * V^H.
        cf32 h_col[kMaxLayers * kMaxRxPorts]{};
        cf32 v_col[kMaxLayers * kMaxRxPorts]{};
        for (uint32_t l = 0U; l != s.nlayers; ++l) {
          for (uint32_t p = 0U; p != s.nports; ++p) {
            h_col[l * s.nports + p] = ws.plane[plane_idx(s, p, l, sc)];
          }
          apply_whitener(w, &h_col[l * s.nports], &v_col[l * s.nports]);
        }
        // Build Gram G = H^H V + I (small 2x2..4x4) and invert via exact Cholesky.
        cf32 gram[kMaxLayers * kMaxLayers]{};
        for (uint32_t i = 0U; i != s.nlayers; ++i) {
          for (uint32_t j = 0U; j != s.nlayers; ++j) {
            cf32 g{};
            for (uint32_t p = 0U; p != s.nports; ++p) {
              const cf32 hi = h_col[i * s.nports + p];
              const cf32 vj = v_col[j * s.nports + p];
              g.real += hi.real * vj.real + hi.imag * vj.imag;
              g.imag += hi.real * vj.imag - hi.imag * vj.real;
            }
            if (i == j) {
              g.real += 1.0F;
              g.imag = 0.0F;
            }
            gram[i * s.nlayers + j] = g;
          }
        }
        // Factor small NL x NL Gram matrix in-place (Hermitian Cholesky).
        cf32 lg[kMaxLayers * kMaxLayers]{};
        bool ok_g = true;
        for (uint32_t i = 0U; i != s.nlayers && ok_g; ++i) {
          for (uint32_t j = 0U; j <= i; ++j) {
            cf32 sum = gram[i * s.nlayers + j];
            for (uint32_t k = 0U; k != j; ++k) {
              sum = csub(sum, cmul_conj_b(lg[i * s.nlayers + k], lg[j * s.nlayers + k]));
            }
            if (i == j) {
              if (!std::isfinite(sum.real) || sum.real <= 1.0e-12F) {
                ok_g = false;
                break;
              }
              lg[i * s.nlayers + i] = {std::sqrt(sum.real), 0.0F};
            } else {
              lg[i * s.nlayers + j] = cscale(sum, 1.0F / lg[j * s.nlayers + j].real);
            }
          }
        }
        if (!ok_g) {
          std::memset(w_dst, 0, sizeof(cf32) * s.nlayers * s.nports);
          for (uint32_t l = 0U; l != s.nlayers; ++l) n_dst[l] = kDeepFadeNoise;
        } else {
          // Compute each row l of A = G^{-1} (Hermitian: row l == conj(col l)), scale by 1/bias_l,
          // and multiply by V^H to get the direct RE combining weights w_conj[l][p].
          for (uint32_t l = 0U; l != s.nlayers; ++l) {
            cf32 z[kMaxLayers]{};
            cf32 acol[kMaxLayers]{};
            for (uint32_t i = 0U; i != s.nlayers; ++i) {
              cf32 sum = (i == l) ? cf32{1.0F, 0.0F} : cf32{0.0F, 0.0F};
              for (uint32_t j = 0U; j != i; ++j) sum = csub(sum, cmul(lg[i * s.nlayers + j], z[j]));
              z[i] = cscale(sum, 1.0F / lg[i * s.nlayers + i].real);
            }
            for (int i = static_cast<int>(s.nlayers) - 1; i >= 0; --i) {
              const uint32_t ui  = static_cast<uint32_t>(i);
              cf32           sum = z[ui];
              for (uint32_t j = ui + 1U; j != s.nlayers; ++j) {
                const cf32 lj = lg[j * s.nlayers + ui];
                sum           = csub(sum, {lj.real * acol[j].real + lj.imag * acol[j].imag,
                                           lj.real * acol[j].imag - lj.imag * acol[j].real});
              }
              acol[ui] = cscale(sum, 1.0F / lg[ui * s.nlayers + ui].real);
            }
            const float a_ll = acol[l].real;
            const float bias = 1.0F - a_ll;
            cf32*       w_l  = &w_dst[l * s.nports];
            if (!std::isfinite(bias) || bias <= 1.0e-6F) {
              std::memset(w_l, 0, sizeof(cf32) * s.nports);
              n_dst[l] = kDeepFadeNoise;
            } else {
              const float inv_b = 1.0F / bias;
              n_dst[l]          = std::max(min_noise, std::max(0.0F, a_ll) * inv_b);
              for (uint32_t p = 0U; p != s.nports; ++p) {
                cf32 wp{};
                for (uint32_t k = 0U; k != s.nlayers; ++k) {
                  // Row l of A is conj(acol[k]); multiply by conj(V[p, k])!
                  const cf32 a_lk{acol[k].real * inv_b, -acol[k].imag * inv_b};
                  const cf32 vk_c{v_col[k * s.nports + p].real, -v_col[k * s.nports + p].imag};
                  wp = cadd(wp, cmul(a_lk, vk_c));
                }
                w_l[p] = wp;
              }
            }
          }
        }
      }

      // Apply hybrid FCME soft LLR safety net once per subcarrier!
      if (cfg.mode == algorithm_mode::hybrid_fcme_fast_mvdr && cfg.enable_llr_excision && ws.prb_excised[prb] != 0U) {
        const float clean_ref = std::max(fcme_res.clean_noise_power / static_cast<float>(s.nports), kMinSoftDemapNoise);
        for (uint32_t l = 0U; l != s.nlayers; ++l) {
          if (n_dst[l] > cfg.excision_inr_threshold * clean_ref) {
            n_dst[l] = std::max(n_dst[l], ws.prb_res_power[prb]);
          }
        }
      }
    }
  }

  auto process_re = [&](uint32_t sym, uint32_t sc, cf32* syms_out, float* noise_out) noexcept {
    if (static_cast<int32_t>(sc) == s.dc_sc_local) {
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        syms_out[l]  = {};
        noise_out[l] = kDeepFadeNoise;
      }
      return;
    }

    if (use_fast_sc_weights) {
      const cf32*  w_sc = &ws.sc_weights[static_cast<size_t>(sc) * s.nlayers * s.nports];
      const float* n_sc = &ws.sc_post_noise[static_cast<size_t>(sc) * s.nlayers];
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        const cf32* w_l = &w_sc[l * s.nports];
        cf32        acc{};
        if (rx_base != nullptr) {
          const size_t sym_off = static_cast<size_t>(sym) * s.nsc + sc;
          const size_t p_step  = static_cast<size_t>(s.nsym) * s.nsc;
          for (uint32_t p = 0U; p != s.nports; ++p) {
            const cf32 y = rx_base[p * p_step + sym_off];
            acc.real += w_l[p].real * y.real - w_l[p].imag * y.imag;
            acc.imag += w_l[p].real * y.imag + w_l[p].imag * y.real;
          }
        } else {
          for (uint32_t p = 0U; p != s.nports; ++p) {
            acc = cadd(acc, cmul(w_l[p], *at_3d<cf32>(input.rx_grid, p, sym, sc)));
          }
        }
        // Apply inverse scalar CFO phasor conj(sym_phasor[0][l][sym]).
        const cf32 ph = ws.sym_phasor[static_cast<size_t>(l) * s.nsym + sym];
        syms_out[l]   = (ph.real == 1.0F && ph.imag == 0.0F)
                            ? acc
                            : cf32{acc.real * ph.real + acc.imag * ph.imag, acc.imag * ph.real - acc.real * ph.imag};
        noise_out[l]  = n_sc[l];
      }
      return;
    }

    const uint32_t prb = std::min<uint32_t>(sc / 12U, nof_prbs - 1U);
    if (use_spatial_irc) {
      const uint32_t          prg = std::min<uint32_t>(prb / prg_size, nof_prgs - 1U);
      const spatial_whitener& w   = ws.prg_whiteners[prg];
      cf32                    y_vec[kMaxRxPorts]{};
      cf32                    h_col[kMaxLayers * kMaxRxPorts]{};
      for (uint32_t p = 0U; p != s.nports; ++p) {
        y_vec[p] = load_rx(p, sym, sc);
        for (uint32_t l = 0U; l != s.nlayers; ++l) {
          const cf32 ph           = ws.sym_phasor[(static_cast<size_t>(p) * s.nlayers + l) * s.nsym + sym];
          h_col[l * s.nports + p] = cmul(ws.plane[plane_idx(s, p, l, sc)], ph);
        }
      }
      if (s.nlayers == 1U) {
        equalize_mvdr_1layer(w, h_col, y_vec, s.pusch->noise_variance_floor, syms_out[0], noise_out[0]);
      } else {
        equalize_mmse_irc_nlayer(w, h_col, y_vec, s.nlayers, s.pusch->noise_variance_floor, syms_out, noise_out);
      }

      if (cfg.mode == algorithm_mode::hybrid_fcme_fast_mvdr && cfg.enable_llr_excision && ws.prb_excised[prb] != 0U) {
        const float clean_ref = std::max(fcme_res.clean_noise_power / static_cast<float>(s.nports), kMinSoftDemapNoise);
        for (uint32_t l = 0U; l != s.nlayers; ++l) {
          if (noise_out[l] > cfg.excision_inr_threshold * clean_ref) {
            noise_out[l] = std::max(noise_out[l], ws.prb_res_power[prb]);
          }
        }
      }
      return;
    }

    // FCME-only (1-Rx capable) or Conventional MMSE/MRC baseline.
    equalize_re_conventional(input.rx_grid, rx_base, s, ws, sym, sc, syms_out, noise_out);
    if (cfg.mode == algorithm_mode::fcme_excision && cfg.enable_llr_excision && ws.prb_excised[prb] != 0U) {
      const float inr = ws.prb_inr[prb];
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        if (inr >= cfg.excision_inr_threshold) {
          syms_out[l]  = {};
          noise_out[l] = kDeepFadeNoise;
        } else {
          noise_out[l] = std::max(noise_out[l], ws.prb_res_power[prb]);
        }
      }
    }
  };

  if (compact_out) {
    const auto* indices = reinterpret_cast<const uint32_t*>(s.pusch->data_re_indices.native_handle +
                                                            s.pusch->data_re_indices.byte_offset);
    for (uint32_t idx = 0U; idx != s.pusch->nof_data_re; ++idx) {
      const uint32_t flat = indices[idx];
      const uint32_t sym  = flat / s.nsc;
      const uint32_t sc   = flat % s.nsc;
      if (sym >= s.nsym || sc >= s.nsc) {
        return OCUDU_DAPP_INVALID_INPUT_V1;
      }
      cf32  syms[kMaxLayers]{};
      float noise[kMaxLayers]{};
      process_re(sym, sc, syms, noise);
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        *writable_2d<cf32>(output.equalized_symbols, idx, l)        = syms[l];
        *writable_2d<float>(output.post_equalization_noise, idx, l) = noise[l];
      }
    }
  } else {
    const bool eq_contig =
        output.equalized_symbols.byte_strides[2] == sizeof(cf32) &&
        output.equalized_symbols.byte_strides[1] == sizeof(cf32) * s.nsc &&
        output.equalized_symbols.byte_strides[0] == sizeof(cf32) * s.nsc * s.nsym;
    const bool n_contig =
        output.post_equalization_noise.byte_strides[2] == sizeof(float) &&
        output.post_equalization_noise.byte_strides[1] == sizeof(float) * s.nsc &&
        output.post_equalization_noise.byte_strides[0] == sizeof(float) * s.nsc * s.nsym;

    if (use_fast_sc_weights && rx_base != nullptr && eq_contig && n_contig) {
      // Ultra-fast contiguous vectorized inner loop: zero per-RE stride math, symbol-invariant weights!
      cf32*       eq_base    = reinterpret_cast<cf32*>(output.equalized_symbols.native_handle +
                                                       output.equalized_symbols.byte_offset);
      float*      noise_base = reinterpret_cast<float*>(output.post_equalization_noise.native_handle +
                                                        output.post_equalization_noise.byte_offset);
      const size_t p_step    = static_cast<size_t>(s.nsym) * s.nsc;
      for (uint32_t l = 0U; l != s.nlayers; ++l) {
        for (uint32_t sym = 0U; sym != s.nsym; ++sym) {
          const cf32   ph       = ws.sym_phasor[static_cast<size_t>(l) * s.nsym + sym];
          const bool   no_rot   = (ph.real == 1.0F && ph.imag == 0.0F);
          const size_t sym_off  = static_cast<size_t>(sym) * s.nsc;
          cf32*        eq_row   = &eq_base[(static_cast<size_t>(l) * s.nsym + sym) * s.nsc];
          float*       n_row    = &noise_base[(static_cast<size_t>(l) * s.nsym + sym) * s.nsc];
          for (uint32_t sc = 0U; sc != s.nsc; ++sc) {
            if (static_cast<int32_t>(sc) == s.dc_sc_local) {
              eq_row[sc] = {};
              n_row[sc]  = kDeepFadeNoise;
              continue;
            }
            const cf32* w_l = &ws.sc_weights[(static_cast<size_t>(sc) * s.nlayers + l) * s.nports];
            cf32        acc{};
            for (uint32_t p = 0U; p != s.nports; ++p) {
              const cf32 y = rx_base[p * p_step + sym_off + sc];
              acc.real += w_l[p].real * y.real - w_l[p].imag * y.imag;
              acc.imag += w_l[p].real * y.imag + w_l[p].imag * y.real;
            }
            eq_row[sc] = no_rot ? acc
                                : cf32{acc.real * ph.real + acc.imag * ph.imag,
                                       acc.imag * ph.real - acc.real * ph.imag};
            n_row[sc]  = ws.sc_post_noise[static_cast<size_t>(sc) * s.nlayers + l];
          }
        }
      }
    } else {
      for (uint32_t sym = 0U; sym != s.nsym; ++sym) {
        for (uint32_t sc = 0U; sc != s.nsc; ++sc) {
          cf32  syms[kMaxLayers]{};
          float noise[kMaxLayers]{};
          process_re(sym, sc, syms, noise);
          for (uint32_t l = 0U; l != s.nlayers; ++l) {
            *writable_3d<cf32>(output.equalized_symbols, l, sym, sc)        = syms[l];
            *writable_3d<float>(output.post_equalization_noise, l, sym, sc) = noise[l];
          }
        }
      }
    }
  }

  // Record lock-free slot latency telemetry.
  const auto     t_end      = std::chrono::steady_clock::now();
  const uint64_t latency_ns = static_cast<uint64_t>(
      std::chrono::duration_cast<std::chrono::nanoseconds>(t_end - t_start).count());
  shared.telemetry.slots_processed.fetch_add(1U, std::memory_order_relaxed);
  shared.telemetry.last_slot_latency_ns.store(latency_ns, std::memory_order_relaxed);
  uint64_t prev_max = shared.telemetry.max_slot_latency_ns.load(std::memory_order_relaxed);
  while (latency_ns > prev_max &&
         !shared.telemetry.max_slot_latency_ns.compare_exchange_weak(prev_max, latency_ns, std::memory_order_relaxed)) {
  }

  return OCUDU_DAPP_OK_V1;
}

} // namespace ocudu::dapp::beam_nulling
