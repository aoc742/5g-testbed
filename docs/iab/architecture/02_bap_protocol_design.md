# 3GPP TS 38.340 Core BAP Sublayer Protocol & Architecture Design

**Requirements Covered:** `REQ-IAB-BAP-001` through `REQ-IAB-BAP-006`  
**3GPP Specifications:** TS 38.340 v17.x / Rel-18 (BAP), TS 38.331 v18.8.0 (`BAP-Config-r16`, `BH-RLC-ChannelConfig-r16`), TS 38.473 (F1AP BAP/BH mappings)  
**Implementations:** `src/ocudu/lib/bap/` (`ocudu_bap`) & `src/openairinterface5g/openair2/LAYER2/nr_bap/` (`nr_bap_core` + `nr_bap`)

---

## 1. Overview & Cross-Stack Alignment

The Backhaul Adaptation Protocol (BAP) sublayer sits immediately above Backhaul RLC (BH-RLC) channels on every F1/IP backhaul hop between a **Donor-DU** (`donor_du`), intermediate **IAB-Node** (`iab_mt` + `iab_du`), and the Donor-CU. Both OCUDU (`ocudu::bap`) and Duranta (`nr_bap`) implement bit-exact, zero-heap-allocation-on-hot-path engines over a shared set of canonical golden vectors (`docs/iab/test_vectors/bap_pdus.json`, validated by `scripts/verify_bap_vectors.py`).

```mermaid
flowchart TB
    subgraph IAB_Node["IAB-Node (Colocated Duranta IAB-MT + OCUDU IAB-DU)"]
        TUN["oaibap0 Multi-IP TUN (RTM_NEWADDR)\nF1-C / F1-U / OAM IPv4 & IPv6"]
        MT_BAP["Duranta nr_bap_core (IAB-MT)\nIngress/Egress Classification & Routing"]
        DU_BAP["OCUDU ocudu::bap (IAB-DU)\nTransit Forwarding & Child BH-RLC"]
        MT_RLC["Duranta NR-RLC BH Channels"]
        DU_RLC["OCUDU NR-RLC BH Channels"]

        TUN <-->|"IPv4/IPv6 SDUs"| MT_BAP
        MT_BAP <-->|"BH-RLC PDUs"| MT_RLC
        DU_BAP <-->|"BH-RLC PDUs"| DU_RLC
    end
```

---

## 2. TS 38.340 §6.2 Wire Formats

All multi-byte fields use **network byte order (big-endian, MSB first)**.

### 2.1 BAP Data PDU (`REQ-IAB-BAP-001`, TS 38.340 §6.2.2)

Exact **3-octet (24-bit)** header followed by SDU (`0..N` bytes):

| Octet | Bit 7 | Bit 6 | Bit 5 | Bit 4 | Bit 3 | Bit 2 | Bit 1 | Bit 0 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | `D/C = 1` | `R (0)` | `R (0)` | `R (0)` | `DESTINATION[9]` | `DESTINATION[8]` | `DESTINATION[7]` | `DESTINATION[6]` |
| **2** | `DESTINATION[5]` | `DESTINATION[4]` | `DESTINATION[3]` | `DESTINATION[2]` | `DESTINATION[1]` | `DESTINATION[0]` | `PATH[9]` | `PATH[8]` |
| **3** | `PATH[7]` | `PATH[6]` | `PATH[5]` | `PATH[4]` | `PATH[3]` | `PATH[2]` | `PATH[1]` | `PATH[0]` |
| **4..** | Data (SDU payload) | | | | | | | |

- **TX Encode:**
  - `b[0] = 0x80u | ((dest >> 6) & 0x0Fu)`
  - `b[1] = ((dest & 0x3Fu) << 2) | ((path >> 8) & 0x03u)`
  - `b[2] = path & 0xFFu`
  - Bounds: `dest <= 1023`, `path <= 1023`.
- **RX Decode:**
  - `dc = (b[0] >> 7) & 0x01u` (must be `1`; `len < 3` -> `truncated_header`).
  - Reserved `R` bits (`(b[0] >> 4) & 0x07u`) **MUST be ignored** on RX per TS 38.340 §6.2.2.
  - `dest = ((uint16_t)(b[0] & 0x0Fu) << 6) | ((b[1] >> 2) & 0x3Fu)`
  - `path = ((uint16_t)(b[1] & 0x03u) << 8) | b[2]`

### 2.2 BAP Control PDUs (`REQ-IAB-BAP-002`, TS 38.340 §6.2.1, §6.2.3–§6.2.7)

