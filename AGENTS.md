---
description: Workspace architecture, 5G addressing, build/run commands, and multi-repo git rules for OCUDU (CU-CP/CU-UP/DU) + Duranta UE + Intel Aether 5G Core (SD-Core).
---

# OCUDU + Duranta 5G Development Workspace

This workspace runs a **5G Standalone (SA) split RAN** development stack with **Intel Aether 5G Core (SD-Core)** on **Windows 11 + Docker Desktop + WSL2 (custom SCTP kernel)** using **ZeroMQ (ZMQ)** virtual RF (no physical SDR hardware required).

## Repository Layout & Git Rules

This directory contains **three independent git repositories**. Never commit `src/` into the workspace repo (it is gitignored):

| Path | Repo | Default Branch | Purpose |
| :--- | :--- | :--- | :--- |
| `.` (workspace root) | Workspace repo | `main` | `docker-compose.yml`, Dockerfiles, `configs/`, `scripts/`, `Makefile`, `.agents/` |
| `src/ocudu` | OCUDU fork (`origin` = user fork, `upstream` = `gitlab.com/ocudu/ocudu`) | `main` | C++20 5G CU-CP (`ocucp`), CU-UP (`ocuup`), DU (`odu`) |
| `src/openairinterface5g` | Duranta fork (`origin` = user fork, `upstream` = `duranta-project/openairinterface5g`) | `develop` | C/C++ 5G NR UE (`nr-uesoftmodem`) + `oai_zmqdevif` |

- Always run `git` inside the specific repo you modified (`src/ocudu`, `src/openairinterface5g`, or workspace root).
- Keep all Linux scripts, Makefiles, YAML, and `.conf` files using **LF** line endings.

## Architecture & Addressing

All containers run inside WSL2 Docker networks so SCTP (NGAP/E1AP/F1AP), HTTPS SBI, PFCP (N4), GTP-U (N3/F1-U), N6 IPv4, and ZMQ (TCP) stay container-to-container (`docker-compose.aether-core.yml` is included by `docker-compose.yml` and all IAB Compose files):

| Container(s) | Binary / Role | `ocudu_ran_net` (`10.53.1.0/24`) | `ocudu_f1u_net` (`10.53.2.0/24`) | `aether_cp_net` / `aether_n6_net` | Config File(s) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `aether-amf` | Intel Aether AMF (N2, SBI) | `10.53.1.2` | — | `10.53.10.11` | `configs/aether/amfcfg.yaml` |
| `aether-upf-{bess,pfcp,routectl}` | Intel Aether BESS-UPF (`af_packet`, N3/N4/N6) | `10.53.1.3` (`access`) | — | `10.53.10.20` (N4), `10.53.20.3` (`core`) | `configs/aether/upf.jsonc` |
| `aether-dn` | N6 Data Network router/NAT/endpoint | — | — | `10.53.20.2` (N6) | `docker/aether-dn/entrypoint.sh` |
| `aether-{mongodb,webui,simapp,nrf,udr,udm,ausf,pcf,nssf,smf,af}` | Aether 5GC Control Plane + AF (N5) + MongoDB `rs0` | — | — | `10.53.10.2–13` | `configs/aether/*.yaml` |
| `ims-{dns,mysql,pyhss,icscf,scscf,smsc,pcscf,rtpengine}` | Kamailio IMS + PyHSS + RTPengine + DNS | — | — | `10.53.20.10–20` (N6), `10.53.10.21` (P-CSCF CP) | `configs/ims/*`, `docker-compose.aether-ims.yml` |
| `ocudu-cu-cp` | `ocucp` (N2, E1, F1-C) | `10.53.1.10` | — | — | `configs/ocudu/cu_cp.yml` |
| `ocudu-cu-up` | `ocuup` (E1, N3, F1-U) | `10.53.1.11` | `10.53.2.11` | — | `configs/ocudu/cu_up.yml` |
| `ocudu-du` | `odu` (F1-C, F1-U, ZMQ) | `10.53.1.12` | `10.53.2.12` | — | `configs/ocudu/du_zmq_broker.yml` |
| `zmq-rf-broker` | ZMQ Virtual RF Broker | `10.53.1.15` | — | — | `configs/broker/baseline_1du_1ue.conf` |
| `duranta-ue` | `nr-uesoftmodem` (ZMQ) | `10.53.1.20` | — | — | `configs/duranta/ue_zmq_broker.conf` |

