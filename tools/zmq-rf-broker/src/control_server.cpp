// SPDX-License-Identifier: BSD-3-Clause
// TCP Line-Delimited JSON Control Server for ZMQ Virtual RF Broker (REQ-IAB-SIM-001)

#include "control_server.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cstring>

namespace iab::rf_broker {

control_server::control_server(std::string bind_ip, uint16_t port, command_handler_t handler) :
  bind_ip_(std::move(bind_ip)),
  port_(port),
  handler_(std::move(handler))
{
}

control_server::~control_server()
{
  stop();
}

bool control_server::start()
{
  if (running_.load()) {
    return true;
  }

  listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
  if (listen_fd_ < 0) {
    return false;
  }

  int opt = 1;
  ::setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port   = htons(port_);
  if (::inet_pton(AF_INET, bind_ip_.c_str(), &addr.sin_addr) != 1) {
    ::close(listen_fd_);
    listen_fd_ = -1;
    return false;
  }

  if (::bind(listen_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
    ::close(listen_fd_);
    listen_fd_ = -1;
    return false;
  }

  socklen_t len = sizeof(addr);
  if (::getsockname(listen_fd_, reinterpret_cast<sockaddr*>(&addr), &len) == 0) {
    bound_port_ = ntohs(addr.sin_port);
  }

  if (::listen(listen_fd_, 16) < 0) {
    ::close(listen_fd_);
    listen_fd_ = -1;
    return false;
  }

  running_.store(true);
  thread_ = std::thread(&control_server::run_loop, this);
  return true;
}

void control_server::stop()
{
  if (!running_.exchange(false)) {
    return;
  }
  if (listen_fd_ >= 0) {
    ::shutdown(listen_fd_, SHUT_RDWR);
    ::close(listen_fd_);
    listen_fd_ = -1;
  }
  if (thread_.joinable()) {
    thread_.join();
  }
}

void control_server::run_loop()
{
  while (running_.load()) {
    pollfd pfd{};
    pfd.fd     = listen_fd_;
    pfd.events = POLLIN;
    int rc     = ::poll(&pfd, 1, 50);
    if (rc <= 0 || !(pfd.revents & POLLIN)) {
      continue;
    }

    int client_fd = ::accept(listen_fd_, nullptr, nullptr);
    if (client_fd < 0) {
      continue;
    }

    timeval tv{};
    tv.tv_sec  = 1;
    tv.tv_usec = 0;
    ::setsockopt(client_fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    ::setsockopt(client_fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    std::string pending;
    char        buf[1024];
    while (running_.load()) {
      ssize_t n = ::recv(client_fd, buf, sizeof(buf), 0);
      if (n <= 0) {
        break;
      }
      pending.append(buf, static_cast<size_t>(n));
      size_t nl = 0;
      while ((nl = pending.find('\n')) != std::string::npos) {
        std::string line = pending.substr(0, nl);
        pending.erase(0, nl + 1);
        if (!line.empty() && line.back() == '\r') {
          line.pop_back();
        }
        if (line.empty()) {
          continue;
        }
        std::string resp = handler_ ? handler_(line) : R"({"ok":false,"error":"no handler"})";
        resp.push_back('\n');
        (void)::send(client_fd, resp.data(), resp.size(), MSG_NOSIGNAL);
      }
    }
    ::close(client_fd);
  }
}

} // namespace iab::rf_broker
