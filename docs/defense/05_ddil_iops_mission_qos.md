# Workstream 5: DDIL Survivability (AMF Holdover/IOPS), SATCOM Transport Profiles, Mission Priority/ARP Preemption, UAC Barring & Uplink-Heavy ISR TDD

This document specifies the architecture, operator configuration, remote control interfaces, and verification traceability for OCUDU 5G RAN DDIL (Denied, Degraded, Intermittent, and Limited) survivability and mission-priority QoS enhancements on branch `feat/defense-ddil-mission-qos`.

---

## 1. Architecture & Implemented Capabilities

### 1.1 `DEF-DDIL-001`: Backhaul Loss Survival / Autonomous Edge Holdover & IOPS Failover

In standard 3GPP NG-RAN operation, loss of the N2 SCTP association to the AMF triggers immediate UE context release and DU cell deactivation (`amf_connection_loss_routine` -> `cell_deactivation_routine`). In tactical DDIL deployments (satellite backhaul fades, mobile relays, contested links, or edge IOPS micro-core failover), tearing down active local/edge PDU sessions on transient N2 loss disrupts ongoing mission C2 and ISR streams.

**Implemented architecture:**
- **`include/ocudu/cu_cp/defense_ddil_config.h`**: Defines `defense_ddil_config` (with strong `std::chrono::milliseconds` timer types) and `amf_holdover_metrics`. Defaults `amf_holdover_enabled = false` so stock 3GPP behavior is 100% preserved unless explicitly enabled.
- **`lib/cu_cp/cu_cp_controller/amf_connection_manager.{h,cpp}`**:
  - Tracks per-AMF holdover state (`in_holdover`, `lost_plmns`) and guards against duplicate background reconnection tasks.
  - Exposes `enter_amf_holdover(...)`, `resolve_amf_holdover_on_recovery(...)`, `expire_amf_holdover(...)`, `trigger_backup_amf_failover(...)`, and `get_holdover_metrics()`.
  - Records holdover observability counters: `holdover_entries`, `sessions_preserved`, `successful_recoveries`, `timeout_releases`, `backup_amf_failovers`, and `active`.
- **`lib/cu_cp/routines/amf_connection_loss_routine.{h,cpp}` & `lib/cu_cp/cu_cp_impl.{h,cpp}`**:
  - When `ddil.amf_holdover_enabled && ddil.preserve_active_sessions_on_amf_loss`:
    1. Counts active UE contexts and PDU sessions served by the lost AMF.
    2. Optionally blocks new UE registrations on lost PLMNs (`bar_new_registrations_during_holdover`) while keeping existing UE contexts, DRBs, and DU cells active so local/edge user-plane traffic continues uninterrupted.
    3. Arms a per-AMF non-blocking holdover timer (`ddil.amf_holdover_timeout`) on the CU-CP executor so `common_task_sched` remains responsive for reconnection and cell management.
    4. Immediately initiates asynchronous reconnection to the primary AMF and, when `failover_to_backup_amf` is enabled, triggers immediate reconnection to any disconnected backup AMF in the pool serving the same PLMNs.
    5. On primary AMF recovery or backup AMF failover prior to timer expiry: cancels the holdover timer, unblocks served PLMNs, and increments `successful_recoveries` (and `backup_amf_failovers` when resolved via a backup AMF).
    6. On timer expiry without recovery: clears holdover state, increments `timeout_releases`, blocks lost PLMNs, and schedules graceful UE release and cell deactivation (`cell_deactivation_routine`).

### 1.2 `DEF-DDIL-002`: SATCOM High-Latency / Lossy DDIL Transport Tuning Profile

High-RTT/lossy links (LEO ~80 ms, MEO ~200 ms, GEO >= 600 ms RTT) cause spurious SCTP association drops and NGAP/F1AP/E1AP/XnAP procedure timeouts under terrestrial defaults (`RTO.Initial = 120 ms`, `F1AP = 1 s`, `NGAP = 5 s`).

