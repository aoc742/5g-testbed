// SPDX-License-Identifier: BSD-3-Clause
// Unit & In-Process Integration Tests for Multi-Node ZMQ Virtual RF Broker (REQ-IAB-SIM-001)

#include "broker.hpp"
#include "channel_matrix.hpp"

#include <arpa/inet.h>
#include <gtest/gtest.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>
#include <zmq.h>

#include <chrono>
#include <cmath>
#include <string>
#include <thread>
#include <vector>

using namespace iab::rf_broker;

TEST(ChannelMatrixTest, LinearGainAndSilenceCutoff)
{
  link_params lp0{0.0, 0, false};
  EXPECT_NEAR(lp0.linear_gain(), 1.0f, 1e-6f);

  link_params lp6{6.0206, 0, false};
  EXPECT_NEAR(lp6.linear_gain(), 0.5f, 1e-4f);

  link_params lp20{20.0, 0, false};
  EXPECT_NEAR(lp20.linear_gain(), 0.1f, 1e-6f);

  link_params lp_muted{0.0, 0, true};
  EXPECT_FLOAT_EQ(lp_muted.linear_gain(), 0.0f);

  link_params lp_cutoff{120.0, 0, false};
  EXPECT_FLOAT_EQ(lp_cutoff.linear_gain(), 0.0f);
}

TEST(ChannelMatrixTest, MultiTransmitterSummingAndIsolation)
{
  channel_matrix mat({"donor_du", "iab_du_1", "iab_mt_2"});
  ASSERT_TRUE(mat.set_link("donor_du", "iab_mt_2", link_params{6.0206, 0, false})); // ~0.5x
  ASSERT_TRUE(mat.set_link("iab_du_1", "iab_mt_2", link_params{0.0, 0, false}));    // 1.0x

  std::vector<cf_t> tx0(4, cf_t{2.0f, -4.0f});
  std::vector<cf_t> tx1(4, cf_t{1.0f, 3.0f});
  std::vector<cf_t> rx0(4), rx1(4), rx2(4);

  std::vector<const cf_t*> tx_in  = {tx0.data(), tx1.data(), nullptr};
  std::vector<cf_t*>       rx_out = {rx0.data(), rx1.data(), rx2.data()};

  mat.mix_block(tx_in, rx_out, 4);

  for (size_t i = 0; i < 4; ++i) {
    // rx2 receives 0.5 * tx0 + 1.0 * tx1 = (1 + 1, -2 + 3) = (2, 1)
    EXPECT_NEAR(rx2[i].real(), 2.0f, 1e-3f);
    EXPECT_NEAR(rx2[i].imag(), 1.0f, 1e-3f);
    // rx0 and rx1 have no active incoming links -> silence
    EXPECT_FLOAT_EQ(rx0[i].real(), 0.0f);
    EXPECT_FLOAT_EQ(rx1[i].real(), 0.0f);
  }
}

TEST(ChannelMatrixTest, PropagationDelayShiftAccuracy)
{
  channel_matrix mat({"tx_a", "rx_b"}, 64);
  ASSERT_TRUE(mat.set_link("tx_a", "rx_b", link_params{0.0, 3, false}));

  std::vector<cf_t> tx(6);
  for (size_t i = 0; i < 6; ++i) {
    tx[i] = cf_t{static_cast<float>(i + 1), 0.0f};
  }
  std::vector<cf_t>        rx(6);
  std::vector<const cf_t*> tx_in  = {tx.data(), nullptr};
  std::vector<cf_t*>       rx_out = {nullptr, rx.data()};

  mat.mix_block(tx_in, rx_out, 6);
  // Delayed by 3 samples: [0, 0, 0, 1, 2, 3]
  EXPECT_FLOAT_EQ(rx[0].real(), 0.0f);
  EXPECT_FLOAT_EQ(rx[1].real(), 0.0f);
  EXPECT_FLOAT_EQ(rx[2].real(), 0.0f);
  EXPECT_FLOAT_EQ(rx[3].real(), 1.0f);
  EXPECT_FLOAT_EQ(rx[4].real(), 2.0f);
  EXPECT_FLOAT_EQ(rx[5].real(), 3.0f);
}

TEST(ChannelMatrixTest, JsonControlCommandsAndCutLink)
{
  channel_matrix mat({"donor_du", "iab_mt_1"});
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_bidir","a":"donor_du","b":"iab_mt_1","atten_db":20.0,"delay_samples":5})").find(R"("ok":true)"),
            std::string::npos);
  EXPECT_TRUE(mat.is_link_active(0, 1));
  EXPECT_TRUE(mat.is_link_active(1, 0));
  EXPECT_EQ(mat.get_link(0, 1).delay_samples, 5U);

  EXPECT_NE(mat.handle_json_command(R"({"cmd":"cut_link","a":"donor_du","b":"iab_mt_1"})").find(R"("ok":true)"),
            std::string::npos);
  EXPECT_FALSE(mat.is_link_active(0, 1));
  EXPECT_FALSE(mat.is_link_active(1, 0));

  EXPECT_NE(mat.handle_json_command(R"({"cmd":"status"})").find(R"("donor_du")"), std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"bogus"})").find(R"("ok":false)"), std::string::npos);
}

namespace {

std::string send_tcp_cmd(uint16_t port, const std::string& line)
{
  int fd = ::socket(AF_INET, SOCK_STREAM, 0);
  if (fd < 0) {
    return "";
  }
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port   = htons(port);
  ::inet_pton(AF_INET, "127.0.0.1", &addr.sin_addr);
  if (::connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
    ::close(fd);
    return "";
  }
  std::string payload = line + "\n";
  (void)::send(fd, payload.data(), payload.size(), 0);
  std::string resp;
  char        buf[1024]{};
  while (resp.find('\n') == std::string::npos) {
    ssize_t n = ::recv(fd, buf, sizeof(buf), 0);
    if (n <= 0) {
      break;
    }
    resp.append(buf, static_cast<size_t>(n));
  }
  ::close(fd);
  return resp;
}

} // namespace

