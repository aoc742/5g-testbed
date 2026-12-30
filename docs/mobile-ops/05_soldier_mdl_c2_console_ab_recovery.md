# Mobile Ops Workstream 5: Encrypted Mission Data Load (MDL), Soldier Push-Button Battle-Drill C2 Console & Immutable A/B Watchdog Recovery

This document provides the architecture, operator runbooks, configuration reference, and formal verification traceability for Mobile Ops Workstream 5 (`feat/mobile-soldier-mdl-c2`):

- **`MOB-OPS-001`**: Encrypted Mission Data Load (MDL) Generator, Fail-Closed Verifier & Zero-Touch Tactical Boot Provisioner (`services/mission_data_load/`).
- **`MOB-OPS-002`**: Soldier Push-Button Battle-Drill C2 Console, OCUDU `DEF-OAM-001` HMAC-SHA256 Remote Control Client & ATAK/TAKX CoT 2.0 Comms Overlay Emitter targeting the existing containerized `tak-server:8087` (`services/soldier_c2_console/`).
- **`MOB-OPS-003`**: Immutable A/B Slot Rollback & Autonomous Watchdog Recovery Manager (`services/soldier_c2_console/ab_recovery_manager.py`).

---

## 1. Purpose & Operational Significance

Expeditionary tactical 5G bubbles operated by dismounted squads, mobile convoys, or forward operating bases cannot depend on RF engineers hand-editing YAML files, typing complex JSON remote commands under fire, or manually SSHing into a bricked vehicle compute node after a brownout or corrupted OTA update:

1. **Zero-Touch Cryptographic Mission Fill (`MOB-OPS-001`)**: Packages an entire mission profile—node identity, NATO/DoD non-3GPP band presets, anti-jam escape channels, CNSA 2.0 security policy, DDIL holdover/SATCOM timers, PACE plan, subscriber table, and OAM HMAC secrets—into a time-bounded, AES-256-GCM + HMAC-SHA256 `.mdl` bundle. At boot, `zero_touch_boot.py` verifies authenticity and UTC validity (failing closed on wrong key, tamper, or expiration) and renders ready-to-run `cu_cp.yml`, `du.yml`, `pace_plan.yml`, and `subscribers.json` with zero human YAML editing.
2. **Soldier-Simple Battle-Drills & TAK Situational Awareness (`MOB-OPS-002`)**: Collapses complex multi-command EW, EMCON, LPI, UAC barring, and PACE posture transitions into 5 gloved-hand-friendly push buttons (`CONVOY OTM`, `EMCON SILENT`, `ISR SURGE`, `FOB OVERWATCH`, and two-step guarded `EMERGENCY ZEROIZE`). Every command is signed with OCUDU's exact `DEF-OAM-001` HMAC-SHA256 format, and live bubble health (`GREEN`/`AMBER`/`RED`), PACE tier (`P`/`A`/`C`/`E`), RF coverage ellipse, EW jammer bearing, and watchdog rollback alarms stream as standard TAK CoT 2.0 XML directly into the existing `tak-server:8087` from `feat/takx-ntpf-plugin`.
3. **Self-Healing Immutable A/B Recovery (`MOB-OPS-003`)**: Persists atomic A/B boot metadata across `slot_a` and `slot_b`. Updates boot in trial mode and only commit after consecutive healthy probes across all 5 critical subsystems (`ocucp`, `ocuup`, `odu`, `pace`, `mesh`). Repeated crash/brownout boot loops or sustained watchdog failures trigger deterministic rollback to `last_good_slot` with full JSONL audit trails.

---

## 2. Architecture & Technical Details

