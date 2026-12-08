---
description: Workspace architecture, 5G addressing, build/run commands, and multi-repo git rules for OCUDU (CU-CP/CU-UP/DU) + Duranta UE + Open5GS.
---

# OCUDU + Duranta 5G Development Workspace

This workspace runs a 5-container **5G Standalone (SA) split RAN** development stack on **Windows 11 + Docker Desktop + WSL2 (custom SCTP kernel)** using **ZeroMQ (ZMQ)** virtual RF (no physical SDR hardware required).

## Repository Layout & Git Rules

This directory contains **three independent git repositories**. Never commit `src/` into the workspace repo (it is gitignored):

| Path | Repo | Default Branch | Purpose |
| :--- | :--- | :--- | :--- |
| `.` (workspace root) | Workspace repo | `main` | `docker-compose.yml`, Dockerfiles, `configs/`, `scripts/`, `Makefile`, `.agents/` |
| `src/ocudu` | OCUDU fork (`origin` = user fork, `upstream` = `gitlab.com/ocudu/ocudu`) | `main` | C++20 5G CU-CP (`ocucp`), CU-UP (`ocuup`), DU (`odu`) |
| `src/openairinterface5g` | Duranta fork (`origin` = user fork, `upstream` = `duranta-project/openairinterface5g`) | `develop` | C/C++ 5G NR UE (`nr-uesoftmodem`) + `oai_zmqdevif` |

- Always run `git` inside the specific repo you modified (`src/ocudu`, `src/openairinterface5g`, or workspace root).
- Keep all Linux scripts, Makefiles, YAML, and `.conf` files using **LF** line endings.

## 5-Container Architecture & Addressing

All containers run inside WSL2 Docker networks so SCTP (NGAP/E1AP/F1AP), GTP-U (N3/F1-U), and ZMQ (TCP) stay container-to-container:

| Container | Binary / Role | `ocudu_ran_net` (`10.53.1.0/24`) | `ocudu_f1u_net` (`10.53.2.0/24`) | Config File |
| :--- | :--- | :--- | :--- | :--- |
| `open5gs` | Open5GS 5GC + MongoDB | `10.53.1.2` | — | `configs/open5gs/{amf,smf,upf}.yaml` |
| `ocudu-cu-cp` | `ocucp` (N2, E1, F1-C) | `10.53.1.10` | — | `configs/ocudu/cu_cp.yml` |
| `ocudu-cu-up` | `ocuup` (E1, N3, F1-U) | `10.53.1.11` | `10.53.2.11` | `configs/ocudu/cu_up.yml` |
| `ocudu-du` | `odu` (F1-C, F1-U, ZMQ) | `10.53.1.12` | `10.53.2.12` | `configs/ocudu/du_zmq.yml` |
| `duranta-ue` | `nr-uesoftmodem` (ZMQ) | `10.53.1.20` | — | `configs/duranta/ue_zmq.conf` |

### Synchronized 5G Parameters (Keep Aligned Across All Configs)
- **PLMN:** `00101` (`MCC=001`, `MNC=01`) | **TAC:** `7` | **S-NSSAI:** `SST=1` | **DNN:** `internet`
- **Test USIM:** `IMSI=001010123456780`, `K=00112233445566778899aabbccddeeff`, `OPc=63bfa50ee6523365ff14c1f45f88737d`
- **Cell (Band n78 TDD):** `dl_arfcn: 632628` (`3489.42 MHz`), `20 MHz` (`51 PRBs`), `30 kHz SCS` (`numerology = 1`), `23.04 Msps` (`E = 1` 3/4 FFT)
- **ZMQ Sockets:** DU TX `tcp://10.53.1.12:4556` → UE RX; UE TX `tcp://10.53.1.20:4557` → DU RX

## Development & Build Conventions

- **Never rebuild Docker images for source edits.** Sources are bind-mounted and builds persist in Docker volumes (`ocudu-build`, `ocudu-ccache`, `duranta-build`, `duranta-ccache`).
- **OCUDU builds once for all 3 RAN containers** (shared `ocudu-build` volume):
  - `make build-ocudu` → incremental Ninja + ccache build of `ocucp`, `ocuup`, `odu` (`RelWithDebInfo`)
- **Duranta UE builds inside `duranta-ue`:**
  - `make build-duranta` → incremental Ninja + ccache build of `nr-uesoftmodem` + `liboai_zmqdevif.so`
- **Startup order:** `open5gs` (`make up`) → `make run-cu-cp` → `make run-cu-up` → `make run-du` → `make run-ue`
- **End-to-end verification:** `make ping-test` (pings `10.45.0.1` over `oaitun_ue1`)
- **Logs & PCAPs:** Written to `./logs/{open5gs,ocudu,duranta}/` and `./pcaps/` (NGAP, E1AP, F1AP, F1-U, N3, MAC).

## Known Pitfalls (Do Not Regress)

1. **64-bit frequency literal in `configs/duranta/ue_zmq.conf`:** Always keep the `L` suffix on `C = 3489420000L;` (libconfig overflows 32-bit int without it).
2. **WSL2 SCTP kernel requirement:** Both `kernel=` (`bzImage-sctp`) and `kernelModules=` (`modules-sctp.vhdx`) must match in `C:\Users\<user>\.wslconfig`; verify with `make check-sctp`.
3. **Never move builds to `/mnt/c/...`:** Always keep this workspace on WSL2 `ext4` (`~/ocudu-duranta-5g-workspace`) for native C/C++ build speed.
