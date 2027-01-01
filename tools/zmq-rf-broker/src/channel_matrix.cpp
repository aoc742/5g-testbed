// SPDX-License-Identifier: BSD-3-Clause
// Multi-Node ZMQ Virtual RF Channel Matrix & Sample Mixer (REQ-IAB-SIM-001)

#include "channel_matrix.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <optional>
#include <sstream>

namespace iab::rf_broker {

namespace {

constexpr double SILENCE_ATTEN_DB       = 120.0;
constexpr double AWGN_DISABLE_THRESH_DB = -160.0;
constexpr double DEFAULT_BANDWIDTH_HZ   = 20e6;
constexpr double DEFAULT_SAMPLE_RATE_HZ = 23.04e6;
constexpr double kPi                    = 3.14159265358979323846;
constexpr double kTwoPi                 = 2.0 * kPi;
constexpr size_t kPhasorChunkSize       = 64;

size_t next_pow2(size_t n) noexcept
{
  size_t p = 16;
  while (p < n) {
    p <<= 1;
  }
  return p;
}

double wrap_pi(double rad) noexcept
{
  const double wrapped = std::remainder(rad, kTwoPi);
  return (wrapped == 0.0) ? 0.0 : wrapped;
}

double clamp_init_delay(double delay_samples, size_t max_delay) noexcept
{
  const double max_allowed = (max_delay >= 4) ? static_cast<double>(max_delay - 4) : 0.0;
  return std::clamp(delay_samples, 0.0, max_allowed);
}

std::optional<std::string> normalize_fading_profile(const std::string& raw)
{
  std::string upper;
  upper.reserve(raw.size());
  for (unsigned char ch : raw) {
    if (ch == '-') {
      upper.push_back('_');
    } else {
      upper.push_back(static_cast<char>(std::toupper(ch)));
    }
  }
  if (upper.empty() || upper == "NONE") {
    return std::string("none");
  }
  if (upper == "TDL_A" || upper == "TDL_B" || upper == "TDL_C" || upper == "TDL_D") {
    return upper;
  }
  return std::nullopt;
}

struct tdl_tap_def {
  double norm_delay;
  double power_db;
};

// Compact 8-tap dominant profiles derived from 3GPP TR 38.901 Tables 7.7.2-1..4.
// Tap powers are normalized to exact unit total power sum(|h_l|^2) == 1.0, and
// normalized delays are scaled to preserve unit RMS delay spread (1.0 * ds_ns).
constexpr std::array<tdl_tap_def, 8> kTdlATaps = {{
    {0.0000, -13.4},
    {0.3819, 0.0},
    {0.4025, -2.2},
    {0.5868, -4.0},
    {1.0811, -8.2},
    {1.5350, -10.0},
    {2.0887, -12.8},
    {3.6000, -16.9},
}};

constexpr std::array<tdl_tap_def, 8> kTdlBTaps = {{
    {0.0000, 0.0},
    {0.1072, -2.2},
    {0.2986, -1.2},
    {0.5055, -5.2},
    {1.1021, -4.8},
    {1.7842, -1.9},
    {3.0219, -9.8},
    {4.2790, -9.2},
}};

constexpr std::array<tdl_tap_def, 8> kTdlCTaps = {{
    {0.0000, -4.4},
    {0.2099, -1.2},
    {0.6366, 0.0},
    {1.0427, -7.4},
    {1.3949, -10.7},
    {1.9469, -4.9},
    {2.4609, -8.6},
    {4.4694, -16.9},
}};

// TDL-D (TR 38.901 Table 7.7.2-4): Tap 0 has a specular LOS component (-0.2 dB)
// plus a Rayleigh scattered component (-13.5 dB) yielding exact Rician K = 13.3 dB,
// followed by 7 dominant NLOS Rayleigh taps.
constexpr double                     kTdlDLosPowerDb    = -0.2;
constexpr double                     kTdlDNlos0PowerDb  = -13.5;
constexpr std::array<tdl_tap_def, 7> kTdlDNlosExtraTaps = {{
    {0.0350, -18.8},
    {0.6120, -21.0},
    {1.4050, -17.9},
    {1.8040, -20.1},
    {2.5960, -21.9},
    {7.9370, -23.6},
    {9.4240, -24.8},
}};

std::string format_json_number(double val)
{
  if (val == 0.0) {
    val = 0.0;
  }
  std::ostringstream os;
  os << std::setprecision(15) << val;
  return os.str();
}

std::optional<std::string> extract_json_string(const std::string& json, const std::string& key)
{
  const std::string needle = "\"" + key + "\"";
  auto              pos    = json.find(needle);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  pos = json.find(':', pos + needle.size());
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  pos = json.find('"', pos + 1);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  auto end = json.find('"', pos + 1);
  if (end == std::string::npos) {
    return std::nullopt;
  }
  return json.substr(pos + 1, end - pos - 1);
}

std::optional<double> extract_json_number(const std::string& json, const std::string& key)
{
  const std::string needle = "\"" + key + "\"";
  auto              pos    = json.find(needle);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  pos = json.find(':', pos + needle.size());
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  ++pos;
  while (pos < json.size() && (json[pos] == ' ' || json[pos] == '\t')) {
    ++pos;
  }
  if (pos >= json.size()) {
    return std::nullopt;
  }
  char*  endptr = nullptr;
  double val    = std::strtod(json.c_str() + pos, &endptr);
  if (endptr == json.c_str() + pos) {
    return std::nullopt;
  }
  return val;
}

std::optional<bool> extract_json_bool(const std::string& json, const std::string& key)
{
  const std::string needle = "\"" + key + "\"";
  auto              pos    = json.find(needle);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  pos = json.find(':', pos + needle.size());
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  ++pos;
  while (pos < json.size() && (json[pos] == ' ' || json[pos] == '\t')) {
    ++pos;
  }
  if (json.compare(pos, 4, "true") == 0) {
    return true;
  }
  if (json.compare(pos, 5, "false") == 0) {
    return false;
  }
  return std::nullopt;
}

std::optional<std::vector<std::string>> extract_json_string_array(const std::string& json, const std::string& key)
{
  const std::string needle = "\"" + key + "\"";
  auto              pos    = json.find(needle);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  pos = json.find(':', pos + needle.size());
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  pos = json.find('[', pos + 1);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  auto end = json.find(']', pos + 1);
  if (end == std::string::npos) {
    return std::nullopt;
  }
  std::vector<std::string> out;
  size_t                   cur = pos + 1;
  while (cur < end) {
    auto q1 = json.find('"', cur);
    if (q1 == std::string::npos || q1 >= end) {
      break;
    }
    auto q2 = json.find('"', q1 + 1);
    if (q2 == std::string::npos || q2 >= end) {
      return std::nullopt;
    }
    out.push_back(json.substr(q1 + 1, q2 - q1 - 1));
    cur = q2 + 1;
  }
  return out;
}

std::vector<std::string> split_csv_names(const std::string& csv)
{
  std::vector<std::string> out;
  std::istringstream       iss(csv);
  std::string              item;
  while (std::getline(iss, item, ',')) {
    const auto first = item.find_first_not_of(" \t");
    if (first == std::string::npos) {
      continue;
    }
    const auto last = item.find_last_not_of(" \t");
    out.push_back(item.substr(first, last - first + 1));
  }
  return out;
}

} // namespace

float link_params::linear_gain() const noexcept
{
  if (muted || atten_db >= SILENCE_ATTEN_DB) {
    return 0.0f;
  }
  return static_cast<float>(std::pow(10.0, -atten_db / 20.0));
}

delay_line::delay_line(size_t max_delay_samples) :
  max_delay_(max_delay_samples),
  capacity_(next_pow2(std::max<size_t>(max_delay_samples * 2 + 16, 32768))),
  mask_(capacity_ - 1),
  ring_(capacity_, cf_t{0.0f, 0.0f})
{
}

void delay_line::push(const cf_t* samples, size_t count)
{
  if (count == 0) {
    return;
  }
  if (count + max_delay_ + 8 > capacity_) {
    // Grow to a larger power-of-2 capacity while preserving chronological history.
    const size_t      new_cap = next_pow2(count * 2 + max_delay_ + 16);
    std::vector<cf_t> new_ring(new_cap, cf_t{0.0f, 0.0f});
    const size_t      keep = std::min(capacity_, new_cap);
    for (size_t i = 0; i < keep; ++i) {
      const size_t old_idx = (write_pos_ + capacity_ - keep + i) & mask_;
      new_ring[i]          = ring_[old_idx];
    }
    ring_.swap(new_ring);
    capacity_  = new_cap;
    mask_      = capacity_ - 1;
    write_pos_ = keep & mask_;
  }
  if (samples != nullptr) {
    for (size_t i = 0; i < count; ++i) {
      ring_[write_pos_] = samples[i];
      write_pos_        = (write_pos_ + 1) & mask_;
    }
  } else {
    for (size_t i = 0; i < count; ++i) {
      ring_[write_pos_] = cf_t{0.0f, 0.0f};
      write_pos_        = (write_pos_ + 1) & mask_;
    }
  }
}

void delay_line::accumulate_delayed(cf_t* dst, size_t count, uint32_t delay_samples, float gain) const
{
  if (count == 0 || gain == 0.0f) {
    return;
  }
  const size_t clamped_delay = std::min<size_t>(delay_samples, max_delay_);
  const size_t total_back    = count + clamped_delay;
  if (total_back > capacity_) {
    return;
  }
  size_t read_pos = (write_pos_ - total_back) & mask_;
  for (size_t i = 0; i < count; ++i) {
    dst[i] += ring_[read_pos] * gain;
    read_pos = (read_pos + 1) & mask_;
  }
}

cf_t delay_line::read_frac_at(size_t base_pos, double delay_samples) const noexcept
{
  const double max_d = (max_delay_ >= 2) ? static_cast<double>(max_delay_ - 2) : 0.0;
  const double d     = std::clamp(delay_samples, 0.0, max_d);
  const size_t k     = static_cast<size_t>(std::floor(d));
  const double u     = d - static_cast<double>(k);

  if (u <= 1e-12) {
    return ring_[(base_pos - k) & mask_];
  }

  if (k >= 1 && (k + 2) <= max_delay_) {
    // 4-tap Cubic Hermite (Catmull-Rom) interpolator over delays [k-1, k, k+1, k+2].
    const cf_t y_m1 = ring_[(base_pos - (k - 1)) & mask_];
    const cf_t y_0  = ring_[(base_pos - k) & mask_];
    const cf_t y_p1 = ring_[(base_pos - (k + 1)) & mask_];
    const cf_t y_p2 = ring_[(base_pos - (k + 2)) & mask_];

    const float uf = static_cast<float>(u);
    const float u2 = uf * uf;
    const float u3 = u2 * uf;

    const float w_m1 = -0.5f * uf + u2 - 0.5f * u3;
    const float w_0  = 1.0f - 2.5f * u2 + 1.5f * u3;
    const float w_p1 = 0.5f * uf + 2.0f * u2 - 1.5f * u3;
    const float w_p2 = -0.5f * u2 + 0.5f * u3;

    return cf_t{
        w_m1 * y_m1.real() + w_0 * y_0.real() + w_p1 * y_p1.real() + w_p2 * y_p2.real(),
        w_m1 * y_m1.imag() + w_0 * y_0.imag() + w_p1 * y_p1.imag() + w_p2 * y_p2.imag(),
    };
  }

  // Causal 2-tap linear fallback when delay is in (0, 1) so we never read future samples.
  const cf_t  y_0  = ring_[(base_pos - k) & mask_];
  const cf_t  y_p1 = ring_[(base_pos - (k + 1)) & mask_];
  const float uf   = static_cast<float>(u);
  const float om   = 1.0f - uf;
  return cf_t{om * y_0.real() + uf * y_p1.real(), om * y_0.imag() + uf * y_p1.imag()};
}

cf_t delay_line::sample_delayed_int(size_t sample_idx, size_t count, uint32_t delay_samples) const noexcept
{
  const size_t clamped_delay = std::min<size_t>(delay_samples, max_delay_);
  const size_t pos           = (write_pos_ - count + sample_idx - clamped_delay) & mask_;
  return ring_[pos];
}

cf_t delay_line::sample_delayed_frac(size_t sample_idx, size_t count, double delay_samples) const noexcept
{
  const size_t base_pos = (write_pos_ - count + sample_idx) & mask_;
  return read_frac_at(base_pos, delay_samples);
}

void delay_line::accumulate_delayed_frac(cf_t*  dst,
                                         size_t count,
                                         double start_delay_samples,
                                         double delay_step_per_sample,
                                         float  gain) const
{
  if (count == 0 || gain == 0.0f) {
    return;
  }
  if (count + max_delay_ + 2 > capacity_) {
    return;
  }
  const double max_d = (max_delay_ >= 2) ? static_cast<double>(max_delay_ - 2) : 0.0;
  const double min_d =
      (delay_step_per_sample != 0.0 && start_delay_samples >= 2.0) ? std::min(2.0, max_d) : 0.0;
  const size_t block_start = (write_pos_ - count) & mask_;
  for (size_t i = 0; i < count; ++i) {
    const double d = std::clamp(start_delay_samples + static_cast<double>(i) * delay_step_per_sample, min_d, max_d);
    dst[i] += read_frac_at((block_start + i) & mask_, d) * gain;
  }
}

channel_matrix::channel_matrix(std::vector<std::string> node_names,
                               size_t                   max_delay_samples,
                               double                   sample_rate_hz) :
  node_names_(std::move(node_names)),
  max_delay_samples_(max_delay_samples),
  sample_rate_hz_((std::isfinite(sample_rate_hz) && sample_rate_hz > 0.0) ? sample_rate_hz : DEFAULT_SAMPLE_RATE_HZ),
  links_(node_names_.size() * node_names_.size()),
  impairments_(node_names_.size() * node_names_.size()),
  link_config_gen_(node_names_.size() * node_names_.size(), 0),
  link_reset_gen_(node_names_.size() * node_names_.size(), 0),
  link_runtime_(node_names_.size() * node_names_.size()),
  node_rf_(node_names_.size()),
  node_clocks_(node_names_.size()),
  audit_node_stats_(node_names_.size())
{
  delays_.reserve(node_names_.size());
  rx_rngs_.reserve(node_names_.size());
  for (size_t i = 0; i < node_names_.size(); ++i) {
    name_to_idx_[node_names_[i]] = static_cast<int>(i);
    delays_.emplace_back(max_delay_samples);
    rx_rngs_.emplace_back(static_cast<uint32_t>(0x5A4D5101u + i * 2654435761u));
  }
}

bool channel_matrix::set_sample_rate(double sample_rate_hz)
{
  if (!std::isfinite(sample_rate_hz) || sample_rate_hz <= 0.0) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  sample_rate_hz_ = sample_rate_hz;
  return true;
}

double channel_matrix::sample_rate_hz() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return sample_rate_hz_;
}

