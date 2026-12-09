#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="/workspace/openairinterface5g"
BUILD_DIR="/workspace/duranta-build"
UE_CONFIG="${UE_CONFIG:-/configs/ue_zmq.conf}"
RUN_MODE="${RUN_MODE:-dev}"
JOBS="${BUILD_JOBS:-6}"

do_build() {
    if [[ ! -d "${SRC_DIR}/cmake_targets" ]]; then
        echo "[duranta-ue] Source repo not found in ${SRC_DIR}. Run scripts/clone-repos.sh first."
        exit 1
    fi

    mkdir -p "${BUILD_DIR}"

    echo "[duranta-ue] Building nr-uesoftmodem and ZMQ device plugin (oai_zmqdevif) with ${JOBS} jobs..."
    cmake -S "${SRC_DIR}" -B "${BUILD_DIR}" \
        -GNinja \
        -DCMAKE_BUILD_TYPE=RelWithDebInfo \
        -DOAI_ZMQ=ON \
        -DCMAKE_C_COMPILER_LAUNCHER=ccache \
        -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
    cmake --build "${BUILD_DIR}" \
        --target nr-uesoftmodem oai_zmqdevif params_libconfig coding dfts params_yaml \
        -j "${JOBS}"
}

do_run() {
    local bin="${BUILD_DIR}/nr-uesoftmodem"
    if [[ ! -x "${bin}" ]]; then
        echo "[duranta-ue] Binary not built yet (${bin}). Run: duranta-dev build"
        exit 1
    fi
    mkdir -p /logs/duranta /pcaps
    echo "[duranta-ue] Launching nr-uesoftmodem with ${UE_CONFIG}"
    cd "${BUILD_DIR}"
    exec env LD_LIBRARY_PATH="${BUILD_DIR}:${LD_LIBRARY_PATH:-}" \
        "${bin}" -O "${UE_CONFIG}"
}

case "${1:-entrypoint}" in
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
            echo "[duranta-ue] Container ready in DEV mode (idle)."
            echo "  Build UE + ZMQ plugin: docker exec -it duranta-ue duranta-dev build"
            echo "  Run Duranta NR UE:     docker exec -it duranta-ue duranta-dev run"
            exec sleep infinity
        fi
        ;;
    *)
        exec "$@"
        ;;
esac
