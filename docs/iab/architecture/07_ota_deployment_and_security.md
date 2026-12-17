# OTA Timing Alignment, Real-Time Determinism & TS 33.501 NDS/IP IPsec Architecture

**Requirements Covered:** `REQ-IAB-OTA-001`, `REQ-IAB-RF-001`, `REQ-IAB-SEC-001`  
**3GPP Specifications:**
- TS 38.213 §4.2 (IAB OTA Timing Alignment Cases 1, 6, 7; $T_\Delta$ & $T_{\text{offset},2}$)
- TS 38.321 §6.1.3.21, §6.1.3.25, §6.1.3.38 & Table 6.2.1-1b (1-octet eLCID `255` Timing Delta MAC CE, `242` Case-7 TA Offset MAC CE)
- TS 38.174 §6, §7 (IAB RF timing accuracy `±3 µs` spec / `±1.5 µs` target; half-duplex switching guard & RF frontend blanking)
- TS 33.501 §16 (NDS/IP IPsec ESP Tunnel Mode for F1-C SCTP & F1-U GTP-U over wireless BH)
- TS 38.463 / TS 37.483 §8.2.10 (E1AP Proc 28 `IABPSKNotification`)

---

## 1. Closed-Loop OTA Timing Alignment (`REQ-IAB-OTA-001`)

To maintain OTA SFN0/slot boundary alignment across parent DU and child IAB-DU on Band n78 TDD within `±1.5 µs` (tighter than the TS 38.174 `±3 µs` limit), Phase 9 closes the end-to-end 3GPP timing loop across OCUDU Parent DU, Duranta IAB-MT, and colocated OCUDU IAB-DU:

```text
Parent OCUDU DU (ta_management_system)
  │ Measures UL n_ta_diff (in T_c); subtracts integer TA_CMD step;
  │ Computes T_delta (Case 1 bias = -N_TA,offset/2 = -12800 Tc; Case 6/7 bias = 0)
  │ Emits TA_CMD (LCID 61) + Timing Delta MAC CE (eLCID 255) [+ Case-7 TA Offset eLCID 242]
  ▼
Duranta IAB-MT (nr_ue_procedures.c -> rrc_UE.c)
  │ Tracks cumulative (N_TA + N_TA,offset) -> T_TA_ns
  │ Converts t_delta -> T_delta_ns = round((N_delta + t_delta * G_step) * T_c * 1e9)
  │   FR1: N_delta = -17664, G_step = 32   |   FR2: N_delta = -70528, G_step = 64
  │ Computes Delta_T_DU_TX = floor(T_TA_ns / 2) + T_delta_ns (+ T_offset_2 in Case 7)
  │ Emits 24B IAB_IPC_MSG_TIMING_SYNC over Control UDS (preserves 24B ABI)
  ▼
Colocated OCUDU IAB-DU (du_iab_manager -> iab_ru_timing_sync_adapter -> lower_phy_baseband_processor)
  │ Converts Delta_T_DU_TX to sample offset, slew-rate limited (+/-32 samples/update)
  │ Single actuation point: atomic sfn0_fine_offset_samples in apply_timestamp_sfn0_ref()
  │   (shared by dl_process() & ul_process(), wrap-safe hyper-frame modular arithmetic,
  │    monotonic forward slot guard in downlink_processor_baseband_impl)
```

### 1.1 Case-7 TA Offset MAC CE (TS 38.321 §6.1.3.38)
- **DL-SCH 1-octet eLCID:** `242` (`0xF2`, logical index `306`).
- **Payload (2 octets fixed, 11-bit MSB-first):** `out[0] = (t_offset_2 >> 3) & 0xFF`, `out[1] = (t_offset_2 & 0x07) << 5` (`t_offset_2 ∈ [0..1199]`).
- **Golden vectors:** Verified across Python (`scripts/verify_mac_vectors.py`), OCUDU (`iab_mac_elcid_ce_test`), and Duranta (`test_nr_mac_iab_ce`) via `docs/iab/test_vectors/mac_elcid_ces.json`.

---

## 2. Real-Time Determinism, Zero-Alloc Hot Paths & RF Readiness (`REQ-IAB-RF-001`)

1. **Zero-Alloc & Lock-Free Hot Paths:**
   - `du_iab_ipc_client::push_du_to_mt()`: Bounded lock-free MPSC reservation + `seq_cst` unlock-and-recheck `write_idx` advance loop (eliminates `tx_ring_mutex_`).
   - `du_bap_tun_bridge::on_new_sdu()`: Stack-allocated `std::array<uint8_t, 4096>` linearization (eliminates per-packet `std::vector` heap allocation).
   - OCUDU `bap_entity` & Duranta `nr_bap_entity`: Double-buffered fixed-capacity snapshot tables (`active_idx` + per-slot reader epoch counters) + atomic stats/link-state/FC-credit arrays — zero mutex locks and zero heap allocations in RX/TX/transit/FC hot paths (`p99 < 200 µs`, verified by `bap_rt_determinism_test` and ASan `test_nr_bap_rt` via `<sanitizer/allocator_interface.h>`).
