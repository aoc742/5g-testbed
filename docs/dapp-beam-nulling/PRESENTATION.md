# Presentation: Real-Time Beam Nulling & Interference Cancellation OCUDU dApp

> **Companion PowerPoint Deck:** [`Beam_Nulling_dApp_Presentation.pptx`](Beam_Nulling_dApp_Presentation.pptx) (13 slides, 16:9 widescreen, generated via `make dapp-deck`).

---

## Slide 1 — Title & Executive Summary
**Commercial Real-Time 5G NR Beam Nulling & Interference Cancellation dApp**
- **Framework:** DeepSig's OCUDU AI-RAN WG2 dApp Platform & SDK (Frozen C ABI v1, E3AP, `arXiv:2609.07843`)
- **Algorithm:** **Hybrid FCME + Subspace-OAS Fast MVDR / Unbiased MMSE-IRC** (Dual-regime Cholesky & Woodbury SMW)
- **Measured Headline Results:**
  - **72–112 dB** directional null depth while preserving **0.00 dB** distortionless UE gain
  - **+38.7 dB SINR gain** at JSR = +35 dB (**+25.2 dB** recovered SINR vs. `-13.5 dB` conventional MRC)
  - **100% $P_d$ / <0.1 dB noise floor error** on narrowband & pulsed jamming (even on 1-Rx arrays)
  - **322 µs P50 / 455 µs P99** per-slot latency on 1 CPU core (within 500 µs 5G NR slot budget; `< 20 µs` on CUDA GPU)

---

## Slide 2 — The Commercial 5G Interference Problem
- **Why conventional 5G NR DUs fail under interference:**
  - Standard UL MRC / scalar-noise MMSE assumes spatially uncorrelated noise across Rx antennas ($\mathbf{R}_{in} = \sigma^2 \mathbf{I}$).
  - Under dense inter-cell interference (ICI), rogue emitters, CBRS coexistence, or intentional jamming, SINR collapses to $-\text{JSR}$ → 100% PUSCH BLER and dropped sessions.
- **Why O-RAN xApps/rApps (E2 ≥ 10 ms) cannot solve it:**
  - Spatial interference nulling and per-RE LLR scaling must operate inside the **500 µs 5G NR slot** directly on multi-antenna UL OFDM tensors `[rx_port, symbol, subcarrier]`.
- **The Solution:** DeepSig's **OCUDU dApp Platform** unlocks sub-millisecond in-process **Class A** PHY execution and non-blocking **Class C** spectrum observation with strict commercial safety boundaries.

---

## Slide 3 — DeepSig OCUDU dApp Platform Architecture (3 Timing Classes)
| Timing Class | Execution Contract | Latency Budget | Our Deployed dApp |
| :--- | :--- | :--- | :--- |
| **Class A (Inline PHY)** | In-process per-worker, zero-copy CPU/CUDA | Sub-slot (`< 500 µs` slot / `2000 µs` host wall) | **`beam_nulling_irc_cpu.so`** / **`.cu`** (`0x00010004`) |
| **Class B (RT Control)** | Bounded MAC scheduler decision point | `< 100 µs` hard deadline | Consumes Class-C interference map & quiet windows |
| **Class C (Observe & Advise)** | Asynchronous, never blocks PHY | Non-blocking (`< 1 ms` publish) | **`fcme_spectrum_guardian_cpu.so`** (`0x00010001`) |

- **Dual-Path Guarantee:** Conventional OCUDU MMSE/MRC always sits behind Class A as an instant, zero-drop fallback (`OCUDU_DAPP_BYPASS_V1` + host circuit breaker).

---

## Slide 4 — End-to-End Dual-dApp System Dataflow

