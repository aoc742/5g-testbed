# Commercial Real-Time PRB Blanking OCUDU dApp (Class B)

Built on **DeepSig's OCUDU AI-RAN WG2 dApp Platform & SDK** (`OCUDUDAppSDK` / `OCUDUDapp`, frozen C ABI v1, [arXiv:2609.07843](https://arxiv.org/abs/2609.07843)), branch **`feat/dapp-prb-blanking`** adds a deterministic, real-time **Class-B MAC Scheduler PRB Blanking dApp** (`prb_blanking_scheduler_cpu.so`, Interface `0x00010006`) that composes seamlessly with the **Class-A Beam Nulling** and **Class-C FCME Spectrum Guardian** dApps from `feat/dapp-beam-nulling`.

## Verified Performance Summary

| Metric | Measured Result | OCUDU Contract / Gate |
| :--- | :--- | :--- |
| **Class-B Latency (20 MHz, 51 PRBs, 4 UEs)** | **0.34 µs P50 / 0.36 µs P99 / 0.91 µs P99.9** | `< 100 µs` hard deadline (**110× margin**) |
| **Class-B Latency (100 MHz, 273 PRBs, 16 UEs)** | **2.53 µs P50 / 5.55 µs P99 / 10.03 µs P99.9** | `< 100 µs` hard deadline (**10× margin**) |
| **Class-B Latency (100 MHz, 273 PRBs, 128 UEs)** | **16.38 µs P50 / 27.93 µs P99 / 43.89 µs P99.9** | `< 100 µs` hard deadline (**2.3× margin**) |
| **Clean-Spectrum Packing Utilization** | **100.00%** across 0%–50% blanked PRBs | `packing_efficiency.csv` |
| **Jammer / Blanked-PRB Collisions** | **0.00%** (vs. up to 50% unblanked host) | `burst_hysteresis.csv` + `packing_efficiency.csv` |
| **DeepSig ABI & Security Admission** | `module_contract_test` PASS, **ECDSA P-256** `signature=verified`, **SPDX-2.3** `sbom=verified` | `scripts/build_prb_blanking_dapp.sh` |

## Documentation Index

| Document | Contents |
| :--- | :--- |
| **[SETUP_GUIDE.md](SETUP_GUIDE.md)** | Build, ECDSA P-256 signing & trust store, unified 3-class DU YAML (`du_dapp_prb_blanking.yml`), live E3 static zone & periodic quiet-window operations |
| **[FEATURES_AND_ARCHITECTURE.md](FEATURES_AND_ARCHITECTURE.md)** | 3-source blanking architecture (static + periodic + dynamic hysteresis/holdover/guard-band), capacity guardrails, clean-island UL/DL hard packing, and measured charts |
| **[PRB_Blanking_dApp_Presentation.pptx](PRB_Blanking_dApp_Presentation.pptx)** | 10-slide 16:9 PowerPoint deck generated from measured benchmark outputs (`generate_deck.py`) |

## Quick Start

```bash
# Build, ABI contract-test, ECDSA P-256 sign/inspect, unit-test & benchmark:
make dapp-prb-blanking-build

# Regenerate benchmark plots & PowerPoint deck:
make dapp-prb-blanking-deck

# List commercial PRB blanking policy presets:
make dapp-prb-blanking-profiles
```
