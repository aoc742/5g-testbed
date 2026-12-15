# Phase 2 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **TS 38.321 §6.1.2 1-Octet & 2-Octet eLCID Mux/Demux (`REQ-IAB-MAC-001`):** Zero-alloc OCUDU (`mac`/`scheduler`) and Duranta (`NR_MAC_COMMON`/`NR_MAC_UE`) support 2-octet eLCIDs (`320..65855` via `LCID=33/0x21`, 4B `F=0` and 5B `F=1`) and 1-octet eLCIDs (`LCID=34/0x22`) without regressing legacy Access UE `LCID 0..32` fast paths.
- [x] **TS 38.322 16-Bit BH-RLC AM Bearers Wired to BAP (`REQ-IAB-RLC-001`):** OCUDU `du_ue_bh_rlc_ch` -> `ocudu_bap` and Duranta `nr_rlc_bh_channel_t` -> `nr_bap` instantiate, transport BAP Data/Control PDUs bypassing PDCP/SDAP, propagate buffer availability (`avail_buf_kb`), and trigger `BH RLF Indication (0x18)` on `max_retx_reached`.
- [x] **TS 38.321 IAB BSR & Rel-17 256-LCG MAC CEs (`REQ-IAB-MAC-002`):** Pre-emptive BSR (`319/0xFF`), Extended Pre-emptive BSR (`313/0xF9`), Extended Long BSR (`312/0xF8`), and Extended Long Truncated BSR (`310/0xF6`) pack/unpack and schedule with 256-LCG support, while fixed 2-octet Extended Short/Truncated BSR (`311/0xF7`, `309/0xF5`) are never mis-decoded as 32-byte bitmaps.
- [x] **TS 38.321 Timing Delta & Guard Symbols MAC CEs (`REQ-IAB-MAC-003`):** DL Timing Delta `T_delta` (`319/0xFF`, `0..1199`), DL Provided Guard Symbols (`318/0xFE`), and UL Desired Guard Symbols (`318/0xFE`) validate `NmbGS <= 4` (rejecting reserved `5..7`) and round-trip cleanly across OCUDU and Duranta.
- [x] **Cross-Repo Golden Vector Parity:** `python3 scripts/verify_mac_vectors.py --check` passes across `docs/iab/test_vectors/mac_elcid_ces.json`, `src/ocudu/tests/unittests/mac/iab_mac_elcid_ce_test.cpp`, and `src/openairinterface5g/openair2/LAYER2/NR_MAC_COMMON/tests/test_nr_mac_iab_ce.cpp`.
- [x] **Unit, ASan, & Full RAN/UE Build Gate:** `make test-all` (`verify-traceability`, `test-broker`, `test-ocudu` incl. `mac_test`/`scheduler_test`/`du_bearer_test`, `test-duranta` incl. ASan `test_nr_mac_iab_ce`/`test_nr_bh_rlc_bap`/`test_nr_ue_ra_procedures`) passes 100%, and `ocucp`/`ocuup`/`odu`/`nr-uesoftmodem` compile cleanly.
- [x] **Zero-Regression Baseline Access UE ZMQ E2E Gate:** Baseline 5G SA stack passes `make ping-test` (`0%` packet loss to `10.45.0.1`) over `zmq-rf-broker`.
- [x] **Phase 2 Traceability Gate (`REQ-IAB-MAC-001`, `REQ-IAB-RLC-001`, `REQ-IAB-MAC-002`, `REQ-IAB-MAC-003` `IMPLEMENTED`):** `python3 scripts/verify_traceability.py --check` exits `0` with updated code/test refs and exact TS 38.321 Indices & Wire Codepoints (`VERIFIED` promotion scheduled for Phase 5+ multi-hop ZMQ/PCAP integration).
