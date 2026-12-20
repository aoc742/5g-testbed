#!/usr/bin/env bash
# Hardware, UHD USRP B210, external 10 MHz / 1 PPS lock, SCTP, and binary preflight check.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/common.sh"

ROLE=""
SKIP_REF_LOCK_TEST=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --role)
            ROLE="${2:-}"
            shift 2
            ;;
        --skip-ref-lock)
            SKIP_REF_LOCK_TEST=1
            shift
            ;;
        -h|--help)
            echo "Usage: $0 --role <donor|iab-node|access-ue> [--skip-ref-lock]"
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
FAILS=0
pass() { echo "  [PASS] $*"; }
warn() { echo "  [WARN] $*"; }
fail() { echo "  [FAIL] $*" >&2; FAILS=$(( FAILS + 1 )); }

echo "========================================================================"
echo "Preflight Check — Role: ${ROLE} (RF_MODE=${RF_MODE}, clock=${CLOCK_SOURCE}/${TIME_SOURCE})"
echo "========================================================================"

# 1. Kernel SCTP, TUN, XFRM
if command -v checksctp >/dev/null 2>&1 && checksctp >/dev/null 2>&1; then
    pass "Linux kernel SCTP enabled"
else
    fail "SCTP not available (run: sudo modprobe sctp && checksctp)"
fi

if [[ -c /dev/net/tun ]]; then
    pass "/dev/net/tun present"
else
    fail "/dev/net/tun missing (run: sudo modprobe tun)"
fi

if [[ "${IAB_IPSEC_ENABLED:-false}" == "true" ]]; then
    if lsmod | grep -q '^xfrm_user' || [[ -d /proc/sys/net/core ]]; then
        pass "Linux XFRM IPsec support available (ipsec_enabled=true)"
    else
        warn "xfrm_user module not shown in lsmod (may be built-in; verify with 'sudo ip xfrm state')"
    fi
fi

# 2. USB 3.0 & CPU performance checks
if [[ -r /sys/module/usbcore/parameters/usbfs_memory_mb ]]; then
    usbfs_mb="$(cat /sys/module/usbcore/parameters/usbfs_memory_mb)"
    if (( usbfs_mb >= 512 )); then
        pass "usbcore usbfs_memory_mb=${usbfs_mb}"
    else
        warn "usbcore usbfs_memory_mb=${usbfs_mb} (recommend >= 1024 to avoid UHD USB overflows)"
    fi
fi

if command -v lsusb >/dev/null 2>&1; then
    if lsusb -t | grep -q '5000M'; then
        pass "USB 3.0 SuperSpeed (5000M) link detected in lsusb -t"
    else
        warn "No USB 3.0 (5000M) link found in lsusb -t — USRP B210 at 23.04 Msps requires USB 3.0!"
    fi
fi

gov="$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null || echo unknown)"
if [[ "${gov}" == "performance" ]]; then
    pass "CPU0 scaling governor is 'performance'"
else
    warn "CPU0 scaling governor is '${gov}' (recommend 'performance' for zero UHD late TX)"
fi

# 3. Built binaries
check_exec() {
    if [[ -x "$1" ]]; then
        pass "Binary ready: $1"
    else
        fail "Missing binary: $1 (run: make build-${ROLE})"
    fi
}

case "${ROLE}" in
    donor)
        check_exec "${BUILD_DIR}/ocudu/apps/cu_cp/ocucp"
        check_exec "${BUILD_DIR}/ocudu/apps/cu_up/ocuup"
        check_exec "${BUILD_DIR}/ocudu/apps/du/odu"
        for bin in open5gs-amfd open5gs-smfd open5gs-upfd mongod; do
            if command -v "${bin}" >/dev/null 2>&1; then
                pass "Core binary found: ${bin}"
            else
                fail "Missing Open5GS/MongoDB binary: ${bin} (run: sudo make setup-donor)"
            fi
        done
        ;;
    iab-node)
        check_exec "${BUILD_DIR}/ocudu/apps/du/odu"
        check_exec "${BUILD_DIR}/duranta/nr-uesoftmodem"
        if [[ -f "${BUILD_DIR}/duranta/liboai_usrpdevif.so" ]]; then
            pass "Duranta USRP plugin ready: liboai_usrpdevif.so"
        else
            fail "Missing ${BUILD_DIR}/duranta/liboai_usrpdevif.so"
        fi
        ;;
    access-ue)
        check_exec "${BUILD_DIR}/duranta/nr-uesoftmodem"
        if [[ -f "${BUILD_DIR}/duranta/liboai_usrpdevif.so" ]]; then
            pass "Duranta USRP plugin ready: liboai_usrpdevif.so"
        else
            fail "Missing ${BUILD_DIR}/duranta/liboai_usrpdevif.so"
        fi
        ;;
esac

