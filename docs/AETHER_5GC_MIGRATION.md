# Migrating from Open5GS to Intel Aether 5G Core (SD-Core)

This document details all architectural, protocol, configuration, and operational differences between **Open5GS** and the **Intel Aether 5G Core (SD-Core)** (`omec-project`), along with every change required to integrate Aether 5GC into this OCUDU (Split CU-CP / CU-UP / DU) + Duranta 5G NR UE Docker Compose workspace on Windows 11 + WSL2.

---

## 1. Executive Summary

| Dimension | Open5GS (Previous) | Intel Aether 5G Core / SD-Core (Current) |
| :--- | :--- | :--- |
| **Upstream Ecosystem** | `open5gs/open5gs` (PPA C daemons) | Linux Foundation Aether / Intel `omec-project` (`ghcr.io/omec-project/*`) |
| **Deployment Model** | 1 monolithic container running 11 C daemons + local MongoDB | Cloud-native microservice stack (15 core containers + 1 cert init container) across 3 Docker networks |
| **Control Plane Language** | C (`open5gs-*d`) | Go (`5gc-{nrf,udr,udm,ausf,pcf,nssf,amf,smf,webui}`, `simapp`) |
| **User Plane (UPF)** | `open5gs-upfd` with Linux kernel TUN (`ogstun`) | Intel BESS-UPF (`upf-bess:rel-2.7.2` + `upf-pfcp:rel-2.7.2` `pfcpiface` + `routectl`) |
| **N6 Data Plane Model** | UPF terminates `ogstun` (`10.45.0.1/16`) and acts as the gateway/endpoint | Bump-in-the-wire L3/GTP-U router bridging `access` (N3) ↔ `core` (N6) to a separate N6 Data Network (`aether-dn` at `10.53.20.2`) |
| **SBI Transport & Auth** | Plain HTTP (`127.0.0.x:7777`) via SCP (`127.0.0.200`) | Direct **HTTPS/TLS** with shared Root CA + per-NF leaf certificates and **NRF OAuth2** access tokens |
| **Configuration Model** | Static per-NF YAML (`amf.yaml`, `smf.yaml`, `upf.yaml`) + `open5gs-dbctl` | **Declarative, slice-centric**: `simapp` → `webui` REST (`:5000`) → MongoDB `rs0` → NF Config polling (`:5001`) |
| **Database** | Standalone MongoDB (`127.0.0.1:27017`) | MongoDB 8.0 **Replica Set (`rs0`)** with separate `aether` and `authentication` databases |
| **S-NSSAI Slice ID** | `SST=1` (no `SD` required) | **`SST=1, SD=0x010203`** (`66051` decimal / `"010203"` hex) required end-to-end across Core, RAN, and UE |
| **UE IP Allocation** | SMF/UPF assigns `10.45.0.2+` (`.1` reserved for `ogstun`) | BESS-UPF `pfcpiface` (`enable_ue_ip_alloc: true`) allocates starting at **`10.45.0.1`** from `10.45.0.0/16` |
| **Ping / iperf3 Target** | `10.45.0.1` (`open5gs` `ogstun`) | **`10.53.20.2`** (`aether-dn` on `aether_n6_net`) |

---

## 2. Target Architecture & Network Topology