Common **Octet 1**: `[Bit 7: D/C = 0 | Bits 6..3: PDU Type (4b) | Bits 2..0: R (000)]`. Reserved `R` bits are set to `0` on TX and ignored on RX.

| `PDU Type` | Name | Clause | Total Wire Size | Body Layout (MSB-first, BE) |
| :---: | :--- | :---: | :---: | :--- |
| `0000` (`0`) | Flow control feedback per BH RLC channel | §6.2.3 | `1 + 5 * N` (`N >= 1`) | Repeated 5B: `BH RLC CH ID (16b)` + `Available Buffer Size (24b, KB)` |
| `0001` (`1`) | Flow control feedback per BAP routing ID | §6.2.4 | `1 + 6 * N` (`N >= 1`) | Repeated 6B: `[R(4b=0) \| BAP Addr(10b) \| Path ID(10b)]` (3B) + `Available Buffer Size (24b, KB)` |
| `0010` (`2`) | Flow control polling | §6.2.5 | `1` (`0x10`) | None |
| `0011` (`3`) | BH RLF indication | §6.2.6 | `1` (`0x18`) | None |
| `0100` (`4`) | BH RLF recovery indication (Rel-17) | §6.2.7 | `1` (`0x20`) | None |
| `0101`–`1111` | Reserved | §6.2.1 | `>= 1` | Ignored non-fatally on RX (`reserved_pdu_type`); rejected on TX |

- **§6.2.4 6-byte Routing-ID FC Entry:**
  - `e[0] = (bap_addr >> 6) & 0x0Fu` (`R` bits `7..4` ignored on RX)
  - `e[1] = ((bap_addr & 0x3Fu) << 2) | ((path_id >> 8) & 0x03u)`
  - `e[2] = path_id & 0xFFu`
  - `e[3..5]` = 24-bit unsigned `avail_buf_size_kb` (`0 .. 0xFFFFFF`).
- **Length & Entry Limits:**
  - `MAX_FC_ENTRIES = 64`. Type `0` rejects `len < 6` or `(len - 1) % 5 != 0`; Type `1` rejects `len < 7` or `(len - 1) % 6 != 0`; Types `2..4` reject `len != 1`.

---

## 3. Zero-Allocation Hot-Path Mechanics

### 3.1 OCUDU (`ocudu_bap`) `byte_buffer` Headroom & Trim

OCUDU's `byte_buffer` allocates initial segments with `DEFAULT_FIRST_SEGMENT_HEADROOM == 16` bytes:
- **TX Origination (`prepend_bap_data_header`):** Encodes the 3-octet BAP Data PDU header into a stack `std::array<uint8_t, 3>` and calls `sdu.prepend(hdr_bytes)`. Because `3 <= 16`, `prepend()` decrements the first segment's head offset in `O(1)` with **zero segment allocation and zero payload memcpy**.
- **RX Local Delivery (`strip_bap_data_header`):** Decodes the first 3 bytes via `byte_buffer_view` and invokes `pdu.trim_head(3)` in `O(1)` with **zero copy**.
- **Transit Rewrite / Reroute (`rewrite_bap_data_header_in_place`):** Overwrites octets `[0..2]` directly through `byte_buffer::iterator` without touching the SDU payload or allocating segments.
- **Static Tables:** Routing (`BAP_MAX_ROUTING_ENTRIES = 256`), rewriting (`128`), traffic mapping (`256`), transit mapping (`256`), and flow-control state use `static_flat_map` and `static_vector` — zero per-packet or steady-state heap allocation.
- **Conditional PCAP:** `bap_pcap` wraps `create_bap_pcap(...)` (`PCAP_EXPORT_PDU_DLT`, protocol `"bap"`) and checks `pcap->is_write_enabled()` before deep-copying a PDU.

### 3.2 Duranta (`nr_bap_core` + `nr_bap`)

- **`nr_bap_core`:** Pure C99/C11 object library (`nr_bap_pdu.c`, `nr_bap_routing.c`, `nr_bap_mapping.c`, `nr_bap_entity.c`) with zero RRC/ASN.1 dependencies. All tables are fixed-size arrays embedded inside `nr_bap_entity_t` and caller structs, performing zero `malloc`/`calloc`/`free` on the data plane.
- **Lock Ordering:** `nr_bap_entity_t` protects its routing, mapping, FC, RLF, and stats tables with `pthread_mutex_t lock`, and **always copies small control descriptors and releases `lock` before invoking** `tx_rlc_cb`, `rx_tun_cb`, or `ctrl_event_cb`, preventing re-entrancy deadlocks under ASan/TSan.