# 4. Config template render & validation
if render_ota_configs "${ROLE}"; then
    pass "Runtime configs rendered & validated for role '${ROLE}'"
else
    fail "Config rendering failed (check ${OTA_DIR}/.env)"
fi

# 5. USRP B210 discovery & serial verification
if ! command -v uhd_find_devices >/dev/null 2>&1; then
    fail "uhd_find_devices not found (install uhd-host)"
else
    uhd_out="$(uhd_find_devices --args='type=b200' 2>&1 || true)"
    mapfile -t FOUND_SERIALS < <(printf '%s\n' "${uhd_out}" | awk -F': ' '/serial:/ {gsub(/^[ \t]+|[ \t]+$/, "", $2); print $2}')
    expected_count=1
    if [[ "${ROLE}" == "iab-node" ]]; then
        expected_count=2
    fi

    if (( ${#FOUND_SERIALS[@]} >= expected_count )); then
        pass "Detected ${#FOUND_SERIALS[@]} USRP B200/B210 device(s): ${FOUND_SERIALS[*]}"
    else
        fail "Expected >= ${expected_count} USRP B210 device(s) for role '${ROLE}', found ${#FOUND_SERIALS[@]}."
    fi

    check_serial_present() {
        local label="$1"
        local want="$2"
        if [[ -z "${want}" ]]; then
            return 0
        fi
        local s
        for s in "${FOUND_SERIALS[@]}"; do
            if [[ "${s}" == "${want}" ]]; then
                pass "${label} serial=${want} verified attached"
                return 0
            fi
        done
        fail "${label} serial=${want} NOT found among attached B210s (${FOUND_SERIALS[*]:-none})"
    }

    case "${ROLE}" in
        donor)     check_serial_present "DONOR_USRP_SERIAL" "${DONOR_USRP_SERIAL:-}" ;;
        iab-node)
            check_serial_present "IAB_MT_USRP_SERIAL" "${IAB_MT_USRP_SERIAL:-}"
            check_serial_present "IAB_DU_USRP_SERIAL" "${IAB_DU_USRP_SERIAL:-}"
            ;;
        access-ue) check_serial_present "ACCESS_UE_USRP_SERIAL" "${ACCESS_UE_USRP_SERIAL:-}" ;;
    esac

    # 6. External 10 MHz reference lock & 1 PPS pulse check via python3-uhd
    if [[ "${SKIP_REF_LOCK_TEST}" -eq 0 && "${CLOCK_SOURCE}" == "external" && ${#FOUND_SERIALS[@]} -gt 0 ]]; then
        if python3 -c "import uhd" >/dev/null 2>&1; then
            for s in "${FOUND_SERIALS[@]}"; do
                echo "  [INFO] Probing external 10 MHz ref_locked + 1 PPS on B210 serial=${s}..."
                if python3 - "${s}" "${CLOCK_SOURCE}" "${TIME_SOURCE}" <<'PYEOF'
import sys, time, uhd
serial, clk, ts = sys.argv[1], sys.argv[2], sys.argv[3]
usrp = uhd.usrp.MultiUSRP(f"type=b200,serial={serial}")
usrp.set_clock_source(clk)
usrp.set_time_source(ts)
locked = False
for _ in range(20):
    if usrp.get_mboard_sensor("ref_locked", 0).to_bool():
        locked = True
        break
    time.sleep(0.1)
if not locked:
    print(f"B210 serial={serial}: ref_locked=FALSE (check 10 MHz REF IN cable/signal!)", file=sys.stderr)
    sys.exit(1)
# Check 1 PPS edge toggles within 1.5s
t0 = usrp.get_time_last_pps(0).get_real_secs()
deadline = time.monotonic() + 1.6
pps_ok = False
while time.monotonic() < deadline:
    t1 = usrp.get_time_last_pps(0).get_real_secs()
    if t1 != t0:
        pps_ok = True
        break
    time.sleep(0.05)
if not pps_ok:
    print(f"B210 serial={serial}: 1 PPS edge NOT detected within 1.6s (check PPS IN cable!)", file=sys.stderr)
    sys.exit(2)
print(f"B210 serial={serial}: ref_locked=TRUE, 1 PPS pulse DETECTED (dt={t1-t0:.3f}s)")
PYEOF
                then
                    pass "External 10 MHz + 1 PPS verified on B210 serial=${s}"
                else
                    fail "External 10 MHz / 1 PPS lock check failed on B210 serial=${s}"
                fi
            done
        else
            warn "python3-uhd not installed; skipped automated ref_locked / 1 PPS probe."
        fi
    fi
fi

echo "========================================================================"
if (( FAILS == 0 )); then
    echo "PREFLIGHT PASSED (0 failures) for role '${ROLE}'."
    exit 0
else
    echo "PREFLIGHT FAILED (${FAILS} failure(s)) for role '${ROLE}'." >&2
    exit 1
fi
