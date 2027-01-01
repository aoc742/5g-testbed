// SPDX-License-Identifier: BSD-3-Clause
// Multi-Node ZMQ Virtual RF Channel Matrix & Sample Mixer (REQ-IAB-SIM-001)

#pragma once

#include <array>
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

/// Per-node TCXO / LO and sample-clock impairment parameters.
///
/// Physical sign convention ("tx_plus_rx_minus"):
///   Suppose a node (e.g., UE) has a crystal running fast by `+cfo_ppm` ppm and
///   `+sample_clock_ppm` ppm. Its local oscillator is higher than nominal by
///   `lo_cfo_hz = cfo_ppm * 1e-6 * carrier_freq_hz`.
///   - When this node is RX (e.g., DL gNB -> UE): mixing a nominal RF carrier with
///     a `+lo_cfo_hz` high RX LO shifts the received baseband by `-lo_cfo_hz`.
///   - When this node is TX (e.g., UL UE -> gNB): up-converting baseband with a
///     `+lo_cfo_hz` high TX LO shifts the transmitted RF carrier by `+lo_cfo_hz`,
///     which a nominal RX observes as `+lo_cfo_hz` in complex baseband.
///   Net frequency offset on directed link `tx -> rx`:
///     `eff_fo_hz = link.cfo_hz + link.doppler_hz + (tx.lo_cfo_hz - rx.lo_cfo_hz)`.
///   Net sample-clock timing drift on directed link `tx -> rx`:
///     `eff_clock_ppm = link.clock_ppm + (rx.sample_clock_ppm - tx.sample_clock_ppm)`.
///   A positive `eff_clock_ppm` advances fractional arrival delay linearly by
///   `eff_clock_ppm * 1e-6` samples per sample (RX sampling faster than TX).
struct node_clock_params {
  double cfo_ppm          = 0.0; ///< Crystal frequency error in ppm
  double carrier_freq_hz  = 0.0; ///< Carrier frequency used to derive lo_cfo_hz (Hz)
  double lo_cfo_hz        = 0.0; ///< Local oscillator frequency error = cfo_ppm * 1e-6 * carrier_freq_hz (Hz)
  double sample_clock_ppm = 0.0; ///< Sample clock frequency error in ppm
};

/// Per-directed-link outdoor mobile 5G RF channel impairment parameters.
struct link_impairment {
  double      cfo_hz                = 0.0;      ///< Constant frequency offset on this link (Hz)
  double      doppler_hz            = 0.0;      ///< Instantaneous Doppler frequency shift (Hz)
  double      doppler_accel_hz_s    = 0.0;      ///< Linear Doppler acceleration / chirp rate (Hz/s)
  double      doppler_min_hz        = -50000.0; ///< Lower clamp for evolving doppler_hz (Hz)
  double      doppler_max_hz        = 50000.0;  ///< Upper clamp for evolving doppler_hz (Hz)
  double      clock_ppm             = 0.0;      ///< Continuous timing drift on this link (ppm)
  double      frac_delay_samples    = 0.0;      ///< Continuous fractional delay in [0.0, max_delay - 4]
  std::string fading_profile        = "none";   ///< "none", "TDL_A", "TDL_B", "TDL_C", "TDL_D"
  double      fading_ds_ns          = 100.0;    ///< RMS delay spread in ns (scales 3GPP TR 38.901 taps)
  double      fading_max_doppler_hz = 0.0;      ///< Jakes/Clarke maximum Doppler frequency (Hz)
  uint32_t    fading_seed           = 12345;    ///< Deterministic RNG seed for fading channel phases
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

/// Fixed-capacity sample delay line per transmitter for integer and fractional propagation delay.
class delay_line {
public:
  explicit delay_line(size_t max_delay_samples = 16384);

  /// Push `count` new samples into the history ring buffer.
  void push(const cf_t* samples, size_t count);

  /// Accumulate `count` samples delayed by integer `delay_samples` scaled by `gain` into `dst`.
  /// Assumes `push(latest, count)` was just called for the current block.
  void accumulate_delayed(cf_t* dst, size_t count, uint32_t delay_samples, float gain) const;

  /// Accumulate `count` samples with continuous fractional delay starting at `start_delay_samples`
  /// and advancing by `delay_step_per_sample` per sample using 4-tap Cubic Hermite (Catmull-Rom)
  /// interpolation, scaled by `gain` into `dst`.
  /// Assumes `push(latest, count)` was just called for the current block.
  void accumulate_delayed_frac(cf_t*  dst,
                               size_t count,
                               double start_delay_samples,
                               double delay_step_per_sample,
                               float  gain) const;

  /// Sample a single complex value at integer delay `delay_samples` for output index `sample_idx`
  /// of the most recently pushed block of length `count`.
  [[nodiscard]] cf_t sample_delayed_int(size_t sample_idx, size_t count, uint32_t delay_samples) const noexcept;