```mermaid
flowchart LR
    UE["duranta-ue\n10.53.1.20\noaitun_ue1 (10.45.0.x)"]
    BRK["zmq-rf-broker\n10.53.1.15"]
    DU["ocudu-du\n10.53.1.12 / 10.53.2.12"]
    CUCP["ocudu-cu-cp\n10.53.1.10"]
    CUUP["ocudu-cu-up\n10.53.1.11 / 10.53.2.11"]

    subgraph AetherCP["Intel Aether 5GC Control Plane (aether_cp_net 10.53.10.0/24)"]
        AMF["aether-amf\nN2: 10.53.1.2:38412\nCP: 10.53.10.11"]
        SMF["aether-smf\n10.53.10.12\nPFCP :8805"]
        NRF["aether-nrf\n10.53.10.5"]
        UDM["UDM / UDR / AUSF\nPCF / NSSF"]
        WEBUI["aether-webui\n10.53.10.3 (:5000/:5001)"]
        SIMAPP["aether-simapp\n10.53.10.4"]
        MONGO["aether-mongodb (rs0)\n10.53.10.2"]
    end

    subgraph AetherUP["Intel Aether User Plane & N6"]
        UPF["aether-upf-bess + pfcp + routectl\nCP/N4: 10.53.10.20\naccess (N3): 10.53.1.3\ncore (N6): 10.53.20.3"]
        DN["aether-dn (N6 Data Network)\n10.53.20.2\nroute 10.45.0.0/16 via 10.53.20.3"]
    end

    UE <-->|"ZMQ RF"| BRK <-->|"ZMQ RF"| DU
    DU <-->|"F1-C (SCTP)"| CUCP
    DU <-->|"F1-U (GTP-U 10.53.2.0/24)"| CUUP
    CUCP <-->|"E1AP (SCTP)"| CUUP
    CUCP <-->|"N2 NGAP (SCTP 38412)"| AMF
    CUUP <-->|"N3 GTP-U (UDP 2152)"| UPF
    AMF <-->|"HTTPS SBI"| NRF
    AMF <-->|"HTTPS SBI"| SMF
    AMF <-->|"HTTPS SBI"| UDM
    SMF <-->|"N4 PFCP (UDP 8805)"| UPF
    SIMAPP -->|"REST :5000"| WEBUI --> MONGO
    UPF <-->|"N6 IPv4 (aether_n6_net)"| DN
```

### Container & Addressing Matrix (Pinned 2026 Official Releases)

| Container | Image | `ran_net` (`10.53.1.0/24`) | `aether_cp_net` (`10.53.10.0/24`) | `aether_n6_net` (`10.53.20.0/24`) | Role / Ports |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `aether-certs` | `aether-dn:ubuntu24.04` (init) | — | — | — | Generates shared CA + SBI TLS leaf certs into `aether-certs` volume |
| `aether-mongodb` | `mongo:8.0` | — | `10.53.10.2` (`mongodb`) | — | Single-node replica set `rs0` (`aether` + `authentication` DBs) |
| `aether-webui` | `ghcr.io/omec-project/5gc-webui:rel-3.1.7` | — | `10.53.10.3` (`webui`) | — | WebConsole/Config REST (`:5000`), NF Config service (`:5001`) |
| `aether-simapp` | `ghcr.io/omec-project/simapp:rel-1.10.2` | — | `10.53.10.4` (`simapp`) | — | Pushes `configs/aether/simapp.yaml` to `webui:5000` |
| `aether-nrf` | `ghcr.io/omec-project/5gc-nrf:rel-3.1.4` | — | `10.53.10.5` (`nrf`) | — | SBI discovery & OAuth2 JWT token signer (`:29510` HTTPS) |
| `aether-udr` | `ghcr.io/omec-project/5gc-udr:rel-3.1.3` | — | `10.53.10.6` (`udr`) | — | Unified Data Repository (`:29504` HTTPS) |
| `aether-udm` | `ghcr.io/omec-project/5gc-udm:rel-3.1.3` | — | `10.53.10.7` (`udm`) | — | Unified Data Management (`:29503` HTTPS) |
| `aether-ausf` | `ghcr.io/omec-project/5gc-ausf:rel-3.1.3` | — | `10.53.10.8` (`ausf`) | — | 5G-AKA Authentication Server (`:29509` HTTPS) |
| `aether-pcf` | `ghcr.io/omec-project/5gc-pcf:rel-3.2.4` | — | `10.53.10.9` (`pcf`) | — | Policy Control Function (`:29507` HTTPS) |
| `aether-nssf` | `ghcr.io/omec-project/5gc-nssf:rel-3.1.3` | — | `10.53.10.10` (`nssf`) | — | Network Slice Selection (`:29531` HTTPS) |
| `aether-amf` | `ghcr.io/omec-project/5gc-amf:rel-3.3.4` | **`10.53.1.2`** | `10.53.10.11` (`amf`) | — | N2 NGAP (SCTP `:38412`), SBI (`:29518` HTTPS), Prometheus (`:9089`) |
| `aether-smf` | `ghcr.io/omec-project/5gc-smf:rel-4.3.7` | — | `10.53.10.12` (`smf`) | — | SBI (`:29502` HTTPS), N4 PFCP (`:8805` UDP) |
| `aether-upf-bess` | `ghcr.io/omec-project/upf-bess:rel-2.7.2` | **`10.53.1.3`** (`access`) | `10.53.10.20` (`upf`) | **`10.53.20.3`** (`core`) | BESS userspace datapath (`up4.bess`, AF_PACKET, gRPC `:10514`) |
| `aether-upf-routectl` | `ghcr.io/omec-project/upf-pfcp:rel-2.7.2` | *(shared netns)* | *(shared netns)* | *(shared netns)* | Syncs Linux routes & ARP neighbors into BESS FIB (`:8081`) |
| `aether-upf-pfcp` | `ghcr.io/omec-project/upf-pfcp:rel-2.7.2` | *(shared netns)* | *(shared netns)* | *(shared netns)* | PFCP agent (`:8805` UDP) programming BESS PDR/FAR/QER (`:8080`) |
| `aether-dn` | `aether-dn:ubuntu24.04` | — | — | **`10.53.20.2`** (`dn`) | N6 Data Network router, NAT masquerade, `ping`/`iperf3`/`checksctp` |

