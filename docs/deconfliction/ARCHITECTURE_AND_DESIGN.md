# Co-Located Mobile 5G Network Deconfliction (`CND-ICI`) — Architecture & Design

## 1. Operational Problem

Mobile private 5G networks (vehicle-mounted tactical bubbles, expeditionary command posts, emergency-response COWs, or autonomous industrial mobile cells) operate independent 5G Cores and RANs with no Xn interface between them. When two mobile networks operating on the same NR carrier (e.g., Band n78, `dl_arfcn=632628`, 20 MHz / 51 PRBs, 30 kHz SCS) move within RF range:

- **Downlink ICI (`DU_B -> UE_A`, `DU_A -> UE_B`):** Overlapping PDSCH/PDCCH transmissions cause DL BLER surges, CQI collapse, throughput stalls, and — if unchecked — PBCH failure (`N310`/`T310` Radio Link Failure) and mis-reestablishment onto the foreign network.
- **Uplink ICI (`UE_B -> DU_A`, `UE_A -> DU_B`):** Overlapping PUSCH/PUCCH transmissions degrade UL SINR and trigger HARQ-ACK/PUSCH CRC bursts.
- **PCI / PRACH Collisions:** Co-channel cells sharing exact PCI, `PCI mod 3` (PSS/PDSCH DMRS), `PCI mod 6`, `PCI mod 30` (UL sequence group), or overlapping PRACH logical root sequences suffer compounded control/synchronization degradation.

## 2. System Architecture

```mermaid
flowchart TB
    subgraph Sensing["Layer 1: Multi-Signal Real-Time Sensing"]
        DU_MET["OCUDU DU WebSocket metrics_subscribe\n(DL/UL BLER, CQI, PUSCH/PUCCH SINR)"]
        CU_NEIGH["OCUDU CU-CP mobility_observed_neighbors\n(3GPP UE MeasurementReport: Foreign PCI, RSRP, SIR)"]
        PEER_NET["Optional HMAC-SHA256 Peer Gossip\n(/api/v1/peer/negotiate, DDIL Autonomous Fallback)"]
    end

    subgraph Brain["Layer 2: CND-ICI Orchestrator (services/network_deconfliction)"]
        DET["IciDetector\n(EWMA + Onset/Clear Dwell + PCI Collision Classifier)"]
        ROLE["Role & Partition Resolver\n(Cooperative Tie-Break OR Zero-Backhaul PCI Order)"]
        PART["Orthogonal PRB Partitioner\n(Pairwise-Disjoint Subbands, 0 Overlap)"]
        FSM["Escalating Tier State Machine\n(Cooldown Anti-Flap + Auto-Recovery)"]
    end

    subgraph RAN["Layer 3: Zero-to-Minimal Downtime OCUDU RAN Actuators"]
        T1["Tier 1 (0 ms downtime)\nstealth_power_set\n(DL TX Backoff + UL SINR Cap)"]
        T2["Tier 2 (0 ms downtime)\nicic_mask_set\n(Data-Plane UE PDSCH/PUSCH ICIC Mask)"]
        T3["Tier 3 (Minimal downtime)\nson_observe_neighbor + son_plan\n(MOB-RF-001 Clean ARFCN/PCI/PRACH)"]
    end

    DU_MET --> DET
    CU_NEIGH --> DET
    PEER_NET --> ROLE
    DET --> FSM
    ROLE --> PART --> FSM
    FSM --> T1
    FSM --> T2
    FSM --> T3
```

## 3. Native OCUDU C++ RAN Enhancements (`src/ocudu`)

### 3.1 Zero-Downtime Data-Plane ICIC PRB Mask (`icic_prb_mask`)

