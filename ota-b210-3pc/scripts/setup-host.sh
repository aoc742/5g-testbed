#!/usr/bin/env bash
# Native Ubuntu 24.04 host provisioning for the 3-PC USRP B210 IAB OTA testbed.
# Installs ONLY the dependencies and clones ONLY the repositories needed for the chosen role:
#   --role donor     (PC1: Open5GS + MongoDB + UHD + OCUDU CU-CP/CU-UP/Donor-DU)
#   --role iab-node  (PC2: UHD + Duranta IAB-MT + OCUDU IAB-DU)
#   --role access-ue (PC3: UHD + Duranta Access-UE)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

ROLE=""
SKIP_CLONE=0
USE_HTTPS_FLAG=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --role)
            ROLE="${2:-}"
            shift 2
            ;;
        --skip-clone)
            SKIP_CLONE=1
            shift
            ;;
        --use-https)
            USE_HTTPS_FLAG=1
            shift
            ;;
        -h|--help)
            echo "Usage: sudo $0 --role <donor|iab-node|access-ue> [--use-https] [--skip-clone]"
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

require_root
load_ota_env
ensure_runtime_dirs

TARGET_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"
TARGET_GROUP="$(id -gn "${TARGET_USER}" 2>/dev/null || echo root)"

echo "========================================================================"
echo "[setup] Provisioning Ubuntu 24.04 bare-metal host for role: ${ROLE}"
echo "[setup] Workspace: ${OTA_DIR} (owner: ${TARGET_USER}:${TARGET_GROUP})"
echo "========================================================================"

if grep -qi microsoft /proc/version 2>/dev/null; then
    echo "WARNING: WSL2 kernel detected! This workflow is designed for native Ubuntu 24.04 bare-metal PCs." >&2
fi

if [[ -f /etc/os-release ]]; then
    # shellcheck disable=SC1091
    source /etc/os-release
    echo "[setup] Detected OS: ${PRETTY_NAME:-unknown}"
    if [[ "${VERSION_ID:-}" != "24.04" ]]; then
        echo "WARNING: Tested on Ubuntu 24.04 (noble); detected ${VERSION_ID:-unknown}." >&2
    fi
fi

# 1. Kernel modules for SCTP (NGAP/E1AP/F1AP) and IPsec XFRM (TS 33.501)
echo "[setup] Loading and persisting Linux kernel modules (sctp, tun, xfrm/esp/gcm)..."
cat >/etc/modules-load.d/iab-5g.conf <<'EOF'
sctp
tun
xfrm_user
esp4
rfc4106
gcm
aes
EOF
for mod in sctp tun xfrm_user esp4 rfc4106 gcm aes; do
    modprobe "${mod}" 2>/dev/null || echo "[setup] NOTE: module '${mod}' built-in or unavailable."
done

# 2. Base packages + UHD USRP driver (Ubuntu 24.04 ships UHD 4.6)
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    ccache \
    cmake \
    cpufrequtils \
    curl \
    gdb \
    git \
    gnupg \
    iperf3 \
    iproute2 \
    iptables \
    iputils-ping \
    libuhd-dev \
    lksctp-tools \
    linux-tools-common \
    make \
    ninja-build \
    pkg-config \
    procps \
    python3 \
    python3-uhd \
    software-properties-common \
    tcpdump \
    tmux \
    tshark \
    uhd-host \
    usbutils \
    vim

# 3. Role-specific build and runtime packages
install_ocudu_deps() {
    echo "[setup] Installing OCUDU C++20 build dependencies..."
    apt-get install -y --no-install-recommends \
        clang \
        libboost-program-options-dev \
        libconfig++-dev \
        libfftw3-dev \
        libgtest-dev \
        libmbedtls-dev \
        libsctp-dev \
        libyaml-cpp-dev \
        libzmq3-dev
}

