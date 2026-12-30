# Mobile Network Operations — Formal Test Case Specification & Verification Guide

This document specifies repeatable, requirement-linked verification procedures and test cases for all **15 Mobile Network Operations requirements (`MOB-RF-001..003`, `MOB-ATT-001..003`, `MOB-PACE-001..003`, `MOB-MESH-001..003`, `MOB-OPS-001..003`)** implemented across `OCUDU` (`feat/mobile-ops-ready`) and `5g-testbed` (`feat/mobile-ops`).

---

## 1. Prerequisites

```bash
# 1. Confirm branches
git -C src/ocudu status -sb          # Expected: feat/mobile-ops-ready
git status -sb                       # Expected: feat/mobile-ops

# 2. Confirm Docker stack & kernel SCTP
make ps
make check-sctp

# 3. Install Python test dependencies (if not already in venv)
python3 -m venv --system-site-packages .venv-mobile-ops
.venv-mobile-ops/bin/pip install --quiet pytest cryptography pyyaml
```

---

## 2. One-Command Automated Verification

| Command | Scope Verified | Pass Criteria |
| :--- | :--- | :--- |
| `make verify-mobile-ops-traceability` | Cross-repo RTM audit (`scripts/verify_mobile_ops_traceability.py --check`) | 15 requirements, all OCUDU + testbed source files, all 93 automated test case definitions verified (LF-clean) |
| `make test-mobile-ops-ocudu` | Builds & executes 4 OCUDU C++ GoogleTest suites (`mobile_autonomous_rf_test`, `mobile_sync_hop_test`, `mobile_revocation_test`, `mobile_ooda_sidelink_test`) + defense regression suites | **36/36** new mobile C++ tests + regression suites PASS (0 failures) |
| `make test-mobile-ops-services` | Executes all 4 `5g-testbed` Python `pytest` suites under `tests/mobile_ops/` | **57/57** pytest cases PASS (0 failures) |
| `make verify-mobile-ops-fast` | Runs traceability + `test-mobile-ops-ocudu` + `test-mobile-ops-services` | **93/93** automated mobile-ops tests + RTM audit PASS |
| `make verify-mobile-ops` | Runs `verify-mobile-ops-fast` + `make e2e-baseline` + live `[REDACTED]` key check | Full cross-repo C++/Python + live 5G SA E2E PASS (0% packet loss) |

---

## 3. Formal Test Cases by Requirement (`TC-MOB-*`)

### Group A — OCUDU Autonomous RF, Synchronized Hopping & Dynamic IAB (`src/ocudu`)

| Test Case ID | Req ID | Verification Objective & Steps | Exact Command / Automated Case | Expected Result |
| :--- | :---: | :--- | :--- | :--- |
| `TC-MOB-RF-001` | `MOB-RF-001` | **Tactical SON Deconfliction:** Inject neighbor cells with exact PCI collision, TS 38.211 mod-3/6/30 collisions, wraparound PRACH root overlap, and strong co-channel blue-force RSRP; verify planner selects conflict-free `{dl_arfcn, pci, prach_root_seq_idx, tx_power}`, enforces cooldown hysteresis, and expires stale neighbors. | `docker exec ocudu-cu-cp /workspace/ocudu-build/tests/unittests/ran/mobile_autonomous_rf_test --gtest_filter='*mob_rf_001*'` | **7/7 PASS**: zero exact/mod-3/6/30/PRACH collisions; power backoff applied on co-channel; cooldown honored unless `force=true`. |
| `TC-MOB-RF-002` | `MOB-RF-002` | **SFN-Aligned Synchronized Hop:** Schedule hop via `sync_hop_schedule` with 64-frame lead time (including SFN 1024 wraparound); verify `on_hop_announced` fires immediately, RU retune executes on exact `(execute_sfn, execute_slot)`, failed RU retune triggers safe rollback, replay/bad-auth rejected, and cooldown enforced. | `docker exec ocudu-cu-cp /workspace/ocudu-build/tests/unittests/scheduler/mobile_sync_hop_test --gtest_brief=1` | **7/7 PASS**: atomic hop at exact target SFN across wraparound; rollback restores prior ARFCN on RU failure; `sync_hop_status` JSON accurate. |
| `TC-MOB-RF-003` | `MOB-RF-003` | **Autonomous IAB Re-Parenting, Doppler & Group HO:** Score candidate parents by RSRP/hop/PACE/load/Doppler; verify cyclic ancestor paths rejected; verify TTT hysteresis make-before-break (`add_secondary -> promote -> release`) & emergency RLF failover; verify Doppler `delta_f_hz` and ARP-prioritized rate-paced bulk UE handover batching. | `docker exec ocudu-cu-cp /workspace/ocudu-build/tests/unittests/ran/mobile_autonomous_rf_test --gtest_filter='*mob_rf_003*'` | **6/6 PASS**: zero routing loops; make-before-break sequence verified; ARP 1 Commander UEs batched ahead of ARP 12 bulk UEs. |

