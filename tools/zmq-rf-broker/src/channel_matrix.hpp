// SPDX-License-Identifier: BSD-3-Clause
// Multi-Node ZMQ Virtual RF Channel Matrix & Sample Mixer (REQ-IAB-SIM-001)

#pragma once

#include <complex>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <optional>
#include <random>
#include <string>
#include <unordered_map>
#include <vector>

namespace iab::rf_broker {

using cf_t = std::complex<float>;

struct link_params {
  double   atten_db      = 140.0;
  uint32_t delay_samples = 0;
  bool     muted         = true;

  /// Linear amplitude gain; returns 0.0f if muted or attenuated >= 120 dB.
  [[nodiscard]] float linear_gain() const noexcept;
};

struct node_rf_params {
  double center_freq_hz = 0.0;    ///< 0.0 = legacy frequency-agnostic baseband
  double bandwidth_hz   = 20e6;   ///< Carrier bandwidth in Hz
  double noise_dbfs     = -200.0; ///< Per-RX AWGN noise floor in dBFS (<= -160.0 disables AWGN)
};

struct node_config {
  std::string name;
  /// ZMQ endpoint where this node binds its TX ZMQ_REP socket (broker connects ZMQ_REQ here).
  std::string tx_connect_addr;
  /// ZMQ endpoint where broker binds its ZMQ_REP socket for this node's RX ZMQ_REQ socket.
  std::string rx_bind_addr;
};

struct link_config {
  std::string tx_node;
  std::string rx_node;
  link_params params;
};

struct half_duplex_node_stats {
  uint64_t tx_active_blocks    = 0;
  uint64_t rx_active_blocks    = 0;
  uint64_t tx_rx_overlap_blocks = 0;
};

struct half_duplex_pair_audit {
  size_t   node_a_idx          = 0;
  size_t   node_b_idx          = 0;
  uint64_t collision_blocks    = 0;
  uint64_t a_tx_b_tx_blocks    = 0;
  uint64_t a_tx_b_rx_blocks    = 0;
  uint64_t a_rx_b_tx_blocks    = 0;
  uint64_t a_rx_b_rx_blocks    = 0;
};

struct half_duplex_group_audit {
  std::vector<size_t> node_indices;
  uint64_t            collision_blocks       = 0;
  uint64_t            simultaneous_tx_blocks = 0;
  uint64_t            tx_rx_conflict_blocks  = 0;
};

struct cut_link_event {
  std::string a_name;
  std::string b_name;
  uint64_t    block_before_cut = 0;
  uint64_t    effective_block  = 0;
  int64_t     cut_epoch_ns     = 0;
  int64_t     cut_mono_ns      = 0;
  int64_t     applied_epoch_ns = 0;
  int64_t     applied_mono_ns  = 0;
  bool        applied          = false;
};

/// Fixed-capacity sample delay line per transmitter for integer-sample propagation delay.
class delay_line {
public:
  explicit delay_line(size_t max_delay_samples = 16384);

  /// Push `count` new samples into the history ring buffer.
  void push(const cf_t* samples, size_t count);

  /// Accumulate `count` samples delayed by `delay_samples` scaled by `gain` into `dst`.
  /// Assumes `push(latest, count)` was just called for the current block.
  void accumulate_delayed(cf_t* dst, size_t count, uint32_t delay_samples, float gain) const;

  [[nodiscard]] size_t max_delay() const noexcept { return max_delay_; }

private:
  size_t            max_delay_;
  size_t            capacity_;
  std::vector<cf_t> ring_;
  size_t            write_pos_ = 0;
};

/// Thread-safe N x N directed RF link matrix + deterministic block mixer + JSON command handler.
class channel_matrix {
public:
  explicit channel_matrix(std::vector<std::string> node_names, size_t max_delay_samples = 16384);

  [[nodiscard]] size_t num_nodes() const noexcept { return node_names_.size(); }
  [[nodiscard]] int    find_node(const std::string& name) const noexcept;
  [[nodiscard]] const std::string& node_name(size_t idx) const { return node_names_.at(idx); }

  bool set_link(const std::string& tx_name, const std::string& rx_name, const link_params& params);
  bool set_bidir(const std::string& a_name, const std::string& b_name, const link_params& params);
  bool cut_link(const std::string& a_name, const std::string& b_name);
  bool set_node_freq(const std::string& node_name, double center_freq_hz, double bandwidth_hz = 20e6);
  bool set_node_noise(const std::string& node_name, double noise_dbfs);

  [[nodiscard]] link_params    get_link(size_t tx_idx, size_t rx_idx) const;
  [[nodiscard]] node_rf_params get_node_rf(size_t node_idx) const;

  /// Returns true if `tx_idx -> rx_idx` currently has non-zero linear gain.
  [[nodiscard]] bool is_link_active(size_t tx_idx, size_t rx_idx) const;

  /// Push one block of `count` TX samples for each node (null pointer treated as silence)
  /// and write mixed RX output blocks into `rx_outputs[rx_idx]` (size >= count).
  void mix_block(const std::vector<const cf_t*>& tx_inputs,
                 std::vector<cf_t*>&             rx_outputs,
                 size_t                          count);

  /// Handle a single-line JSON control command and return a single-line JSON response.
  std::string handle_json_command(const std::string& cmd_line,
                                  const std::vector<bool>& attached_flags = {},
                                  const std::vector<uint64_t>& rx_blocks = {},
                                  const std::vector<uint64_t>& tx_blocks = {});

  /// Configure optional half-duplex RF activity auditing.
  void configure_half_duplex_audit(bool enabled, double power_threshold = 1e-10, bool reset_stats = false);
  bool add_half_duplex_pair(const std::string& node_a, const std::string& node_b);
  bool add_half_duplex_group(const std::vector<std::string>& nodes);
  void reset_half_duplex_stats();
  [[nodiscard]] bool half_duplex_audit_enabled() const;
  [[nodiscard]] uint64_t mix_blocks() const;
  [[nodiscard]] std::optional<cut_link_event> last_cut_event() const;

private:
  std::vector<std::string>             node_names_;
  std::unordered_map<std::string, int> name_to_idx_;
  mutable std::mutex                   mutex_;
  std::vector<link_params>             links_;  // row-major: tx * N + rx
  std::vector<node_rf_params>          node_rf_;
  std::vector<delay_line>              delays_; // one per TX node
  std::vector<std::mt19937>            rx_rngs_; // deterministic per-RX AWGN generator
  uint64_t                             mix_block_seq_ = 0;
  std::vector<cut_link_event>          pending_cuts_;
  std::optional<cut_link_event>        last_cut_;

  bool                                 audit_enabled_          = false;
  double                               audit_power_threshold_  = 1e-10;
  uint64_t                             audit_blocks_           = 0;
  std::vector<half_duplex_node_stats>  audit_node_stats_;
  std::vector<half_duplex_pair_audit>  audit_pairs_;
  std::vector<half_duplex_group_audit> audit_groups_;
};

} // namespace iab::rf_broker
