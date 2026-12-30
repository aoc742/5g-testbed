# Mobile Ops Workstream 4: Leaderless Attrition Failover Mesh, Distributed CRDT Sync & Split-Brain DTN Bundle Router

**Branch:** `feat/mobile-attrition-mesh`  
**Requirements Covered:** `MOB-MESH-001`, `MOB-MESH-002`, `MOB-MESH-003`  
**Test Suite:** `tests/mobile_ops/test_attrition_mesh.py`  
**Reference Config:** `configs/mobile/attrition_mesh.yml`

---

## 1. Purpose & Operational Significance

In contested, mobile, and DDIL (Denied, Disrupted, Intermittent, Limited) tactical 5G deployments, a convoy or dispersed tactical element cannot depend on a single static gNB Donor or centralized 5G Core:

1. **Kinetic / Electronic Warfare Attrition (`MOB-MESH-001`):** If the primary SATCOM-backed Donor vehicle (hosting the active OCUDU CU-CP and Intel Aether SD-Core) is destroyed or jammed, surviving vehicles must autonomously detect heartbeat loss and promote the best surviving standby micro-5GC/CU-CP in **under 3 seconds**, re-parenting surviving OCUDU Distributed Units (`f1ap.cu_cp_addr`, SCTP `38472`) without human intervention — surviving cascading attrition all the way down to a **single last-man-standing autonomous micro-core** (`ISOLATED_MICRO_CORE`).
2. **Offline Cross-Vehicle Authentication & Compromised-UE Kill Switch (`MOB-MESH-002`):** Every vehicle micro-core must authenticate any unit 5G USIM (`IMSI`, `K`, `OPc`, ARP priority, S-NSSAI `SST=1 / SD=010203`) completely offline. Conversely, if a soldier's handset is captured in one disconnected convoy island, its revocation must propagate as a cryptographically authenticated **HMAC-SHA256 tombstone** that **strictly dominates** any concurrent or newer subscriber update when islands reconnect — preventing adversary network re-entry while rejecting forged denial-of-service revocations fail-closed.
3. **Zero-Loss Intermittent Re-Merge (`MOB-MESH-003`):** When tactical islands operate under 100% backhaul blackout and briefly regain a narrowband PACE contact window (e.g., 9.6 kbps HF/UHF Emergency link), Delay-Tolerant Networking (DTN) must store bundles reliably, prune stale TTL data, deduplicate replays, drain **`EXPEDITED`** traffic (revocations, fires, flash alerts) strictly before **`NORMAL`** (ATAK CoT, C2 chat) and **`BULK`** (ISR clips, logs), and retain custody until an explicit **`CustodyAck`** confirms handoff.

---

## 2. Architecture & Technical Details

### 2.1 System Overview

```mermaid
flowchart TB
    subgraph Vehicle["Tactical Vehicle Node (AttritionMeshNode)"]
        LE["LeaderElectionNode<br/>(Weighted Term Consensus)"]
        DF["DonorFailoverController<br/>(Micro-5GC / OCUDU F1 Re-Parent)"]
        CRDT["SubscriberCRDTStore<br/>(LWW-Element-Set + VectorClock + HMAC Tombstones)"]
        DTN["DtnBundleRouter<br/>(RFC 9171 Priority Queues + CustodyAck)"]
        LE -->|LEADER / FOLLOWER / SplitBrainResolution| DF
        CRDT -->|simapp.yaml / JSON| AETHER["Local Intel Aether SD-Core<br/>(AMF / SMF / BESS-UPF)"]
        DF -->|f1ap.cu_cp_addr patch| OCUDU["OCUDU DU / CU-CP<br/>(SCTP 38472 / 38412)"]
        CRDT <-->|EXPEDITED Revocation / CRDT Sync Bundles| DTN
    end

    DTN <-->|"Opportunistic PACE Contact Window<br/>(SATCOM / LTE / Mesh / HF)"| PEER["Peer Vehicle AttritionMeshNode"]
    LE <-->|"Heartbeats & ElectionProposals"| PEER
```

### 2.2 `MOB-MESH-001` — Weighted Term Leader Election & Attrition Failover

