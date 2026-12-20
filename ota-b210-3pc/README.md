# 3-PC Bare-Metal Ubuntu 24.04 + USRP B210 IAB OTA Testbed

Self-contained native Ubuntu 24.04 hardware-in-the-loop (HIL) workflow for testing 1-hop 5G SA Integrated Access and Backhaul (IAB) across **3 physical Ubuntu 24.04 computers** and **4 USRP B210 SDRs** locked to a common **external 10 MHz reference clock and 1 PPS** distribution source.

> **Workspace Isolation:** Everything for this hardware workflow lives exclusively under `ota-b210-3pc/` (with its own `.gitignore`, `.env`, `Makefile`, `configs/`, `scripts/`, `build/`, `runtime/`, `logs/`, and `pcaps/`). Zero WSL2/Docker files in the repository root are modified, while `src/ocudu` (`feat/iab-rel18`) and `src/openairinterface5g` (`feat/iab-mt-rel18`) remain a single shared source of truth.

---

## 1. Why Native Ubuntu 24.04 (No Docker) Is Recommended Here

For 3 physical Ubuntu 24.04 computers with USRP B210s, **native bare-metal execution is strongly recommended over Docker**:

1. **USB 3.0 UHD Reliability & FX3 Re-enumeration:** USRP B210 loads its FX3 firmware on first open and re-enumerates its USB device node. Native Linux + `udev` handles dual-B210 enumeration cleanly, whereas Docker `--device /dev/bus/usb` often drops devices on firmware reload unless run fully `--privileged`.
2. **Real-Time Determinism (`SCHED_FIFO` + Low Latency):** Bare-metal Ubuntu 24.04 gives direct access to CPU `performance` governor, `usbfs_memory_mb=1024`, and `SCHED_FIFO` priority `80` for UHD streaming and BAP/SHM IPC threads with zero container cgroup jitter.
3. **Natural Shared IPC & Netns on Computer 2:** `nr-uesoftmodem --iab-mt` and `odu` (IAB-DU) naturally share the host Linux network stack (`oaibap0`), `/dev/shm` (lock-free POSIX SHM SPSC rings), and `/run/iab-ipc/iab_ctrl.sock` (Control UDS + `SCM_RIGHTS` eventfds) with zero container namespace wiring.
4. **Native Kernel SCTP & XFRM:** Ubuntu 24.04's stock kernel natively ships with `sctp`, `tun`, `xfrm_user`, `esp4`, `rfc4106`, `gcm`, and `aes`.

---

## 2. System Topology & Hardware Wiring

```mermaid
flowchart LR
    CLK["10 MHz REF + 1 PPS\nDistribution (OctoClock / GPSDO)"]
    CLK -.->|"10 MHz + 1 PPS"| B1
    CLK -.->|"10 MHz + 1 PPS"| B2
    CLK -.->|"10 MHz + 1 PPS"| B3
    CLK -.->|"10 MHz + 1 PPS"| B4

    subgraph PC1["Computer 1 — Ubuntu 24.04 Native (Role: donor)"]
        CORE["Open5GS 5GC + MongoDB\n10.53.1.2 | ogstun 10.45.0.1/16"]
        CUCP["OCUDU CU-CP (ocucp)\n10.53.1.10 (N2/E1/F1-C)"]
        CUUP["OCUDU CU-UP (ocuup)\n10.53.1.11 / 10.53.2.11"]
        DDU["OCUDU Donor-DU (odu)\nPCI=1 | ocudubap0 10.53.3.1/24"]
        B1["USRP B210 #1\n(USB 3.0)"]
        CORE <--> CUCP
        CORE <--> CUUP
        CUCP <--> CUUP
        CUCP <--> DDU
        CUUP <--> DDU
        DDU <--> B1
    end

    subgraph PC2["Computer 2 — Ubuntu 24.04 Native (Role: iab-node)"]
        B2["USRP B210 #2\n(IAB_MT_USRP_SERIAL)"]
        MT["Duranta IAB-MT\nIMSI ...780 | oaibap0 10.53.3.x"]
        IPC["POSIX SHM /dev/shm/iab_bap_*\n+ UDS /run/iab-ipc/iab_ctrl.sock"]
        IDU["OCUDU Hop-1 IAB-DU (odu)\nPCI=2 | dynamic bind oaibap0"]
        B3["USRP B210 #3\n(IAB_DU_USRP_SERIAL)"]
        B2 <--> MT
        MT <--> IPC
        IPC <--> IDU
        IDU <--> B3
    end

    subgraph PC3["Computer 3 — Ubuntu 24.04 Native (Role: access-ue)"]
        B4["USRP B210 #4\n(USB 3.0)"]
        UE["Duranta Access-UE\nIMSI ...781 | oaitun_ue1 10.45.0.x"]
        B4 <--> UE
    end

    B1 <==>|"Backhaul RF\nBand n78 (3489.42 MHz)\nPCI=1"| B2
    B3 <==>|"Access RF\nBand n78 (PCI=2)\nIn-Band or Out-of-Band"| B4
```

