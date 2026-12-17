# Commercial / OTA USRP HIL Deployment Runbook (Band n78 TDD + GPSDO + IPsec)

**Requirements:** `REQ-IAB-OTA-001`, `REQ-IAB-RF-001`, `REQ-IAB-SEC-001`  
**Configs:**
- `configs/ocudu/cu_cp_ota_iab.yml`
- `configs/ocudu/cu_up_ota_iab.yml`
- `configs/ocudu/du_ota_iab_donor.yml`
- `configs/ocudu/du_ota_iab_hop1.yml`
- `configs/duranta/ue_ota_iab_mt.conf`

---

## 1. Hardware & Kernel Prerequisites

1. **SDR & Synchronization:**
   - USRP B210/X310/N310 radios on Donor-DU, IAB-MT, and IAB-DU connected to a common **10 MHz / 1 PPS GPSDO** (or IEEE 1588 PTP grandmaster when `clock_sync_source: "ptp"`).
   - Band n78 TDD RF frontends: `dl_arfcn = 632628` (`3489.42 MHz`), `20 MHz` (`51 PRBs`), `30 kHz` SCS, `23.04 Msps` (`E = 1` in Duranta).
   - External TDD RF switch / LNA blanking wired to USRP ATR/GPIO pins when operating at full PA power (`uhd_gpio_rf_frontend_blanking`).
2. **Linux Kernel Modules & Capabilities:**
   - Kernel SCTP (`sctp`) + Linux `xfrm` (`xfrm_user`, `esp4`, `gcm`, `rfc4106`, `aes`) loaded on all RAN/IAB hosts.
   - `CAP_NET_ADMIN` required for `oaibap0`/`ocudubap0` TUN interfaces and `NETLINK_XFRM` SA/SPD programming.
   - `CAP_SYS_NICE` (or `ulimit -r 99`) recommended on bare-metal OTA hosts for `SCHED_FIFO` priority `80` (`ipc_rt_priority: 80`, `iab_rt_priority = 80`); containers without `CAP_SYS_NICE` degrade gracefully to `SCHED_OTHER`.
3. **Security Defaults:**
   - `cu_cp.iab.iab_allow_unauth_open5gs: false` MUST stay `false` in commercial deployments (AMF MUST return `IAB-Supported` in `NGSetupResponse` and `IAB-Authorized` in `InitialContextSetupRequest`).
   - `ipsec_enabled: true` MUST remain enabled across CU-CP, CU-UP, and IAB-MT with matching 64-hex-char `ipsec_psk_hex` and `ipsec_spi_base: 0x10000` (`65536`).

---

## 2. Routing & Launch Sequence

1. **Pre-configure Donor Backhaul Pool Routes:**
   - On Donor CU-CP host: `ip route replace 10.53.3.0/24 via <donor-du-ran-ip>`
   - On Donor CU-UP host: `ip route replace 10.53.3.0/24 via <donor-du-f1u-ip>`
   - On Donor DU host: enable `net.ipv4.ip_forward=1` and `rp_filter=0` on `ocudubap0` & transport NICs.
2. **Start Core & Donor RAN:**
   ```bash
   ocucp -c configs/ocudu/cu_cp_ota_iab.yml
   ocuup -c configs/ocudu/cu_up_ota_iab.yml
   odu   -c configs/ocudu/du_ota_iab_donor.yml
   ```
   Verify `GPSDO` lock (`ref_locked=true`), `NGSetup`, `E1Setup`, and `F1Setup` succeed before launching IAB-Node-1.
3. **Start Colocated IAB-Node-1 (Shared Netns + IPC Volume `/run/iab-ipc`):**
   ```bash
   nr-uesoftmodem -O configs/duranta/ue_ota_iab_mt.conf --iab-mt --iab-ipc-uds /run/iab-ipc/iab_ctrl.sock
   odu            -c configs/ocudu/du_ota_iab_hop1.yml
   ```
   Verify `ip xfrm state` / `ip xfrm policy` show active `rfc4106(gcm(aes))` ESP tunnel SAs/SPDs on CU-CP, CU-UP, and IAB-MT before Access UEs attach.

---

## 3. Automated OTA HIL Validation & Soak Checks

Validate configs and dry-run self-test without hardware:
```bash
python3 scripts/verify_ota_hil.py --dry-run
```

Validate captured OTA logs after a live SDR / soak run:
```bash
python3 scripts/verify_ota_hil.py \
  --ocudu-log-dir ./logs/ocudu \
  --duranta-log-dir ./logs/duranta \
  --max-timing-error-us 1.5 \
  --max-bap-p99-us 200.0
```

Acceptance thresholds:
- Residual SFN0 timing alignment error: `<= ±1.5 µs` (TS 38.174 limit: `±3.0 µs`).
- `lower_phy` late-TX deadlines: `0`.
- Per-hop BAP & SHM forwarding latency: `p99 < 200 µs`.
- IPsec: E1AP Proc 28 (`e1ap.procedureCode == 28`), zero `XfrmInNoStates`, live `esp` packets on transport link.
