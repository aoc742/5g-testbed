// SPDX-License-Identifier: BSD-3-Clause
// CLI Entrypoint for Multi-Node ZMQ Virtual RF Broker (REQ-IAB-SIM-001)

#include "broker.hpp"

#include <csignal>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>

namespace {

std::atomic<bool> g_stop_requested{false};

void signal_handler(int)
{
  g_stop_requested.store(true);
}

void print_usage(const char* argv0)
{
  std::cout << "Usage: " << argv0 << " [options]\n"
            << "  --config <path>            Topology config file (node / link / bidir lines)\n"
            << "  --node <name,tx,rx>        Add node: name,tx_connect_addr,rx_bind_addr\n"
            << "  --bidir <a,b,atten_db>     Add bidirectional link with initial attenuation\n"
            << "  --block-samples <N>        IQ samples per mixing tick (default: 2880)\n"
            << "  --control-ip <ip>          TCP control bind IP (default: 0.0.0.0)\n"
            << "  --control-port <port>      TCP control port (default: 5555)\n";
}

std::vector<std::string> split_csv(const std::string& s)
{
  std::vector<std::string> out;
  std::stringstream        ss(s);
  std::string              item;
  while (std::getline(ss, item, ',')) {
    out.push_back(item);
  }
  return out;
}

bool load_config_file(const std::string& path, iab::rf_broker::broker_config& cfg)
{
  std::ifstream in(path);
  if (!in.is_open()) {
    std::cerr << "[zmq-rf-broker] Cannot open config file: " << path << "\n";
    return false;
  }
  std::string line;
  while (std::getline(in, line)) {
    auto hash = line.find('#');
    if (hash != std::string::npos) {
      line.erase(hash);
    }
    std::istringstream iss(line);
    std::string        kind;
    if (!(iss >> kind)) {
      continue;
    }
    if (kind == "node") {
      iab::rf_broker::node_config nc;
      if (!(iss >> nc.name >> nc.tx_connect_addr >> nc.rx_bind_addr)) {
        return false;
      }
      cfg.nodes.push_back(std::move(nc));
    } else if (kind == "link" || kind == "bidir") {
      std::string a, b;
      double      atten = 0.0;
      uint32_t    delay = 0;
      if (!(iss >> a >> b >> atten)) {
        return false;
      }
      if (iss >> delay) {
      }
      iab::rf_broker::link_params lp{atten, delay, false};
      cfg.initial_links.push_back({a, b, lp});
      if (kind == "bidir") {
        cfg.initial_links.push_back({b, a, lp});
      }
    } else if (kind == "block_samples") {
      iss >> cfg.block_samples;
    } else if (kind == "control_port") {
      iss >> cfg.control_port;
    }
  }
  return true;
}

} // namespace

int main(int argc, char** argv)
{
  iab::rf_broker::broker_config cfg;

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    if (arg == "-h" || arg == "--help") {
      print_usage(argv[0]);
      return 0;
    }
    if (arg == "--config" && i + 1 < argc) {
      if (!load_config_file(argv[++i], cfg)) {
        return 1;
      }
    } else if (arg == "--node" && i + 1 < argc) {
      auto parts = split_csv(argv[++i]);
      if (parts.size() != 3) {
        std::cerr << "Invalid --node format (expected name,tx_addr,rx_bind_addr)\n";
        return 1;
      }
      cfg.nodes.push_back({parts[0], parts[1], parts[2]});
    } else if (arg == "--bidir" && i + 1 < argc) {
      auto parts = split_csv(argv[++i]);
      if (parts.size() < 3) {
        std::cerr << "Invalid --bidir format (expected a,b,atten_db[,delay])\n";
        return 1;
      }
      iab::rf_broker::link_params lp;
      lp.atten_db      = std::stod(parts[2]);
      lp.delay_samples = (parts.size() >= 4) ? static_cast<uint32_t>(std::stoul(parts[3])) : 0;
      lp.muted         = false;
      cfg.initial_links.push_back({parts[0], parts[1], lp});
      cfg.initial_links.push_back({parts[1], parts[0], lp});
    } else if (arg == "--block-samples" && i + 1 < argc) {
      cfg.block_samples = std::stoul(argv[++i]);
    } else if (arg == "--control-ip" && i + 1 < argc) {
      cfg.control_bind_ip = argv[++i];
    } else if (arg == "--control-port" && i + 1 < argc) {
      cfg.control_port = static_cast<uint16_t>(std::stoul(argv[++i]));
    } else {
      std::cerr << "Unknown argument: " << arg << "\n";
      print_usage(argv[0]);
      return 1;
    }
  }

  if (cfg.nodes.size() < 2) {
    std::cerr << "[zmq-rf-broker] At least 2 nodes must be configured.\n";
    print_usage(argv[0]);
    return 1;
  }

  std::signal(SIGINT, signal_handler);
  std::signal(SIGTERM, signal_handler);

  iab::rf_broker::zmq_rf_broker broker(std::move(cfg));
  if (!broker.start()) {
    std::cerr << "[zmq-rf-broker] Failed to start broker.\n";
    return 1;
  }

  std::cout << "[zmq-rf-broker] Running (control TCP port " << broker.control_port() << ")...\n"
            << std::flush;

  while (!g_stop_requested.load()) {
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }

  std::cout << "[zmq-rf-broker] Shutting down...\n";
  broker.stop();
  return 0;
}
