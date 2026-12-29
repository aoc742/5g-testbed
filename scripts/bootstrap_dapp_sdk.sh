#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause-Clear
# One-command bootstrap: DeepSig OCUDU dApp Platform + SDK + Commercial Beam Nulling & IRC dApp
#
# Runs inside the ocudu-dapp-dev:ubuntu24.04 container (or natively if dependencies are installed).
# Usage:
#   ./scripts/bootstrap_dapp_sdk.sh              # Build SDK + dApps + contract gates + benchmarks
#   ./scripts/bootstrap_dapp_sdk.sh --skip-sdk   # Rebuild only our dApps + run tests & benchmarks

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SKIP_SDK=0
for arg in "$@"; do
  if [[ "${arg}" == "--skip-sdk" ]]; then
    SKIP_SDK=1
  fi
done

PLATFORM_REPO="https://gitlab.com/ocudu/work_groups/wg2_ai_ran/ocudu-dapp-platform.git"
SDK_REPO="https://gitlab.com/ocudu/work_groups/wg2_ai_ran/ocudu-dapp-sdk.git"

# 1. Clone DeepSig OCUDU dApp Platform & SDK if not already present (into gitignored src/)
if [[ ! -f /.dockerenv ]]; then
  mkdir -p "${ROOT_DIR}/src"
  if [[ ! -d "${ROOT_DIR}/src/ocudu-dapp-platform/.git" ]]; then
    echo "[1/7] Cloning DeepSig OCUDU dApp Platform..."
    git clone --depth 1 "${PLATFORM_REPO}" "${ROOT_DIR}/src/ocudu-dapp-platform"
  fi
  git -C "${ROOT_DIR}/src/ocudu-dapp-platform" submodule update --init --depth 1 third_party/asn1c

  if [[ ! -d "${ROOT_DIR}/src/ocudu-dapp-sdk/.git" ]]; then
    echo "[1/7] Cloning DeepSig OCUDU dApp SDK..."
    git clone --depth 1 "${SDK_REPO}" "${ROOT_DIR}/src/ocudu-dapp-sdk"
  fi
fi

# 2. Ensure Docker toolchain image exists when running on host
if [[ ! -f /.dockerenv ]]; then
  if ! docker image inspect ocudu-dapp-dev:ubuntu24.04 >/dev/null 2>&1; then
    echo "[2/7] Building ocudu-dapp-dev:ubuntu24.04 Docker image..."
    docker build -t ocudu-dapp-dev:ubuntu24.04 -f "${ROOT_DIR}/docker/ocudu-dapp/Dockerfile" "${ROOT_DIR}"
  fi
  echo "[2/7] Running build & verification inside ocudu-dapp-dev:ubuntu24.04..."
  exec docker run --rm \
    -v "${ROOT_DIR}:/workspace" \
    -v ocudu-dapp-ccache:/root/.cache/ccache \
    -e CCACHE_DIR=/root/.cache/ccache \
    ocudu-dapp-dev:ubuntu24.04 \
    bash /workspace/scripts/bootstrap_dapp_sdk.sh "$@"
fi

# Inside container: configure safe directory from /tmp so worktree .git pointers don't interfere
(cd /tmp && git config --global --add safe.directory '*') || true

# === Inside container ===
SYSROOT="/workspace/src/dapp-sysroot"
JOBS="$(nproc)"

if [[ "${SKIP_SDK}" -eq 0 ]]; then
  echo "[3/7] Building & installing DeepSig OCUDUDAppSDK (platform runtime + E3 + CLI tools)..."
  cmake -S /workspace/src/ocudu-dapp-platform -B /workspace/src/build-platform -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
    -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
    -DBUILD_TESTING=OFF \
    -DENABLE_DAPP=ON \
    -DENABLE_E3=ON \
    -DENABLE_E3_ASN1_CODEC=ON \
    -DENABLE_UHD=OFF -DENABLE_DPDK=OFF -DENABLE_ZEROMQ=OFF \
    -DENABLE_MKL=OFF -DENABLE_ARMPL=OFF -DENABLE_PLUGINS=OFF -DENABLE_CUDA=OFF
  cmake --build /workspace/src/build-platform -j"${JOBS}" --target \
    ocudu_dapp_management ocudu_dapp_e3sm_asn1 ocudu_dapp_e3_codec ocudu_dapp_e3_client ocudu_dapp_e3ap_codec \
    ocudu-dappctl ocudu-dapp-package ocudu-dapp-preflight ocudu-pusch-replay
  cmake --install /workspace/src/build-platform --prefix "${SYSROOT}" --component dapp_sdk

  echo "[4/7] Building & installing DeepSig OCUDUDapp SDK..."
  cmake -S /workspace/src/ocudu-dapp-sdk -B /workspace/src/build-sdk -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
    -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
    -DCMAKE_PREFIX_PATH="${SYSROOT}" \
    -DOCUDU_DAPP_BUILD_CUDA_EXAMPLES=OFF \
    -DOCUDU_DAPP_BUILD_PYTHON_CLASS_C=OFF \
    -DOCUDU_DAPP_REF_EXTRAS=OFF \
    -DBUILD_TESTING=ON
  cmake --build /workspace/src/build-sdk -j"${JOBS}"
  cmake --install /workspace/src/build-sdk --prefix "${SYSROOT}"
  cp -f /workspace/src/build-sdk/module_contract_test "${SYSROOT}/bin/module_contract_test"