### Group B — OCUDU Compromised-Node Revocation, Autonomous EW OODA & PC5 Sidelink (`src/ocudu`)

| Test Case ID | Req ID | Verification Objective & Steps | Exact Command / Automated Case | Expected Result |
| :--- | :---: | :--- | :--- | :--- |
| `TC-MOB-ATT-001` | `MOB-ATT-001` | **Signed Remote Stun/Kill Revocation:** Provision HMAC-SHA256 signing key; verify valid signed revocations across `imsi`/`supi`/`gnb_du_id`/`cert_fingerprint`, reject forged/tampered/unkeyed orders fail-closed, prevent cross-action revoke/unban replay, verify `ue_security_manager` zeroizes active UE context & blocks re-attach, verify gossip `merge_entries` and `revoke_node`/`revocation_list` commands. | `docker exec ocudu-cu-cp /workspace/ocudu-build/tests/unittests/security/mobile_revocation_test --gtest_brief=1` | **7/7 PASS**: forged orders rejected; active UE keys deterministically zeroized & re-attach blocked; concurrent lookups thread-safe. |
| `TC-MOB-ATT-002` | `MOB-ATT-002` | **Closed-Loop Autonomous EW OODA Engine:** Feed live telemetry snapshots (wideband jamming -> escape trigger, PNT 70% holdover -> `ota_iab_sync`, friendly PCI collision -> SON replan, critical threat -> `rx_only_silent` EMCON); verify per-action cooldown anti-flap, JSON `ooda_action` audit output, and `ooda_policy_set`/`ooda_status` commands. | `docker exec ocudu-cu-cp /workspace/ocudu-build/tests/unittests/defense/mobile_ooda_sidelink_test --gtest_filter='*mob_att_002*'` | **5/5 PASS**: autonomous actions fire within single evaluation cycle; repeated triggers suppressed within cooldown; valid audit JSON emitted. |
| `TC-MOB-ATT-003` | `MOB-ATT-003` | **PC5 Sidelink Pool & EMCON U2N Relay Handoff:** Validate TS 38.331 PC5 subchannel/PRB/TX-power bounds; rank authorized U2N relay UEs by RSRP/battery/load; verify `emcon_mode::rx_only_silent` or backhaul loss activates `mode_2_autonomous` fallback pool & emits valid broadcast JSON, and restores `mode_1_scheduled` on recovery. | `docker exec ocudu-cu-cp /workspace/ocudu-build/tests/unittests/defense/mobile_ooda_sidelink_test --gtest_filter='*mob_att_003*'` | **4/4 PASS**: invalid pools rejected; Mode-2 fallback activates automatically on EMCON/backhaul loss; `sidelink_pool_set`/`status` pass. |

### Group C — 5G-Testbed Multi-Transport PACE, Traffic Shedding & MCPTT/RoIP (`5g-testbed`)