```text
  Mission Planner (Rear/S6)                     Tactical Edge Node (Field)
  +-----------------------+                     +------------------------------------------+
  | mission_manifest.yml  |                     | zero_touch_boot.py (MOB-OPS-001)         |
  |        |              |   AES-256-GCM +     |  - Verifies HMAC-SHA256 & AES-GCM AAD    |
  |        v              |   HMAC-SHA256 .mdl  |  - Enforces UTC valid_from..expires_at   |
  |   mdl_tool.py pack    +-------------------->+  - Renders cu_cp.yml / du.yml / pace.yml |
  +-----------------------+                     +--------------------+---------------------+
                                                                     |
  Soldier EUD / Tablet (NVG Dark UI)                                 v
  +-----------------------+                     +------------------------------------------+
  | GET / (static HTML)   |  HTTP JSON/XML      | c2_server.py (MOB-OPS-002)               |
  | 5 One-Tap Drills +    +<------------------->+  - BattleDrillEngine (5 atomic presets)  |
  | Two-Step Zeroize      |                     |  - Two-Step Challenge Token for Zeroize  |
  +-----------------------+                     |  - OcuduOamClient (DEF-OAM-001 HMAC)     |
                                                +-----+--------------+---------------+-----+
                                                      |              |               |
                         HMAC-SHA256 (cmd:ts_ms)      |   CoT 2.0    |    Probes     |
                         WS/HTTP -> OCUDU OAM         v   UDP/TCP    v    (5 subs)   v
                                            +-------------+  +---------------+  +------------------+
                                            | OCUDU RAN   |  | tak-server    |  | ABRecoveryManager|
                                            | cu_cp / du  |  | :8087 (exist) |  | slot_a <-> slot_b|
                                            +-------------+  +---------------+  +------------------+
```

### 2.1 Encrypted MDL Envelope (`MOB-OPS-001`)

- **Key Derivation & Subkey Separation**: Accepts either a raw 256-bit key (`hkdf-sha256-raw`) or a passphrase stretched via PBKDF2-HMAC-SHA256 (200,000 iterations, 16-byte random salt). Independent 256-bit `enc_key` and `mac_key` subkeys are derived via HKDF-SHA256 with distinct `info` domain labels (`ocudu-mdl-v1-aes256gcm-enc` and `ocudu-mdl-v1-hmac-sha256-outer`).
- **Encrypt-then-MAC + GCM AAD**:
  1. Canonical header bytes (`sort_keys=True`, compact UTF-8 JSON) are bound as AES-256-GCM AAD with a fresh 96-bit random nonce.
  2. Outer `HMAC-SHA256(mac_key, canonical_header || "." || nonce || "." || ciphertext)` is verified in constant time (`hmac.compare_digest`) **prior** to decryption.
  3. Plaintext SHA-256 and header/body metadata (`mission_id`, `node_id`, `valid_from`, `expires_at`) are cross-checked after decryption.
  4. Mission validity window (`valid_from <= now_utc <= expires_at`) is enforced fail-closed (`MDLNotYetValidError` / `MDLExpiredError`).

### 2.2 Battle-Drills, OCUDU OAM HMAC & TAK CoT 2.0 (`MOB-OPS-002`)

- **OCUDU `DEF-OAM-001` Request Signing**: Computes lowercase hex `HMAC-SHA256(secret, f"{cmd}:{timestamp_ms}")` and populates `actor`, `timestamp_ms`, and `hmac`. Automatically selects least-privileged configured RBAC credential (`viewer` < `operator` < `admin`; `emergency_zeroize` strictly uses `admin`). Audit logs recursively redact `*hmac*`, `*secret*`, `*token*`, and `*password*` fields to `"[REDACTED]"`.
- **5 Atomic Battle-Drill Presets**:

