#!/usr/bin/env bash
# Wire 5G Core UPF (Open5GS or Aether DN) and all running 5G UE containers
# to reach the TAK Server container (10.53.25.10) strictly over the 5G NR user plane (oaitun_ue1).
set -euo pipefail

TAK_DN_NET="${TAK_DN_NET:-ocudu_tak_dn_net}"
TAK_SUBNET="${TAK_SUBNET:-10.53.25.0/24}"
TAK_SERVER_IP="${TAK_SERVER_IP:-10.53.25.10}"
UPF_TAK_IP="${UPF_TAK_IP:-10.53.25.2}"

echo "[tak-ue-route] Checking Docker network ${TAK_DN_NET}..."
if ! docker network inspect "${TAK_DN_NET}" >/dev/null 2>&1; then
    echo "ERROR: Docker network '${TAK_DN_NET}' not found. Start TAK Server first with 'make tak-server-up'." >&2
    exit 1
fi

# 1. Attach 5G Core N6 gateway container (open5gs or aether-dn) to ocudu_tak_dn_net
UPF_ATTACHED=0
for gw in open5gs aether-dn; do
    if docker ps --format '{{.Names}}' | grep -qx "${gw}"; then
        echo "[tak-ue-route] Found running 5GC N6 gateway container: ${gw}"
        if ! docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "${gw}" | grep -qw "${TAK_DN_NET}"; then
            docker network connect --ip "${UPF_TAK_IP}" "${TAK_DN_NET}" "${gw}"
            echo "[tak-ue-route] Connected ${gw} -> ${TAK_DN_NET} (${UPF_TAK_IP})"
        else
            echo "[tak-ue-route] ${gw} is already connected to ${TAK_DN_NET}"
        fi
        # Ensure NAT masquerade for UE pool 10.45.0.0/16 -> 10.53.25.0/24
        docker exec "${gw}" bash -lc \
            "iptables -t nat -C POSTROUTING -s 10.45.0.0/16 -d ${TAK_SUBNET} -j MASQUERADE 2>/dev/null || \
             iptables -t nat -A POSTROUTING -s 10.45.0.0/16 -d ${TAK_SUBNET} -j MASQUERADE" 2>/dev/null || true
        UPF_ATTACHED=1
        break
    fi
done

if [[ "${UPF_ATTACHED}" -eq 0 ]]; then
    echo "[tak-ue-route] WARNING: Neither 'open5gs' nor 'aether-dn' is currently running."
    echo "               Start the 5G core first, then re-run 'make ue-tak-route'."
fi

# 2. Configure 10.53.25.0/24 -> oaitun_ue1 route on every running UE container
UE_CONTAINERS=$(docker ps --format '{{.Names}}' | grep -E '^(duranta-ue|access-ue.*)$' || true)
if [[ -z "${UE_CONTAINERS}" ]]; then
    echo "[tak-ue-route] No running UE containers found (duranta-ue / access-ue*)."
    exit 0
fi

for ue in ${UE_CONTAINERS}; do
    if docker exec "${ue}" ip link show oaitun_ue1 >/dev/null 2>&1; then
        docker exec "${ue}" ip route replace "${TAK_SUBNET}" dev oaitun_ue1
        UE_IP=$(docker exec "${ue}" ip -4 -o addr show oaitun_ue1 | awk '{print $4}' | head -n1)
        echo "[tak-ue-route] ${ue} (${UE_IP}): routed ${TAK_SUBNET} -> oaitun_ue1"
        if docker exec "${ue}" bash -lc "timeout 2 bash -c 'cat </dev/null >/dev/tcp/${TAK_SERVER_IP}/8087'" 2>/dev/null; then
            echo "[tak-ue-route] ${ue}: VERIFIED TCP 5G reachability to TAK Server ${TAK_SERVER_IP}:8087!"
        else
            echo "[tak-ue-route] ${ue}: route installed (PDU session or UPF NAT check pending)."
        fi
    else
        echo "[tak-ue-route] ${ue}: oaitun_ue1 not yet up (start UE PDU session first, then re-run)."
    fi
done
