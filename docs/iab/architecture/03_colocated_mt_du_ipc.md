# Colocated IAB-MT <-> IAB-DU Shared-Memory & Control UDS IPC Architecture

**Requirements Covered:** `REQ-IAB-NODE-001`, `REQ-IAB-F1BH-001`  
**3GPP Specifications:** TS 38.401 (§6.11, §8.12), TS 38.340 (§5.2, §5.4), TS 38.470 (§4, §5)  
**Wire ABI Headers (Pinned Byte-Identical):**
- OCUDU (`odu`): `src/ocudu/include/ocudu/iab/iab_mt_du_ipc.h`
- Duranta (`nr-uesoftmodem`): `src/openairinterface5g/openair2/LAYER2/nr_bap/nr_bap_ipc.h`

---

## 1. Overview & Cross-Repository ABI Boundary

Inside an integrated IAB-Node, the **IAB-MT** (Duranta `nr-uesoftmodem --iab-mt`, C11) and the colocated **IAB-DU** (OCUDU `odu` with `du_role: iab_du` / `miab_du`, C++20) run as separate OS processes in separate containers (`iab-mt-1` and `iab-du-1`) sharing a Linux network namespace (`network_mode: "service:iab-mt-1"`), POSIX IPC namespace (`ipc: "service:iab-mt-1"`), and Unix domain socket volume (`iab1-ipc:/run/iab-ipc`).

Because `src/ocudu` and `src/openairinterface5g` build inside isolated Docker containers (`ocudu-dev` vs `duranta-ue-dev`) that mount only their own source repository, neither CMake tree can `#include` headers from the other repository. Instead:
1. Both headers define an identical C11 (`_Alignas` / `_Atomic`) and C++20 (`alignas` / `std::atomic`) wire ABI.
2. Both repositories enforce identical compile-time `static_assert` / `_Static_assert` checks on struct sizes, field offsets, cache-line alignment, power-of-2 ring capacity, and lock-free atomic guarantees (`std::atomic<uint64_t>::is_always_lock_free` and `std::atomic<uint32_t>::is_always_lock_free`).
3. Both repositories verify runtime ABI parity in `du_iab_ipc_test` and `test_nr_bap_ipc`.

```mermaid
flowchart LR
    subgraph IAB_MT["iab-mt-1 (Duranta nr-uesoftmodem --iab-mt)"]
        MT_RRC["NR UE RRC\n(SIB1 filter + BAP/BH-RLC/oaibap0)"]
        MT_BAP["nr_bap_entity\n(MT-BAP)"]
        MT_IPC["nr_bap_ipc_server\n(UDS Server + SHM Owner)"]
    end

    subgraph SHARED["Shared Linux Netns + POSIX IPC (/dev/shm) + /run/iab-ipc"]
        UDS["AF_UNIX SOCK_SEQPACKET\n/run/iab-ipc/iab_ctrl.sock\n(+ SCM_RIGHTS eventfds)"]
        SHM["POSIX SHM /iab_bap_<pid>_<seq>\nmt_to_du + du_to_mt SPSC rings"]
        TUN["oaibap0 (10.53.3.x/24)\n/32 host routes -> CU-CP / CU-UP"]
    end

    subgraph IAB_DU["iab-du-1 (OCUDU odu, du_role: iab_du)"]
        DU_IPC["du_iab_ipc_client\n(UDS Client + SHM Attach)"]
        DU_BAP["du_iab_manager + bap_entity\n(DU-BAP)"]
        DU_F1["F1-C (SCTP) / F1-U (GTP-U)\ndynamic bind on oaibap0 IP"]
    end

    MT_RRC -->|"RRCReconfiguration ready"| MT_IPC
    MT_IPC <-->|"Control + SCM_RIGHTS"| UDS
    UDS <-->|"MT_READY / DU_READY"| DU_IPC
    MT_BAP <-->|"Sub-100us SPSC PDU rings"| SHM
    SHM <-->|"Zero-malloc transit"| DU_BAP
    DU_F1 -->|"Bound to oaibap0 IP"| TUN
    TUN -->|"F1-C/F1-U packets"| MT_BAP
```

---

## 2. Exact Wire Structures & Compile-Time ABI Invariants

