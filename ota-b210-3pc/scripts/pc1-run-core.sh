#!/usr/bin/env bash
# PC1 (Donor) bare-metal Open5GS 5G SA Core launcher.
# Provisions BOTH test subscribers (IAB-MT + Access-UE) and starts all 11 Open5GS NFs
# using isolated runtime configs in ota-b210-3pc/runtime/configs/open5gs/ (PLMN 001/01).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

require_root
load_ota_env
ensure_runtime_dirs

if ! checksctp >/dev/null 2>&1; then
    echo "ERROR: Kernel SCTP not available (run: sudo modprobe sctp && checksctp)." >&2
    exit 1
fi

# Ensure PC1 dummy IPs and ogstun are configured
"${SCRIPT_DIR}/pc1-net-setup.sh"

# Render our amf.yaml, smf.yaml, upf.yaml
render_ota_configs donor

# Stop any stray systemd or prior Open5GS NFs so ports 7777/38412/2152 are clean
NFS=(
    open5gs-nrfd
    open5gs-scpd
    open5gs-ausfd
    open5gs-udmd
    open5gs-udrd
    open5gs-pcfd
    open5gs-bsfd
    open5gs-nssfd
    open5gs-amfd
    open5gs-smfd
    open5gs-upfd
)
for nf in "${NFS[@]}"; do
    systemctl stop "${nf}" 2>/dev/null || true
    pkill -TERM -x "${nf}" 2>/dev/null || true
done
sleep 0.5

# Ensure MongoDB is running
if ! mongosh --quiet --eval "db.runCommand({ ping: 1 })" >/dev/null 2>&1; then
    echo "[pc1-core] Starting MongoDB..."
    systemctl start mongod 2>/dev/null || \
        mongod --dbpath /var/lib/mongodb --logpath /var/log/mongodb/mongod.log --bind_ip 127.0.0.1 --fork
    for _ in $(seq 1 30); do
        if mongosh --quiet --eval "db.runCommand({ ping: 1 })" >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
fi

# Provision BOTH subscribers: PC2 IAB-MT + PC3 Access-UE
provision_imsi() {
    local imsi="$1"
    local label="$2"
    echo "[pc1-core] Provisioning subscriber ${label} (IMSI=${imsi}, APN=${UE_APN})..."
    if command -v open5gs-dbctl >/dev/null 2>&1; then
        open5gs-dbctl remove "${imsi}" >/dev/null 2>&1 || true
        open5gs-dbctl add_ue_with_apn "${imsi}" "${UE_KEY}" "${UE_OPC}" "${UE_APN}"
    else
        mongosh --quiet open5gs --eval "
            db.subscribers.deleteOne({ imsi: '${imsi}' });
            db.subscribers.insertOne({
                imsi: '${imsi}',
                subscribed_rau_tau_timer: 12,
                network_access_mode: 0,
                subscriber_status: 0,
                access_restriction_data: 32,
                slice: [{
                    sst: ${SST},
                    default_indicator: true,
                    session: [{
                        name: '${UE_APN}',
                        type: 3,
                        pcc_rule: [],
                        ambr: { uplink: { value: 1, unit: 3 }, downlink: { value: 1, unit: 3 } },
                        qos: { index: 9, arp: { priority_level: 8, pre_emption_capability: 1, pre_emption_vulnerability: 1 } }
                    }]
                }],
                ambr: { uplink: { value: 1, unit: 3 }, downlink: { value: 1, unit: 3 } },
                security: { k: '${UE_KEY}', amf: '8000', op: null, opc: '${UE_OPC}' },
                schema_version: 1,
                __v: 0
            });
        "
    fi
}

provision_imsi "${MT_IMSI}" "IAB-MT (PC2)"
provision_imsi "${ACCESS_UE_IMSI}" "Access-UE (PC3)"

# Prepare isolated runtime copies of stock Open5GS NF configs patched to PLMN 001/01
O5GS_CFG_DIR="${RUNTIME_CONFIG_DIR}/open5gs"
MCC="${PLMN:0:3}"
MNC="${PLMN:3}"
for cfg in nrf scp ausf udm udr pcf bsf nssf; do
    src_cfg="/etc/open5gs/${cfg}.yaml"
    dst_cfg="${O5GS_CFG_DIR}/${cfg}.yaml"
    if [[ ! -f "${src_cfg}" ]]; then
        echo "ERROR: Missing stock Open5GS config ${src_cfg}. Is open5gs installed?" >&2
        exit 1
    fi
    cp "${src_cfg}" "${dst_cfg}"
    sed -i -E \
        "s|(mcc:[[:space:]]*)[\"']?999[\"']?|\1${MCC}|g; s|(mnc:[[:space:]]*)[\"']?70[\"']?|\1${MNC}|g; s|/var/log/open5gs/${cfg}\.log|${LOG_DIR}/open5gs/${cfg}.log|g" \
        "${dst_cfg}"
done

PIDS=()
cleanup() {
    echo ""
    echo "[pc1-core] Shutting down Open5GS NFs..."
    for (( idx=${#PIDS[@]}-1; idx>=0; idx-- )); do
        kill -TERM "${PIDS[idx]}" 2>/dev/null || true
    done
    sleep 1
    for pid in "${PIDS[@]}"; do
        kill -KILL "${pid}" 2>/dev/null || true
    done
}
trap cleanup SIGINT SIGTERM EXIT

for nf in "${NFS[@]}"; do
    cfg_name="${nf#open5gs-}"
    cfg_name="${cfg_name%d}"
    cfg_path="${O5GS_CFG_DIR}/${cfg_name}.yaml"
    log_path="${LOG_DIR}/open5gs/${cfg_name}.log"
    : >"${log_path}"
    echo "[pc1-core] Starting ${nf} -c ${cfg_path}"
    "${nf}" -c "${cfg_path}" >>"${log_path}" 2>&1 &
    PIDS+=($!)
    sleep 0.4
done

echo "[pc1-core] Waiting for AMF (${DONOR_AMF_IP}:38412 SCTP) and UPF (${DONOR_AMF_IP}:2152 UDP)..."
for _ in $(seq 1 30); do
    if ss -Sln | grep -q "${DONOR_AMF_IP}:38412" && ss -uln | grep -q "${DONOR_AMF_IP}:2152"; then
        break
    fi
    sleep 0.5
done

if ! ss -Sln | grep -q "${DONOR_AMF_IP}:38412"; then
    echo "ERROR: Open5GS AMF did not bind ${DONOR_AMF_IP}:38412! Check ${LOG_DIR}/open5gs/amf.log" >&2
    exit 1
fi

echo "[pc1-core] Open5GS 5GC UP (AMF=${DONOR_AMF_IP}:38412, UPF=${DONOR_AMF_IP}:2152, ogstun=${UPF_UE_GATEWAY_IP}/16)."
echo "[pc1-core] Press Ctrl+C to stop Open5GS cleanly. Tailing AMF/SMF/UPF logs..."
tail -F "${LOG_DIR}/open5gs/amf.log" "${LOG_DIR}/open5gs/smf.log" "${LOG_DIR}/open5gs/upf.log"
