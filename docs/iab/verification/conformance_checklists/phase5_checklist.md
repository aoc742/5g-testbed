# Phase 5 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **Colocated IAB-MT <-> IAB-DU IPC Architecture & ABI Parity (`REQ-IAB-NODE-001`):**
  - `docs/iab/architecture/03_colocated_mt_du_ipc.md` documents exact wire structs (`iab_mt_du_ipc.h` / `nr_bap_ipc.h`), compile-time `static_assert` invariants, `SOCK_SEQPACKET` + `SCM_RIGHTS` `eventfd` handshake, lock-free SPSC memory ordering, BAP transit hooks, and netns/SHM deployment.
  - `du_iab_ipc_test`, `du_iab_manager_test`, and `test_nr_bap_ipc` (ASan) pass (`100%`).
- [x] **1-Hop Workspace Topology, RF Isolation & Dynamic IAB-DU Bind (`REQ-IAB-F1BH-001`):**
  - `docker-compose.iab-1hop.yml` runs 8 containers (`open5gs`, `ocudu-cu-cp`, `ocudu-cu-up`, `ocudu-du`, `zmq-rf-broker`, `iab-mt-1`, `iab-du-1`, `access-ue-1`) with `network_mode: "service:iab-mt-1"`, `ipc: "service:iab-mt-1"`, and shared `iab1-ipc:/run/iab-ipc`.
  - `configs/broker/iab_1hop_1donor_1iab_1ue.conf` isolates `donor_du <-> iab_mt_1` and `iab_du_1 <-> access_ue_1` while muting `donor_du <-> access_ue_1`.
  - `configs/ocudu/du_zmq_iab_hop1.yml` (`du_role: iab_du`, `gnb_du_id: 1`, `pci: 2`) attaches to POSIX SHM, dynamically binds F1-C/F1-U to `oaibap0` (`10.53.3.10`, verified via `ss -Spn` local+remote match), completes `F1Setup` (`bap=0x002`), and activates cell `PCI=2`.
  - `access-ue-1` (`IMSI=001010123456781`) registers over wireless backhaul (`oaitun_ue1=10.45.0.19`) with RF isolation verified on the ZMQ broker and UPF/CU-UP DRB settle warmup before strict data-plane proof.
- [x] **End-to-End 1-Hop High-Throughput Data Plane & PCAP Gate (`make verify-phase5`):**
  - ICMP `ping -I oaitun_ue1 -c 5 -W 5 10.45.0.1`: `5/5`, `0%` packet loss (`min/avg/max/mdev = 237.953/309.178/336.379/36.497 ms`).
  - `iperf3` TCP (`-t 5`): `0.63 Mbps` (> `0.5 Mbps`).
  - `iperf3` UDP (`-u -b 2M -t 5`): `1.63 Mbps` (> `0.5 Mbps`).
  - Zero process crashes; flushed OCUDU logs confirmed; default 5-container stack cleanly restored.
  - `verify_iab_pcap.py --profile phase5-1hop --allow-lab-open5gs`: **11/11 PASS** (`ngap.procedureCode==21`: 2 pkts; `ngap.procedureCode==15&&ngap.IABNodeIndication`: 1 pkt; `ngap.procedureCode==29`: 2 pkts; `cu_cp_f1ap.pcap` `f1ap.procedureCode==1`: 4 pkts; `cu_cp_f1ap.pcap` `f1ap.procedureCode==32`: 4 pkts; `*e1ap*.pcap` `e1ap.procedureCode==24`: 4 pkts; `du_mac.pcap` `mac-nr.lcid==33`: 1224 pkts; `du_hop1_f1ap.pcap` `f1ap.procedureCode==1&&f1ap.BAPAddress`: 2 pkts; `du_hop1_f1ap.pcap` `f1ap.procedureCode==1`: 2 pkts; `du_hop1_f1u.pcap` `gtp`: 1798 pkts; `du_hop1_mac.pcap` `mac-nr`: 1154 pkts).
- [x] **Zero-Regression & Traceability Gates (`make sync-traceability`, `make verify-traceability`, `make verify-phase4`, `make verify-phase3`, `make e2e-baseline`):**
  - All zero-regression and traceability gates pass cleanly (`verify-traceability` exit `0` after hardening).

## Sign-Off Evidence

- **Status:** `VERIFIED` (`REQ-IAB-NODE-001`, `REQ-IAB-F1BH-001`)
- **Timestamp (UTC):** 2026-12-16T07:57Z
- **`make verify-phase5`:** PASS (`test-ocudu` 182/182 ctest + `mac_test`/`scheduler_test`/`du_bearer_test`, `test-duranta` 3/3 ASan, `run_phase5_1hop.py` ping `5/5` 0% loss / TCP `0.63 Mbps` / UDP `1.63 Mbps`, `phase5-1hop` PCAP `11/11`).