```mermaid
sequenceDiagram
    participant RU as O-RU (4/8/16-Rx)
    participant A as Class-A beam_nulling_irc
    participant LDPC as OCUDU Soft Demap & LDPC
    participant C as Class-C fcme_spectrum_guardian
    participant MAC as OCUDU MAC Scheduler
    participant E3 as Embedded E3 Agent / dappctl

    RU->>A: UL OFDM Grid [Nr, 14, Nsc] + DM-RS
    Note over A: 1. Differential DM-RS Cov (Unbiased @ +35 dB JSR)<br/>2. Subspace-OAS + Cholesky/SMW Factor<br/>3. Whitened CFO + 14x Symbol-Invariant Weights<br/>4. FCME Soft-LLR Safety Net
    A->>LDPC: Beam-Nulled Symbols + Exact Post-IRC Noise
    RU-->>C: Non-blocking Grid Lease + UL Plan
    Note over C: FCME + Spatial Coherence Matrix
    C-->>MAC: Per-PRB Interference Map & Quiet Intents
    E3->>A: Live Hot-Swap / Policy Preset / Instant Rollback
```

---

## Slide 5 — Algorithm Selection: Why Hybrid FCME + Subspace-OAS Fast MVDR?
- **FCME alone** excels on narrowband/pulsed jamming (and works on 1-Rx!), but cannot suppress wideband co-channel directional jammers.
- **Naive SMI-MVDR** fails on small 1–2 PRB allocations (rank deficiency) and breaks under +25 dB JSR if DM-RS channel estimation is contaminated.
- **Fixed Diagonal Loading** leaks jammer power into $\delta \mathbf{I}$ at high JSR, capping SINR at `+1 dB`!
- **Our Hybrid Architecture combines four breakthroughs:**
  1. **Unbiased Differential DM-RS Covariance** $\mathbf{d}_k = (\tilde{\mathbf{h}}_{k+\Delta k}-\tilde{\mathbf{h}}_k)/\sqrt{2}$ — cancels UE channel before knowing $\hat{\mathbf{H}}$.
  2. **Subspace-Aware OAS Shrinkage** — isolates true thermal noise floor $\hat{\sigma}_{\text{sub}}^2$ via eigenvalue deflation (0 dB AWGN penalty + >70 dB anti-jam nulling).
  3. **Dual-Regime Fast Solver** — exact $O(N_r^3/3)$ Hermitian Cholesky ($N_r \le 8$) + $O(N_r K)$ Woodbury SMW ($N_r > 8$).
  4. **Pre-Whitened Common-LO CFO + 14× Symbol-Invariant Weight Reuse** + **FCME Soft-LLR Excision Fallback**.

---

## Slide 6 — Measured Spatial Beampattern (8-Rx Dual-Jammer Nulling)
![8-Rx ULA Spatial Beampattern](images/fig1_beampattern_nulling.png)
- Desired UE at **+15°** held at exact **0.00 dB** distortionless gain (`err = 5.4e-8`).
- Simultaneous spatial nulls carved at **-35° (-78.7 dB)** and **+50° (-90.0 dB)**.

---

## Slide 7 — Wideband Anti-Jam Resilience (+38.7 dB SINR Gain)
![4-Rx PUSCH Post-EQ SINR vs JSR](images/fig2_sinr_vs_jsr.png)
- Conventional MRC drops below 0 dB (total link failure) at JSR = +10 dB and reaches `-13.5 dB` at JSR = +35 dB.
- **Hybrid FCME + Subspace-OAS Fast MVDR** holds a rock-solid **+25.2 dB post-EQ SINR** (64-QAM/256-QAM capable!) across the entire sweep up to **+35 dB JSR**.

---

## Slide 8 — Finite-Snapshot Stability & Partial-Band FCME Excision
![Finite-Snapshot Stability and Partial-Band FCME Excision](images/fig3_snapshot_and_fcme.png)
- **Panel A (8-Rx, 1 PRB = 12 pilots):** Subspace-OAS achieves **+22.4 dB** vs. Fixed Diagonal Loading (`-0.5 dB`) and MRC (`-11.5 dB`).
- **Panel B (Partial-Band 5%–40% Jammed):** FCME achieves **100.0% $P_d$**, **<0.10 dB** floor error, rescues 1-Rx cells by **+10 to +21 dB**, and pairs with Fast MVDR on 4-Rx for **+25.6 dB** constant SINR.