| Drill ID | Posture Summary | OCUDU OAM Commands Issued | PACE Tier / Health |
| :--- | :--- | :--- | :---: |
| `convoy_otm` | Active mobile RF, moderate LPI (`40ms` SSB), `3 dB` stealth backoff, auto AJ, UAC open | `emcon_set`, `lpi_set`, `stealth_power_set`, `antijam_notch_set`, `uac_barring_set`, `ooda_policy_set` | `P` / `GREEN` |
| `emcon_silent_approach` | Zero-emission `rx_only_silent` (`120s` holdover), max LPI/stealth pre-arm, passive listen + DTN | `stealth_power_set`, `lpi_set`, `emcon_set`, `antijam_notch_set`, `uac_barring_set`, `ooda_policy_set` | `E` / `AMBER` |
| `isr_surge` | Full nominal power, `isr_ul_heavy_5ms` OODA policy, UAC bars normal UEs while exempting AI 1,2,11-15 | `emcon_set`, `lpi_set`, `stealth_power_set`, `antijam_notch_set`, `uac_barring_set`, `ooda_policy_set` | `P` / `GREEN` |
| `fob_overwatch` | `tx_minimal_beacon`, `12 dB` DL / `6 dB` UL backoff, selective UAC `p25`, full-auto EW | `emcon_set`, `lpi_set`, `stealth_power_set`, `antijam_notch_set`, `uac_barring_set`, `ooda_policy_set` | `P` / `GREEN` |
| `emergency_zeroize` | **Two-step confirmed** single-use token + `CONFIRM-ZEROIZE` phrase -> RF cut (`holdover=0`) + key wipe | `emcon_set`, `emergency_zeroize` (`confirm: true`, `admin` HMAC) | `E` / `RED` |

- **Existing TAK Server Integration (`tak-server:8087`)**: `atak_comms_overlay.py` streams standard CoT 2.0 XML (`<event version="2.0">`) over UDP or TCP directly to `tak-server:8087` (`10.53.1.25:8087` on `ocudu_ran_net` / `localhost:8087` on host), attaching `<comms_overlay>` attributes, `<shape><ellipse>` RF coverage bubble, EW jammer bearing (`a-h-G-E-X-E`), and watchdog rollback alarms (`b-a-o-tbl`).

### 2.3 Immutable A/B Rollback State Machine (`MOB-OPS-003`)

- Boot metadata is persisted atomically via temp-file + `os.replace()` to survive abrupt power loss.
- `stage_update(version)` writes the trial image into `standby_slot`, swaps `active_slot <-> standby_slot`, sets `committed=False`, and resets `boot_attempts=0`.
- `on_boot()` increments `boot_attempts` while uncommitted; if prior uncommitted boot attempts already reached `max_failed_boots` (default `3`), it deterministically rolls back to `last_good_slot` before booting the broken slot again.
- `record_health_check(healthy, detail, subsystems)` enforces fail-closed subsystem checks across `("ocucp", "ocuup", "odu", "pace", "mesh")`. After `healthy_probes_required` (default `3`) consecutive healthy probes, `active_slot` commits and becomes `last_good_slot`. After `max_failed_boots` consecutive unhealthy probes, automatic rollback restores `last_good_slot`, marks the bad slot `failed`, and appends a structured JSON audit record.

---

## 3. Configuration & Operator Usage Examples

### 3.1 Generate Key, Pack, Verify & Zero-Touch Provision an MDL Bundle

```bash
# 1. Generate a 256-bit mission key
KEY_HEX=$(python3 -m services.mission_data_load.mdl_tool keygen | python3 -c "import sys,json; print(json.load(sys.stdin)['key_hex'])")

# 2. Pack the mission manifest into an encrypted .mdl bundle
python3 -m services.mission_data_load.mdl_tool pack \
  --manifest configs/mobile/mission_manifest.example.yml \
  --output /tmp/op_iron_lance.mdl \
  --key-hex "$KEY_HEX"

# 3. Inspect header metadata (no key required, zero secrets exposed)
python3 -m services.mission_data_load.mdl_tool inspect --bundle /tmp/op_iron_lance.mdl

# 4. Verify outer HMAC-SHA256, AES-256-GCM tag, and mission UTC window
python3 -m services.mission_data_load.mdl_tool verify \
  --bundle /tmp/op_iron_lance.mdl \
  --key-hex "$KEY_HEX"

# 5. Zero-touch boot provision OCUDU cu_cp.yml, du.yml, pace_plan.yml, subscribers.json
python3 -m services.mission_data_load.zero_touch_boot \
  --bundle /tmp/op_iron_lance.mdl \
  --out-dir /tmp/ocudu-runtime-cfg \
  --key-hex "$KEY_HEX" \
  --validate-cmd "ocucp --dryrun -c {cu_cp_yml}"
```