**Implemented architecture:**
- **`include/ocudu/gateways/satcom_ddil_profile.h` & `lib/gateways/satcom_ddil_profile.cpp`**:
  - Defines `enum class ddil_transport_profile { terrestrial, leo_satcom, meo_satcom, geo_satcom }`, `ddil_sctp_profile`, `ddil_ran_timer_profile`, and `ddil_transport_preset`.
  - Provides `get_ddil_transport_preset(...)`, `apply_ddil_transport_profile(...)`, and `validate_satcom_ddil_profile(...)` enforcing RFC 4960 Section 6.3.1 invariants (`0 < rto_min <= rto_initial <= rto_max <= max_init_timeo`), profile RTT margins (`rto_initial >= 2 * RTT`, `NGAP/XnAP >= 4 * RTT`, `F1AP/E1AP >= 2 * RTT`), and legal 3GPP TS 38.331 SIB1 RRC timers (`T300`, `T310`, `T311`).
- **CU-CP Unit Config Integration (`apps/units/o_cu_cp/cu_cp/` & `o_cu_cp_builder.cpp`)**:
  - Selecting `cu_cp.ddil.transport_profile` automatically scales NGAP, F1AP, E1AP, XnAP procedure timeouts and N2 SCTP socket options up to at least the selected orbit floor while preserving larger operator overrides.

| Profile | Nominal RTT | SCTP `rto_min` / `rto_init` / `rto_max` | `hb_interval` | `init_max` / `assoc_max_rtx` | NGAP / XnAP Timeout | F1AP / E1AP Timeout | RRC `T300` / `T310` / `T311` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `terrestrial` | 10 ms | 120 / 120 / 500 ms | 30 s | 3 / 10 | 5 s / 5 s | 1 s / 1 s | 1000 / 1000 / 3000 ms |
| `leo_satcom` | 80 ms | 300 / 500 / 4000 ms | 15 s | 5 / 12 | 10 s / 10 s | 3 s / 3 s | 1500 / 1000 / 5000 ms |
| `meo_satcom` | 200 ms | 600 / 1000 / 8000 ms | 20 s | 6 / 15 | 15 s / 15 s | 5 s / 5 s | 2000 / 2000 / 10000 ms |
| `geo_satcom` | 600 ms | 1500 / 2500 / 15000 ms | 30 s | 8 / 20 | 30 s / 30 s | 10 s / 10 s | 2000 / 2000 / 30000 ms |

### 1.3 `DEF-DDIL-003`: Mission Priority ARP Preemption & SIB1 UAC Access-Identity Barring

#### ARP Preemption Admission Control (3GPP TS 23.501 Section 5.7.2.2)
- **Intra-UE Preemption (`lib/cu_cp/up_resource_manager/up_resource_manager_{impl,helpers}.{h,cpp}` & `pdu_session_resource_setup_routine.cpp`)**:
  - When `arp_preemption_enabled = true` and a new QoS flow with `alloc_retention_prio.may_trigger_preemption == true` reaches `max_nof_drbs_per_ue`, `find_preemptable_victim(...)` scans active DRBs for the lowest-priority (highest numeric `prio_level_arp`) bearer with `is_preemptable == true` and strictly lower priority (`victim.prio_level_arp > incoming.prio_level_arp`).
  - Evicts the victim cleanly across E1AP Bearer Context Modification, F1AP UE Context Modification (`drbs_to_be_released_list`), RRC Reconfiguration (`drb_to_remove`), and `up_resource_manager::apply_config_update`, emitting a structured `ARP preemption audit` warning log containing victim and preemptor ARP priority levels and 5QIs.
  - Rejects cleanly with `ngap_cause_radio_network_t::radio_res_not_available` if no eligible victim exists (all active bearers are non-preemptable or have equal/higher priority, or incoming bearer lacks preemption capability).
- **Cross-UE Cell-Level Admission Cap & Preemption (`lib/cu_cp/ue_manager/ue_manager_impl.{h,cpp}` & `lib/cu_cp/cu_cp_impl.cpp`)**:
  - When `ddil.max_total_drbs_per_cell` is configured and reached, `ue_manager::find_cross_ue_preemptable_victim(...)` selects the lowest-priority preemptable victim across other UEs on the same cell, releases the victim PDU session cleanly via `handle_new_pdu_session_resource_release_command` (with structured `ARP cross-UE preemption audit` log), and admits the incoming high-priority mission bearer.

#### SIB1 Unified Access Control (UAC) Access-Identity Barring (3GPP TS 38.331 Sections 5.3.14 & 6.3.1)
- **`include/ocudu/ran/sib/uac_barring_config.h` & `include/ocudu/du/du_cell_config.h`**:
  - Defines `uac_barring_config`, `uac_barring_info_set_config`, `uac_barring_per_cat_config`, 7-bit Access Identity bit constants (`UAC_AI_BIT_1`, `UAC_AI_BIT_2`, `UAC_AI_BIT_11`..`UAC_AI_BIT_15`), and `validate_uac_barring_config(...)`.
  - Per TS 38.331 Section 5.3.14.5, a `0` bit in `uac-BarringForAccessIdentity` **exempts** that Access Identity from barring (e.g., `0x00` / `"0000000"` lets Mission Priority UEs with AI 1, 2, 11-15 bypass barring while standard UEs are barred).
