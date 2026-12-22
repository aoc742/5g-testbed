# 5G SA 1-Hop IAB Hardware-in-the-Loop (HIL) Verification Report

**Test Date:** December 21, 2026  
**Result:** **PASS — All 3 Hardware Verification Stages Completed (0% E2E Packet Loss)**  
**Platform:** 3 Bare-Metal Ubuntu 24.04 PCs + 4 Ettus USRP B210 SDRs (External 10 MHz Reference + 1 PPS)  
**Software Stack:** OCUDU (`feat/iab-rel18`) + Duranta OpenAirInterface (`feat/iab-mt-rel18`) + Open5GS 5G SA Core  

---

## 1. Executive Summary

End-to-end 3GPP Rel-16/17/18 **5G Standalone (SA) Integrated Access and Backhaul (IAB)** was successfully demonstrated over real RF hardware across **three physically separate native Ubuntu 24.04 computers** and **four USRP B210 radios** locked to a common external 10 MHz reference clock and 1 PPS timing source. No Ethernet or wired network link carried 5G F1-C, F1-U, BAP, or UE user-plane traffic between the computers—all backhaul and access signaling and user data traversed live Band n78 TDD RF links and the colocated lock-free POSIX shared-memory (SHM) IPC bus inside the IAB node.

| Verification Stage | Scope Verified | Verdict | Key Measured Result |
| :--- | :--- | :---: | :--- |
| **Stage 1** | PC2 IAB-MT ↔ PC1 Donor-DU & CU over Backhaul RF | **PASS** | `PCI=1` lock, live `DCI 2_5` (`0xfff0`), `oaibap0=10.53.3.10`, 5/5 wireless BAP pings (`9.6 ms` min RTT to CU-UP) |
| **Stage 2** | PC2 Colocated IAB-MT ↔ IAB-DU IPC SHM & Wireless F1 | **PASS** | 4.3 MB POSIX SHM ring + UDS `MT_READY/DU_READY`, F1-C SCTP `ESTAB` over BAP, `PCI=2` active, OTA timing sync `-0.13 µs` (`-3 samples`) |
| **Stage 3** | PC3 Access-UE → PC2 IAB-Node → PC1 5G Core E2E Relay | **PASS** | Strictly synced to `PCI=2`, `oaitun_ue1=10.45.0.3`, **10/10 ping (0% loss, 48.0 ms avg)**, **7.65 Mbps DL / 4.19 Mbps UL TCP (0 retr)**, **2,318/2,318 UDP (0% loss, 3.22 ms jitter)** |

---

## 2. Testbed Topology & Hardware Baseline

```mermaid
flowchart LR
    CLK["External 10 MHz + 1 PPS\n(Locked on all 4 B210s)"]
    CLK -.-> B1 & B2 & B3 & B4

    subgraph PC1["PC1 (lunchbox01677) — Ubuntu 24.04 Native"]
        CORE["Open5GS 5GC\nogstun 10.45.0.1/16"]
        CU["OCUDU CU-CP / CU-UP\n10.53.1.10 / 10.53.2.11"]
        DDU["OCUDU Donor-DU\nPCI=1 | ocudubap0 10.53.3.1"]
        B1["USRP B210 #1"]
        CORE <--> CU <--> DDU <--> B1
    end

    subgraph PC2["PC2 (Dell Pro Slim Plus) — Ubuntu 24.04 Native"]
        B2["USRP B210 #2"]
        MT["Duranta IAB-MT\noaibap0 10.53.3.10"]
        IPC["POSIX SHM (4.3 MB)\n+ UDS /run/iab-ipc"]
        IDU["OCUDU Hop-1 IAB-DU\nPCI=2 | F1 over BAP"]
        B3["USRP B210 #3"]
        B2 <--> MT <--> IPC <--> IDU <--> B3
    end

    subgraph PC3["PC3 (lunchbox01679) — Ubuntu 24.04 Native"]
        B4["USRP B210 #4"]
        UE["Duranta Access-UE\noaitun_ue1 10.45.0.3"]
        B4 <--> UE
    end

    B1 <==>|"Backhaul RF\nBand n78 (3489.42 MHz)\n30 dB RX atten"| B2
    B3 <==>|"Access RF\nBand n78 (3489.42 MHz)\n30 dB RX atten"| B4
```