int channel_matrix::find_node(const std::string& name) const noexcept
{
  auto it = name_to_idx_.find(name);
  return (it == name_to_idx_.end()) ? -1 : it->second;
}

bool channel_matrix::set_link(const std::string& tx_name, const std::string& rx_name, const link_params& params)
{
  const int tx = find_node(tx_name);
  const int rx = find_node(rx_name);
  if (tx < 0 || rx < 0 || tx == rx) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  const size_t                idx = static_cast<size_t>(tx) * node_names_.size() + static_cast<size_t>(rx);
  links_[idx]                     = params;
  impairments_[idx].frac_delay_samples =
      clamp_init_delay(static_cast<double>(params.delay_samples), max_delay_samples_);
  ++link_config_gen_[idx];
  return true;
}

bool channel_matrix::set_bidir(const std::string& a_name, const std::string& b_name, const link_params& params)
{
  const int a = find_node(a_name);
  const int b = find_node(b_name);
  if (a < 0 || b < 0 || a == b) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  const size_t                n    = node_names_.size();
  const size_t                ab   = static_cast<size_t>(a) * n + static_cast<size_t>(b);
  const size_t                ba   = static_cast<size_t>(b) * n + static_cast<size_t>(a);
  const double                fdel = clamp_init_delay(static_cast<double>(params.delay_samples), max_delay_samples_);
  links_[ab]                       = params;
  links_[ba]                       = params;
  impairments_[ab].frac_delay_samples = fdel;
  impairments_[ba].frac_delay_samples = fdel;
  ++link_config_gen_[ab];
  ++link_config_gen_[ba];
  return true;
}

bool channel_matrix::cut_link(const std::string& a_name, const std::string& b_name)
{
  const int a = find_node(a_name);
  const int b = find_node(b_name);
  if (a < 0 || b < 0 || a == b) {
    return false;
  }
  const auto sys_now = std::chrono::system_clock::now();
  const auto mono_now = std::chrono::steady_clock::now();
  const int64_t epoch_ns =
      std::chrono::duration_cast<std::chrono::nanoseconds>(sys_now.time_since_epoch()).count();
  const int64_t mono_ns =
      std::chrono::duration_cast<std::chrono::nanoseconds>(mono_now.time_since_epoch()).count();

  cut_link_event ev;
  ev.a_name    = a_name;
  ev.b_name    = b_name;
  ev.cut_epoch_ns = epoch_ns;
  ev.cut_mono_ns  = mono_ns;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    const size_t                n  = node_names_.size();
    const size_t                ab = static_cast<size_t>(a) * n + static_cast<size_t>(b);
    const size_t                ba = static_cast<size_t>(b) * n + static_cast<size_t>(a);
    const link_params           lp{140.0, 0, true};
    links_[ab] = lp;
    links_[ba] = lp;
    ++link_config_gen_[ab];
    ++link_config_gen_[ba];
    ev.block_before_cut = mix_block_seq_;
    ev.effective_block  = mix_block_seq_ + 1;
    pending_cuts_.push_back(ev);
    last_cut_ = ev;
  }
  std::cout << "[zmq-rf-broker] cut_link a=" << a_name << " b=" << b_name
            << " ts_epoch_ns=" << epoch_ns << " ts_mono_ns=" << mono_ns
            << " effective_next_block=" << ev.effective_block << "\n"
            << std::flush;
  return true;
}

bool channel_matrix::set_node_freq(const std::string& node_name, double center_freq_hz, double bandwidth_hz)
{
  const int idx = find_node(node_name);
  if (idx < 0 || !std::isfinite(center_freq_hz) || center_freq_hz < 0.0 ||
      !std::isfinite(bandwidth_hz) || bandwidth_hz <= 0.0) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  node_rf_[static_cast<size_t>(idx)].center_freq_hz = center_freq_hz;
  node_rf_[static_cast<size_t>(idx)].bandwidth_hz   = bandwidth_hz;
  return true;
}

