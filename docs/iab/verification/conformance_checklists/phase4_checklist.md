# Phase 4 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **TS 38.401 §6.11 / §8.12 & TS 38.340 §5.2 Dynamic CU-CP IAB Topology & Route Engine (`REQ-IAB-ROUTE-001`):**
  - `iab_topology_manager` maintains a live multi-hop graph of Donor-DUs, integrated IAB-MTs/mIAB-MTs, child IAB-DUs, and active BH links with globally unique 10-bit BAP address (`0x002..0x3ff`) and TNL IPv4 pool allocation + detach recycling.
  - `iab_route_calculator` computes loop-free primary paths (`path_id = 0`) and link/node-disjoint backup paths (`path_id = 1..K-1`) via Dijkstra + Yen's K-shortest paths, synthesizing forwarding entries for all hops `h != dst` (including `h == src`), Donor-DU DL `ip_to_l2_traffic_map`, child `ul_bh_non_up_traffic_map`, and transit `bap_layer_bh_rlc_map`.
  - `iab_route_update_routine` computes incremental diffs (`compute_route_diff`), splits ASN.1 `TrafficMappingInfo` CHOICE into separate PDUs when needed (`split_bap_mapping_requests`), skips non-`bap_mapping_capable` DUs, and commits per-DU snapshots only on `BAPMappingConfigurationResponse` ACK.
  - `du_processor_impl` performs child-before-Donor disambiguation on `F1SetupRequest`, and `cu_cp_impl` triggers dynamic rerouting on `on_du_removed` / `on_ue_removed`.
- [x] **TS 38.401 §6.11.2 / §8.12 & TS 38.473 §8.14–§8.16 Donor-DU IP<->BAP Adaptation (`REQ-IAB-DDU-001`):**
  - Thread-safe `bap_entity` protects routing, traffic-map, transit-map, FC, RLF, and stats state with `std::mutex`, releasing the lock before invoking TX/RX/control notifiers.
  - Donor-DU (`du_role = donor_du`) opens `/dev/net/tun`, creates `ocudubap0` (`10.53.3.1/24`), advertises `bap_address` and TNL IP in `F1SetupRequest`, reserves `.1` in F1AP Proc 34 `IABTNLAddressAllocation`, and handles F1AP Proc 32 (`BAPMappingConfiguration`) and Proc 35 (`IABUPConfigurationUpdate`) via `du_iab_manager` and `f1ap_du_configurator_adapter`.
  - `du_bap_tun_bridge` encapsulates DL IP packets from `ocudubap0` into BAP Data PDUs -> UE `ctrl_executor` -> BH-RLC -> MAC -> ZMQ, and decapsulates UL BAP Data PDUs -> `ocudubap0`, with safe stop ordering before UE/BAP teardown.
  - Access-DU (`du_role = access_du`, default) creates zero TUN interface and omits BAP/TNL IEs from `F1SetupRequest`.
- [x] **Apps Configuration & Validators (`REQ-IAB-ROUTE-001`, `REQ-IAB-DDU-001`):**
  - `du_high_unit_iab_config` (`du_role`, `bap_address`, `bap_tun_ifname`, `bap_tun_ip_cidr`, `iab_tnl_ipv4_pool_prefix`) and `cu_cp_unit_iab_config` CLI11/YAML/validators pass unit validation tests.
- [x] **Unit & No-RF Integration Test Gate (`make test-all`):**
  - `cu_cp_iab_routing_test`, `du_iab_bap_test`, `du_high_cu_iab_routing_test`, `du_high_config_validator_test`, `cu_cp_unit_config_validator_test`, and all Phase 0–3 OCUDU/Duranta/Broker tests pass 100% with zero regressions.
- [x] **Live ZMQ E2E & PCAP Gate (`make verify-phase4`):**
  - Donor-DU creates `ocudubap0` (`10.53.3.1/24`); Duranta `--iab-mt` creates `oaibap0` (`10.53.3.10/24`) with zero `oaitun_ue1`.
  - Bidirectional multi-packet UDP echo (`10.53.3.1` <-> `10.53.3.10`) passes with `0%` packet loss.
  - Bidirectional SCTP client/server handshake + payload echo (`IPPROTO_SCTP` between `10.53.3.10` and `10.53.3.1`) passes over `oaibap0` <-> BH-RLC <-> MAC <-> ZMQ <-> `ocudubap0`.
  - Clean teardown with zero leftover processes, and `verify_iab_pcap.py --profile phase4-routing --allow-lab-open5gs` passes 100%.
- [x] **Zero-Regression & Traceability Gates (`make verify-phase3`, `make e2e-baseline`, `make verify-traceability`):**
  - Legacy Access UE (`oaitun_ue1` ping) and Stage-1 Phase 3 ZMQ checks pass without regression, and `verify_traceability.py --check` exits `0`.

## Sign-Off Evidence

- **Timestamp (UTC):** 2026-12-16T06:02:33Z
- **Gate 1 (`GATE_RESULT_PHASE4.md`):** PASS — `verify-traceability` (31 requirements, 5 PCAP profiles), `build-ocudu`, `build-duranta`, `test-all` (`zmq_rf_broker_test` 7/7, OCUDU CTest 1299/1299 incl. `cu_cp_iab_routing_test` 7/7 + `du_iab_bap_test` 9/9 + `du_high_cu_iab_routing_test` 3/3 + `mac_test` 333/333 + `scheduler_test` 246/246 + `du_bearer_test` 5/5, Duranta ASan 8/8), `verify-phase4` (`ocudubap0` `10.53.3.1/24` <-> `oaibap0` `10.53.3.10/24` bidirectional 5/5 UDP echo 0% loss + bidirectional SCTP echo, 8/8 `phase4-routing` PCAP checks), `verify-phase3` (PASS), `e2e-baseline` (5/5 ping `10.45.0.1` 0% loss).
- **Gate 2:** PASS across all 3 shards (`Phase 4 OCUDU Reviewer`, `Phase 4 Duranta Workspace Reviewer`, `Phase 4 Challenger`).
