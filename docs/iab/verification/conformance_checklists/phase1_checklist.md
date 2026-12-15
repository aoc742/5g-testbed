# Phase 1 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **TS 38.340 §6.2 3-Byte Data & Control Codec (`REQ-IAB-BAP-001`, `REQ-IAB-BAP-002`):** Zero-alloc OCUDU `ocudu_bap` and Duranta `nr_bap_core` implement bit-exact 3-byte Data PDUs and Control PDUs (`0x00`..`0x04`, reserved `0x05`..`0x0F` ignored on RX).
- [x] **Cross-Repo Golden Vector Parity:** `python3 scripts/verify_bap_vectors.py --check` passes across `docs/iab/test_vectors/bap_pdus.json`, `src/ocudu/tests/unittests/bap/bap_pdu_test.cpp`, `src/ocudu/tests/fuzz/bap/seeds.py`, and `src/openairinterface5g/openair2/LAYER2/nr_bap/tests/test_nr_bap.cpp`.
- [x] **Dynamic Routing, Rel-17 Rewriting, & Fast Reroute (`REQ-IAB-BAP-003`, `REQ-IAB-BAP-005`):** Local delivery vs forwarding, Rel-17 §5.2.1.2a rewriting, TX origination fallback, and `prior_hop` 2-hop loop-free fast rerouting verified in both `bap_test` and `test_nr_bap`.
- [x] **Traffic Classification, Transit Mapping, & `oaibap0` Multi-IP TUN (`REQ-IAB-BAP-004`):** IPv4/IPv6 DSCP + 20-bit Flow Label matching, post-routing `(prior_hop, ingress_ch, next_hop)` transit mapping, and Linux Netlink (`RTM_NEWADDR`/`RTM_DELADDR`) multi-IP TUN support implemented and unit-tested.
- [x] **Flow Control & BH RLF State Machines (`REQ-IAB-BAP-006`):** Buffer saturation throttling, FC polling + `fc_poll_prohibit_ms` + periodic timer ticks, and BH RLF Indication (`0x18`) / Rel-17 Recovery (`0x20`) propagation verified.
- [x] **Unit, ASan, & Full RAN/UE Build Gate:** `make test-all` (`verify-traceability`, `test-broker`, `test-ocudu` incl. `bap_test`, `test-duranta` incl. ASan `test_nr_bap`) passes 100%, and `ocucp`/`ocuup`/`odu`/`nr-uesoftmodem` compile cleanly.
- [x] **Phase 1 Traceability Gate (`REQ-IAB-BAP-001`..`006` `IMPLEMENTED`):** `python3 scripts/verify_traceability.py --check` exits `0` with `REQ-IAB-BAP-001`..`006` at `IMPLEMENTED` and `3-byte` spec text corrected (`VERIFIED` promotion scheduled for Phase 5+ multi-hop ZMQ/PCAP integration).
