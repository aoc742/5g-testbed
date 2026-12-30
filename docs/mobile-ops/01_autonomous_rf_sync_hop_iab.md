# Mobile Ops Workstream 1: Autonomous RF Self-Planning (Tactical SON), Synchronized Bubble Hopping & Dynamic IAB Re-Parenting

This guide documents the OCUDU RAN-layer capabilities implemented on branch `feat/mobile-autonomous-rf-hop` (integrated into `feat/mobile-ops-ready` in `src/ocudu`) covering **`MOB-RF-001`**, **`MOB-RF-002`**, and **`MOB-RF-003`**.

---

## 1. Operational Purpose & Tactical Significance

In continuous On-The-Move (OTM) operations, vehicles and UAV relays drive into overlapping RF footprints, encounter moving wideband jammers, and cross donor boundaries at 60-150+ km/h. Static commercial cellular planning fails immediately:

1. **Blue-Force RF Fratricide (`MOB-RF-001`):** Two friendly mobile 5G bubbles configured with the same PCI or overlapping PRACH root sequences jam each other when convoys converge. Tactical SON autonomously scans neighbor cells and re-plans PCI, ARFCN, PRACH root sequence, and TX power with zero engineer input.
2. **Desynchronized Escape Hopping (`MOB-RF-002`):** Retuning only the gNB leaves attached UEs stranded in cell-search mode. Coordinated SFN-aligned frequency hopping announces the target ARFCN and exact future execution SFN (`execute_sfn`, mod 1024) ahead of time so the entire bubble hops atomically on the same frame boundary.
3. **Convoy Relay Breaks & Signaling Storms (`MOB-RF-003`):** Static IAB parents break over terrain; moving `mIAB` vehicles trigger simultaneous handovers for every soldier aboard. Autonomous multi-hop parent scoring (RSRP + hop count + PACE tier + load + Doppler), loop-free ancestor checks, make-before-break NR-DC switching, Doppler pre-compensation, and ARP-prioritized group handover batching keep moving squads connected.

---

## 2. Technical Architecture & Implementation (`src/ocudu`)

### 2.1 `MOB-RF-001`: Autonomous RF Self-Planning & Tactical SON
* **Files:** `include/ocudu/ran/defense/tactical_son_planner.h`, `lib/ran/defense/tactical_son_planner.cpp` (compiled into `ocudu_ran`).
* **Algorithm:**
  * Ingests `neighbor_cell_observation { pci, dl_arfcn, rsrp_dbm, prach_root_seq_idx, is_friendly_blue, observed_at }` with automatic stale-entry TTL expiry.
  * Evaluates every candidate `(dl_arfcn, pci, prach_root_seq_idx)` tuple in the mission RF pool against exact PCI collision, 3GPP TS 38.211 **PCI mod-3 (PSS), mod-6 (PBCH/PDCCH DMRS), and mod-30 (UL DMRS/PUCCH)** conflicts, cyclic wraparound PRACH root-sequence overlap, and co-channel friendly blue-force RSRP interference.
  * Computes a conflict-free `son_rf_plan` with recommended TX power backoff when co-channel coexistence is unavoidable, guarded by configurable `std::chrono::milliseconds replan_cooldown` hysteresis (with `force` override).

### 2.2 `MOB-RF-002`: Coordinated Synchronized Bubble Frequency Hopping
* **Files:** `include/ocudu/scheduler/synchronized_freq_hop.h`, `lib/scheduler/antijam/synchronized_freq_hop_coordinator.{h,cpp}`, `lib/scheduler/antijam/antijam_controller.{h,cpp}`, `lib/scheduler/cell_scheduler.{h,cpp}`, `lib/scheduler/scheduler_impl.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_rf_remote_commands.{h,cpp}`.
* **State Machine:** `idle -> announced -> executing -> completed | aborted`.
* **Execution:**
  * Accepts `sync_hop_request { target_dl_arfcn, target_ul_arfcn, target_center_freq_hz, lead_frames, hop_sequence_id, auth_tag }`.
  * Computes exact target `execute_sfn` across **SFN 1024 wraparound** and invokes `on_hop_announced` so SIB/RRC broadcasts advance hop intent to attached UEs.
  * Ticked every slot by `antijam_controller::on_slot(sl_tx)`: executes atomic RU center-frequency retuning (`ru_center_frequency_controller`) on the exact target `(execute_sfn, execute_slot)` boundary.
  * Enforces monotonic `hop_sequence_id` anti-replay, auth-tag validation, anti-flap cooldown, and deterministic rollback if RU retuning fails.