Implemented in:
- `services/attrition_mesh/models.py`
- `services/attrition_mesh/leader_election.py`
- `services/attrition_mesh/donor_failover.py`

#### Capability Weighting Formula
For every alive vehicle (`alive == True`), `NodeCapabilities.compute_score()` computes a deterministic priority score (dead nodes always score `-1.0`):

$$\text{Score} = W_{\text{satcom}} \cdot \mathbb{I}_{\text{SATCOM}} + W_{\text{pace}} \cdot \frac{\text{PACE}}{4} + W_{\text{rf}} \cdot \text{RF}_{\text{health}} + W_{\text{batt}} \cdot \frac{\text{Battery}\%}{100} + \min\left(W_{\text{ue\_cap}},\; \text{UEs} \cdot W_{\text{ue\_step}}\right)$$

Default tactical weights (`configs/mobile/attrition_mesh.yml`):
- `satcom_backhaul = 45.0` (ensures any alive SATCOM-backed vehicle strongly outranks non-SATCOM peers)
- `pace_tier = 25.0` (`PRIMARY=4`, `ALTERNATE=3`, `CONTINGENCY=2`, `EMERGENCY=1`, `DENIED=0`)
- `rf_health = 20.0` (normalized `0.0..1.0`)
- `battery = 10.0` (`0..100%`)
- `active_ue_bonus_cap = 2.0` (`0.2` per active UE)

Anti-spoofing: Voters recompute candidate scores directly from `proposal.capabilities` rather than trusting claimed `candidate_score` fields.

#### Failover Lifecycle & Cascading Attrition

```mermaid
stateDiagram-v2
    [*] --> STANDBY_MICRO_CORE
    STANDBY_MICRO_CORE --> PROMOTING : Elected LEADER (HB timeout > 1.5s)
    PROMOTING --> ACTIVE_DONOR : alive_nodes >= 2 (F1 DU Re-Parent)
    PROMOTING --> ISOLATED_MICRO_CORE : alive_nodes == 1 (Last-Man-Standing)
    ACTIVE_DONOR --> ISOLATED_MICRO_CORE : All peers destroyed
    ACTIVE_DONOR --> STANDBY_MICRO_CORE : Split-brain step-down
    ISOLATED_MICRO_CORE --> ACTIVE_DONOR : Reconnected & won split-brain
    ISOLATED_MICRO_CORE --> STANDBY_MICRO_CORE : Reconnected & lost split-brain
    ACTIVE_DONOR --> DECOMMISSIONED : Vehicle destroyed
    STANDBY_MICRO_CORE --> DECOMMISSIONED : Vehicle destroyed
```

- **Sub-3-second Failover:** Default `heartbeat_interval_s = 0.4s` and `heartbeat_timeout_s = 1.5s`. On primary Donor loss, followers detect timeout at `> 1.5s`, elect the highest-scoring survivor in one deterministic round, promote its local standby Aether micro-5GC + OCUDU CU-CP, and emit `DuReparentAction` objects containing exact OCUDU DU YAML patches (`gnb_id`, `f1ap.cu_cp_addr`, `f1ap.port: 38472`).
- **Dynamic Quorum for Attrition:** Quorum is calculated over currently reachable alive nodes (`floor(alive / 2) + 1`), allowing clean `3 -> 2 -> 1` degradation down to a single `ISOLATED_MICRO_CORE`.
- **Split-Brain Dual-Leader Reconciliation:** When two partitioned leaders reconnect and exchange `HeartbeatMessage`s, both evaluate the strict total order `(term, verified_score, node_id)`. The lower-ranked leader immediately steps down to `FOLLOWER` / `STANDBY_MICRO_CORE`, adopts `max(local_term, remote_term)`, records a `SplitBrainResolution` audit entry, and re-parents its local DU(s) to the winning Donor's `cu_cp_ip`.

---

### 2.3 `MOB-MESH-002` — Distributed Subscriber CRDT & Signed Revocation Gossip

Implemented in: `services/attrition_mesh/subscriber_crdt.py`

