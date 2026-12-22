#!/usr/bin/env bash
# PC1 (Donor) bare-metal host networking setup:
#   - Creates dummy interface iab-ran0 hosting Open5GS + CU-CP + CU-UP + Donor-DU IPs
#   - Creates ogstun (10.45.0.1/16) for Open5GS UPF + NAT masquerade + FORWARD rules
#   - Enables ip_forward=1 and rp_filter=0 so ocudubap0 <-> CU-CP/CU-UP routing works natively
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

require_root
load_ota_env

DUMMY_IFACE="iab-ran0"
UE_SUBNET="${UPF_UE_GATEWAY_IP%.*.*}.0.0/16"

if [[ "${1:-}" == "--teardown" ]]; then
    echo "[pc1-net] Tearing down ${DUMMY_IFACE}, ogstun, and policy routing rules..."
    ip rule del pref 100 to "${UE_SUBNET}" lookup main 2>/dev/null || true
    ip link del "${DUMMY_IFACE}" 2>/dev/null || true
    ip link del ogstun 2>/dev/null || true
    echo "[pc1-net] Teardown complete."
    exit 0
fi

echo "[pc1-net] Configuring dummy RAN/Core transport interface '${DUMMY_IFACE}'..."
if ! ip link show "${DUMMY_IFACE}" >/dev/null 2>&1; then
    ip link add "${DUMMY_IFACE}" type dummy
fi
ip link set "${DUMMY_IFACE}" up

# Assign synchronized Open5GS + OCUDU Donor service IPs (non-overlapping with host LAN)
ip addr replace "${DONOR_AMF_IP}/24" dev "${DUMMY_IFACE}"
ip addr replace "${DONOR_CU_CP_IP}/32" dev "${DUMMY_IFACE}"
ip addr replace "${DONOR_CU_UP_E1_IP}/32" dev "${DUMMY_IFACE}"
ip addr replace "${DONOR_DU_F1C_IP}/32" dev "${DUMMY_IFACE}"
ip addr replace "${DONOR_CU_UP_F1U_IP}/24" dev "${DUMMY_IFACE}"
ip addr replace "${DONOR_DU_F1U_IP}/32" dev "${DUMMY_IFACE}"

echo "[pc1-net] Configuring Open5GS UPF TUN interface 'ogstun' (${UPF_UE_GATEWAY_IP}/16)..."
if ! ip link show ogstun >/dev/null 2>&1; then
    ip tuntap add name ogstun mode tun
fi
ip addr replace "${UPF_UE_GATEWAY_IP}/16" dev ogstun
ip link set ogstun up

echo "[pc1-net] Applying IPv4 forwarding, rp_filter=0, and NAT/FORWARD rules..."
sysctl -w \
    net.ipv4.ip_forward=1 \
    net.ipv4.conf.all.rp_filter=0 \
    net.ipv4.conf.default.rp_filter=0 \
    "net.ipv4.conf.${DUMMY_IFACE}.rp_filter=0" \
    net.ipv4.conf.ogstun.rp_filter=0 >/dev/null

# Ensure UE subnet (10.45.0.0/16) routes to ogstun via 'main' even if MicroK8s/Calico
# has a custom policy routing table (e.g. table 1045) intercepting 10.45.0.0/16.
ip route replace "${UE_SUBNET}" dev ogstun src "${UPF_UE_GATEWAY_IP}"
if ! ip rule show | grep -qE "^100:.*to ${UE_SUBNET//./\\.} lookup main"; then
    ip rule add pref 100 to "${UE_SUBNET}" lookup main
fi

iptables -t nat -C POSTROUTING -s "${UE_SUBNET}" ! -o ogstun -j MASQUERADE 2>/dev/null || \
    iptables -t nat -A POSTROUTING -s "${UE_SUBNET}" ! -o ogstun -j MASQUERADE
iptables -C FORWARD -i ogstun -j ACCEPT 2>/dev/null || iptables -A FORWARD -i ogstun -j ACCEPT
iptables -C FORWARD -o ogstun -j ACCEPT 2>/dev/null || iptables -A FORWARD -o ogstun -j ACCEPT
iptables -C FORWARD -i "${DONOR_BAP_TUN_IFACE}" -j ACCEPT 2>/dev/null || iptables -A FORWARD -i "${DONOR_BAP_TUN_IFACE}" -j ACCEPT
iptables -C FORWARD -o "${DONOR_BAP_TUN_IFACE}" -j ACCEPT 2>/dev/null || iptables -A FORWARD -o "${DONOR_BAP_TUN_IFACE}" -j ACCEPT

echo "[pc1-net] PC1 host network ready:"
ip -4 -br addr show dev "${DUMMY_IFACE}"
ip -4 -br addr show dev ogstun