  /// Sample a single complex value at continuous fractional delay `delay_samples` for output index
  /// `sample_idx` of the most recently pushed block of length `count`, using 4-tap Catmull-Rom
  /// cubic Hermite interpolation (and 2-tap linear interpolation for fractional delays in (0, 1)).
  [[nodiscard]] cf_t sample_delayed_frac(size_t sample_idx, size_t count, double delay_samples) const noexcept;

  [[nodiscard]] size_t max_delay() const noexcept { return max_delay_; }

private:
  [[nodiscard]] cf_t read_frac_at(size_t base_pos, double delay_samples) const noexcept;

  size_t            max_delay_;
  size_t            capacity_;
  size_t            mask_;
  std::vector<cf_t> ring_;
  size_t            write_pos_ = 0;
};

/// Thread-safe N x N directed RF link matrix + deterministic block mixer + JSON command handler.
class channel_matrix {
public:
  explicit channel_matrix(std::vector<std::string> node_names,
                          size_t                   max_delay_samples = 16384,
                          double                   sample_rate_hz    = 23.04e6);

  [[nodiscard]] size_t num_nodes() const noexcept { return node_names_.size(); }
  [[nodiscard]] int    find_node(const std::string& name) const noexcept;
  [[nodiscard]] const std::string& node_name(size_t idx) const { return node_names_.at(idx); }

  bool set_sample_rate(double sample_rate_hz);
  [[nodiscard]] double sample_rate_hz() const;

  bool set_link(const std::string& tx_name, const std::string& rx_name, const link_params& params);
  bool set_bidir(const std::string& a_name, const std::string& b_name, const link_params& params);
  bool cut_link(const std::string& a_name, const std::string& b_name);
  bool set_node_freq(const std::string& node_name, double center_freq_hz, double bandwidth_hz = 20e6);
  bool set_node_noise(const std::string& node_name, double noise_dbfs);

  bool set_link_impairment(const std::string&     tx_name,
                           const std::string&     rx_name,
                           const link_impairment& imp,
                           bool                   reset_state = false);
  bool reset_link_impairment(const std::string& tx_name, const std::string& rx_name);
  bool set_node_clock(const std::string& node_name,
                      double             cfo_ppm,
                      double             carrier_freq_hz,
                      double             sample_clock_ppm);
  bool set_node_clock(const std::string& node_name, const node_clock_params& clk);

  [[nodiscard]] link_params       get_link(size_t tx_idx, size_t rx_idx) const;
  [[nodiscard]] link_impairment   get_link_impairment(size_t tx_idx, size_t rx_idx) const;
  [[nodiscard]] node_rf_params    get_node_rf(size_t node_idx) const;
  [[nodiscard]] node_clock_params get_node_clock(size_t node_idx) const;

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
  static constexpr size_t kJakesSinusoids = 8;

  struct fading_tap_state {
    double                              norm_delay    = 0.0;
    double                              delay_samples = 0.0;
    double                              rayleigh_amp  = 0.0; ///< sqrt(P_rayleigh / 2)
    double                              los_amp       = 0.0; ///< sqrt(P_los) for TDL_D tap 0
    double                              los_cos_aoa   = 0.0; ///< cos(theta_los)
    double                              los_phase     = 0.0;
    std::array<double, kJakesSinusoids> cos_alpha{};
    std::array<double, kJakesSinusoids> sin_alpha{};
    std::array<double, kJakesSinusoids> phi_i{};
    std::array<double, kJakesSinusoids> phi_q{};
  };

  struct link_runtime_state {
    double                        phase_rad             = 0.0;
    uint64_t                      last_reset_gen        = 0;
    std::string                   cached_fading_profile = "none";
    uint32_t                      cached_seed           = 0;
    double                        cached_ds_ns          = -1.0;
    double                        cached_sample_rate_hz = -1.0;
    double                        fading_time_sec       = 0.0;
    std::vector<fading_tap_state> taps;
  };

  void prepare_fading_state(link_runtime_state&    state,
                            const link_impairment& imp,
                            double                 sample_rate_hz) const;

  std::vector<std::string>             node_names_;
  std::unordered_map<std::string, int> name_to_idx_;
  size_t                               max_delay_samples_ = 16384;
  double                               sample_rate_hz_    = 23.04e6;
  mutable std::mutex                   mutex_;
  std::vector<link_params>             links_;          // row-major: tx * N + rx
  std::vector<link_impairment>         impairments_;    // row-major: tx * N + rx
  std::vector<uint64_t>                link_config_gen_;
  std::vector<uint64_t>                link_reset_gen_;
  std::vector<link_runtime_state>      link_runtime_;   // owned by mix_block thread
  std::vector<node_rf_params>          node_rf_;
  std::vector<node_clock_params>       node_clocks_;
  std::vector<delay_line>              delays_;         // one per TX node
  std::vector<std::mt19937>            rx_rngs_;        // deterministic per-RX AWGN generator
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