---

## 3. Detailed Technical Differences: Aether SD-Core vs. Open5GS

### 3.1 Kubernetes-First Microservices Adapted to Docker Compose
Open5GS packages all NFs as lightweight C daemons that can run side-by-side in a single Linux container on loopback (`127.0.0.x`). Intel Aether SD-Core is engineered for Kubernetes (`omec-project/sdcore-helm-charts`) with separate containers per NF and a multi-container UPF pod (`bessd`, `routectl`, `pfcpiface`).

To run natively in Docker Compose without Kubernetes or Helm:
- We created a standalone, reusable `docker-compose.aether-core.yml` included via Docker Compose `include:` by `docker-compose.yml` and all IAB Compose files.
- The three UPF containers replicate a Kubernetes Pod by sharing the network namespace (`network_mode: "service:aether-upf-bess"`) and a shared UNIX socket volume (`aether-upf-share:/pod-share` for `/pod-share/notifycp` and `/pod-share/pfcpport`).
- Kubernetes-only HA/telemetry components (`sctplb`, `upfadapter`, `kafka`, `metricfunc`, `af`) are disabled (`enableSctpLb: false`, `enableUPFAdapter: false`, `enableKafka: false`), matching `aether-onramp`'s single-instance lab mode so `aether-amf` terminates N2 SCTP directly and `aether-smf` communicates directly with `upf:8805` over PFCP.

### 3.2 Dynamic Slice-Driven Configuration (`simapp` + `webui`) vs. Static YAML
In Open5GS, PLMN (`001/01`), TAC (`7`), S-NSSAI (`SST=1`), DNN (`internet`), UE subnet (`10.45.0.0/16`), and UPF address are statically configured in `amf.yaml`, `smf.yaml`, and `upf.yaml`, while subscribers are written directly into MongoDB via `open5gs-dbctl`.

In Intel Aether SD-Core:
- Control plane NFs (`amf`, `smf`, `nrf`, `udr`, `udm`, `ausf`, `pcf`, `nssf`) do **not** read PLMN/TAC/slice/UPF definitions from local YAML files. Instead, they poll `http://webui:5001/nfconfig/...` every 5 seconds.
- All operator topology and subscriber state is declared in **`configs/aether/simapp.yaml`** across three abstractions:
  1. **`subscribers`**: IMSI ranges (`001010123456780`–`001010123456789`), `plmnId: "00101"`, `key`, `opc`, and `sequenceNumber`.
  2. **`device-groups`**: Maps IMSIs and MSISDNs to an IP domain (`dnn: "internet"`, `ue-ip-pool: "10.45.0.0/16"`, DNS, MTU `1400`, QoS/AMBR).
  3. **`network-slices`**: Binds `slice-id` (`sst: "1"`, `sd: "010203"`), `site-device-group`, `application-filtering-rules` (`permit 0.0.0.0/0`), `gNodeBs` (`tac: 7`), `plmn` (`001/01`), and `upf` (`upf:8805`).
- `aether-simapp` posts these objects to `http://webui:5000/config/v1/...`, which populates both MongoDB databases (`aether` and `authentication`) and publishes updates to all polling NFs.

### 3.3 Mandatory S-NSSAI Slice Differentiator (`SD = 0x010203`)
In Open5GS, configuring `SST=1` with no Slice Differentiator (`SD`) works cleanly across AMF, SMF, OCUDU, and Duranta UE.

