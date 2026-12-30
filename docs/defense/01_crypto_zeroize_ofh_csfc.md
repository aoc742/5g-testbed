# Defense Cryptographic Compliance, Zeroization, Secure OFH/MACsec & CSfC Transport

This document specifies the architecture, configuration, operational controls, and requirements verification for OCUDU Workstream 1 (`DEF-SEC-001` through `DEF-SEC-004`).

## 1. Architecture Overview

### 1.1 FIPS 140-3 / CNSA 2.0 Algorithm Policy & ZUC Lockout (`DEF-SEC-001`)

OCUDU enforces cryptographic compliance profiles (`standard`, `fips_140_3`, `cnsa_2_0`) across AS algorithm negotiation, CU-CP configuration validation, handover preparation, and Xn context retrieval:

- **Policy Engine** (`include/ocudu/security/defense_crypto_policy.h`, `lib/security/defense_crypto_policy.cpp`):
  - `defense_crypto_profile::{standard, fips_140_3, cnsa_2_0}` and `defense_crypto_policy`.
  - In `fips_140_3` and `cnsa_2_0` profiles:
    - Strictly prohibits null crypto (`NEA0`, `NIA0`), SNOW 3G (`NEA1`, `NIA1`), and **ZUC (`NEA3`, `NIA3`)**.
    - Permits only AES-based 3GPP AS algorithms (`NEA2` / `NIA2`, TS 33.501 Annex D).
    - Requires both user-plane integrity (`integrity: required`) and confidentiality (`confidentiality: required`).
    - Mandates key log redaction (`redact_keys_in_logs: true`) and transport security enforcement.
  - Helpers: `is_ciphering_allowed()`, `is_integrity_allowed()`, `filter_ciphering_preferences()`, `filter_integrity_preferences()`, `validate_security_config()`, and `validate_dtls_config()`.
- **AS Context & Xn Retrieval Enforcement**:
  - `security_context::select_algorithms(..., const defense_crypto_policy&)` skips and logs blocked algorithms; returns `false` if no compliant algorithm is supported by the UE.
  - `ue_security_manager::init_security_context()`, `init_handover_security_context()`, and `init_retrieved_security_context()` enforce `security_manager_config::crypto_policy`.
  - **Xn Retrieval Bypass Closure**: when a peer gNB signals explicit algorithms in a retrieved context (`init_retrieved_security_context`), `ue_security_manager` validates both the integrity and ciphering algorithms against `cfg.crypto_policy` before deriving keys; non-compliant peer proposals (e.g., `NEA0`, `NEA3/NIA3`, `NEA1/NIA1`) are rejected and the context is immediately zeroized.

### 1.2 Key Log Redaction, Deterministic Key Zeroization & Emergency Zeroize (`DEF-SEC-002`)

- **Deterministic Memory Wipe** (`include/ocudu/security/zeroize.h`):
  - `secure_zeroize(void*, size_t)` wraps `mbedtls_platform_zeroize` followed by `std::atomic_signal_fence(std::memory_order_seq_cst)` so optimizing compilers cannot elide key wipes (NIST SP 800-88 Rev. 1, FIPS 140-3 IG Section 9.7.B).
- **Zero-Exposure Key Logging**:
  - `format_redacted_key()` emits `[REDACTED len=<N> fp=<8-hex-sha256-prefix>]` without exposing raw key bytes.
  - Raw `K_gNB`, `K_rrc_*`, `K_up_*`, `K_enc`, and `K_int` dumps are redacted in `lib/security/security.cpp`, all ciphering engines (`nea1`, `nea2`, `nea2_psa`, `nea2_ipsec_mb`, `nea3`), all integrity engines (`generic`, `nia2_cmac`, `nia2_non_cmac`, `nia2_psa`, `nia2_ipsec_mb`), and globally via `fmt::formatter<sec_key>` / `fmt::formatter<sec_128_key>`.
- **Zeroizing Destructors & `zeroize()` Methods**:
  - Implemented across `sec_as_keys`, `sec_as_config`, `sec_128_as_config`, `security_context`, `iab_ipsec_kdf_material`, `iab_ipsec_xfrm_manager`, `ue_security_manager`, `security_engine_impl`, all ciphering/integrity engine implementations, and `ether::macsec_config` / `ether::macsec_protector`.
  - Live engines (`security_engine_impl`, `macsec_protector`) transition to a fail-closed zeroized state upon wipe so subsequent traffic is never encrypted with all-zero keys.