| Test Case ID | Req ID | Verification Objective & Steps | Exact Command / Automated Case | Expected Result |
| :--- | :---: | :--- | :--- | :--- |
| `TC-MOB-PACE-001` | `MOB-PACE-001` | **Multi-Transport PACE State Machine:** Load `configs/mobile/pace_plan.yml`; inject link degradation across P->A->C->E; verify hysteresis & dwell anti-flap, recovery promotion, operator override/clear, live localhost UDP/TCP `LinkProber`, HTTP API (`/health`, `/status`, `/override`, `/metrics`), OCUDU DDIL profile emission, and TAK CoT PACE badge XML. | `PYTHONPATH=. pytest -v tests/mobile_ops/test_pace_orchestrator.py -k mob_pace_001` | **10/10 PASS**: deterministic P->A->C->E failover without flapping; valid DDIL profiles and TAK CoT XML generated. |
| `TC-MOB-PACE-002` | `MOB-PACE-002` | **Priority Traffic Shedding & Linux TC/DSCP:** Evaluate shedding matrix on `P` (all admitted), `A` (HD throttled), `C` (video dropped), `E` (CoT/Fires only); verify generated Linux `tc` HTB/`fq_codel`/`u32` and `iptables` DSCP/DROP rules and reject shell-injection interface names. | `PYTHONPATH=. pytest -v tests/mobile_ops/test_pace_orchestrator.py -k mob_pace_002` | **3/3 PASS**: exact bandwidth budgets & DSCP classes per tier; malformed interface names rejected fail-closed. |
| `TC-MOB-PACE-003` | `MOB-PACE-003` | **MCPTT Emergency Preemption, RoIP UDP Bridge & CoT Compression:** Exercise talkgroup floor grant/queue, emergency priority preemption revoking active routine speaker, hot-mic timeout guard, real localhost UDP 5G RTP <-> legacy radio PCM bridging with PTT keying/squelch/echo suppression, and lossless CoT compression (>=70% reduction + CRC32 tamper/XXE rejection). | `PYTHONPATH=. pytest -v tests/mobile_ops/test_mcptt_roip_bridge.py` | **11/11 PASS**: emergency caller preempts immediately; real UDP audio bridged cleanly; ATAK PLI CoT compressed **78.4%** (`730 B -> 158 B`) losslessly. |

### Group D — 5G-Testbed Attrition Failover Mesh, CRDT Sync & Split-Brain DTN (`5g-testbed`)

| Test Case ID | Req ID | Verification Objective & Steps | Exact Command / Automated Case | Expected Result |
| :--- | :---: | :--- | :--- | :--- |
| `TC-MOB-MESH-001` | `MOB-MESH-001` | **Leaderless Donor Election & Cascading Attrition:** Elect SATCOM-backed Donor across 3 vehicles; kill primary Donor and verify failover in `<3 s` with OCUDU DU F1 re-parenting patch; kill second node verifying last-man-standing local micro-core; verify split-brain dual-leader reconciliation and spoofed-score rejection. | `PYTHONPATH=. pytest -v tests/mobile_ops/test_attrition_mesh.py -k "election or failover or attrition or split_brain_dual_leader or dead_node or spoofed"` | **8/8 PASS**: sub-3s Donor promotion; cascading 3->2->1 survival; deterministic split-brain leader resolution. |
| `TC-MOB-MESH-002` | `MOB-MESH-002` | **CRDT Offline Subscriber Sync & Revocation-Wins Merge:** Verify LWW-Element-Set + Vector Clock commutativity/associativity/idempotency; reject forged/unsigned revocations; simulate split-brain where Island A revokes captured IMSI while Island B updates it and merge; validate exported Intel Aether `simapp.yaml` (`sd: "010203"`, `plmnId: "00101"`). | `PYTHONPATH=. pytest -v tests/mobile_ops/test_attrition_mesh.py -k "crdt or revocation or simapp or key_rotation"` | **5/5 PASS**: revocation strictly dominates concurrent add on split-brain merge; valid Aether `simapp.yaml` exported. |
| `TC-MOB-MESH-003` | `MOB-MESH-003` | **DTN Store-and-Forward & Narrowband Contact Drain:** Queue `EXPEDITED`/`NORMAL`/`BULK` bundles during 100% outage; verify TTL expiry, SHA-256 deduplication, bulk eviction protecting `EXPEDITED`, priority burst drain under narrowband contact cap, custody persistence until `CustodyAck`, and full end-to-end partition/attrition/re-merge CLI demo. | `PYTHONPATH=. pytest -v tests/mobile_ops/test_attrition_mesh.py -k "outage or narrowband or custody or capacity or partition_attrition or cli_demo"` | **6/6 PASS**: `EXPEDITED` revocations/fires drain first; zero bundle loss prior to `CustodyAck`; CLI `--demo` exits 0. |

