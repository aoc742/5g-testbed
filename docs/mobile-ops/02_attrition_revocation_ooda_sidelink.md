# Mobile Ops Workstream 2: Compromised-Node Remote Stun/Kill Revocation, Autonomous EW OODA Engine & 5G NR Sidelink (PC5) Relay Controller

This guide documents the OCUDU RAN-layer capabilities implemented on branch `feat/mobile-attrition-revocation-ooda` (integrated into `feat/mobile-ops-ready` in `src/ocudu`) covering **`MOB-ATT-001`**, **`MOB-ATT-002`**, and **`MOB-ATT-003`**.

---

## 1. Operational Purpose & Tactical Significance

In contested mobile combat, nodes and handsets can be captured before zeroize is pressed, EW threats escalate faster than a soldier can react manually, and dismounted squads must stay connected even when their vehicle gNB goes EMCON-silent or loses backhaul:

1. **Compromised-Node Remote Stun/Kill (`MOB-ATT-001`):** If a radio or vehicle is captured intact, any surviving C2 node can broadcast a cryptographically signed revocation order across any PACE link. All surviving CU-CPs immediately zeroize the compromised UE's active keys, drop its sessions, and permanently block re-attachment.
2. **Zero-Human-Latency Autonomous EW OODA (`MOB-ATT-002`):** Connects OCUDU's EW sensors (`ul_interference_monitor`, `timing_sync_supervisor`, `emcon_controller`) directly to automated escape, PNT failover, SON replanning, and EMCON actions with per-action cooldowns and structured TAK/SIEM audit events.
3. **5G NR Sidelink (PC5) EMCON Handoff (`MOB-ATT-003`):** When a vehicle gNB transitions to `rx_only_silent` EMCON or becomes backhaul-isolated, it activates pre-configured 3GPP TS 38.331 Mode-2 PC5 Sidelink pools and designates authorized UE-to-Network (U2N) relay UEs so dismounted squads maintain uninterrupted off-network PTT and ATAK comms.

---

## 2. Technical Architecture & Implementation (`src/ocudu`)

### 2.1 `MOB-ATT-001`: Signed Cryptographic Revocation List & Remote Stun/Kill
* **Files:** `include/ocudu/security/revocation_manager.h`, `lib/security/revocation_manager.cpp`, `lib/cu_cp/ue_security_manager/ue_security_manager_impl.{h,cpp}`, `apps/units/o_cu_cp/cu_cp/commands/mobile_revocation_remote_commands.{h,cpp}`, `apps/units/o_cu_cp/o_cu_cp_builder.cpp`.
* **Security Design:**
  * Supports four identifier classes: `imsi`, `supi` (with automatic `imsi-<IMSI>` cross-matching), `gnb_du_id`, and `cert_fingerprint`.
  * Verifies **MbedTLS HMAC-SHA256** (`mbedtls_md_hmac`) over canonical payloads (`"<id_type>:<identifier>:<issued_ts_ms>:<reason>"` for `revoke`, prefixed `"unban:"` for unban to prevent cross-action replay). Starts **unkeyed (fail-closed)** until provisioned with a signing key.
  * Monotonic `export_entries()` / `merge_entries()` enables gossip propagation across PACE links and attrition mesh nodes.
  * Wired directly into `ue_security_manager`: revoking an active UE immediately invokes `secure_zeroize` on its security context, triggers session teardown, and blocks all future attach/handover attempts.

### 2.2 `MOB-ATT-002`: Autonomous Closed-Loop EW OODA Policy Engine
* **Files:** `include/ocudu/du/du_high/defense_ooda_engine.h`, `lib/scheduler/defense/defense_ooda_engine.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_ooda_remote_commands.{h,cpp}`.
* **Decision Loop:**
  * Evaluates unified `ooda_observation` snapshots (`antijam_status`, `pnt_status`, `emcon_status`, `friendly_pci_collision`, `critical_threat_active`).
  * Dispatches autonomous actions with independent per-action cooldown anti-flap guards:
    * Wideband jamming persisting `>= wideband_escape_min_slots` -> `on_trigger_escape`
    * PNT holdover crossing `auto_pnt_ota_on_holdover_pct` (default `70%`) -> `on_switch_pnt_source` (`ota_iab_sync`)
    * Friendly blue-force PCI collision -> `on_replan_son`
    * Critical threat flag -> `on_set_emcon` (`rx_only_silent`)
  * Emits structured `{"event_type":"ooda_action",...}` JSON audit records for TAK/SIEM ingestion.