install_duranta_deps() {
    echo "[setup] Installing Duranta / OAI 5G NR UE build dependencies..."
    apt-get install -y --no-install-recommends \
        autoconf \
        automake \
        bison \
        flex \
        libblas-dev \
        libboost-all-dev \
        libconfig-dev \
        liblapack-dev \
        liblapacke-dev \
        libmbedtls-dev \
        libopenblas-dev \
        libreadline-dev \
        libsctp-dev \
        libsimde-dev \
        libssl-dev \
        libtool \
        libyaml-cpp-dev \
        libyaml-dev \
        libzmq3-dev \
        nettle-dev \
        patch \
        xxd \
        zlib1g-dev

    # Build and install OAI's pinned asn1c fork into /opt/asn1c (exact commit from build_helper)
    if [[ ! -x /opt/asn1c/bin/asn1c ]]; then
        echo "[setup] Building OAI asn1c fork into /opt/asn1c..."
        local tmp_dir
        tmp_dir="$(mktemp -d /tmp/oai-asn1c.XXXXXX)"
        git clone https://github.com/mouse07410/asn1c "${tmp_dir}"
        (
            cd "${tmp_dir}"
            git checkout 940dd5fa9f3917913fd487b13dfddfacd0ded06e
            autoreconf -iv
            CFLAGS="-O2 -fno-strict-aliasing" ./configure --prefix=/opt/asn1c
            make -j"${BUILD_JOBS}"
            make install
        )
        ldconfig
        rm -rf "${tmp_dir}"
    else
        echo "[setup] /opt/asn1c/bin/asn1c already installed; skipping."
    fi
}

install_open5gs_deps() {
    echo "[setup] Installing MongoDB 8.0 + Open5GS 5GC on PC1 (donor)..."
    if [[ ! -f /etc/apt/sources.list.d/mongodb-org-8.0.list ]]; then
        curl -fsSL https://www.mongodb.org/static/pgp/server-8.0.asc \
            | gpg --dearmor --yes -o /usr/share/keyrings/mongodb-server-8.0.gpg
        echo "deb [ arch=amd64,arm64 signed-by=/usr/share/keyrings/mongodb-server-8.0.gpg ] https://repo.mongodb.org/apt/ubuntu noble/mongodb-org/8.0 multiverse" \
            >/etc/apt/sources.list.d/mongodb-org-8.0.list
    fi
    if ! grep -rq "open5gs/latest" /etc/apt/sources.list /etc/apt/sources.list.d 2>/dev/null; then
        add-apt-repository -y ppa:open5gs/latest
    fi
    apt-get update
    apt-get install -y --no-install-recommends mongodb-org open5gs

    if [[ ! -x /usr/local/bin/open5gs-dbctl ]]; then
        curl -fsSL https://raw.githubusercontent.com/open5gs/open5gs/main/misc/db/open5gs-dbctl \
            -o /usr/local/bin/open5gs-dbctl
        chmod +x /usr/local/bin/open5gs-dbctl
    fi

    # Enable MongoDB, but stop/disable stock Open5GS systemd units so pc1-run-core.sh
    # launches our isolated PLMN=001/01 configs cleanly without port conflicts.
    systemctl enable --now mongod || true
    for svc in open5gs-nrfd open5gs-scpd open5gs-ausfd open5gs-udmd open5gs-udrd \
               open5gs-pcfd open5gs-bsfd open5gs-nssfd open5gs-amfd open5gs-smfd \
               open5gs-upfd open5gs-mmed open5gs-sgwcd open5gs-sgwud open5gs-hssd open5gs-pcrfd; do
        systemctl disable --now "${svc}" 2>/dev/null || true
    done
}

case "${ROLE}" in
    donor)
        install_open5gs_deps
        install_ocudu_deps
        ;;
    iab-node)
        install_ocudu_deps
        install_duranta_deps
        ;;
    access-ue)
        install_duranta_deps
        ;;
esac

# 4. UHD B2xx FPGA/FX3 firmware images & udev permissions
echo "[setup] Downloading UHD B2xx FPGA/firmware images and installing udev rules..."
uhd_images_downloader -t b2xx || echo "WARNING: uhd_images_downloader failed (check internet connectivity)." >&2

for rules_src in /usr/lib/uhd/utils/uhd-usrp.rules /usr/share/uhd/utils/uhd-usrp.rules; do
    if [[ -f "${rules_src}" ]]; then
        cp "${rules_src}" /etc/udev/rules.d/10-uhd-usrp.rules
        udevadm control --reload-rules || true
        udevadm trigger || true
        break
    fi