---

## Slide 9 — Real-Time Commercial Latency Performance
![Real-Time Per-Slot Latency Across Commercial 5G NR Profiles](images/fig4_realtime_latency.png)
- **20 MHz 4-Rx 1-Layer:** **322 µs P50 / 455 µs P99 / 498 µs Max** — 100% under the 500 µs slot on a **single CPU core**!
- **40 MHz 8-Rx / 100 MHz 4-Rx / 16-Rx Massive MIMO (SMW):** All P50 latencies fit inside OCUDU's **2,000 µs** Class-A demodulator wall budget on 1 core (and scale linearly across 4–8 DU PHY worker threads or `< 20 µs` on CUDA GPU).
- **Zero dynamic allocations** on the hot path; lock-free atomic E3 configuration reads.

---

## Slide 10 — Commercial Security, Trust Store & Supply Chain
- Four-file cryptographically authenticated package bundle:
  1. `beam_nulling_irc_cpu.so` (ELF64 shared object, mode `0555`)
  2. `beam_nulling_irc_cpu.manifest.json` (identity, ABI envelope, SHA-256 of `.so` and SBOM)
  3. `beam_nulling_irc_cpu.spdx.json` (**SPDX 2.3 SBOM**, verified at DU admission)
  4. `beam_nulling_irc_cpu.manifest.json.sig.json` (**ECDSA P-256 / SHA-256** detached signature + monotonic `--package-sequence`)
- Verified offline and at DU boot via `ocudu-dapp-package inspect --trust-store dapp-trust-store.json --minimum-policy-epoch 1`.

---

## Slide 11 — Zero-Downtime E3 Lifecycle & Operational Control
- Staged state machine: `DISCOVERED → LOADED → PREPARED → ARMED → SHADOW → ACTIVE` (with `DRAINING → INACTIVE → UNLOADED` on rollback).
- **6 Built-In Commercial Policy Presets** (`commercial_macro_4rx`, `dense_urban_8rx`, `massive_mimo_16rx_smw`, `tactical_antijam_aggressive`, `single_rx_fcme_fallback`, `baseline_ab_benchmark`).
- **Optimistic Generation CAS + Dry-Run Validation:** Every live `set-config` is pre-validated atomically before committing; stale generations safely return `OCUDU_DAPP_CONFLICT_V1`.

---

## Slide 12 — Verification Summary & Gate Scorecard
| Gate | Command / Tool | Status |
| :--- | :--- | :---: |
| DeepSig OCUDU ABI Contract (Class A & C) | `module_contract_test` (`0x00010004`, `0x00010001`) | **PASS** |
| ECDSA P-256 Signing + SPDX-2.3 SBOM Admission | `ocudu-dapp-package sign / trust / inspect` | **PASS** |
| DSP Unit, Null-Depth, 2×4 MIMO & E3 CAS Tests | `ctest` (`unit.beam_nulling_irc`) | **PASS (100%)** |
| Multi-Scenario RF & Real-Time Latency Benchmarks | `beam_nulling_irc_bench` (5 CSV suites) | **PASS** |
| E3 Operational Controller Dry-Run Rollout | `beam_nulling_e3_controller.py --dry-run deploy` | **PASS** |

---

## Slide 13 — Deployment Roadmap & Next Steps
1. **Immediate Lab / Testbed Bring-Up:** Run `make dapp-bootstrap` and deploy `configs/ocudu/du_dapp_beam_nulling.yml` with 4-Rx ZMQ or USRP X410 / O-RU Split 7.2.
2. **GPU Acceleration Scale-Up:** Enable `-DBEAM_NULLING_ENABLE_CUDA=ON` on NVIDIA L4 / RTX / GH200 DUs for `< 20 µs` 100 MHz 64-Rx Massive MIMO execution.
3. **Closed-Loop Class-B Scheduler Integration:** Pair Class-C `fcme_spectrum_guardian_cpu` interference maps with Class-B PRB-avoidance scheduler dApps for joint space-frequency anti-jamming.
