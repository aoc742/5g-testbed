#!/usr/bin/env bash
# PC1 (Donor) OCUDU split-RAN launcher: CU-CP + CU-UP + Donor-DU (USRP B210).
# Usage:
#   sudo ./scripts/pc1-run-donor.sh [all|cu-cp|cu-up|du]
# Default 'all' starts CU-CP -> CU-UP -> Donor-DU in strict dependency order and
# tears them down cleanly on Ctrl+C so logs and PCAPs flush properly.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

MODE="${1:-all}"
require_root
load_ota_env
ensure_runtime_dirs
render_ota_configs donor

OCUCP_BIN="${BUILD_DIR}/ocudu/apps/cu_cp/ocucp"
OCUUP_BIN="${BUILD_DIR}/ocudu/apps/cu_up/ocuup"
ODU_BIN="${BUILD_DIR}/ocudu/apps/du/odu"

CU_CP_CFG="${RUNTIME_CONFIG_DIR}/ocudu/cu_cp_donor.yml"
CU_UP_CFG="${RUNTIME_CONFIG_DIR}/ocudu/cu_up_donor.yml"
DU_CFG="${RUNTIME_CONFIG_DIR}/ocudu/du_donor_b210.yml"

for b in "${OCUCP_BIN}" "${OCUUP_BIN}" "${ODU_BIN}"; do
    if [[ ! -x "${b}" ]]; then
        echo "ERROR: Missing OCUDU binary ${b}. Run: make build-donor" >&2
        exit 1
    fi
done

case "${MODE}" in
    cu-cp)
        echo "[pc1-donor] Launching CU-CP: ${OCUCP_BIN} -c ${CU_CP_CFG}"
        exec stdbuf -oL -eL "${OCUCP_BIN}" -c "${CU_CP_CFG}"
        ;;
    cu-up)
        echo "[pc1-donor] Launching CU-UP: ${OCUUP_BIN} -c ${CU_UP_CFG}"
        exec stdbuf -oL -eL "${OCUUP_BIN}" -c "${CU_UP_CFG}"
        ;;
    du)
        echo "[pc1-donor] Launching Donor-DU (USRP B210): ${ODU_BIN} -c ${DU_CFG}"
        exec stdbuf -oL -eL "${ODU_BIN}" -c "${DU_CFG}"
        ;;
    all)
        ;;
    *)
        echo "Usage: sudo $0 [all|cu-cp|cu-up|du]" >&2
        exit 1
        ;;
esac

if ! ss -Sln | grep -q "${DONOR_AMF_IP}:38412"; then
    echo "ERROR: Open5GS AMF is not listening on ${DONOR_AMF_IP}:38412. Start 'sudo make pc1-core' first." >&2
    exit 1
fi