fi

echo "[5/7] Building Commercial Beam Nulling & IRC dApps (out-of-tree against OCUDUDapp)..."
cmake -S /workspace/dapps/beam-nulling-irc -B /workspace/src/build-beam-nulling -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
  -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
  -DCMAKE_PREFIX_PATH="${SYSROOT}" \
  -DOCUDU_DAPP_MANIFEST_SCRIPT=/workspace/src/ocudu-dapp-sdk/cmake/write_package_manifest.cmake
cmake --build /workspace/src/build-beam-nulling -j"${JOBS}"

CATALOG="/workspace/src/build-beam-nulling/catalog"
echo "[6/7] Running DeepSig OCUDU ABI Contract, Preflight, and Ed25519 Package Signing Gates..."

# ABI Contract Test (DeepSig official gate)
"${SYSROOT}/bin/module_contract_test" \
  "${CATALOG}/beam_nulling_irc_cpu.so" 0x00010004 1 1 \
  org.ocudu.commercial.beam-nulling-irc.cpu "OCUDU Commercial AI-RAN" 1

"${SYSROOT}/bin/module_contract_test" \
  "${CATALOG}/fcme_spectrum_guardian_cpu.so" 0x00010001 3 3 \
  org.ocudu.commercial.fcme-spectrum-guardian.cpu "OCUDU Commercial AI-RAN" 1

# Sign packages with ECDSA P-256, build operator trust policy, and run fail-closed inspect gate
KEYS_DIR="/workspace/src/build-beam-nulling/dev-keys"
mkdir -p "${KEYS_DIR}"
if [[ ! -f "${KEYS_DIR}/vendor-p256.key" ]]; then
  "${SYSROOT}/bin/ocudu-dapp-package" keygen \
    --private-key "${KEYS_DIR}/vendor-p256.key" \
    --public-key "${KEYS_DIR}/vendor-p256.pub"
fi
for manifest in beam_nulling_irc_cpu.manifest.json fcme_spectrum_guardian_cpu.manifest.json; do
  rm -f "${CATALOG}/${manifest}.sig.json"
  "${SYSROOT}/bin/ocudu-dapp-package" sign \
    --catalog-root "${CATALOG}" \
    --manifest "${manifest}" \
    --private-key "${KEYS_DIR}/vendor-p256.key" \
    --package-sequence 1
done

TRUST_STORE="${KEYS_DIR}/dapp-trust-store.json"
rm -f "${TRUST_STORE}"
"${SYSROOT}/bin/ocudu-dapp-package" trust \
  --output "${TRUST_STORE}" \
  --policy-epoch 1 \
  --public-key "${KEYS_DIR}/vendor-p256.pub" \
  --package a94e1001-7c2b-4d8a-9f11-00000000b001:1 \
  --package a94e1002-7c2b-4d8a-9f11-00000000c001:1

for manifest in beam_nulling_irc_cpu.manifest.json fcme_spectrum_guardian_cpu.manifest.json; do
  "${SYSROOT}/bin/ocudu-dapp-package" inspect \
    --catalog-root "${CATALOG}" \
    --manifest "${manifest}" \
    --trust-store "${TRUST_STORE}" \
    --minimum-policy-epoch 1
done

echo "[7/7] Running Unit Tests & Commercial RF / Real-Time Latency Benchmarks..."
ctest --test-dir /workspace/src/build-beam-nulling --output-on-failure
/workspace/src/build-beam-nulling/beam_nulling_irc_bench /workspace/src/build-beam-nulling/bench_csv

echo "=== ALL BUILD, SIGNING, CONTRACT, UNIT, AND BENCHMARK GATES PASSED ==="