- **`lib/du/du_high/du_manager/converters/asn1_sys_info_packer.cpp`**:
  - Packs `sib1.uac_barr_info` (`uac_barr_info_set_list` and `uac_barr_for_common`) when `du_cfg.uac_barring.enabled == true`.
- **Runtime Update Without Cell Restart (`du_configurator.h`, `du_param_config_procedure.cpp`, `du_cell_manager.cpp`, `defense_uac_remote_commands.{h,cpp}`)**:
  - Registers the `uac_barring_set` DU remote control command, validates inputs, updates live `du_cell_config::uac_barring`, repacks `BCCH-DL-SCH-Message` SIB1, and pushes the updated SI to MAC and CU-CP without restarting the cell.

### 1.4 `DEF-DDIL-004`: Uplink-Heavy Tactical ISR TDD Pattern Presets

Standard commercial NR TDD patterns (`DDDDDDDSUU` / ~20% UL) bottleneck tactical UAS/ISR full-motion video (FMV), SAR, and sensor exfiltration uplinks.

- **`include/ocudu/ran/tdd/tdd_tactical_presets.h` & `lib/ran/tdd/tdd_tactical_presets.cpp`**:
  - Provides `make_tactical_tdd_config(preset, scs)`, `compute_tdd_duty_cycle(...)`, and `is_ul_heavy_tdd_pattern(...)`.
- **DU High Config Integration (`du_high_config.h`, `du_high_config_cli11_schema.cpp`, `du_high_config_validator.cpp`, `du_high_config_yaml_writer.cpp`)**:
  - Supports `tdd_ul_dl_cfg.preset` in YAML/CLI, expands presets in `autoderive_du_high_parameters_after_parsing`, and validates compatibility with CSI-RS, PUCCH, and periodic/aperiodic SRS.

| Preset Name | Slot Pattern @ 30 kHz | Period | Special Slot (DL / G / UL) | UL Duty Cycle | UL:DL Ratio |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `isr_ul_heavy_5ms` | `2 DL + 1 S + 7 UL` (`DDSSUUUUUU`-class) | 5.0 ms (10 slots) | 6 / 4 / 4 symbols | 72.9% (102/140) | 3.00:1 |
| `isr_ul_heavy_2p5ms` | `1 DL + 1 S + 3 UL` (`DSUUU`) | 2.5 ms (5 slots) | 10 / 2 / 2 symbols | 62.9% (44/70) | 1.83:1 |
| `balanced_tactical_5ms` | `4 DL + 2 S/F + 4 UL` (`DDDDSSUUUU`) | 5.0 ms (10 slots) | 8 DL, 4 UL (16 guard) | 42.9% (60/140) | 0.94:1 |

---

## 2. Operator Configuration & Remote Control Examples

### 2.1 CU-CP YAML Configuration (`cu_cp.yml`)

```yaml
cu_cp:
  gnb_id: 411
  gnb_id_bit_length: 22
  max_nof_drbs_per_ue: 8

  amf:
    addr: 10.53.1.2
    port: 38412
    bind_addr: 10.53.1.10
    supported_tracking_areas:
      - tac: 7
        plmn_list:
          - plmn: "00101"
            tai_slice_support_list:
              - sst: 1
                sd: 66051

  # Optional backup / edge IOPS AMF in the same pool for DEF-DDIL-001 failover:
  extra_amfs:
    - addr: 10.53.1.4
      port: 38412
      bind_addr: 10.53.1.10
      supported_tracking_areas:
        - tac: 7
          plmn_list:
            - plmn: "00101"
              tai_slice_support_list:
                - sst: 1
                  sd: 66051

  ddil:
    # DEF-DDIL-001: Autonomous edge holdover on N2 backhaul loss
    amf_holdover_enabled: true
    amf_holdover_timeout_ms: 120000
    preserve_active_sessions_on_amf_loss: true
    bar_new_registrations_during_holdover: true
    failover_to_backup_amf: true

    # DEF-DDIL-002: SATCOM high-RTT transport profile (terrestrial | leo_satcom | meo_satcom | geo_satcom)
    transport_profile: geo_satcom

    # DEF-DDIL-003: Mission Priority ARP preemption admission control
    arp_preemption_enabled: true
    max_total_drbs_per_cell: 64
```