PIDS=()
cleanup() {
    echo ""
    echo "[pc1-donor] Stopping Donor RAN cleanly (DU -> CU-UP -> CU-CP) to flush logs/PCAPs..."
    for (( idx=${#PIDS[@]}-1; idx>=0; idx-- )); do
        local pid="${PIDS[idx]}"
        kill -TERM "${pid}" 2>/dev/null || true
        for _ in $(seq 1 20); do
            if ! kill -0 "${pid}" 2>/dev/null; then
                break
            fi
            sleep 0.4
        done
        kill -KILL "${pid}" 2>/dev/null || true
    done
}
trap cleanup SIGINT SIGTERM EXIT

wait_sctp_estab() {
    local label="$1"
    local endpoint="$2"
    local pid="$3"
    local timeout_s="${4:-30}"
    local i
    for (( i=0; i<timeout_s*2; i++ )); do
        if ! kill -0 "${pid}" 2>/dev/null; then
            echo "ERROR: ${label} exited prematurely! Check ${LOG_DIR}/ocudu/." >&2
            return 1
        fi
        if ss -Spn | grep -q "ESTAB.*${endpoint}"; then
            return 0
        fi
        sleep 0.5
    done
    echo "ERROR: Timed out waiting for ${label} SCTP ESTAB -> ${endpoint}" >&2
    return 1
}

echo "[pc1-donor] [1/3] Starting OCUDU Donor CU-CP..."
stdbuf -oL -eL "${OCUCP_BIN}" -c "${CU_CP_CFG}" >"${LOG_DIR}/ocudu/cu_cp_stdout.log" 2>&1 &
PID_CUCP=$!
PIDS+=("${PID_CUCP}")
wait_sctp_estab "CU-CP (N2)" "${DONOR_AMF_IP}:38412" "${PID_CUCP}" 30
echo "  OK: CU-CP N2/NGAP connected to Open5GS AMF (${DONOR_AMF_IP}:38412)."

echo "[pc1-donor] [2/3] Starting OCUDU Donor CU-UP..."
stdbuf -oL -eL "${OCUUP_BIN}" -c "${CU_UP_CFG}" >"${LOG_DIR}/ocudu/cu_up_stdout.log" 2>&1 &
PID_CUUP=$!
PIDS+=("${PID_CUUP}")
wait_sctp_estab "CU-UP (E1)" "${DONOR_CU_CP_IP}:38462" "${PID_CUUP}" 30
echo "  OK: CU-UP E1 connected to CU-CP (${DONOR_CU_CP_IP}:38462)."

echo "[pc1-donor] [3/3] Starting OCUDU Donor-DU (USRP B210, external 10 MHz + 1 PPS)..."
stdbuf -oL -eL "${ODU_BIN}" -c "${DU_CFG}" >"${LOG_DIR}/ocudu/du_donor_stdout.log" 2>&1 &
PID_DU=$!
PIDS+=("${PID_DU}")
wait_sctp_estab "Donor-DU (F1-C)" "${DONOR_CU_CP_IP}:38472" "${PID_DU}" 45

echo "[pc1-donor] Waiting for ${DONOR_BAP_TUN_IFACE} (${DONOR_BAP_TUN_IP}/24)..."
for _ in $(seq 1 40); do
    if ! kill -0 "${PID_DU}" 2>/dev/null; then
        echo "ERROR: Donor-DU exited prematurely! Last lines of du_donor_stdout.log:" >&2
        tail -n 30 "${LOG_DIR}/ocudu/du_donor_stdout.log" >&2 || true
        exit 1
    fi
    if ip -4 addr show dev "${DONOR_BAP_TUN_IFACE}" 2>/dev/null | grep -q "${DONOR_BAP_TUN_IP}/24"; then
        break
    fi
    sleep 0.5
done

if ! ip -4 addr show dev "${DONOR_BAP_TUN_IFACE}" 2>/dev/null | grep -q "${DONOR_BAP_TUN_IP}/24"; then
    echo "ERROR: ${DONOR_BAP_TUN_IFACE} did not come up with ${DONOR_BAP_TUN_IP}/24!" >&2
    exit 1
fi

sysctl -w \
    net.ipv4.ip_forward=1 \
    net.ipv4.conf.all.rp_filter=0 \
    net.ipv4.conf.default.rp_filter=0 \
    "net.ipv4.conf.${DONOR_BAP_TUN_IFACE}.rp_filter=0" >/dev/null

echo "========================================================================"
echo "[pc1-donor] DONOR RAN ACTIVE!"
echo "  CU-CP:    ${DONOR_CU_CP_IP} (N2/E1/F1-C)"
echo "  CU-UP:    ${DONOR_CU_UP_E1_IP} (E1/N3), ${DONOR_CU_UP_F1U_IP} (F1-U)"
echo "  Donor-DU: PCI=1, ARFCN=${DONOR_DL_ARFCN}, ${DONOR_BAP_TUN_IFACE}=${DONOR_BAP_TUN_IP}/24"
echo "  Logs:     ${LOG_DIR}/ocudu/"
echo "  PCAPs:    ${PCAP_DIR}/"
echo "  Press Ctrl+C to shut down cleanly and flush PCAPs."
echo "========================================================================"
tail -F "${LOG_DIR}/ocudu/du_donor_stdout.log" "${LOG_DIR}/ocudu/cu_cp_stdout.log"
