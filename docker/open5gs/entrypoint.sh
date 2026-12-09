#!/usr/bin/env bash
set -euo pipefail

echo "[open5gs] Checking Linux kernel SCTP support..."
if ! checksctp >/dev/null 2>&1; then
    echo "========================================================================"
    echo "ERROR: Linux kernel SCTP (CONFIG_IP_SCTP) is NOT enabled!"
    echo "Open5GS AMF and OCUDU CU-CP/CU-UP/DU require SCTP for NGAP, E1AP, F1AP."
    echo "On Windows 11 + WSL2, build and install the custom SCTP kernel using:"
    echo "  scripts/build-wsl2-sctp-kernel.sh"
    echo "  scripts/install-wslconfig.ps1"
    echo "========================================================================"
    exit 1
fi
echo "[open5gs] SCTP support verified."

# Configure UPF TUN interface (ogstun) and NAT masquerade for UE internet access
if ! ip link show ogstun >/dev/null 2>&1; then
    ip tuntap add name ogstun mode tun
fi
ip addr replace 10.45.0.1/16 dev ogstun
ip link set ogstun up
iptables -t nat -C POSTROUTING -s 10.45.0.0/16 ! -o ogstun -j MASQUERADE 2>/dev/null || \
    iptables -t nat -A POSTROUTING -s 10.45.0.0/16 ! -o ogstun -j MASQUERADE

# Start MongoDB
mkdir -p /var/lib/mongodb /var/log/mongodb
mongod --dbpath /var/lib/mongodb --logpath /var/log/mongodb/mongod.log --bind_ip 127.0.0.1 --fork

echo "[open5gs] Waiting for MongoDB..."
for _ in $(seq 1 30); do
    if mongosh --quiet --eval "db.runCommand({ ping: 1 })" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

# Provision default test subscriber (idempotent)
UE_IMSI="${UE_IMSI:-001010123456780}"
UE_KEY="${UE_KEY:-00112233445566778899aabbccddeeff}"
UE_OPC="${UE_OPC:-63bfa50ee6523365ff14c1f45f88737d}"
UE_APN="${UE_APN:-internet}"

echo "[open5gs] Ensuring subscriber IMSI=${UE_IMSI} exists..."
if command -v open5gs-dbctl >/dev/null 2>&1; then
    open5gs-dbctl remove "${UE_IMSI}" >/dev/null 2>&1 || true
    open5gs-dbctl add_ue_with_apn "${UE_IMSI}" "${UE_KEY}" "${UE_OPC}" "${UE_APN}"
else
    mongosh --quiet open5gs --eval "
        db.subscribers.deleteOne({ imsi: '${UE_IMSI}' });
        db.subscribers.insertOne({
            imsi: '${UE_IMSI}',
            subscribed_rau_tau_timer: 12,
            network_access_mode: 0,
            subscriber_status: 0,
            access_restriction_data: 32,
            slice: [{
                sst: 1,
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

# Start 5G SA Core Network Functions (in dependency order)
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

PIDS=()
cleanup() {
    echo "[open5gs] Shutting down Open5GS NFs..."
    for pid in "${PIDS[@]}"; do
        kill "${pid}" 2>/dev/null || true
    done
    mongod --dbpath /var/lib/mongodb --shutdown 2>/dev/null || true
}
trap cleanup SIGTERM SIGINT

mkdir -p /logs/open5gs

# Align stock Open5GS NF configs (default PLMN 999/70) with workspace PLMN 001/01
for cfg in nrf scp ausf udm udr pcf bsf nssf; do
    if [[ -w "/etc/open5gs/${cfg}.yaml" ]]; then
        sed -i -E 's/(mcc:[[:space:]]*)["'\'']?999["'\'']?/\1001/g; s/(mnc:[[:space:]]*)["'\'']?70["'\'']?/\101/g' \
            "/etc/open5gs/${cfg}.yaml"
    fi
done

for nf in "${NFS[@]}"; do
    cfg_name="${nf#open5gs-}"
    cfg_name="${cfg_name%d}"
    echo "[open5gs] Starting ${nf} with /etc/open5gs/${cfg_name}.yaml"
    "${nf}" -c "/etc/open5gs/${cfg_name}.yaml" >"/logs/open5gs/${cfg_name}.log" 2>&1 &
    PIDS+=($!)
    sleep 0.5
done

echo "[open5gs] All 5G SA Core NFs started. AMF listening on 10.53.1.2:38412 (SCTP), UPF on 10.53.1.2:2152 (UDP)."
tail -F /logs/open5gs/amf.log /logs/open5gs/smf.log /logs/open5gs/upf.log