In Intel Aether SD-Core (`5gc-webui:rel-3.1.7` + `5gc-amf:rel-3.3.4`):
- When `sd` is left empty in `simapp.yaml`, `webconsole` (`configapi/slice_helpers.go`) still invokes `snssai.SetSd("")`, writing `"sd": ""` into the subscriber's MongoDB `amData` and `smData` documents.
- However, `webui`'s `/nfconfig/access-mobility` endpoint omits empty `sd`, delivering `Snssai{Sst: 1, Sd: <nil>}` to AMF.
- During Initial Registration, AMF compares the subscriber's `Sd: ""` against AMF's `Sd: <nil>`, fails the match, logs `allowed nssai list is nil`, and rejects the UE with `5GMM Cause #7 (5GS services not allowed)`.
- **Required change:** Configure a 6-hex-digit Slice Differentiator **`SD = 010203`** (`66051` decimal) consistently across:
  - Aether: `configs/aether/simapp.yaml` (`sd: "010203"`) and `configs/aether/nssfcfg.yaml` (`sd: "010203"`)
  - OCUDU CU-CP & DU: `sd: 66051` under `tai_slice_support_list` and `cell_cfg.slicing`
  - Duranta UE: `nssai_sd = 0x010203;` inside `uicc0.pdu_sessions`

### 3.4 Mandatory HTTPS/TLS on SBI and OAuth2 Token Signing
Open5GS uses unencrypted HTTP (`http://127.0.0.x:7777`) between NFs by default. Modern Intel Aether SD-Core (`rel-3.x` / `rel-4.x`) defaults to `scheme: https` on all SBI interfaces, and `5gc-nrf` signs OAuth2 access tokens using its SBI TLS private key (`sbi.tls.key`).

- **Required change:** Added `aether-certs` (`docker/aether-dn/gen-certs.sh`) as a one-shot init container that generates a shared Root CA (`/certs/ca.crt`), a combined CA bundle (`/certs/ca-bundle.crt`), and per-NF leaf certificates (`/certs/<nf>/tls.crt` & `tls.key`) with DNS + IP SANs, readable by non-root UID `1000`. All Go NFs mount `aether-certs:/certs:ro` with `SSL_CERT_FILE=/certs/ca-bundle.crt`.

### 3.5 BESS-UPF in `af_packet` Mode Without Hugepages or SR-IOV
Open5GS UPF runs purely in user/kernel space using a standard Linux TUN device (`ogstun`). Intel Aether's BESS-UPF defaults in production to DPDK + SR-IOV VFIO NICs + 1 GiB HugePages (which are not available in Docker Desktop on WSL2).

To run Intel's actual `upf-bess:rel-2.7.2` dataplane on Windows 11 + WSL2 + Docker Desktop:
- **`configs/aether/upf.jsonc`** sets:
  - `"mode": "af_packet"` (Linux raw packet sockets instead of DPDK PMD)
  - `"hwcksum": false` (software checksums for virtual veth/bridge NICs)
  - `"gtppsc": true` (5G NR PDU Session Container GTP-U extension header, required by OCUDU CU-UP)
  - `"ddp": false` (Intel E810 DDP only applies to DPDK mode)
  - Compact `table_sizes` (`pdrLookup: 4096`, `farLookup: 12288`, etc.) to minimize RAM footprint
- **`docker/aether-upf/bess-entrypoint.sh`**:
  - Starts `bessd` with **`-m 0 --iova=va -f --grpc_url=0.0.0.0:10514`** (`-m 0` disables hugepage allocation and uses `PlainPacketPool`; `--iova=va` is required for `af_packet`).
  - Deterministically renames the `10.53.1.3` (`ran_net`) interface to **`access`** and the `10.53.20.3` (`aether_n6_net`) interface to **`core`**, leaving `10.53.10.20` (`aether_cp_net`) as `eth0` for N4 PFCP.
  - Installs **`iptables -I OUTPUT -p icmp --icmp-type port-unreachable -j DROP`** so the Linux kernel does not reply with ICMP Port Unreachable when BESS processes UDP 2152 GTP-U packets in userspace via `af_packet`.
  - Runs `bessctl run /opt/bess/bessctl/conf/up4` to load the 5G UPF BESS pipeline.
  - Periodically pings `10.53.20.2` (`aether-dn`) and `10.53.1.11` (`ocudu-cu-up`) so Linux ARP neighbor entries stay populated for `aether-upf-routectl` to sync into BESS's L2 FIB.