### Synchronized 5G Parameters (Keep Aligned Across All Configs)
- **PLMN:** `00101` (`MCC=001`, `MNC=01`) | **TAC:** `7` | **S-NSSAI:** `SST=1`, **`SD=0x010203`** (`66051` decimal / `"010203"` hex — required by Aether WebUI/AMF) | **DNNs:** `internet`, `ims`
- **Test USIM:** `IMSI=001010123456780` (`.780`–`.789` provisioned in `configs/aether/simapp.yaml` & `configs/ims/provision/subscribers.json`, MSISDNs `9000000001`–`9000000010`), `K=00112233445566778899aabbccddeeff`, `OPc=63bfa50ee6523365ff14c1f45f88737d`
- **Cell (Band n78 TDD):** `dl_arfcn: 632628` (`3489.42 MHz`), `20 MHz` (`51 PRBs`), `30 kHz SCS` (`numerology = 1`), `23.04 Msps` (`E = 1` 3/4 FFT)
- **UE IP Pools & N6 Targets:** `internet` Pool `10.45.0.0/16` (`oaitun_ue1`), `ims` Pool `10.46.0.0/16` (`oaitun_ims1`); N6 DN `10.53.20.2` (`aether-dn`), IMS DNS `10.53.20.10`, P-CSCF/RTPengine `10.53.20.20` (`ims.mnc001.mcc001.3gppnetwork.org`)

## Development & Build Conventions

- **Never rebuild Docker images for source edits.** Sources are bind-mounted and builds persist in Docker volumes (`ocudu-build`, `ocudu-ccache`, `duranta-build`, `duranta-ccache`).
- **OCUDU builds once for all 3 RAN containers** (shared `ocudu-build` volume):
  - `make build-ocudu` → incremental Ninja + ccache build of `ocucp`, `ocuup`, `odu` (`RelWithDebInfo`)
- **Duranta UE builds inside `duranta-ue`:**
  - `make build-duranta` → incremental Ninja + ccache build of `nr-uesoftmodem` + `liboai_zmqdevif.so`
- **Startup order:** Intel Aether 5GC + Kamailio IMS (`make up`) → `make run-cu-cp` → `make run-cu-up` → `make run-du` → `make run-ue` (or `make run-ue-ims` for dual-PDU `internet` + `ims`)
- **End-to-end verification:** `make ping-test` (pings Aether N6 DN `10.53.20.2` over `oaitun_ue1`), `make e2e-baseline` (automated E2E + PCAP verification), or `make e2e-ims` (automated dual-PDU VoNR SIP/RTP + N5 QoS bearer + SMSoIMS verification)
- **Logs & PCAPs:** Aether 5GC logs via `make logs-core`, Kamailio IMS + AF logs via `make logs-ims`; RAN/UE logs in `./logs/{ocudu,duranta}/` and PCAPs in `./pcaps/` (NGAP, E1AP, F1AP, F1-U, N3, MAC).

## Known Pitfalls (Do Not Regress)

1. **64-bit frequency literal in `configs/duranta/ue_*.conf`:** Always keep the `L` suffix on `C = 3489420000L;` (libconfig overflows 32-bit int without it).
2. **Non-empty S-NSSAI `SD` for Intel Aether SD-Core:** Always keep `sd: "010203"` (Aether), `sd: 66051` (OCUDU), and `nssai_sd = 0x010203;` (Duranta) synchronized; omitting `sd` causes Aether AMF `allowed nssai list is nil`.
3. **WSL2 SCTP kernel requirement:** Both `kernel=` (`bzImage-sctp`) and `kernelModules=` (`modules-sctp.vhdx`) must match in `C:\Users\<user>\.wslconfig`; verify with `make check-sctp`.
4. **Never move builds to `/mnt/c/...`:** Always keep this workspace on WSL2 `ext4` (`~/ocudu-duranta-5g-workspace`) for native C/C++ build speed.