bool channel_matrix::set_node_noise(const std::string& node_name, double noise_dbfs)
{
  const int idx = find_node(node_name);
  if (idx < 0 || !std::isfinite(noise_dbfs)) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  node_rf_[static_cast<size_t>(idx)].noise_dbfs = noise_dbfs;
  return true;
}

bool channel_matrix::set_link_impairment(const std::string&     tx_name,
                                         const std::string&     rx_name,
                                         const link_impairment& imp,
                                         bool                   reset_state)
{
  const int tx = find_node(tx_name);
  const int rx = find_node(rx_name);
  if (tx < 0 || rx < 0 || tx == rx) {
    return false;
  }
  auto norm_prof = normalize_fading_profile(imp.fading_profile);
  if (!norm_prof.has_value()) {
    return false;
  }
  if (!std::isfinite(imp.cfo_hz) || !std::isfinite(imp.doppler_hz) || !std::isfinite(imp.doppler_accel_hz_s) ||
      !std::isfinite(imp.doppler_min_hz) || !std::isfinite(imp.doppler_max_hz) ||
      imp.doppler_min_hz > imp.doppler_max_hz || !std::isfinite(imp.clock_ppm) ||
      !std::isfinite(imp.frac_delay_samples) || imp.frac_delay_samples < 0.0 ||
      !std::isfinite(imp.fading_ds_ns) || imp.fading_ds_ns < 0.0 ||
      !std::isfinite(imp.fading_max_doppler_hz) || imp.fading_max_doppler_hz < 0.0) {
    return false;
  }

  link_impairment clean       = imp;
  clean.fading_profile        = *norm_prof;
  clean.doppler_hz            = std::clamp(clean.doppler_hz, clean.doppler_min_hz, clean.doppler_max_hz);
  clean.frac_delay_samples    = clamp_init_delay(clean.frac_delay_samples, max_delay_samples_);

  std::lock_guard<std::mutex> lock(mutex_);
  const size_t                idx = static_cast<size_t>(tx) * node_names_.size() + static_cast<size_t>(rx);
  impairments_[idx]               = std::move(clean);
  links_[idx].delay_samples       = static_cast<uint32_t>(std::floor(impairments_[idx].frac_delay_samples));
  ++link_config_gen_[idx];
  if (reset_state) {
    ++link_reset_gen_[idx];
  }
  return true;
}

bool channel_matrix::reset_link_impairment(const std::string& tx_name, const std::string& rx_name)
{
  const int tx = find_node(tx_name);
  const int rx = find_node(rx_name);
  if (tx < 0 || rx < 0 || tx == rx) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  const size_t                idx = static_cast<size_t>(tx) * node_names_.size() + static_cast<size_t>(rx);
  link_impairment             def;
  def.frac_delay_samples = clamp_init_delay(static_cast<double>(links_[idx].delay_samples), max_delay_samples_);
  impairments_[idx]      = std::move(def);
  ++link_config_gen_[idx];
  ++link_reset_gen_[idx];
  return true;
}

bool channel_matrix::set_node_clock(const std::string& node_name,
                                    double             cfo_ppm,
                                    double             carrier_freq_hz,
                                    double             sample_clock_ppm)
{
  node_clock_params clk;
  clk.cfo_ppm          = cfo_ppm;
  clk.carrier_freq_hz  = carrier_freq_hz;
  clk.lo_cfo_hz        = cfo_ppm * 1e-6 * carrier_freq_hz;
  clk.sample_clock_ppm = sample_clock_ppm;
  return set_node_clock(node_name, clk);
}

bool channel_matrix::set_node_clock(const std::string& node_name, const node_clock_params& clk)
{
  const int idx = find_node(node_name);
  if (idx < 0 || !std::isfinite(clk.cfo_ppm) || !std::isfinite(clk.carrier_freq_hz) ||
      clk.carrier_freq_hz < 0.0 || !std::isfinite(clk.lo_cfo_hz) || !std::isfinite(clk.sample_clock_ppm)) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  node_clocks_[static_cast<size_t>(idx)] = clk;
  return true;
}

link_params channel_matrix::get_link(size_t tx_idx, size_t rx_idx) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return links_.at(tx_idx * node_names_.size() + rx_idx);
}

link_impairment channel_matrix::get_link_impairment(size_t tx_idx, size_t rx_idx) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return impairments_.at(tx_idx * node_names_.size() + rx_idx);
}

node_rf_params channel_matrix::get_node_rf(size_t node_idx) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return node_rf_.at(node_idx);
}

node_clock_params channel_matrix::get_node_clock(size_t node_idx) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return node_clocks_.at(node_idx);
}

bool channel_matrix::is_link_active(size_t tx_idx, size_t rx_idx) const
{
  return get_link(tx_idx, rx_idx).linear_gain() > 0.0f;
}

void channel_matrix::configure_half_duplex_audit(bool enabled, double power_threshold, bool reset_stats)
{
  std::lock_guard<std::mutex> lock(mutex_);
  audit_enabled_ = enabled;
  if (power_threshold >= 0.0) {
    audit_power_threshold_ = power_threshold;
  }
  if (reset_stats) {
    audit_blocks_ = 0;
    std::fill(audit_node_stats_.begin(), audit_node_stats_.end(), half_duplex_node_stats{});
    for (auto& p : audit_pairs_) {
      p.collision_blocks = 0;
      p.a_tx_b_tx_blocks = 0;
      p.a_tx_b_rx_blocks = 0;
      p.a_rx_b_tx_blocks = 0;
      p.a_rx_b_rx_blocks = 0;
    }
    for (auto& g : audit_groups_) {
      g.collision_blocks       = 0;
      g.simultaneous_tx_blocks = 0;
      g.tx_rx_conflict_blocks  = 0;
    }
  }
}

bool channel_matrix::add_half_duplex_pair(const std::string& node_a, const std::string& node_b)
{
  const int a = find_node(node_a);
  const int b = find_node(node_b);
  if (a < 0 || b < 0 || a == b) {
    return false;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  for (const auto& p : audit_pairs_) {
    if ((p.node_a_idx == static_cast<size_t>(a) && p.node_b_idx == static_cast<size_t>(b)) ||
        (p.node_a_idx == static_cast<size_t>(b) && p.node_b_idx == static_cast<size_t>(a))) {
      return true;
    }
  }
  half_duplex_pair_audit pair;
  pair.node_a_idx = static_cast<size_t>(a);
  pair.node_b_idx = static_cast<size_t>(b);
  audit_pairs_.push_back(pair);
  return true;
}

bool channel_matrix::add_half_duplex_group(const std::vector<std::string>& nodes)
{
  if (nodes.size() < 2) {
    return false;
  }
  std::vector<size_t> indices;
  indices.reserve(nodes.size());
  for (const auto& name : nodes) {
    const int idx = find_node(name);
    if (idx < 0) {
      return false;
    }
    const size_t uidx = static_cast<size_t>(idx);
    if (std::find(indices.begin(), indices.end(), uidx) != indices.end()) {
      return false;
    }
    indices.push_back(uidx);
  }
  std::vector<size_t> sorted_indices = indices;
  std::sort(sorted_indices.begin(), sorted_indices.end());

  std::lock_guard<std::mutex> lock(mutex_);
  for (const auto& existing : audit_groups_) {
    std::vector<size_t> ex_sorted = existing.node_indices;
    std::sort(ex_sorted.begin(), ex_sorted.end());
    if (ex_sorted == sorted_indices) {
      return true;
    }
  }
  half_duplex_group_audit group;
  group.node_indices = std::move(indices);
  audit_groups_.push_back(std::move(group));
  return true;
}

void channel_matrix::reset_half_duplex_stats()
{
  std::lock_guard<std::mutex> lock(mutex_);
  audit_blocks_ = 0;
  std::fill(audit_node_stats_.begin(), audit_node_stats_.end(), half_duplex_node_stats{});
  for (auto& p : audit_pairs_) {
    p.collision_blocks = 0;
    p.a_tx_b_tx_blocks = 0;
    p.a_tx_b_rx_blocks = 0;
    p.a_rx_b_tx_blocks = 0;
    p.a_rx_b_rx_blocks = 0;
  }
  for (auto& g : audit_groups_) {
    g.collision_blocks       = 0;
    g.simultaneous_tx_blocks = 0;
    g.tx_rx_conflict_blocks  = 0;
  }
}

bool channel_matrix::half_duplex_audit_enabled() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return audit_enabled_;
}

uint64_t channel_matrix::mix_blocks() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return mix_block_seq_;
}

std::optional<cut_link_event> channel_matrix::last_cut_event() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return last_cut_;
}

