# Co-Located Mobile 5G Network Deconfliction (`CND-ICI`) — Testing & Verification Guide

## 1. Automated Verification Matrix

| Suite | Make Target | Scope | Verified Result |
| :--- | :--- | :--- | :--- |
| **OCUDU C++ Scheduler & SON GTests** | `make test-deconfliction-ocudu` | `defense_antijam_test` (11 tests incl. `cnd_ici_data_plane_icic_mask_preserves_control_and_isolates_ue_pdsch_pusch`, `cnd_ici_tactical_son_remote_commands_detect_and_resolve_collision`) | **11 / 11 PASSED** |
| **OCUDU C++ CU-CP Foreign Neighbor GTests** | `make test-deconfliction-ocudu` | `cell_meas_manager_test` (53 tests incl. `when_foreign_neighbor_reported_then_observed_neighbors_captures_pci_rsrp_and_sir`) | **53 / 53 PASSED** |
| **ZMQ RF Broker GTests** | `make test-deconfliction-broker` | `zmq_rf_broker_test` (13 tests incl. `set_freq` spectral overlap/isolation, `set_noise` AWGN calibration, JSON validation) | **13 / 13 PASSED** |
| **CND-ICI Python Service Pytests** | `make test-deconfliction-services` | `tests/deconfliction/` (45 tests: detector, SSB-ARFCN matching, PRB partitioner across 25/51/106/273 PRBs and 2–4 networks, HMAC peer tie-breaking, DDIL zero-backhaul convergence, orchestrator Tier 0–3 lifecycle, REST API, YAML toggles) | **45 / 45 PASSED** |
| **Mobile Ops Regression Suite** | `make test-mobile-ops-services` | `tests/mobile_ops/` (60 tests confirming zero regressions in `OcuduOamClient` & Mobile Ops services) | **60 / 60 PASSED** |
| **RTM & Line-Ending Gate** | `make verify-deconfliction-traceability` | `scripts/verify_deconfliction_traceability.py` checking all `CND-ICI-001`..`CND-ICI-010` source, test, doc links & LF endings | **PASS** |
| **Live 5-Phase 2-Network 5G E2E** | `make e2e-deconfliction` | `scripts/run_e2e_deconfliction.py` on `docker-compose.deconfliction.yml` (2 independent OCUDU RANs + 2 Duranta UEs + Intel Aether 5GC + `zmq-rf-broker` + 2 live HMAC CND-ICI services) | **5 / 5 PHASES PASSED** |

## 2. Live 2-Network Testbed Topology (`docker-compose.deconfliction.yml`)

Two fully independent mobile private 5G RANs share Band n78 (`dl_arfcn=632628`, `ssb_arfcn=632352`, 20 MHz / 51 PRBs, 30 kHz SCS) with **zero Xn-C/Xn-U link** between them:

| Parameter | Network A (Alpha Bubble) | Network B (Bravo Bubble) |
| :--- | :--- | :--- |
| **gNB ID / NCI / DU ID** | `411` / `0x66c000` / `0` | `412` / `0x670000` / `1` |
| **PCI / PRACH Root** | `PCI=1` (`N_ID_2=1`) / `1` | `PCI=2` (`N_ID_2=2`) / `1` |
| **UE IMSI / IP Pool** | `001010123456780` (`10.45.0.x`) | `001010123456781` (`10.45.0.y`) |
| **CU-CP / CU-UP / DU IPs** | `10.53.1.10` / `.11` / `.12` | `10.53.1.30` / `.31` / `.32` |
| **OCUDU HMAC WS OAM Ports** | CU-CP `:8000`, DU `:8001` | CU-CP `:8010`, DU `:8002` |
| **CND-ICI Service HTTP Port** | `127.0.0.1:8091` (`network_a.yml`) | `127.0.0.1:8092` (`network_b.yml`) |

## 3. Live 5-Phase End-to-End Verification Results

Recorded directly from `logs/deconfliction_e2e_results.json` produced by `make e2e-deconfliction` (total duration: **1m 21s**, exit code `0`, zero warnings):

### Phase 1 — Geographically Separated Baseline (Cross-Links Muted `140 dB`)
- Both UEs attached cleanly (`UE-A = 10.45.0.22`, `UE-B = 10.45.0.23`), both orchestrators verified `TIER_0_NOMINAL` with HMAC peer link up (`peer_connected: true`).
- **UE-A:** `8/8` pings received (**0.0% loss**, avg RTT `205.3 ms`), DL BLER `0.0%`, UL BLER `0.0%`, DL CQI `15.0`, PUSCH SNR `41.89 dB`.
- **UE-B:** `8/8` pings received (**0.0% loss**, avg RTT `213.0 ms`), DL BLER `0.0%`, UL BLER `0.0%`, DL CQI `15.0`, PUSCH SNR `41.50 dB`.

