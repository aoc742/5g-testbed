# Mobile Ops Workstream 3: Multi-Transport PACE Orchestrator, Application-Aware Traffic Shedding & 3GPP MCPTT / RoIP / CoT Tactical Bridge

This document specifies the operational purpose, architecture, configuration, API/CLI usage, and formal verification traceability for **5G-Testbed Mobile Ops Workstream 3** (`MOB-PACE-001`, `MOB-PACE-002`, `MOB-PACE-003`) on branch `feat/mobile-pace-orchestrator`.

---

## 1. Purpose & Operational Significance

Expeditionary mobile 5G command posts (e.g., vehicle-mounted OCUDU 5G SA RAN + Intel Aether 5GC + Kamailio IMS) operate under **DDIL (Denied, Degraded, Intermittent, and Limited)** backhaul conditions caused by terrain masking, mobility, orbital handovers, and electronic warfare (EW) jamming. Relying on a single terrestrial backhaul link creates a single point of failure, while naive failover without traffic shaping floods narrowband alternate links with HD ISR video and starves Fires, Command & Control (C2), and tactical voice.

Workstream 3 solves three tightly coupled tactical survivability problems:

1. **Automated Multi-Transport PACE Continuity (`MOB-PACE-001`)**: Continuously probes **Primary (5G IAB/Terrestrial)**, **Alternate (LEO SATCOM)**, **Contingent (Tactical MANET/MEO)**, and **Emergency (Narrowband HF/MUOS/3GPP PC5)** links, transitioning cleanly with hysteresis and dwell-time anti-flap protection while re-tuning OCUDU CU-CP DDIL SCTP/NGAP/F1AP/RRC timers (`DEF-DDIL-002`) and publishing TAK Cursor-on-Target (CoT) PACE status badges.
2. **Application-Aware Priority Traffic Shedding (`MOB-PACE-002`)**: Dynamically binds each PACE tier to deterministic Linux `tc` (HTB + `fq_codel` + `u32` DSCP classification) and `iptables` (DiffServ marking + explicit `DROP` shedding) policies so Fires/C2 (`EF`) and MCPTT/ATAK (`AF41`) remain protected as available bandwidth collapses from `50 Mbps` down to `64 kbps`.
3. **Interoperable Tactical Voice & Narrowband SA (`MOB-PACE-003`)**: Provides 3GPP TS 24.380-inspired **MCPTT Floor Control** with immediate **Emergency Preemption** and stuck-PTT timeout protection, a real UDP **RoIP Gateway** bridging 5G MCPTT/VoNR RTP audio to legacy tactical radios (PRC-152 / PRC-163 / PRC-167), and a lossless **Narrowband TAK CoT XML Compressor** achieving **>= 70% wire-size reduction** (74–78% measured on realistic TAK PLI & PACE badges) with CRC32 end-to-end integrity.

---

## 2. System Architecture & Technical Design

```mermaid
flowchart LR
    subgraph Probing["MOB-PACE-001: Multi-Transport PACE Orchestrator"]
        LP["LinkProber (UDP / TCP / ICMP / Injected)"] --> PE["PaceEngine (Hysteresis & Dwell Guard)"]
        API["Stdlib HTTP API (/health /status /override /metrics)"] <--> PE
    end

    PE -->|"DDIL Profile Action"| OCUDU["OCUDU CU-CP (terrestrial / leo / meo / geo_satcom)"]
    PE -->|"Active Tier + Bandwidth"| TS["MOB-PACE-002: TrafficShedder (Linux tc HTB + iptables DSCP/DROP)"]
    PE -->|"PACE CoT Badge XML"| CC["MOB-PACE-003: CotCompressor (Token Dict + DEFLATE zdict + CRC32)"]

    subgraph TacticalVoice["MOB-PACE-003: 3GPP MCPTT & RoIP Bridge"]
        FS["McpttFloorServer (Priority 1..15, Emergency Preemption, Timeout Guard)"]
        RG["RoipGateway (5G RTP/UDP <-> PRC-152/163/167 PCM/UDP, PTT + COR/VOX)"]
        FS -.-> RG
    end

    CC -->|"Compressed CoT (>=70% reduction)"| NB["Contingent / Emergency Narrowband Link (HF / MUOS / PC5)"]
```

### 2.1 `MOB-PACE-001`: Multi-Transport PACE Engine (`services/pace_orchestrator/`)