### 3.2 Run the Soldier C2 Console Connected to OCUDU OAM & Existing TAK Server

```bash
# Launch dark NVG tactical web UI on :8095 streaming CoT 2.0 to existing tak-server:8087
python3 -m services.soldier_c2_console.c2_server \
  --host 0.0.0.0 \
  --port 8095 \
  --node-id tactical-bubble-01 \
  --callsign SHADOW-6 \
  --oam-mode ws \
  --oam-host 127.0.0.1 \
  --oam-port 8001 \
  --tak-host tak-server \
  --tak-port 8087 \
  --tak-proto udp \
  --state-file /var/lib/ocudu/ab_boot_state.json
```

### 3.3 REST API Examples (One-Tap Drill & Two-Step Zeroize)

```bash
# Trigger EMCON Silent Approach
curl -sS -X POST http://127.0.0.1:8095/api/drill \
  -H 'Content-Type: application/json' \
  -d '{"drill": "emcon_silent_approach"}'

# Fetch live TAK CoT 2.0 XML
curl -sS http://127.0.0.1:8095/api/cot

# Two-step Emergency Zeroize (Step 1: request challenge token)
TOKEN=$(curl -sS -X POST http://127.0.0.1:8095/api/zeroize \
  -H 'Content-Type: application/json' \
  -d '{"step": "challenge"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['challenge']['confirm_token'])")

# Two-step Emergency Zeroize (Step 2: confirm with token + phrase)
curl -sS -X POST http://127.0.0.1:8095/api/zeroize \
  -H 'Content-Type: application/json' \
  -d "{\"step\":\"confirm\",\"confirm\":true,\"confirm_token\":\"$TOKEN\",\"confirm_phrase\":\"CONFIRM-ZEROIZE\"}"
```

### 3.4 Immutable A/B Recovery CLI

```bash
python3 -m services.soldier_c2_console.ab_recovery_manager --state-file /tmp/ab_state.json stage --version 2.4.0
python3 -m services.soldier_c2_console.ab_recovery_manager --state-file /tmp/ab_state.json boot
python3 -m services.soldier_c2_console.ab_recovery_manager --state-file /tmp/ab_state.json probe --healthy true --detail "all subsystems green"
python3 -m services.soldier_c2_console.ab_recovery_manager --state-file /tmp/ab_state.json status
```

---

## 4. Formal Test Cases & Requirements Traceability Table

Executed command:
```bash
/home/austin/testbed-mobile-worktrees/py-venv/bin/pytest -v tests/mobile_ops/test_soldier_mdl_c2.py
```

