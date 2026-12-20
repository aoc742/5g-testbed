#!/usr/bin/env bash
# Shared paths and helpers for the 3-PC bare-metal Ubuntu 24.04 USRP B210 IAB workflow.

OTA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "${OTA_DIR}/.." && pwd)"
SRC_DIR="${REPO_ROOT}/src"
BUILD_DIR="${OTA_DIR}/build"
RUNTIME_DIR="${OTA_DIR}/runtime"
RUNTIME_CONFIG_DIR="${RUNTIME_DIR}/configs"
LOG_DIR="${OTA_DIR}/logs"
PCAP_DIR="${OTA_DIR}/pcaps"

load_ota_env() {
    local env_file="${OTA_DIR}/.env"
    if [[ ! -f "${env_file}" ]]; then
        env_file="${OTA_DIR}/.env.example"
        echo "[ota] NOTE: ${OTA_DIR}/.env not found; using defaults from .env.example (run 'make env' to customize)." >&2
    fi
    set -a
    # shellcheck disable=SC1090
    source "${env_file}"
    set +a

    if [[ "${BUILD_JOBS:-auto}" == "auto" ]]; then
        local cpus
        cpus="$(nproc 2>/dev/null || echo 4)"
        if (( cpus > 1 )); then
            BUILD_JOBS="$(( cpus - 1 ))"
        else
            BUILD_JOBS="1"
        fi
    fi
}

require_root() {
    if [[ "${EUID}" -ne 0 ]]; then
        echo "ERROR: This script requires root privileges (NET_ADMIN / SYS_NICE / system config). Re-run with sudo." >&2
        exit 1
    fi
}

ensure_runtime_dirs() {
    mkdir -p \
        "${RUNTIME_CONFIG_DIR}/open5gs" \
        "${RUNTIME_CONFIG_DIR}/ocudu" \
        "${RUNTIME_CONFIG_DIR}/duranta" \
        "${LOG_DIR}/open5gs" \
        "${LOG_DIR}/ocudu" \
        "${LOG_DIR}/duranta" \
        "${PCAP_DIR}"
}

render_ota_configs() {
    local role_arg="${1:-all}"
    python3 "${OTA_DIR}/scripts/render-configs.py" --role "${role_arg}"
}