void channel_matrix::prepare_fading_state(link_runtime_state&    state,
                                          const link_impairment& imp,
                                          double                 sample_rate_hz) const
{
  if (imp.fading_profile == "none" || imp.fading_profile.empty()) {
    state.taps.clear();
    state.cached_fading_profile = "none";
    state.cached_ds_ns          = -1.0;
    state.cached_sample_rate_hz = -1.0;
    state.fading_time_sec       = 0.0;
    return;
  }

  const bool need_rebuild =
      (state.cached_fading_profile != imp.fading_profile) || (state.cached_seed != imp.fading_seed) ||
      state.taps.empty();

  if (need_rebuild) {
    state.taps.clear();
    struct raw_tap {
      double norm_delay;
      double p_rayleigh;
      double p_los;
    };
    std::vector<raw_tap> raw;

    auto populate_nlos = [&](const std::array<tdl_tap_def, 8>& tbl) {
      raw.reserve(tbl.size());
      double sum_p = 0.0;
      for (const auto& t : tbl) {
        const double p = std::pow(10.0, t.power_db / 10.0);
        raw.push_back({t.norm_delay, p, 0.0});
        sum_p += p;
      }
      for (auto& r : raw) {
        r.p_rayleigh /= sum_p;
      }
    };

    if (imp.fading_profile == "TDL_A") {
      populate_nlos(kTdlATaps);
    } else if (imp.fading_profile == "TDL_B") {
      populate_nlos(kTdlBTaps);
    } else if (imp.fading_profile == "TDL_C") {
      populate_nlos(kTdlCTaps);
    } else if (imp.fading_profile == "TDL_D") {
      raw.reserve(1 + kTdlDNlosExtraTaps.size());
      const double p_los0  = std::pow(10.0, kTdlDLosPowerDb / 10.0);
      const double p_nlos0 = std::pow(10.0, kTdlDNlos0PowerDb / 10.0);
      raw.push_back({0.0, p_nlos0, p_los0});
      double sum_p = p_los0 + p_nlos0;
      for (const auto& t : kTdlDNlosExtraTaps) {
        const double p = std::pow(10.0, t.power_db / 10.0);
        raw.push_back({t.norm_delay, p, 0.0});
        sum_p += p;
      }
      for (auto& r : raw) {
        r.p_rayleigh /= sum_p;
        r.p_los /= sum_p;
      }
    }

    // Normalize delays so RMS delay spread equals exact 1.0 * fading_ds_ns.
    double mean_d = 0.0;
    for (const auto& r : raw) {
      mean_d += (r.p_rayleigh + r.p_los) * r.norm_delay;
    }
    double var_d = 0.0;
    for (const auto& r : raw) {
      const double diff = r.norm_delay - mean_d;
      var_d += (r.p_rayleigh + r.p_los) * diff * diff;
    }
    const double rms_ds = std::sqrt(std::max(var_d, 0.0));
    if (rms_ds > 1e-9) {
      for (auto& r : raw) {
        r.norm_delay /= rms_ds;
      }
    }

    state.taps.resize(raw.size());
    for (size_t l = 0; l < raw.size(); ++l) {
      auto&                                  tap = state.taps[l];
      std::mt19937                           rng(imp.fading_seed ^ static_cast<uint32_t>((l + 1) * 0x9E3779B9u));
      std::uniform_real_distribution<double> dist_pi(-kPi, kPi);
      std::uniform_real_distribution<double> dist_theta(-0.99 * kPi, 0.99 * kPi);

      tap.norm_delay   = raw[l].norm_delay;
      tap.rayleigh_amp = std::sqrt(raw[l].p_rayleigh / static_cast<double>(kJakesSinusoids));
      tap.los_amp      = std::sqrt(raw[l].p_los);
      tap.los_cos_aoa  = std::cos(kPi * 0.25); // 3GPP TR 38.901 LOS Doppler AoA (pi/4)
      tap.los_phase    = dist_pi(rng);

      // Modified Jakes (Zheng & Xiao, 2003) angles and independent initial phases.
      const double theta_l = dist_theta(rng);
      for (size_t m = 0; m < kJakesSinusoids; ++m) {
        const double alpha =
            (kTwoPi * static_cast<double>(m + 1) - kPi + theta_l) / (4.0 * static_cast<double>(kJakesSinusoids));
        tap.cos_alpha[m] = std::cos(alpha);
        tap.sin_alpha[m] = std::sin(alpha);
        tap.phi_i[m]     = dist_pi(rng);
        tap.phi_q[m]     = dist_pi(rng);
      }
    }

    state.cached_fading_profile = imp.fading_profile;
    state.cached_seed           = imp.fading_seed;
    state.cached_ds_ns          = -1.0;
    state.fading_time_sec       = 0.0;
  }

  if (state.cached_ds_ns != imp.fading_ds_ns || state.cached_sample_rate_hz != sample_rate_hz) {
    const double ds_samples = imp.fading_ds_ns * 1e-9 * sample_rate_hz;
    for (auto& tap : state.taps) {
      tap.delay_samples = tap.norm_delay * ds_samples;
    }
    state.cached_ds_ns          = imp.fading_ds_ns;
    state.cached_sample_rate_hz = sample_rate_hz;
  }
}

