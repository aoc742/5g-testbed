# Defense Workstream 3: EW Anti-Jam (AJ) — Real-Time UL Interference Detection, Dynamic PRB Notching, EW Link Adaptation, and Escape-Channel Agility

## 1. Architecture and Implemented Components

This subsystem provides real-time electronic warfare (EW) anti-jam protection inside the OCUDU 5G NR MAC scheduler and ZeroMQ/SDR radio layers without requiring a cell restart.

```
PHY UL PRB Power / RSSI + PUSCH CRC Indications
                     |
                     v (lock-free MPMC queues)
          +-----------------------+
          | ul_interference_monitor|  (DEF-AJ-001)
          | - Per-PRB EMA baseline |
          | - Hysteresis notch FSM |
          | - NB / WB classifier   |
          +-----------+-----------+
                      |
                      v
          +-----------------------+        +-----------------------------+
          |  antijam_controller   |<------>| Defense Remote Commands     |  (DEF-AJ-004)
          |  (per cell_scheduler) |        | - antijam_notch_set         |
          +---+-------+-------+---+        | - antijam_status            |
              |       |       |            | - antijam_escape_trigger    |
              |       |       |            +-----------------------------+
              |       |       |
   +----------+       |       +------------------------+
   v                  v                                v
+------------------+  +-----------------------------+  +-----------------------------+
| resource_grid    |  | ue_link_adaptation_ctrl     |  | escape_channel_controller   |
| (DEF-AJ-002)     |  | (DEF-AJ-003)                |  | (DEF-AJ-003)                |
| Persistent CRB   |  | - Conservative MCS cap      |  | - Priority escape table     |
| notch bitmap ORd |  | - Aggressive OLLA backoff   |  | - Wideband persistence FSM  |
| into used_crbs/  |  | - Rel-16 PDSCH/PUSCH rep    |  | - Slot + ms anti-flap guard |
| used_prbs/       |  |   boost under jamming       |  | - ru_center_freq_controller |
| collides()       |  +-----------------------------+  +--------------+--------------+
+------------------+                                                  |
                                                                      v
                                                       +-----------------------------+
                                                       | radio_session_zmq_impl      |
                                                       | radio_{tx,rx}_frequency_ctrl|
                                                       +-----------------------------+
```

### 1.1 Real-Time Per-PRB UL Interference Monitor (`DEF-AJ-001`)
- Files: `include/ocudu/scheduler/defense_antijam.h`, `lib/scheduler/antijam/ul_interference_monitor.{h,cpp}`.
- Maintains fixed-size per-PRB arrays (`MAX_NOF_PRBS = 275`) with zero heap allocation on the slot thread.
- Tracks an exponential moving average (EMA) noise floor per PRB; freezes baseline updates on jammed PRBs so sustained jamming cannot drift the noise floor.
- Flags a PRB jammed after `detect_slots` consecutive slots exceeding `baseline + jam_threshold_db`, and releases it only after `clear_slots` consecutive slots at or below `baseline + clear_threshold_db` (hysteresis anti-oscillation).
- Ingests both per-PRB UL power/RSSI observations and PUSCH CRC failure bursts correlated with the cell resource allocator's slot history (`res_grid.get_history(sl_rx)`). Low UL SINR (`<= sinr_drop_threshold_db`) accelerates CRC-burst detection.
- Classifies the cell as `clean`, `narrowband_jamming`, or `wideband_jamming` (when jammed PRB fraction exceeds `wideband_threshold_ratio`, default `0.40`).
- Publishes telemetry snapshots via an atomic seqlock for lock-free OAM reads.