2. **Graceful RT Thread Pinning & `SCHED_FIFO`:**
   - Configurable via `ipc_rt_priority` / `ipc_cpu_affinity` (OCUDU) and `--iab-rt-prio` / `--iab-cpu-core` (Duranta).
   - Degrades gracefully on `EPERM` (logs a single warning and continues under `SCHED_OTHER`), allowing all containers to run without `CAP_SYS_NICE`.
3. **Telemetry & Half-Duplex RF Blanking:**
   - `lower_phy_baseband_processor` exports atomic `late_tx_deadlines`, `tx_slot_count`, `ul_late_packets`.
   - `rf_frontend_blanking_controller` (`null_rf_frontend_blanking` for ZMQ, `uhd_gpio_rf_frontend_blanking` for UHD USRP ATR/GPIO) and Duranta `nr_ue_rf_blanking.h` track TX/RX/guard-blank symbol transitions.
   - `radio_configuration::clock_sources::source` adds `PTP` alongside `GPSDO` / `EXTERNAL` / `INTERNAL` with `wait_sensor_locked("ref_locked", true, ...)`.

---

## 3. TS 33.501 §16 NDS/IP IPsec Security (`REQ-IAB-SEC-001`)

```text
[CU-CP (10.53.1.10)] ──E1AP Proc 28 (IABPSKNotification)──► [CU-UP (10.53.2.11)]
       │                                                           │
  NETLINK_XFRM ESP Tunnel (SCTP)                        NETLINK_XFRM ESP Tunnel (UDP/2152)
       └───────────────► [Donor-DU ocudubap0 10.53.3.1] ◄──────────┘
                                    │ (IP proto 50 ESP over BAP/BH-RLC)
                                    ▼
                         [IAB-Node-1 shared netns]
                           ├─ Duranta IAB-MT (oaibap0 = 10.53.3.x): installs xfrm SAs/SPDs before MT_READY
                           └─ OCUDU IAB-DU (bound to 10.53.3.x): F1-C & F1-U transparently ESP-encrypted
```

1. **Pinned AEAD Cipher Suite & Key Derivation:**
   - Algorithm: `rfc4106(gcm(aes))`, `alg_key_len = 160` bits (`16B` AES-128 key + `4B` salt), `alg_icv_len = 128` bits.
   - KDF: `key_mat = SHA256(psk_raw_32B || src_ipv4_be_4B || dst_ipv4_be_4B || ascii_tag)[0..19]`, where `ascii_tag` is `"IAB-F1C-GCM"` (F1-C) or `"IAB-F1U-GCM"` (F1-U).
   - Subnet-Safe SPI: `spi = ipsec_spi_base + (id16 << 2) + dir_role`, where `id16 = ntohl(iab_du_ipv4_be) & 0xFFFF`, `ipsec_spi_base = 0x10000`, `dir_role ∈ {0..3}`.
2. **Non-Deadlocking Provisioning Order:**
   - Inside `iab_integration_routine` / `iab_stage1_config_routine` / `iab_miab_migration_routine`, immediately after F1AP Proc 34 returns `assigned_f1c_ips` / `assigned_f1u_ips` and **before** `RRCReconfiguration`, CU-CP installs its F1-C `xfrm` SA/SPD and sends E1AP Proc 28 (`IABPSKNotification`) to CU-UP (which rejects `127.0.0.0/8` loopback addresses and selects `ipsec_f1u_bind_addr`).
   - Duranta IAB-MT installs matching F1-C (`proto = 132`) & F1-U (`proto = 17`, port `2152`) `xfrm` SAs/SPDs immediately after configuring `oaibap0` and `/32` routes, **before** emitting `MT_READY` (`nr_bap_ipc_publish_mt_ready()`).
3. **Toggleable Mode:** `ipsec_enabled` defaults to `false` in legacy/ZMQ debug configs (Phases 3–7 parity) and `true` in Phase 9 security/OTA profiles (`cu_cp_iab_sec.yml`, `cu_cp_ota_iab.yml`, `ue_iab_mt_sec_zmq.conf`, `ue_ota_iab_mt.conf`). Optional `"strongswan"` backend emits `/run/iab-ipsec/swanctl_iab.conf` for commercial/OTA hosts running `strongswan-swanctl`.
