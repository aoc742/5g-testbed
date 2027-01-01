// SPDX-License-Identifier: BSD-3-Clause
// Multi-Node ZMQ Virtual RF Channel Matrix & Sample Mixer (REQ-IAB-SIM-001)

#include "channel_matrix.hpp"

#include <algorithm>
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
  capacity_(std::max<size_t>(max_delay_samples * 2, 32768)),
  ring_(capacity_, cf_t{0.0f, 0.0f})
{
}

void delay_line::push(const cf_t* samples, size_t count)
{
  if (count == 0) {
    return;
  }
  if (count > capacity_) {
    // Resize keeping chronological continuity if block size exceeds initial capacity.
    capacity_ = count * 2 + max_delay_;
    ring_.assign(capacity_, cf_t{0.0f, 0.0f});
    write_pos_ = 0;
  }
  for (size_t i = 0; i < count; ++i) {
    ring_[write_pos_] = (samples != nullptr) ? samples[i] : cf_t{0.0f, 0.0f};
    write_pos_        = (write_pos_ + 1) % capacity_;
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
  size_t read_pos = (write_pos_ + capacity_ - total_back) % capacity_;
  for (size_t i = 0; i < count; ++i) {
    dst[i] += ring_[read_pos] * gain;
    read_pos = (read_pos + 1) % capacity_;
  }
}

channel_matrix::channel_matrix(std::vector<std::string> node_names, size_t max_delay_samples) :
  node_names_(std::move(node_names)),
  links_(node_names_.size() * node_names_.size()),
  node_rf_(node_names_.size()),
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
  links_[static_cast<size_t>(tx) * node_names_.size() + static_cast<size_t>(rx)] = params;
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
  const size_t                n = node_names_.size();
  links_[static_cast<size_t>(a) * n + static_cast<size_t>(b)] = params;
  links_[static_cast<size_t>(b) * n + static_cast<size_t>(a)] = params;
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
    const link_params           lp{140.0, 0, true};
    links_[static_cast<size_t>(a) * n + static_cast<size_t>(b)] = lp;
    links_[static_cast<size_t>(b) * n + static_cast<size_t>(a)] = lp;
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

link_params channel_matrix::get_link(size_t tx_idx, size_t rx_idx) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return links_.at(tx_idx * node_names_.size() + rx_idx);
}

node_rf_params channel_matrix::get_node_rf(size_t node_idx) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return node_rf_.at(node_idx);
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

void channel_matrix::mix_block(const std::vector<const cf_t*>& tx_inputs,
                               std::vector<cf_t*>&             rx_outputs,
                               size_t                          count)
{
  const size_t n = node_names_.size();
  if (tx_inputs.size() != n || rx_outputs.size() != n || count == 0) {
    return;
  }

  // Snapshot link and RF parameters under lock so sample math runs without holding the mutex.
  std::vector<link_params>    snapshot;
  std::vector<node_rf_params> rf_snapshot;
  std::vector<cut_link_event> applied_cuts;
  bool                        do_audit        = false;
  double                      power_threshold = 1e-10;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    ++mix_block_seq_;
    snapshot        = links_;
    rf_snapshot     = node_rf_;
    do_audit        = audit_enabled_;
    power_threshold = audit_power_threshold_;
    if (!pending_cuts_.empty()) {
      const auto sys_now = std::chrono::system_clock::now();
      const auto mono_now = std::chrono::steady_clock::now();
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

  for (size_t rx = 0; rx < n; ++rx) {
    if (rx_outputs[rx] == nullptr) {
      continue;
    }
    std::fill_n(rx_outputs[rx], count, cf_t{0.0f, 0.0f});
    const double rx_freq = rf_snapshot[rx].center_freq_hz;
    const double rx_bw   = rf_snapshot[rx].bandwidth_hz;
    for (size_t tx = 0; tx < n; ++tx) {
      if (tx == rx) {
        continue;
      }
      const link_params& lp   = snapshot[tx * n + rx];
      float              gain = lp.linear_gain();
      if (gain > 0.0f) {
        const double tx_freq = rf_snapshot[tx].center_freq_hz;
        if (tx_freq > 0.0 && rx_freq > 0.0) {
          const double sep_hz  = std::abs(tx_freq - rx_freq);
          const double eff_bw  = std::min(rf_snapshot[tx].bandwidth_hz, rx_bw);
          const double overlap = (eff_bw > 0.0) ? std::max(0.0, 1.0 - sep_hz / eff_bw) : 1.0;
          gain *= static_cast<float>(overlap);
        }
        if (gain > 0.0f) {
          delays_[tx].accumulate_delayed(rx_outputs[rx], count, lp.delay_samples, gain);
        }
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
         << R"(,"noise_dbfs":)" << format_json_number(node_rf_[i].noise_dbfs) << "}";
    }
    os << R"(],"links":[)";
    bool first = true;
    for (size_t tx = 0; tx < node_names_.size(); ++tx) {
      for (size_t rx = 0; rx < node_names_.size(); ++rx) {
        if (tx == rx) {
          continue;
        }
        const link_params& lp = links_[tx * node_names_.size() + rx];
        if (!lp.muted && lp.atten_db < SILENCE_ATTEN_DB) {
          if (!first) {
            os << ',';
          }
          first = false;
          os << R"({"tx":")" << node_names_[tx] << R"(","rx":")" << node_names_[rx]
             << R"(","atten_db":)" << lp.atten_db << R"(,"delay_samples":)" << lp.delay_samples
             << R"(,"muted":false})";
        }
      }
    }
    os << "]";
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
