#!/usr/bin/env bash
# PC3 (Access-UE) Stage 3 launcher: Standard Duranta 5G NR UE on USRP B210.
# Attaches over Band n78 TDD RF to PC2 Hop-1 IAB-DU (PCI=2), relayed via IPC SHM & wireless BH
# back to PC1 Open5GS Core -> brings up oaitun_ue1 (10.45.x.x).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

require_root
load_ota_env
ensure_runtime_dirs
render_ota_configs access-ue

UE_BIN="${BUILD_DIR}/duranta/nr-uesoftmodem"
UE_CFG="${RUNTIME_CONFIG_DIR}/duranta/ue_access_b210.conf"
LOG_FILE="${LOG_DIR}/duranta/access_ue.log"

if [[ ! -x "${UE_BIN}" ]]; then
    echo "ERROR: Missing Duranta binary ${UE_BIN}. Run: make build-access-ue" >&2
    exit 1
fi
if [[ ! -f "${BUILD_DIR}/duranta/liboai_usrpdevif.so" ]]; then
    echo "ERROR: Missing ${BUILD_DIR}/duranta/liboai_usrpdevif.so. Rebuild with OAI_USRP=ON." >&2
    exit 1
fi

echo "========================================================================"
echo "[pc3-ue] Starting Duranta Access-UE (IMSI=${ACCESS_UE_IMSI}, RF_MODE=${RF_MODE})"
echo "  Config: ${UE_CFG}"
echo "  Log:    ${LOG_FILE}"
echo "  Target: PC2 IAB-DU PCI=2 -> relayed to PC1 UPF (${UPF_UE_GATEWAY_IP})"
echo "========================================================================"

cd "${BUILD_DIR}/duranta"
set -o pipefail
env LD_LIBRARY_PATH="${BUILD_DIR}/duranta:${LD_LIBRARY_PATH:-}" \
    stdbuf -oL -eL "${UE_BIN}" \
    -O "${UE_CFG}" \
    2>&1 | tee "${LOG_FILE}"