### 3.6 Separate N6 Data Network (`aether-dn`) & UE IP Allocation Offset
- In Open5GS, `ogstun` holds `10.45.0.1/16`, so UEs receive `10.45.0.2+` and `make ping-test` pings `10.45.0.1`.
- In Aether BESS-UPF, `upf` does not terminate `ogstun`; it forwards decapsulated UE IPv4 packets out its `core` (N6) interface (`10.53.20.3`) toward an external N6 router. Furthermore, when `pfcpiface` allocates UE IPs (`enable_ue_ip_alloc: true` on `10.45.0.0/16`), it allocates **`10.45.0.1`** to the very first UE session.
- **Required change:** Added `aether-dn` (`docker/aether-dn/`) on `aether_n6_net` (`10.53.20.2`) with static return route `10.45.0.0/16 via 10.53.20.3`, NAT masquerade, `iperf3`, `ping`, and `checksctp`. Updated `Makefile` (`ping-test`, `check-sctp`) and `scripts/run_e2e_baseline.py` to target **`10.53.20.2`**.

### 3.7 AMF `/healthz` and Repeat-Run FSM Behavior
Two subtle Aether AMF (`rel-3.3.4`) operational behaviors surfaced during testing:
1. **AMF `/healthz` on `:9089`:** By design (for Kubernetes liveness recovery), Aether AMF's `/healthz` reports healthy before any gNB connects, healthy while at least one gNB is connected, and **HTTP 503 Unhealthy** once the last gNB disconnects. In a dev workspace where `ocudu-cu-cp` is started and stopped between tests, Docker healthchecks must probe the AMF SBI port (`nc -z 127.0.0.1 29518`) rather than `/healthz`.
2. **Stale `DeregistrationInitiated` FSM across abrupt test teardowns:** When `duranta-ue` initiates deregistration on `SIGTERM` and `ocudu-cu-cp` disconnects with `NG Reset` before `UE Context Release Complete`, AMF's in-memory UE context can remain in `DeregistrationInitiated`, causing a subsequent `Registration Request` (`0x41`) from the same IMSI to log `state mismatch` and reset silently. `scripts/run_e2e_baseline.py` now performs a clean `aether-amf` restart (~6 s) in `prepare_clean_state()` before each test run so consecutive runs are 100% repeatable.

### 3.8 MongoDB Replica Set Requirement
Open5GS runs against a standalone `mongod` instance. Aether SD-Core NFs (`webui`, `nrf`, `udr`, `pcf`, `amf`, `smf`) are configured for replica-set connection URIs (`mongodb://mongodb:27017/?replicaSet=rs0`). `aether-mongodb` launches `mongod --bind_ip_all --replSet rs0` and initializes `rs0` automatically in its Docker healthcheck.

---

## 4. Summary of Workspace Changes

### Added Files
- `docker-compose.aether-core.yml` — Reusable Intel Aether 5G Core Compose stack (16 services, 3 networks, 3 volumes)
- `docker/aether-dn/Dockerfile`, `entrypoint.sh`, `gen-certs.sh` — N6 Data Network router/test endpoint (`aether-dn`) & SBI TLS certificate generator (`aether-certs`)
- `docker/aether-upf/bess-entrypoint.sh` — Deterministic `access`/`core` interface naming, `iptables` rule, non-hugepage `bessd` startup, `up4.bess` loader, and ARP keepalive
- `configs/aether/` — Full NF and UPF configurations:
  - `webuicfg.yaml`, `simapp.yaml`, `nrfcfg.yaml`, `udrcfg.yaml`, `udmcfg.yaml`, `ausfcfg.yaml`, `pcfcfg.yaml`, `nssfcfg.yaml`, `amfcfg.yaml`, `smfcfg.yaml`, `uerouting.yaml`, `upf.jsonc`
- `docs/AETHER_5GC_MIGRATION.md` — This migration & comparison guide

