# Phase 0 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **Branches Verified:** All 3 repositories on dedicated feature branches (`main` and `develop` untouched).
- [x] **Traceability Framework Active:** `python3 scripts/verify_traceability.py --check` exits `0`; `docs/iab/spec_traceability_matrix.md` and `docs/iab/verification/test_plan_matrix.md` match `docs/iab/requirements.yaml`.
- [x] **PCAP Harness Verified:** `python3 scripts/verify_iab_pcap.py --self-test` exits `0`.
- [x] **OCUDU Unit Tests Enabled:** `make test-ocudu` compiles and passes baseline GTest/CTest suites.
- [x] **Duranta Unit Tests Enabled:** `make test-duranta` compiles and passes baseline GTest/CTest suites (`test_asn1_msg`, `nr_rlc`, `zmq`).
- [x] **Duranta Rel-18.8.0 ASN.1 Upgrade (`REQ-IAB-ASN1-001`):** `nr-rrc-18.8.0.asn1` compiles cleanly with `/opt/asn1c`, exposes Rel-16/17/18 IAB & `mIAB` structs, and passes `test_asn1_msg`.
- [x] **Multi-Node ZMQ Virtual RF Broker (`REQ-IAB-SIM-001`):** `tools/zmq-rf-broker/` compiles, passes unit tests (sample summing, link attenuation, dynamic control API, TDD zero-padding).
- [x] **Zero-Regression E2E ZMQ Gate:** Baseline 5G SA stack (`open5gs` + `ocudu-cu-cp` + `ocudu-cu-up` + `ocudu-du` + `duranta-ue` on Rel-18.8.0 ASN.1) attaches and passes `make ping-test` **through `zmq-rf-broker`** with 0% packet loss. *(Verified: `make ping-test` 5/5 0% loss on `oaitun_ue1` `10.45.0.3/32`; `zmq-rf-broker` 0-drift parity `donor_du` `159924==159924` / `duranta_ue` `58005==58005`; `make verify-pcap PROFILE=phase0-baseline` 3/3 `[PASS]`.)*