| Module | Responsibility |
| :--- | :--- |
| `models.py` | Immutable dataclasses (`PaceTier`, `LinkThresholds`, `TransportConfig`, `PacePlanConfig`, `LinkTelemetry`, `DdilProfileAction`), YAML loader, strict Linux interface validation, structured JSON logger, and OCUDU DDIL preset table (`terrestrial`, `leo_satcom`, `meo_satcom`, `geo_satcom`). |
| `link_prober.py` | Real active multi-transport prober supporting **UDP** echo frames (`UdpProbeResponder` companion), **TCP** connect RTT/jitter/loss, **ICMP** `ping` parsing, and deterministic **injected** telemetry for CI/HIL simulation. |
| `pace_engine.py` | Hysteresis-guarded PACE state machine tracking per-tier `healthy_streak` and `degraded_streak`, dwell-timer anti-flap enforcement (`flaps_prevented` counter), multi-tier skip/fallback, operator `override_tier` / `clear_override`, OCUDU DDIL action emission, TAK CoT v2.0 PACE badge XML generation, and Prometheus metrics exposition. |
| `api.py` | Zero-dependency stdlib `ThreadingHTTPServer` exposing `GET /health`, `GET /status`, `POST /override`, `DELETE /override`, and `GET /metrics`. |
| `cli.py` | Operator CLI (`serve`, `plan`, `validate`) entrypoint (`python -m services.pace_orchestrator.cli`). |

**PACE Tier to OCUDU DDIL Profile Mapping:**

| PACE Tier | Bearer Transport | Nominal BW | OCUDU DDIL Profile | SCTP `rto_min/init/max` | NGAP / F1AP Timeout |
| :---: | :--- | :---: | :---: | :---: | :---: |
| **`P`** | 5G IAB / Terrestrial | 50,000 kbps | `terrestrial` | 120 / 120 / 500 ms | 5 s / 1 s |
| **`A`** | LEO SATCOM | 10,000 kbps | `leo_satcom` | 300 / 500 / 4000 ms | 10 s / 3 s |
| **`C`** | Tactical MANET / MEO | 1,024 kbps | `meo_satcom` | 600 / 1000 / 8000 ms | 15 s / 5 s |
| **`E`** | Narrowband HF / MUOS / PC5 | 64 kbps | `geo_satcom` | 1500 / 2500 / 15000 ms | 30 s / 10 s |

### 2.2 `MOB-PACE-002`: Application-Aware Traffic Shedder (`services/pace_orchestrator/traffic_shedder.py`)

Each PACE tier deterministically drives DiffServ admission, HTB bandwidth allocation (`1:10`..`1:40` with `fq_codel` leaves and `u32 match ip dsfield <tos> 0xfc`), `iptables -t mangle` DSCP marking, and `iptables -t filter` `DROP` rules:

| Traffic Class | DSCP (TOS Hex) | Tactical Applications | Tier `P` | Tier `A` | Tier `C` | Tier `E` |
| :---: | :---: | :--- | :---: | :---: | :---: | :---: |
| **`EF`** | 46 (`0xb8`) | Fires / C2 / Emergency VoNR / Compressed CoT Bursts | **ADMIT** (15%–100%) | **ADMIT** (20%–100%) | **ADMIT** (45%–100%) | **ADMIT** (100%) |
| **`AF41`** | 34 (`0x88`) | 3GPP MCPTT Voice / RoIP & Standard ATAK CoT | **ADMIT** (20%–100%) | **ADMIT** (30%–100%) | **ADMIT** (55%–100%) | **DROP** (0 kbps) |
| **`AF21`** | 18 (`0x48`) | SD ISR Full-Motion Video & Telemetry | **ADMIT** (30%–100%) | **ADMIT** (38%–88%) | **DROP** (0 kbps) | **DROP** (0 kbps) |
| **`BE`** | 0 (`0x00`) | HD ISR Video & Bulk Data Sync | **ADMIT** (35%–100%) | **THROTTLE** (12% cap) | **DROP** (0 kbps) | **DROP** (0 kbps) |

Security safeguards:
- Interface names are validated against `^[a-zA-Z0-9_.:-]{1,15}$` before generating any `tc` or `iptables` rule.
- Commands are stored and executed strictly as argument vectors (never `shell=True`), with `dry_run=True` enabled by default for safe CI/container execution.