### Group E — 5G-Testbed Encrypted MDL, Soldier C2 Console & A/B Recovery (`5g-testbed`)

| Test Case ID | Req ID | Verification Objective & Steps | Exact Command / Automated Case | Expected Result |
| :--- | :---: | :--- | :--- | :--- |
| `TC-MOB-OPS-001` | `MOB-OPS-001` | **Encrypted Mission Data Load & Zero-Touch Boot:** Pack `configs/mobile/mission_manifest.example.yml` with AES-256-GCM + HKDF + HMAC-SHA256; verify roundtrip, fail-closed rejection on wrong key, ciphertext/header bit-flip, expired/future window, and malformed schema; execute `zero_touch_boot.py` rendering valid defense `cu_cp.yml`, `du.yml`, `pace_plan.yml` + `--validate-cmd`. | `PYTHONPATH=. pytest -v tests/mobile_ops/test_soldier_mdl_c2.py -k TestMobOps001` | **7/7 PASS**: tampered/expired/wrong-key `.mdl` bundles fail closed; rendered OCUDU defense YAML passes validation with zero manual edits. |
| `TC-MOB-OPS-002` | `MOB-OPS-002` | **Push-Button Battle-Drill C2 Console & TAK CoT Overlay:** Verify exact `DEF-OAM-001` HMAC signature formula & audit redaction; trigger all 5 Battle Drills (`convoy_otm`, `emcon_silent_approach`, `isr_surge`, `fob_overwatch`, two-step `emergency_zeroize`); validate TAK CoT 2.0 XML via ElementTree + real localhost UDP/TCP delivery; test live HTTP C2 server endpoints (`/`, `/api/status`, `/api/drill`, `/api/zeroize`, `/api/cot`). | `PYTHONPATH=. pytest -v tests/mobile_ops/test_soldier_mdl_c2.py -k TestMobOps002` | **4/4 PASS**: all 5 drills dispatch valid HMAC commands; unconfirmed zeroize rejected; TAK CoT 2.0 XML delivered cleanly over UDP/TCP. |
| `TC-MOB-OPS-003` | `MOB-OPS-003` | **Immutable A/B Slot Watchdog Rollback:** Stage update to standby slot; verify commit requires healthy probes across all 5 subsystems (`ocucp`, `ocuup`, `odu`, `pace`, `mesh`); simulate repeated boot crashes and watchdog health failures verifying automatic deterministic rollback to `last_good_slot` with JSONL audit trail. | `PYTHONPATH=. pytest -v tests/mobile_ops/test_soldier_mdl_c2.py -k TestMobOps003` | **3/3 PASS**: unhealthy/crashing slot automatically rolls back to last-known-good slot; audit log records rollback reason. |

### Group F — Cross-Repository Live End-to-End 5G SA Verification

| Test Case ID | Req ID | Verification Objective & Steps | Exact Command | Expected Result |
| :--- | :---: | :--- | :--- | :--- |
| `TC-MOB-E2E-001` | All `MOB-*` & `DEF-*` | **Live Integrated 5G SA Stack:** Compile integrated `feat/mobile-ops-ready` `ocucp`, `ocuup`, `odu`; run full automated attach with Intel Aether 5GC + ZMQ RF Broker + Duranta 5G NR UE; verify ICMP data plane (`10.45.0.x -> 10.53.20.2`), tshark PCAP handshakes, and live `[REDACTED]` key logs. | `make e2e-baseline && grep -q "\[REDACTED len=32 fp=" logs/ocudu/cu_cp.log` | **PASS**: 5/5 ICMP replies (0% packet loss), NGSetup/F1Setup/RRC PCAP PASS, zero raw AS keys in logs. |
