#!/usr/bin/env bash
# Stage 3 Verification (run on PC3 while PC1 Donor, PC2 IAB-MT + IAB-DU, and PC3 Access-UE run):
# Proves End-to-End 1-Hop IAB relaying over 4 USRP B210s:
#   PC3 Access-UE (PCI=2) -> RF -> PC2 IAB-DU -> IPC SHM -> PC2 IAB-MT -> RF -> PC1 Donor-DU
#   -> PC1 CU-CP / CU-UP -> PC1 Open5GS UPF (10.45.0.1)
# Usage: sudo ./scripts/verify-stage3-e2e-ue.sh [--skip-iperf]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

SKIP_IPERF=0
if [[ "${1:-}" == "--skip-iperf" ]]; then
    SKIP_IPERF=1
fi

require_root
load_ota_env

FAILS=0
pass() { echo "  [PASS] $*"; }
warn() { echo "  [WARN] $*"; }
fail() { echo "  [FAIL] $*" >&2; FAILS=$(( FAILS + 1 )); }

echo "========================================================================"
echo "Stage 3 Verification — PC3 Access-UE -> PC2 IAB-DU -> PC1 5G Core E2E"
echo "========================================================================"

UE_PID="$(pgrep -x nr-uesoftmodem | head -n 1 || true)"
if [[ -n "${UE_PID}" ]]; then
    pass "Duranta Access-UE running (pid=${UE_PID})"
else
    fail "nr-uesoftmodem is NOT running on PC3 (start 'sudo make pc3-ue' first)"
fi

# 1. CRITICAL: Verify Access-UE attached to PCI=2 (PC2 IAB-DU), NOT PCI=1 (PC1 Donor-DU)!
UE_LOG="${LOG_DIR}/duranta/access_ue.log"
if [[ -f "${UE_LOG}" ]]; then
    LAST_PCI_LINE="$(grep "Initial sync successful, PCI:" "${UE_LOG}" | tail -n 1 || true)"
    if echo "${LAST_PCI_LINE}" | grep -q "PCI: 2"; then
        pass "Access-UE synced to Hop-1 IAB-DU cell (PCI=2) — confirmed NOT directly attached to Donor-DU!"
    elif echo "${LAST_PCI_LINE}" | grep -q "PCI: 1"; then
        fail "RF ISOLATION ISSUE: Access-UE synced directly to PC1 Donor-DU (PCI=1) instead of PC2 IAB-DU (PCI=2)!"
        echo "  FIX: Increase physical RF isolation/attenuation between PC1 and PC3, OR switch to" >&2
        echo "       RF_MODE=outofband in .env on PC1/PC2/PC3 so IAB-DU + Access-UE use ARFCN 636628." >&2
    else
        warn "Could not confirm PCI in ${UE_LOG} (last sync line: '${LAST_PCI_LINE:-none}')"
    fi
else
    warn "Access-UE log not found at ${UE_LOG}"
fi

# 2. Verify oaitun_ue1 PDU session interface & 10.45.x.x IP
UE_IP=""
if ip -o link show dev oaitun_ue1 2>/dev/null | grep -q "UP"; then
    UE_IP="$(ip -4 -o addr show dev oaitun_ue1 | awk '{print $4}' | cut -d/ -f1 | head -n 1 || true)"
    if [[ "${UE_IP}" == 10.45.* ]]; then
        pass "PDU Session active: oaitun_ue1 UP with IPv4 ${UE_IP}"
    else
        fail "oaitun_ue1 UP but unexpected IPv4: '${UE_IP}' (expected 10.45.x.x)"
    fi
else
    fail "oaitun_ue1 interface is NOT UP (Access-UE PDU Session Establishment incomplete)"
fi

# 3. End-to-End ICMP Ping over wireless IAB hop to PC1 Open5GS UPF (10.45.0.1)
if [[ -n "${UE_IP}" ]]; then
    echo "  [INFO] Running 10-packet ICMP ping over oaitun_ue1 -> ${UPF_UE_GATEWAY_IP}..."
    if ping -I oaitun_ue1 -c 10 -W 3 "${UPF_UE_GATEWAY_IP}" | tee /tmp/stage3_ping.out; then
        if grep -Eq '\b0(\.0+)?% packet loss' /tmp/stage3_ping.out; then
            pass "End-to-End ICMP ping PASSED (10/10, 0% packet loss)"
        else
            fail "ICMP ping had packet loss (see output above)"
        fi
    else
        fail "End-to-End ICMP ping to ${UPF_UE_GATEWAY_IP} FAILED"
    fi
    rm -f /tmp/stage3_ping.out

    # 4. End-to-End iperf3 TCP & UDP (requires 'sudo make pc1-iperf-server' on PC1)
    if [[ "${SKIP_IPERF}" -eq 0 ]]; then
        if command -v iperf3 >/dev/null 2>&1; then
            echo "  [INFO] Running iperf3 TCP (-t 5) -> ${UPF_UE_GATEWAY_IP}:5201 (ensure 'make pc1-iperf-server' runs on PC1)..."
            if iperf3 -c "${UPF_UE_GATEWAY_IP}" -B "${UE_IP}" -p 5201 -t 5 --connect-timeout 3000; then
                pass "End-to-End iperf3 TCP PASSED over IAB wireless relay"
            else
                warn "iperf3 TCP failed — ensure 'sudo make pc1-iperf-server' is running on PC1 (or run with --skip-iperf)."
            fi

            echo "  [INFO] Running iperf3 UDP (-u -b 5M -t 5) -> ${UPF_UE_GATEWAY_IP}:5201..."
            if iperf3 -c "${UPF_UE_GATEWAY_IP}" -B "${UE_IP}" -p 5201 -u -b 5M -t 5 --connect-timeout 3000; then
                pass "End-to-End iperf3 UDP PASSED over IAB wireless relay"
            else
                warn "iperf3 UDP failed — ensure 'sudo make pc1-iperf-server' is running on PC1."
            fi
        else
            warn "iperf3 not installed on PC3; skipping throughput test."
        fi
    fi
fi

echo "========================================================================"
if (( FAILS == 0 )); then
    echo "STAGE 3 PASSED! Full 3-PC / 4-USRP-B210 IAB End-to-End relay verified!"
    exit 0
else
    echo "STAGE 3 FAILED (${FAILS} failure(s))." >&2
    exit 1
fi
