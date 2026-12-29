# Architecture & Features: OCUDU Class-B PRB Blanking dApp

## 1. Complete 3-Class AI-RAN Composition in OCUDU

Branch `feat/dapp-prb-blanking` completes the full **3-Class DeepSig OCUDU AI-RAN stack** inside a single DU without any direct peer-to-peer dApp coupling (the OCUDU host owns all typed routes and safety checks):

```mermaid
flowchart LR
    RU["O-RU / ZMQ RF\nUL OFDM Grid"] --> CLASSA["Class A (0x00010004)\nbeam_nulling_irc_cpu\nSpatial Beam Nulling"]
    RU -. "Non-blocking lease" .-> CLASSC["Class C (0x00010001)\nfcme_spectrum_guardian_cpu\nFCME + Spatial Coherence"]
    CLASSC -- "Per-PRB Interference Map\n(Host-Owned Cache)" --> CLASSB["Class B (0x00010006, <100 µs)\nprb_blanking_scheduler_cpu\nPRB Blanking & Clean Packing"]
    E3["E3 / ocudu-dappctl\nStatic Zones & Periodic Schedule"] --> CLASSB
    CLASSB -- "UL avoid_prb_mask +\nUL/DL Clean-Island Hard Packing +\nEdge MCS Back-Off" --> MAC["OCUDU MAC Scheduler\n(Validated Grant Commit)"]
    CLASSA --> LDPC["Soft Demap & 5G LDPC"]
```

- **Why combine Beam Nulling (Class A) + PRB Blanking (Class B)?**
  - **Class A Beam Nulling** cancels spatial directional jammers *inside* occupied PRBs without sacrificing spectral bandwidth.
  - **Class B PRB Blanking** protects the cell when (a) spatial degrees of freedom are saturated ($N_r = 1$ or $K \ge N_r$ jammers), (b) regulatory incumbents (CBRS radar, federal coexistence, band-edge guards) mandate **zero RF emission** on specific UL/DL PRBs, or (c) ISAC / radar sensing requires **periodic slot-synchronized quiet windows**.

---

## 2. Core Features of `prb_blanking_scheduler_cpu`

1. **Three-Source Unified Blanking Mask (Strict Deterministic Priority):**
   - **Priority 4 — Static Operator Blanking Zones:** Live E3 string (`static_blank_ranges`, e.g. `"0-3,24-27,48-50"`) parsed into a fast `uint8_t[275]` mask for CBRS/radar notches or band-edge coexistence.
   - **Priority 3 — Periodic SFN/Slot Quiet Windows:** Synchronized to `input.transmission_time` (`(sfn * slots_per_frame + slot) % period < duration`) for zero-jitter ISAC / noise-floor calibration windows.
   - **Priority 2 — Dynamic Interference-Driven Blanking:** Consumes Class-C `optional_interference_mask` `[0..255]` through a per-PRB **Schmitt hysteresis trigger** (`blank_enter_threshold`, `blank_exit_threshold`) + **temporal holdover (`holdover_slots`)** to eliminate scheduling chatter during pulsed/bursty jamming.
   - **Priority 1 — Adjacent-Channel Guard-Band Expansion:** Automatically adds `±guard_band_prbs` (0–4 PRBs) around dynamically jammed bands to suppress spectral regrowth leakage.
2. **Commercial Capacity Guardrail (`max_blanked_prbs` & `max_blanked_fraction`):**
   - Guarantees the cell is never starved even during a full-band barrage jammer by clamping total blanked PRBs and preserving highest-priority PRBs first (Static > Periodic > Highest-Confidence Dynamic > Guard).
3. **UL & DL Clean-Island Contiguous Multi-UE Packing:**
   - On **UL**, emits both cell-wide `avoid_prb_mask` (`OCUDU_DAPP_SCHEDULER_OUTPUT_AVOID_PRB_MASK_V1`) AND clean-island hard/soft per-UE PRB assignments (`ALLOW_PRB_ASSIGNMENT_V1` / `ALLOW_PRB_PREFERENCE_V1`).
   - On **DL** (where OCUDU ABI v1 reserves `avoid_prb_mask` for UL), enforces DL PRB blanking natively via **clean-island hard packing** (`blank_direction: dl | both`), centering grants inside clean islands farthest from blanked edges!
   - Respects UE grant-size-normalized UL Power Headroom (`PHR_NORMALIZED`), pending backlog, remaining slice PRB budget, and applies configurable conservative MCS back-off (`mcs_backoff_near_blank`) on UEs touching a blanked boundary.
4. **Hard `< 100 µs` Real-Time Determinism:**
   - Zero dynamic allocations on the hot path (all buffers live in per-worker `prb_blanking_worker_state`).
   - Strictly obeys `input.allowed_output_flags` so zero host validation rejections occur.

---

## 3. Measured Benchmark Results

### 3.1 Class-B Per-Slot Execution Latency vs. 100 µs Hard Deadline
![Class-B PRB Blanking Latency](images/fig1_class_b_latency.png)

### 3.2 Pulsed / Bursty Jammer Hysteresis, Holdover & Zero Collisions
![Pulsed Jammer Hysteresis and Holdover](images/fig2_burst_hysteresis.png)

### 3.3 Multi-UE Clean-Island Hard Packing Efficiency
![Clean-Island Packing Efficiency](images/fig3_clean_packing_efficiency.png)
