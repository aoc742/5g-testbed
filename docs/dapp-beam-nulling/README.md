# Commercial Real-Time Beam Nulling & Interference Cancellation OCUDU dApp Suite

Built natively on **DeepSig's OCUDU AI-RAN WG2 dApp Platform & SDK** (frozen C ABI v1, `OCUDUDAppSDK` / `OCUDUDapp`, [arXiv:2609.07843](https://arxiv.org/abs/2609.07843)), this branch (`feat/dapp-beam-nulling`) adds a production-ready, real-time **Beam Nulling & Interference Cancellation** dApp suite for 5G Standalone (SA) Distributed Units (DUs).

## Key Highlights (Measured & Verified)

| Capability | Result | Verification Gate |
| :--- | :--- | :--- |
| **Algorithmic Engine** | **Hybrid FCME + Subspace-OAS Fast MVDR / Unbiased MMSE-IRC** (Cholesky $N_r \le 8$, Woodbury SMW $N_r > 8$) | `unit.beam_nulling_irc` (100% PASS) |
| **Spatial Beam Null Depth** | **72.2 dB** (4-Rx), **78.7–90.0 dB** (8-Rx dual-jammer), **112.5 dB** (16-Rx SMW) with `< 2e-7` UE gain error | `beam_nulling_irc_tests` + `beampattern.csv` |
| **Wideband Anti-Jam SINR Gain** | **+38.7 dB SINR gain** at JSR = +35 dB (recovers **+25.2 dB** post-EQ SINR vs. `-13.5 dB` conventional MRC) | `sinr_vs_jsr.csv` |
| **Narrowband / Pulsed FCME** | **100.0% $P_d$**, **0.06–0.29% $P_{fa}$**, **< 0.10 dB** thermal noise floor error; works even on **1-Rx** | `fcme_narrowband.csv` |
| **Real-Time Slot Latency (1 CPU Core)** | **322 µs P50 / 455 µs P99** (20 MHz 4-Rx 1-Layer, within 500 µs slot); **0 heap allocations** on hot path | `realtime_latency.csv` |
| **DeepSig OCUDU ABI & Security Gates** | `module_contract_test` PASS, **ECDSA P-256** signed manifest sidecars, **SPDX-2.3 SBOM** verified, `ocudu-dapp-package inspect` PASS | `scripts/bootstrap_dapp_sdk.sh` |
| **Live E3 Zero-Downtime Control** | Hot-swap algorithm modes (`hybrid_fcme_fast_mvdr` ↔ `fast_mvdr` ↔ `fcme_excision` ↔ `conventional_mmse`), generation CAS, instant bypass rollback | `beam_nulling_e3_controller.py` |

## Documentation Index

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **[SETUP_GUIDE.md](SETUP_GUIDE.md)** | RAN / DevOps / Testbed Engineers | Step-by-step build, DeepSig SDK bootstrap, ECDSA P-256 signing & trust store, DU YAML setup, E3 lifecycle commands, Docker & CUDA deployment |
| **[FEATURES_AND_ARCHITECTURE.md](FEATURES_AND_ARCHITECTURE.md)** | PHY / AI-RAN Architects | Complete feature catalog, algorithm trade study (FCME vs. Naive SMI-MVDR vs. Fixed DL vs. Subspace-OAS Fast MVDR/MMSE-IRC), math derivations, Class A/C contracts, real-time commercial guarantees |
| **[PRESENTATION.md](PRESENTATION.md)** | Technical & Executive Reviewers | Complete slide-by-slide walkthrough with Mermaid architecture diagrams and embedded measured benchmark figures |
| **[Beam_Nulling_dApp_Presentation.pptx](Beam_Nulling_dApp_Presentation.pptx)** | Executive & Customer Briefings | 13-slide 16:9 PowerPoint presentation deck generated directly from measured benchmark CSVs (`generate_deck.py`) |

## Quick Start (One Command)

```bash
# Clone DeepSig OCUDU dApp Platform & SDK, build & sign both dApps, run ABI contract + unit + benchmark gates:
make dapp-bootstrap

# Regenerate benchmark plots and PowerPoint deck from fresh measurements:
make dapp-deck

# Inspect commercial deployment policy profiles:
make dapp-profiles
```