TEST(ZmqRfBrokerIntegrationTest, DynamicTwoParentSwitchAndLinkCutOverLiveZmq)
{
  broker_config cfg;
  cfg.block_samples   = 64;
  cfg.poll_timeout_ms = 5;
  cfg.control_bind_ip = "127.0.0.1";
  cfg.control_port    = 0; // ephemeral port
  cfg.nodes           = {
      {"du_a", "tcp://127.0.0.1:15601", "tcp://127.0.0.1:15611"},
      {"du_b", "tcp://127.0.0.1:15602", "tcp://127.0.0.1:15612"},
      {"mt_1", "tcp://127.0.0.1:15603", "tcp://127.0.0.1:15613"},
  };
  // Initially MT hears only DU_A (0 dB); DU_B is isolated.
  cfg.initial_links = {
      {"du_a", "mt_1", link_params{0.0, 0, false}},
      {"mt_1", "du_a", link_params{0.0, 0, false}},
  };

  void* ctx = ::zmq_ctx_new();
  ASSERT_NE(ctx, nullptr);

  // Emulate 3 nodes' TX (ZMQ_REP bound) and RX (ZMQ_REQ connected to broker).
  void* du_a_tx = ::zmq_socket(ctx, ZMQ_REP);
  void* du_b_tx = ::zmq_socket(ctx, ZMQ_REP);
  void* mt_1_tx = ::zmq_socket(ctx, ZMQ_REP);
  int   linger  = 0;
  int   timeout = 2000;
  for (void* s : {du_a_tx, du_b_tx, mt_1_tx}) {
    ::zmq_setsockopt(s, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(s, ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(s, ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
  }
  ASSERT_EQ(::zmq_bind(du_a_tx, "tcp://127.0.0.1:15601"), 0);
  ASSERT_EQ(::zmq_bind(du_b_tx, "tcp://127.0.0.1:15602"), 0);
  ASSERT_EQ(::zmq_bind(mt_1_tx, "tcp://127.0.0.1:15603"), 0);

  zmq_rf_broker broker(cfg);
  ASSERT_TRUE(broker.start());
  ASSERT_GT(broker.control_port(), 0);

  void* du_a_rx = ::zmq_socket(ctx, ZMQ_REQ);
  void* du_b_rx = ::zmq_socket(ctx, ZMQ_REQ);
  void* mt_1_rx = ::zmq_socket(ctx, ZMQ_REQ);
  for (void* s : {du_a_rx, du_b_rx, mt_1_rx}) {
    ::zmq_setsockopt(s, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(s, ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(s, ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
  }
  ASSERT_EQ(::zmq_connect(du_a_rx, "tcp://127.0.0.1:15611"), 0);
  ASSERT_EQ(::zmq_connect(du_b_rx, "tcp://127.0.0.1:15612"), 0);
  ASSERT_EQ(::zmq_connect(mt_1_rx, "tcp://127.0.0.1:15613"), 0);

  // Separate initial attach from lockstep stepping so all 3 nodes are attached
  // before the first measured mixing tick.
  {
    std::vector<cf_t> warmup_tx(64, cf_t{0.0f, 0.0f});
    uint8_t           dummy = 0;
    for (void* s : {du_a_tx, du_b_tx, mt_1_tx}) {
      ASSERT_EQ(::zmq_recv(s, &dummy, 1, 0), 1);
      ASSERT_EQ(::zmq_send(s, warmup_tx.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    }
  }

  bool all_attached = false;
  for (int attempt = 0; attempt < 200; ++attempt) {
    std::string st = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
    if (st.find(R"("name":"du_a","attached":true)") != std::string::npos &&
        st.find(R"("name":"du_b","attached":true)") != std::string::npos &&
        st.find(R"("name":"mt_1","attached":true)") != std::string::npos) {
      all_attached = true;
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
  }
  ASSERT_TRUE(all_attached);

  {
    uint8_t           req = 0;
    std::vector<cf_t> warmup_rx(64);
    for (void* s : {du_a_rx, du_b_rx, mt_1_rx}) {
      ASSERT_EQ(::zmq_send(s, &req, 1, 0), 1);
    }
    for (void* s : {du_a_rx, du_b_rx, mt_1_rx}) {
      ASSERT_EQ(::zmq_recv(s, warmup_rx.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    }
  }

  // Helper: perform one lockstep exchange across all 3 nodes.
  auto step_once = [&](cf_t sig_a, cf_t sig_b, cf_t sig_mt) -> std::vector<cf_t> {
    std::vector<cf_t> buf_a(64, sig_a), buf_b(64, sig_b), buf_mt(64, sig_mt);
    uint8_t           req   = 0;
    uint8_t           dummy = 0;

    // Answer broker's TX pull requests from all 3 nodes before sending RX requests.
    EXPECT_EQ(::zmq_recv(du_a_tx, &dummy, 1, 0), 1);
    EXPECT_EQ(::zmq_send(du_a_tx, buf_a.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    EXPECT_EQ(::zmq_recv(du_b_tx, &dummy, 1, 0), 1);
    EXPECT_EQ(::zmq_send(du_b_tx, buf_b.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    EXPECT_EQ(::zmq_recv(mt_1_tx, &dummy, 1, 0), 1);
    EXPECT_EQ(::zmq_send(mt_1_tx, buf_mt.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));

    // Send RX requests to broker from all 3 nodes.
    EXPECT_EQ(::zmq_send(du_a_rx, &req, 1, 0), 1);
    EXPECT_EQ(::zmq_send(du_b_rx, &req, 1, 0), 1);
    EXPECT_EQ(::zmq_send(mt_1_rx, &req, 1, 0), 1);

    // Receive mixed RX frames.
    std::vector<cf_t> rx_a(64), rx_b(64), rx_mt(64);
    EXPECT_EQ(::zmq_recv(du_a_rx, rx_a.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    EXPECT_EQ(::zmq_recv(du_b_rx, rx_b.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    EXPECT_EQ(::zmq_recv(mt_1_rx, rx_mt.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    return rx_mt;
  };

  // 1. Initially MT hears only DU_A (1.0 + 0j).
  auto rx1 = step_once(cf_t{1.0f, 0.0f}, cf_t{5.0f, 0.0f}, cf_t{0.2f, 0.0f});
  EXPECT_NEAR(rx1[0].real(), 1.0f, 1e-4f);

  // 2. Dynamically switch MT from DU_A to DU_B via live TCP JSON control API!
  auto resp1 = send_tcp_cmd(broker.control_port(), R"({"cmd":"cut_link","a":"du_a","b":"mt_1"})");
  EXPECT_NE(resp1.find(R"("ok":true)"), std::string::npos);
  auto resp2 = send_tcp_cmd(broker.control_port(), R"({"cmd":"set_bidir","a":"du_b","b":"mt_1","atten_db":0.0})");
  EXPECT_NE(resp2.find(R"("ok":true)"), std::string::npos);

  auto rx2 = step_once(cf_t{1.0f, 0.0f}, cf_t{5.0f, 0.0f}, cf_t{0.2f, 0.0f});
  EXPECT_NEAR(rx2[0].real(), 5.0f, 1e-4f);

  // 3. Inject BH RLF (cut DU_B too) -> MT receives pure silence without deadlocking!
  auto resp3 = send_tcp_cmd(broker.control_port(), R"({"cmd":"cut_link","a":"du_b","b":"mt_1"})");
  EXPECT_NE(resp3.find(R"("ok":true)"), std::string::npos);

  auto rx3 = step_once(cf_t{1.0f, 0.0f}, cf_t{5.0f, 0.0f}, cf_t{0.2f, 0.0f});
  EXPECT_FLOAT_EQ(rx3[0].real(), 0.0f);

  broker.stop();
  for (void* s : {du_a_tx, du_b_tx, mt_1_tx, du_a_rx, du_b_rx, mt_1_rx}) {
    ::zmq_close(s);
  }
  ::zmq_ctx_term(ctx);
}

TEST(ZmqRfBrokerIntegrationTest, UnattachedRxPeerPreservesAttachedTxRxParity)
{
  broker_config cfg;
  cfg.block_samples   = 64;
  cfg.poll_timeout_ms = 5;
  cfg.control_bind_ip = "127.0.0.1";
  cfg.control_port    = 0;
  cfg.nodes           = {
      {"du", "tcp://127.0.0.1:15621", "tcp://127.0.0.1:15631"},
      {"ue", "tcp://127.0.0.1:15622", "tcp://127.0.0.1:15632"},
  };
  cfg.initial_links = {
      {"du", "ue", link_params{0.0, 0, false}},
      {"ue", "du", link_params{0.0, 0, false}},
  };

  void* ctx = ::zmq_ctx_new();
  ASSERT_NE(ctx, nullptr);

  void* du_tx   = ::zmq_socket(ctx, ZMQ_REP);
  void* ue_tx   = ::zmq_socket(ctx, ZMQ_REP);
  int   linger  = 0;
  int   timeout = 2000;
  for (void* s : {du_tx, ue_tx}) {
    ::zmq_setsockopt(s, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(s, ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(s, ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
  }
  ASSERT_EQ(::zmq_bind(du_tx, "tcp://127.0.0.1:15621"), 0);
  ASSERT_EQ(::zmq_bind(ue_tx, "tcp://127.0.0.1:15622"), 0);

  zmq_rf_broker broker(cfg);
  ASSERT_TRUE(broker.start());
  ASSERT_GT(broker.control_port(), 0);

  void* du_rx = ::zmq_socket(ctx, ZMQ_REQ);
  void* ue_rx = ::zmq_socket(ctx, ZMQ_REQ);
  for (void* s : {du_rx, ue_rx}) {
    ::zmq_setsockopt(s, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(s, ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(s, ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
  }
  ASSERT_EQ(::zmq_connect(du_rx, "tcp://127.0.0.1:15631"), 0);
  ASSERT_EQ(::zmq_connect(ue_rx, "tcp://127.0.0.1:15632"), 0);

  // 1. Attach DU on TX and confirm an unattached UE polling RX cannot advance DU's TX clock
  //    before DU submits its matching RX request.
  uint8_t           req   = 0;
  uint8_t           dummy = 0;
  std::vector<cf_t> du_buf(64, cf_t{1.25f, 0.0f});
  ASSERT_EQ(::zmq_recv(du_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(du_tx, du_buf.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));

  bool du_attached = false;
  for (int attempt = 0; attempt < 200; ++attempt) {
    std::string st = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
    if (st.find(R"("name":"du","attached":true)") != std::string::npos) {
      du_attached = true;
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
  }
  ASSERT_TRUE(du_attached);

  // Unattached UE sends an RX request while DU has TX buffered but has NOT sent RX yet.
  ASSERT_EQ(::zmq_send(ue_rx, &req, 1, 0), 1);
  std::this_thread::sleep_for(std::chrono::milliseconds(30));

  std::string st_before = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
  EXPECT_NE(st_before.find(R"("name":"du","attached":true,"tx_blocks":0,"rx_blocks":0)"), std::string::npos)
      << "status: " << st_before;
  EXPECT_NE(st_before.find(R"("name":"ue","attached":false,"tx_blocks":0,"rx_blocks":0)"), std::string::npos)
      << "status: " << st_before;

  // Now DU sends its matching RX request -> tick 1 completes for DU while unattached UE
  // stays at rx_blocks == 0 (no premature RX prefetch skew!).
  std::vector<cf_t> rx_du(64), rx_ue(64);
  ASSERT_EQ(::zmq_send(du_rx, &req, 1, 0), 1);
  ASSERT_EQ(::zmq_recv(du_rx, rx_du.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  EXPECT_FLOAT_EQ(rx_du[0].real(), 0.0f);

  // 2. Run 4 more ticks for DU while UE remains unattached with ue_rx latched.
  for (int tick = 0; tick < 4; ++tick) {
    ASSERT_EQ(::zmq_recv(du_tx, &dummy, 1, 0), 1);
    ASSERT_EQ(::zmq_send(du_tx, du_buf.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    ASSERT_EQ(::zmq_send(du_rx, &req, 1, 0), 1);
    ASSERT_EQ(::zmq_recv(du_rx, rx_du.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  }

  std::string st_mid = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
  EXPECT_NE(st_mid.find(R"("name":"du","attached":true,"tx_blocks":5,"rx_blocks":5)"), std::string::npos)
      << "status: " << st_mid;
  EXPECT_NE(st_mid.find(R"("name":"ue","attached":false,"tx_blocks":0,"rx_blocks":0)"), std::string::npos)
      << "status: " << st_mid;

  // 3. Partial UE TX (< block_samples) must NOT prematurely attach UE or release RX;
  //    completing >= block_samples attaches UE.
  std::vector<cf_t> half_ue(32, cf_t{2.5f, 0.0f});
  ASSERT_EQ(::zmq_recv(ue_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(ue_tx, half_ue.data(), 32 * sizeof(cf_t), 0), static_cast<int>(32 * sizeof(cf_t)));
  std::this_thread::sleep_for(std::chrono::milliseconds(20));
  std::string st_partial = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
  EXPECT_NE(st_partial.find(R"("name":"ue","attached":false,"tx_blocks":0,"rx_blocks":0)"), std::string::npos)
      << "status: " << st_partial;

  ASSERT_EQ(::zmq_recv(ue_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(ue_tx, half_ue.data(), 32 * sizeof(cf_t), 0), static_cast<int>(32 * sizeof(cf_t)));
  bool ue_attached = false;
  for (int attempt = 0; attempt < 200; ++attempt) {
    std::string st = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
    if (st.find(R"("name":"ue","attached":true)") != std::string::npos) {
      ue_attached = true;
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
  }
  ASSERT_TRUE(ue_attached);

  // 4. Drain the initial full-block lockstep tick (UE's 32+32 TX samples and latched ue_rx
  //    from Step 1 are already waiting) and 2 more full ticks -> zero TX/RX skew on both nodes!
  std::vector<cf_t> du_sig(64, cf_t{3.0f, 0.0f});
  std::vector<cf_t> ue_sig(64, cf_t{2.5f, 0.0f});
  ASSERT_EQ(::zmq_recv(du_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(du_tx, du_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  ASSERT_EQ(::zmq_send(du_rx, &req, 1, 0), 1);
  ASSERT_EQ(::zmq_recv(du_rx, rx_du.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  ASSERT_EQ(::zmq_recv(ue_rx, rx_ue.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  EXPECT_NEAR(rx_du[0].real(), 2.5f, 1e-4f);
  EXPECT_NEAR(rx_ue[0].real(), 3.0f, 1e-4f);

  for (int tick = 0; tick < 2; ++tick) {
    ASSERT_EQ(::zmq_recv(du_tx, &dummy, 1, 0), 1);
    ASSERT_EQ(::zmq_send(du_tx, du_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    ASSERT_EQ(::zmq_recv(ue_tx, &dummy, 1, 0), 1);
    ASSERT_EQ(::zmq_send(ue_tx, ue_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    ASSERT_EQ(::zmq_send(du_rx, &req, 1, 0), 1);
    ASSERT_EQ(::zmq_send(ue_rx, &req, 1, 0), 1);
    ASSERT_EQ(::zmq_recv(du_rx, rx_du.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    ASSERT_EQ(::zmq_recv(ue_rx, rx_ue.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    EXPECT_NEAR(rx_du[0].real(), 2.5f, 1e-4f);
    EXPECT_NEAR(rx_ue[0].real(), 3.0f, 1e-4f);
  }

  std::string st_final = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
  EXPECT_NE(st_final.find(R"("name":"du","attached":true,"tx_blocks":8,"rx_blocks":8)"), std::string::npos)
      << "status: " << st_final;
  EXPECT_NE(st_final.find(R"("name":"ue","attached":true,"tx_blocks":3,"rx_blocks":3)"), std::string::npos)
      << "status: " << st_final;

  broker.stop();
  for (void* s : {du_tx, ue_tx, du_rx, ue_rx}) {
    ::zmq_close(s);
  }
  ::zmq_ctx_term(ctx);
}

TEST(ZmqRfBrokerIntegrationTest, AttachedNodeWithBufferedTxAndMissingRxDetachesWithoutDeadlock)
{
  broker_config cfg;
  cfg.block_samples   = 64;
  cfg.poll_timeout_ms = 2; // 200 idle polls ~= 0.4s
  cfg.control_bind_ip = "127.0.0.1";
  cfg.control_port    = 0;
  cfg.nodes           = {
      {"du", "tcp://127.0.0.1:15641", "tcp://127.0.0.1:15651"},
      {"ue", "tcp://127.0.0.1:15642", "tcp://127.0.0.1:15652"},
  };
  cfg.initial_links = {
      {"du", "ue", link_params{0.0, 0, false}},
      {"ue", "du", link_params{0.0, 0, false}},
  };

  void* ctx = ::zmq_ctx_new();
  ASSERT_NE(ctx, nullptr);

  void* du_tx   = ::zmq_socket(ctx, ZMQ_REP);
  void* ue_tx   = ::zmq_socket(ctx, ZMQ_REP);
  int   linger  = 0;
  int   timeout = 3000;
  for (void* s : {du_tx, ue_tx}) {
    ::zmq_setsockopt(s, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(s, ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(s, ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
  }
  ASSERT_EQ(::zmq_bind(du_tx, "tcp://127.0.0.1:15641"), 0);
  ASSERT_EQ(::zmq_bind(ue_tx, "tcp://127.0.0.1:15642"), 0);

  zmq_rf_broker broker(cfg);
  ASSERT_TRUE(broker.start());
  ASSERT_GT(broker.control_port(), 0);

  void* du_rx = ::zmq_socket(ctx, ZMQ_REQ);
  void* ue_rx = ::zmq_socket(ctx, ZMQ_REQ);
  for (void* s : {du_rx, ue_rx}) {
    ::zmq_setsockopt(s, ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(s, ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(s, ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
  }
  ASSERT_EQ(::zmq_connect(du_rx, "tcp://127.0.0.1:15651"), 0);
  ASSERT_EQ(::zmq_connect(ue_rx, "tcp://127.0.0.1:15652"), 0);

  uint8_t           req   = 0;
  uint8_t           dummy = 0;
  std::vector<cf_t> du_sig(64, cf_t{1.0f, 0.0f});
  std::vector<cf_t> ue_sig(64, cf_t{2.0f, 0.0f});
  std::vector<cf_t> rx_du(64), rx_ue(64);

  // 1. Attach both DU and UE and complete one normal lockstep tick.
  ASSERT_EQ(::zmq_recv(du_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(du_tx, du_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  ASSERT_EQ(::zmq_recv(ue_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(ue_tx, ue_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));

  ASSERT_EQ(::zmq_send(du_rx, &req, 1, 0), 1);
  ASSERT_EQ(::zmq_send(ue_rx, &req, 1, 0), 1);
  ASSERT_EQ(::zmq_recv(du_rx, rx_du.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  ASSERT_EQ(::zmq_recv(ue_rx, rx_ue.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  EXPECT_NEAR(rx_du[0].real(), 2.0f, 1e-4f);
  EXPECT_NEAR(rx_ue[0].real(), 1.0f, 1e-4f);

  // 2. Both DU and UE buffer >= block_samples TX, but UE stops sending RX requests (!rx_req_pending).
  ASSERT_EQ(::zmq_recv(du_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(du_tx, du_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  ASSERT_EQ(::zmq_recv(ue_tx, &dummy, 1, 0), 1);
  ASSERT_EQ(::zmq_send(ue_tx, ue_sig.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));

  ASSERT_EQ(::zmq_send(du_rx, &req, 1, 0), 1);
  // UE must detach after DETACH_IDLE_POLLS (~0.4s) so DU's RX completes instead of deadlocking.
  ASSERT_EQ(::zmq_recv(du_rx, rx_du.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
  EXPECT_FLOAT_EQ(rx_du[0].real(), 0.0f);

  std::string st = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
  EXPECT_NE(st.find(R"("name":"du","attached":true,"tx_blocks":2,"rx_blocks":2)"), std::string::npos)
      << "status: " << st;
  EXPECT_NE(st.find(R"("name":"ue","attached":false,"tx_blocks":1,"rx_blocks":1)"), std::string::npos)
      << "status: " << st;

  broker.stop();
  for (void* s : {du_tx, ue_tx, du_rx, ue_rx}) {
    ::zmq_close(s);
  }
  ::zmq_ctx_term(ctx);
}

TEST(ChannelMatrixTest, HalfDuplexAuditTracksTddIsolationAndCollisions)
{
  channel_matrix mat({"donor_du", "iab_mt_1", "iab_du_1", "access_ue_1"});
  ASSERT_TRUE(mat.set_bidir("donor_du", "iab_mt_1", link_params{0.0, 0, false}));
  ASSERT_TRUE(mat.set_bidir("iab_du_1", "access_ue_1", link_params{0.0, 0, false}));

  // Disabled by default: status omits half_duplex_audit section.
  std::string st_off = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_EQ(st_off.find("half_duplex_audit"), std::string::npos);

  // Invalid pair is rejected.
  std::string bad_pair =
      mat.handle_json_command(R"({"cmd":"half_duplex_audit","enabled":true,"pair_a":"iab_mt_1","pair_b":"unknown"})");
  EXPECT_NE(bad_pair.find(R"("ok":false)"), std::string::npos);

  // Enable half_duplex_audit for colocated pair (iab_mt_1, iab_du_1).
  std::string en = mat.handle_json_command(
      R"({"cmd":"half_duplex_audit","enabled":true,"pair_a":"iab_mt_1","pair_b":"iab_du_1","threshold":1e-6,"reset":true})");
  EXPECT_NE(en.find(R"("ok":true)"), std::string::npos);
  EXPECT_NE(en.find(R"("enabled":true)"), std::string::npos);

  std::vector<cf_t> active(8, cf_t{0.5f, 0.0f});
  std::vector<cf_t> silent(8, cf_t{0.0f, 0.0f});
  std::vector<cf_t> rx0(8), rx1(8), rx2(8), rx3(8);
  std::vector<cf_t*> rx_out = {rx0.data(), rx1.data(), rx2.data(), rx3.data()};

  // Block 1 (Half-Frame 0 BH DL): donor_du TX active -> iab_mt_1 RX active; iab_du_1 silent.
  mat.mix_block({active.data(), silent.data(), silent.data(), silent.data()}, rx_out, 8);

  // Block 2 (Half-Frame 1 Access DL): iab_du_1 TX active -> access_ue_1 RX active; BH silent.
  mat.mix_block({silent.data(), silent.data(), active.data(), silent.data()}, rx_out, 8);

  std::string clean_rep = mat.handle_json_command(R"({"cmd":"half_duplex_audit"})");
  EXPECT_NE(clean_rep.find(R"("audited_blocks":2)"), std::string::npos) << clean_rep;
  EXPECT_NE(clean_rep.find(R"("name":"iab_mt_1","tx_active_blocks":0,"rx_active_blocks":1,"tx_rx_overlap_blocks":0)"),
            std::string::npos)
      << clean_rep;
  EXPECT_NE(clean_rep.find(R"("name":"iab_du_1","tx_active_blocks":1,"rx_active_blocks":0,"tx_rx_overlap_blocks":0)"),
            std::string::npos)
      << clean_rep;
  EXPECT_NE(clean_rep.find(R"("a":"iab_mt_1","b":"iab_du_1","collision_blocks":0)"), std::string::npos) << clean_rep;

  // Block 3 (Violation): donor_du TX -> iab_mt_1 RX active AT SAME TIME as iab_du_1 TX active!
  mat.mix_block({active.data(), silent.data(), active.data(), silent.data()}, rx_out, 8);

  // Block 4 (Violation): iab_mt_1 TX active AT SAME TIME as iab_du_1 TX active!
  mat.mix_block({silent.data(), active.data(), active.data(), silent.data()}, rx_out, 8);

  std::string st_on = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_NE(st_on.find(R"("half_duplex_audit":)"), std::string::npos) << st_on;
  EXPECT_NE(st_on.find(R"("audited_blocks":4)"), std::string::npos) << st_on;
  EXPECT_NE(st_on.find(
                R"("a":"iab_mt_1","b":"iab_du_1","collision_blocks":2,"a_tx_b_tx_blocks":1,"a_tx_b_rx_blocks":0,"a_rx_b_tx_blocks":1,"a_rx_b_rx_blocks":0)"),
            std::string::npos)
      << st_on;

  // Reset zeroes counters while keeping audit enabled.
  std::string rst = mat.handle_json_command(R"({"cmd":"half_duplex_audit","reset":true})");
  EXPECT_NE(rst.find(R"("audited_blocks":0)"), std::string::npos) << rst;
  EXPECT_NE(rst.find(R"("collision_blocks":0)"), std::string::npos) << rst;
}

TEST(ChannelMatrixTest, DualParentNrdcTripletHalfDuplexAuditAndCutLinkNextBlockTiming)
{
  channel_matrix mat({"donor_du_1", "donor_du_2", "iab_mt_1_mcg", "iab_mt_1_scg", "iab_du_1", "access_ue_1"});
  ASSERT_TRUE(mat.set_bidir("donor_du_1", "iab_mt_1_mcg", link_params{0.0, 0, false}));
  ASSERT_TRUE(mat.set_bidir("donor_du_2", "iab_mt_1_scg", link_params{0.0, 0, false}));
  ASSERT_TRUE(mat.set_bidir("iab_du_1", "access_ue_1", link_params{0.0, 0, false}));

  // Reject invalid group with duplicate or unknown node.
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"half_duplex_audit","enabled":true,"nodes":["iab_mt_1_mcg","iab_mt_1_mcg"]})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"half_duplex_audit","enabled":true,"pair_a":"iab_mt_1_mcg","pair_b":"iab_mt_1_scg","pair_c":"bogus"})")
                .find(R"("ok":false)"),
            std::string::npos);

  // Register triplet (iab_mt_1_mcg, iab_mt_1_scg, iab_du_1) via JSON nodes array.
  std::string en = mat.handle_json_command(
      R"({"cmd":"half_duplex_audit","enabled":true,"nodes":["iab_mt_1_mcg","iab_mt_1_scg","iab_du_1"],"threshold":1e-6,"reset":true})");
  EXPECT_NE(en.find(R"("ok":true)"), std::string::npos) << en;
  EXPECT_NE(en.find(R"("nodes":["iab_mt_1_mcg","iab_mt_1_scg","iab_du_1"])"), std::string::npos) << en;

  std::vector<cf_t> active(8, cf_t{0.5f, 0.0f});
  std::vector<cf_t> silent(8, cf_t{0.0f, 0.0f});
  std::vector<cf_t> rx0(8), rx1(8), rx2(8), rx3(8), rx4(8), rx5(8);
  std::vector<cf_t*> rx_out = {rx0.data(), rx1.data(), rx2.data(), rx3.data(), rx4.data(), rx5.data()};

  // Block 1: Only MCG active (donor_du_1 -> iab_mt_1_mcg).
  mat.mix_block({active.data(), silent.data(), silent.data(), silent.data(), silent.data(), silent.data()}, rx_out, 8);
  EXPECT_NEAR(rx2[0].real(), 0.5f, 1e-4f);
  EXPECT_FLOAT_EQ(rx3[0].real(), 0.0f);

  // Block 2: Only SCG active (donor_du_2 -> iab_mt_1_scg).
  mat.mix_block({silent.data(), active.data(), silent.data(), silent.data(), silent.data(), silent.data()}, rx_out, 8);
  EXPECT_NEAR(rx3[0].real(), 0.5f, 1e-4f);

  // Block 3: Only IAB-DU active (iab_du_1 -> access_ue_1).
  mat.mix_block({silent.data(), silent.data(), silent.data(), silent.data(), active.data(), silent.data()}, rx_out, 8);
  EXPECT_NEAR(rx5[0].real(), 0.5f, 1e-4f);

  std::string clean_rep = mat.handle_json_command(R"({"cmd":"half_duplex_audit"})");
  EXPECT_NE(clean_rep.find(R"("collision_blocks":0,"simultaneous_tx_blocks":0,"tx_rx_conflict_blocks":0)"),
            std::string::npos)
      << clean_rep;

  // Block 4: Simultaneous MCG TX + SCG TX (2 TX active in triplet).
  mat.mix_block({silent.data(), silent.data(), active.data(), active.data(), silent.data(), silent.data()}, rx_out, 8);
  // Block 5: MCG RX active while IAB-DU TX active (TX/RX conflict in triplet).
  mat.mix_block({active.data(), silent.data(), silent.data(), silent.data(), active.data(), silent.data()}, rx_out, 8);

  std::string viol_rep = mat.handle_json_command(R"({"cmd":"half_duplex_audit"})");
  EXPECT_NE(viol_rep.find(R"("collision_blocks":2,"simultaneous_tx_blocks":1,"tx_rx_conflict_blocks":2)"),
            std::string::npos)
      << viol_rep;

  // Verify deterministic next-block cut_link timing & timestamp logging.
  std::string cut_resp = mat.handle_json_command(R"({"cmd":"cut_link","a":"donor_du_1","b":"iab_mt_1_mcg"})");
  EXPECT_NE(cut_resp.find(R"("ok":true)"), std::string::npos) << cut_resp;
  EXPECT_NE(cut_resp.find(R"("ts_epoch_ns":)"), std::string::npos) << cut_resp;
  EXPECT_NE(cut_resp.find(R"("block_before_cut":5)"), std::string::npos) << cut_resp;
  EXPECT_NE(cut_resp.find(R"("effective_next_block":6)"), std::string::npos) << cut_resp;

  // Very next mix_block (block 6) immediately sees silence on iab_mt_1_mcg while SCG remains active!
  mat.mix_block({active.data(), active.data(), silent.data(), silent.data(), silent.data(), silent.data()}, rx_out, 8);
  EXPECT_FLOAT_EQ(rx2[0].real(), 0.0f);
  EXPECT_NEAR(rx3[0].real(), 0.5f, 1e-4f);

  std::string st_after = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_NE(st_after.find(R"("mix_blocks":6)"), std::string::npos) << st_after;
  EXPECT_NE(st_after.find(R"("effective_block":6,"applied":true)"), std::string::npos) << st_after;
}

TEST(ZmqRfBrokerIntegrationTest, NrdcSixNodeDualParentIsolationAndSubTickCutLink)
{
  broker_config cfg;
  cfg.block_samples   = 64;
  cfg.poll_timeout_ms = 5;
  cfg.control_bind_ip = "127.0.0.1";
  cfg.control_port    = 0;
  cfg.nodes           = {
      {"donor_du_1", "tcp://127.0.0.1:15661", "tcp://127.0.0.1:15671"},
      {"donor_du_2", "tcp://127.0.0.1:15662", "tcp://127.0.0.1:15672"},
      {"iab_mt_1_mcg", "tcp://127.0.0.1:15663", "tcp://127.0.0.1:15673"},
      {"iab_mt_1_scg", "tcp://127.0.0.1:15664", "tcp://127.0.0.1:15674"},
      {"iab_du_1", "tcp://127.0.0.1:15665", "tcp://127.0.0.1:15675"},
      {"access_ue_1", "tcp://127.0.0.1:15666", "tcp://127.0.0.1:15676"},
  };
  cfg.initial_links = {
      {"donor_du_1", "iab_mt_1_mcg", link_params{0.0, 0, false}},
      {"iab_mt_1_mcg", "donor_du_1", link_params{0.0, 0, false}},
      {"donor_du_2", "iab_mt_1_scg", link_params{0.0, 0, false}},
      {"iab_mt_1_scg", "donor_du_2", link_params{0.0, 0, false}},
      {"iab_du_1", "access_ue_1", link_params{0.0, 0, false}},
      {"access_ue_1", "iab_du_1", link_params{0.0, 0, false}},
  };

  void* ctx = ::zmq_ctx_new();
  ASSERT_NE(ctx, nullptr);

  constexpr size_t kNodes = 6;
  const char*      tx_addrs[kNodes] = {
      "tcp://127.0.0.1:15661",
      "tcp://127.0.0.1:15662",
      "tcp://127.0.0.1:15663",
      "tcp://127.0.0.1:15664",
      "tcp://127.0.0.1:15665",
      "tcp://127.0.0.1:15666",
  };
  const char* rx_addrs[kNodes] = {
      "tcp://127.0.0.1:15671",
      "tcp://127.0.0.1:15672",
      "tcp://127.0.0.1:15673",
      "tcp://127.0.0.1:15674",
      "tcp://127.0.0.1:15675",
      "tcp://127.0.0.1:15676",
  };

  void* tx_socks[kNodes]{};
  void* rx_socks[kNodes]{};
  int   linger  = 0;
  int   timeout = 3000;
  for (size_t i = 0; i < kNodes; ++i) {
    tx_socks[i] = ::zmq_socket(ctx, ZMQ_REP);
    ::zmq_setsockopt(tx_socks[i], ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(tx_socks[i], ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(tx_socks[i], ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
    ASSERT_EQ(::zmq_bind(tx_socks[i], tx_addrs[i]), 0);
  }

  zmq_rf_broker broker(cfg);
  ASSERT_TRUE(broker.start());
  ASSERT_GT(broker.control_port(), 0);

  for (size_t i = 0; i < kNodes; ++i) {
    rx_socks[i] = ::zmq_socket(ctx, ZMQ_REQ);
    ::zmq_setsockopt(rx_socks[i], ZMQ_LINGER, &linger, sizeof(linger));
    ::zmq_setsockopt(rx_socks[i], ZMQ_RCVTIMEO, &timeout, sizeof(timeout));
    ::zmq_setsockopt(rx_socks[i], ZMQ_SNDTIMEO, &timeout, sizeof(timeout));
    ASSERT_EQ(::zmq_connect(rx_socks[i], rx_addrs[i]), 0);
  }

  // Attach all 6 nodes cleanly.
  {
    std::vector<cf_t> zero_blk(64, cf_t{0.0f, 0.0f});
    uint8_t           dummy = 0;
    for (size_t i = 0; i < kNodes; ++i) {
      ASSERT_EQ(::zmq_recv(tx_socks[i], &dummy, 1, 0), 1);
      ASSERT_EQ(::zmq_send(tx_socks[i], zero_blk.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    }
    bool all_attached = false;
    for (int attempt = 0; attempt < 200; ++attempt) {
      std::string st = send_tcp_cmd(broker.control_port(), R"({"cmd":"status"})");
      if (st.find(R"("name":"donor_du_1","attached":true)") != std::string::npos &&
          st.find(R"("name":"donor_du_2","attached":true)") != std::string::npos &&
          st.find(R"("name":"iab_mt_1_mcg","attached":true)") != std::string::npos &&
          st.find(R"("name":"iab_mt_1_scg","attached":true)") != std::string::npos &&
          st.find(R"("name":"iab_du_1","attached":true)") != std::string::npos &&
          st.find(R"("name":"access_ue_1","attached":true)") != std::string::npos) {
        all_attached = true;
        break;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    ASSERT_TRUE(all_attached);

    uint8_t           req = 0;
    std::vector<cf_t> rx_blk(64);
    for (size_t i = 0; i < kNodes; ++i) {
      ASSERT_EQ(::zmq_send(rx_socks[i], &req, 1, 0), 1);
    }
    for (size_t i = 0; i < kNodes; ++i) {
      ASSERT_EQ(::zmq_recv(rx_socks[i], rx_blk.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    }
  }

  auto step_all = [&]() -> std::vector<float> {
    const float tx_vals[kNodes] = {1.0f, 2.0f, 3.0f, 4.0f, 5.0f, 6.0f};
    uint8_t     dummy           = 0;
    uint8_t     req             = 0;
    for (size_t i = 0; i < kNodes; ++i) {
      std::vector<cf_t> buf(64, cf_t{tx_vals[i], 0.0f});
      EXPECT_EQ(::zmq_recv(tx_socks[i], &dummy, 1, 0), 1);
      EXPECT_EQ(::zmq_send(tx_socks[i], buf.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
    }
    for (size_t i = 0; i < kNodes; ++i) {
      EXPECT_EQ(::zmq_send(rx_socks[i], &req, 1, 0), 1);
    }
    std::vector<float> rx_vals(kNodes, 0.0f);
    for (size_t i = 0; i < kNodes; ++i) {
      std::vector<cf_t> buf(64);
      EXPECT_EQ(::zmq_recv(rx_socks[i], buf.data(), 64 * sizeof(cf_t), 0), static_cast<int>(64 * sizeof(cf_t)));
      rx_vals[i] = buf[0].real();
    }
    return rx_vals;
  };

  // 1. Concurrent dual-parent RF isolation check:
  //    donor_du_1 <-> iab_mt_1_mcg (1.0 / 3.0), donor_du_2 <-> iab_mt_1_scg (2.0 / 4.0), iab_du_1 <-> access_ue_1 (5.0 / 6.0).
  auto rx_init = step_all();
  EXPECT_NEAR(rx_init[0], 3.0f, 1e-4f);
  EXPECT_NEAR(rx_init[1], 4.0f, 1e-4f);
  EXPECT_NEAR(rx_init[2], 1.0f, 1e-4f);
  EXPECT_NEAR(rx_init[3], 2.0f, 1e-4f);
  EXPECT_NEAR(rx_init[4], 6.0f, 1e-4f);
  EXPECT_NEAR(rx_init[5], 5.0f, 1e-4f);

  // 2. Cut SCG link -> takes effect on the very next block while MCG + Access remain unaffected.
  auto t0       = std::chrono::steady_clock::now();
  auto cut_scg  = send_tcp_cmd(broker.control_port(), R"({"cmd":"cut_link","a":"donor_du_2","b":"iab_mt_1_scg"})");
  EXPECT_NE(cut_scg.find(R"("ok":true)"), std::string::npos);
  auto rx_scg_cut = step_all();
  auto dt_ms      = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count();
  EXPECT_LT(dt_ms, 50);
  EXPECT_NEAR(rx_scg_cut[1], 0.0f, 1e-4f);
  EXPECT_NEAR(rx_scg_cut[3], 0.0f, 1e-4f);
  EXPECT_NEAR(rx_scg_cut[2], 1.0f, 1e-4f); // MCG unaffected
  EXPECT_NEAR(rx_scg_cut[5], 5.0f, 1e-4f); // Access unaffected

  // 3. Restore SCG link, then cut MCG link -> takes effect on the very next block while SCG + Access stay live.
  EXPECT_NE(send_tcp_cmd(broker.control_port(), R"({"cmd":"set_bidir","a":"donor_du_2","b":"iab_mt_1_scg","atten_db":0.0})")
                .find(R"("ok":true)"),
            std::string::npos);
  EXPECT_NE(send_tcp_cmd(broker.control_port(), R"({"cmd":"cut_link","a":"donor_du_1","b":"iab_mt_1_mcg"})")
                .find(R"("ok":true)"),
            std::string::npos);
  auto rx_mcg_cut = step_all();
  EXPECT_NEAR(rx_mcg_cut[0], 0.0f, 1e-4f);
  EXPECT_NEAR(rx_mcg_cut[2], 0.0f, 1e-4f);
  EXPECT_NEAR(rx_mcg_cut[3], 2.0f, 1e-4f); // SCG unaffected
  EXPECT_NEAR(rx_mcg_cut[5], 5.0f, 1e-4f); // Access unaffected

  broker.stop();
  for (size_t i = 0; i < kNodes; ++i) {
    ::zmq_close(tx_socks[i]);
    ::zmq_close(rx_socks[i]);
  }
  ::zmq_ctx_term(ctx);
}

TEST(ChannelMatrixTest, FrequencyOverlapLegacyCoChannelPartialAndIsolation)
{
  channel_matrix mat({"du_a", "ue_a"});
  ASSERT_TRUE(mat.set_bidir("du_a", "ue_a", link_params{0.0, 0, false}));

  std::vector<cf_t>        tx(8, cf_t{2.0f, -1.0f});
  std::vector<cf_t>        rx(8);
  std::vector<const cf_t*> tx_in  = {tx.data(), nullptr};
  std::vector<cf_t*>       rx_out = {nullptr, rx.data()};

  // 1. Default legacy mode (center_freq_hz == 0.0 on both) -> overlap = 1.0.
  EXPECT_DOUBLE_EQ(mat.get_node_rf(0).center_freq_hz, 0.0);
  EXPECT_DOUBLE_EQ(mat.get_node_rf(0).bandwidth_hz, 20e6);
  mat.mix_block(tx_in, rx_out, tx.size());
  EXPECT_NEAR(rx[0].real(), 2.0f, 1e-6f);
  EXPECT_NEAR(rx[0].imag(), -1.0f, 1e-6f);

  // 2. Only one node configured with carrier frequency -> still legacy overlap = 1.0.
  ASSERT_TRUE(mat.set_node_freq("du_a", 3489420000.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  EXPECT_NEAR(rx[0].real(), 2.0f, 1e-6f);
  EXPECT_NEAR(rx[0].imag(), -1.0f, 1e-6f);

  // 3. Co-channel (identical carrier frequency) -> overlap = 1.0.
  ASSERT_TRUE(mat.set_node_freq("ue_a", 3489420000.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  EXPECT_NEAR(rx[0].real(), 2.0f, 1e-6f);
  EXPECT_NEAR(rx[0].imag(), -1.0f, 1e-6f);

  // 4. Partial overlap: 10 MHz separation on 20 MHz BW -> overlap = 0.5 amplitude.
  ASSERT_TRUE(mat.set_node_freq("ue_a", 3499420000.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  EXPECT_NEAR(rx[0].real(), 1.0f, 1e-5f);
  EXPECT_NEAR(rx[0].imag(), -0.5f, 1e-5f);

  // 5. Asymmetric bandwidths use min(tx_bw, rx_bw): 40 MHz vs 20 MHz, 10 MHz sep -> eff_bw = 20 MHz, overlap = 0.5.
  ASSERT_TRUE(mat.set_node_freq("du_a", 3489420000.0, 40e6));
  ASSERT_TRUE(mat.set_node_freq("ue_a", 3499420000.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  EXPECT_NEAR(rx[0].real(), 1.0f, 1e-5f);
  EXPECT_NEAR(rx[0].imag(), -0.5f, 1e-5f);

  // 6. Non-overlapping: sep == 20 MHz on 20 MHz eff_bw -> overlap = 0.0 (complete isolation).
  ASSERT_TRUE(mat.set_node_freq("du_a", 3489420000.0, 20e6));
  ASSERT_TRUE(mat.set_node_freq("ue_a", 3509420000.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  for (const auto& s : rx) {
    EXPECT_FLOAT_EQ(s.real(), 0.0f);
    EXPECT_FLOAT_EQ(s.imag(), 0.0f);
  }

  // 7. Wide separation (100 MHz) -> overlap = 0.0 (complete isolation).
  ASSERT_TRUE(mat.set_node_freq("ue_a", 3589420000.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  for (const auto& s : rx) {
    EXPECT_FLOAT_EQ(s.real(), 0.0f);
    EXPECT_FLOAT_EQ(s.imag(), 0.0f);
  }

  // 8. Resetting UE back to legacy center_freq_hz = 0.0 restores full coupling.
  ASSERT_TRUE(mat.set_node_freq("ue_a", 0.0, 20e6));
  mat.mix_block(tx_in, rx_out, tx.size());
  EXPECT_NEAR(rx[0].real(), 2.0f, 1e-6f);
  EXPECT_NEAR(rx[0].imag(), -1.0f, 1e-6f);
}

TEST(ChannelMatrixTest, AwgnNoiseCalibrationDeterminismAndDisableThreshold)
{
  constexpr size_t kN = 16384;
  channel_matrix   mat({"du_a", "ue_a", "ue_b"});
  ASSERT_TRUE(mat.set_link("du_a", "ue_a", link_params{0.0, 0, false}));
  ASSERT_TRUE(mat.set_link("du_a", "ue_b", link_params{0.0, 0, false}));

  std::vector<cf_t>        silent(kN, cf_t{0.0f, 0.0f});
  std::vector<cf_t>        rx_a(kN), rx_b(kN);
  std::vector<const cf_t*> tx_in  = {silent.data(), nullptr, nullptr};
  std::vector<cf_t*>       rx_out = {nullptr, rx_a.data(), rx_b.data()};

  // 1. Default -200 dBFS produces exact zero noise.
  EXPECT_DOUBLE_EQ(mat.get_node_rf(1).noise_dbfs, -200.0);
  mat.mix_block(tx_in, rx_out, kN);
  for (size_t i = 0; i < kN; ++i) {
    EXPECT_FLOAT_EQ(rx_a[i].real(), 0.0f);
    EXPECT_FLOAT_EQ(rx_a[i].imag(), 0.0f);
  }

  // 2. Boundary <= -160.0 dBFS keeps AWGN disabled.
  ASSERT_TRUE(mat.set_node_noise("ue_a", -160.0));
  mat.mix_block(tx_in, rx_out, kN);
  for (size_t i = 0; i < kN; ++i) {
    EXPECT_FLOAT_EQ(rx_a[i].real(), 0.0f);
    EXPECT_FLOAT_EQ(rx_a[i].imag(), 0.0f);
  }

  // 3. Calibrated AWGN at -40 dBFS (expected complex RMS = 10^(-40/20) = 0.01).
  ASSERT_TRUE(mat.set_node_noise("ue_a", -40.0));
  mat.mix_block(tx_in, rx_out, kN);

  double sum_re = 0.0, sum_im = 0.0, sum_re2 = 0.0, sum_im2 = 0.0;
  for (size_t i = 0; i < kN; ++i) {
    sum_re += rx_a[i].real();
    sum_im += rx_a[i].imag();
    sum_re2 += static_cast<double>(rx_a[i].real()) * rx_a[i].real();
    sum_im2 += static_cast<double>(rx_a[i].imag()) * rx_a[i].imag();
    // ue_b remains noise-free (-200 dBFS).
    EXPECT_FLOAT_EQ(rx_b[i].real(), 0.0f);
    EXPECT_FLOAT_EQ(rx_b[i].imag(), 0.0f);
  }
  const double mean_re    = sum_re / static_cast<double>(kN);
  const double mean_im    = sum_im / static_cast<double>(kN);
  const double rms_re     = std::sqrt(sum_re2 / static_cast<double>(kN));
  const double rms_im     = std::sqrt(sum_im2 / static_cast<double>(kN));
  const double rms_total  = std::sqrt((sum_re2 + sum_im2) / static_cast<double>(kN));
  const double target_rms = std::pow(10.0, -40.0 / 20.0);

  EXPECT_NEAR(mean_re, 0.0, target_rms * 0.05);
  EXPECT_NEAR(mean_im, 0.0, target_rms * 0.05);
  EXPECT_NEAR(rms_re, target_rms / std::sqrt(2.0), target_rms * 0.03);
  EXPECT_NEAR(rms_im, target_rms / std::sqrt(2.0), target_rms * 0.03);
  EXPECT_NEAR(rms_total, target_rms, target_rms * 0.03);

  // 4. Calibrated AWGN at -75 dBFS.
  ASSERT_TRUE(mat.set_node_noise("ue_a", -75.0));
  mat.mix_block(tx_in, rx_out, kN);
  double power_75 = 0.0;
  for (size_t i = 0; i < kN; ++i) {
    power_75 += std::norm(rx_a[i]);
  }
  const double rms_75    = std::sqrt(power_75 / static_cast<double>(kN));
  const double target_75 = std::pow(10.0, -75.0 / 20.0);
  EXPECT_NEAR(rms_75, target_75, target_75 * 0.03);

  // 5. Deterministic seeding across independent channel_matrix instances.
  channel_matrix mat_det1({"du_a", "ue_a"});
  channel_matrix mat_det2({"du_a", "ue_a"});
  ASSERT_TRUE(mat_det1.set_node_noise("ue_a", -60.0));
  ASSERT_TRUE(mat_det2.set_node_noise("ue_a", -60.0));
  std::vector<cf_t>        det1(64), det2(64);
  std::vector<const cf_t*> det_tx  = {nullptr, nullptr};
  std::vector<cf_t*>       det_rx1 = {nullptr, det1.data()};
  std::vector<cf_t*>       det_rx2 = {nullptr, det2.data()};
  mat_det1.mix_block(det_tx, det_rx1, 64);
  mat_det2.mix_block(det_tx, det_rx2, 64);
  for (size_t i = 0; i < 64; ++i) {
    EXPECT_FLOAT_EQ(det1[i].real(), det2[i].real());
    EXPECT_FLOAT_EQ(det1[i].imag(), det2[i].imag());
  }

  // 6. Disabling noise again (-200 dBFS) restores exact zero output.
  ASSERT_TRUE(mat.set_node_noise("ue_a", -200.0));
  mat.mix_block(tx_in, rx_out, kN);
  for (size_t i = 0; i < kN; ++i) {
    EXPECT_FLOAT_EQ(rx_a[i].real(), 0.0f);
    EXPECT_FLOAT_EQ(rx_a[i].imag(), 0.0f);
  }
}

TEST(ChannelMatrixTest, SetFreqSetNoiseJsonValidationAndStatusSerialization)
{
  channel_matrix mat({"du_a", "ue_a"});

  // Default status includes center_freq_hz, bandwidth_hz, noise_dbfs alongside legacy fields.
  std::string st_default = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_NE(st_default.find(R"("name":"du_a","attached":false,"tx_blocks":0,"rx_blocks":0,"center_freq_hz":0,"bandwidth_hz":20000000,"noise_dbfs":-200)"),
            std::string::npos)
      << st_default;

  // Valid set_freq with explicit bandwidth_hz.
  std::string freq_ok = mat.handle_json_command(
      R"({"cmd":"set_freq","node":"du_a","center_freq_hz":3489420000,"bandwidth_hz":20000000})");
  EXPECT_EQ(freq_ok, R"({"ok":true,"node":"du_a","center_freq_hz":3489420000,"bandwidth_hz":20000000})");

  // Valid set_freq omitting bandwidth_hz defaults to 20 MHz.
  std::string freq_def_bw = mat.handle_json_command(
      R"({"cmd":"set_freq","node":"ue_a","center_freq_hz":3509420000})");
  EXPECT_EQ(freq_def_bw, R"({"ok":true,"node":"ue_a","center_freq_hz":3509420000,"bandwidth_hz":20000000})");

  // Invalid set_freq requests are rejected cleanly.
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_freq","node":"du_a"})").find(R"("ok":false)"), std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_freq","center_freq_hz":3489420000})").find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_freq","node":"unknown","center_freq_hz":3489420000})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_freq","node":"du_a","center_freq_hz":-100})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_freq","node":"du_a","center_freq_hz":3489420000,"bandwidth_hz":0})")
                .find(R"("ok":false)"),
            std::string::npos);

  // Valid set_noise request.
  std::string noise_ok = mat.handle_json_command(R"({"cmd":"set_noise","node":"ue_a","noise_dbfs":-75.0})");
  EXPECT_EQ(noise_ok, R"({"ok":true,"node":"ue_a","noise_dbfs":-75})");

  // Invalid set_noise requests are rejected cleanly.
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_noise","node":"ue_a"})").find(R"("ok":false)"), std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_noise","noise_dbfs":-75.0})").find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_noise","node":"unknown","noise_dbfs":-75.0})")
                .find(R"("ok":false)"),
            std::string::npos);

  // Updated status reflects new RF parameters for each node.
  std::string st_updated = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_NE(st_updated.find(R"("name":"du_a","attached":false,"tx_blocks":0,"rx_blocks":0,"center_freq_hz":3489420000,"bandwidth_hz":20000000,"noise_dbfs":-200)"),
            std::string::npos)
      << st_updated;
  EXPECT_NE(st_updated.find(R"("name":"ue_a","attached":false,"tx_blocks":0,"rx_blocks":0,"center_freq_hz":3509420000,"bandwidth_hz":20000000,"noise_dbfs":-75)"),
            std::string::npos)
      << st_updated;
}

TEST(ChannelMatrixTest, ContinuousPhaseCfoAndDopplerAcrossBlocks)
{
  constexpr double kFs          = 23.04e6;
  constexpr size_t kBlock       = 2880; // 0.125 ms @ 23.04 Msps
  constexpr size_t kNumBlocks   = 16;
  constexpr double kCfoHz       = 1234.5;
  constexpr double kDopplerHz   = 258.0;
  constexpr double kTotalFreqHz = kCfoHz + kDopplerHz;
  constexpr double kPi          = 3.14159265358979323846;

  channel_matrix mat({"donor_du", "duranta_ue"}, 16384, kFs);
  ASSERT_TRUE(mat.set_link("donor_du", "duranta_ue", link_params{0.0, 0, false}));

  std::string resp = mat.handle_json_command(
      R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","cfo_hz":1234.5,"doppler_hz":258.0,"sample_rate_hz":23040000})");
  ASSERT_NE(resp.find(R"("ok":true)"), std::string::npos) << resp;

  std::vector<cf_t>        tx(kBlock, cf_t{1.0f, 0.0f});
  std::vector<cf_t>        rx(kBlock);
  std::vector<const cf_t*> tx_in  = {tx.data(), nullptr};
  std::vector<cf_t*>       rx_out = {nullptr, rx.data()};

  const double expected_dphi = 2.0 * kPi * kTotalFreqHz / kFs;
  cf_t         prev_sample{0.0f, 0.0f};
  bool         have_prev         = false;
  double       unwrapped_phase   = 0.0;
  double       max_boundary_err  = 0.0;
  double       max_mag_err       = 0.0;

  for (size_t b = 0; b < kNumBlocks; ++b) {
    mat.mix_block(tx_in, rx_out, kBlock);
    for (size_t i = 0; i < kBlock; ++i) {
      max_mag_err = std::max(max_mag_err, std::abs(static_cast<double>(std::abs(rx[i])) - 1.0));
      if (have_prev) {
        const cf_t   prod  = rx[i] * std::conj(prev_sample);
        const double dphi  = std::atan2(static_cast<double>(prod.imag()), static_cast<double>(prod.real()));
        unwrapped_phase += dphi;
        if (i == 0) {
          max_boundary_err = std::max(max_boundary_err, std::abs(dphi - expected_dphi));
        }
      }
      prev_sample = rx[i];
      have_prev   = true;
    }
  }

  const size_t total_steps   = kNumBlocks * kBlock - 1;
  const double measured_freq = (unwrapped_phase / static_cast<double>(total_steps)) * (kFs / (2.0 * kPi));

  EXPECT_LT(std::abs(measured_freq - kTotalFreqHz), 0.5)
      << "measured_freq=" << measured_freq << " expected=" << kTotalFreqHz;
  EXPECT_LT(max_boundary_err, 1e-4) << "block-boundary phase jump detected";
  EXPECT_LT(max_mag_err, 1e-5);
}

TEST(ChannelMatrixTest, DopplerAccelerationChirpAndClamp)
{
  constexpr double kFs    = 23.04e6;
  constexpr size_t kBlock = 2880; // 0.125 ms
  constexpr double kPi    = 3.14159265358979323846;

  channel_matrix mat({"donor_du", "duranta_ue"}, 16384, kFs);
  ASSERT_TRUE(mat.set_link("donor_du", "duranta_ue", link_params{0.0, 0, false}));

  std::string resp = mat.handle_json_command(
      R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","doppler_hz":100.0,"doppler_accel_hz_s":2000.0,"doppler_min_hz":-400.0,"doppler_max_hz":350.0})");
  ASSERT_NE(resp.find(R"("ok":true)"), std::string::npos) << resp;

  std::vector<cf_t>        tx(kBlock, cf_t{1.0f, 0.0f});
  std::vector<cf_t>        rx(kBlock);
  std::vector<const cf_t*> tx_in  = {tx.data(), nullptr};
  std::vector<cf_t*>       rx_out = {nullptr, rx.data()};

  auto measure_block_freq = [&](const std::vector<cf_t>& buf) -> double {
    double sum_dphi = 0.0;
    for (size_t i = 1; i < buf.size(); ++i) {
      const cf_t prod = buf[i] * std::conj(buf[i - 1]);
      sum_dphi += std::atan2(static_cast<double>(prod.imag()), static_cast<double>(prod.real()));
    }
    return (sum_dphi / static_cast<double>(buf.size() - 1)) * (kFs / (2.0 * kPi));
  };

  // Run 800 blocks = 0.10 s: doppler should evolve linearly from 100 Hz -> 300 Hz.
  for (int b = 0; b < 800; ++b) {
    mat.mix_block(tx_in, rx_out, kBlock);
  }
  EXPECT_NEAR(mat.get_link_impairment(0, 1).doppler_hz, 300.0, 1e-3);
  EXPECT_NEAR(measure_block_freq(rx), 300.0, 1.0);

  // Run 800 more blocks = 0.10 s (unclamped would be 500 Hz): must clamp cleanly at 350 Hz.
  cf_t   prev_last        = rx.back();
  double max_boundary_err = 0.0;
  for (int b = 0; b < 800; ++b) {
    mat.mix_block(tx_in, rx_out, kBlock);
    const cf_t   prod = rx[0] * std::conj(prev_last);
    const double dphi = std::atan2(static_cast<double>(prod.imag()), static_cast<double>(prod.real()));
    // Frequency is always within [300, 350] Hz during this window.
    const double f_inst = dphi * (kFs / (2.0 * kPi));
    max_boundary_err    = std::max(max_boundary_err, std::max(0.0, std::abs(f_inst - 325.0) - 26.0));
    prev_last           = rx.back();
  }
  EXPECT_NEAR(mat.get_link_impairment(0, 1).doppler_hz, 350.0, 1e-6);
  EXPECT_NEAR(measure_block_freq(rx), 350.0, 0.5);
  EXPECT_LT(max_boundary_err, 1.0);
}

TEST(ChannelMatrixTest, SetNodeClockPhysicalReciprocityDlVsUl)
{
  constexpr double kFs        = 23.04e6;
  constexpr double kCarrierHz = 3489420000.0;
  constexpr double kPpm       = 2.5;
  constexpr double kLoCfoHz   = kPpm * 1e-6 * kCarrierHz; // 8723.55 Hz
  constexpr size_t kBlock     = 2880;
  constexpr size_t kBlocks    = 20;
  constexpr double kPi        = 3.14159265358979323846;

  channel_matrix mat({"donor_du", "duranta_ue"}, 16384, kFs);
  ASSERT_TRUE(mat.set_bidir("donor_du", "duranta_ue", link_params{0.0, 4000, false}));

  std::string clk_resp = mat.handle_json_command(
      R"({"cmd":"set_node_clock","node":"duranta_ue","cfo_ppm":2.5,"carrier_freq_hz":3489420000,"sample_clock_ppm":2.5})");
  ASSERT_NE(clk_resp.find(R"("ok":true)"), std::string::npos) << clk_resp;
  ASSERT_NE(clk_resp.find(R"("lo_sign_convention":"tx_plus_rx_minus")"), std::string::npos) << clk_resp;

  EXPECT_NEAR(mat.get_node_clock(1).lo_cfo_hz, kLoCfoHz, 1e-6);
  EXPECT_NEAR(mat.get_node_clock(1).sample_clock_ppm, kPpm, 1e-9);

  // Verify status JSON exposes node clock fields and reciprocal link effective offsets.
  std::string st = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_NE(st.find(R"("lo_sign_convention":"tx_plus_rx_minus")"), std::string::npos) << st;
  EXPECT_NE(st.find(R"("sample_clock_ppm":2.5)"), std::string::npos) << st;

  // Prime delay line (> 4000 samples) with constant 1 + 0j on both TX nodes.
  std::vector<cf_t>        tx_one(kBlock, cf_t{1.0f, 0.0f});
  std::vector<cf_t>        rx_du(kBlock), rx_ue(kBlock);
  std::vector<const cf_t*> tx_in  = {tx_one.data(), tx_one.data()};
  std::vector<cf_t*>       rx_out = {rx_du.data(), rx_ue.data()};
  for (int warm = 0; warm < 4; ++warm) {
    mat.mix_block(tx_in, rx_out, kBlock);
  }

  const double dl_delay_before = mat.get_link_impairment(0, 1).frac_delay_samples;
  const double ul_delay_before = mat.get_link_impairment(1, 0).frac_delay_samples;

  double dl_phase = 0.0;
  double ul_phase = 0.0;
  cf_t   prev_dl{0.0f, 0.0f}, prev_ul{0.0f, 0.0f};
  bool   have_prev = false;

  for (size_t b = 0; b < kBlocks; ++b) {
    mat.mix_block(tx_in, rx_out, kBlock);
    for (size_t i = 0; i < kBlock; ++i) {
      if (have_prev) {
        const cf_t pd = rx_ue[i] * std::conj(prev_dl);
        const cf_t pu = rx_du[i] * std::conj(prev_ul);
        dl_phase += std::atan2(static_cast<double>(pd.imag()), static_cast<double>(pd.real()));
        ul_phase += std::atan2(static_cast<double>(pu.imag()), static_cast<double>(pu.real()));
      }
      prev_dl   = rx_ue[i];
      prev_ul   = rx_du[i];
      have_prev = true;
    }
  }

  const double steps        = static_cast<double>(kBlocks * kBlock - 1);
  const double dl_freq_meas = (dl_phase / steps) * (kFs / (2.0 * kPi));
  const double ul_freq_meas = (ul_phase / steps) * (kFs / (2.0 * kPi));

  // UE TCXO fast (+2.5 ppm): DL shifts by -lo_cfo_hz, UL shifts by +lo_cfo_hz.
  EXPECT_NEAR(dl_freq_meas, -kLoCfoHz, 0.5);
  EXPECT_NEAR(ul_freq_meas, +kLoCfoHz, 0.5);

  // Sample clock drift is also reciprocal: DL advances (+2.5 ppm), UL retreats (-2.5 ppm).
  const double expected_drift = kPpm * 1e-6 * static_cast<double>(kBlocks * kBlock);
  const double dl_delay_after = mat.get_link_impairment(0, 1).frac_delay_samples;
  const double ul_delay_after = mat.get_link_impairment(1, 0).frac_delay_samples;
  EXPECT_NEAR(dl_delay_after - dl_delay_before, +expected_drift, 1e-6);
  EXPECT_NEAR(ul_delay_after - ul_delay_before, -expected_drift, 1e-6);
}

TEST(ChannelMatrixTest, CubicHermiteFractionalDelayAndContinuousClockDrift)
{
  constexpr double kFs    = 23.04e6;
  constexpr double kTone  = 1.0e6; // 1 MHz complex tone (~23.04 samples/cycle)
  constexpr double kDelay = 10.5;
  constexpr double kPi    = 3.14159265358979323846;
  constexpr size_t kN     = 512;

  // 1. Direct delay_line::accumulate_delayed_frac accuracy on 10.5-sample delayed sinusoid.
  delay_line        dl(16384);
  std::vector<cf_t> tone(kN);
  const double      w = 2.0 * kPi * kTone / kFs;
  for (size_t n = 0; n < kN; ++n) {
    tone[n] = cf_t{static_cast<float>(std::cos(w * static_cast<double>(n))),
                   static_cast<float>(std::sin(w * static_cast<double>(n)))};
  }
  dl.push(tone.data(), kN);
  std::vector<cf_t> out(kN, cf_t{0.0f, 0.0f});
  dl.accumulate_delayed_frac(out.data(), kN, kDelay, 0.0, 1.0f);

  double max_phase_err = 0.0;
  double max_amp_err   = 0.0;
  for (size_t n = 20; n < kN; ++n) {
    const double target_ang = w * (static_cast<double>(n) - kDelay);
    const cf_t   expected{static_cast<float>(std::cos(target_ang)), static_cast<float>(std::sin(target_ang))};
    const cf_t   prod = out[n] * std::conj(expected);
    const double perr = std::abs(std::atan2(static_cast<double>(prod.imag()), static_cast<double>(prod.real())));
    max_phase_err     = std::max(max_phase_err, perr);
    max_amp_err       = std::max(max_amp_err, std::abs(static_cast<double>(std::abs(out[n])) - 1.0));
  }
  EXPECT_LT(max_phase_err, 1e-4);
  EXPECT_LT(max_amp_err, 1e-3);

  // 2. Continuous clock_ppm drift across multiple blocks inside channel_matrix.
  channel_matrix mat({"donor_du", "duranta_ue"}, 16384, kFs);
  ASSERT_TRUE(mat.set_link("donor_du", "duranta_ue", link_params{0.0, 4000, false}));
  std::string imp_resp = mat.handle_json_command(
      R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","clock_ppm":2.5,"delay_samples":4000.0})");
  ASSERT_NE(imp_resp.find(R"("ok":true)"), std::string::npos) << imp_resp;

  constexpr size_t kBlock  = 2880;
  constexpr size_t kBlocks = 200; // 576,000 samples => +1.44 samples drift at +2.5 ppm
  std::vector<cf_t>        tx(kBlock), rx(kBlock);
  std::vector<const cf_t*> tx_in  = {tx.data(), nullptr};
  std::vector<cf_t*>       rx_out = {nullptr, rx.data()};

  uint64_t sample_idx = 0;
  for (size_t b = 0; b < kBlocks; ++b) {
    for (size_t i = 0; i < kBlock; ++i) {
      const double ang = w * static_cast<double>(sample_idx++);
      tx[i]            = cf_t{static_cast<float>(std::cos(ang)), static_cast<float>(std::sin(ang))};
    }
    mat.mix_block(tx_in, rx_out, kBlock);
  }

  const double expected_end_delay = 4000.0 + static_cast<double>(kBlocks * kBlock) * 2.5e-6;
  EXPECT_NEAR(mat.get_link_impairment(0, 1).frac_delay_samples, expected_end_delay, 1e-6);

  // Verify the final sample phase matches the exact drifted fractional delay.
  const double last_n         = static_cast<double>(sample_idx - 1);
  const double last_delay     = expected_end_delay - 2.5e-6;
  const double expected_phase = std::remainder(w * (last_n - last_delay), 2.0 * kPi);
  const cf_t   ref_last{static_cast<float>(std::cos(expected_phase)), static_cast<float>(std::sin(expected_phase))};
  const cf_t   prod_last = rx.back() * std::conj(ref_last);
  const double err_rad   = std::abs(std::atan2(static_cast<double>(prod_last.imag()), static_cast<double>(prod_last.real())));
  EXPECT_LT(err_rad, 5e-3);
}

TEST(ChannelMatrixTest, TdlFadingPowerPreservationDeterminismAndTimeVariation)
{
  constexpr double kFs    = 23.04e6;
  constexpr size_t kBlock = 2880; // 0.125 ms

  // 1. Determinism with identical seed & difference with distinct seed.
  channel_matrix mat1({"du", "ue"}, 16384, kFs);
  channel_matrix mat2({"du", "ue"}, 16384, kFs);
  channel_matrix mat3({"du", "ue"}, 16384, kFs);
  for (channel_matrix* m : {&mat1, &mat2, &mat3}) {
    ASSERT_TRUE(m->set_link("du", "ue", link_params{0.0, 10, false}));
  }
  ASSERT_NE(mat1.handle_json_command(
                    R"({"cmd":"set_impairment","tx":"du","rx":"ue","fading":"TDL_B","ds_ns":100.0,"max_doppler_hz":70.0,"seed":42})")
                .find(R"("ok":true)"),
            std::string::npos);
  ASSERT_NE(mat2.handle_json_command(
                    R"({"cmd":"set_impairment","tx":"du","rx":"ue","fading":"TDL_B","ds_ns":100.0,"max_doppler_hz":70.0,"seed":42})")
                .find(R"("ok":true)"),
            std::string::npos);
  ASSERT_NE(mat3.handle_json_command(
                    R"({"cmd":"set_impairment","tx":"du","rx":"ue","fading":"TDL_B","ds_ns":100.0,"max_doppler_hz":70.0,"seed":99})")
                .find(R"("ok":true)"),
            std::string::npos);

  std::vector<cf_t>        tx(kBlock, cf_t{1.0f, 0.0f});
  std::vector<cf_t>        rx1(kBlock), rx2(kBlock), rx3(kBlock);
  std::vector<const cf_t*> tx_in = {tx.data(), nullptr};
  std::vector<cf_t*>       o1 = {nullptr, rx1.data()}, o2 = {nullptr, rx2.data()}, o3 = {nullptr, rx3.data()};

  for (int b = 0; b < 4; ++b) {
    mat1.mix_block(tx_in, o1, kBlock);
    mat2.mix_block(tx_in, o2, kBlock);
    mat3.mix_block(tx_in, o3, kBlock);
  }
  double diff_13 = 0.0;
  for (size_t i = 64; i < kBlock; ++i) {
    EXPECT_FLOAT_EQ(rx1[i].real(), rx2[i].real());
    EXPECT_FLOAT_EQ(rx1[i].imag(), rx2[i].imag());
    diff_13 += std::norm(rx1[i] - rx3[i]);
  }
  EXPECT_GT(diff_13, 1.0);

  // 2. Time variation when max_doppler_hz > 0 vs static when max_doppler_hz == 0.
  channel_matrix mat_static({"du", "ue"}, 16384, kFs);
  ASSERT_TRUE(mat_static.set_link("du", "ue", link_params{0.0, 10, false}));
  ASSERT_NE(mat_static
                .handle_json_command(
                    R"({"cmd":"set_impairment","tx":"du","rx":"ue","fading":"TDL_B","ds_ns":100.0,"max_doppler_hz":0.0,"seed":42})")
                .find(R"("ok":true)"),
            std::string::npos);

  std::vector<cf_t>  rxs(kBlock);
  std::vector<cf_t*> os = {nullptr, rxs.data()};
  mat_static.mix_block(tx_in, os, kBlock);
  mat_static.mix_block(tx_in, os, kBlock);
  const cf_t static_ref = rxs.back();
  for (int b = 0; b < 20; ++b) {
    mat_static.mix_block(tx_in, os, kBlock);
  }
  EXPECT_NEAR(rxs.back().real(), static_ref.real(), 1e-6f);
  EXPECT_NEAR(rxs.back().imag(), static_ref.imag(), 1e-6f);

  const cf_t dyn_before = rx1.back();
  for (int b = 0; b < 40; ++b) { // +5 ms at 70 Hz Doppler => ~2.2 rad change
    mat1.mix_block(tx_in, o1, kBlock);
  }
  EXPECT_GT(std::abs(rx1.back() - dyn_before), 0.05f);

  // 3. Unit-average power preservation for TDL_B and TDL_D (and verify TDL_D Rician LOS stability).
  auto measure_profile_power_stats = [&](const std::string& profile) -> std::pair<double, double> {
    // Use wideband unit-power QPSK-like pseudo-random sequence so multipath taps add incoherently in power!
    std::mt19937                  rng(777);
    std::uniform_int_distribution<int> bit(0, 1);
    const float                   inv_sqrt2 = 1.0f / std::sqrt(2.0f);

    double total_power    = 0.0;
    double sum_block_p    = 0.0;
    double sum_block_p2   = 0.0;
    size_t measured_blks  = 0;

    // Average across 4 independent seeds x 120 blocks at 200 Hz Doppler (~15 ms each, wideband excitation).
    for (uint32_t seed = 100; seed < 104; ++seed) {
      channel_matrix m({"du", "ue"}, 16384, kFs);
      EXPECT_TRUE(m.set_link("du", "ue", link_params{0.0, 16, false}));
      std::string cmd = R"({"cmd":"set_impairment","tx":"du","rx":"ue","fading":")" + profile +
                        R"(","ds_ns":100.0,"max_doppler_hz":200.0,"seed":)" + std::to_string(seed) + "}";
      EXPECT_NE(m.handle_json_command(cmd).find(R"("ok":true)"), std::string::npos);

      std::vector<cf_t>        wide_tx(kBlock), wide_rx(kBlock);
      std::vector<const cf_t*> w_in  = {wide_tx.data(), nullptr};
      std::vector<cf_t*>       w_out = {nullptr, wide_rx.data()};
      for (size_t b = 0; b < 120; ++b) {
        for (size_t i = 0; i < kBlock; ++i) {
          wide_tx[i] = cf_t{bit(rng) ? inv_sqrt2 : -inv_sqrt2, bit(rng) ? inv_sqrt2 : -inv_sqrt2};
        }
        m.mix_block(w_in, w_out, kBlock);
        if (b >= 2) { // skip initial delay-line fill
          double bp = 0.0;
          for (size_t i = 0; i < kBlock; ++i) {
            bp += std::norm(wide_rx[i]);
          }
          bp /= static_cast<double>(kBlock);
          total_power += bp;
          sum_block_p += bp;
          sum_block_p2 += bp * bp;
          ++measured_blks;
        }
      }
    }
    const double mean_p = total_power / static_cast<double>(measured_blks);
    const double var_p  = (sum_block_p2 / static_cast<double>(measured_blks)) - mean_p * mean_p;
    return {mean_p, std::sqrt(std::max(0.0, var_p))};
  };

  const auto [tdlb_mean, tdlb_std] = measure_profile_power_stats("TDL_B");
  const auto [tdld_mean, tdld_std] = measure_profile_power_stats("TDL_D");

  EXPECT_NEAR(tdlb_mean, 1.0, 0.15) << "TDL_B mean power=" << tdlb_mean;
  EXPECT_NEAR(tdld_mean, 1.0, 0.08) << "TDL_D mean power=" << tdld_mean;
  // TDL_D has strong K=13.3 dB Rician LOS component -> substantially lower block-power std dev than Rayleigh TDL_B.
  EXPECT_LT(tdld_std, tdlb_std);

  // Verify TDL_A and TDL_C also validate and run cleanly.
  const auto [tdla_mean, tdla_std] = measure_profile_power_stats("TDL_A");
  const auto [tdlc_mean, tdlc_std] = measure_profile_power_stats("TDL_C");
  (void)tdla_std;
  (void)tdlc_std;
  EXPECT_NEAR(tdla_mean, 1.0, 0.18);
  EXPECT_NEAR(tdlc_mean, 1.0, 0.18);
}

TEST(ChannelMatrixTest, SetImpairmentJsonPartialUpdateValidationAndReset)
{
  channel_matrix mat({"donor_du", "duranta_ue"});
  ASSERT_TRUE(mat.set_link("donor_du", "duranta_ue", link_params{0.0, 5, false}));

  // Initial frac_delay_samples inherits link_params::delay_samples.
  EXPECT_DOUBLE_EQ(mat.get_link_impairment(0, 1).frac_delay_samples, 5.0);

  // Full set_impairment command.
  std::string ok1 = mat.handle_json_command(
      R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","cfo_hz":100.0,"doppler_hz":258.0,"doppler_accel_hz_s":50.0,"doppler_min_hz":-400.0,"doppler_max_hz":400.0,"clock_ppm":2.5,"delay_samples":4000.0,"fading":"TDL_B","ds_ns":100.0,"max_doppler_hz":70.0,"seed":42,"sample_rate_hz":23040000})");
  ASSERT_NE(ok1.find(R"("ok":true)"), std::string::npos) << ok1;

  // Partial update only modifies cfo_hz, preserving all other fields.
  std::string ok2 = mat.handle_json_command(
      R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","cfo_hz":-250.0})");
  ASSERT_NE(ok2.find(R"("ok":true)"), std::string::npos) << ok2;
  const link_impairment imp = mat.get_link_impairment(0, 1);
  EXPECT_DOUBLE_EQ(imp.cfo_hz, -250.0);
  EXPECT_DOUBLE_EQ(imp.doppler_hz, 258.0);
  EXPECT_DOUBLE_EQ(imp.doppler_accel_hz_s, 50.0);
  EXPECT_DOUBLE_EQ(imp.clock_ppm, 2.5);
  EXPECT_DOUBLE_EQ(imp.frac_delay_samples, 4000.0);
  EXPECT_EQ(imp.fading_profile, "TDL_B");
  EXPECT_DOUBLE_EQ(imp.fading_ds_ns, 100.0);
  EXPECT_DOUBLE_EQ(imp.fading_max_doppler_hz, 70.0);
  EXPECT_EQ(imp.fading_seed, 42U);

  // Invalid requests rejected cleanly.
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_impairment","tx":"donor_du","rx":"unknown","cfo_hz":10})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","fading":"TDL_Z"})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(
                   R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","doppler_min_hz":500,"doppler_max_hz":-500})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(
                   R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","sample_rate_hz":0})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_node_clock","node":"unknown","cfo_ppm":1.0})")
                .find(R"("ok":false)"),
            std::string::npos);
  EXPECT_NE(mat.handle_json_command(R"({"cmd":"set_node_clock","node":"duranta_ue","carrier_freq_hz":-10})")
                .find(R"("ok":false)"),
            std::string::npos);

  // Status reflects active impairments.
  std::string st = mat.handle_json_command(R"({"cmd":"status"})");
  EXPECT_NE(st.find(R"("fading":"TDL_B")"), std::string::npos) << st;
  EXPECT_NE(st.find(R"("cfo_hz":-250)"), std::string::npos) << st;
  EXPECT_NE(st.find(R"("sample_rate_hz":23040000)"), std::string::npos) << st;

  // Reset clears impairments on the link back to defaults.
  std::string rst = mat.handle_json_command(
      R"({"cmd":"set_impairment","tx":"donor_du","rx":"duranta_ue","reset":true})");
  ASSERT_NE(rst.find(R"("ok":true)"), std::string::npos) << rst;
  const link_impairment cleared = mat.get_link_impairment(0, 1);
  EXPECT_DOUBLE_EQ(cleared.cfo_hz, 0.0);
  EXPECT_DOUBLE_EQ(cleared.doppler_hz, 0.0);
  EXPECT_DOUBLE_EQ(cleared.doppler_accel_hz_s, 0.0);
  EXPECT_DOUBLE_EQ(cleared.clock_ppm, 0.0);
  EXPECT_EQ(cleared.fading_profile, "none");
}