### 1.2 Persistent Anti-Jam PRB Notching in MAC Resource Grid (`DEF-AJ-002`)
- Files: `lib/scheduler/cell/resource_grid.{h,cpp}`, `lib/scheduler/antijam/antijam_controller.{h,cpp}`, `lib/scheduler/cell_scheduler.{h,cpp}`.
- Extends `carrier_subslot_resource_grid`, `cell_slot_resource_grid`, and `cell_resource_allocator` with a dedicated persistent `crb_bitmap prb_notch_mask` (`set_prb_notch_mask`, `clear_prb_notch_mask`, `get_prb_notch_mask`).
- `used_crbs()`, `used_prbs()`, and both `collides()` overloads OR `prb_notch_mask` directly into resource occupancy checks across all symbols, including when `ignore_rg` is provided (as in `pucch_collision_manager::can_alloc()`).
- `clear()`, `clear(symbols, crbs)`, and `clear(symbols, crb_list)` only clear scheduled grants (`slot_rbs`) and never erase `prb_notch_mask`. Consequently, `pucch_collision_manager::free()` and ring slot recycling cannot erase active anti-jam notches, and PDSCH, PUSCH, PUCCH, SIB1, RAR, Paging, and fallback grants automatically avoid notched PRBs.
- `antijam_controller` precomputes a `protected_common_mask` from the cell's SSB CRBs (`get_ssb_crbs`, TS 38.211 Section 7.4.3.1) and CORESET#0 CRBs (`coreset0_crbs`, TS 38.213 Section 13). When `protect_common_resources` is enabled (default), DL notches overlapping SSB/CORESET#0 raise `common_resource_jammed = true` and emit a warning while preserving SSB/CORESET#0 scheduling availability.

### 1.3 EW-Adaptive Link Adaptation and Escape-Channel Agility (`DEF-AJ-003`)
- Link Adaptation files: `lib/scheduler/ue_context/ue_link_adaptation_controller.{h,cpp}`, `lib/scheduler/support/outer_loop_link_adaptation.h`, `lib/scheduler/ue_context/ue_cell.h`, `lib/scheduler/ue_context/ue_cell_repository.h`.
  - `ue_link_adaptation_controller::set_antijam_mode(enabled, mcs_cap, bler_target_override, nack_step_multiplier, boost_repetitions)` applies a conservative DL/UL MCS ceiling, overrides the OLLA BLER target and NACK step-down multiplier for rapid backoff (including low-SINR UL CRC failures), and boosts Rel-16 PDSCH/PUSCH repetition counts when repetition TDRA rows are configured.
- Escape-Channel files: `lib/scheduler/antijam/escape_channel_controller.{h,cpp}`, `lib/radio/zmq/radio_session_zmq_impl.{h,cpp}`.
  - `escape_channel_controller` sorts pre-cleared `escape_channel_entry` records by ascending `priority` (`0` = highest), tracks `wideband_persist_slots` against `escape_trigger_slots`, enforces dual slot (`cooldown_slots`) and wall-clock (`std::chrono::milliseconds cooldown`) anti-flap guards, marks vacated channels as tainted, and invokes either a custom callback or `ru_center_frequency_controller::set_{tx,rx}_center_frequency()`.
  - `radio_session_zmq_impl` implements `radio_tx_frequency_control` and `radio_rx_frequency_control` with atomic per-stream TX/RX center-frequency tracking so ZMQ virtual RF testbeds can verify runtime escape-channel retuning end-to-end.

### 1.4 Runtime Defense Remote Commands (`DEF-AJ-004`)
- Files: `apps/units/flexible_o_du/o_du_high/du_high/commands/defense_antijam_remote_commands.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/o_du_high_unit_factory.cpp`, `include/ocudu/scheduler/mac_scheduler.h`, `lib/scheduler/scheduler_impl.{h,cpp}`, `lib/mac/mac_sched/{mac_scheduler_adapter.h,ocudu_scheduler_adapter.h}`, `include/ocudu/mac/mac.h`, `lib/mac/mac_impl.h`, `include/ocudu/du/du_high/du_high.h`, `lib/du/du_high/du_high_impl.{h,cpp}`.
- Exposes `scheduler_antijam_handler` from `mac_scheduler` through `mac_interface` and `du_high` and registers three JSON remote commands in `o_du_high_unit_factory.cpp`.

---

## 2. Configuration and Operator Usage

### 2.1 Enabling Remote Control in DU Configuration (YAML)

Enable the OCUDU remote-control WebSocket server in `configs/ocudu/du_zmq_broker.yml` (or your operational DU config):

```yaml
remote_control:
  enabled: true
  bind_addr: 127.0.0.1
  port: 8001
```

