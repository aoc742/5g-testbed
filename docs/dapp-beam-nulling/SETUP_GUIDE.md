# Setup & Deployment Guide: OCUDU Beam Nulling & Interference Cancellation dApp

This guide walks through setting up, building, cryptographically signing, verifying, and operating the **Commercial Real-Time Beam Nulling & Interference Cancellation dApp Suite** on **DeepSig's OCUDU AI-RAN WG2 dApp Platform & SDK** (`ocudu-dapp-platform` + `ocudu-dapp-sdk`).

---

## 1. Prerequisites

| Requirement | Minimum / Tested Version | Notes |
| :--- | :--- | :--- |
| **OS / Host** | Ubuntu 24.04 LTS (bare-metal or WSL2 `ext4`) | Keep workspace on native Linux `ext4` (not `/mnt/c`) |
| **Container Runtime** | Docker Engine / Docker Desktop 24+ | Used by `scripts/bootstrap_dapp_sdk.sh` and `docker-compose.dapp-beam-nulling.yml` |
| **CPU ISA** | x86-64-v3 (AVX2 + FMA) or ARM64 (NEON/SVE) | Compiled with `-O3 -march=x86-64-v3` in Release mode |
| **Kernel SCTP** | `lksctp-tools` + kernel `sctp` module | Required for E3AP over SCTP (`e3ap_sctp`); verify via `make check-sctp` |
| **GPU (Optional)** | NVIDIA L4 / RTX 3070+ / A100 / GH200 + CUDA 12.x | Optional for GPU-resident Class-A CUDA kernels (`-DBEAM_NULLING_ENABLE_CUDA=ON`) |
| **Upstream Repositories** | Cloned automatically into gitignored `src/` | `ocudu-dapp-platform` and `ocudu-dapp-sdk` from `gitlab.com/ocudu/work_groups/wg2_ai_ran/` |

---

## 2. Repository & Directory Structure

On branch `feat/dapp-beam-nulling`, the following new directories and files are added:

```text
dapps/beam-nulling-irc/
├── CMakeLists.txt                              # Out-of-tree CMake consuming find_package(OCUDUDapp 0.1)
├── include/beam_nulling_irc/
│   ├── config.h                                # Lock-free atomic runtime config & telemetry counters
│   ├── fcme_detector.h                         # Statistically calibrated FCME outlier detector
│   ├── fast_mvdr_irc.h                         # Subspace-OAS + Cholesky/SMW Fast MVDR & MMSE-IRC
│   ├── pusch_beam_nulling_pipeline.h           # Class-A PUSCH pipeline & per-worker zero-alloc workspace
│   └── spectrum_fcme_guardian.h                # Class-C FCME + spatial coherence spectrum engine
├── src/
│   ├── fcme_detector.cpp                       # Erlang tail inversion + monotone O(N) FCME
│   ├── fast_mvdr_irc.cpp                       # Subspace-OAS, LL^H Cholesky (Nr<=8), Woodbury SMW (Nr>8)
│   ├── pusch_beam_nulling_pipeline.cpp         # Unbiased differential DM-RS cov, whitened CFO, symbol-invariant weights
│   ├── management.cpp                          # DeepSig package_config E3 management schema (11 live knobs)
│   ├── module_support.cpp / module.cpp         # Class-A stateful_module_context + ocudu_dapp_query_v1
│   ├── beam_nulling_irc_cuda.cu                # GPU-resident Class-A CUDA kernels (zero host copies)
│   └── spectrum_*.cpp                          # Class-C Spectrum Guardian module + E3 config
├── e3_controller/
│   └── beam_nulling_e3_controller.py           # Production E3 lifecycle, profile rollout, hot-swap & rollback CLI
└── tests/
    ├── beam_nulling_irc_tests.cpp              # Unit, null-depth, 2-layer MIMO, dlopen ABI & E3 CAS tests
    └── beam_nulling_irc_bench.cpp              # Multi-scenario RF & real-time latency benchmark harness

configs/
├── ocudu/du_dapp_beam_nulling.yml              # OCUDU DU YAML with dapp: runtime, trust store, local_e3 & e3ap_sctp
└── dapp/beam_nulling_policy.yaml               # 6 commercial deployment policy presets (4Rx/8Rx/16Rx/1Rx/AntiJam)

docker/ocudu-dapp/Dockerfile                    # Toolchain image (clang, ninja, flatbuffers, protobuf, asn1tools, pptx)
docker-compose.dapp-beam-nulling.yml            # Standalone container builder & E3 controller workflow
scripts/
├── bootstrap_dapp_sdk.sh                       # One-command SDK install, dApp build, signing, contract & bench gates
└── generate_dapp_plots.py                      # Generates high-DPI charts from measured CSV benchmarks
```

