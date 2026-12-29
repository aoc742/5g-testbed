#!/usr/bin/env bash
set -euo pipefail

ACCESS_IP="${UPF_ACCESS_IP:-10.53.1.3}"
CORE_IP="${UPF_CORE_IP:-10.53.20.3}"
CORE_GW="${UPF_CORE_GW:-10.53.20.2}"
PCSCF_IP="${UPF_PCSCF_IP:-10.53.20.20}"
IMS_DNS_IP="${UPF_IMS_DNS_IP:-10.53.20.10}"
CU_UP_IP="${CU_UP_N3_IP:-10.53.1.11}"

rename_iface_by_ip() {
    local target_ip="$1"
    local new_name="$2"
    local cur_name
    cur_name="$(ip -o -4 addr show | awk -v ip="${target_ip}/" '$4 ~ "^"ip {print $2; exit}')"
    if [[ -z "${cur_name}" ]]; then
        echo "[aether-upf] ERROR: No interface found with IP ${target_ip}" >&2
        ip -4 addr show >&2
        exit 1
    fi
    if [[ "${cur_name}" != "${new_name}" ]]; then
        echo "[aether-upf] Renaming interface ${cur_name} (${target_ip}) -> ${new_name}"
        ip link set dev "${cur_name}" down
        ip link set dev "${cur_name}" name "${new_name}"
        ip link set dev "${new_name}" up
    fi
}

# Deterministically name N3 (ran_net) as 'access' and N6 (aether_n6_net) as 'core'
rename_iface_by_ip "${ACCESS_IP}" "access"
rename_iface_by_ip "${CORE_IP}" "core"

# Keep Docker's default route on eth0 intact for CP/N4 if needed, and route N6 / external via core
ip route replace 10.53.20.0/24 dev core
ip route replace default via "${CORE_GW}" dev core metric 110

# Suppress kernel ICMP Port Unreachable for UDP 2152 (GTP-U is handled in userspace by BESS via af_packet)
if command -v iptables >/dev/null 2>&1; then
    iptables -C OUTPUT -p icmp --icmp-type port-unreachable -j DROP 2>/dev/null || \
        iptables -I OUTPUT -p icmp --icmp-type port-unreachable -j DROP
fi

# Prime ARP tables before BESS + routectl sync routes
ping -c 1 -W 1 "${CORE_GW}" >/dev/null 2>&1 || true
ping -c 1 -W 1 "${PCSCF_IP}" >/dev/null 2>&1 || true
ping -c 1 -W 1 "${IMS_DNS_IP}" >/dev/null 2>&1 || true

rm -f /tmp/bess-ready

# Launch BESS daemon without hugepages (-m 0) and VA IOVA mode (--iova=va) for AF_PACKET on WSL2/Docker
echo "[aether-upf] Starting bessd (-m 0 --iova=va -f --grpc_url=0.0.0.0:10514)..."
bessd -m 0 --iova=va -f --grpc_url=0.0.0.0:10514 &
BESS_PID=$!

cleanup() {
    echo "[aether-upf] Stopping bessd (PID=${BESS_PID})..."
    kill "${BESS_PID}" 2>/dev/null || true
    wait "${BESS_PID}" 2>/dev/null || true
}
trap cleanup SIGTERM SIGINT

# Wait for BESS gRPC server (:10514) and load up4.bess pipeline
echo "[aether-upf] Waiting for bessd gRPC on 127.0.0.1:10514..."
loaded=0
for _ in $(seq 1 40); do
    if ! kill -0 "${BESS_PID}" 2>/dev/null; then
        echo "[aether-upf] ERROR: bessd exited prematurely!" >&2
        exit 1
    fi
    if bessctl run /opt/bess/bessctl/conf/up4 >/tmp/bessctl-up4.log 2>&1; then
        loaded=1
        break
    fi
    sleep 1
done

if [[ "${loaded}" -ne 1 ]]; then
    echo "[aether-upf] ERROR: Failed to load up4.bess pipeline:" >&2
    cat /tmp/bessctl-up4.log >&2 || true
    exit 1
fi

echo "[aether-upf] BESS up4.bess pipeline loaded successfully."
touch /tmp/bess-ready

# Keep ARP neighbor cache warm for N6 gateway, IMS P-CSCF/DNS, and N3 CU-UP so routectl maintains valid L2 next-hops
(
    while kill -0 "${BESS_PID}" 2>/dev/null; do
        ping -c 1 -W 1 "${CORE_GW}" >/dev/null 2>&1 || true
        ping -c 1 -W 1 "${PCSCF_IP}" >/dev/null 2>&1 || true
        ping -c 1 -W 1 "${IMS_DNS_IP}" >/dev/null 2>&1 || true
        ping -c 1 -W 1 "${CU_UP_IP}" >/dev/null 2>&1 || true
        sleep 5
    done
) &

wait "${BESS_PID}"
