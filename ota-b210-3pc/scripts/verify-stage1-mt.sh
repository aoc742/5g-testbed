#!/usr/bin/env bash
# Stage 1 Verification (run on PC2 while PC1 Donor + PC2 IAB-MT are running):
# Proves IAB-MT attached over USRP B210 RF to PC1 Donor-DU (PCI=1), brought up oaibap0,
# suppressed oaitun_ue1 (IAB NAS separation), opened /run/iab-ipc/iab_ctrl.sock, and
# passes bidirectional L3 ping over wireless BAP to Donor-DU (10.53.3.1), CU-CP, and CU-UP.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

require_root
load_ota_env

FAILS=0
pass() { echo "  [PASS] $*"; }
warn() { echo "  [WARN] $*"; }
fail() { echo "  [FAIL] $*" >&2; FAILS=$(( FAILS + 1 )); }

echo "========================================================================"
echo "Stage 1 Verification — PC2 IAB-MT <-> PC1 Donor-DU over USRP B210 RF"
echo "========================================================================"

# 1. Process check
MT_PID="$(pgrep -x nr-uesoftmodem | head -n 1 || true)"
if [[ -n "${MT_PID}" ]]; then
    pass "Duranta IAB-MT running (pid=${MT_PID})"
else
    fail "nr-uesoftmodem is NOT running on PC2 (start 'sudo make pc2-mt' first)"
fi

# 2. PCI=1 initial sync check
MT_LOG="${LOG_DIR}/duranta/iab_mt.log"
if [[ -f "${MT_LOG}" ]]; then
    if grep -q "Initial sync successful, PCI: 1" "${MT_LOG}"; then
        pass "IAB-MT synced to Donor-DU cell (PCI=1)"
    else
        warn "Did not find 'Initial sync successful, PCI: 1' in ${MT_LOG} (check sync status)"
    fi
    for marker in "Configured BAP entity" "Assigned IP" "Added BH-RLC channel" "Created backhaul TUN interface oaibap0"; do
        if grep -q "${marker}" "${MT_LOG}"; then
            pass "IAB-MT log marker present: '${marker}'"
        else
            fail "Missing IAB-MT log marker: '${marker}' in ${MT_LOG}"
        fi
    done
else
    warn "IAB-MT log not found at ${MT_LOG}"
fi

# 3. oaibap0 IP & NAS separation check
if ip -o link show dev oaibap0 2>/dev/null | grep -q "UP"; then
    IAB_IP="$(ip -4 -o addr show dev oaibap0 | awk '{print $4}' | cut -d/ -f1 | head -n 1 || true)"
    if [[ -n "${IAB_IP}" && "${IAB_IP}" != "${DONOR_BAP_TUN_IP}" ]]; then
        pass "oaibap0 UP with assigned IAB TNL IPv4: ${IAB_IP}"
    else
        fail "oaibap0 missing valid 10.53.3.x IPv4 (got: '${IAB_IP}')"
    fi
else
    fail "oaibap0 interface is NOT UP"
    IAB_IP=""
fi

if ip link show dev oaitun_ue1 >/dev/null 2>&1; then
    fail "NAS separation violation: oaitun_ue1 exists on IAB-MT (expected oaibap0 only!)"
else
    pass "IAB NAS separation verified (no oaitun_ue1 on IAB-MT)"
fi

# 4. Control UDS check
if [[ -S "${IAB_IPC_UDS_PATH}" ]]; then
    pass "IAB IPC Control UDS active: ${IAB_IPC_UDS_PATH}"
else
    fail "Missing Control UDS socket: ${IAB_IPC_UDS_PATH}"
fi

# 5. Install / verify /32 backhaul host routes and test live RF BAP ping
if [[ -n "${IAB_IP}" && -S "${IAB_IPC_UDS_PATH}" ]]; then
    "${SCRIPT_DIR}/pc2-configure-routes.sh" 10

    for target_pair in \
        "Donor-DU BAP TUN:${DONOR_BAP_TUN_IP}" \
        "Donor CU-CP:${DONOR_CU_CP_IP}" \
        "Donor CU-UP:${DONOR_CU_UP_F1U_IP}"; do
        label="${target_pair%%:*}"
        ip_dst="${target_pair##*:}"
        if ping -I oaibap0 -c 5 -W 3 "${ip_dst}" >/tmp/stage1_ping.out 2>&1; then
            rtt="$(grep -E 'rtt|round-trip' /tmp/stage1_ping.out | tail -n 1 || true)"
            pass "Wireless BAP ICMP ping -> ${label} (${ip_dst}) PASSED (${rtt})"
        else
            fail "Wireless BAP ICMP ping -> ${label} (${ip_dst}) FAILED:"
            sed 's/^/    /' /tmp/stage1_ping.out >&2 || true
        fi
    done
    rm -f /tmp/stage1_ping.out
fi

# 6. Optional Stage 4 IPsec XFRM check
if [[ "${IAB_IPSEC_ENABLED:-false}" == "true" ]]; then
    if ip xfrm state | grep -q "rfc4106(gcm(aes))"; then
        pass "TS 33.501 IPsec XFRM rfc4106(gcm(aes)) SAs active on PC2"
    else
        fail "IAB_IPSEC_ENABLED=true but no rfc4106(gcm(aes)) SAs found in 'ip xfrm state'"
    fi
fi

echo "========================================================================"
if (( FAILS == 0 )); then
    echo "STAGE 1 PASSED! IAB-MT wireless backhaul to PC1 Donor is live."
    echo "Next: Launch PC2 IAB-DU ('sudo make pc2-du') and run 'sudo make verify-stage2'."
    exit 0
else
    echo "STAGE 1 FAILED (${FAILS} failure(s))." >&2
    exit 1
fi