### 2.2 Anti-Jam Programmatic / Cell Configuration Parameters (`antijam_config`)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `mode` | `antijam_mode::auto_detect` | Operating mode (`disabled`, `auto_detect`, `manual`). |
| `protect_common_resources` | `true` | Prevents DL notches from masking SSB and CORESET#0 CRBs while still alerting `common_resource_jammed`. |
| `mirror_ul_notch_to_dl` | `false` | Mirrors auto-detected UL jammed PRBs into DL notching for TDD reciprocal channels. |
| `monitor.initial_noise_floor_dbm` | `-110.0` | Initial per-PRB noise floor estimate in dBm. |
| `monitor.ema_alpha` | `0.05` | Clean-PRB baseline EMA smoothing coefficient. |
| `monitor.jam_threshold_db` | `12.0` | Power delta above baseline (dB) to flag a PRB sample as jammed. |
| `monitor.clear_threshold_db` | `6.0` | Hysteresis clearance threshold (dB) above baseline. |
| `monitor.detect_slots` | `5` | Consecutive jammed slots required to activate a notch. |
| `monitor.clear_slots` | `20` | Consecutive clean slots required to release a notch. |
| `monitor.wideband_threshold_ratio` | `0.40` | Jammed PRB ratio above which `wideband_jamming` is declared. |
| `monitor.crc_fail_burst_threshold` | `4` | Consecutive PUSCH CRC failures per PRB to flag jamming. |
| `link_adaptation.narrowband_mcs_cap` | `12` | DL/UL MCS ceiling during narrowband jamming. |
| `link_adaptation.wideband_mcs_cap` | `6` | DL/UL MCS ceiling during wideband jamming. |
| `link_adaptation.bler_target_override` | `0.02` | Conservative OLLA BLER target during active jamming. |
| `link_adaptation.nack_step_multiplier` | `2.0` | Extra OLLA step-down multiplier on NACK/CRC failures. |
| `escape.escape_trigger_slots` | `50` | Consecutive wideband-jamming slots before auto-escape. |
| `escape.cooldown` | `5000 ms` | Wall-clock cooldown (`std::chrono::milliseconds`) between retunes. |
| `escape.cooldown_slots` | `100` | Slot-domain cooldown between retunes. |

### 2.3 Remote Command JSON Usage Examples

#### Set Manual PRB Notches (`antijam_notch_set`)
```json
{
  "cmd": "antijam_notch_set",
  "cell_index": 0,
  "mode": "manual",
  "ul_prbs": [10, 11, 12],
  "dl_prbs": [40, 41, 42]
}
```
Response:
```json
{
  "cell_index": 0,
  "mode": "manual",
  "ul_notched_count": 3,
  "dl_notched_count": 3
}
```

Return to closed-loop automatic detection:
```json
{
  "cmd": "antijam_notch_set",
  "cell_index": 0,
  "mode": "auto"
}
```

#### Query Anti-Jam Status (`antijam_status`)
```json
{
  "cmd": "antijam_status",
  "cell_index": 0
}
```
Response:
```json
{
  "cell_index": 0,
  "jammer_state": "narrowband_jamming",
  "mode": "auto",
  "active_ul_notched_prbs": [30, 31, 32, 33, 34],
  "active_dl_notched_prbs": [],
  "protected_common_prbs": [0, 1, 2, 3, 4, 5],
  "common_resource_jammed": false,
  "baseline_noise_floor_dbm": -110.0,
  "jammed_prb_ratio": 0.096,
  "total_jam_events": 5,
  "escape_channel": {
    "state": "idle",
    "wideband_persist_slots": 0,
    "total_retunes": 0,
    "active_dl_arfcn": null,
    "active_ul_arfcn": null,
    "active_center_freq_hz": null,
    "active_bandwidth_mhz": null
  }
}
```

#### Trigger Escape-Channel Retune (`antijam_escape_trigger`)
Explicit target ARFCN:
```json
{
  "cmd": "antijam_escape_trigger",
  "cell_index": 0,
  "target_dl_arfcn": 636000
}
```
Auto-select next clean pre-cleared escape channel (optional `"force": true` bypasses cooldown):
```json
{
  "cmd": "antijam_escape_trigger",
  "cell_index": 0
}
```
Response:
```json
{
  "cell_index": 0,
  "dl_arfcn": 636000,
  "ul_arfcn": 636000,
  "center_freq_hz": 3540000000.0,
  "bandwidth_mhz": 20,
  "priority": 0
}
```

---

## 3. Requirements Traceability Matrix