### 2.3 `MOB-PACE-003`: MCPTT Floor Control, RoIP Bridge & CoT Compressor (`services/mcptt_roip_bridge/`)

1. **`McpttFloorServer` (`mcptt_floor_server.py`)**:
   - Implements `FLOOR_REQUEST`, `FLOOR_GRANTED`, `FLOOR_TAKEN`, `FLOOR_DENY`, `FLOOR_RELEASE`, `FLOOR_REVOKE`, `FLOOR_IDLE`, and `FLOOR_QUEUE_POSITION_INFO` PDUs with JSON wire serialization.
   - Priority levels **`1` (Emergency / Commander) .. `15` (Routine)** with min-heap priority wait queueing.
   - **Emergency Preemption**: Any caller with `emergency=True` (or `priority <= emergency_priority_threshold` or `preempt_capable=True`) and strictly higher priority (`priority < active.priority`) immediately revokes the active speaker (`FLOOR_REVOKE`, cause `PREEMPTED_BY_HIGHER_PRIORITY`), takes the floor, and notifies all talkgroup members.
   - **Late-Entry Notification**: New members calling `join_talkgroup()` while a transmission is active immediately receive `FLOOR_TAKEN(late_entry=True)` with remaining floor duration.
   - **Hot-Mic Timeout Safety Guard**: Automatically revokes active grants exceeding `max_floor_duration_sec` (`FLOOR_REVOKE`, cause `MAX_FLOOR_DURATION_EXCEEDED`) and promotes the highest-priority queued caller.
2. **`RoipGateway` (`roip_gateway.py`)**:
   - Real bidirectional UDP socket bridge between **RFC 3550 RTP** (`V=2`, 12-byte header + 16-bit PCM payload) on the 5G MCPTT/VoNR side and **CRC32-protected `ROIP` UDP/PCM frames** (`!4sBBHIIH` header + PCM payload + `!I` CRC32) for legacy PRC-152/163/167 tactical radios.
   - **PTT Keying State Machine** (`IDLE -> RADIO_TX -> HOLD_HANGOVER -> IDLE`): Keys radio PTT (`FLAG_PTT_ACTIVE=1`) on voice activity above `vox_threshold_rms` and sends an explicit unkey frame (`FLAG_PTT_ACTIVE=0`) once `ptt_hangover_sec` elapses.
   - **Squelch / COR & VOX Gating**: Computes real 16-bit signed PCM RMS energy; drops sub-squelch static or frames without `FLAG_COR_SQUELCH` open.
   - Supports both **half-duplex echo/loopback suppression** (default tactical radio mode) and **full-duplex loopback** verification.
3. **`CotCompressor` (`cot_compressor.py`)**:
   - Two-stage lossless narrowband CoT XML codec:
     1. Reversible CoT field-token dictionary substitution (tokens `0x80..0xFE`, escape byte `0xFF` preserving arbitrary UTF-8 byte-for-byte).
     2. Raw DEFLATE (`zlib`, level 9, `wbits=-15`) seeded with a domain-tuned CoT preset dictionary (`zdict`), wrapped in an 8-byte binary envelope (`"CT"`, version, dict version, big-endian `CRC32`).
   - Defensively rejects DTD/`<!ENTITY` (XXE) inputs, non-`<event>` XML roots, decompression bombs, bad magic/version bytes, truncation, and single-bit corruption (`CotIntegrityError`).
   - Verified ratios: **78.36%** reduction on ATAK PLI CoT (`730 B -> 158 B`) and **74.40%** reduction on PACE Badge CoT (`668 B -> 171 B`).

---

## 3. Configuration & Operator Usage Examples

### 3.1 Reference PACE Plan (`configs/mobile/pace_plan.yml`)

```yaml
node_id: "MOB-NODE-ALPHA-01"
callsign: "SABER-6-5G"
probe_interval_sec: 2.0
default_interface: "eth0"

transports:
  P:
    name: "5G-IAB-Terrestrial"
    interface: "eth0"
    probe_method: "udp"
    probe_target: "10.53.20.2"
    probe_port: 47890
    ddil_profile: "terrestrial"
    nominal_bw_kbps: 50000
    thresholds:
      max_rtt_ms: 45.0
      max_loss_pct: 2.0
      max_jitter_ms: 15.0
      min_bw_kbps: 15000.0
      promote_hysteresis: 3
      demote_hysteresis: 3
      dwell_sec: 15.0
```