- **Data Structure:** State-based **LWW-Element-Set** coupled with a sparse **VectorClock** (`dict[node_id, int]` omitting zero counts) over validated `SubscriberProfile` records (`imsi`, `k_hex`, `opc_hex`, `arp_priority`, `access_identity`, `slice_sst`, `slice_sd`, `plmn_id`, `sequence_number`, `msisdn`, `dnn_list`).
- **Semilattice Convergence:** Concurrent Add updates to the same IMSI resolve via the strict total order `(timestamp, origin_node, sha256(canonical_profile))`. Verified revocations resolve via earliest `(timestamp, nonce, signature_hex)`. This mathematically guarantees:
  - **Commutativity:** $\text{merge}(A, B) = \text{merge}(B, A)$
  - **Associativity:** $\text{merge}(\text{merge}(A, B), C) = \text{merge}(A, \text{merge}(B, C))$
  - **Idempotency:** $\text{merge}(A, A) = A$
- **Fail-Closed HMAC-SHA256 Revocations:** Every `SignedRevocation` is authenticated over `REVOKE|v1|{imsi}|{revoked_by}|{reason}|{timestamp:.6f}|{nonce}|{key_id}` using multi-key rotation support (`revocation_keys: dict[key_id, secret]`) and constant-time `hmac.compare_digest()`. Unsigned, tampered, unknown-key, or forged revocations raise `InvalidRevocationSignatureError` on local apply and are rejected/counted during gossip merge without mutating state.
- **Revocation-Wins-Over-Add Invariant:** `is_active(imsi)` holds iff `imsi in adds and imsi not in revocations`. Even if a disconnected island updates a captured IMSI at a newer timestamp (`t=900` vs revocation `t=200`), merging in either order permanently revokes the IMSI across every vehicle.
- **Intel Aether Export:** `export_aether_simapp_yaml()` and `export_aether_json()` emit schema-compliant Intel Aether SD-Core `simapp.yaml` manifests (`configuration.subscribers`, `device-groups`, `network-slices` with `sst: "1"`, `sd: "010203"`, `plmnId: "00101"`) containing exclusively active (non-revoked) subscribers.

---

### 2.4 `MOB-MESH-003` — RFC 9171-Inspired DTN Bundle Store-and-Forward Router

Implemented in: `services/attrition_mesh/dtn_bundle_router.py`

- **Strict Priority Scheduling:** `EXPEDITED` (`2`) > `NORMAL` (`1`) > `BULK` (`0`), FIFO by `(created_at, bundle_id)` within each tier.
- **Deterministic Deduplication & Safeguards:**
  - `bundle_id = SHA-256("BPv7|{src}|{dst}|{prio}|{type}|{created_at:.6f}|{seq}|" || payload)`. Replayed bundles are silently deduplicated via a TTL-bounded seen-ID cache.
  - Hop limits (`hop_count >= hop_limit`) prevent routing loops.
  - `prune_expired(now)` evicts expired bundles (`now >= created_at + ttl_seconds`) from pending, in-flight, and custody stores.
  - Capacity protection (`max_queue_bytes`) evicts lowest-priority `BULK` bundles first to guarantee admission of `EXPEDITED` revocations/alerts.
- **Custody Transfer (`CustodyAck`):** Bundles with `custody_requested=True` remain stored in `_custody_store` across link drops. Upon contact-window drain (`drain_contact_window()`), transmitted custody bundles enter `_in_flight` and are **only released** when `acknowledge_custody(CustodyAck(status="ACCEPTED"))` is received from the next custodian. Unacknowledged bundles automatically re-queue after `custody_retransmit_s`.

---

## 3. Configuration & Usage Examples

### 3.1 Reference Configuration (`configs/mobile/attrition_mesh.yml`)

```yaml
mesh:
  cluster_id: "tactical-convoy-alpha-01"
  plmn_id: "00101"
  tac: 7
  slice_sst: 1
  slice_sd: "010203"

election:
  heartbeat_interval_s: 0.4
  heartbeat_timeout_s: 1.5
  max_failover_window_s: 3.0
  weights:
    satcom_backhaul: 45.0
    pace_tier: 25.0
    rf_health: 20.0
    battery: 10.0
```