### Hardware Wiring Checklist
1. **External Clock & PPS (All 4 B210s):**
   - Connect a phase-coherent **10 MHz** reference (`+0` to `+10 dBm` sine/square, `50 Ω`) to `10 MHz IN` on every USRP B210.
   - Connect a common **1 PPS** pulse (`3.3 V`–`5 V` TTL) to `PPS IN` on every USRP B210.
   - **No Ethernet/LAN connection is required between PC1, PC2, and PC3 for 5G traffic** — all F1-C/F1-U/BAP traffic between PC2 and PC1 rides purely over the USRP B210 wireless backhaul! (An out-of-band lab LAN/SSH network is fine and will not conflict because PC2 only installs `/32` host routes for `10.53.1.10` and `10.53.2.11`.)
2. **USB 3.0 Ports (Especially on Computer 2):**
   - Every B210 MUST be plugged into a **USB 3.0 SuperSpeed (`5000M`)** port (verify via `lsusb -t`).
   - On **Computer 2** (which runs **two** B210s simultaneously at 23.04 Msps each), plug the two B210s into **separate USB 3.0 root hubs / host controllers** if available, and use the external 6 V DC power supply on both B210s to prevent USB bus brownouts.
3. **RF Isolation & Gain Safety:**
   - **Cabled testing (recommended first!):** Connect `B210 #1 TX/RX` ↔ `30 dB attenuator + RF combiner/splitter` ↔ `B210 #2 TX/RX` for Backhaul, and `B210 #3 TX/RX` ↔ `30 dB attenuator` ↔ `B210 #4 TX/RX` for Access. Never directly connect B210 TX to RX without at least **30 dB** attenuation!
   - **Over-the-air (antennas) in one room:**
     - In `RF_MODE=inband` (both cells on `dl_arfcn=632628` / `3489.42 MHz`), physical separation/attenuation between PC1 and PC3 is required so Access-UE (PC3) locks onto **PCI=2** (PC2 IAB-DU) and not directly onto **PCI=1** (PC1 Donor-DU).
     - For **unshielded indoor benchtop OTA bringup**, set `RF_MODE=outofband` in `.env` on all 3 PCs: Donor-DU + IAB-MT stay on `632628` (`3489.42 MHz`), while IAB-DU + Access-UE use `636628` (`3549.42 MHz`, +60 MHz away). This guarantees Access-UE can ONLY attach to PCI=2 and prevents PC2 self-interference! Once end-to-end relay is verified, switch back to `RF_MODE=inband` to test true in-band TDD H/S/NA multiplexing.
   - **OAI `ue-txgain` note:** In OCUDU (`du`), `tx_gain` is direct UHD dB (`0..89.75`). In Duranta OAI (`nr-uesoftmodem`), `ue-txgain` is **attenuation below B210 max (`89.75 - ue-txgain`)** — e.g., `ue-txgain = 10` means `79.75 dB` TX gain, and `ue-txgain = 25` means `64.75 dB`.

---

## 3. Migrating & Installing on the 3 Ubuntu 24.04 Computers

Each computer only clones and builds the components needed for its role:

| Computer | Role Flag | Installed Software | Repos Cloned (`../src/`) | Binaries Built (`build/`) |
| :--- | :--- | :--- | :--- | :--- |
| **PC1** | `donor` | Open5GS + MongoDB + UHD + OCUDU deps | `ocudu` (`feat/iab-rel18`) | `ocucp`, `ocuup`, `odu` |
| **PC2** | `iab-node` | UHD + OCUDU + Duranta deps + `/opt/asn1c` | `ocudu` + `openairinterface5g` | `odu`, `nr-uesoftmodem`, `liboai_usrpdevif.so` |
| **PC3** | `access-ue` | UHD + Duranta deps + `/opt/asn1c` | `openairinterface5g` (`feat/iab-mt-rel18`) | `nr-uesoftmodem`, `liboai_usrpdevif.so` |

### Step A — Clone the Workspace Repo on Each of the 3 PCs
Run on **PC1, PC2, and PC3** (use HTTPS URL if GitHub SSH keys are not on the lab machines):