---

## 3. One-Command Automated Setup & Verification

Run the full bootstrap from the workspace root (or inside `.worktrees/dapp-beam-nulling`):

```bash
make dapp-bootstrap
```

This single command automatically performs all seven production qualification stages:

1. **Clones DeepSig's Official Repositories** into gitignored `src/`:
   - `https://gitlab.com/ocudu/work_groups/wg2_ai_ran/ocudu-dapp-platform.git` (plus `third_party/asn1c`)
   - `https://gitlab.com/ocudu/work_groups/wg2_ai_ran/ocudu-dapp-sdk.git`
2. **Builds the Toolchain Image** (`ocudu-dapp-dev:ubuntu24.04`) from `docker/ocudu-dapp/Dockerfile`.
3. **Builds & Installs `OCUDUDAppSDK`** (`-DENABLE_DAPP=ON -DENABLE_E3=ON -DENABLE_E3_ASN1_CODEC=ON`) into `src/dapp-sysroot`, including `ocudu-dappctl`, `ocudu-dapp-package`, `ocudu-dapp-preflight`, and `ocudu-pusch-replay`.
4. **Builds & Installs `OCUDUDapp`** (reference support, shared `package_config`, `module_contract_test`, and manifest CMake scripts) into `src/dapp-sysroot`.
5. **Builds Both Commercial dApp Packages Out-of-Tree** (`dapps/beam-nulling-irc` consuming `find_package(OCUDUDapp 0.1 CONFIG REQUIRED)`):
   - `src/build-beam-nulling/catalog/beam_nulling_irc_cpu.so` + `.manifest.json` + `.spdx.json`
   - `src/build-beam-nulling/catalog/fcme_spectrum_guardian_cpu.so` + `.manifest.json` + `.spdx.json`
6. **Executes DeepSig's Official ABI & Security Gates**:
   - `module_contract_test` on both Class-A (`0x00010004`) and Class-C (`0x00010001`) shared objects
   - `ocudu-dapp-package keygen` → **ECDSA P-256** key pair generation
   - `ocudu-dapp-package sign` → detached `.manifest.json.sig.json` signature sidecars with monotonic `--package-sequence 1`
   - `ocudu-dapp-package trust` → offline operator trust policy (`--policy-epoch 1`)
   - `ocudu-dapp-package inspect` → fail-closed verification of path containment, ECDSA P-256 signature, policy epoch, sequence floor, ELF sanity, SHA-256 artifact hash, and SPDX-2.3 SBOM binding
7. **Runs Unit Tests & Commercial RF / Real-Time Latency Benchmarks**:
   - `ctest --output-on-failure` (`unit.beam_nulling_irc`)
   - `beam_nulling_irc_bench` → writes measured CSV tables to `src/build-beam-nulling/bench_csv/`