All multi-byte integers on the local SHM/UDS IPC bus use host-endianness (`uint16_t`/`uint32_t`/`uint64_t`) except explicitly suffixed `_be` IPv4 fields (`f1c_ipv4_be`, `f1u_ipv4_be`, network byte order) and `ipv6_addr[16]`.

### 2.1 Constants & Enumerations

| Symbol | Value | Purpose |
| :--- | :--- | :--- |
| `IAB_IPC_MAGIC` | `0x49414235u` (`"IAB5"`) | Header and SHM region magic cookie |
| `IAB_IPC_VERSION` | `1u` | Protocol & SHM layout version |
| `IAB_IPC_SHM_RING_CAP` | `1024u` | Power-of-2 slots per unidirectional SPSC ring |
| `IAB_IPC_SHM_SLOT_BYTES` | `2112u` | `64B` cache-line metadata + `2048B` max PDU (`33 * 64B`) |
| `IAB_IPC_MAX_PDU_BYTES` | `2048u` | Maximum BAP PDU payload per slot |
| `IAB_IPC_MAX_HSNA_SLOTS` | `160u` | Maximum TDD H/S/NA pattern slots |
| `IAB_IPC_DEFAULT_UDS_PATH` | `"/run/iab-ipc/iab_ctrl.sock"` | Default Control UDS path (`< 108B` `sun_path`) |

**Control Message Types (`enum iab_ipc_msg_type`):**
- `1` (`IAB_IPC_MSG_MT_READY`): MT -> DU; carries assigned BAP/route/IPv4/IPv6/SHM-name plus `SCM_RIGHTS` `[mt_to_du_efd, du_to_mt_efd]`.
- `2` (`IAB_IPC_MSG_DU_READY`): DU -> MT; acknowledges SHM attach with `gnb_du_id`, `du_bap_address`, `status`.
- `3` (`IAB_IPC_MSG_TIMING_SYNC`): MT -> DU; `T_delta` / TA / SFN / slot / clock offset ppm.
- `4` (`IAB_IPC_MSG_TDD_HSNA_CFG`): MT -> DU; H/S/NA (`0=H, 1=S, 2=NA`) slot configuration.
- `5` (`IAB_IPC_MSG_PRE_BSR_TRIGGER`): DU -> MT; Pre-emptive BSR trigger (`lcg_id`, `delay_budget_ms`, `pending_bytes`).
- `6` (`IAB_IPC_MSG_BH_RLF_EVENT`): MT -> DU; parent BH link RLF state (`0=NORMAL, 1=DETECTED, 2=RECOVERING`).
- `7` (`IAB_IPC_MSG_MT_UPDATE`): MT -> DU; updated `iab_ipc_mt_ready_t` after `MT_READY` was already sent.

**SHM Slot Flags (`enum iab_shm_slot_flags`):**
- `IAB_SHM_FLAG_NONE` (`0u`)
- `IAB_SHM_FLAG_CTRL_PDU` (`1u << 0`): BAP Control PDU transit
- `IAB_SHM_FLAG_PRE_ROUTED` (`1u << 1`): `egress_ch` and `next_hop_bap` already resolved by DU-BAP

### 2.2 Control UDS Message Layouts

