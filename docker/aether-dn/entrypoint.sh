#!/usr/bin/env bash
set -euo pipefail

echo "[aether-dn] Checking Linux kernel SCTP support..."
if ! checksctp >/dev/null 2>&1; then
    echo "========================================================================"
    echo "ERROR: Linux kernel SCTP (CONFIG_IP_SCTP) is NOT enabled!"
    echo "Aether AMF and OCUDU CU-CP/CU-UP/DU require SCTP for NGAP, E1AP, F1AP."
    echo "On Windows 11 + WSL2, build and install the custom SCTP kernel using:"
    echo "  scripts/build-wsl2-sctp-kernel.sh"
    echo "  scripts/install-wslconfig.ps1"
    echo "========================================================================"
    exit 1
fi
echo "[aether-dn] SCTP support verified."

UE_POOL="${UE_POOL:-10.45.0.0/16}"
IMS_UE_POOL="${IMS_UE_POOL:-10.46.0.0/16}"
UPF_CORE_IP="${UPF_CORE_IP:-10.53.20.3}"

# Route return traffic for internet & IMS UE IP pools back to BESS-UPF's N6 (core) interface
ip route replace "${UE_POOL}" via "${UPF_CORE_IP}"
ip route replace "${IMS_UE_POOL}" via "${UPF_CORE_IP}"

# Enable NAT masquerade for UE traffic egressing beyond N6 (optional internet reachability)
iptables -t nat -C POSTROUTING -s "${UE_POOL}" -j MASQUERADE 2>/dev/null || \
    iptables -t nat -A POSTROUTING -s "${UE_POOL}" -j MASQUERADE
iptables -t nat -C POSTROUTING -s "${IMS_UE_POOL}" -j MASQUERADE 2>/dev/null || \
    iptables -t nat -A POSTROUTING -s "${IMS_UE_POOL}" -j MASQUERADE

echo "[aether-dn] N6 Data Network ready (IP=$(hostname -I | awk '{print $1}'), routes ${UE_POOL}, ${IMS_UE_POOL} via ${UPF_CORE_IP})."
exec sleep infinity