### 2.3 `MOB-ATT-003`: 5G NR Sidelink (PC5) Resource Pool & EMCON U2N Relay Controller
* **Files:** `include/ocudu/ran/defense/sidelink_relay_controller.h`, `lib/ran/defense/sidelink_relay_controller.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_ooda_remote_commands.{h,cpp}`.
* **Capabilities:**
  * Validates TS 38.331 PC5 resource pools (`pool_id` 1..16, `subchannel_size_prbs` in `{10,12,15,20,25,50,75,100}`, total PRBs `<= 275`, `scs` 15/30/60/120 kHz, TX power `[-30, 33]` dBm, sync priority `gnb_enb | gnss | sync_ref_ue`).
  * Ranks authorized U2N relay UEs by RSRP, battery percentage, and remote-UE load (excluding unauthorized or low-battery candidates).
  * Automatically switches `mode_1_scheduled -> mode_2_autonomous` fallback on EMCON silence or backhaul isolation, generating broadcast JSON/SIB configuration for dismounted handsets.

---

## 3. Runtime Remote Control JSON Commands

### CU-CP: Signed Revocation (`revoke_node` & `revocation_list`)
```json
{
  "cmd": "revoke_node",
  "id_type": "imsi",
  "identifier": "001010123456780",
  "issued_ts_ms": 1735580000000,
  "reason": "ue_captured",
  "signature": "<64-char-hex-hmac-sha256>"
}
```
```json
{
  "cmd": "revocation_list",
  "merge_entries": []
}
```

### DU: OODA & Sidelink Control (`ooda_policy_set`, `ooda_status`, `sidelink_pool_set`, `sidelink_status`)
```json
{
  "cmd": "ooda_policy_set",
  "enabled": true,
  "auto_escape_on_wideband": true,
  "auto_pnt_ota_on_holdover_pct": 70.0,
  "auto_emcon_on_critical_threat": true,
  "action_cooldown_ms": 5000
}
```
```json
{
  "cmd": "sidelink_pool_set",
  "pool_id": 1,
  "subchannel_size_prbs": 10,
  "num_subchannels": 5,
  "scs_khz": 30,
  "max_tx_power_dbm": 23,
  "sync_ref_priority": "gnb_enb",
  "mode_2_fallback_enabled": true
}
```

---

## 4. Verification & Requirements Traceability

| Requirement | Source Files (`src/ocudu`) | GoogleTest Binary & Cases | Result |
| :--- | :--- | :--- | :---: |
| `MOB-ATT-001` | `include/ocudu/security/revocation_manager.h`, `lib/security/revocation_manager.cpp`, `lib/cu_cp/ue_security_manager/ue_security_manager_impl.{h,cpp}`, `apps/units/o_cu_cp/cu_cp/commands/mobile_revocation_remote_commands.{h,cpp}` | `mobile_revocation_test`: 7 tests | **PASS (7/7)** |
| `MOB-ATT-002` | `include/ocudu/du/du_high/defense_ooda_engine.h`, `lib/scheduler/defense/defense_ooda_engine.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_ooda_remote_commands.{h,cpp}` | `mobile_ooda_sidelink_test`: 5 OODA tests | **PASS (5/5)** |
| `MOB-ATT-003` | `include/ocudu/ran/defense/sidelink_relay_controller.h`, `lib/ran/defense/sidelink_relay_controller.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/commands/mobile_ooda_remote_commands.{h,cpp}` | `mobile_ooda_sidelink_test`: 4 Sidelink tests | **PASS (4/4)** |


---

## Enabling & Disabling via YAML Configuration

All Workstream 2 Attrition Security & OODA features default to `false` and are toggled cleanly via YAML (see [YAML_FEATURE_TOGGLES.md](YAML_FEATURE_TOGGLES.md)):

- **CU-CP (`cu_cp.yml` / `gnb.yml`):**
  ```yaml
  cu_cp:
    security:
      revocation_enabled: true          # MOB-ATT-001 (set false to disable revoke_node/revocation_list)
      revocation_hmac_key: ""           # optional >=16-byte HMAC-SHA256 secret (redacted in YAML dumps)
  ```
- **DU (`du.yml` / `gnb.yml`):**
  ```yaml
  defense:
    ooda_enabled: true                  # MOB-ATT-002 (set false to disable OODA loop & ooda_* commands)
    ooda_action_cooldown_ms: 5000
    sidelink_enabled: true              # MOB-ATT-003 (set false to disable PC5 sidelink commands)
    sidelink_emcon_fallback_enabled: true
  ```