| Requirement ID | Capability | Implementation Files | Pytest Test Cases (`tests/mobile_ops/test_soldier_mdl_c2.py`) | Result |
| :--- | :--- | :--- | :--- | :---: |
| `MOB-OPS-001` | AES-256-GCM + HMAC-SHA256 Encrypted MDL pack/unpack, fail-closed wrong-key / tamper / expiry checks, CLI tool, and zero-touch OCUDU `cu_cp.yml` / `du.yml` / `pace_plan.yml` boot provisioner with `--validate-cmd` hook | `services/mission_data_load/__init__.py`, `services/mission_data_load/mdl_crypto.py`, `services/mission_data_load/mdl_tool.py`, `services/mission_data_load/zero_touch_boot.py`, `configs/mobile/mission_manifest.example.yml` | `test_mob_ops_001_aes256_gcm_roundtrip_raw_key_and_passphrase`, `test_mob_ops_001_wrong_key_fails_closed`, `test_mob_ops_001_ciphertext_and_header_tamper_rejected`, `test_mob_ops_001_expired_and_not_yet_valid_mission_window_rejected`, `test_mob_ops_001_malformed_manifest_and_bundle_fail_closed`, `test_mob_ops_001_zero_touch_boot_renders_valid_ocudu_defense_configs`, `test_mob_ops_001_cli_tools_end_to_end` | **PASS (7/7)** |
| `MOB-OPS-002` | 5 Atomic Soldier Battle-Drills, exact OCUDU `DEF-OAM-001` HMAC-SHA256 signing & RBAC/redaction, two-step `emergency_zeroize` guard, TAK CoT 2.0 XML emitter (`tak-server:8087` UDP/TCP), and zero-dep dark NVG HTTP C2 console | `services/soldier_c2_console/__init__.py`, `services/soldier_c2_console/ocudu_oam_client.py`, `services/soldier_c2_console/battle_drills.py`, `services/soldier_c2_console/atak_comms_overlay.py`, `services/soldier_c2_console/c2_server.py`, `services/soldier_c2_console/static/index.html` | `test_mob_ops_002_exact_def_oam_001_hmac_formula_and_audit_redaction`, `test_mob_ops_002_all_5_battle_drills_signed_and_zeroize_two_step_guard`, `test_mob_ops_002_tak_cot_xml_validation_and_real_udp_delivery`, `test_mob_ops_002_http_c2_server_end_to_end` | **PASS (4/4)** |
| `MOB-OPS-003` | Immutable A/B slot (`slot_a`/`slot_b`) atomic JSON persistence, 5-subsystem (`ocucp`/`ocuup`/`odu`/`pace`/`mesh`) commit gating, deterministic rollback on boot crash loops & watchdog probe failures, structured JSONL audit log | `services/soldier_c2_console/ab_recovery_manager.py` | `test_mob_ops_003_stage_healthy_boot_and_commit_with_subsystem_gating`, `test_mob_ops_003_automatic_rollback_on_repeated_boot_crashes`, `test_mob_ops_003_automatic_rollback_on_watchdog_probe_failures_and_audit_log` | **PASS (3/3)** |
| **Total** | **Workstream 5 Complete** | **14 files created** | **14 / 14 PASSED (0 failed, 0 skipped)** | **100% PASS** |


---

## Enabling & Disabling via YAML Configuration

Workstream 5 provides a **master `features:` YAML toggle matrix** inside `configs/mobile/mission_manifest.example.yml` (`MOB-OPS-001`) that controls both rendered OCUDU YAML configs (`cu_cp.yml`, `du.yml`) and 5G-Testbed services (`MOB-OPS-002`, `MOB-OPS-003`). See [YAML_FEATURE_TOGGLES.md](YAML_FEATURE_TOGGLES.md) for the complete 38-feature reference:

```yaml
features:
  cu_cp:
    emergency_zeroize_enabled: true     # DEF-SEC-002
    revocation_enabled: true            # MOB-ATT-001
    watchdog_enabled: true              # DEF-OAM-002
  du:
    pnt_enabled: true                   # DEF-PNT-001..004
    emcon_enabled: true                 # DEF-EW-001/004
    lpi_enabled: true                   # DEF-EW-002/004
    stealth_power_enabled: true         # DEF-EW-003/004
    antijam_enabled: true               # DEF-AJ-001..004
    uac_barring_enabled: true           # DEF-DDIL-003
    sync_hop_enabled: true              # MOB-RF-002
    tactical_son_enabled: true          # MOB-RF-001
    iab_reparent_enabled: true          # MOB-RF-003
    ooda_enabled: true                  # MOB-ATT-002
    sidelink_enabled: true              # MOB-ATT-003
    watchdog_enabled: true              # DEF-OAM-002
  services:
    soldier_c2_console_enabled: true    # MOB-OPS-002 (set false -> SoldierC2App returns HTTP 503)
    ab_recovery_enabled: true           # MOB-OPS-003 (set false -> ABRecoveryManager suppresses rollback)
```