### 2.2 DU YAML Configuration for Uplink-Heavy Tactical ISR TDD (`du.yml`)

Using the named preset (auto-expanded at startup):

```yaml
cell_cfg:
  dl_arfcn: 632628
  band: 78
  channel_bandwidth_MHz: 20
  common_scs: 30
  plmn: "00101"
  tac: 7
  pci: 1

  tdd_ul_dl_cfg:
    preset: isr_ul_heavy_5ms
```

Equivalent explicit `tdd_ul_dl_cfg` parameters (for `isr_ul_heavy_5ms`, 30 kHz SCS):

```yaml
  tdd_ul_dl_cfg:
    dl_ul_tx_period: 10
    nof_dl_slots: 2
    nof_dl_symbols: 6
    nof_ul_slots: 7
    nof_ul_symbols: 4
```

Low-latency `isr_ul_heavy_2p5ms` (`DSUUU`) explicit equivalent (30 kHz SCS):

```yaml
  tdd_ul_dl_cfg:
    dl_ul_tx_period: 5
    nof_dl_slots: 1
    nof_dl_symbols: 10
    nof_ul_slots: 3
    nof_ul_symbols: 2
```

### 2.3 DU Runtime Remote Control: `uac_barring_set`

Activate mission-priority UAC barring on a specific cell (bars 100% of normal UEs for 64 s on MO signalling cat 3 and MO data cat 7 while exempting Mission Priority Access Identities 1, 2, and 11-15 via `"0000000"`):

```json
{
  "cmd": "uac_barring_set",
  "plmn": "00101",
  "nci": 6733824,
  "enabled": true,
  "uac_barring_factor": "p00",
  "uac_barring_time_s": 64,
  "uac_barring_for_access_identity": "0000000",
  "per_cat_list": [3, 7]
}
```

Restrict access strictly to Access Identities 11-15 only (barring AI 1 and AI 2 via `"1100000"` = `0x60`):

```json
{
  "cmd": "uac_barring_set",
  "plmn": "00101",
  "nci": 6733824,
  "enabled": true,
  "uac_barring_factor": "p00",
  "uac_barring_time_s": 128,
  "uac_barring_for_access_identity": "1100000",
  "per_cat_list": [
    {"access_category": 3, "uac_barring_info_set_index": 1},
    {"access_category": 7, "uac_barring_info_set_index": 1}
  ]
}
```

Clear UAC barring across all active DU cells without cell restart:

```json
{
  "cmd": "uac_barring_set",
  "enabled": false
}
```

---

## 3. Requirements Traceability Table

