#!/usr/bin/env bash
# PC2 (IAB-Node) backhaul routing setup:
# Waits for Duranta IAB-MT to bring up oaibap0 (10.53.3.x/24) + Control UDS, then installs
# /32 host routes to PC1 CU-CP (10.53.1.10) and CU-UP (10.53.2.11) via 10.53.3.1 dev oaibap0.
# Keeps PC2's default gateway / Ethernet / SSH traffic completely untouched.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

TIMEOUT_S="${1:-60}"
require_root
load_ota_env

echo "[pc2-routes] Waiting up to ${TIMEOUT_S}s for oaibap0 (10.53.3.x) and ${IAB_IPC_UDS_PATH}..."
IAB_IP=""
for _ in $(seq 1 "$(( TIMEOUT_S * 2 ))"); do
    if ip -o link show dev oaibap0 2>/dev/null | grep -q "UP" && [[ -S "${IAB_IPC_UDS_PATH}" ]]; then
        IAB_IP="$(ip -4 -o addr show dev oaibap0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | grep -E "^${DONOR_BAP_POOL_PREFIX//./\\.}[0-9]+$" | head -n 1 || true)"
        if [[ -n "${IAB_IP}" ]]; then
            break
        fi
    fi
    sleep 0.5
done

if [[ -z "${IAB_IP}" ]]; then
    echo "ERROR: Timed out waiting for oaibap0 (${DONOR_BAP_POOL_PREFIX}x) and ${IAB_IPC_UDS_PATH}." >&2
    echo "Make sure PC2 IAB-MT ('sudo make pc2-mt') is running and attached to PC1 Donor-DU." >&2
    exit 1
fi

if [[ "${IAB_IP}" == "${DONOR_BAP_TUN_IP}" ]]; then
    echo "ERROR: oaibap0 received Donor TUN IP ${DONOR_BAP_TUN_IP} (IP collision)." >&2
    exit 1
fi

sysctl -w \
    net.ipv4.conf.all.rp_filter=0 \
    net.ipv4.conf.default.rp_filter=0 \
    net.ipv4.conf.oaibap0.rp_filter=0 >/dev/null

ip route replace "${DONOR_CU_CP_IP}/32" via "${DONOR_BAP_TUN_IP}" dev oaibap0 src "${IAB_IP}"
ip route replace "${DONOR_CU_UP_F1U_IP}/32" via "${DONOR_BAP_TUN_IP}" dev oaibap0 src "${IAB_IP}"

echo "[pc2-routes] Installed /32 backhaul host routes via oaibap0 (local IP=${IAB_IP}):"
ip route get "${DONOR_CU_CP_IP}"
ip route get "${DONOR_CU_UP_F1U_IP}"