```c
typedef struct iab_ipc_hdr {
  uint32_t magic;       /* IAB_IPC_MAGIC (0x49414235) */
  uint16_t version;     /* IAB_IPC_VERSION (1) */
  uint16_t msg_type;    /* enum iab_ipc_msg_type */
  uint32_t seq;         /* monotonic per-sender sequence */
  uint32_t payload_len; /* bytes following header */
} iab_ipc_hdr_t;        /* 16 bytes */

typedef struct iab_ipc_mt_ready {
  uint16_t bap_address;           /* [0..1]   10-bit assigned BAP address [1..1023] */
  uint16_t donor_bap_address;     /* [2..3]   10-bit Donor-DU BAP address */
  uint16_t parent_bap_address;    /* [4..5]   10-bit serving parent DU BAP address */
  uint16_t default_ul_path_id;    /* [6..7]   10-bit default UL path ID */
  uint16_t default_ul_bh_rlc_ch;  /* [8..9]   16-bit default UL BH-RLC channel ID */
  uint8_t  has_ipv4;              /* [10]     1 if f1c_ipv4_be valid */
  uint8_t  has_ipv6;              /* [11]     1 if ipv6_addr valid */
  uint32_t f1c_ipv4_be;           /* [12..15] network byte order */
  uint32_t f1u_ipv4_be;           /* [16..19] network byte order */
  uint8_t  ipv6_addr[16];         /* [20..35] IPv6 TNL address */
  char     ifname[16];            /* [36..51] NUL-terminated, e.g. "oaibap0" */
  char     shm_name[64];          /* [52..115] NUL-terminated, e.g. "/iab_bap_1234_1" */
  uint8_t  flags;                 /* [116]    bit0: has_eventfds */
  uint8_t  reserved[3];           /* [117..119] */
} iab_ipc_mt_ready_t;             /* 120 bytes */

typedef struct iab_ipc_du_ready {
  uint64_t gnb_du_id;
  uint16_t du_bap_address;
  uint16_t status; /* 0 = OK */
  uint32_t reserved;
} iab_ipc_du_ready_t; /* 16 bytes */

typedef struct iab_ipc_timing_sync {
  int64_t  t_delta_ns; /* Case 6/7 signed TA delta */
  uint64_t ta_ns;
  uint16_t sfn;
  uint16_t slot;
  int32_t  clock_offset_ppm_q8;
} iab_ipc_timing_sync_t; /* 24 bytes */

typedef struct iab_ipc_tdd_hsna_cfg {
  uint16_t period_slots;
  uint16_t num_entries;
  uint8_t  dl_type[IAB_IPC_MAX_HSNA_SLOTS];   /* 0=H, 1=S, 2=NA */
  uint8_t  ul_type[IAB_IPC_MAX_HSNA_SLOTS];   /* 0=H, 1=S, 2=NA */
  uint8_t  flex_type[IAB_IPC_MAX_HSNA_SLOTS]; /* 0=H, 1=S, 2=NA */
} iab_ipc_tdd_hsna_cfg_t; /* 484 bytes */

typedef struct iab_ipc_pre_bsr_trigger {
  uint8_t  lcg_id;
  uint8_t  delay_budget_ms;
  uint16_t reserved;
  uint32_t pending_bytes;
} iab_ipc_pre_bsr_trigger_t; /* 8 bytes */

typedef struct iab_ipc_bh_rlf_event {
  uint16_t parent_bap_address;
  uint8_t  state; /* enum iab_ipc_bh_rlf_state */
  uint8_t  reserved;
  uint32_t cause;
} iab_ipc_bh_rlf_event_t; /* 8 bytes */
```

### 2.3 POSIX Shared Memory Layout

```c
typedef struct iab_shm_slot {
  uint16_t prior_hop_bap;
  uint16_t next_hop_bap;
  uint16_t ingress_ch;
  uint16_t egress_ch;
  uint16_t pdu_len;
  uint16_t flags;                         /* enum iab_shm_slot_flags */
  uint32_t reserved0;
  uint8_t  hdr_pad[48];                   /* pads metadata to exact 64B cache line */
  uint8_t  data[IAB_IPC_MAX_PDU_BYTES]; /* 2048 bytes (offset 64) */
} iab_shm_slot_t;                         /* 2112 bytes */

typedef struct iab_shm_spsc_ring {
  IAB_IPC_ALIGNAS(64) IAB_IPC_ATOMIC(uint64_t) write_idx;    /* offset 0,   producer-owned */
  IAB_IPC_ALIGNAS(64) IAB_IPC_ATOMIC(uint64_t) read_idx;     /* offset 64,  consumer-owned */
  IAB_IPC_ALIGNAS(64) IAB_IPC_ATOMIC(uint64_t) dropped_full; /* offset 128, overflow counter */
  IAB_IPC_ALIGNAS(64) iab_shm_slot_t slots[IAB_IPC_SHM_RING_CAP]; /* offset 192 */
} iab_shm_spsc_ring_t;

typedef struct iab_shm_region {
  IAB_IPC_ALIGNAS(64) IAB_IPC_ATOMIC(uint32_t) magic; /* written last with release barrier */
  uint32_t version;
  uint32_t ring_capacity;            /* IAB_IPC_SHM_RING_CAP (1024) */
  uint32_t slot_stride;              /* sizeof(iab_shm_slot_t) (2112) */
  uint64_t reserved[6];
  iab_shm_spsc_ring_t mt_to_du;      /* offset 64: MT producer -> DU consumer */
  iab_shm_spsc_ring_t du_to_mt;      /* DU producer -> MT consumer */
} iab_shm_region_t;
```