For fast incremental rebuilds after modifying dApp C++ code (skips rebuilding DeepSig's SDK):

```bash
make dapp-build
```

---

## 4. Production Signing, Trust Policy, and Catalog Staging

In commercial deployments, the vendor signing key (`vendor-p256.key`) MUST remain offline (never stored on the gNB host). On the DU server:

### 4.1 Stage the Four-File Signed Bundle into the Operator Catalog

```bash
sudo mkdir -p /opt/ocudu/dapps /etc/ocudu /run/ocudu

# Copy artifact (.so), manifest (.manifest.json), SPDX-2.3 SBOM (.spdx.json), and ECDSA P-256 signature (.sig.json)
sudo cp src/build-beam-nulling/catalog/beam_nulling_irc_cpu.{so,manifest.json,spdx.json,manifest.json.sig.json} \
        src/build-beam-nulling/catalog/fcme_spectrum_guardian_cpu.{so,manifest.json,spdx.json,manifest.json.sig.json} \
        /opt/ocudu/dapps/

# Install preflight helper and dappctl binary (must be root- or DU-owned, non-writable by group/others)
sudo cp src/dapp-sysroot/bin/ocudu-dapp-preflight src/dapp-sysroot/bin/ocudu-dappctl /opt/ocudu/bin/
sudo chmod 0555 /opt/ocudu/dapps/*.so /opt/ocudu/bin/ocudu-dapp-preflight
sudo chmod 0444 /opt/ocudu/dapps/*.json
```

### 4.2 Install the Operator Trust Store

```bash
sudo cp src/build-beam-nulling/dev-keys/dapp-trust-store.json /etc/ocudu/dapp-trust-store.json
sudo chmod 0644 /etc/ocudu/dapp-trust-store.json

# Verify fail-closed admission offline before starting the DU:
/opt/ocudu/bin/ocudu-dapp-package inspect \
  --catalog-root /opt/ocudu/dapps \
  --manifest beam_nulling_irc_cpu.manifest.json \
  --trust-store /etc/ocudu/dapp-trust-store.json \
  --minimum-policy-epoch 1
```

Expected output: `signature=verified`, `sbom=verified`, `policy-epoch=1`.

---

## 5. Configuring & Launching the OCUDU DU with dApps Enabled

Use the provided synchronized DU configuration [`configs/ocudu/du_dapp_beam_nulling.yml`](../../configs/ocudu/du_dapp_beam_nulling.yml):

- **Aligned 5G Parameters:** PLMN `00101`, TAC `7`, S-NSSAI `SST=1 / SD=66051 (0x010203)`, Band `n78`, `dl_arfcn: 632628`, `30 kHz SCS`, `nof_antennas_ul: 4` (scalable to `8` or `16` on multi-antenna O-RU / USRP X410).
- **Boot-Time Safety:** Boots `beam_nulling_irc_cpu` into `target: shadow` (warmed, configurable, zero traffic exposure) and `fcme_spectrum_guardian_cpu` into `target: active` (non-blocking Class-C observer).
- **E3 Endpoints:**
  - Local AF_UNIX APER management socket: `/run/ocudu/dapp-management.sock`
  - Off-process E3AP over SCTP: `10.53.1.12:36423` (`ran_events`, `kpm`, `isac`, `isac_tasks` enabled with bounded quiet-window duty limits)

Launch the OCUDU DU built with `-DENABLE_DAPP=ON -DENABLE_E3=ON`:

```bash
odu -c configs/ocudu/du_dapp_beam_nulling.yml
```

---

## 6. Live E3 Operations: Rollout, Hot-Swap & Zero-Drop Rollback

Use the included Python E3 controller [`beam_nulling_e3_controller.py`](../../dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py) (or `ocudu-dappctl` directly):

### 6.1 List Available Commercial Policy Presets

```bash
make dapp-profiles
```

| Profile | Target Hardware | Mode | PRG Size | Key Behavior |
| :--- | :--- | :--- | :---: | :--- |
| `commercial_macro_4rx` | 4T4R Macro Cell | `hybrid_fcme_fast_mvdr` | 4 PRBs | Balanced commercial default; 0 dB AWGN penalty, >35 dB anti-jam |
| `dense_urban_8rx` | 8T8R Urban Macro | `hybrid_fcme_fast_mvdr` | 4 PRBs | Up to 7 simultaneous spatial nulls + cross-slot EWMA ($\beta = 0.25$) |
| `massive_mimo_16rx_smw` | 16–64Rx O-RU | `hybrid_fcme_fast_mvdr` | 4 PRBs | Activates $O(N_r K)$ Woodbury SMW low-rank solver ($K \le 6$) |
| `tactical_antijam_aggressive` | Contested / Tactical RF | `hybrid_fcme_fast_mvdr` | 2 PRBs | Tight 2-PRB subbands + aggressive FCME ($P_{FA}=0.005$) + LLR excision |
| `single_rx_fcme_fallback` | 1-Rx SDR / B210 | `fcme_excision` | 4 PRBs | Pure frequency-domain FCME soft-excision (no multi-antenna array needed) |
| `baseline_ab_benchmark` | Any Cell | `conventional_mmse` | 4 PRBs | Live OTA A/B comparison against conventional MRC / scalar MMSE |

### 6.2 Staged Production Rollout (Load → Validate → Shadow → Activate)

```bash
# Dry-run preview (no live DU required):
python3 dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py \
  --dry-run deploy --profile commercial_macro_4rx

# Live staged deployment into SHADOW first for canary telemetry check:
python3 dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  deploy --profile commercial_macro_4rx --shadow-only

# Activate live traffic handling:
python3 dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  deploy --profile commercial_macro_4rx
```

### 6.3 Zero-Downtime Live Algorithm Hot-Swap

Switch algorithms on a live cell with attached UEs without restarting the DU or dropping RRC sessions:

```bash
python3 dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  hotswap --instance <INSTANCE_ID> --mode hybrid_fcme_fast_mvdr --shrinkage oas
```

### 6.4 Instant Zero-Drop Rollback to Conventional OCUDU PHY

```bash
python3 dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py \
  --socket /run/ocudu/dapp-management.sock \
  rollback --instance <INSTANCE_ID> --expected-generation <GEN> --unload
```

---

## 7. Optional GPU-Resident CUDA Deployment

On GPU-accelerated DU hosts (NVIDIA L4 / RTX 3070+ / A100 / GH200 running OCUDU WG1+WG2 CUDA L1):

```bash
cmake -S dapps/beam-nulling-irc -B build-beam-nulling-cuda -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_PREFIX_PATH=/opt/ocudu \
  -DBEAM_NULLING_ENABLE_CUDA=ON \
  -DCMAKE_CUDA_ARCHITECTURES=native
cmake --build build-beam-nulling-cuda -j
```

The CUDA kernels in `dapps/beam-nulling-irc/src/beam_nulling_irc_cuda.cu` execute asynchronously on OCUDU's inherited `invocation.execution_stream` with zero host-to-device or device-to-host copies, achieving `< 20 µs` per-slot execution even at 100 MHz (273 PRBs).

---

## 8. Troubleshooting

| Symptom | Cause | Resolution |
| :--- | :--- | :--- |
| `OCUDU_DAPP_CONFLICT_V1` on `set-config` | Stale `expected_generation` in optimistic CAS | Run `ocudu-dappctl inventory` or `get-config` to read the latest generation |
| `invalid Class-A PUSCH admission profile` | Manifest `max_layers` differs from module profile | Ensure `make_pusch_profile(...)` matches `-DMAX_LAYERS=...` in `CMakeLists.txt` |
| `signature verification failed` at DU boot | Modified `.so`/`.manifest.json` or missing `.sig.json` | Re-sign with `ocudu-dapp-package sign` with incremented `--package-sequence` and update trust store |
| Elevated CPU latency in Debug build | Unoptimized `-O0` build (~10–20× slower) | Always build with `-DCMAKE_BUILD_TYPE=Release` (`-O3 -march=x86-64-v3`) |
| `package_signature_mode: required` fails in lab without keys | Trust store absent | Either run `make dapp-bootstrap` to generate dev keys/trust store, or set `allow_unsigned` + `minimum_trust_policy_epoch: 0` for lab-only testing |