### Phase 2 — Mobile Network Convergence (`18 dB -> 10 dB -> 5 dB` Cross-Network Co-Channel ICI)
- Cross-network RF links (`du_b -> ue_a`, `du_a -> ue_b`, `ue_b -> du_a`, `ue_a -> du_b`, `delay_samples=5760` = 0.25 ms timing offset) swept down to **5 dB** under bidirectional data load.
- **Blind 3GPP Foreign PCI Discovery Confirmed on BOTH Networks:**
  - `cu-cp-a` (`mobility_observed_neighbors`) detected foreign **`PCI=2`** (`ssb_arfcn=632352`, RSRP `-73.0 -> -64.0 dBm`, serving `-61.0 dBm`, **3.0 dB SIR**).
  - `cu-cp-b` (`mobility_observed_neighbors`) detected foreign **`PCI=1`** (`ssb_arfcn=632352`, RSRP `-73.0 -> -64.0 dBm`, serving `-60.0 dBm`, **4.0 dB SIR**).
- **Measured Unmitigated Co-Channel Degradation:**
  - Network A DL BLER jumped from `0.0%` to **`19.8%`**.
  - Network B DL BLER jumped from `0.0%` to **`57.9%`**.

### Phase 3 — Automatic Zero-Downtime Resolution (`TIER_2_ORTHOGONAL_ICIC`)
- Both HMAC-authenticated CND-ICI orchestrators negotiated deterministically (`network-a = PRIMARY_HOLD`, `network-b = SECONDARY_YIELD`) and pushed live HMAC-signed `icic_mask_set` + `stealth_power_set` commands to OCUDU DU A & DU B:
  - **DU A (`icic_status`):** `icic_active=true`, masks `[26..50]` (25 PRBs), schedules UE PDSCH/PUSCH exclusively on **`[0..25]` (26 PRBs)**, TX backoff `3.0 dB`.
  - **DU B (`icic_status`):** `icic_active=true`, masks `[0..25]` (26 PRBs), schedules UE PDSCH/PUSCH exclusively on **`[26..50]` (25 PRBs)**, TX backoff `3.0 dB`.
  - **Pairwise PRB Overlap:** **`0` PRBs** (`26 + 25 = 51` total PRBs partitioned cleanly).
- **Tier 3 Tactical SON (`son_plan`) Verification on DU B:** Returned conflict-free Band n78 escape channel `dl_arfcn=633962` (+20 MHz), `collision_score=0.0`, `co_channel_friendly=false`.

### Phase 4 — Post-Mitigation Proof (Cross-Network ICI STILL Active at `5 dB`!)
- While cross-network RF coupling remained fixed at severe **5 dB**:
  - **UE-A:** `10/10` pings received (**0.0% loss**, avg RTT `226.1 ms`), DL BLER recovered **`19.8% -> 0.0%`**, UL BLER **`0.0%`**, CQI **`15.0`**, PUSCH SNR **`40.21 dB`**, **0 RLF / 0 RRC Reestablishment (`rlf_delta_a = 0`)**.
  - **UE-B:** `10/10` pings received (**0.0% loss**, avg RTT `258.3 ms`), DL BLER recovered **`57.9% -> 0.0%`**, UL BLER **`0.0%`**, CQI **`15.0`**, PUSCH SNR **`40.10 dB`**, **0 RLF / 0 RRC Reestablishment (`rlf_delta_b = 0`)**.

### Phase 5 — Mobility Divergence & Automatic Full-Bandwidth Recovery
- Cross-network links muted (`140 dB`). After `clear_dwell_s`, both CND-ICI orchestrators automatically de-escalated to `TIER_0_NOMINAL`, issued `icic_mask_set(clear=true)` + `stealth_power_set(0.0, 0.0)`, and restored full 51-PRB bandwidth (`dl_masked_count=0`, `ul_masked_count=0`) with **0.0% ping loss** on both UEs.

## 4. Reproducing Verification Locally

```bash
# Fast automated gate (RTM + Broker GTests + Python Pytests + OCUDU C++ GTests)
make verify-deconfliction-fast

# Full live 5-phase 2-network 5G E2E verification
make e2e-deconfliction

# Cleanly stop the 2-network testbed and restore default containers
make down-deconfliction
```