### 3.2 CLI Execution & Aether `simapp.yaml` Export

```bash
# Run built-in tactical attrition + revocation + DTN demo and export synced Aether simapp.yaml
PYTHONPATH=. /home/austin/testbed-mobile-worktrees/py-venv/bin/python \
  -m services.attrition_mesh \
  --config configs/mobile/attrition_mesh.yml \
  --demo \
  --export-simapp /tmp/simapp_synced.yaml
```

### 3.3 Python Service API Example

```python
from services.attrition_mesh import (
    AttritionMeshCluster,
    BundlePriority,
    MeshConfig,
    PaceTier,
    SubscriberProfile,
)

cfg = MeshConfig.from_yaml("configs/mobile/attrition_mesh.yml")
cluster = AttritionMeshCluster(cfg, initial_time=0.0)
cluster.elect_all_partitions(now=0.0)  # veh-alpha (SATCOM) elected ACTIVE_DONOR

# Offline revocation on veh-alpha packaged into an EXPEDITED custody DTN bundle
rev = cluster.nodes["veh-alpha"].crdt.revoke_subscriber(
    "001010123456782", reason="captured_handset", timestamp=10.0
)
bundle = cluster.nodes["veh-alpha"].dtn.create_revocation_bundle(rev, created_at=10.0)
cluster.nodes["veh-alpha"].dtn.enqueue(bundle, now=10.0)

# Reconnect islands over narrowband Emergency link -> split-brain heal + EXPEDITED drain
report = cluster.heal_partitions(
    now=15.0, pace_tier=PaceTier.EMERGENCY, bandwidth_bps=9600, contact_duration_s=2.0
)
simapp_yaml = cluster.nodes[report.winning_leader_id].crdt.export_aether_simapp_yaml()
```

### 3.4 Running the Automated Verification Suite

```bash
/home/austin/testbed-mobile-worktrees/py-venv/bin/pytest -v tests/mobile_ops/test_attrition_mesh.py
```

---

## 4. Formal Test Cases & Requirements Traceability Table