### RF, Synchronization & Protocol Parameters

| Parameter | Configured Value |
| :--- | :--- |
| **NR Band / Duplex / Frequency** | Band n78 TDD, `dl_arfcn = 632628` (`3489.42 MHz`) |
| **Bandwidth / SCS / Sample Rate** | `20 MHz` (`51 PRBs`), `30 kHz` SCS (`µ=1`), `23.04 Msps` (`E=1`) |
| **SDR Hardware & Sync** | 4× Ettus USRP B210 (USB 3.0), external `10 MHz` + `1 PPS` (`clock: external`, `sync: external`) |
| **RF Interconnect & Gains** | Crossed coax (`TX/RX → 30 dB atten → RX2`); DU `tx=68 / rx=44`, UE `rx=96 / tx_atten=28` |
| **B210 PHY Calibration** | `time_alignment_calibration: 234` samples, `cont-fo-comp = 1`, `max_ue_mcs: 16` (16QAM cap), `pusch_channel_estimator_cfo_compensation: true` |
| **PLMN / TAC / Slice / DNN** | `PLMN 00101`, `TAC 7`, `SST 1`, `DNN internet` |
| **Subscribers** | IAB-MT IMSI `001010123456780` (PC2), Access-UE IMSI `001010123456781` (PC3) |

---

## 3. Detailed Staged Verification Results

### Stage 1 — PC2 IAB-MT Wireless Backhaul to PC1 Donor
- **Cell & Signaling Proof:** Duranta IAB-MT (`pid=134822`) synchronized to Donor-DU (`PCI=1`), completed 5G SA NAS registration and IAB `RRCReconfiguration`, configured the BAP entity + BH-RLC channel, decoded periodic **DCI Format 2_5** (`ai_rnti=0xfff0, ai_idx=1`), and instantiated `oaibap0` with dynamically assigned IPv4 **`10.53.3.10`** while enforcing strict IAB NAS separation (no `oaitun_ue1` created on IAB-MT).
- **Wireless BAP L3 Reachability (5 packets each, 0% loss):**

| Target on PC1 (over Backhaul RF) | IP Address | Loss | Min RTT | Avg RTT | Max RTT | Jitter (mdev) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Donor-DU BAP TUN (`ocudubap0`) | `10.53.3.1` | **0%** | `11.97 ms` | `31.10 ms` | `37.92 ms` | `9.65 ms` |
| Donor CU-CP (`ocucp`) | `10.53.1.10` | **0%** | `12.05 ms` | `25.45 ms` | `36.54 ms` | `10.70 ms` |
| Donor CU-UP (`ocuup`) | `10.53.2.11` | **0%** | **`9.64 ms`** | `22.59 ms` | `27.94 ms` | `6.60 ms` |

### Stage 2 — PC2 Colocated IAB-MT ↔ IAB-DU IPC SHM & Wireless F1Setup
- **IPC Handshake & Shared Memory:** OCUDU Hop-1 IAB-DU (`pid=135000`) connected to Duranta IAB-MT's Control UDS (`/run/iab-ipc/iab_ctrl.sock`), received `IAB_IPC_MSG_MT_READY` + `SCM_RIGHTS` `eventfd`s, mapped the `4,325,824`-byte lock-free POSIX SHM SPSC ring, dynamically bound F1-C/F1-U to `oaibap0` (`10.53.3.10`), and returned `DU_READY`.
- **Wireless F1 Control Plane & Access Cell Activation:**
  - F1-C SCTP association reached **`ESTAB`** over wireless BAP (`10.53.3.10` → `10.53.1.10:38472`).
  - `F1SetupResponse` accepted by PC1 CU-CP; Hop-1 IAB-DU cell **`PCI=2`** activated on PC2's second USRP B210.
  - **Closed-Loop OTA Timing Alignment:** Live `IAB OTA timing sync: sector=0 sfn0_fine_offset_samples=-3 ok=true` (**`-0.13 µs`** residual actuation, >20× inside the 3GPP TS 38.174 `±3.0 µs` requirement).

