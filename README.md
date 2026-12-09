# OCUDU (Split CU-CP / CU-UP / DU) + Duranta 5G UE + Open5GS Dev Workspace

A 5-container Docker Compose development workspace for writing, compiling, debugging, and testing **OCUDU** (`gitlab.com/ocudu/ocudu`) and **Duranta 5G NR UE** (`github.com/duranta-project/openairinterface5g`) on **Windows 11 + Docker Desktop + WSL2** using **ZeroMQ (ZMQ)** virtual RF—no SDR/USRP hardware required.

---

## Architecture & Addressing

All control-plane (SCTP), user-plane (GTP-U/UDP), and virtual RF (ZMQ/TCP) traffic stays inside two isolated Docker bridge networks (`ocudu_ran_net` and `ocudu_f1u_net`), avoiding Windows host SCTP port-forwarding issues:

| Container | Binary / Stack | `ran_net` (`10.53.1.0/24`) | `f1u_net` (`10.53.2.0/24`) | Interfaces |
| :--- | :--- | :--- | :--- | :--- |
| **`open5gs`** | Open5GS 5G SA Core + MongoDB | `10.53.1.2` | — | N2 NGAP (SCTP `38412`), N3 GTP-U (UDP `2152`), `ogstun` (`10.45.0.1/16`) |
| **`ocudu-cu-cp`** | `ocucp` (CU Control Plane) | `10.53.1.10` | — | N2 → `10.53.1.2`, E1AP bind `10.53.1.10`, F1AP bind `10.53.1.10` |
| **`ocudu-cu-up`** | `ocuup` (CU User Plane) | `10.53.1.11` | `10.53.2.11` | E1AP → `10.53.1.10`, N3 bind `10.53.1.11`, F1-U bind `10.53.2.11` |
| **`ocudu-du`** | `odu` (Distributed Unit) | `10.53.1.12` | `10.53.2.12` | F1AP → `10.53.1.10`, F1-U bind `10.53.2.12`, ZMQ TX `4556` / RX `10.53.1.20:4557` |
| **`duranta-ue`** | `nr-uesoftmodem` (`oai_zmqdevif`) | `10.53.1.20` | — | ZMQ TX `4557` / RX `10.53.1.12:4556`, `oaitun_ue1` (UE PDU session) |

### Synchronized 5G Parameters
- **PLMN:** `00101` (`MCC=001`, `MNC=01`) | **TAC:** `7` | **S-NSSAI:** `SST=1` | **DNN:** `internet`
- **Cell:** Band **n78 TDD**, `ARFCN 632628` (`3489.42 MHz`), `20 MHz` (`51 PRBs`), `30 kHz SCS`, `23.04 Msps` (`E=1` 3/4 FFT)
- **Test USIM:** `IMSI=001010123456780`, `K=00112233445566778899aabbccddeeff`, `OPc=63bfa50ee6523365ff14c1f45f88737d`

---

## First-Time Windows 11 Setup

### 1. Prerequisites on Windows 11
1. Install **WSL2 with Ubuntu 24.04** (if not already installed):
   ```powershell
   wsl --install -d Ubuntu-24.04
   ```
2. Install **Docker Desktop for Windows** (`winget install Docker.DockerDesktop`):
   - In Docker Desktop → **Settings → General**, confirm **Use the WSL 2 based engine** is enabled.
   - In **Settings → Resources → WSL Integration**, enable integration for your `Ubuntu-24.04` distro.
3. In VS Code, install the **WSL** (`ms-vscode-remote.remote-wsl`) and **C/C++** (`ms-vscode.cpptools`) extensions.

### 2. Enable SCTP in the WSL2 Kernel (One-Time, Required)
Microsoft's default WSL2 kernel disables `CONFIG_IP_SCTP`, which is required by Open5GS AMF (N2) and OCUDU (E1AP & F1AP). Modern WSL 2.3+ and Docker Desktop also require a matching `modules-sctp.vhdx` (`kernelModules=`) so Docker Desktop can load its filesystem modules (`iso9660`, etc.).

1. Open your **WSL2 Ubuntu** terminal and run the kernel + modules build script (takes ~5–15 minutes on first run; ~30 seconds if re-running to generate `modules-sctp.vhdx`):
   ```bash
   /mnt/c/Users/Austin/.gemini/antigravity/scratch/ocudu-duranta-5g-workspace/scripts/build-wsl2-sctp-kernel.sh
   ```
2. Back in **Windows PowerShell**, install both `kernel=` and `kernelModules=` into `C:\Users\Austin\.wslconfig`, restart WSL2, and verify both `/lib/modules/$(uname -r)` and SCTP:
   ```powershell
   .\scripts\install-wslconfig.ps1
   ```
   *(Quit Docker Desktop before running `install-wslconfig.ps1`, then reopen Docker Desktop afterward.)*

### 3. Sync Workspace to WSL2 `ext4` (Recommended for Fast C++ Builds)
Compiling OCUDU and Duranta on `/mnt/c/...` (Windows NTFS) is 5–10× slower than native Linux `ext4`. Copy this workspace into WSL2's home directory:
```powershell
.\scripts\sync-to-wsl.ps1
```
Then open it in VS Code Remote-WSL:
```powershell
code --remote wsl+Ubuntu-24.04 ~/ocudu-duranta-5g-workspace
```

---

## Building and Running the 5G SA Split Stack

