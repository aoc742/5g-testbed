#!/usr/bin/env bash
set -euo pipefail

CERT_ROOT="/certs"
mkdir -p "${CERT_ROOT}"

# Reuse existing CA if already generated
if [[ ! -f "${CERT_ROOT}/ca.crt" || ! -f "${CERT_ROOT}/ca.key" ]]; then
    echo "[aether-certs] Generating shared Aether 5GC Root CA..."
    openssl req -x509 -newkey rsa:2048 -nodes \
        -keyout "${CERT_ROOT}/ca.key" \
        -out "${CERT_ROOT}/ca.crt" \
        -days 3650 \
        -subj "/CN=aether-5gc-ca/O=Intel-Aether-SD-Core"
    chmod 0644 "${CERT_ROOT}/ca.crt"
    chmod 0600 "${CERT_ROOT}/ca.key"
fi

# Build combined CA bundle (system roots + Aether shared CA)
if [[ -f /etc/ssl/certs/ca-certificates.crt ]]; then
    cat /etc/ssl/certs/ca-certificates.crt "${CERT_ROOT}/ca.crt" > "${CERT_ROOT}/ca-bundle.crt"
else
    cp "${CERT_ROOT}/ca.crt" "${CERT_ROOT}/ca-bundle.crt"
fi
chmod 0644 "${CERT_ROOT}/ca-bundle.crt"

# Generate leaf certs for every Aether Control Plane NF
declare -A NF_IPS=(
    [webui]="10.53.10.3"
    [nrf]="10.53.10.5"
    [udr]="10.53.10.6"
    [udm]="10.53.10.7"
    [ausf]="10.53.10.8"
    [pcf]="10.53.10.9"
    [nssf]="10.53.10.10"
    [amf]="10.53.10.11"
    [smf]="10.53.10.12"
    [af]="10.53.10.13"
)

for nf in "${!NF_IPS[@]}"; do
    ip="${NF_IPS[$nf]}"
    nf_dir="${CERT_ROOT}/${nf}"
    mkdir -p "${nf_dir}"
    if [[ -f "${nf_dir}/tls.crt" && -f "${nf_dir}/tls.key" ]]; then
        continue
    fi
    echo "[aether-certs] Generating leaf cert for ${nf} (IP=${ip})..."
    ext_file="$(mktemp)"
    cat > "${ext_file}" <<EOF
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth,clientAuth
subjectAltName=DNS:${nf},DNS:aether-${nf},DNS:localhost,IP:${ip},IP:127.0.0.1
EOF
    openssl req -newkey rsa:2048 -nodes \
        -keyout "${nf_dir}/tls.key" \
        -out "${nf_dir}/tls.csr" \
        -subj "/CN=${nf}/O=Intel-Aether-SD-Core"
    openssl x509 -req -in "${nf_dir}/tls.csr" \
        -CA "${CERT_ROOT}/ca.crt" -CAkey "${CERT_ROOT}/ca.key" -CAcreateserial \
        -out "${nf_dir}/tls.crt" -days 3650 -extfile "${ext_file}"
    rm -f "${nf_dir}/tls.csr" "${ext_file}"
    # Readable by non-root UID 1000 inside omec-project containers
    chmod 0644 "${nf_dir}/tls.crt" "${nf_dir}/tls.key"
done

echo "[aether-certs] All SBI TLS certificates ready in ${CERT_ROOT}."