void channel_matrix::mix_block(const std::vector<const cf_t*>& tx_inputs,
                               std::vector<cf_t*>&             rx_outputs,
                               size_t                          count)
{
  const size_t n = node_names_.size();
  if (tx_inputs.size() != n || rx_outputs.size() != n || count == 0) {
    return;
  }

  // Snapshot link, impairment, RF, and clock parameters under lock so sample math runs lock-free.
  std::vector<link_params>       snapshot;
  std::vector<link_impairment>   imp_snapshot;
  std::vector<uint64_t>          cfg_gen_snapshot;
  std::vector<uint64_t>          rst_gen_snapshot;
  std::vector<node_rf_params>    rf_snapshot;
  std::vector<node_clock_params> clk_snapshot;
  std::vector<cut_link_event>    applied_cuts;
  double                         fs              = DEFAULT_SAMPLE_RATE_HZ;
  bool                           do_audit        = false;
  double                         power_threshold = 1e-10;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    ++mix_block_seq_;
    snapshot         = links_;
    imp_snapshot     = impairments_;
    cfg_gen_snapshot = link_config_gen_;
    rst_gen_snapshot = link_reset_gen_;
    rf_snapshot      = node_rf_;
    clk_snapshot     = node_clocks_;
    fs               = sample_rate_hz_;
    do_audit         = audit_enabled_;
    power_threshold  = audit_power_threshold_;
    if (!pending_cuts_.empty()) {
      const auto    sys_now  = std::chrono::system_clock::now();
      const auto    mono_now = std::chrono::steady_clock::now();
      const int64_t epoch_ns =
          std::chrono::duration_cast<std::chrono::nanoseconds>(sys_now.time_since_epoch()).count();
      const int64_t mono_ns =
          std::chrono::duration_cast<std::chrono::nanoseconds>(mono_now.time_since_epoch()).count();
      for (auto& ev : pending_cuts_) {
        ev.effective_block  = mix_block_seq_;
        ev.applied_epoch_ns = epoch_ns;
        ev.applied_mono_ns  = mono_ns;
        ev.applied          = true;
        last_cut_           = ev;
      }
      applied_cuts.swap(pending_cuts_);
    }
  }

  for (const auto& ev : applied_cuts) {
    const int64_t apply_us = (ev.applied_mono_ns - ev.cut_mono_ns) / 1000;
    std::cout << "[zmq-rf-broker] cut_link_applied a=" << ev.a_name << " b=" << ev.b_name
              << " block=" << ev.effective_block << " ts_epoch_ns=" << ev.applied_epoch_ns
              << " apply_latency_us=" << apply_us << "\n"
              << std::flush;
  }

  for (size_t tx = 0; tx < n; ++tx) {
    delays_[tx].push(tx_inputs[tx], count);
  }

  struct evolved_link_state {
    size_t   idx;
    uint64_t expected_gen;
    double   doppler_hz;
    double   frac_delay_samples;
  };
  std::vector<evolved_link_state> evolved_links;

  const double ts       = 1.0 / fs;
  const double dt_block = static_cast<double>(count) * ts;
  const double max_d    = (max_delay_samples_ >= 2) ? static_cast<double>(max_delay_samples_ - 2) : 0.0;

  auto eval_fading_tap = [](const fading_tap_state& tap, double max_doppler_hz, double t_sec) -> cf_t {
    const double w_d    = kTwoPi * max_doppler_hz;
    double       re_sum = 0.0;
    double       im_sum = 0.0;
    for (size_t m = 0; m < kJakesSinusoids; ++m) {
      re_sum += std::cos(w_d * tap.cos_alpha[m] * t_sec + tap.phi_i[m]);
      im_sum += std::cos(w_d * tap.sin_alpha[m] * t_sec + tap.phi_q[m]);
    }
    double re = tap.rayleigh_amp * re_sum;
    double im = tap.rayleigh_amp * im_sum;
    if (tap.los_amp > 0.0) {
      const double los_ang = w_d * tap.los_cos_aoa * t_sec + tap.los_phase;
      re += tap.los_amp * std::cos(los_ang);
      im += tap.los_amp * std::sin(los_ang);
    }
    return cf_t{static_cast<float>(re), static_cast<float>(im)};
  };

  for (size_t rx = 0; rx < n; ++rx) {
    if (rx_outputs[rx] == nullptr) {
      continue;
    }
    std::fill_n(rx_outputs[rx], count, cf_t{0.0f, 0.0f});
    const double             rx_freq = rf_snapshot[rx].center_freq_hz;
    const double             rx_bw   = rf_snapshot[rx].bandwidth_hz;
    const node_clock_params& rx_clk  = clk_snapshot[rx];

    for (size_t tx = 0; tx < n; ++tx) {
      if (tx == rx) {
        continue;
      }
      const size_t       idx  = tx * n + rx;
      const link_params& lp   = snapshot[idx];
      float              gain = lp.linear_gain();
      if (gain <= 0.0f) {
        continue;
      }
      const double tx_freq = rf_snapshot[tx].center_freq_hz;
      if (tx_freq > 0.0 && rx_freq > 0.0) {
        const double sep_hz  = std::abs(tx_freq - rx_freq);
        const double eff_bw  = std::min(rf_snapshot[tx].bandwidth_hz, rx_bw);
        const double overlap = (eff_bw > 0.0) ? std::max(0.0, 1.0 - sep_hz / eff_bw) : 1.0;
        gain *= static_cast<float>(overlap);
      }
      if (gain <= 0.0f) {
        continue;
      }

      const link_impairment&   imp    = imp_snapshot[idx];
      const node_clock_params& tx_clk = clk_snapshot[tx];
      link_runtime_state&      rt     = link_runtime_[idx];
      if (rt.last_reset_gen != rst_gen_snapshot[idx]) {
        rt.phase_rad             = 0.0;
        rt.fading_time_sec       = 0.0;
        rt.cached_fading_profile = "none";
        rt.taps.clear();
        rt.last_reset_gen = rst_gen_snapshot[idx];
      }

      // Coupled TCXO sign convention ("tx_plus_rx_minus"):
      //   eff_fo_hz     = link.cfo_hz + link.doppler_hz + (tx.lo_cfo_hz - rx.lo_cfo_hz)
      //   eff_clock_ppm = link.clock_ppm + (rx.sample_clock_ppm - tx.sample_clock_ppm)
      const double base_fo_hz    = imp.cfo_hz + (tx_clk.lo_cfo_hz - rx_clk.lo_cfo_hz);
      double       cur_doppler   = imp.doppler_hz;
      const double doppler_accel = imp.doppler_accel_hz_s;
      const double eff_fo_start  = base_fo_hz + cur_doppler;
      const double eff_clock_ppm = imp.clock_ppm + (rx_clk.sample_clock_ppm - tx_clk.sample_clock_ppm);
      const double delay_step    = eff_clock_ppm * 1e-6;
      const double start_delay   = imp.frac_delay_samples;

      const bool has_fading = (!imp.fading_profile.empty() && imp.fading_profile != "none");
      const bool has_fo     = (eff_fo_start != 0.0) || (doppler_accel != 0.0);
      const bool has_rot    = has_fo || (rt.phase_rad != 0.0);
      const bool has_frac   = (delay_step != 0.0) || (std::abs(start_delay - std::round(start_delay)) > 1e-12);

      // Fast Path 0: baseline integer-delay mixer (zero overhead when no impairments active).
      if (!has_fading && !has_rot && !has_frac) {
        delays_[tx].accumulate_delayed(rx_outputs[rx], count, static_cast<uint32_t>(std::round(start_delay)), gain);
        continue;
      }

      const double min_d = (delay_step != 0.0 && start_delay >= 2.0) ? std::min(2.0, max_d) : 0.0;

      // Fast Path 1: fractional delay / clock drift only (no fading, no frequency rotation).
      if (!has_fading && !has_rot && has_frac) {
        delays_[tx].accumulate_delayed_frac(rx_outputs[rx], count, start_delay, delay_step, gain);
        if (delay_step != 0.0) {
          const double end_delay = std::clamp(start_delay + static_cast<double>(count) * delay_step, min_d, max_d);
          evolved_links.push_back({idx, cfg_gen_snapshot[idx], cur_doppler, end_delay});
        }
        continue;
      }

      // General impaired path: CFO / Doppler / chirp + Catmull-Rom delay / drift + TDL fading.
      std::array<cf_t, 8> h_cur{};
      std::array<cf_t, 8> dh{};
      size_t              num_taps = 0;
      if (has_fading) {
        prepare_fading_state(rt, imp, fs);
        num_taps              = std::min(rt.taps.size(), h_cur.size());
        const double t0       = rt.fading_time_sec;
        const double t1       = t0 + dt_block;
        const float  inv_cnt  = 1.0f / static_cast<float>(count);
        for (size_t l = 0; l < num_taps; ++l) {
          h_cur[l]        = eval_fading_tap(rt.taps[l], imp.fading_max_doppler_hz, t0);
          const cf_t h1   = eval_fading_tap(rt.taps[l], imp.fading_max_doppler_hz, t1);
          dh[l]           = (h1 - h_cur[l]) * inv_cnt;
        }
        rt.fading_time_sec = t1;
      }

      const delay_line& dline     = delays_[tx];
      cf_t*             dst       = rx_outputs[rx];
      const uint32_t    int_delay = static_cast<uint32_t>(std::round(start_delay));
      double            phi       = rt.phase_rad;
      const double      d_min     = imp.doppler_min_hz;
      const double      d_max     = imp.doppler_max_hz;

      auto sample_channel = [&](size_t sample_idx) -> cf_t {
        if (!has_fading) {
          if (!has_frac) {
            return dline.sample_delayed_int(sample_idx, count, int_delay);
          }
          const double d = std::clamp(start_delay + static_cast<double>(sample_idx) * delay_step, min_d, max_d);
          return dline.sample_delayed_frac(sample_idx, count, d);
        }
        const double d_base = std::clamp(start_delay + static_cast<double>(sample_idx) * delay_step, min_d, max_d);
        cf_t         acc{0.0f, 0.0f};
        for (size_t l = 0; l < num_taps; ++l) {
          const cf_t tap_x = dline.sample_delayed_frac(sample_idx, count, d_base + rt.taps[l].delay_samples);
          acc += tap_x * h_cur[l];
          h_cur[l] += dh[l];
        }
        return acc;
      };

      for (size_t base = 0; base < count; base += kPhasorChunkSize) {
        const size_t chunk_len = std::min(kPhasorChunkSize, count - base);
        if (!has_rot) {
          for (size_t k = 0; k < chunk_len; ++k) {
            dst[base + k] += sample_channel(base + k) * gain;
          }
          continue;
        }

        const double dt_chunk   = static_cast<double>(chunk_len) * ts;
        const double raw_next_d = cur_doppler + doppler_accel * dt_chunk;
        const bool   already_clamped =
            (doppler_accel == 0.0) || (cur_doppler <= d_min && doppler_accel < 0.0) ||
            (cur_doppler >= d_max && doppler_accel > 0.0);
        const bool stays_unclamped =
            (cur_doppler >= d_min && cur_doppler <= d_max) && (raw_next_d >= d_min && raw_next_d <= d_max);

        if (already_clamped || stays_unclamped) {
          const double next_dop = already_clamped ? std::clamp(cur_doppler, d_min, d_max) : raw_next_d;
          const double avg_dop  = 0.5 * (cur_doppler + next_dop);
          const double dphi     = kTwoPi * (base_fo_hz + avg_dop) * ts;

          double       c  = std::cos(phi);
          double       s  = std::sin(phi);
          const double dc = std::cos(dphi);
          const double ds = std::sin(dphi);

          for (size_t k = 0; k < chunk_len; ++k) {
            const cf_t   x = sample_channel(base + k) * gain;
            const float  cf = static_cast<float>(c);
            const float  sf = static_cast<float>(s);
            dst[base + k] += cf_t{x.real() * cf - x.imag() * sf, x.real() * sf + x.imag() * cf};
            const double c_next = c * dc - s * ds;
            const double s_next = s * dc + c * ds;
            c                   = c_next;
            s                   = s_next;
          }

          phi         = wrap_pi(phi + static_cast<double>(chunk_len) * dphi);
          cur_doppler = next_dop;
        } else {
          // Exact per-sample integration for the single chunk crossing a Doppler clamp boundary.
          for (size_t k = 0; k < chunk_len; ++k) {
            const double next_dop_s = std::clamp(cur_doppler + doppler_accel * ts, d_min, d_max);
            const double mid_dop    = 0.5 * (cur_doppler + next_dop_s);
            const cf_t   x          = sample_channel(base + k) * gain;
            const float  cf         = static_cast<float>(std::cos(phi));
            const float  sf         = static_cast<float>(std::sin(phi));
            dst[base + k] += cf_t{x.real() * cf - x.imag() * sf, x.real() * sf + x.imag() * cf};
            phi         = wrap_pi(phi + kTwoPi * (base_fo_hz + mid_dop) * ts);
            cur_doppler = next_dop_s;
          }
        }
      }

      rt.phase_rad = wrap_pi(phi);
      if (doppler_accel != 0.0 || delay_step != 0.0) {
        const double end_delay = std::clamp(start_delay + static_cast<double>(count) * delay_step, min_d, max_d);
        evolved_links.push_back({idx, cfg_gen_snapshot[idx], cur_doppler, end_delay});
      }
    }

    const double noise_dbfs = rf_snapshot[rx].noise_dbfs;
    if (noise_dbfs > AWGN_DISABLE_THRESH_DB) {
      const double noise_rms = std::pow(10.0, noise_dbfs / 20.0);
      const float  sigma     = static_cast<float>(noise_rms / std::sqrt(2.0));
      if (sigma > 0.0f && std::isfinite(sigma)) {
        std::normal_distribution<float> dist(0.0f, sigma);
        auto&                           rng = rx_rngs_[rx];
        cf_t*                           dst = rx_outputs[rx];
        for (size_t s = 0; s < count; ++s) {
          dst[s] += cf_t{dist(rng), dist(rng)};
        }
      }
    }
  }

  if (!evolved_links.empty()) {
    std::lock_guard<std::mutex> lock(mutex_);
    for (const auto& ev : evolved_links) {
      if (link_config_gen_[ev.idx] == ev.expected_gen) {
        impairments_[ev.idx].doppler_hz         = ev.doppler_hz;
        impairments_[ev.idx].frac_delay_samples = ev.frac_delay_samples;
        links_[ev.idx].delay_samples            = static_cast<uint32_t>(std::floor(ev.frac_delay_samples));
      }
    }
  }

  if (do_audit) {
    auto block_active = [count, power_threshold](const cf_t* buf) -> bool {
      if (buf == nullptr) {
        return false;
      }
      const float thresh = static_cast<float>(power_threshold);
      for (size_t i = 0; i < count; ++i) {
        if (std::norm(buf[i]) > thresh) {
          return true;
        }
      }
      return false;
    };

    std::vector<bool> tx_active(n, false);
    std::vector<bool> rx_active(n, false);
    for (size_t i = 0; i < n; ++i) {
      tx_active[i] = block_active(tx_inputs[i]);
      rx_active[i] = block_active(rx_outputs[i]);
    }

    std::lock_guard<std::mutex> lock(mutex_);
    if (audit_enabled_) {
      ++audit_blocks_;
      for (size_t i = 0; i < n; ++i) {
        if (tx_active[i]) {
          ++audit_node_stats_[i].tx_active_blocks;
        }
        if (rx_active[i]) {
          ++audit_node_stats_[i].rx_active_blocks;
        }
        if (tx_active[i] && rx_active[i]) {
          ++audit_node_stats_[i].tx_rx_overlap_blocks;
        }
      }
      for (auto& pair : audit_pairs_) {
        const bool a_tx = tx_active[pair.node_a_idx];
        const bool a_rx = rx_active[pair.node_a_idx];
        const bool b_tx = tx_active[pair.node_b_idx];
        const bool b_rx = rx_active[pair.node_b_idx];
        if ((a_tx || a_rx) && (b_tx || b_rx)) {
          ++pair.collision_blocks;
          if (a_tx && b_tx) {
            ++pair.a_tx_b_tx_blocks;
          }
          if (a_tx && b_rx) {
            ++pair.a_tx_b_rx_blocks;
          }
          if (a_rx && b_tx) {
            ++pair.a_rx_b_tx_blocks;
          }
          if (a_rx && b_rx) {
            ++pair.a_rx_b_rx_blocks;
          }
        }
      }
      for (auto& group : audit_groups_) {
        size_t active_cnt = 0;
        size_t tx_cnt     = 0;
        for (size_t idx : group.node_indices) {
          const bool tx = tx_active[idx];
          const bool rx = rx_active[idx];
          if (tx || rx) {
            ++active_cnt;
          }
          if (tx) {
            ++tx_cnt;
          }
        }
        if (active_cnt >= 2) {
          ++group.collision_blocks;
          if (tx_cnt >= 2) {
            ++group.simultaneous_tx_blocks;
          }
          if (tx_cnt >= 1) {
            ++group.tx_rx_conflict_blocks;
          }
        }
      }
    }
  }
}