**Static Assertions Enforced in Both Repositories:**
- `sizeof(iab_ipc_hdr_t) == 16`, `sizeof(iab_ipc_mt_ready_t) == 120`, `sizeof(iab_ipc_du_ready_t) == 16`
- `sizeof(iab_ipc_timing_sync_t) == 24`, `sizeof(iab_ipc_tdd_hsna_cfg_t) == 484`
- `sizeof(iab_ipc_pre_bsr_trigger_t) == 8`, `sizeof(iab_ipc_bh_rlf_event_t) == 8`
- `sizeof(iab_shm_slot_t) == 2112`, `offsetof(iab_shm_slot_t, data) == 64`
- `offsetof(iab_ipc_mt_ready_t, f1c_ipv4_be) == 12`, `offsetof(iab_ipc_mt_ready_t, shm_name) == 52`
- `offsetof(iab_shm_spsc_ring_t, read_idx) == 64`, `offsetof(iab_shm_spsc_ring_t, dropped_full) == 128`, `offsetof(iab_shm_spsc_ring_t, slots) == 192`
- `offsetof(iab_shm_region_t, mt_to_du) == 64`

---

## 3. Control UDS Handshake & `SCM_RIGHTS` `eventfd` State Machine

```mermaid
stateDiagram-v2
    [*] --> MT_Listening : MT creates SOCK_SEQPACKET + SHM + eventfds
    MT_Listening --> Wait_RRC : DU connects() to UDS (50ms backoff)
    Wait_RRC --> MT_Ready_Sent : MT completes RRCReconfiguration & oaibap0\nsends MT_READY + SCM_RIGHTS[mt_to_du_efd, du_to_mt_efd]
    MT_Ready_Sent --> Active_IPC : DU validates magic/version, mmap()s SHM,\nsends DU_READY(gnb_du_id, bap_addr, 0)
    Active_IPC --> Active_IPC : MT_UPDATE / BH_RLF_EVENT / TIMING_SYNC /\nTDD_HSNA_CFG / PRE_BSR_TRIGGER
    Active_IPC --> Detached : UDS EOF/error or stop()\n(shm_attached_=false, drain pushers, munmap)
    Detached --> [*] : MT unlinks UDS + shm_unlink()
```

### Lifecycle Details
1. **MT Server (`nr_bap_ipc_start`):**
   - Recursively ensures parent dir (`/run/iab-ipc`), unlinks any stale socket, binds and listens on `AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC` with permissions `0666`.
   - Creates a **PID/sequence-unique** POSIX SHM segment `shm_open("/iab_bap_<pid>_<seq>", O_CREAT | O_EXCL | O_RDWR, 0660)`, `ftruncate`s to `sizeof(iab_shm_region_t)`, zeroes memory, initializes ring atomics, and publishes `magic = IAB_IPC_MAGIC` with `memory_order_release`.
   - Creates two non-blocking `eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC)` descriptors: `mt_to_du_efd` and `du_to_mt_efd`.
2. **DU Client Pre-Bind (`du.cpp` -> `du_iab_ipc_client::connect_and_wait_mt_ready`):**
   - When `iab.du_role` is `"iab_du"` or `"miab_du"`, `odu` connects **before** `create_f1c_client_gateway()`, `create_f1u_gtpu_gateway()`, and `create_flexible_o_du_unit()`.
   - Polls `is_app_running` every 100 ms up to `iab.ipc_wait_timeout_ms` (default 120000 ms) so `SIGINT`/`SIGTERM` aborts cleanly without deadlock.
