// SPDX-License-Identifier: BSD-3-Clause
// ZeroMQ Multi-Node Lockstep Virtual RF Broker (REQ-IAB-SIM-001)

#include "broker.hpp"

#include <zmq.h>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <iostream>

namespace iab::rf_broker {

namespace {

constexpr size_t   MAX_ZMQ_RECV_SAMPLES = 300000;
constexpr uint64_t DETACH_IDLE_POLLS    = 200; // ~4 seconds at 20 ms timeout

std::vector<std::string> extract_node_names(const std::vector<node_config>& nodes)
{
  std::vector<std::string> names;
  names.reserve(nodes.size());
  for (const auto& n : nodes) {
    names.push_back(n.name);
  }
  return names;
}

} // namespace

zmq_rf_broker::zmq_rf_broker(broker_config cfg) :
  cfg_(std::move(cfg)),
  matrix_(extract_node_names(cfg_.nodes), cfg_.max_delay_samples)
{
  for (const auto& lc : cfg_.initial_links) {
    matrix_.set_link(lc.tx_node, lc.rx_node, lc.params);
  }
}

zmq_rf_broker::~zmq_rf_broker()
{
  stop();
}

bool zmq_rf_broker::start()
{
  if (running_.load()) {
    return true;
  }

  zmq_ctx_ = ::zmq_ctx_new();
  if (zmq_ctx_ == nullptr) {
    return false;
  }

  nodes_.clear();
  nodes_.reserve(cfg_.nodes.size());

  const int linger = 0;
  for (const auto& ncfg : cfg_.nodes) {
    auto rt = std::make_unique<node_runtime>();
    rt->cfg = ncfg;

    rt->tx_req_sock = ::zmq_socket(zmq_ctx_, ZMQ_REQ);
    rt->rx_rep_sock = ::zmq_socket(zmq_ctx_, ZMQ_REP);
    if (!rt->tx_req_sock || !rt->rx_rep_sock) {
      close_sockets();
      return false;
    }

    ::zmq_setsockopt(rt->tx_req_sock, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(rt->rx_rep_sock, ZMQ_LINGER, &linger, sizeof(linger));

    if (::zmq_connect(rt->tx_req_sock, ncfg.tx_connect_addr.c_str()) != 0) {
      std::cerr << "[zmq-rf-broker] Failed to connect TX REQ for " << ncfg.name << " ("
                << ncfg.tx_connect_addr << "): " << ::zmq_strerror(::zmq_errno()) << "\n";
      close_sockets();
      return false;
    }

    if (::zmq_bind(rt->rx_rep_sock, ncfg.rx_bind_addr.c_str()) != 0) {
      std::cerr << "[zmq-rf-broker] Failed to bind RX REP for " << ncfg.name << " ("
                << ncfg.rx_bind_addr << "): " << ::zmq_strerror(::zmq_errno()) << "\n";
      close_sockets();
      return false;
    }

    // Prime the TX pull request so ZMQ_REQ begins fetching as soon as the node binds its TX REP.
    uint8_t dummy = 0;
    if (::zmq_send(rt->tx_req_sock, &dummy, 1, ZMQ_DONTWAIT) == 1) {
      rt->tx_req_in_flt = true;
    }

    nodes_.push_back(std::move(rt));
  }

  if (cfg_.enable_control_srv) {
    ctrl_server_ = std::make_unique<control_server>(
        cfg_.control_bind_ip, cfg_.control_port, [this](const std::string& line) {
          return matrix_.handle_json_command(
              line, attached_snapshot(), rx_blocks_snapshot(), tx_blocks_snapshot());
        });
    if (!ctrl_server_->start()) {
      std::cerr << "[zmq-rf-broker] Failed to start control server on " << cfg_.control_bind_ip
                << ":" << cfg_.control_port << "\n";
      close_sockets();
      return false;
    }
  }

  running_.store(true);
  mixer_thread_ = std::thread(&zmq_rf_broker::run_mixer_loop, this);
  return true;
}

void zmq_rf_broker::stop()
{
  if (!running_.exchange(false)) {
    close_sockets();
    return;
  }
  if (ctrl_server_) {
    ctrl_server_->stop();
    ctrl_server_.reset();
  }
  if (mixer_thread_.joinable()) {
    mixer_thread_.join();
  }
  close_sockets();
}

void zmq_rf_broker::close_sockets()
{
  for (auto& rt : nodes_) {
    if (rt->tx_req_sock) {
      ::zmq_close(rt->tx_req_sock);
      rt->tx_req_sock = nullptr;
    }
    if (rt->rx_rep_sock) {
      ::zmq_close(rt->rx_rep_sock);
      rt->rx_rep_sock = nullptr;
    }
  }
  nodes_.clear();
  if (zmq_ctx_) {
    ::zmq_ctx_term(zmq_ctx_);
    zmq_ctx_ = nullptr;
  }
}

std::vector<bool> zmq_rf_broker::attached_snapshot() const
{
  std::vector<bool> out(nodes_.size(), false);
  for (size_t i = 0; i < nodes_.size(); ++i) {
    out[i] = nodes_[i]->attached.load();
  }
  return out;
}

std::vector<uint64_t> zmq_rf_broker::tx_blocks_snapshot() const
{
  std::vector<uint64_t> out(nodes_.size(), 0);
  for (size_t i = 0; i < nodes_.size(); ++i) {
    out[i] = nodes_[i]->tx_blocks.load();
  }
  return out;
}

std::vector<uint64_t> zmq_rf_broker::rx_blocks_snapshot() const
{
  std::vector<uint64_t> out(nodes_.size(), 0);
  for (size_t i = 0; i < nodes_.size(); ++i) {
    out[i] = nodes_[i]->rx_blocks.load();
  }
  return out;
}

void zmq_rf_broker::poll_tx_inputs(size_t idx)
{
  auto& rt = *nodes_[idx];

  if (!rt.tx_req_in_flt) {
    uint8_t dummy = 0;
    if (::zmq_send(rt.tx_req_sock, &dummy, 1, ZMQ_DONTWAIT) == 1) {
      rt.tx_req_in_flt = true;
    } else {
      return;
    }
  }

  // Drain any ready TX responses up to 4x block_samples to avoid unbounded memory growth.
  while (rt.tx_fifo.size() < cfg_.block_samples * 4) {
    zmq_msg_t msg;
    ::zmq_msg_init(&msg);
    int nbytes = ::zmq_msg_recv(&msg, rt.tx_req_sock, ZMQ_DONTWAIT);
    if (nbytes < 0) {
      ::zmq_msg_close(&msg);
      break;
    }
    const size_t nsamps = std::min<size_t>(static_cast<size_t>(nbytes) / sizeof(cf_t), MAX_ZMQ_RECV_SAMPLES);
    if (nsamps > 0) {
      const auto* ptr = static_cast<const cf_t*>(::zmq_msg_data(&msg));
      rt.tx_fifo.insert(rt.tx_fifo.end(), ptr, ptr + nsamps);
      rt.idle_polls = 0;
      if (rt.tx_fifo.size() >= cfg_.block_samples) {
        rt.attached.store(true);
      }
    }
    ::zmq_msg_close(&msg);
    rt.tx_req_in_flt = false;

    if (rt.tx_fifo.size() < cfg_.block_samples * 4) {
      uint8_t dummy = 0;
      if (::zmq_send(rt.tx_req_sock, &dummy, 1, ZMQ_DONTWAIT) == 1) {
        rt.tx_req_in_flt = true;
      } else {
        break;
      }
    }
  }
}

void zmq_rf_broker::poll_rx_requests(size_t idx)
{
  auto& rt = *nodes_[idx];
  if (rt.rx_req_pending) {
    return;
  }
  uint8_t dummy = 0;
  int     rc    = ::zmq_recv(rt.rx_rep_sock, &dummy, 1, ZMQ_DONTWAIT);
  if (rc >= 0) {
    rt.rx_req_pending = true;
  }
}

void zmq_rf_broker::run_mixer_loop()
{
  const size_t n     = nodes_.size();
  const size_t block = cfg_.block_samples;

  std::vector<std::vector<cf_t>> tx_scratch(n, std::vector<cf_t>(block, cf_t{0.0f, 0.0f}));
  std::vector<std::vector<cf_t>> rx_scratch(n, std::vector<cf_t>(block, cf_t{0.0f, 0.0f}));
  std::vector<const cf_t*>       tx_ptrs(n, nullptr);
  std::vector<cf_t*>             rx_ptrs(n, nullptr);
  std::vector<zmq_pollitem_t>    poll_items(n * 2);

  while (running_.load()) {
    // 1. Non-blocking poll of all TX and RX sockets.
    for (size_t i = 0; i < n; ++i) {
      poll_tx_inputs(i);
      poll_rx_requests(i);
    }

    // 2. Determine whether the active attached cluster is ready for a lockstep mixing tick.
    //    Rule: Every attached node with an active RX request participates; every attached TX
    //    node must supply `block` samples before advancing the shared sample clock.
    size_t attached_rx_ready = 0;
    size_t attached_tx_count = 0;
    bool   all_attached_tx_have_block = true;
    bool   all_attached_rx_have_req   = true;

    for (size_t i = 0; i < n; ++i) {
      const bool is_att = nodes_[i]->attached.load();
      if (is_att) {
        ++attached_tx_count;
        if (nodes_[i]->tx_fifo.size() < block) {
          all_attached_tx_have_block = false;
        }
        if (nodes_[i]->rx_req_pending) {
          ++attached_rx_ready;
        } else {
          all_attached_rx_have_req = false;
        }
      }
    }

    // Require at least 1 active attached node and require all attached nodes to have both
    // a full TX block and a pending RX request so nobody drifts ahead in ZMQ virtual time.
    // Unattached peers keep their RX request latched without receiving premature RX ticks,
    // preserving exact 1:1 TX/RX phase alignment when they first attach.
    const bool can_step = (attached_tx_count > 0) && (attached_rx_ready > 0) &&
                          all_attached_tx_have_block && all_attached_rx_have_req;

    if (!can_step) {
      // Wait briefly on ZMQ sockets to avoid busy-spinning.
      for (size_t i = 0; i < n; ++i) {
        const short tx_ev = (nodes_[i]->tx_fifo.size() < cfg_.block_samples * 4) ? ZMQ_POLLIN : 0;
        const short rx_ev = nodes_[i]->rx_req_pending ? 0 : ZMQ_POLLIN;
        poll_items[2 * i]     = {nodes_[i]->tx_req_sock, 0, tx_ev, 0};
        poll_items[2 * i + 1] = {nodes_[i]->rx_rep_sock, 0, rx_ev, 0};
      }
      int rc = ::zmq_poll(poll_items.data(), static_cast<int>(poll_items.size()), cfg_.poll_timeout_ms);
      if (rc == 0) {
        // Track idle attached nodes so a crashed/stopped node cleanly detaches instead of deadlocking peers.
        for (size_t i = 0; i < n; ++i) {
          if (nodes_[i]->attached.load() &&
              (nodes_[i]->tx_fifo.size() < block || !nodes_[i]->rx_req_pending)) {
            if (++nodes_[i]->idle_polls >= DETACH_IDLE_POLLS) {
              nodes_[i]->attached.store(false);
              nodes_[i]->tx_fifo.clear();
              nodes_[i]->idle_polls = 0;
            }
          }
        }
      }
      continue;
    }

    // 3. Pop `block` samples from each attached TX node (unattached nodes feed silence).
    for (size_t i = 0; i < n; ++i) {
      if (nodes_[i]->attached.load() && nodes_[i]->tx_fifo.size() >= block) {
        std::copy_n(nodes_[i]->tx_fifo.begin(), block, tx_scratch[i].begin());
        nodes_[i]->tx_fifo.erase(nodes_[i]->tx_fifo.begin(),
                                 nodes_[i]->tx_fifo.begin() + static_cast<std::ptrdiff_t>(block));
        tx_ptrs[i] = tx_scratch[i].data();
        nodes_[i]->tx_blocks.fetch_add(1);
      } else {
        tx_ptrs[i] = nullptr;
      }
      rx_ptrs[i] = (nodes_[i]->attached.load() && nodes_[i]->rx_req_pending) ? rx_scratch[i].data() : nullptr;
    }

    // 4. Mix all TX -> RX links according to live attenuation/delay/mute matrix.
    matrix_.mix_block(tx_ptrs, rx_ptrs, block);

    // 5. Reply to every attached RX node that had a pending REQ.
    const size_t nbytes = block * sizeof(cf_t);
    for (size_t i = 0; i < n; ++i) {
      if (nodes_[i]->attached.load() && nodes_[i]->rx_req_pending) {
        int sent = ::zmq_send(nodes_[i]->rx_rep_sock, rx_scratch[i].data(), nbytes, 0);
        if (sent == static_cast<int>(nbytes)) {
          nodes_[i]->rx_blocks.fetch_add(1);
        }
        nodes_[i]->rx_req_pending = false;
        nodes_[i]->idle_polls     = 0;
      }
    }
  }
}

} // namespace iab::rf_broker