### Updated Files
- `docker-compose.yml` & all 5 IAB Compose files (`docker-compose.iab-1hop.yml`, `docker-compose.iab-2hop.yml`, `docker-compose.iab-nrdc.yml`, `docker-compose.iab-phase9.yml`, `docker-compose.miab-interdonor.yml`) — Swapped inline `open5gs` service for `include: [docker-compose.aether-core.yml]` and updated CU-CP dependencies to `aether-amf` & `aether-upf-pfcp`
- `configs/ocudu/cu_cp*.yml` & `configs/ocudu/du_*.yml` — Added `sd: 66051` (`0x010203`) to `tai_slice_support_list` and `cell_cfg.slicing`; updated comments in `cu_cp.yml` / `cu_up.yml`
- `configs/duranta/ue_*.conf` — Added `nssai_sd = 0x010203;` to `uicc0.pdu_sessions`
- `Makefile` — Updated `check-sctp` (`aether-dn`), `ping-test` (`10.53.20.2`), `logs-core`, `shell-core`, added `shell-upf`, updated `help`
- `.env.example` — Updated core defaults (`UE_POOL=10.45.0.0/16`, `N6_PING_TARGET=10.53.20.2`)
- `scripts/run_e2e_baseline.py` — Updated health checks for all Aether 5GC services, SCTP check via `aether-dn`, clean `aether-amf` reset between runs, `10.45.x.x` TUN check, and N6 ping verification against `10.53.20.2`
- `scripts/verify_iab_pcap.py` — Updated `phase0-baseline` NGSetup description to generic `5GC AMF`
- `README.md`, `AGENTS.md`, `.agents/skills/{build-and-test-5g-stack,debug-5g-interfaces}/SKILL.md` — Updated documentation and AI workspace instructions for Intel Aether 5GC

> **Note on Legacy Open5GS & Bare-Metal OTA Files:** `configs/open5gs/`, `docker/open5gs/`, and the standalone 3-PC bare-metal USRP B210 folder `ota-b210-3pc/` are retained untouched for historical reference; no active Docker Compose stack references `open5gs`.

---

## 5. Verification Results

All checks were executed on branch `feat/aether-5gc` against the live Intel Aether SD-Core + OCUDU + Duranta stack:

1. **Compose Validation:** All 6 Compose files (`docker-compose.yml`, `iab-1hop`, `iab-2hop`, `iab-nrdc`, `iab-phase9`, `miab-interdonor`) passed `docker compose -f <file> config -q`.
2. **Kernel SCTP:** `make check-sctp` (`docker exec aether-dn checksctp`) → `SCTP supported`.
3. **Core Bring-Up:** `make up` brought all 16 Aether services healthy; `aether-simapp` returned HTTP 200 for device-group `workspace-group` and slice `slice1`; `aether-smf` established PFCP association with `aether-upf-pfcp` (`10.53.10.20:8805`); `aether-upf-routectl` synced both `access` (`10.53.1.11` CU-UP) and `core` (`10.53.20.2` DN) MAC/route entries into BESS.
4. **Workspace Regression Checks:**
   - `make verify-traceability` → PASS (31 requirements, 9 PCAP profiles, BAP & MAC vectors)
   - `make verify-ota-hil` → PASS (5 OTA HIL configs + telemetry self-tests)
5. **Consecutive End-to-End 5G SA Tests (`make e2e-baseline` × 2 back-to-back):**
   - **Run 1:** CU-CP NGAP Setup (`10.53.1.2:38412`) → CU-UP E1 Setup → DU F1 Setup & Cell Activation → Duranta UE 5G-AKA Auth & Registration → PDU Session Establishment → `oaitun_ue1` assigned **`10.45.0.2/32`** → 5/5 ICMP echo replies from **`10.53.20.2`** (`0% packet loss`) → `phase0-baseline` tshark PCAP checks PASS.
   - **Run 2:** Clean `aether-amf` + `zmq-rf-broker` reset → `oaitun_ue1` assigned **`10.45.0.3/32`** → 5/5 ICMP echo replies from **`10.53.20.2`** (`0% packet loss`) → `phase0-baseline` tshark PCAP checks PASS.

---

## 6. Operational Quick Reference

```bash
# Bring up Intel Aether 5GC + ZMQ broker + OCUDU/Duranta containers
make up

# Inspect Aether 5GC status and logs
docker compose ps
make logs-core

# Run automated E2E 5G SA test (RAN + UE + N3/N6 ping + PCAP verification)
make e2e-baseline

# Inspect BESS-UPF pipeline & PFCP metrics
make shell-upf
bessctl show pipeline
wget -qO- http://127.0.0.1:8080/metrics | head -n 30
wget -qO- http://127.0.0.1:8081/status

# Add or modify subscribers / slices
# Edit configs/aether/simapp.yaml, then:
docker compose restart aether-simapp
```