3. **`MT_READY` + `SCM_RIGHTS` Transfer:**
   - Once Duranta IAB-MT receives `RRCReconfiguration` (`bap-Config-r16` + `iab-IP-AddressConfigurationList-r16`) and brings up `oaibap0`, `nr_bap_ipc_publish_mt_ready()` transmits `IAB_IPC_MSG_MT_READY` carrying ancillary `SOL_SOCKET` / `SCM_RIGHTS` FDs `[mt_to_du_efd, du_to_mt_efd]`.
   - `odu` validates `bap_address` (`1..1023`), `ifname`, `shm_name` (`/...`), attaches `shm_open(O_RDWR)` + `mmap(MAP_SHARED)`, verifies `magic` (`memory_order_acquire`), `version`, `ring_capacity`, and `slot_stride`, injects the dynamic `oaibap0` IPv4 into `f1ap.bind_addresses`, `f1u_socket_cfg.bind_addr`, and `du_high_cfg.iab`, and sends `IAB_IPC_MSG_DU_READY`.
   - `du_setup_procedure::start_f1_setup_request()` populates `req.bap_address` and `req.tnl_addr_info_to_add` (both `ipsec_tnl_address` and `gtp_tnl_addresses`) for `iab_du`/`miab_du` so CU-CP `bind_child_iab_du()` binds the child DU dynamically.
4. **Teardown & Disconnect Safety:**
   - On UDS EOF/error, `du_iab_ipc_client` clears `shm_attached_` (`memory_order_release`) and exits `rx_loop()` without touching unmapped SHM.
   - `detach_and_close_fds()` spins until `active_pushers_` drains to `0` before calling `munmap()` and closing FDs.
   - `nr_bap_ipc_stop()` signals `ctrl_stop_efd`/`rx_stop_efd`, joins both threads, `munmap`s, calls `shm_unlink(shm_name)`, and unlinks the UDS path.

---

## 4. Lock-Free SPSC Memory Ordering & Zero-Lost-Wakeup Protocol

Each direction (`mt_to_du` and `du_to_mt`) is a dedicated cache-line-isolated Single-Producer Single-Consumer ring (`1024` slots × `2112` bytes ≈ `2.16 MB` per ring, `~4.3 MB` total SHM).