| Requirement ID | Description | Source Files | Test Cases | Verification Result |
| :--- | :--- | :--- | :--- | :--- |
| `DEF-AJ-001` | Real-time per-PRB UL interference & narrowband/wideband jammer monitor (EMA baseline, hysteresis, CRC bursts, lock-free snapshot) | `include/ocudu/scheduler/defense_antijam.h`, `lib/scheduler/antijam/ul_interference_monitor.{h,cpp}` | `defense_antijam_test.def_aj_001_narrowband_spike_and_baseline_freeze`, `def_aj_001_hysteresis_clearance_prevents_oscillation`, `def_aj_001_wideband_classification_and_crc_burst` | PASS (3/3) |
| `DEF-AJ-002` | Dynamic persistent PRB notching in MAC scheduler (`resource_grid` notch mask surviving `clear()`/`free()`, SSB/CORESET#0 guardrails, live `cell_scheduler` grant avoidance) | `lib/scheduler/cell/resource_grid.{h,cpp}`, `lib/scheduler/antijam/antijam_controller.{h,cpp}`, `lib/scheduler/cell_scheduler.{h,cpp}` | `defense_antijam_test.def_aj_002_resource_grid_notch_blocks_collisions_and_survives_clear_and_pucch_free`, `def_aj_002_cell_scheduler_avoids_notched_prbs_and_protects_ssb_coreset0`, plus regression `scheduler_cell_resource_test`, `uci_pucch_sched_test`, `ue_scheduler_test`, `scheduler_test` | PASS (2/2 new + 815/815 regression) |
| `DEF-AJ-003` | EW-adaptive link adaptation (MCS cap, aggressive OLLA backoff, Rel-16 repetition boost), escape-channel frequency agility with cooldown, and ZMQ runtime center-frequency control | `lib/scheduler/support/outer_loop_link_adaptation.h`, `lib/scheduler/ue_context/ue_link_adaptation_controller.{h,cpp}`, `lib/scheduler/ue_context/ue_cell.h`, `lib/scheduler/ue_context/ue_cell_repository.h`, `lib/scheduler/antijam/escape_channel_controller.{h,cpp}`, `lib/radio/zmq/radio_session_zmq_impl.{h,cpp}` | `defense_antijam_test.def_aj_003_ew_link_adaptation_mcs_cap_nack_backoff_and_repetitions`, `def_aj_003_escape_channel_selection_cooldown_and_failure_handling`, `def_aj_003_zmq_radio_runtime_center_frequency_retune`, plus `radio_zmq_loopback_test` | PASS (3/3 new + 33/33 ZMQ regression) |
| `DEF-AJ-004` | Runtime defense remote commands (`antijam_notch_set`, `antijam_status`, `antijam_escape_trigger`) wired through DU-high/MAC/scheduler | `apps/units/flexible_o_du/o_du_high/du_high/commands/defense_antijam_remote_commands.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/o_du_high_unit_factory.cpp`, `include/ocudu/scheduler/mac_scheduler.h`, `lib/scheduler/scheduler_impl.{h,cpp}`, `include/ocudu/mac/mac.h`, `lib/mac/mac_impl.h`, `lib/mac/mac_sched/{mac_scheduler_adapter.h,ocudu_scheduler_adapter.h}`, `include/ocudu/du/du_high/du_high.h`, `lib/du/du_high/du_high_impl.{h,cpp}` | `defense_antijam_test.def_aj_004_remote_commands_validation_and_execution` | PASS (1/1) |

### Full Executed Test Suite Summary

| Test Target | Passed / Total | Status |
| :--- | :--- | :--- |
| `defense_antijam_test` | 9 / 9 | PASS |
| `scheduler_cell_resource_test` | 124 / 124 | PASS |
| `ue_scheduler_test` | 206 / 206 | PASS |
| `uci_pucch_sched_test` | 231 / 231 | PASS |
| `scheduler_test` | 254 / 254 | PASS |
| `radio_zmq_loopback_test` | 33 / 33 | PASS |
| **Total** | **857 / 857** | **100% PASS** |


---

## Enabling & Disabling via YAML Configuration

All Workstream 3 Anti-Jam features (`DEF-AJ-001..004`) default to `false` and are toggled under `defense:` in `du.yml` / `gnb.yml` (see [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md)):

```yaml
defense:
  antijam_enabled: true        # DEF-AJ-001..004 (set false to disable antijam_notch_set/status/escape_trigger)
```