```bash
# SSH (recommended if your GitHub key is on the machine):
git clone --branch feat/iab-workspace git@github.com:aoc742/5g-testbed.git ~/5g-testbed
# OR HTTPS:
# git clone --branch feat/iab-workspace https://github.com/aoc742/5g-testbed.git ~/5g-testbed

cd ~/5g-testbed/ota-b210-3pc
make env
```

> If using HTTPS instead of SSH, set `USE_HTTPS=1` in `~/5g-testbed/ota-b210-3pc/.env` (or pass `--use-https` to `setup-host.sh`).

### Step B — Provision OS, UHD, and Role Dependencies

- **On PC1 (Donor):**
  ```bash
  cd ~/5g-testbed/ota-b210-3pc
  sudo make setup-donor
  ```
- **On PC2 (IAB-Node):**
  ```bash
  cd ~/5g-testbed/ota-b210-3pc
  sudo make setup-iab-node
  ```
- **On PC3 (Access-UE):**
  ```bash
  cd ~/5g-testbed/ota-b210-3pc
  sudo make setup-access-ue
  ```

### Step C — Discover USRP B210 Serials & Edit `.env`

Run `make find-usrps` (`uhd_find_devices --args="type=b200"`) on each PC and populate `.env`:
- **PC1 `.env`:** Set `DONOR_USRP_SERIAL=<serial_1>` (and verify `RF_MODE=inband` or `outofband`, `CLOCK_SOURCE=external`, `TIME_SOURCE=external`).
- **PC2 `.env`:** Set **BOTH** `IAB_MT_USRP_SERIAL=<serial_2>` and `IAB_DU_USRP_SERIAL=<serial_3>` (must be distinct!). Make sure `RF_MODE` matches PC1 and PC3!
- **PC3 `.env`:** Set `ACCESS_UE_USRP_SERIAL=<serial_4>` and match `RF_MODE` with PC1/PC2.

### Step D — Build Native UHD Binaries & Run Preflight Checks

- **PC1:**
  ```bash
  make build-donor
  make preflight-donor
  ```
- **PC2:**
  ```bash
  make build-iab-node
  make preflight-iab-node
  ```
- **PC3:**
  ```bash
  make build-access-ue
  make preflight-access-ue
  ```

Verify all 3 preflight checks report **`PREFLIGHT PASSED (0 failures)`**, including **`External 10 MHz + 1 PPS verified`** on all 4 USRP B210s!

---

## 4. Staged Test Execution Runbook

Execute the 3 stages sequentially so each subsystem is verified before adding the next layer.

### Stage 1 — PC2 IAB-MT Connection to PC1 Donor (5GC + CU + Donor-DU)

1. **PC1 Terminal 1 (Open5GS 5GC):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make pc1-core
   ```
   Wait for: `Open5GS 5GC UP (AMF=10.53.1.2:38412, UPF=10.53.1.2:2152, ogstun=10.45.0.1/16)`.

2. **PC1 Terminal 2 (OCUDU CU-CP + CU-UP + Donor-DU on B210 #1):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make pc1-donor
   ```
   Wait for: `DONOR RAN ACTIVE!` (`ocudubap0=10.53.3.1/24`, N2/E1/F1-C `ESTAB`, PCI=1 broadcasting).