std::string channel_matrix::handle_json_command(const std::string&           cmd_line,
                                                const std::vector<bool>&     attached_flags,
                                                const std::vector<uint64_t>& rx_blocks,
                                                const std::vector<uint64_t>& tx_blocks)
{
  auto cmd = extract_json_string(cmd_line, "cmd");
  if (!cmd.has_value()) {
    return R"({"ok":false,"error":"missing cmd field"})";
  }

  if (*cmd == "set_link") {
    auto tx = extract_json_string(cmd_line, "tx");
    auto rx = extract_json_string(cmd_line, "rx");
    if (!tx || !rx) {
      return R"({"ok":false,"error":"set_link requires tx and rx"})";
    }
    link_params lp;
    lp.atten_db      = extract_json_number(cmd_line, "atten_db").value_or(0.0);
    lp.delay_samples = static_cast<uint32_t>(
        std::max(0.0, extract_json_number(cmd_line, "delay_samples").value_or(0.0)));
    lp.muted = extract_json_bool(cmd_line, "muted").value_or(false);
    if (!set_link(*tx, *rx, lp)) {
      return R"({"ok":false,"error":"unknown or identical node names"})";
    }
    return R"({"ok":true,"cmd":"set_link"})";
  }

  if (*cmd == "set_bidir") {
    auto a = extract_json_string(cmd_line, "a");
    auto b = extract_json_string(cmd_line, "b");
    if (!a || !b) {
      return R"({"ok":false,"error":"set_bidir requires a and b"})";
    }
    link_params lp;
    lp.atten_db      = extract_json_number(cmd_line, "atten_db").value_or(0.0);
    lp.delay_samples = static_cast<uint32_t>(
        std::max(0.0, extract_json_number(cmd_line, "delay_samples").value_or(0.0)));
    lp.muted = extract_json_bool(cmd_line, "muted").value_or(false);
    if (!set_bidir(*a, *b, lp)) {
      return R"({"ok":false,"error":"unknown or identical node names"})";
    }
    return R"({"ok":true,"cmd":"set_bidir"})";
  }

  if (*cmd == "set_freq") {
    auto node           = extract_json_string(cmd_line, "node");
    auto center_freq_hz = extract_json_number(cmd_line, "center_freq_hz");
    if (!node || !center_freq_hz) {
      return R"({"ok":false,"error":"set_freq requires node and center_freq_hz"})";
    }
    const double bandwidth_hz = extract_json_number(cmd_line, "bandwidth_hz").value_or(DEFAULT_BANDWIDTH_HZ);
    if (!set_node_freq(*node, *center_freq_hz, bandwidth_hz)) {
      return R"({"ok":false,"error":"unknown node or invalid frequency parameters"})";
    }
    std::ostringstream os;
    os << R"({"ok":true,"node":")" << *node << R"(","center_freq_hz":)" << format_json_number(*center_freq_hz)
       << R"(,"bandwidth_hz":)" << format_json_number(bandwidth_hz) << '}';
    return os.str();
  }

  if (*cmd == "set_noise") {
    auto node       = extract_json_string(cmd_line, "node");
    auto noise_dbfs = extract_json_number(cmd_line, "noise_dbfs");
    if (!node || !noise_dbfs) {
      return R"({"ok":false,"error":"set_noise requires node and noise_dbfs"})";
    }
    if (!set_node_noise(*node, *noise_dbfs)) {
      return R"({"ok":false,"error":"unknown node or invalid noise_dbfs"})";
    }
    std::ostringstream os;
    os << R"({"ok":true,"node":")" << *node << R"(","noise_dbfs":)" << format_json_number(*noise_dbfs) << '}';
    return os.str();
  }

  if (*cmd == "set_impairment") {
    auto tx = extract_json_string(cmd_line, "tx");
    auto rx = extract_json_string(cmd_line, "rx");
    if (!tx || !rx) {
      return R"({"ok":false,"error":"set_impairment requires tx and rx"})";
    }
    const int tx_idx = find_node(*tx);
    const int rx_idx = find_node(*rx);
    if (tx_idx < 0 || rx_idx < 0 || tx_idx == rx_idx) {
      return R"({"ok":false,"error":"unknown or identical node names"})";
    }

    auto       sr_opt            = extract_json_number(cmd_line, "sample_rate_hz");
    auto       cfo_opt           = extract_json_number(cmd_line, "cfo_hz");
    auto       dop_opt           = extract_json_number(cmd_line, "doppler_hz");
    auto       dop_acc_opt       = extract_json_number(cmd_line, "doppler_accel_hz_s");
    auto       dop_min_opt       = extract_json_number(cmd_line, "doppler_min_hz");
    auto       dop_max_opt       = extract_json_number(cmd_line, "doppler_max_hz");
    auto       clk_ppm_opt       = extract_json_number(cmd_line, "clock_ppm");
    auto       delay_opt         = extract_json_number(cmd_line, "delay_samples");
    if (!delay_opt.has_value()) {
      delay_opt = extract_json_number(cmd_line, "frac_delay_samples");
    }
    auto       fading_opt        = extract_json_string(cmd_line, "fading");
    auto       ds_ns_opt         = extract_json_number(cmd_line, "ds_ns");
    if (!ds_ns_opt.has_value()) {
      ds_ns_opt = extract_json_number(cmd_line, "fading_ds_ns");
    }
    auto       max_dop_opt       = extract_json_number(cmd_line, "max_doppler_hz");
    if (!max_dop_opt.has_value()) {
      max_dop_opt = extract_json_number(cmd_line, "fading_max_doppler_hz");
    }
    auto       seed_opt          = extract_json_number(cmd_line, "seed");
    if (!seed_opt.has_value()) {
      seed_opt = extract_json_number(cmd_line, "fading_seed");
    }
    const bool reset             = extract_json_bool(cmd_line, "reset").value_or(false);

    if (sr_opt.has_value() && (!std::isfinite(*sr_opt) || *sr_opt <= 0.0)) {
      return R"({"ok":false,"error":"invalid sample_rate_hz"})";
    }
    if (fading_opt.has_value() && !normalize_fading_profile(*fading_opt).has_value()) {
      return R"json({"ok":false,"error":"unknown fading profile (expected none, TDL_A, TDL_B, TDL_C, TDL_D)"})json";
    }
    if (delay_opt.has_value() && (!std::isfinite(*delay_opt) || *delay_opt < 0.0)) {
      return R"({"ok":false,"error":"invalid delay_samples"})";
    }
    if (ds_ns_opt.has_value() && (!std::isfinite(*ds_ns_opt) || *ds_ns_opt < 0.0)) {
      return R"({"ok":false,"error":"invalid ds_ns"})";
    }
    if (max_dop_opt.has_value() && (!std::isfinite(*max_dop_opt) || *max_dop_opt < 0.0)) {
      return R"({"ok":false,"error":"invalid max_doppler_hz"})";
    }
    if (seed_opt.has_value() && (!std::isfinite(*seed_opt) || *seed_opt < 0.0)) {
      return R"({"ok":false,"error":"invalid seed"})";
    }

    link_impairment updated;
    double          active_sr = DEFAULT_SAMPLE_RATE_HZ;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      const size_t                idx = static_cast<size_t>(tx_idx) * node_names_.size() + static_cast<size_t>(rx_idx);
      updated                         = reset ? link_impairment{} : impairments_[idx];
      if (reset) {
        updated.frac_delay_samples =
            clamp_init_delay(static_cast<double>(links_[idx].delay_samples), max_delay_samples_);
      }
      if (cfo_opt.has_value()) {
        updated.cfo_hz = *cfo_opt;
      }
      if (dop_opt.has_value()) {
        updated.doppler_hz = *dop_opt;
      }
      if (dop_acc_opt.has_value()) {
        updated.doppler_accel_hz_s = *dop_acc_opt;
      }
      if (dop_min_opt.has_value()) {
        updated.doppler_min_hz = *dop_min_opt;
      }
      if (dop_max_opt.has_value()) {
        updated.doppler_max_hz = *dop_max_opt;
      }
      if (clk_ppm_opt.has_value()) {
        updated.clock_ppm = *clk_ppm_opt;
      }
      if (delay_opt.has_value()) {
        updated.frac_delay_samples = clamp_init_delay(*delay_opt, max_delay_samples_);
      }
      if (fading_opt.has_value()) {
        updated.fading_profile = *normalize_fading_profile(*fading_opt);
      }
      if (ds_ns_opt.has_value()) {
        updated.fading_ds_ns = *ds_ns_opt;
      }
      if (max_dop_opt.has_value()) {
        updated.fading_max_doppler_hz = *max_dop_opt;
      }
      if (seed_opt.has_value()) {
        updated.fading_seed = static_cast<uint32_t>(*seed_opt);
      }

      if (!std::isfinite(updated.cfo_hz) || !std::isfinite(updated.doppler_hz) ||
          !std::isfinite(updated.doppler_accel_hz_s) || !std::isfinite(updated.doppler_min_hz) ||
          !std::isfinite(updated.doppler_max_hz) || updated.doppler_min_hz > updated.doppler_max_hz ||
          !std::isfinite(updated.clock_ppm)) {
        return R"({"ok":false,"error":"invalid impairment numeric parameters"})";
      }

      updated.doppler_hz = std::clamp(updated.doppler_hz, updated.doppler_min_hz, updated.doppler_max_hz);
      if (sr_opt.has_value()) {
        sample_rate_hz_ = *sr_opt;
      }
      active_sr                   = sample_rate_hz_;
      impairments_[idx]           = updated;
      links_[idx].delay_samples   = static_cast<uint32_t>(std::floor(updated.frac_delay_samples));
      ++link_config_gen_[idx];
      if (reset) {
        ++link_reset_gen_[idx];
      }
    }

    std::ostringstream os;
    os << R"({"ok":true,"cmd":"set_impairment","tx":")" << *tx << R"(","rx":")" << *rx
       << R"(","sample_rate_hz":)" << format_json_number(active_sr)
       << R"(,"cfo_hz":)" << format_json_number(updated.cfo_hz)
       << R"(,"doppler_hz":)" << format_json_number(updated.doppler_hz)
       << R"(,"doppler_accel_hz_s":)" << format_json_number(updated.doppler_accel_hz_s)
       << R"(,"doppler_min_hz":)" << format_json_number(updated.doppler_min_hz)
       << R"(,"doppler_max_hz":)" << format_json_number(updated.doppler_max_hz)
       << R"(,"clock_ppm":)" << format_json_number(updated.clock_ppm)
       << R"(,"frac_delay_samples":)" << format_json_number(updated.frac_delay_samples)
       << R"(,"fading":")" << updated.fading_profile
       << R"(","ds_ns":)" << format_json_number(updated.fading_ds_ns)
       << R"(,"max_doppler_hz":)" << format_json_number(updated.fading_max_doppler_hz)
       << R"(,"seed":)" << updated.fading_seed << '}';
    return os.str();
  }

  if (*cmd == "set_node_clock") {
    auto node = extract_json_string(cmd_line, "node");
    if (!node) {
      return R"({"ok":false,"error":"set_node_clock requires node"})";
    }
    const int idx = find_node(*node);
    if (idx < 0) {
      return R"({"ok":false,"error":"unknown node"})";
    }
    const bool reset          = extract_json_bool(cmd_line, "reset").value_or(false);
    auto       cfo_ppm_opt    = extract_json_number(cmd_line, "cfo_ppm");
    auto       carrier_opt    = extract_json_number(cmd_line, "carrier_freq_hz");
    auto       lo_cfo_opt     = extract_json_number(cmd_line, "lo_cfo_hz");
    auto       sample_ppm_opt = extract_json_number(cmd_line, "sample_clock_ppm");

    if ((cfo_ppm_opt.has_value() && !std::isfinite(*cfo_ppm_opt)) ||
        (carrier_opt.has_value() && (!std::isfinite(*carrier_opt) || *carrier_opt < 0.0)) ||
        (lo_cfo_opt.has_value() && !std::isfinite(*lo_cfo_opt)) ||
        (sample_ppm_opt.has_value() && !std::isfinite(*sample_ppm_opt))) {
      return R"({"ok":false,"error":"invalid set_node_clock parameters"})";
    }

    node_clock_params clk;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      clk = reset ? node_clock_params{} : node_clocks_[static_cast<size_t>(idx)];
      if (carrier_opt.has_value()) {
        clk.carrier_freq_hz = *carrier_opt;
      } else if (cfo_ppm_opt.has_value() && clk.carrier_freq_hz == 0.0 &&
                 node_rf_[static_cast<size_t>(idx)].center_freq_hz > 0.0) {
        clk.carrier_freq_hz = node_rf_[static_cast<size_t>(idx)].center_freq_hz;
      }
      if (cfo_ppm_opt.has_value()) {
        clk.cfo_ppm = *cfo_ppm_opt;
      }
      if (lo_cfo_opt.has_value()) {
        clk.lo_cfo_hz = *lo_cfo_opt;
      } else if (cfo_ppm_opt.has_value() || carrier_opt.has_value() || reset) {
        clk.lo_cfo_hz = clk.cfo_ppm * 1e-6 * clk.carrier_freq_hz;
      }
      if (sample_ppm_opt.has_value()) {
        clk.sample_clock_ppm = *sample_ppm_opt;
      }
      node_clocks_[static_cast<size_t>(idx)] = clk;
    }

    std::ostringstream os;
    os << R"({"ok":true,"cmd":"set_node_clock","node":")" << *node
       << R"(","cfo_ppm":)" << format_json_number(clk.cfo_ppm)
       << R"(,"carrier_freq_hz":)" << format_json_number(clk.carrier_freq_hz)
       << R"(,"lo_cfo_hz":)" << format_json_number(clk.lo_cfo_hz)
       << R"(,"sample_clock_ppm":)" << format_json_number(clk.sample_clock_ppm)
       << R"(,"lo_sign_convention":"tx_plus_rx_minus"})";
    return os.str();
  }

  if (*cmd == "cut_link") {
    auto a = extract_json_string(cmd_line, "a");
    auto b = extract_json_string(cmd_line, "b");
    if (!a || !b) {
      return R"({"ok":false,"error":"cut_link requires a and b"})";
    }
    if (!cut_link(*a, *b)) {
      return R"({"ok":false,"error":"unknown or identical node names"})";
    }
    auto               ev = last_cut_event();
    std::ostringstream os;
    os << R"({"ok":true,"cmd":"cut_link","a":")" << *a << R"(","b":")" << *b << '"';
    if (ev.has_value()) {
      os << R"(,"ts_epoch_ns":)" << ev->cut_epoch_ns << R"(,"ts_mono_ns":)" << ev->cut_mono_ns
         << R"(,"block_before_cut":)" << ev->block_before_cut << R"(,"effective_next_block":)" << ev->effective_block;
    }
    os << '}';
    return os.str();
  }

  auto append_audit_json = [&](std::ostringstream& os) {
    os << R"({"enabled":)" << (audit_enabled_ ? "true" : "false") << R"(,"power_threshold":)"
       << audit_power_threshold_ << R"(,"audited_blocks":)" << audit_blocks_ << R"(,"nodes":[)";
    for (size_t i = 0; i < node_names_.size(); ++i) {
      if (i > 0) {
        os << ',';
      }
      const auto& st = audit_node_stats_[i];
      os << R"({"name":")" << node_names_[i] << R"(","tx_active_blocks":)" << st.tx_active_blocks
         << R"(,"rx_active_blocks":)" << st.rx_active_blocks << R"(,"tx_rx_overlap_blocks":)"
         << st.tx_rx_overlap_blocks << '}';
    }
    os << R"(],"pairs":[)";
    for (size_t i = 0; i < audit_pairs_.size(); ++i) {
      if (i > 0) {
        os << ',';
      }
      const auto& p = audit_pairs_[i];
      os << R"({"a":")" << node_names_[p.node_a_idx] << R"(","b":")" << node_names_[p.node_b_idx]
         << R"(","collision_blocks":)" << p.collision_blocks << R"(,"a_tx_b_tx_blocks":)" << p.a_tx_b_tx_blocks
         << R"(,"a_tx_b_rx_blocks":)" << p.a_tx_b_rx_blocks << R"(,"a_rx_b_tx_blocks":)" << p.a_rx_b_tx_blocks
         << R"(,"a_rx_b_rx_blocks":)" << p.a_rx_b_rx_blocks << '}';
    }
    os << R"(],"groups":[)";
    for (size_t i = 0; i < audit_groups_.size(); ++i) {
      if (i > 0) {
        os << ',';
      }
      const auto& g = audit_groups_[i];
      os << R"({"nodes":[)";
      for (size_t j = 0; j < g.node_indices.size(); ++j) {
        if (j > 0) {
          os << ',';
        }
        os << '"' << node_names_[g.node_indices[j]] << '"';
      }
      os << R"(],"collision_blocks":)" << g.collision_blocks << R"(,"simultaneous_tx_blocks":)"
         << g.simultaneous_tx_blocks << R"(,"tx_rx_conflict_blocks":)" << g.tx_rx_conflict_blocks << '}';
    }
    os << "]}";
  };

  if (*cmd == "half_duplex_audit") {
    auto enabled   = extract_json_bool(cmd_line, "enabled");
    auto threshold = extract_json_number(cmd_line, "power_threshold");
    if (!threshold.has_value()) {
      threshold = extract_json_number(cmd_line, "threshold");
    }
    const bool reset      = extract_json_bool(cmd_line, "reset").value_or(false);
    auto       pair_a     = extract_json_string(cmd_line, "pair_a");
    auto       pair_b     = extract_json_string(cmd_line, "pair_b");
    auto       pair_c     = extract_json_string(cmd_line, "pair_c");
    auto       nodes_arr  = extract_json_string_array(cmd_line, "nodes");
    auto       group_csv  = extract_json_string(cmd_line, "group");
    if (pair_a.has_value() || pair_b.has_value() || pair_c.has_value()) {
      if (pair_c.has_value()) {
        if (!pair_a || !pair_b || !add_half_duplex_group({*pair_a, *pair_b, *pair_c})) {
          return R"({"ok":false,"error":"invalid half_duplex_audit pair_a/pair_b/pair_c"})";
        }
      } else if (!pair_a || !pair_b || !add_half_duplex_pair(*pair_a, *pair_b)) {
        return R"({"ok":false,"error":"invalid half_duplex_audit pair_a/pair_b"})";
      }
    }
    if (nodes_arr.has_value()) {
      if (!add_half_duplex_group(*nodes_arr)) {
        return R"({"ok":false,"error":"invalid half_duplex_audit nodes list"})";
      }
    }
    if (group_csv.has_value()) {
      if (!add_half_duplex_group(split_csv_names(*group_csv))) {
        return R"({"ok":false,"error":"invalid half_duplex_audit group list"})";
      }
    }
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (enabled.has_value()) {
        audit_enabled_ = *enabled;
      }
      if (threshold.has_value() && *threshold >= 0.0) {
        audit_power_threshold_ = *threshold;
      }
      if (reset) {
        audit_blocks_ = 0;
        std::fill(audit_node_stats_.begin(), audit_node_stats_.end(), half_duplex_node_stats{});
        for (auto& p : audit_pairs_) {
          p.collision_blocks = 0;
          p.a_tx_b_tx_blocks = 0;
          p.a_tx_b_rx_blocks = 0;
          p.a_rx_b_tx_blocks = 0;
          p.a_rx_b_rx_blocks = 0;
        }
        for (auto& g : audit_groups_) {
          g.collision_blocks       = 0;
          g.simultaneous_tx_blocks = 0;
          g.tx_rx_conflict_blocks  = 0;
        }
      }
      std::ostringstream os;
      os << R"({"ok":true,"cmd":"half_duplex_audit","half_duplex_audit":)";
      append_audit_json(os);
      os << '}';
      return os.str();
    }
  }

  if (*cmd == "status") {
    std::lock_guard<std::mutex> lock(mutex_);
    std::ostringstream          os;
    os << R"({"ok":true,"mix_blocks":)" << mix_block_seq_ << R"(,"nodes":[)";
    for (size_t i = 0; i < node_names_.size(); ++i) {
      if (i > 0) {
        os << ',';
      }
      const bool     att = (i < attached_flags.size()) ? attached_flags[i] : false;
      const uint64_t rxb = (i < rx_blocks.size()) ? rx_blocks[i] : 0;
      const uint64_t txb = (i < tx_blocks.size()) ? tx_blocks[i] : 0;
      os << R"({"name":")" << node_names_[i] << R"(","attached":)" << (att ? "true" : "false")
         << R"(,"tx_blocks":)" << txb << R"(,"rx_blocks":)" << rxb
         << R"(,"center_freq_hz":)" << format_json_number(node_rf_[i].center_freq_hz)
         << R"(,"bandwidth_hz":)" << format_json_number(node_rf_[i].bandwidth_hz)
         << R"(,"noise_dbfs":)" << format_json_number(node_rf_[i].noise_dbfs)
         << R"(,"cfo_ppm":)" << format_json_number(node_clocks_[i].cfo_ppm)
         << R"(,"carrier_freq_hz":)" << format_json_number(node_clocks_[i].carrier_freq_hz)
         << R"(,"lo_cfo_hz":)" << format_json_number(node_clocks_[i].lo_cfo_hz)
         << R"(,"sample_clock_ppm":)" << format_json_number(node_clocks_[i].sample_clock_ppm) << "}";
    }
    os << R"(],"links":[)";
    bool first = true;
    for (size_t tx = 0; tx < node_names_.size(); ++tx) {
      for (size_t rx = 0; rx < node_names_.size(); ++rx) {
        if (tx == rx) {
          continue;
        }
        const size_t           idx = tx * node_names_.size() + rx;
        const link_params&     lp  = links_[idx];
        const link_impairment& imp = impairments_[idx];
        if (!lp.muted && lp.atten_db < SILENCE_ATTEN_DB) {
          if (!first) {
            os << ',';
          }
          first = false;
          const double eff_fo_hz =
              imp.cfo_hz + imp.doppler_hz + (node_clocks_[tx].lo_cfo_hz - node_clocks_[rx].lo_cfo_hz);
          const double eff_clock_ppm =
              imp.clock_ppm + (node_clocks_[rx].sample_clock_ppm - node_clocks_[tx].sample_clock_ppm);
          os << R"({"tx":")" << node_names_[tx] << R"(","rx":")" << node_names_[rx]
             << R"(","atten_db":)" << lp.atten_db << R"(,"delay_samples":)" << lp.delay_samples
             << R"(,"muted":false,"frac_delay_samples":)" << format_json_number(imp.frac_delay_samples)
             << R"(,"cfo_hz":)" << format_json_number(imp.cfo_hz)
             << R"(,"doppler_hz":)" << format_json_number(imp.doppler_hz)
             << R"(,"doppler_accel_hz_s":)" << format_json_number(imp.doppler_accel_hz_s)
             << R"(,"doppler_min_hz":)" << format_json_number(imp.doppler_min_hz)
             << R"(,"doppler_max_hz":)" << format_json_number(imp.doppler_max_hz)
             << R"(,"clock_ppm":)" << format_json_number(imp.clock_ppm)
             << R"(,"eff_fo_hz":)" << format_json_number(eff_fo_hz)
             << R"(,"eff_clock_ppm":)" << format_json_number(eff_clock_ppm)
             << R"(,"fading":")" << imp.fading_profile
             << R"(","ds_ns":)" << format_json_number(imp.fading_ds_ns)
             << R"(,"max_doppler_hz":)" << format_json_number(imp.fading_max_doppler_hz)
             << R"(,"seed":)" << imp.fading_seed << '}';
        }
      }
    }
    os << R"(],"sample_rate_hz":)" << format_json_number(sample_rate_hz_)
       << R"(,"lo_sign_convention":"tx_plus_rx_minus")";
    if (last_cut_.has_value()) {
      os << R"(,"last_cut":{"a":")" << last_cut_->a_name << R"(","b":")" << last_cut_->b_name
         << R"(","block_before_cut":)" << last_cut_->block_before_cut << R"(,"effective_block":)"
         << last_cut_->effective_block << R"(,"applied":)" << (last_cut_->applied ? "true" : "false")
         << R"(,"cut_epoch_ns":)" << last_cut_->cut_epoch_ns << R"(,"applied_epoch_ns":)"
         << last_cut_->applied_epoch_ns << '}';
    }
    if (audit_enabled_) {
      os << R"(,"half_duplex_audit":)";
      append_audit_json(os);
    }
    os << "}";
    return os.str();
  }

  return R"({"ok":false,"error":"unknown command"})";
}

} // namespace iab::rf_broker
