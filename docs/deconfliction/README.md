# Co-Located Mobile 5G Network Deconfliction & Inter-Cell Interference Resolution (`CND-ICI`)

This subsystem provides a **commercially deployable, 3GPP-compliant** solution for detecting and resolving co-channel inter-cell interference (ICI) when two or more **independent mobile private 5G networks** move into RF proximity — achieving **0 ms UE RRC downtime** (zero RLF, zero re-attach, zero PDU session drops) and requiring **zero proprietary UE modifications**.

## Documentation Index

| Document | Purpose |
| :--- | :--- |
| [ARCHITECTURE_AND_DESIGN.md](ARCHITECTURE_AND_DESIGN.md) | 3-tier deconfliction architecture, OCUDU C++ data-plane ICIC scheduler design, CU-CP blind foreign-PCI tap, HMAC-SHA256 peer protocol + DDIL zero-backhaul fallback, WS OAM API reference, and YAML toggle reference. |
| [TESTING_AND_VERIFICATION_GUIDE.md](TESTING_AND_VERIFICATION_GUIDE.md) | Unit tests (OCUDU C++ GTest, ZMQ RF Broker GTest, Python pytest), 5-phase live 2-network E2E verification runbook, and measured live 5G KPIs. |
| [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md) | Machine-verified Requirements Traceability Matrix (`CND-ICI-001`..`CND-ICI-010`) checked by `scripts/verify_deconfliction_traceability.py`. |

## Quickstart

```bash
# 1. Run all fast verification gates (RTM + ZMQ broker GTests + Python pytests + OCUDU C++ GTests)
make verify-deconfliction-fast

# 2. Run the full live 5-phase 2-network E2E interference & zero-downtime resolution test
make e2e-deconfliction

# 3. Run the CND-ICI coordinator daemon standalone against a live OCUDU DU/CU-CP
PYTHONPATH=. .venv-mobile-ops/bin/python3 -m services.network_deconfliction.cli run \
    --config configs/deconfliction/network_a.yml

# 4. Tear down the 2-network testbed when finished
make down-deconfliction
```

## Verified Live 5-Phase 2-Network Results Summary

Measured across two independent OCUDU RANs (`gnb_id=411 / PCI=1` and `gnb_id=412 / PCI=2`, zero Xn link) + two Duranta 5G NR UEs + Intel Aether 5GC + `zmq-rf-broker` on Band n78 (`dl_arfcn=632628`, 20 MHz / 51 PRBs, 30 kHz SCS):

| Phase | Cross-Network Coupling | Network A (`PCI=1`, `UE-A`) | Network B (`PCI=2`, `UE-B`) |
| :--- | :--- | :--- | :--- |
| **1. Separated Baseline** | Muted (`140 dB`) | `TIER_0_NOMINAL`, 0.0% loss, DL BLER 0.0%, PUSCH SNR 41.89 dB | `TIER_0_NOMINAL`, 0.0% loss, DL BLER 0.0%, PUSCH SNR 41.50 dB |
| **2. Mobility Convergence** | **5 dB co-channel ICI** | Blindly detected foreign `PCI=2` (`-64 dBm`, 3 dB SIR); DL BLER spiked **19.8%** | Blindly detected foreign `PCI=1` (`-64 dBm`, 4 dB SIR); DL BLER spiked **57.9%** |
| **3. Automatic Mitigation** | **5 dB co-channel ICI** | `TIER_2_ORTHOGONAL_ICIC` (`PRIMARY_HOLD`): masks `[26..50]`, uses `[0..25]` (26 PRBs) | `TIER_2_ORTHOGONAL_ICIC` (`SECONDARY_YIELD`): masks `[0..25]`, uses `[26..50]` (25 PRBs); **0 PRB overlap**; `son_plan` clean escape `633962` (`score=0.0`) |
| **4. Post-Mitigation (ICI Active)** | **Still 5 dB ICI** | DL BLER **0.0%**, UL BLER **0.0%**, **0.0% ping loss**, **0 RLF (0 ms downtime)** | DL BLER **0.0%**, UL BLER **0.0%**, **0.0% ping loss**, **0 RLF (0 ms downtime)** |
| **5. Mobility Divergence** | Muted (`140 dB`) | Auto-recovered to `TIER_0_NOMINAL`, 0 masked PRBs (51/51), **0.0% loss** | Auto-recovered to `TIER_0_NOMINAL`, 0 masked PRBs (51/51), **0.0% loss** |