3. **PC2 Terminal 1 (Duranta IAB-MT on B210 #2):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make pc2-mt
   ```
   Wait for `Initial sync successful, PCI: 1` and `Created backhaul TUN interface oaibap0`.

4. **PC2 Terminal 2 (Stage 1 Gate):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make verify-stage1
   ```
   **Pass criteria:**
   - `oaibap0` UP with `10.53.3.2` (and **no** `oaitun_ue1` interface)
   - `/run/iab-ipc/iab_ctrl.sock` present
   - `/32` host routes to `10.53.1.10` and `10.53.2.11` installed via `oaibap0`
   - 5/5 ICMP pings succeed over wireless BAP to `10.53.3.1` (Donor-DU), `10.53.1.10` (CU-CP), and `10.53.2.11` (CU-UP)

---

### Stage 2 — PC2 Colocated IAB-MT ↔ IAB-DU IPC SHM Interoperability & Wireless F1Setup

1. **PC2 Terminal 2 (OCUDU Hop-1 IAB-DU on B210 #3):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make pc2-du
   ```
   `pc2-du` automatically verifies `oaibap0` + `/32` routes, connects to `/run/iab-ipc/iab_ctrl.sock`, receives `MT_READY` + `SCM_RIGHTS` eventfds, mmaps `/dev/shm/iab_bap_*`, binds F1-C/F1-U dynamically on `oaibap0`, completes F1Setup over wireless BAP with PC1 CU-CP, and activates Access cell **PCI=2** on B210 #3!

2. **PC2 Terminal 3 (Stage 2 Gate):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make verify-stage2
   ```
   **Pass criteria:**
   - `/dev/shm/iab_bap_<pid>_<seq>` exists and `/proc/<pid>/maps` proves **both** `nr-uesoftmodem` and `odu` mmap the exact same POSIX SHM segment
   - Live F1-C SCTP `ESTAB` from `oaibap0` (`10.53.3.2`) → PC1 CU-CP (`10.53.1.10:38472`)
   - `IAB-DU dynamic bind ready`, `F1SetupResponse`, and `Cell was activated` (PCI=2) confirmed

---

### Stage 3 — PC3 Access-UE Relay All the Way Back to PC1 5G Core

1. **PC1 Terminal 3 (Data-plane iperf3 server on UPF gateway):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make pc1-iperf-server
   ```

2. **PC3 Terminal 1 (Duranta Access-UE on B210 #4, IMSI `001010123456781`):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make pc3-ue
   ```
   Wait for `Initial sync successful, PCI: 2` and `oaitun_ue1` receiving `10.45.0.x`.

3. **PC3 Terminal 2 (Stage 3 End-to-End Gate):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   sudo make verify-stage3
   ```
   **Pass criteria:**
   - Access-UE synced strictly to **PCI=2** (Hop-1 IAB-DU on PC2, NOT Donor-DU PCI=1)
   - `oaitun_ue1` UP with `10.45.x.x` IPv4 from PC1 Open5GS SMF/UPF
   - 10/10 (`0% loss`) ICMP ping to `10.45.0.1` over wireless access + IPC SHM + wireless backhaul
   - `iperf3` TCP and UDP throughput passes end-to-end

4. **Post-Run PCAP Conformance Verification (PC1, after Ctrl+C clean stop):**
   ```bash
   cd ~/5g-testbed/ota-b210-3pc
   make pc1-verify-pcaps
   ```

---

### Optional Stage 4 — Enable TS 33.501 NDS/IP IPsec ESP Encryption

Once Stages 1–3 pass cleanly:
1. Set `IAB_IPSEC_ENABLED=true` in `.env` on **PC1** and **PC2** (keeping matching `IAB_IPSEC_PSK_HEX` and `IAB_IPSEC_SPI_BASE`).
2. Re-run Stages 1–3!
3. Verify encrypted ESP SAs/SPDs on PC1 and PC2 with `sudo ip xfrm state` and `sudo ip xfrm policy`, and capture live IP proto 50 ESP frames on `ocudubap0` / `oaibap0` with `sudo tcpdump -i oaibap0 esp`.

---

## 5. Quick Troubleshooting Table

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `ref_locked=FALSE` or `Could not lock reference clock` | Missing/weak 10 MHz external ref or wrong cable | Check 10 MHz source (`0` to `+10 dBm`), verify `uhd_usrp_probe`, re-run `make preflight-*` |
| `1 PPS edge NOT detected` | Missing 1 PPS pulse or wrong voltage | Verify `3.3V–5V` 1 PPS connected to `PPS IN` on B210 |
| UHD `U` (underflow) / `O` (overflow) / `L` (late TX) | USB 2.0 port, powersave CPU governor, or shared xHCI hub on PC2 | Check `lsusb -t` (`5000M`), set CPU governor to `performance`, move PC2's 2nd B210 to a different USB 3.0 controller |
| IAB-MT fails RACH or low SNR | RF gain too high (LNA saturation) or too low | Adjust `DONOR_TX_GAIN`/`RX_GAIN` and `IAB_MT_RX_GAIN`/`TX_GAIN` in `.env` (remember OAI `ue-txgain` is attenuation!) |
| Stage 2 F1-C SCTP does not connect | PC2 `/32` routes missing or `rp_filter != 0` on PC1 `ocudubap0` | Run `sudo make pc2-routes` on PC2; verify `sysctl net.ipv4.conf.ocudubap0.rp_filter` is `0` on PC1 |
| Stage 3 fails with `synced directly to PCI: 1` | PC3 Access-UE hears PC1 Donor-DU louder than PC2 IAB-DU | Increase RF attenuation between PC1 & PC3, or set `RF_MODE=outofband` in `.env` on all 3 PCs |