- **Emergency Zeroize Registry & Remote Control** (`include/ocudu/security/emergency_zeroize.h`, `lib/security/emergency_zeroize.cpp`, `apps/services/remote_control/emergency_zeroize_remote_command.h`):
  - Thread-safe `emergency_zeroize_registry` tracks live key stores via RAII `scoped_zeroize_registration` handles.
  - Registered on both CU-CP (`o_cu_cp_builder.cpp`) and DU (`o_du_high_unit_factory.cpp`) as WebSocket remote command `emergency_zeroize`.
  - Requires explicit confirmation `{"confirm": true}`; returns wiped component count, component names, and UTC/Unix timestamps.

### 1.3 Split 7.2x Open Fronthaul L2 MACsec AES-256-GCM Protection (`DEF-SEC-003`)

- **Protector Core** (`include/ocudu/ofh/ethernet/macsec_config.h`, `lib/ofh/ethernet/macsec_protector.{h,cpp}`):
  - MbedTLS AES-256-GCM (`mbedtls_gcm_context`) operating over L2 Ethernet frames with zero dynamic allocations on the TX/RX hot paths.
  - **Wire Format (+32 bytes overhead)**:
    - `Bytes 0..11`: Destination MAC (6B) + Source MAC (6B) — authenticated AAD.
    - `Bytes 12..27`: 16-byte SecTAG (`0x88E5` EtherType | `TCI/AN` | `SL` | 32-bit SCI id | 64-bit monotonic PN) — authenticated AAD.
    - `Bytes 28..(28+payload-1)`: AES-256-GCM encrypted original Ethernet tail (VLAN tag + eCPRI EtherType `0xAEFE` + C/U-Plane payload).
    - `Trailing 16 bytes`: 128-bit GCM ICV authentication tag.
  - **Security Controls**:
    - 96-bit GCM nonce composed from folded 64-bit SCI salt (4B) + strictly monotonic 64-bit PN (8B).
    - Sliding-window anti-replay protection (configurable `[1, 1024]`, default `64` packets); replay window only advances after successful GCM tag verification.
    - `rotate_key()` deterministically zeroizes the previous SAK, updates AN, and resets PN/replay state.
    - Registered with `emergency_zeroize_registry`.
- **OFH Pipeline Integration**:
  - `macsec_ethernet_transmitter` (pre-allocated batch TX buffers) and `macsec_ethernet_receiver` (pre-allocated `ethernet_rx_buffer_pool`) wrap the underlying socket or DPDK Ethernet link in `lib/ofh/ofh_factories.cpp` (`create_txrx()`).
  - `lib/ofh/transmitter/ofh_transmitter_factories.cpp` (`create_eth_frame_pool()`) adds `MACSEC_OVERHEAD_BYTES` (`+32` bytes) to `headers_size` when MACsec is enabled so U-Plane IQ fragmentation fits strictly within the configured link MTU.

### 1.4 CSfC Transport Hardening (`DEF-SEC-004`)

- **DTLS Policy Enforcement** (`include/ocudu/gateways/dtls_context_config.h`, `lib/security/defense_crypto_policy.cpp`, `lib/gateways/sctp_dtls.cpp`):
  - Validates `require_transport_security`, mandatory certificate/key/CA paths, minimum DTLS 1.2 (`DTLS1_2_VERSION`), strict FIPS/CNSA cipher allowlist (`ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384`), NIST ECDH curves (`P-384:P-521` for CNSA 2.0; `P-256` also permitted in FIPS 140-3), and certificate chain `max_verify_depth` in `[1, 10]`.
  - Applied unconditionally via `validate_dtls_config()` and enforced on `SSL_CTX` inside `#ifdef OCUDU_HAVE_OPENSSL_DTLS`.
- **UDP CSfC Outer-Tunnel MTU Clamping & DSCP Preservation** (`include/ocudu/gateways/udp_network_gateway.h`, `lib/gateways/udp_network_gateway_impl.cpp`):
  - Optional `csfc_mtu_clamp_bytes` drops outbound UDP PDUs exceeding the clamped inner payload budget (avoiding outer dual-tunnel IPsec+GRE/ESP fragmentation/blackholing) without interrupting valid PDUs in the same TX batch.
  - Socket `IP_TOS` (IPv4) / `IPV6_TCLASS` (IPv6) DSCP marking uses a kernel-compliant `int` option with `[0, 63]` range validation across F1-U, NG-U, and Xn-U UDP gateways.
- **AES-256-GCM IPsec XFRM** (`include/ocudu/security/iab_ipsec_xfrm.h`, `lib/security/iab_ipsec_xfrm.cpp`):
  - `iab_ipsec_aead_cipher::aes_256_gcm` derives a 256-bit key + 32-bit salt (288 bits total) for Linux `rfc4106(gcm(aes))` NETLINK_XFRM SAs and emits `esp_proposals = aes256gcm16` for strongSwan, with deterministic zeroization of `iab_ipsec_kdf_material` and manager PSK material.