### 3.2 CLI Usage

```bash
# Validate PACE plan configuration
python3 -m services.pace_orchestrator.cli --config configs/mobile/pace_plan.yml validate

# Inspect generated Linux tc + iptables shedding script for Tier C (Contingent)
python3 -m services.pace_orchestrator.cli --config configs/mobile/pace_plan.yml plan --tier C --format shell

# Start PACE Orchestrator + HTTP API (safe dry-run tc/iptables mode by default)
python3 -m services.pace_orchestrator.cli --config configs/mobile/pace_plan.yml serve --host 0.0.0.0 --port 8085
```

### 3.3 HTTP JSON API Control

```bash
# Health check
curl -s http://127.0.0.1:8085/health

# Full PACE status, DDIL action, shedding matrix & TAK CoT PACE badge XML
curl -s http://127.0.0.1:8085/status | jq '{active_tier, effective_ddil_profile, override_active, shed_classes: .shedding_plan.shed_classes}'

# Operator manual override to Emergency Tier E
curl -s -X POST http://127.0.0.1:8085/override \
  -H 'Content-Type: application/json' \
  -d '{"tier":"E","reason":"EW_SATCOM_JAMMING","operator":"S6-LEAD"}'

# Clear manual override and resume automatic hysteresis-guarded PACE control
curl -s -X DELETE http://127.0.0.1:8085/override

# Prometheus metrics scrape
curl -s http://127.0.0.1:8085/metrics
```

---

## 4. Formal Test Cases & Requirements Traceability Table

Run the full verification suite:

```bash
/home/austin/testbed-mobile-worktrees/py-venv/bin/pytest -v tests/mobile_ops/test_pace_orchestrator.py tests/mobile_ops/test_mcptt_roip_bridge.py
```