done

if getent group usrp >/dev/null 2>&1 && [[ "${TARGET_USER}" != "root" ]]; then
    usermod -aG usrp "${TARGET_USER}" || true
fi

# 5. Bare-metal USB 3.0, socket buffer, RT priority, and CPU performance tuning
echo "[setup] Configuring bare-metal USB 3.0 buffers, RT limits, and sysctls..."
cat >/etc/sysctl.d/99-iab-uhd.conf <<'EOF'
net.core.rmem_max = 33554432
net.core.wmem_max = 33554432
net.core.rmem_default = 8388608
net.core.wmem_default = 8388608
EOF
sysctl --system >/dev/null 2>&1 || true

cat >/etc/modprobe.d/usbfs-uhd.conf <<'EOF'
options usbcore usbfs_memory_mb=1024
EOF
if [[ -w /sys/module/usbcore/parameters/usbfs_memory_mb ]]; then
    echo 1024 >/sys/module/usbcore/parameters/usbfs_memory_mb || true
fi

cat >/etc/security/limits.d/99-iab-rt.conf <<EOF
${TARGET_USER} - rtprio 99
${TARGET_USER} - memlock unlimited
root - rtprio 99
root - memlock unlimited
EOF

# Set CPU governor to performance (best-effort; resets on reboot unless cpufrequtils configured)
for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
    if [[ -w "${gov}" ]]; then
        echo performance >"${gov}" 2>/dev/null || true
    fi
done

# 6. Clone only the required IAB source repositories into ${REPO_ROOT}/src/
if [[ "${SKIP_CLONE}" -eq 0 ]]; then
    local_use_https="${USE_HTTPS:-0}"
    if [[ "${USE_HTTPS_FLAG}" -eq 1 ]]; then
        local_use_https=1
    fi
    if [[ "${local_use_https}" == "1" ]]; then
        OCUDU_URL="${OCUDU_REPO_HTTPS}"
        DURANTA_URL="${DURANTA_REPO_HTTPS}"
    else
        OCUDU_URL="${OCUDU_REPO_SSH}"
        DURANTA_URL="${DURANTA_REPO_SSH}"
    fi

    mkdir -p "${SRC_DIR}"
    chown "${TARGET_USER}:${TARGET_GROUP}" "${SRC_DIR}"

    clone_as_user() {
        local url="$1"
        local branch="$2"
        local dest="$3"
        if [[ -d "${dest}/.git" ]]; then
            echo "[setup] Repo already exists at ${dest}; ensuring branch ${branch}..."
            sudo -u "${TARGET_USER}" git -C "${dest}" fetch origin "${branch}" || true
            sudo -u "${TARGET_USER}" git -C "${dest}" checkout "${branch}" || true
        else
            echo "[setup] Cloning ${url} (${branch}) -> ${dest}..."
            sudo -u "${TARGET_USER}" git clone --branch "${branch}" "${url}" "${dest}"
        fi
    }

    if [[ "${ROLE}" == "donor" || "${ROLE}" == "iab-node" ]]; then
        clone_as_user "${OCUDU_URL}" "${OCUDU_BRANCH}" "${SRC_DIR}/ocudu"
    fi
    if [[ "${ROLE}" == "iab-node" || "${ROLE}" == "access-ue" ]]; then
        clone_as_user "${DURANTA_URL}" "${DURANTA_BRANCH}" "${SRC_DIR}/openairinterface5g"
    fi
fi

# Ensure ownership of workspace output folders for non-root builds
chown -R "${TARGET_USER}:${TARGET_GROUP}" "${OTA_DIR}/runtime" "${OTA_DIR}/logs" "${OTA_DIR}/pcaps"

echo ""
echo "[setup] Host provisioning complete for role '${ROLE}'!"
echo "Next steps:"
echo "  1. Create and edit ${OTA_DIR}/.env (copy from .env.example) with your USRP B210 serial(s):"
echo "       uhd_find_devices --args='type=b200'"
echo "  2. Build native UHD binaries:"
echo "       cd ${OTA_DIR} && make build-${ROLE}"
echo "  3. Run hardware & clock preflight checks:"
echo "       cd ${OTA_DIR} && make preflight-${ROLE}"
