#!/usr/bin/env bash
# Builds the official Microsoft WSL2 Linux kernel with SCTP (CONFIG_IP_SCTP=y) built-in
# AND packages matching kernel modules into modules-sctp.vhdx (required by Docker Desktop on WSL 2.3+).
#
# Outputs to C:\Users\<user>\.wsl-kernels\:
#   - bzImage-sctp
#   - modules-sctp.vhdx
#
# Run this inside your WSL2 Ubuntu distribution (e.g., Ubuntu-24.04).
set -euo pipefail

KERNEL_BRANCH="${KERNEL_BRANCH:-linux-msft-wsl-6.6.y}"
WORK_DIR="${HOME}/.cache/wsl2-kernel-build"
JOBS="${BUILD_JOBS:-$(nproc)}"
CLEAN_CONFIG=0

WIN_USER=""
for arg in "$@"; do
    case "${arg}" in
        --clean) CLEAN_CONFIG=1 ;;
        *) WIN_USER="${arg}" ;;
    esac
done

if [[ -z "${WIN_USER}" ]]; then
    if command -v cmd.exe >/dev/null 2>&1; then
        WIN_USER="$(cmd.exe /c "echo %USERNAME%" 2>/dev/null | tr -d '\r\n')"
    fi
fi
if [[ -z "${WIN_USER}" ]]; then
    echo "Usage: $0 [--clean] <WindowsUsername>"
    exit 1
fi

DEST_DIR="/mnt/c/Users/${WIN_USER}/.wsl-kernels"
DEST_IMG="${DEST_DIR}/bzImage-sctp"
DEST_MODS="${DEST_DIR}/modules-sctp.vhdx"

echo "========================================================================"
echo "Building WSL2 Kernel + Modules VHDX (${KERNEL_BRANCH}) with CONFIG_IP_SCTP=y"
echo "  Build jobs:   ${JOBS}"
echo "  Kernel out:   ${DEST_IMG}"
echo "  Modules out:  ${DEST_MODS}"
echo "========================================================================"

echo "[1/6] Installing kernel & VHDX build prerequisites..."
sudo apt-get update
sudo apt-get install -y \
    bc \
    bison \
    build-essential \
    cpio \
    dwarves \
    e2fsprogs \
    flex \
    git \
    libelf-dev \
    libncurses-dev \
    libssl-dev \
    lksctp-tools \
    python3 \
    qemu-utils \
    rsync

echo "[2/6] Fetching Microsoft WSL2-Linux-Kernel (${KERNEL_BRANCH})..."
mkdir -p "${WORK_DIR}"
if [[ ! -d "${WORK_DIR}/WSL2-Linux-Kernel/.git" ]]; then
    git clone --depth=1 -b "${KERNEL_BRANCH}" \
        https://github.com/microsoft/WSL2-Linux-Kernel.git \
        "${WORK_DIR}/WSL2-Linux-Kernel"
else
    echo "  Using existing kernel source at ${WORK_DIR}/WSL2-Linux-Kernel (pass --clean to reset .config)"
fi

cd "${WORK_DIR}/WSL2-Linux-Kernel"

echo "[3/6] Configuring kernel (.config) with CONFIG_IP_SCTP=y..."
if [[ "${CLEAN_CONFIG}" -eq 1 || ! -f .config ]] || ! grep -q '^CONFIG_IP_SCTP=y' .config; then
    cp Microsoft/config-wsl .config
    scripts/config --enable CONFIG_IP_SCTP
    scripts/config --enable CONFIG_INET_SCTP_DIAG
    scripts/config --enable CONFIG_SCTP_DEFAULT_COOKIE_HMAC_SHA1
    scripts/config --enable CONFIG_SCTP_COOKIE_HMAC_SHA1
    scripts/config --enable CONFIG_TUN
    make olddefconfig
else
    echo "  Existing .config already has CONFIG_IP_SCTP=y — reusing incremental build!"
fi

grep -E "^CONFIG_(IP_SCTP|INET_SCTP_DIAG|TUN)=" .config

echo "[4/6] Compiling kernel and modules..."
make -j"${JOBS}"
make -j"${JOBS}" modules

KREL="$(make -s kernelrelease)"
echo "  Built kernel release: ${KREL}"

echo "[5/6] Installing modules and packaging modules-sctp.vhdx..."
rm -rf "${PWD}/modules_staging" "${PWD}/modules-sctp.vhdx"
mkdir -p "${PWD}/modules_staging"
make INSTALL_MOD_PATH="${PWD}/modules_staging" modules_install

