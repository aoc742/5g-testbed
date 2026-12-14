// SPDX-License-Identifier: BSD-3-Clause
// TCP Line-Delimited JSON Control Server for ZMQ Virtual RF Broker (REQ-IAB-SIM-001)

#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <thread>

namespace iab::rf_broker {

class control_server {
public:
  using command_handler_t = std::function<std::string(const std::string&)>;

  control_server(std::string bind_ip, uint16_t port, command_handler_t handler);
  ~control_server();

  bool start();
  void stop();

  [[nodiscard]] uint16_t bound_port() const noexcept { return bound_port_; }

private:
  void run_loop();

  std::string       bind_ip_;
  uint16_t          port_;
  uint16_t          bound_port_ = 0;
  command_handler_t handler_;
  int               listen_fd_ = -1;
  std::atomic<bool> running_{false};
  std::thread       thread_;
};

} // namespace iab::rf_broker
