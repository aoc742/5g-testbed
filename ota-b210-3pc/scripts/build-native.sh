#!/usr/bin/env bash
# Native Ubuntu 24.04 UHD builds into ota-b210-3pc/build/ (completely isolated from Docker/WSL2).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

ROLE=""
CLEAN=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --role)
            ROLE="${2:-}"
            shift 2
            ;;
        --clean)
            CLEAN=1
            shift
            ;;
        -h|--help)
            echo "Usage: $0 --role <donor|iab-node|access-ue> [--clean]"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

case "${ROLE}" in
    donor|iab-node|access-ue) ;;
    *)
        echo "ERROR: Must specify --role <donor|iab-node|access-ue>" >&2
        exit 1
        ;;
esac

load_ota_env
export CCACHE_DIR="${BUILD_DIR}/ccache"
mkdir -p "${CCACHE_DIR}"

build_ocudu() {
    local targets=("$@")
    local src="${SRC_DIR}/ocudu"
    local bdir="${BUILD_DIR}/ocudu"

    if [[ ! -f "${src}/CMakeLists.txt" ]]; then
        echo "ERROR: OCUDU source not found at ${src}. Run setup-host.sh first." >&2
        exit 1
    fi
    if [[ "${CLEAN}" -eq 1 ]]; then
        rm -rf "${bdir}"
    fi
    mkdir -p "${bdir}"

    if [[ ! -f "${bdir}/build.ninja" ]]; then
        echo "[build] Configuring OCUDU (UHD=ON, ZEROMQ=OFF, RelWithDebInfo) in ${bdir}..."
        cmake -G Ninja \
            -S "${src}" \
            -B "${bdir}" \
            -DCMAKE_BUILD_TYPE=RelWithDebInfo \
            -DCMAKE_C_COMPILER_LAUNCHER=ccache \
            -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
            -DENABLE_UHD=ON \
            -DENABLE_ZEROMQ=OFF \
            -DENABLE_EXPORT=ON \
            -DBUILD_TESTS=OFF
    fi

    if ! grep -q '^UHD_FOUND:INTERNAL=TRUE\|^UHD_LIBRARIES:' "${bdir}/CMakeCache.txt" 2>/dev/null; then
        echo "ERROR: CMake did not detect UHD (libuhd-dev) in ${bdir}/CMakeCache.txt!" >&2
        echo "Install libuhd-dev and re-run with --clean." >&2
        exit 1
    fi

    echo "[build] Building OCUDU target(s): ${targets[*]} (-j${BUILD_JOBS})..."
    cmake --build "${bdir}" --target "${targets[@]}" -- -j"${BUILD_JOBS}"
    echo "[build] OCUDU build complete."
}

build_duranta() {
    local src="${SRC_DIR}/openairinterface5g"
    local bdir="${BUILD_DIR}/duranta"

    if [[ ! -d "${src}/cmake_targets" ]]; then
        echo "ERROR: Duranta source not found at ${src}. Run setup-host.sh first." >&2
        exit 1
    fi
    if [[ "${CLEAN}" -eq 1 ]]; then
        rm -rf "${bdir}"
    fi
    mkdir -p "${bdir}"

    if [[ ! -f "${bdir}/build.ninja" ]]; then
        echo "[build] Configuring Duranta NR UE (OAI_USRP=ON, OAI_ZMQ=OFF, RelWithDebInfo) in ${bdir}..."
        cmake -G Ninja \
            -S "${src}" \
            -B "${bdir}" \
            -DCMAKE_BUILD_TYPE=RelWithDebInfo \
            -DOAI_USRP=ON \
            -DOAI_ZMQ=OFF \
            -DCMAKE_C_COMPILER_LAUNCHER=ccache \
            -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
    fi

    echo "[build] Building Duranta nr-uesoftmodem + oai_usrpdevif (-j${BUILD_JOBS})..."
    cmake --build "${bdir}" \
        --target nr-uesoftmodem oai_usrpdevif params_libconfig coding dfts params_yaml \
        -- -j"${BUILD_JOBS}"

    if [[ ! -f "${bdir}/liboai_usrpdevif.so" ]]; then
        echo "ERROR: liboai_usrpdevif.so missing in ${bdir} after build!" >&2
        exit 1
    fi
    echo "[build] Duranta UHD build complete (${bdir}/nr-uesoftmodem + liboai_usrpdevif.so)."
}

case "${ROLE}" in
    donor)
        build_ocudu ocucp ocuup odu
        ;;
    iab-node)
        build_ocudu odu
        build_duranta
        ;;
    access-ue)
        build_duranta
        ;;
esac