---

## 2. Operator Configuration & Usage Examples

### 2.1 CU-CP FIPS 140-3 / CNSA 2.0 YAML Configuration (`cu_cp.yml`)

```yaml
cu_cp:
  security:
    crypto_profile: cnsa_2_0            # standard | fips_140_3 | cnsa_2_0
    redact_keys_in_logs: true           # Mandatory true for fips_140_3 and cnsa_2_0
    integrity: required                 # Mandatory required for DRB UP integrity
    confidentiality: required           # Mandatory required for DRB UP confidentiality
    nea_pref_list: nea2                 # AES-CTR only (NEA0, NEA1, NEA3 prohibited)
    nia_pref_list: nia2                 # AES-CMAC only (NIA0, NIA1, NIA3 prohibited)
```

### 2.2 Split 7.2x Open Fronthaul MACsec YAML Configuration (`du_ofh.yml`)

```yaml
ru_ofh:
  cells:
    - network_interface: enp1s0f0
      mtu: 9000                         # Frame pool automatically reserves +32B MACsec overhead
      ru_mac_addr: 70:b3:d5:e1:5b:06
      du_mac_addr: 00:11:22:33:00:77
      macsec_enabled: true
      macsec_sak_hex: "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
      macsec_sci: 73594385805975553     # 64-bit Secure Channel Identifier
      macsec_replay_window: 64          # Sliding-window anti-replay size [1..1024]
```

### 2.3 CSfC UDP MTU Clamping & DTLS Hardening YAML Configuration

```yaml
cu_up:
  ngu:
    socket:
      - bind_addr: 10.53.1.11
        udp:
          dscp: 46                      # EF DSCP preserved via IP_TOS / IPV6_TCLASS
          csfc_mtu_clamp_bytes: 1280    # Stay below outer CSfC IPsec + GRE/ESP MTU

cu_cp:
  xnap:
    gateways:
      - bind_addrs: ["10.53.30.1"]
        dtls:
          mode: server
          cert_filename: /etc/ocudu/certs/node.crt
          key_filename: /etc/ocudu/certs/node.key
          ca_cert_filename: /etc/ocudu/certs/ca.crt
          crypto_profile: cnsa_2_0
          require_transport_security: true
          cipher_list: "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384"
          ecdh_curves: "P-384:P-521"
          max_verify_depth: 4
```

### 2.4 Emergency Zeroize Remote Control Command (CU-CP & DU WebSocket)

Request (must explicitly include `"confirm": true`):

```json
{
  "cmd": "emergency_zeroize",
  "confirm": true
}
```

Response:

```json
{
  "cmd": "emergency_zeroize",
  "result": {
    "status": "zeroized",
    "wiped_components": 4,
    "timestamp_utc": "2026-12-30T04:00:00Z",
    "timestamp_unix_ms": 1798603200000,
    "components": [
      "ue_security_manager",
      "security_engine",
      "ofh_macsec_protector",
      "iab_ipsec_xfrm_manager"
    ]
  }
}
```

Omitting `confirm` or sending `{"cmd": "emergency_zeroize", "confirm": false}` is rejected with an error without modifying any key material.

---

## 3. Requirements Traceability Matrix

