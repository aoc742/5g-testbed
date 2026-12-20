#!/usr/bin/env bash
# PC2 (IAB-Node) Stage 2 launcher: OCUDU Hop-1 IAB-DU on 2nd USRP B210 (IAB_DU_USRP_SERIAL).
# Ensures oaibap0 + /run/iab-ipc/iab_ctrl.sock + /32 backhaul routes are active first, then
# launches odu (du_role: iab_du) so it attaches to Duranta IAB-MT's POSIX SHM rings, binds F1
# dynamically on oaibap0, completes F1Setup over wireless BAP, and activates access cell PCI=2.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

require_root
load_ota_env
ensure_runtime_dirs
render_ota_configs iab-node

ODU_BIN="${BUILD_DIR}/ocudu/apps/du/odu"
DU_CFG="${RUNTIME_CONFIG_DIR}/ocudu/du_iab_hop1_b210.yml"
STDOUT_LOG="${LOG_DIR}/ocudu/du_iab_hop1_stdout.log"

if [[ ! -x "${ODU_BIN}" ]]; then
    echo "ERROR: Missing OCUDU binary ${ODU_BIN}. Run: make build-iab-node" >&2
    exit 1
fi

# Ensure oaibap0 + /32 host routes are configured BEFORE odu receives MT_READY & sends F1 SCTP INIT
"${SCRIPT_DIR}/pc2-configure-routes.sh" 60

echo "========================================================================"
echo "[pc2-du] Starting OCUDU Hop-1 IAB-DU (USRP B210 serial=${IAB_DU_USRP_SERIAL})"
echo "  Config:  ${DU_CFG}"
echo "  IPC UDS: ${IAB_IPC_UDS_PATH}"
echo "  Cell:    PCI=2 (RF_MODE=${RF_MODE})"
echo "  Log:     ${LOG_DIR}/ocudu/du_iab_hop1.log"
echo "========================================================================"

set -o pipefail
stdbuf -oL -eL "${ODU_BIN}" -c "${DU_CFG}" 2>&1 | tee "${STDOUT_LOG}"