if [[ -x "./Microsoft/scripts/gen_modules_vhdx.sh" ]]; then
    echo "  Using Microsoft/scripts/gen_modules_vhdx.sh..."
    if grep -q 'lib/modules' ./Microsoft/scripts/gen_modules_vhdx.sh; then
        sudo ./Microsoft/scripts/gen_modules_vhdx.sh \
            "${PWD}/modules_staging" "${KREL}" "${PWD}/modules-sctp.vhdx"
    else
        sudo ./Microsoft/scripts/gen_modules_vhdx.sh \
            "${PWD}/modules_staging/lib/modules/${KREL}" "${KREL}" "${PWD}/modules-sctp.vhdx"
    fi
elif [[ -x "./Microsoft/scripts/gen_artifacts_vhdx.sh" ]]; then
    echo "  Using Microsoft/scripts/gen_artifacts_vhdx.sh..."
    rm -rf "${PWD}/headers_staging"
    mkdir -p "${PWD}/headers_staging"
    make headers_install INSTALL_HDR_PATH="${PWD}/headers_staging"
    sudo ./Microsoft/scripts/gen_artifacts_vhdx.sh \
        "${PWD}/modules_staging" "${PWD}/headers_staging" "" "${KREL}" "${PWD}/modules-sctp.vhdx"
else
    echo "  Building ext4 modules VHDX directly with mkfs.ext4 + qemu-img..."
    MOD_DIR="${PWD}/modules_staging/lib/modules/${KREL}"
    IMG_MB=$(( $(du -sm "${MOD_DIR}" | awk '{print $1}') + 64 ))
    RAW_IMG="${PWD}/modules-sctp.img"
    rm -f "${RAW_IMG}"
    truncate -s "${IMG_MB}M" "${RAW_IMG}"
    /sbin/mkfs.ext4 -d "${MOD_DIR}" -L "modules" "${RAW_IMG}"
    qemu-img convert -O vhdx -o subformat=dynamic "${RAW_IMG}" "${PWD}/modules-sctp.vhdx"
    rm -f "${RAW_IMG}"
fi

echo "[6/6] Copying bzImage-sctp and modules-sctp.vhdx -> ${DEST_DIR}..."
mkdir -p "${DEST_DIR}"
WIN_DEST_DIR="C:\\Users\\${WIN_USER}\\.wsl-kernels"
if [[ -f "${DEST_IMG}" ]] && cmp -s arch/x86/boot/bzImage "${DEST_IMG}"; then
    echo "  bzImage-sctp is already up to date (skipping copy)."
else
    cp arch/x86/boot/bzImage "${DEST_IMG}" || {
        cp arch/x86/boot/bzImage "${DEST_IMG}.new"
        echo "  NOTE: bzImage-sctp is locked by running WSL2; wrote bzImage-sctp.new instead."
        echo "  In Windows PowerShell, run: wsl --shutdown; Move-Item -Force '${WIN_DEST_DIR}\\bzImage-sctp.new' '${WIN_DEST_DIR}\\bzImage-sctp'"
    }
fi
if [[ -f "${DEST_MODS}" ]] && cmp -s "${PWD}/modules-sctp.vhdx" "${DEST_MODS}"; then
    echo "  modules-sctp.vhdx is already up to date (skipping copy)."
else
    cp "${PWD}/modules-sctp.vhdx" "${DEST_MODS}" || {
        cp "${PWD}/modules-sctp.vhdx" "${DEST_MODS}.new"
        echo "  NOTE: modules-sctp.vhdx is locked by running WSL2; wrote modules-sctp.vhdx.new instead."
        echo "  In Windows PowerShell, run: wsl --shutdown; Move-Item -Force '${WIN_DEST_DIR}\\modules-sctp.vhdx.new' '${WIN_DEST_DIR}\\modules-sctp.vhdx'"
    }
fi

echo "========================================================================"
echo "SUCCESS! Custom SCTP kernel + matching modules VHDX written to:"
echo "  Kernel:  C:\\Users\\${WIN_USER}\\.wsl-kernels\\bzImage-sctp"
echo "  Modules: C:\\Users\\${WIN_USER}\\.wsl-kernels\\modules-sctp.vhdx"
echo ""
echo "Next step (run in Windows PowerShell):"
echo "  .\\scripts\\install-wslconfig.ps1"
echo "========================================================================"