---

## 4. `oaibap0` Multi-IP TUN & Netlink Architecture (Duranta)

An IAB-Node's IAB-MT terminates multiple coexisting TNL IP addresses on `oaibap0` (F1-C SCTP endpoint, F1-U GTP-U endpoint, OAM IPv4/IPv6):
1. **TUN Allocation (`tuntap_if` contract):** `nr_bap_tun_init()` calls `tuntap_alloc(IFF_TUN, ifname)` (never `IFF_TUN | IFF_NO_PI`, because `tuntap_if.c` asserts exact `IFF_TUN` and adds `IFF_NO_PI` + `O_NONBLOCK` internally), then opens an `AF_INET` `SOCK_DGRAM` socket solely to invoke `tuntap_set_up(ifname, sock_fd)` and closes it immediately.
2. **Multi-IP Netlink Configuration:** Standard `SIOCSIFADDR` overwrites the interface's primary IPv4 address. Instead, `nr_bap_tun_add_ip_addr()` and `nr_bap_tun_del_ip_addr()` issue **Linux `AF_NETLINK` `NETLINK_ROUTE` `RTM_NEWADDR` / `RTM_DELADDR`** messages with `IFA_LOCAL` + `IFA_ADDRESS` attributes, allowing up to `NR_BAP_TUN_MAX_ADDRS (16)` simultaneous `/32` IPv4 and `/64` or `/128` IPv6 TNL addresses on `oaibap0` without spawning external `ip` subprocesses.
3. **Deterministic Shutdown:** `reader_thread` blocks in `poll({ {tun_fd, POLLIN}, {stop_efd, POLLIN} }, -1)`. `nr_bap_tun_destroy()` sets `running = false`, writes `1` to `eventfd` (`stop_efd`), joins `reader_thread`, and closes both descriptors immediately even on an idle TUN.
4. **Unprivileged Testability:** `nr_bap_tun_classify_and_tx()` and `nr_bap_tun_deliver_rx()` are pure buffer entry points testable under ASan without `/dev/net/tun` or `CAP_NET_ADMIN`.

---

## 5. Routing, Rel-17 Rewriting, & Loop-Free Fast Rerouting

```mermaid
flowchart TD
    RX["RX BAP Data PDU (rx_id, prior_hop, ingress_ch)"] --> RW{"Rel-17 Rewrite Entry?\n(§5.2.1.2a)"}
    RW -- "Yes" --> APPLY_RW["effective_id = entry.egress\nheader_rewritten = true"]
    RW -- "No" --> KEEP["effective_id = rx_id"]
    APPLY_RW --> LOCAL
    KEEP --> LOCAL
    LOCAL{"effective_id.bap_address == local_bap_addr?"}
    LOCAL -- "Yes" --> DELIVER["Strip 3B Header -> Upper Layer / oaibap0"]
    LOCAL -- "No" --> PRIMARY{"Primary Route Exists &\nis_bh_link_up(next_hop)?"}
    PRIMARY -- "Yes" --> TRANSIT["Lookup Transit Map\n(prior_hop, ingress_ch, next_hop)"]
    PRIMARY -- "No (Absent or BH Down)" --> REROUTE["Local Fast Reroute (§5.2.1.2):\nScan same bap_address, is_bh_link_up(alt),\nalt.next_hop != prior_hop, min path_id"]
    REROUTE -- "Found" --> UPDATE_HDR["Update path_id in-place\nstats.rerouted_pdus++"] --> TRANSIT
    REROUTE -- "None" --> DROP_R["Drop (stats.dropped_no_route++)"]
    TRANSIT -- "Egress Ch Found" --> TX_RLC["Dispatch to Egress BH-RLC"]
    TRANSIT -- "None" --> DROP_M["Drop (stats.dropped_no_mapping++)"]
```

- **Rel-17 Header Rewriting (§5.2.1.2a):** Applied **before** local-delivery vs forwarding evaluation, enabling inter-donor migration and multi-path BAP address/path translation in a single pass.
- **2-Hop Loop Prevention:** Because TS 38.340 Data PDUs carry no TTL/hop-limit field, local fast rerouting strictly excludes `alt.next_hop == prior_hop` (preventing ping-pong forwarding between adjacent IAB-nodes during simultaneous link failures) and deterministically picks the alternate route with the lowest `path_id`.
- **TX Origination Fallback (`resolve_tx_pdu`):** When an originating node's primary `next_hop` is marked DOWN, `resolve_tx_pdu()` automatically fails over to the lowest-`path_id` UP route for the same `bap_address` and encodes the alternate `path_id` into the 3-octet TX header.

