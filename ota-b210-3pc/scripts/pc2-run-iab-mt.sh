#!/usr/bin/env bash
# PC2 (IAB-Node) Stage 1 launcher: Duranta IAB-MT on 1st USRP B210 (IAB_MT_USRP_SERIAL).
# Connects wirelessly to PC1 Donor-DU (PCI=1), creates oaibap0 (10.53.3.x/24), and exposes
# the Control UDS (/run/iab-ipc/iab_ctrl.sock) + POSIX SHM rings for colocated PC2 IAB-DU.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

require_root
load_ota_env
ensure_runtime_dirs
render_ota_configs iab-node

UE_BIN="${BUILD_DIR}/duranta/nr-uesoftmodem"
UE_CFG="${RUNTIME_CONFIG_DIR}/duranta/ue_iab_mt_b210.conf"
IPC_DIR="$(dirname "${IAB_IPC_UDS_PATH}")"
LOG_FILE="${LOG_DIR}/duranta/iab_mt.log"

if [[ ! -x "${UE_BIN}" ]]; then
    echo "ERROR: Missing Duranta binary ${UE_BIN}. Run: make build-iab-node" >&2
    exit 1
fi
if [[ ! -f "${BUILD_DIR}/duranta/liboai_usrpdevif.so" ]]; then
    echo "ERROR: Missing ${BUILD_DIR}/duranta/liboai_usrpdevif.so. Rebuild with OAI_USRP=ON." >&2
    exit 1
fi

mkdir -p "${IPC_DIR}"
chmod 0777 "${IPC_DIR}"
rm -f "${IAB_IPC_UDS_PATH}"
rm -f /dev/shm/iab_bap_*

sysctl -w \
    net.ipv4.conf.all.rp_filter=0 \
    net.ipv4.conf.default.rp_filter=0 >/dev/null

echo "========================================================================"
echo "[pc2-mt] Starting Duranta IAB-MT (USRP B210 serial=${IAB_MT_USRP_SERIAL})"
echo "  Config:  ${UE_CFG}"
echo "  IPC UDS: ${IAB_IPC_UDS_PATH}"
echo "  Log:     ${LOG_FILE}"
echo "  Target:  PC1 Donor-DU PCI=1 (ARFCN=${DONOR_DL_ARFCN}, ${DONOR_FREQ_HZ} Hz)"
echo "========================================================================"

cd "${BUILD_DIR}/duranta"
set -o pipefail
env LD_LIBRARY_PATH="${BUILD_DIR}/duranta:${LD_LIBRARY_PATH:-}" \
    stdbuf -oL -eL "${UE_BIN}" \
    -O "${UE_CFG}" \
    --iab-mt \
    --iab-ipc-uds "${IAB_IPC_UDS_PATH}" \
    2>&1 | tee "${LOG_FILE}"
