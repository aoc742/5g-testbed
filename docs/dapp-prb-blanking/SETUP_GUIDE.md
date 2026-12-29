# Setup & Operations Guide: OCUDU Class-B PRB Blanking dApp

This guide describes how to build, sign, stage, configure, and operate the **Class-B PRB Blanking dApp** (`prb_blanking_scheduler_cpu.so`) alongside the Class-C FCME Spectrum Guardian and Class-A Beam Nulling dApps on **DeepSig's OCUDU AI-RAN WG2 dApp Platform**.

---

## 1. Build, Contract-Test, Sign & Benchmark (One Command)

```bash
make dapp-prb-blanking-build
```

This runs [`scripts/build_prb_blanking_dapp.sh`](../../scripts/build_prb_blanking_dapp.sh) inside `ocudu-dapp-dev:ubuntu24.04` and executes:
1. Out-of-tree CMake build of `dapps/prb-blanking` consuming `find_package(OCUDUDapp 0.1 CONFIG REQUIRED)`.
2. Hash-bound `manifest-v1` and **SPDX-2.3 SBOM** generation (`prb_blanking_scheduler_cpu.manifest.json`, `.spdx.json`).
3. DeepSig's official Class-B ABI contract test:
   ```bash
   module_contract_test catalog/prb_blanking_scheduler_cpu.so 0x00010006 2 1 \
     org.ocudu.commercial.prb-blanking.cpu "OCUDU Commercial AI-RAN" 1
   ```
4. **ECDSA P-256** signing, offline trust store build, and fail-closed `ocudu-dapp-package inspect` verification.
5. C++ unit test suite (`unit.prb_blanking`) and real-time `< 100 µs` benchmark harness (`prb_blanking_bench`).

---

## 2. Stage Signed 3-Class Bundle into OCUDU DU Catalog

To run full closed-loop **Class C (Spectrum Sensing) → Class B (PRB Blanking) + Class A (Beam Nulling)**:

```bash
sudo mkdir -p /opt/ocudu/dapps /etc/ocudu /run/ocudu

# Copy all three signed 4-file dApp bundles (.so, .manifest.json, .spdx.json, .manifest.json.sig.json)
sudo cp src/build-prb-blanking/catalog/prb_blanking_scheduler_cpu.{so,manifest.json,spdx.json,manifest.json.sig.json} \
        /opt/ocudu/dapps/

# Build unified 3-package operator trust store (offline)
ocudu-dapp-package trust \
  --output /etc/ocudu/dapp-trust-store.json \
  --policy-epoch 1 \
  --public-key vendor-p256.pub \
  --package a94e1001-7c2b-4d8a-9f11-00000000b001:1 \
  --package a94e1002-7c2b-4d8a-9f11-00000000c001:1 \
  --package a94e1003-7c2b-4d8a-9f11-00000000d001:1
```

---

## 3. Launch OCUDU DU with Class-B PRB Blanking Authority

Use [`configs/ocudu/du_dapp_prb_blanking.yml`](../../configs/ocudu/du_dapp_prb_blanking.yml):

```bash
odu -c configs/ocudu/du_dapp_prb_blanking.yml
```

Key host-enforced Class-B authority settings in `du_dapp_prb_blanking.yml`:
- `scheduler_evaluation_only`: set `true` during initial canary qualification (host invokes & validates the dApp, records timing/acceptance KPIs, and keeps conventional grants), then set `false` for live authority.
- `max_scheduler_ul_prbs_avoided: 64` — host hard ceiling on cell-wide UL `avoid_prb_mask` width.
- `scheduler_allow_prb_limits: true`, `scheduler_allow_prb_preference: true`, `scheduler_allow_prb_assignment: true` — enables clean-island contiguous hard packing on **both UL and DL**.
- `scheduler_allow_mcs: true`, `scheduler_max_mcs_delta_from_host: 6` — permits conservative MCS back-off for UEs adjacent to a blanked band edge.

---

## 4. Live E3 Operations (`prb_blanking_e3_controller.py`)

### 4.1 List & Deploy Commercial Blanking Profiles

```bash
make dapp-prb-blanking-profiles

# Dry-run or live rollout of CBRS Incumbent Notch (static UL+DL notch on PRBs 20-27 + dynamic avoidance):
python3 dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  deploy --profile cbrs_incumbent_notch
```

### 4.2 Hot-Swap Static Blanking Zones Live (Zero Cell Downtime)

```bash
# Blank PRBs 0-3 and 24-31 on BOTH UL and DL immediately:
python3 dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  set-zones --instance <INSTANCE_ID> --ranges "0-3,24-31" --direction both

# Clear all static blanking zones:
python3 dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  set-zones --instance <INSTANCE_ID> --ranges ""
```

### 4.3 Enable Periodic SFN/Slot-Locked Quiet Windows (ISAC / Sensing)

```bash
python3 dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  set-periodic --instance <INSTANCE_ID> --enable --period-slots 20 --duration-slots 1 --start-prb 0 --nof-prbs 4
```

### 4.4 Instant Zero-Drop Rollback

```bash
python3 dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  rollback --instance <INSTANCE_ID> --expected-generation <GEN> --unload
```