A critical architectural discovery during design review was that OCUDU's existing anti-jam `prb_notch_mask` in `carrier_subslot_resource_grid::collides()` blocks **all 14 OFDM symbols** across every notched CRB:
1. On **UL**, notching either half of the carrier blocks band-edge **PUCCH** hops (`CRB 0..6` and `44..50`), halting HARQ-ACK/SR/CSI feedback and causing immediate UE RLF.
2. On **DL**, `antijam_controller` strips `protected_common_mask` (`CRB 3..26` for SSB + CORESET#0) out of `dl_prb_notch_mask`, neutralizing a lower-half `[0..25]` notch to `[0..2]` so both cells still collide on `[3..26]`.

**Solution (`lib/scheduler/cell/resource_grid.{h,cpp}`, `intra_slice_scheduler.cpp`, `ue_cell_grid_allocator.cpp`, `inter_slice_scheduler.cpp`, `antijam_controller.{h,cpp}`):**
- Added a persistent, lock-free seqlock-updated **`icic_prb_mask`** (`set_dl_icic_prb_mask` / `set_ul_icic_prb_mask`) on `cell_resource_allocator` exposed via `used_crbs_for_ue_data()` / `used_prbs_for_ue_data()`.
- Dedicated UE PDSCH and PUSCH allocators consult `used_{crbs,prbs}_for_ue_data()`, strictly confining UE data grants to the network's assigned PRB subband on the very next 0.5 ms slot.
- Control and broadcast channels (**SSB, CORESET#0, PDCCH, SIB1, Paging, PRACH, RAR, Msg3, Msg4, and band-edge PUCCH**) continue calling `collides()` / `used_{crbs,prbs}()` unchanged — guaranteeing **0 ms UE downtime** and full asymmetric partitioning (e.g., Network A uses `[0..25]`, Network B uses `[26..50]`).
- Built-in safety guardrail rejects any mask attempting to block 100% of cell PRBs.

### 3.2 CU-CP Blind Foreign Neighbor PCI Tap (`mobility_observed_neighbors`)

In `lib/cu_cp/cell_meas_manager/cell_meas_manager_impl.{h,cpp}`:
- `cell_meas_manager::report_measurement()` taps **every** NR neighbor cell reported by any attached UE in standard 3GPP TS 38.331 `MeasurementReport`s — **including unknown/foreign PCIs absent from `cfg.cells`** — before known-neighbor mobility filtering runs.
- Converts TS 38.133 RSRP indices (`0..127`) into dBm (`index - 156.0`), computes `estimated_sir_db = serving_rsrp_dbm - neighbor_rsrp_dbm`, tracks `reporting_ue_count` and `is_known_neighbor`, bounds storage to 64 LRU entries, and serves filtered snapshots via the new `mobility_observed_neighbors` WebSocket command (`viewer` role).
- Configured on CU-CP with `report_type: periodical`, `periodic_ho_rsrp_offset_db: -1`, and no pre-listed `ncells` — instructing standard 3GPP NR UEs (including Duranta UE) to run blind intra-frequency PSS/SSS/PBCH-DMRS neighbor discovery with zero handover disruption.

### 3.3 Live Tactical SON Runtime Wiring (`MOB-RF-001`)

In `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_rf_remote_commands.{h,cpp}` and `o_du_high_unit_factory.cpp`:
- Instantiates a thread-safe `tactical_son_runtime` wrapping `defense::tactical_son_planner`, seeded at DU startup from the active cell `(dl_f_ref_arfcn, pci, prach_root_sequence_index)` plus authorized non-overlapping Band n78 ARFCN offsets (`±1334` / `+2668` ARFCN steps ≈ ±20 / +40 MHz), PCI pool `[tactical_son_pci_min..tactical_son_pci_max]`, and circularly separated PRACH root candidates.
- Exposes `son_observe_neighbor`, `son_plan`, and `son_status` WebSocket commands and connects `defense_ooda_engine`'s `on_replan_son` callback.

### 3.4 YAML Feature Toggle & Hardened RBAC (`DEF-OAM-001`)

- Added default-off YAML toggle `defense.deconfliction_enabled: false` (`du_high_config.h`, CLI11 schema, YAML writer). When `false` (and `antijam_enabled: false`), no ICIC/SON commands are registered and baseline 5G behavior is bit-for-bit untouched.
- Mapped all new commands in `remote_command_dispatcher.cpp` (`fail_closed_unmapped: true` compatible) and `services/soldier_c2_console/ocudu_oam_client.py`:
  - `viewer`: `icic_status`, `son_status`, `mobility_observed_neighbors`, `metrics_subscribe`, `metrics_unsubscribe`
  - `operator`: `icic_mask_set`, `son_observe_neighbor`, `son_plan`, `stealth_power_set`, `lpi_set`

## 4. CND-ICI Coordinator Service (`services/network_deconfliction/`)

A lightweight, stdlib + PyYAML Python 3.11+ service deployed per independent mobile network:

### 4.1 3-Tier Escalation & Auto-Recovery Policy

| Tier | Trigger | Actuation | UE Downtime |
| :--- | :--- | :--- | :--- |
| **`TIER_0_NOMINAL`** | Clean RF (`clear_dwell_s` elapsed) | `icic_mask_set(clear=true)` + `stealth_power_set(0.0, 0.0)` | **0 ms** |
| **`TIER_1_POWER_BACKOFF`** | `MILD_ICI` confirmed (`onset_dwell_s`) | Adaptive DL TX gain backoff & UL SINR cap (`stealth_power_set`), dynamically bounded by own-UE CQI/PUSCH SNR floor | **0 ms** |
| **`TIER_2_ORTHOGONAL_ICIC`** | `SEVERE_ICI` confirmed OR `TIER_1` persists >= `tier1_to_tier2_persist_s` | Strictly disjoint UL/DL UE PRB subbands (`icic_mask_set`) + conservative power backoff | **0 ms** |
| **`TIER_3_CARRIER_MIGRATION`** | `CRITICAL_COLLISION` (exact PCI or severe + mod-3 collision) OR persistent `TIER_2` (`carrier_migration_enabled: true`) | `SECONDARY_YIELD` network feeds neighbor observations to OCUDU `son_observe_neighbor` + invokes `son_plan` to compute a conflict-free `(dl_arfcn, pci, prach_root)` for make-before-break handover (dual-cell) or carrier retune (`sync_hop_schedule`) while maintaining Tier-2 ICIC protection | **Minimal (~20–40 ms MBB HO)** |

### 4.2 Cooperative Tie-Breaking & DDIL Zero-Backhaul Fallback

- **Cooperative Mode (`peer_coordination.enabled: true`):** Peers exchange signed JSON state over `POST /api/v1/peer/negotiate` using HMAC-SHA256 (`PeerMessageSigner`, constant-time verification, timestamp skew window + nonce replay cache). Deterministic ranking `(mission_priority, active_ue_count, -gnb_id, network_id)` guarantees all peers agree on identical non-overlapping partition indices (`0..N-1`) and `PRIMARY_HOLD` vs `SECONDARY_YIELD` roles — eliminating simultaneous flapping.
- **Autonomous Zero-Backhaul DDIL Fallback:** When peer backhaul is unavailable or disabled (`peer_coordination.enabled: false`), each network deterministically derives its orthogonal partition from its rank among observed co-channel PCIs (`local_pci < foreign_pci -> Partition 0`, `local_pci > foreign_pci -> Partition 1`) — so two completely uncoordinated networks sensing each other's PCIs over the air still converge to **strictly disjoint PRB halves with zero IP connectivity between them**.

### 4.3 Optional Class-B dApp Bridge

`OcuduOamActuator` is the primary live actuator. When `dapp_e3_bridge.enabled: true`, `DappPrbBlankingActuator` mirrors computed PRB masks to DeepSig's `dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py` for deployments running `ocudu-dapp-platform`.

## 5. ZMQ Virtual RF Broker Enhancements (`tools/zmq-rf-broker/`)

Extended `channel_matrix.{hpp,cpp}` with two backward-compatible runtime JSON commands:
- `{"cmd":"set_freq","node":"du_a","center_freq_hz":3489420000,"bandwidth_hz":20000000}`: computes linear spectral overlap `max(0, 1 - |f_tx - f_rx| / min(bw_tx, bw_rx))` when both endpoints have `center_freq_hz > 0` (legacy `0.0` preserves `1.0` co-channel behavior).
- `{"cmd":"set_noise","node":"ue_a","noise_dbfs":-75.0}`: injects deterministic calibrated per-RX complex AWGN (`<= -160 dBFS` disables).

## 6. YAML Configuration Toggle Reference

| Config File | Key | Default | Effect When `false` |
| :--- | :--- | :--- | :--- |
| OCUDU DU YAML (`configs/ocudu/du_deconflict_*.yml`) | `defense.deconfliction_enabled` | `false` | Suppresses `icic_mask_set`/`icic_status`/`son_*` command registration |
| OCUDU DU YAML | `defense.stealth_power_enabled` | `false` | Suppresses `stealth_power_set` |
| OCUDU DU YAML | `defense.tactical_son_enabled` | `false` | Suppresses Tactical SON planner initialization |
| CND-ICI YAML (`configs/deconfliction/network_*.yml`) | `enabled` | `true` | Observe-only telemetry mode (zero OAM mutations) |
| CND-ICI YAML | `peer_coordination.enabled` | `true` | Forces pure zero-backhaul autonomous DDIL fallback |
| CND-ICI YAML | `mitigation.power_backoff_enabled` | `true` | Skips Tier 1 power backoff |
| CND-ICI YAML | `mitigation.prb_partitioning_enabled` | `true` | Skips Tier 2 orthogonal PRB partitioning |
| CND-ICI YAML | `mitigation.carrier_migration_enabled` | `true` | Caps escalation at Tier 2 (no Tier 3 SON replan) |
| CND-ICI YAML | `dapp_e3_bridge.enabled` | `false` | Disables optional Class-B dApp E3 bridge |