### 2.3 `MOB-RF-003`: Autonomous Multi-Hop IAB Re-Parenting, Doppler & Group Mobility
* **Files:** `include/ocudu/ran/defense/iab_autonomous_reparent.h`, `lib/ran/defense/iab_autonomous_reparent.cpp` (compiled into `ocudu_ran`).
* **Components:**
  * `iab_parent_selector`: Weighted tactical utility combining `rsrp_dbm`, `hop_count`, `pace_tier_score`, `load_pct`, and `doppler_hz`; rejects any candidate whose ancestor set contains the local node ID (guaranteeing **loop-free BAP topologies**); enforces Time-to-Trigger (`ttt`) hysteresis and drives **make-before-break** transitions (`add_secondary_parent -> promote_secondary_to_primary -> release_old_primary`) with safe rollback and emergency fast failover on primary RLF.
  * `doppler_precompensator`: Computes carrier pre-compensation frequency shift `delta_f_hz = -(v_radial / c) * f_carrier` and timing-advance drift rate for high-speed vehicles and UAV relays.
  * `group_handover_coordinator`: Batches all UEs riding inside a moving `mIAB` cell into rate-paced handover windows (`max_handovers_per_window`) strictly ordered by ascending numeric ARP priority (`ARP 1` Commander/Fires first).

---

## 3. Runtime DU Remote Control JSON Schemas

### Schedule Synchronized Bubble Hop (`sync_hop_schedule`)
```json
{
  "cmd": "sync_hop_schedule",
  "cell_index": 0,
  "target_dl_arfcn": 636000,
  "target_ul_arfcn": 636000,
  "lead_frames": 64,
  "hop_sequence_id": 1,
  "auth_tag": "mission-hop-key-v1"
}
```

### Query Synchronized Hop Status (`sync_hop_status`)
```json
{
  "cmd": "sync_hop_status",
  "cell_index": 0
}
```
Returns `state`, `current_sfn`, `execute_sfn`, `slots_remaining`, `active_dl_arfcn`, `target_dl_arfcn`, `in_cooldown`, `total_hops_completed`, `total_hops_aborted`, and `total_rollbacks`.

---

## 4. Verification & Requirements Traceability

| Requirement | Source Files (`src/ocudu`) | GoogleTest Binary & Cases | Result |
| :--- | :--- | :--- | :---: |
| `MOB-RF-001` | `include/ocudu/ran/defense/tactical_son_planner.h`, `lib/ran/defense/tactical_son_planner.cpp` | `mobile_autonomous_rf_test`: 7 tests (`mob_rf_001_*`) | **PASS (7/7)** |
| `MOB-RF-002` | `include/ocudu/scheduler/synchronized_freq_hop.h`, `lib/scheduler/antijam/synchronized_freq_hop_coordinator.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_rf_remote_commands.{h,cpp}` | `mobile_sync_hop_test`: 7 tests (`mob_rf_002_*`) | **PASS (7/7)** |
| `MOB-RF-003` | `include/ocudu/ran/defense/iab_autonomous_reparent.h`, `lib/ran/defense/iab_autonomous_reparent.cpp` | `mobile_autonomous_rf_test`: 6 tests (`mob_rf_003_*`) | **PASS (6/6)** |


---

## Enabling & Disabling via YAML Configuration

All Workstream 1 Mobile RF features default to `false` for baseline 5G compatibility and are toggled under `defense:` in `du.yml` / `gnb.yml` (see the full 38-feature reference in [YAML_FEATURE_TOGGLES.md](YAML_FEATURE_TOGGLES.md)):

```yaml
defense:
  tactical_son_enabled: true            # MOB-RF-001 (set false to disable Tactical SON)
  tactical_son_pci_min: 1
  tactical_son_pci_max: 500
  tactical_son_cooldown_ms: 30000
  sync_hop_enabled: true                # MOB-RF-002 (set false to disable sync_hop_schedule/status)
  iab_reparent_enabled: true            # MOB-RF-003 (set false to disable OTM IAB MBB re-parenting)
  iab_reparent_ttt_ms: 160
  iab_reparent_rsrp_hysteresis_db: 3.0
```