### Producer Ordering (`push_du_to_mt` / `nr_bap_ipc_push_mt_to_du`)
1. Load `write_idx` (`memory_order_relaxed`, producer-owned) and `read_idx` (`memory_order_acquire`, pairs with consumer's release store).
2. If `(w - r) >= IAB_IPC_SHM_RING_CAP`, atomically increment `dropped_full` (`memory_order_relaxed`) and return immediately (`false` / `-ENOSPC`, zero blocking, zero heap allocation).
3. Copy slot metadata (`prior_hop_bap`, `next_hop_bap`, `ingress_ch`, `egress_ch`, `pdu_len`, `flags`) and `pdu_len` payload bytes into `slots[w & (IAB_IPC_SHM_RING_CAP - 1u)]`.
4. Execute `write_idx.store(w + 1, memory_order_release)` so slot contents are globally visible before `write_idx` advances.
5. Unconditionally write `uint64_t one = 1` to the peer `eventfd` (`EFD_NONBLOCK`), guaranteeing **zero lost wakeups** with no edge-flag races.

### Consumer Ordering (`rx_loop` / `ipc_rx_thread_main`)
1. Drain the `eventfd` (`read()` until `EAGAIN`) **or** drain all pending slots first:
   - Load `r = read_idx` (`memory_order_relaxed`) and `w = write_idx` (`memory_order_acquire`).
   - While `r != w`, copy slot metadata and `pdu_len` bytes to stack buffer, store `read_idx = r + 1` (`memory_order_release`), and dispatch callback.
2. Drain `eventfd`, then **re-check** `read_idx` vs `write_idx` (`memory_order_acquire`) before calling `poll()`. If a producer pushed between the last ring read and `eventfd` drain, the consumer loops immediately rather than sleeping in `poll()`.

---

## 5. BAP Sublayer Transit Hooks

1. **Downlink Transit (`MT -> DU`):**
   - In `nr_bap_entity_handle_rx_pdu()` (Duranta), when `act.kind == NR_BAP_ROUTE_FORWARD`, **before** `nr_bap_transit_map_lookup()` and **before** Rel-17 header rewriting, if `tx_du_transit_cb != NULL` and (`is_child_peer_locked(ent, act.next_hop)` or `act.next_hop != ent->cfg.default_ul_next_hop`), `nr_bap_entity` unlocks `ent->lock` and invokes `tx_du_transit_cb` -> `nr_bap_ipc_push_mt_to_du()`.
   - `du_iab_ipc_client::rx_loop()` pops the slot and dispatches onto `du_mng_exec` -> `bap_entity::handle_rx_pdu(prior_hop, ingress_ch, pkt)` on OCUDU `du_iab_manager`, which resolves child egress BH-RLC mapping and transmits to the child peer (or delivers locally if destined for `IAB-DU-1`).
2. **Uplink Transit (`DU -> MT`):**
   - In `du_ue_manager::du_bap_notifiers::bap_tx_dispatcher::on_new_pdu()`, `ue_mng.resolve_bh_tx_target(next_hop, egress_ch)` is checked first for child BH peers. If no child peer owns `next_hop`, `forward_ul_ipc_transit()` pushes `{local_bap, next_hop, 0, egress_ch, IAB_SHM_FLAG_PRE_ROUTED, pdu}` into `du_to_mt`.
   - `nr_bap_ipc` `rx_thread` pops the slot: if `IAB_SHM_FLAG_PRE_ROUTED` is set, it sends via `nr_bap_entity_send_transit_pdu()` (applying flow-control checks -> `nr_rlc_bh_data_req()`); otherwise it passes the PDU to `nr_bap_entity_handle_rx_pdu()`.
3. **BH RLF Propagation (`MT -> DU`):**
   - On parent BH RLF detection/recovery, `rrc_UE.c` emits `IAB_IPC_MSG_BH_RLF_EVENT` over Control UDS; `du_iab_manager` dispatches `bap_entity::trigger_bh_rlf(parent)` or `trigger_bh_rlf_recovery(parent)` on `du_mng_exec`.

---

## 6. Netns, `/dev/shm`, & IP Routing Deployment (`docker-compose.iab-1hop.yml`)

| Container | Role | Netns / IP | Shared IPC / Volumes |
| :--- | :--- | :--- | :--- |
| `open5gs` | 5GC + UPF (`ogstun` `10.45.0.1/16`) | `ran_net` (`10.53.1.2`) | `open5gs-mongo` |
| `ocudu-cu-cp` | Donor CU-CP (`N2`, `E1`, `F1-C`) | `ran_net` (`10.53.1.10`) | `ocudu-build`, route `10.53.3.0/24 via 10.53.1.12` |
| `ocudu-cu-up` | Donor CU-UP (`E1`, `N3`, `F1-U`) | `ran_net` (`10.53.1.11`), `f1u_net` (`10.53.2.11`) | `ocudu-build`, route `10.53.3.0/24 via 10.53.2.12` |
| `ocudu-du` | Donor-DU (`ocudubap0` `10.53.3.1/24`) | `ran_net` (`10.53.1.12`), `f1u_net` (`10.53.2.12`) | `ocudu-build`, `ip_forward=1`, `rp_filter=0` |
| `zmq-rf-broker` | 4-node ZMQ RF matrix (`5555`) | `ran_net` (`10.53.1.15`) | `broker-build` |
| `iab-mt-1` | Duranta IAB-MT (`oaibap0` `10.53.3.x/24`) | `ran_net` (`10.53.1.20`), `ipc: shareable` | `duranta-build`, `iab1-ipc:/run/iab-ipc` |
| `iab-du-1` | OCUDU IAB-DU (`PCI=2`, `du_role: iab_du`) | `network_mode: "service:iab-mt-1"`, `ipc: "service:iab-mt-1"` | `ocudu-build`, `iab1-ipc:/run/iab-ipc` |
| `access-ue-1` | Standard Duranta UE (`oaitun_ue1` `10.45.0.x`) | `ran_net` (`10.53.1.21`) | `duranta-build` |

Inside the shared `iab-mt-1` / `iab-du-1` netns:
- `rp_filter=0` is set on `all`, `default`, `eth0`, and `oaibap0`.
- Only `/32` host routes (`10.53.1.10/32 via 10.53.3.1 dev oaibap0` and `10.53.2.11/32 via 10.53.3.1 dev oaibap0`) are installed over `oaibap0`, keeping ZMQ RF broker traffic (`10.53.1.15`) on `eth0`.
- `iab-du-1` binds ZMQ TX on `tcp://10.53.1.20:4558` (disjoint from `iab-mt-1`'s `4557`) and listens for ZMQ RX from `tcp://10.53.1.15:4658`.