### Stage 3 — PC3 Access-UE End-to-End Relay Through PC2 IAB-Node to PC1 5G Core
- **Strict Multi-Hop Isolation Proof:** PC3 Access-UE (`pid=2179839`) explicitly logged **`Initial sync successful, PCI: 2`**, confirming attachment to PC2's Hop-1 IAB-DU and NOT directly to PC1's Donor-DU (`PCI=1`).
- **RF Link Quality (PC3 Access-UE):** `DL SSB SINR = 32.0–33.6 dB`, `RSRP = -91 dBm`, `RI = 1`, `CQI = 15`, `UL HARQ = 55/0` (**0% UL BLER**).
- **PDU Session Establishment:** `oaitun_ue1` brought UP with Open5GS-assigned IPv4 **`10.45.0.3`**, relayed across PC2 IAB-DU → IPC SHM → PC2 IAB-MT → PC1 Donor-DU → PC1 CU-UP (`F1-U TEID 0x000001` ↔ `NG-U TEID 0x00728e`) → PC1 Open5GS UPF (`ogstun 10.45.0.1`).
- **End-to-End Data Plane Proof (`10.45.0.3` ↔ `10.45.0.1`):**

| Test | Configuration | Measured Result | Reliability |
| :--- | :--- | :--- | :--- |
| **ICMP Ping** | `ping -I oaitun_ue1 -c 10 10.45.0.1` | `39.57 ms` min / `48.02 ms` avg / `58.79 ms` max (`6.09 ms` mdev) | **10 / 10 (0% loss)** |
| **iperf3 TCP (DL `-R`)** | `-c 10.45.0.1 -B 10.45.0.3 -t 10 -R` | **`7.65 Mbps`** sustained receiver (`9.12 MB`), **`10.2 Mbps`** sender (`12.2 MB`, `6.29–8.39 Mbps` per-sec) | **`0` retransmissions** |
| **iperf3 TCP (UL)** | `-c 10.45.0.1 -B 10.45.0.3 -t 5` | **`4.19 Mbps`** sender (`2.50 MB`), `3.18 Mbps` receiver | **`0` retransmissions** |
| **iperf3 UDP (UL)** | `-c 10.45.0.1 -B 10.45.0.3 -u -b 5M -t 5` | `5.00 Mbps` offered, `3.40 Mbps` sustained, **`3.224 ms` jitter** | **2,318 / 2,318 (0% loss)** |

---

## 4. Recommended Screenshots for Customer Slide Deck

To combine executive clarity with unedited engineering credibility, include:

1. **Slide 1 (Executive Overview + Metrics):** Screenshot the companion visual proof card [iab_3pc_b210_customer_slide.html](./iab_3pc_b210_customer_slide.html) in **Slide Screenshot Mode** (16:9 clean layout with topology SVG, 4 KPIs, and 3-Stage PASS summary).
2. **Slide 2 (Live Unedited Terminal Proof):** Take a direct screenshot of PC3's terminal showing the full `sudo make verify-stage3` and `iperf3 -R` output (`PCI=2`, `oaitun_ue1 10.45.0.3`, `10/10 0% packet loss`, `7.65 Mbps DL / 4.19 Mbps UL TCP with 0 Retr`, `0/2318 UDP loss`), optionally side-by-side with PC2's `sudo make verify-stage2` (`F1-C SCTP ESTAB`, `/dev/shm/iab_bap_*` dual-mmap, `sfn0_fine_offset_samples=-3`).
3. **Slide 3 (Optional Protocol Proof — Wireshark / PCAP):** After pulling `c24aca7` and stopping `pc1-donor` / `pc2-du` cleanly with `Ctrl+C`, open `cu_cp_f1ap.pcap` in Wireshark filtered on `f1ap.procedureCode == 1 || f1ap.procedureCode == 32` to show the two distinct `F1Setup` exchanges (Donor-DU + wireless Hop-1 IAB-DU carrying its BAP address) and `BAPMappingConfiguration`, or screenshot `sudo make pc1-verify-pcaps` passing all 3GPP assertions.