| Req ID | Test Case ID | Pytest Function (`tests/mobile_ops/test_attrition_mesh.py`) | Verification Objective & Pass Criteria |
| :--- | :--- | :--- | :--- |
| `MOB-MESH-001` | `TC-MESH-001` | `test_initial_election_prefers_satcom_backed_node` | Verifies initial election selects SATCOM-backed `veh-alpha` over non-SATCOM peers with higher battery/UEs and parents all DUs to `10.53.1.10`. |
| `MOB-MESH-001` | `TC-MESH-002` | `test_primary_donor_destruction_failover_under_3s_and_du_reparenting` | Destroys `veh-alpha`; confirms heartbeat timeout promotes `veh-bravo` in `< 3.0 s` and generates valid OCUDU F1 re-parenting actions (`f1ap.cu_cp_addr=10.53.1.30`, SCTP `38472`). |
| `MOB-MESH-001` | `TC-MESH-003` | `test_realtime_failover_completes_well_under_3_seconds` | Validates wall-clock real-time timeout and promotion completes well under `3.0 s`. |
| `MOB-MESH-001` | `TC-MESH-004` | `test_cascading_attrition_3_to_2_to_1_last_man_standing` | Destroys `veh-alpha` then `veh-bravo`; confirms 3 -> 2 -> 1 cascading attrition keeps `veh-charlie` operational as `ISOLATED_MICRO_CORE`. |
| `MOB-MESH-001` | `TC-MESH-005` | `test_split_brain_dual_leader_equal_term_reconciles_by_weight` | Reconnects two equal-term partitioned leaders; confirms lower-weight `veh-bravo` steps down to `STANDBY_MICRO_CORE` and re-parents DUs to `veh-alpha`. |
| `MOB-MESH-001` | `TC-MESH-006` | `test_split_brain_dual_leader_higher_term_wins_and_lower_term_steps_down` | Reconnects dual leaders with unequal terms (`3` vs `1`); confirms lower-term leader steps down cleanly and adopts term `3`. |
| `MOB-MESH-001` | `TC-MESH-007` | `test_dead_node_cannot_win_election_and_yaml_config_loads` | Verifies dead SATCOM node scores `-1.0` and cannot win; validates `configs/mobile/attrition_mesh.yml` loading. |
| `MOB-MESH-001` | `TC-MESH-008` | `test_spoofed_candidate_score_in_proposal_is_ignored` | Negative security test: confirms voters recompute score from `NodeCapabilities`, rejecting inflated `candidate_score`. |
| `MOB-MESH-002` | `TC-MESH-009` | `test_crdt_semilattice_commutativity_associativity_idempotency` | Verifies 3-node offline convergence, vector-clock dominance/concurrency, and exact canonical digest equality for commutative, associative, and idempotent merges. |
| `MOB-MESH-002` | `TC-MESH-010` | `test_forged_unsigned_and_tampered_revocations_rejected_fail_closed` | Security test: confirms unsigned, wrong-key forged, tampered-field, unknown-key, and poisoned-gossip revocations are rejected fail-closed. |
| `MOB-MESH-002` | `TC-MESH-011` | `test_split_brain_revocation_strictly_wins_over_newer_add` | Island A revokes captured IMSI at `t=200` while Island B updates it at `t=900`; confirms revocation strictly dominates in both merge directions and blocks local re-add. |
| `MOB-MESH-002` | `TC-MESH-012` | `test_aether_simapp_yaml_and_json_export_format_valid` | Confirms exported Intel Aether `simapp.yaml` and JSON match `configs/aether/simapp.yaml` schema (`sd: "010203"`, `plmnId: "00101"`) and omit revoked IMSIs. |
| `MOB-MESH-002` | `TC-MESH-013` | `test_key_rotation_and_subscriber_profile_validation` | Verifies rotated HMAC key (`tac-rev-k2`) verification across peers and strict validation of malformed IMSI/ARP/S-NSSAI inputs. |
| `MOB-MESH-003` | `TC-MESH-014` | `test_store_during_outage_ttl_expiration_and_deduplication` | Verifies 100% outage storage, SHA-256 duplicate replay rejection, hop-limit enforcement, and TTL expiration pruning. |
| `MOB-MESH-003` | `TC-MESH-015` | `test_narrowband_contact_window_drains_expedited_before_normal_and_bulk` | Verifies 9.6 kbps Emergency contact window drains `EXPEDITED` strictly before `NORMAL` and `BULK` within the exact byte budget. |
| `MOB-MESH-003` | `TC-MESH-016` | `test_custody_transfer_persists_until_valid_custody_ack` | Verifies custody persists across dropped links and refused ACKs, re-queues on timeout, and releases custody ONLY on `ACCEPTED` `CustodyAck`. |
| `MOB-MESH-003` | `TC-MESH-017` | `test_queue_capacity_evicts_bulk_to_admit_expedited` | Verifies buffer overflow evicts `BULK` to protect `EXPEDITED` while rejecting `BULK` when full of `EXPEDITED`. |
| `MOB-MESH-001..003` | `TC-MESH-018` | `test_partition_attrition_revocation_and_narrowband_remerge` | End-to-end integration: partition + kinetic attrition + captured UE revocation + narrowband re-merge -> single leader, `EXPEDITED` revocation applied via DTN, `BULK` held in custody, synced Aether `simapp.yaml` excludes captured UE. |
| `MOB-MESH-001..003` | `TC-MESH-019` | `test_cli_demo_and_simapp_export` | Validates CLI `--demo --export-simapp` end-to-end execution against `configs/mobile/attrition_mesh.yml`. |


---

## Enabling & Disabling via YAML Configuration

All Workstream 4 Attrition Mesh, CRDT, and DTN features are toggled in `configs/mobile/attrition_mesh.yml` (see [YAML_FEATURE_TOGGLES.md](YAML_FEATURE_TOGGLES.md)):

```yaml
election:
  enabled: true                         # MOB-MESH-001 (set false to disable leaderless donor election)
subscriber_crdt:
  enabled: true                         # MOB-MESH-002 (set false to disable offline CRDT sync)
dtn:
  enabled: true                         # MOB-MESH-003 (set false to reject DTN bundle ingestion)
```
