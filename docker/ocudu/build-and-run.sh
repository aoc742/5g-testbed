#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="/workspace/ocudu"
BUILD_DIR="/workspace/ocudu-build"
ROLE="${OCUDU_ROLE:-cu_cp}"
CONFIG="${OCUDU_CONFIG:-/configs/cu_cp.yml}"
RUN_MODE="${RUN_MODE:-dev}"
JOBS="${BUILD_JOBS:-6}"

role_binary() {
    case "$1" in
        cu_cp) echo "${BUILD_DIR}/apps/cu_cp/ocucp" ;;
        cu_up) echo "${BUILD_DIR}/apps/cu_up/ocuup" ;;
        du)    echo "${BUILD_DIR}/apps/du/odu" ;;
        *)     echo "Unknown OCUDU_ROLE: $1" >&2; exit 1 ;;
    esac
}

do_configure() {
    if [[ ! -f "${SRC_DIR}/CMakeLists.txt" ]]; then
        echo "[ocudu] Source repo not found in ${SRC_DIR}. Run scripts/clone-repos.sh first."
        exit 1
    fi
    mkdir -p "${BUILD_DIR}"
    cmake -G Ninja \
        -S "${SRC_DIR}" \
        -B "${BUILD_DIR}" \
        -DCMAKE_BUILD_TYPE=RelWithDebInfo \
        -DCMAKE_C_COMPILER_LAUNCHER=ccache \
        -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
        -DENABLE_EXPORT=ON \
        -DENABLE_ZEROMQ=ON \
        -DBUILD_TESTS=OFF
}

do_build() {
    if [[ ! -f "${BUILD_DIR}/build.ninja" ]]; then
        do_configure
    fi
    echo "[ocudu] Building ocucp, ocuup, and odu with ${JOBS} jobs..."
    cmake --build "${BUILD_DIR}" --target ocucp ocuup odu -- -j"${JOBS}"
}

do_run() {
    local bin
    bin="$(role_binary "${ROLE}")"
    if [[ ! -x "${bin}" ]]; then
        echo "[ocudu:${ROLE}] Binary not built yet (${bin}). Run: ocudu-dev build"
        exit 1
    fi
    if ! checksctp >/dev/null 2>&1; then
        echo "[ocudu:${ROLE}] ERROR: SCTP not enabled in kernel (CONFIG_IP_SCTP)."
        exit 1
    fi
    mkdir -p /logs/ocudu /pcaps
    echo "[ocudu:${ROLE}] Launching ${bin} -c ${CONFIG}"
    exec "${bin}" -c "${CONFIG}"
}

case "${1:-entrypoint}" in
    configure)
        do_configure
        ;;
    build)
        do_build
        ;;
    run)
        do_run
        ;;
    entrypoint)
        if [[ "${RUN_MODE}" == "auto" ]]; then
            do_run
        else
            echo "[ocudu:${ROLE}] Container ready in DEV mode (idle)."
            echo "  Build all split binaries: docker exec -it ocudu-cu-cp ocudu-dev build"
            echo "  Run this component:       docker exec -it ocudu-${ROLE//_/-} ocudu-dev run"
            exec sleep infinity
        fi
        ;;
    *)
        exec "$@"
        ;;
esac