Run these commands inside your **WSL2 Ubuntu terminal** in `~/ocudu-duranta-5g-workspace`:

### 1. Clone Repos, Build Images, and Compile Binaries
```bash
make env             # Creates .env from .env.example (adjust BUILD_JOBS if desired)
make clone           # Clones OCUDU (src/ocudu) and Duranta (src/openairinterface5g)
make images          # Builds all 3 dev container images (open5gs-dev, ocudu-dev, duranta-ue-dev)
make up              # Starts all 5 containers (Open5GS running, RAN/UE ready in dev mode)
make check-sctp      # Confirms SCTP works inside Docker containers
make build-ocudu     # Compiles ocucp, ocuup, odu ONCE into shared ocudu-build volume
make build-duranta   # Compiles nr-uesoftmodem + liboai_zmqdevif.so into duranta-build volume
```

#### Building Individual Container Images
You only need to rebuild a Docker image when modifying files under `docker/<component>/` (source edits in `src/` only require `make build-ocudu` or `make build-duranta`). All 3 OCUDU containers share the single `ocudu-dev:ubuntu24.04` image:

| Container(s) | Image | Dockerfile | Build Image | Recreate Without Restarting Others |
| :--- | :--- | :--- | :--- | :--- |
| **`open5gs`** | `open5gs-dev:ubuntu24.04` | `docker/open5gs/Dockerfile` | `docker compose build open5gs` | `docker compose up -d --no-deps open5gs` |
| **`ocudu-cu-cp`**, **`ocudu-cu-up`**, **`ocudu-du`** | `ocudu-dev:ubuntu24.04` | `docker/ocudu/Dockerfile` | `docker compose build ocudu-cu-cp` | `docker compose up -d --no-deps ocudu-cu-cp ocudu-cu-up ocudu-du` |
| **`duranta-ue`** | `duranta-ue-dev:ubuntu24.04` | `docker/duranta-ue/Dockerfile` | `docker compose build duranta-ue` | `docker compose up -d --no-deps duranta-ue` |

*(Add `--no-cache` to `docker compose build` if you want a clean image rebuild from scratch, or run `make images` to rebuild all 3 images at once.)*

### 2. Launch the Split 5G Stack (4 Terminals, In Order)
Open 4 terminals (or VS Code tasks via `Terminal → Run Task`):
```bash
# Terminal 1 — OCUDU CU-CP (connects to Open5GS AMF over N2 SCTP)
make run-cu-cp

# Terminal 2 — OCUDU CU-UP (connects to CU-CP over E1 SCTP & UPF over N3)
make run-cu-up

# Terminal 3 — OCUDU DU (connects to CU-CP over F1-C, CU-UP over F1-U, opens ZMQ RF)
make run-du

# Terminal 4 — Duranta 5G NR UE (attaches over ZMQ, establishes PDU session & oaitun_ue1)
make run-ue
```

### 3. Verify End-to-End 5G Data Plane
Once `duranta-ue` reports an assigned IP on `oaitun_ue1` (e.g. `10.45.0.2`), run:
```bash
make ping-test
```
You can also run `iperf3` between `open5gs` (`10.45.0.1`) and `duranta-ue` (`oaitun_ue1`), or open the auto-generated packet captures in `./pcaps/` (`cu_cp_ngap.pcap`, `cu_cp_e1ap.pcap`, `cu_cp_f1ap.pcap`, `cu_up_f1u.pcap`, `cu_up_n3.pcap`, `du_mac.pcap`) directly in **Wireshark** on Windows!

---

## Day-to-Day Development Workflow

- **Edit code normally** in VS Code (`src/ocudu/...` or `src/openairinterface5g/...`).
- **Incremental rebuilds take seconds** because `ocudu-build`, `duranta-build`, and `ccache` persist in Docker volumes:
  - `make build-ocudu` rebuilds `ocucp`, `ocuup`, and `odu` once and makes them immediately available to all 3 OCUDU containers.
  - `make build-duranta` rebuilds `nr-uesoftmodem` and `liboai_zmqdevif.so`.
- **Interactive debugging (`gdb`):** All RAN/UE containers have `SYS_PTRACE` and `seccomp:unconfined` enabled (`RelWithDebInfo` build type):
  ```bash
  make shell-du
  gdb --args /workspace/ocudu-build/apps/du/odu -c /configs/du_zmq.yml
  ```
- **Auto-start mode:** Once binaries are compiled, set `RUN_MODE=auto` in `.env` if you want `docker compose up` to launch all 5 components automatically without running them manually.

---

## Troubleshooting

- **`Protocol not supported` / `checksctp` fails:** Your WSL2 VM is still running the stock Microsoft kernel. Re-run `.\scripts\install-wslconfig.ps1`, restart Docker Desktop, and verify `uname -a` shows your custom kernel build.
- **Duranta `oai_zmqdevif` plugin name or build flags changed on `develop`:** Check `src/openairinterface5g/radio/zmq/README.md` inside the cloned Duranta repo; you can run custom `cmake` / `build_oai` commands directly via `make shell-ue`.
- **Stale ZMQ sockets on restart:** Stop `duranta-ue` and `ocudu-du` (`Ctrl+C`), wait 1–2 seconds for TCP sockets to close, then start `ocudu-du` followed by `duranta-ue`.
- **OAI UE crash reading frequency:** Keep the `L` suffix on `C = 3489420000L;` in `configs/duranta/ue_zmq.conf` (required by libconfig for 64-bit integers).
