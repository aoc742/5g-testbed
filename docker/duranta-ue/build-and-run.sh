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

    # Keep the OAI build tree inside the persistent Docker volume while referencing bind-mounted sources
    mkdir -p "${BUILD_DIR}"
    if [[ ! -L "${SRC_DIR}/cmake_targets/ran_build/build" ]]; then
        mkdir -p "${SRC_DIR}/cmake_targets/ran_build"
        rm -rf "${SRC_DIR}/cmake_targets/ran_build/build"
        ln -s "${BUILD_DIR}" "${SRC_DIR}/cmake_targets/ran_build/build"
    fi

    echo "[duranta-ue] Building nr-uesoftmodem and ZMQ device plugin (oai_zmqdevif) with ${JOBS} jobs..."
    cd "${SRC_DIR}/cmake_targets"
    # Use build_oai with --nrUE --ninja; pass -w NONE so it skips UHD/USRP and builds software/ZMQ drivers
    export CMAKE_C_COMPILER_LAUNCHER=ccache
    export CMAKE_CXX_COMPILER_LAUNCHER=ccache
    ./build_oai --nrUE --ninja -w NONE --build-lib oai_zmqdevif -j "${JOBS}" || \
    ./build_oai --nrUE --ninja -w NONE -j "${JOBS}"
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
        "${bin}" -O "${UE_CONFIG}" --sa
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
