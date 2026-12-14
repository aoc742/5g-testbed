// SPDX-License-Identifier: BSD-3-Clause
// ZeroMQ Multi-Node Lockstep Virtual RF Broker (REQ-IAB-SIM-001)

#pragma once

#include "channel_matrix.hpp"
#include "control_server.hpp"

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace iab::rf_broker {

struct broker_config {
  std::vector<node_config> nodes;
  std::vector<link_config> initial_links;
  size_t                   block_samples      = 2880; // 0.125 ms @ 23.04 Msps (1/4 NR slot)
  size_t                   max_delay_samples  = 16384;
  int                      poll_timeout_ms    = 20;
  std::string              control_bind_ip    = "0.0.0.0";
  uint16_t                 control_port       = 5555;
  bool                     enable_control_srv = true;
};

class zmq_rf_broker {
public:
  explicit zmq_rf_broker(broker_config cfg);
  ~zmq_rf_broker();

  bool start();
  void stop();

  [[nodiscard]] channel_matrix& matrix() noexcept { return matrix_; }
  [[nodiscard]] uint16_t        control_port() const noexcept
  {
    return ctrl_server_ ? ctrl_server_->bound_port() : 0;
  }

  /// Snapshot of per-node runtime counters.
  [[nodiscard]] std::vector<bool>     attached_snapshot() const;
  [[nodiscard]] std::vector<uint64_t> tx_blocks_snapshot() const;
  [[nodiscard]] std::vector<uint64_t> rx_blocks_snapshot() const;

private:
  struct node_runtime {
    node_config           cfg;
    void*                 tx_req_sock   = nullptr; // ZMQ_REQ connected to node's TX ZMQ_REP
    void*                 rx_rep_sock   = nullptr; // ZMQ_REP bound for node's RX ZMQ_REQ
    bool                  tx_req_in_flt = false;
    bool                  rx_req_pending = false;
    std::deque<cf_t>      tx_fifo;
    std::atomic<bool>     attached{false};
    std::atomic<uint64_t> tx_blocks{0};
    std::atomic<uint64_t> rx_blocks{0};
    uint64_t              idle_polls = 0;
  };

  void run_mixer_loop();
  void poll_tx_inputs(size_t idx);
  void poll_rx_requests(size_t idx);
  void close_sockets();

  broker_config                               cfg_;
  channel_matrix                              matrix_;
  void*                                       zmq_ctx_ = nullptr;
  std::vector<std::unique_ptr<node_runtime>>  nodes_;
  std::unique_ptr<control_server>             ctrl_server_;
  std::atomic<bool>                           running_{false};
  std::thread                                 mixer_thread_;
};

} // namespace iab::rf_broker