| Requirement ID | Description | Source Files | Test Cases | Verification Status |
| :--- | :--- | :--- | :--- | :--- |
| `DEF-SEC-001` | FIPS 140-3 / CNSA 2.0 algorithm policy, ZUC/SNOW3G/NEA0 lockout, Xn retrieval enforcement, CU-CP config | `include/ocudu/security/defense_crypto_policy.h`, `lib/security/defense_crypto_policy.cpp`, `include/ocudu/security/security.h`, `lib/security/security.cpp`, `include/ocudu/cu_cp/security_manager_config.h`, `include/ocudu/cu_cp/cu_cp_configuration.h`, `lib/cu_cp/ue_security_manager/ue_security_manager_impl.{h,cpp}`, `lib/cu_cp/ue_manager/ue_manager_impl.{h,cpp}`, `lib/cu_cp/cu_cp_impl.cpp`, `apps/units/o_cu_cp/cu_cp/cu_cp_unit_config*.{h,cpp}`, `apps/units/o_cu_cp/cu_cp/cu_cp_config_translators.cpp` | `defense_crypto_policy_test` (`def_sec_001_*`), `cu_cp_unit_config_validator_test` (`defense_crypto_profile_enforces_aes_only_and_up_protection`), `cu_cp_unit_config_cli11_schema_test`, `security_test` | PASS (`8/8`, `13/13`, `18/18`, `61/61`) |
| `DEF-SEC-002` | Deterministic key zeroization, raw key log redaction, thread-safe emergency zeroize registry & remote command | `include/ocudu/security/zeroize.h`, `include/ocudu/security/emergency_zeroize.h`, `lib/security/emergency_zeroize.cpp`, `lib/security/security.cpp`, `lib/security/ciphering_engine_*.{h,cpp}`, `lib/security/integrity_engine_*.{h,cpp}`, `lib/security/security_engine_impl.{h,cpp}`, `apps/services/remote_control/emergency_zeroize_remote_command.h`, `apps/units/o_cu_cp/o_cu_cp_builder.cpp`, `apps/units/flexible_o_du/o_du_high/o_du_high_unit_factory.cpp` | `defense_crypto_policy_test` (`def_sec_002_*`), `ciphering_engine_test`, `integrity_engine_test`, `security_test` | PASS (`8/8`, `32/32`, `36/36`, `61/61`) |
| `DEF-SEC-003` | Split 7.2x Open Fronthaul L2 MACsec AES-256-GCM frame protection, anti-replay, key rotation, MTU overhead | `include/ocudu/ofh/ethernet/macsec_config.h`, `include/ocudu/ofh/ofh_sector_config.h`, `include/ocudu/ofh/ethernet/ethernet_factories.h`, `include/ocudu/ofh/transmitter/ofh_transmitter_configuration.h`, `lib/ofh/ethernet/macsec_protector.{h,cpp}`, `lib/ofh/ethernet/macsec_ethernet_transmitter.{h,cpp}`, `lib/ofh/ethernet/macsec_ethernet_receiver.{h,cpp}`, `lib/ofh/ethernet/ethernet_factories.cpp`, `lib/ofh/ofh_factories.cpp`, `lib/ofh/transmitter/ofh_transmitter_factories.cpp`, `apps/units/flexible_o_du/split_7_2/helpers/ru_ofh_config*.{h,cpp}` | `macsec_protector_test` (`def_sec_003_*`), `vlan_ethernet_frame_builder_test` | PASS (`5/5`, `3/3`) |
| `DEF-SEC-004` | CSfC transport hardening: DTLS 1.2+/CNSA policy, UDP CSfC MTU clamp & DSCP, AES-256-GCM IPsec XFRM | `include/ocudu/gateways/dtls_context_config.h`, `lib/gateways/sctp_dtls.cpp`, `include/ocudu/gateways/udp_network_gateway.h`, `lib/gateways/udp_network_gateway_impl.cpp`, `include/ocudu/security/iab_ipsec_xfrm.h`, `lib/security/iab_ipsec_xfrm.cpp`, `apps/helpers/network/{dtls,udp}_*.{h,cpp}`, `apps/helpers/f1/f1_gateway_helpers.cpp`, `apps/units/o_cu_up/o_cu_up_builder.cpp` | `defense_transport_security_test` (`def_sec_004_*`), `defense_crypto_policy_test` (`def_sec_004_iab_ipsec_xfrm_aes256_gcm_and_zeroize`), `udp_network_gateway_test`, `iab_ipsec_xfrm_test` | PASS (`2/2`, `8/8`, `10/10`, `7/7`) |


---

## Enabling & Disabling via YAML Configuration

All Workstream 1 features can be individually enabled or disabled in OCUDU YAML (see the full 38-feature reference in [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md)):

| Req ID | Config File | Enable in YAML | Disable in YAML | Default |
| :--- | :--- | :--- | :--- | :---: |
| `DEF-SEC-001` | `cu_cp.yml` | `cu_cp.security.crypto_profile: fips_140_3` or `cnsa_2_0` | `cu_cp.security.crypto_profile: standard` | `standard` |
| `DEF-SEC-002` | `cu_cp.yml` / `du.yml` | `cu_cp.security.redact_keys_in_logs: true`, `cu_cp.security.emergency_zeroize_enabled: true`, `defense.emergency_zeroize_enabled: true` | `redact_keys_in_logs: false` (`standard` only), `emergency_zeroize_enabled: false` *(destructor RAM zeroization stays active)* | `redact: true`, `cmd: false` |
| `DEF-SEC-003` | `du.yml` / `gnb.yml` | `ru_ofh.cells[].macsec_enabled: true` (+ `macsec_sak_hex`) | `ru_ofh.cells[].macsec_enabled: false` | `false` |
| `DEF-SEC-004` | `cu_cp.yml` / `cu_up.yml` / `du.yml` | `udp.csfc_mtu_clamp_bytes: 1280`, `udp.dscp: 46`, `dtls.crypto_profile: cnsa_2_0` | Omit `csfc_mtu_clamp_bytes` / `dscp`; set `dtls.crypto_profile: standard` | Off / `standard` |
