#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause-Clear
# Build, ABI contract test, ECDSA P-256 sign/inspect, unit test, and benchmark
# the Commercial Class-B PRB Blanking OCUDU dApp.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ ! -f /.dockerenv ]]; then
  if ! docker image inspect ocudu-dapp-dev:ubuntu24.04 >/dev/null 2>&1; then
    docker build -t ocudu-dapp-dev:ubuntu24.04 -f "${ROOT_DIR}/docker/ocudu-dapp/Dockerfile" "${ROOT_DIR}"
  fi
  # Ensure local sysroot exists (copy from sibling beam-nulling worktree if present, else run bootstrap_dapp_sdk.sh)
  if [[ ! -d "${ROOT_DIR}/src/dapp-sysroot/lib/cmake/OCUDUDapp" ]]; then
    SIBLING_SYSROOT="$(cd "${ROOT_DIR}/.." && pwd)/dapp-beam-nulling/src/dapp-sysroot"
    SIBLING_SDK="$(cd "${ROOT_DIR}/.." && pwd)/dapp-beam-nulling/src/ocudu-dapp-sdk"
    if [[ -d "${SIBLING_SYSROOT}/lib/cmake/OCUDUDapp" ]]; then
      echo "[0/4] Copying prebuilt DeepSig OCUDU dApp sysroot from sibling worktree..."
      rm -rf "${ROOT_DIR}/src/dapp-sysroot" "${ROOT_DIR}/src/ocudu-dapp-sdk"
      mkdir -p "${ROOT_DIR}/src/ocudu-dapp-sdk/cmake"
      cp -a "${SIBLING_SYSROOT}" "${ROOT_DIR}/src/dapp-sysroot"
      cp -a "${SIBLING_SDK}/cmake/write_package_manifest.cmake" "${ROOT_DIR}/src/ocudu-dapp-sdk/cmake/"
    else
      echo "[0/4] Bootstrapping DeepSig OCUDU dApp Platform & SDK..."
      bash "${ROOT_DIR}/scripts/bootstrap_dapp_sdk.sh"
    fi
  fi
  exec docker run --rm \
    -v "${ROOT_DIR}:/workspace" \
    -v ocudu-dapp-ccache:/root/.cache/ccache \
    -e CCACHE_DIR=/root/.cache/ccache \
    ocudu-dapp-dev:ubuntu24.04 \
    bash /workspace/scripts/build_prb_blanking_dapp.sh "$@"
fi

# === Inside container ===
SYSROOT="/workspace/src/dapp-sysroot"
BUILD_DIR="/workspace/src/build-prb-blanking"
CATALOG="${BUILD_DIR}/catalog"
JOBS="$(nproc)"

echo "[1/4] Building Class-B PRB Blanking dApp (out-of-tree against OCUDUDapp)..."
cmake -S /workspace/dapps/prb-blanking -B "${BUILD_DIR}" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
  -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
  -DCMAKE_PREFIX_PATH="${SYSROOT}" \
  -DOCUDU_DAPP_MANIFEST_SCRIPT=/workspace/src/ocudu-dapp-sdk/cmake/write_package_manifest.cmake
cmake --build "${BUILD_DIR}" -j"${JOBS}"

echo "[2/4] Running DeepSig Official Class-B ABI Contract Gate (module_contract_test)..."
"${SYSROOT}/bin/module_contract_test" \
  "${CATALOG}/prb_blanking_scheduler_cpu.so" 0x00010006 2 1 \
  org.ocudu.commercial.prb-blanking.cpu "OCUDU Commercial AI-RAN" 1

echo "[3/4] Running ECDSA P-256 Package Signing, Trust Store & Fail-Closed Inspect Gate..."
KEYS_DIR="${BUILD_DIR}/dev-keys"
mkdir -p "${KEYS_DIR}"
if [[ ! -f "${KEYS_DIR}/vendor-p256.key" ]]; then
  "${SYSROOT}/bin/ocudu-dapp-package" keygen \
    --private-key "${KEYS_DIR}/vendor-p256.key" \
    --public-key "${KEYS_DIR}/vendor-p256.pub"
fi
rm -f "${CATALOG}/prb_blanking_scheduler_cpu.manifest.json.sig.json"
"${SYSROOT}/bin/ocudu-dapp-package" sign \
  --catalog-root "${CATALOG}" \
  --manifest prb_blanking_scheduler_cpu.manifest.json \
  --private-key "${KEYS_DIR}/vendor-p256.key" \
  --package-sequence 1

TRUST_STORE="${KEYS_DIR}/dapp-trust-store.json"
rm -f "${TRUST_STORE}"
"${SYSROOT}/bin/ocudu-dapp-package" trust \
  --output "${TRUST_STORE}" \
  --policy-epoch 1 \
  --public-key "${KEYS_DIR}/vendor-p256.pub" \
  --package a94e1003-7c2b-4d8a-9f11-00000000d001:1

"${SYSROOT}/bin/ocudu-dapp-package" inspect \
  --catalog-root "${CATALOG}" \
  --manifest prb_blanking_scheduler_cpu.manifest.json \
  --trust-store "${TRUST_STORE}" \
  --minimum-policy-epoch 1

echo "[4/4] Running Unit Tests & Real-Time <100 us Class-B Benchmarks..."
ctest --test-dir "${BUILD_DIR}" --output-on-failure
"${BUILD_DIR}/prb_blanking_bench" "${BUILD_DIR}/bench_csv"

echo "=== ALL CLASS-B PRB BLANKING BUILD, CONTRACT, SIGNING, UNIT & BENCHMARK GATES PASSED ==="