| Requirement ID | Description | Implementation Files | Test Target & Cases | Verification Result |
| :--- | :--- | :--- | :--- | :---: |
| **`DEF-DDIL-001`** | Backhaul Loss Survival / Autonomous Edge Holdover & IOPS Failover | `include/ocudu/cu_cp/defense_ddil_config.h`, `include/ocudu/cu_cp/cu_cp_configuration.h`, `include/ocudu/cu_cp/cu_cp.h`, `lib/cu_cp/cu_cp_controller/amf_connection_manager.{h,cpp}`, `lib/cu_cp/routines/amf_connection_loss_routine.{h,cpp}`, `lib/cu_cp/cu_cp_impl.{h,cpp}`, `apps/units/o_cu_cp/cu_cp/cu_cp_unit_config*.{h,cpp}`, `apps/units/o_cu_cp/cu_cp/cu_cp_config_translators.cpp` | `defense_ddil_test` (`amf_loss_preserves_active_ue_and_skips_cell_deactivation_then_recovers`, `amf_holdover_timeout_triggers_graceful_release_and_deactivation`, `baseline_disabled_holdover_immediately_releases_ue_on_amf_loss`), `cu_cp_unit_config_validator_test` (13/13), `cu_cp_test` (420/420) | PASS |
| **`DEF-DDIL-002`** | SATCOM High-Latency / Lossy DDIL Transport Tuning Profile | `include/ocudu/gateways/satcom_ddil_profile.h`, `lib/gateways/satcom_ddil_profile.cpp`, `apps/units/o_cu_cp/cu_cp/cu_cp_config_translators.{h,cpp}`, `apps/units/o_cu_cp/cu_cp/cu_cp_unit_config_validator.cpp`, `apps/units/o_cu_cp/o_cu_cp_builder.cpp` | `defense_ddil_test` (`presets_roundtrip_and_scale_monotonically_across_orbits`, `validator_rejects_underprovisioned_satcom_and_invalid_rrc_timers`), `cu_cp_config_translators_test` (`ddil_geo_satcom_profile_scales_procedure_timeouts_and_propagates_ddil_config`), `cu_cp_unit_config_validator_test` (`ddil_satcom_profiles_and_holdover_config_validation`) | PASS |
| **`DEF-DDIL-003`** | Mission Priority ARP Preemption Admission Control & SIB1 UAC Access-Identity Barring | `include/ocudu/cu_cp/up_context.h`, `lib/cu_cp/up_resource_manager/up_resource_manager_{impl,helpers}.{h,cpp}`, `lib/cu_cp/ue_manager/ue_manager_impl.{h,cpp}`, `lib/cu_cp/routines/pdu_session_resource_setup_routine.cpp`, `lib/cu_cp/cu_cp_impl.cpp`, `include/ocudu/ran/sib/uac_barring_config.h`, `include/ocudu/du/du_cell_config.h`, `lib/du/du_high/du_manager/converters/asn1_sys_info_packer.cpp`, `include/ocudu/du/du_high/du_manager/du_configurator.h`, `lib/du/du_high/du_manager/procedures/du_param_config_procedure.cpp`, `lib/du/du_high/du_manager/du_cell_manager.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/commands/defense_uac_remote_commands.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/o_du_high_unit_factory.cpp` | `defense_ddil_test` (`intra_ue_preemption_evicts_lowest_priority_preemptable_victim`, `refuses_to_evict_non_preemptable_or_equal_higher_priority_bearers`, `cross_ue_victim_selector_picks_lowest_priority_victim_on_same_cell`), `up_resource_manager_test` (86/86), `defense_uac_sib_test` (`sib1_uac_barring_absent_by_default_and_roundtrips_mission_exemptions`, `du_cell_manager_dynamically_updates_and_clears_uac_barring_in_sib1`, `uac_barring_set_remote_command_validates_and_dispatches`), `sib_test` (3/3), `du_high_remote_commands_test` (56/56) | PASS |
| **`DEF-DDIL-004`** | Uplink-Heavy Tactical ISR TDD Pattern Presets & Validator Support | `include/ocudu/ran/tdd/tdd_tactical_presets.h`, `lib/ran/tdd/tdd_tactical_presets.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/du_high_config.h`, `apps/units/flexible_o_du/o_du_high/du_high/du_high_config_cli11_schema.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/du_high_config_validator.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/du_high_config_yaml_writer.cpp` | `defense_isr_tdd_test` (`presets_roundtrip_and_compute_accurate_duty_cycles`, `isr_ul_heavy_5ms_passes_full_du_config_validation`, `isr_ul_heavy_2p5ms_passes_full_du_config_validation`, `balanced_tactical_5ms_passes_full_du_config_validation`, `invalid_tdd_preset_name_is_rejected`), `du_high_config_validator_test` (23/23) | PASS |


---

## Enabling & Disabling via YAML Configuration

All Workstream 5 DDIL & Mission QoS features (`DEF-DDIL-001..004`) default to standard 3GPP behavior and can be toggled individually (see [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md)):

| Req ID | Config File | Enable in YAML | Disable in YAML |
| :--- | :--- | :--- | :--- |
| `DEF-DDIL-001` | `cu_cp.yml` | `cu_cp.ddil.amf_holdover_enabled: true` | `cu_cp.ddil.amf_holdover_enabled: false` |
| `DEF-DDIL-002` | `cu_cp.yml` | `cu_cp.ddil.transport_profile: leo_satcom\|meo_satcom\|geo_satcom` | `cu_cp.ddil.transport_profile: terrestrial` |
| `DEF-DDIL-003` | `cu_cp.yml` / `du.yml` | `cu_cp.ddil.arp_preemption_enabled: true` & `defense.uac_barring_enabled: true` | Set both flags to `false` |
| `DEF-DDIL-004` | `du.yml` | `cell_cfg.tdd_ul_dl_cfg.preset: isr_ul_heavy_5ms\|isr_ul_heavy_2p5ms\|balanced_tactical_5ms` | Omit `preset` |