---

## 6. Traffic Classification & Transit BH-RLC Mapping

### 6.1 IP Header Parsing & Traffic Mapping (§5.2.1.3)

Both `parse_ip_packet_header` (OCUDU) and `nr_bap_parse_ip_packet` (Duranta) extract exact fields without heap allocation:
- **IPv4 (`version == 4, ihl >= 5, len >= 20`):** `dscp = (b[1] >> 2) & 0x3Fu` (ignoring 2-bit ECN), `dst_addr[0..3] = b[16..19]`.
- **IPv6 (`version == 6, len >= 40`):** `dscp = ((b[0] & 0x0Fu) << 2) | ((b[1] >> 6) & 0x03u)`, `flow_label = ((b[1] & 0x0Fu) << 16) | (b[2] << 8) | b[3]`, `dst_addr[0..15] = b[24..39]`.
- **Prefix Matching & Precedence:** Prefix length `0` matches all addresses of the same IP family cleanly (avoiding 32-bit shift UB). Among entries matching `(dst_addr, dscp, flow_label)`, **longest prefix wins**, with `(has_flow_label + has_dscp)` specificity breaking ties; unmatched packets fall back to configured `default_ul` `(routing_id, next_hop, bh_rlc_ch)`. Non-UP traffic (`f1ap_ue_associated`, `f1ap_non_ue_associated`, `non_f1`) checks exact type, then `all`, then `default_ul`.

### 6.2 Transit Mapping (§5.2.1.4)

Transit BH-RLC mapping is resolved **after** routing/rerouting produces the effective `next_hop` so rerouted traffic selects the egress channel bound to the new parent/child link. Precedence order:
1. Exact `(prior_hop, ingress_ch, next_hop)`
2. Wildcard ingress `(prior_hop, null, next_hop)`
3. Wildcard prior `(INVALID_BAP_ADDRESS, ingress_ch, next_hop)`
4. Wildcard both `(INVALID_BAP_ADDRESS, null, next_hop)`
5. Configured `default_ul_bh_rlc_ch` fallback.

---

## 7. Flow Control (§5.3) & BH RLF State Machine (§5.4)

### 7.1 Flow Control

- **Feedback Tracking:** Peer `avail_buf_size_kb` is tracked per `(peer, ch_id)` and `(peer, routing_id)`. Uninitialized peers default to unthrottled.
- **Saturation & Throttling:** Each dispatched TX PDU decrements tracked buffer credits by `ceil(pdu_len / 1024)` KB (saturating at `0`). When either `(next_hop, egress_ch)` or `(next_hop, routing_id)` reaches `0`, TX returns `fc_throttled` (`-EAGAIN` in Duranta) until refreshed by an incoming `0x00` / `0x01` FC Feedback PDU.
- **Polling & Deterministic Timers:** Receiving `0x10` FC Polling emits `0x00` and/or `0x01` FC Feedback back to `peer` on `bap_ctrl_pdu_ch` unless suppressed by `fc_poll_prohibit_ms`. `on_timer_tick_ms(now_ms)` drives periodic FC feedback (`fc_feedback_period_ms`) deterministically without spawning threads inside `ocudu_bap` or `nr_bap_core`.

### 7.2 BH RLF State Machine

```mermaid
stateDiagram-v2
    [*] --> normal
    normal --> rlf_detected : trigger_bh_rlf(peer) or RX 0x18\n[mark_bh_link_down(peer), send/propagate 0x18 to child_peers]
    rlf_detected --> recovering : trigger_bh_rlf_recovery(peer) or RX 0x20\n[mark_bh_link_up(peer), send/propagate 0x20 to child_peers]
    recovering --> normal : complete recovery transition
```

- **Downstream Propagation:** When a parent link enters `rlf_detected` (`trigger_bh_rlf` or RX `0x18`), the node marks `peer` DOWN (immediately enabling fast rerouting) and sends `0x18` on `bap_ctrl_pdu_ch` to `child_peers` (on `iab_du`/`donor_du` RX propagation, only when no alternate UP parent path remains). When `trigger_bh_rlf_recovery` or RX `0x20` fires, the link is marked UP and Rel-17 `0x20` is sent/propagated to `child_peers`.