| Req ID | Test Case ID | Verification Scope | Pytest Target | Status |
| :--- | :--- | :--- | :--- | :---: |
| `MOB-PACE-001` | `TC-PACE-001` | Reference YAML schema loading (`P`/`A`/`C`/`E`, thresholds, OCUDU DDIL profiles) | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_load_reference_yaml_plan` | PASS |
| `MOB-PACE-001` | `TC-PACE-002` | Cascading automatic fail-down `P -> A -> C -> E` and OCUDU DDIL preset emission | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_cascading_faildown_p_a_c_e_and_ddil_emission` | PASS |
| `MOB-PACE-001` | `TC-PACE-003` | Hysteresis & dwell-time anti-flap protection under intermittent RF fades | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_hysteresis_anti_flap_guard` | PASS |
| `MOB-PACE-001` | `TC-PACE-004` | Recovery promotion back to `P` after satisfying `promote_hysteresis` & `dwell_sec` | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_recovery_promotion_after_hysteresis_and_dwell` | PASS |
| `MOB-PACE-001` | `TC-PACE-005` | Multi-tier direct failover (`P -> C`) & all-links-degraded `E` survivability fallback | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_multi_tier_skip_and_all_down_emergency_fallback` | PASS |
| `MOB-PACE-001` | `TC-PACE-006` | Operator manual override (`override_tier`) locking & `clear_override` resumption | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_operator_manual_override_and_clear` | PASS |
| `MOB-PACE-001` | `TC-PACE-007` | Live localhost UDP & TCP `LinkProber`, injected mocks, and closed-port unreachability | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_live_udp_and_tcp_link_prober_and_injected_mode` | PASS |
| `MOB-PACE-001` | `TC-PACE-008` | `LinkProber` ICMP `ping` RTT/mdev/loss parser (healthy & 100% loss paths) | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_icmp_prober_parsing` | PASS |
| `MOB-PACE-001` | `TC-PACE-009` | HTTP API (`/health`, `/status`, `/override`, `/metrics`), negative HTTP 400 checks & CoT PACE badge XML | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_http_api_and_cot_badge_xml` | PASS |
| `MOB-PACE-001` | `TC-PACE-010` | CLI `validate` and `plan --format shell` execution | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_001_cli_validate_and_plan` | PASS |
| `MOB-PACE-002` | `TC-SHED-001` | Per-tier (`P`, `A`, `C`, `E`) shedding matrix & exact per-class bandwidth budgets | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_002_per_tier_shedding_matrix_and_budgets` | PASS |
| `MOB-PACE-002` | `TC-SHED-002` | Linux `tc` (HTB/`fq_codel`/`u32` DSCP) & `iptables` (DSCP mark + `DROP`) generation & `apply()` | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_002_linux_tc_and_iptables_rule_generation_and_apply` | PASS |
| `MOB-PACE-002` | `TC-SHED-003` | Security input validation rejecting shell injection in Linux interface names | `tests/mobile_ops/test_pace_orchestrator.py::test_mob_pace_002_rejects_invalid_interface_and_injection` | PASS |
| `MOB-PACE-003` | `TC-MCPTT-001` | MCPTT normal `FLOOR_REQUEST` -> `FLOOR_GRANTED`/`FLOOR_TAKEN` -> `FLOOR_RELEASE` -> `FLOOR_IDLE` | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_mcptt_floor_grant_taken_release_idle` | PASS |
| `MOB-PACE-003` | `TC-MCPTT-002` | MCPTT strict priority queue promotion ordering (`1`..`15`) | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_mcptt_priority_queue_ordering` | PASS |
| `MOB-PACE-003` | `TC-MCPTT-003` | MCPTT Emergency Preemption (`FLOOR_REVOKE` active Routine speaker, equal-priority non-preemption) | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_mcptt_emergency_preemption` | PASS |
| `MOB-PACE-003` | `TC-MCPTT-004` | MCPTT late-entry `FLOOR_TAKEN(late_entry=True)` & hot-mic floor-timeout safety guard | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_mcptt_late_entry_and_timeout_safety_guard` | PASS |
| `MOB-PACE-003` | `TC-MCPTT-005` | MCPTT wire codec roundtrip & invalid priority / non-holder release rejection | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_mcptt_wire_codec_and_negative_inputs` | PASS |
| `MOB-PACE-003` | `TC-MCPTT-006` | MCPTT queue capacity enforcement (`QUEUE_FULL`) & speaker departure auto-promotion | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_mcptt_queue_full_and_leave_talkgroup_promotion` | PASS |
| `MOB-PACE-003` | `TC-ROIP-001` | Real localhost UDP 5G RTP -> Tactical Radio RoIP/PCM bridging, VOX gating, PTT key & hangover unkey | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_roip_localhost_udp_5g_to_radio_ptt_and_hangover` | PASS |
| `MOB-PACE-003` | `TC-ROIP-002` | Real localhost UDP Radio -> 5G RTP bridging, COR/VOX squelch gating, CRC rejection & full-duplex loopback | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_roip_localhost_udp_radio_to_5g_squelch_and_full_duplex` | PASS |
| `MOB-PACE-003` | `TC-ROIP-003` | Half-duplex RoIP echo suppression during `RADIO_TX` & own-SSRC loopback guard | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_roip_half_duplex_echo_and_ssrc_loopback_suppression` | PASS |
| `MOB-PACE-003` | `TC-COT-001` | Narrowband CoT XML compression (`>= 70%` wire reduction) & 100% lossless UTF-8 XML roundtrip | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_cot_compressor_70pct_reduction_and_lossless_roundtrip` | PASS |
| `MOB-PACE-003` | `TC-COT-002` | CoT CRC32 integrity tampering, bit-flip, truncation, bad magic & XXE/DTD rejection | `tests/mobile_ops/test_mcptt_roip_bridge.py::test_mob_pace_003_cot_compressor_crc32_integrity_and_security_rejection` | PASS |


---

## Enabling & Disabling via YAML Configuration

All Workstream 3 PACE, Traffic Shedding, and MCPTT/RoIP/CoT features are toggled in `configs/mobile/pace_plan.yml` (see [YAML_FEATURE_TOGGLES.md](YAML_FEATURE_TOGGLES.md)):

```yaml
enabled: true                           # MOB-PACE-001 (set false to suppress automatic PACE failover)
traffic_shedding:
  enabled: true                         # MOB-PACE-002 (set false to skip Linux tc/iptables shedding)
mcptt_roip_bridge:
  enabled: true                         # MOB-PACE-003 (set false to disable MCPTT/RoIP bridge)
  cot_compression_enabled: true         # MOB-PACE-003 (set false to disable narrowband CoT compression)
```
