# Kamailio Voice (VoNR) & IMS Integration on Intel Aether 5G Core

This document describes the architecture, integration steps, added capabilities, operational workflows, and verified test results for adding **Kamailio IMS** (P-CSCF, I-CSCF, S-CSCF, SMSC), **PyHSS**, **RTPengine**, **3GPP IMS DNS**, and the **Intel Aether Application Function (`aether-af`, N5)** to the OCUDU + Duranta 5G SA + Intel Aether 5G Core (SD-Core) workspace.

---

## 1. Architecture Overview

The workspace integrates the official Intel Aether IMS stack (`aetherproject/ims-*:rel-1.2.1` + `ghcr.io/omec-project/5gc-af:rel-1.0.1`) directly onto the existing `aether_n6_net` (`10.53.20.0/24`) and `aether_cp_net` (`10.53.10.0/24`) Docker bridge networks—keeping all SIP, Diameter Cx, N5 HTTP/HTTPS, RTP, GTP-U, and SCTP traffic isolated container-to-container without `network_mode: host`.

```mermaid
flowchart LR
  subgraph RAN["5G SA Split RAN + UE (ZMQ Virtual RF)"]
    UE["duranta-ue\noaitun_ue1: 10.45.x.x (internet)\noaitun_ims1: 10.46.x.x (ims)"]
    DU["ocudu-du\n10.53.1.12"]
    CUUP["ocudu-cu-up\n10.53.1.11"]
    CUCP["ocudu-cu-cp\n10.53.1.10"]
    UE <-->|"ZMQ RF"| DU
    DU <-->|"F1-U"| CUUP
    DU <-->|"F1-C"| CUCP
    CUCP <-->|"E1"| CUUP
  end

  subgraph Core["Intel Aether 5GC (SD-Core)"]
    AMF["aether-amf\n10.53.1.2 / 10.53.10.11"]
    SMF["aether-smf\n10.53.10.12"]
    PCF["aether-pcf\n10.53.10.9"]
    AF["aether-af (N5)\n10.53.10.13\nNB :7782 | SBI :29520"]
    UPF["aether-upf-bess\nN3: 10.53.1.3\nN6: 10.53.20.3"]
    CUCP <-->|"N2 NGAP"| AMF
    CUUP <-->|"N3 GTP-U"| UPF
    AMF <-->|"N11"| SMF
    SMF <-->|"N7"| PCF
    SMF <-->|"N4 PFCP"| UPF
    AF <-->|"N5 Npcf_PolicyAuthorization"| PCF
  end

  subgraph IMS["Kamailio IMS Stack (aether_n6_net: 10.53.20.0/24)"]
    DNS["ims-dns (BIND9)\n10.53.20.10:53"]
    PCSCF["ims-pcscf + ims-rtpengine\n10.53.20.20 (N6) / 10.53.10.21 (CP)\nSIP :5060 | RTP :49000-50000"]
    ICSCF["ims-icscf\n10.53.20.13:4060"]
    SCSCF["ims-scscf\n10.53.20.14:6060"]
    SMSC["ims-smsc\n10.53.20.15:7090"]
    PYHSS["ims-pyhss\n10.53.20.12\nCx :3875 | API :8080"]
    MYSQL["ims-mysql\n10.53.20.11:3306"]
    DN["aether-dn\n10.53.20.2"]

    UPF <-->|"N6 SIP/RTP/DNS"| PCSCF
    UPF <-->|"N6 DNS"| DNS
    UPF <-->|"N6 Internet"| DN
    PCSCF <-->|"HTTP /api/nf/*"| AF
    PCSCF <-->|"SIP Mw"| ICSCF
    PCSCF <-->|"SIP Mw"| SCSCF
    ICSCF <-->|"SIP Mw"| SCSCF
    SCSCF <-->|"SIP ISC (iFC)"| SMSC
    ICSCF <-->|"Diameter Cx"| PYHSS
    SCSCF <-->|"Diameter Cx"| PYHSS
    PYHSS <--> MYSQL
    ICSCF <--> MYSQL
    SCSCF <--> MYSQL
    SMSC <--> MYSQL
  end
```

### Component & Addressing Table

| Container | Image | `aether_n6_net` (`10.53.20.0/24`) | `aether_cp_net` (`10.53.10.0/24`) | Ports / Protocols | Config Path |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`aether-af`** | `ghcr.io/omec-project/5gc-af:rel-1.0.1` | — | `10.53.10.13` | Northbound HTTP `:7782`, SBI HTTPS `:29520`, Prometheus `:8080` | `configs/aether/afcfg.yaml` |
| **`ims-dns`** | `aetherproject/ims-dns:rel-1.2.1` | `10.53.20.10` | — | DNS UDP/TCP `:53` (`ims.mnc001.mcc001.3gppnetwork.org`, `epc.mnc001.mcc001.3gppnetwork.org`, `e164.arpa`) | `configs/ims/dns/` |
| **`ims-mysql`** | `aetherproject/ims-mysql:rel-1.2.1` | `10.53.20.11` | — | MySQL `:3306` (`hss`, `icscf`, `scscf`, `pcscf`, `smsc` schemas) | `docker-compose.aether-ims.yml` |
| **`ims-pyhss`** | `aetherproject/ims-pyhss:rel-1.2.1` | `10.53.20.12` | — | Diameter Cx `:3875`, REST API/Swagger `:8080` | `configs/ims/pyhss/` |
| **`ims-provision`** | `aether-dn:ubuntu24.04` (one-shot) | `10.53.20.19` | — | Calls PyHSS REST API (`:8080`) on startup to seed APNs & 10 subscribers | `configs/ims/provision/` |
| **`ims-icscf`** | `aetherproject/ims-kamailio:rel-1.2.1` | `10.53.20.13` | — | SIP `:4060` (UDP/TCP), Diameter Cx `:3869` | `configs/ims/icscf/` |
| **`ims-scscf`** | `aetherproject/ims-kamailio:rel-1.2.1` | `10.53.20.14` | — | SIP `:6060` (UDP/TCP), Diameter Cx `:3870` | `configs/ims/scscf/` |
| **`ims-smsc`** | `aetherproject/ims-kamailio:rel-1.2.1` | `10.53.20.15` | — | SIP `:7090` (UDP/TCP), MySQL store-and-forward SMSoIMS | `configs/ims/smsc/` |
| **`ims-pcscf`** | `aetherproject/ims-kamailio:rel-1.2.1` | `10.53.20.20` | `10.53.10.21` | SIP `:5060` (UDP/TCP), N5 HTTP client → `10.53.10.13:7782` | `configs/ims/pcscf/` |
| **`ims-rtpengine`** | `aetherproject/ims-rtpengine:rel-1.2.1` | Shared netns (`service:ims-pcscf`, `10.53.20.20`) | Shared netns | NG Control UDP `:2223`, RTP Media UDP `:49000–50000` (userspace `TABLE=-1`) | `configs/ims/rtpengine/` |

---

## 2. Features Added

1. **Voice over New Radio (VoNR) End-to-End Signaling & Media**
   - Full 3GPP IMS core (`P-CSCF`, `I-CSCF`, `S-CSCF`, `PyHSS`, `IMS DNS`) supporting SIP `REGISTER`, `INVITE`, `100 Trying`, `180 Ringing`, `200 OK`, `ACK`, and `BYE` over the dedicated `ims` 5G PDU session (`oaitun_ims1`, `10.46.0.0/16`).
   - Bidirectional RTP voice media anchored through **Kamailio RTPengine** (`10.53.20.20:49000-50000`) with automatic SDP rewriting in `ims-pcscf`.
2. **Dynamic 5G Dedicated VoNR/ViNR QoS Bearers via N5 (`aether-af` → `aether-pcf`)**
   - `aether-af` (`ghcr.io/omec-project/5gc-af:rel-1.0.1`) bridges Kamailio P-CSCF's northbound HTTP API (`/api/nf/createPDUAudio`, `/api/nf/createPDUVideo`, `/api/nf/deletePDU`) to 3GPP `Npcf_PolicyAuthorization` (N5) on `aether-pcf` (`https://pcf:29507`).
   - On SIP `INVITE` with audio SDP, P-CSCF triggers `aether-af` → `aether-pcf` (`qosVoNR`) → `aether-smf` → `aether-amf` (`PDUSessionResourceModifyRequest`) → OCUDU CU-CP/CU-UP/DU → Duranta UE, dynamically establishing **DRB 3** with **QFI 3 (5QI=1 GBR voice flow)** and uplink/downlink SDF packet filters.
   - On SIP `BYE` (or call failure), P-CSCF triggers `/api/nf/deletePDU` and the 5G network automatically releases **DRB 3 / QFI 3**.
   - Video calling QoS (`qosViNR` via `/api/nf/createPDUVideo`) is configured in `configs/aether/afcfg.yaml` alongside `qosVoNR`.
3. **SMS over IMS (SMSoIMS / SMSoNR)**
   - Kamailio **SMSC** (`ims-smsc` on `10.53.20.15:7090`) receives `SIP MESSAGE` routed from `S-CSCF` via iFC, stores messages in MySQL (`smsc.messages`), subscribes to `S-CSCF` registration state (`SUBSCRIBE` / `NOTIFY application/reginfo+xml`), and delivers both standard SIP `text/plain` messages and 3GPP `application/vnd.3gpp.sms` (RP-DATA/TPDU) messages.
4. **Dual-PDU Session 5G UE Support (`internet` + `ims`)**
   - Added `configs/duranta/ue_zmq_broker_ims.conf` configuring Duranta `nr-uesoftmodem` with two concurrent PDU sessions:
     - PDU Session 1: `dnn = "internet"` → `oaitun_ue1` (`10.45.0.x`, default 5QI=9)
     - PDU Session 2: `dnn = "ims"` → `oaitun_ims1` (`10.46.0.x`, default 5QI=5 IMS signaling)
5. **Automated Subscriber Provisioning & PyHSS REST API**
   - `ims-provision` idempotently provisions APNs (`internet`, `ims`) and all 10 test subscribers (`IMSI 001010123456780`–`001010123456789` ↔ `MSISDN 9000000001`–`9000000010`, matching `configs/aether/simapp.yaml`) into PyHSS via its HTTP REST API (`http://10.53.20.12:8080`).
6. **Automated VoNR & IMS E2E Test Harness (`make e2e-ims`)**
   - Pure-Python (stdlib-only) SIP + RTP + DNS probe (`scripts/ims_sip_probe.py`) and orchestrator (`scripts/run_e2e_ims.py`) that validates the entire stack from RF to N5 QoS bearer teardown in ~60 seconds.

---

## 3. Summary of Steps Taken to Add Kamailio IMS

### Step 1: Extend Intel Aether 5GC for `ims` DNN, P-CSCF Discovery, and N5 AF
- **`configs/aether/afcfg.yaml` & `docker-compose.aether-core.yml`:** Added `aether-af` (`10.53.10.13`, SBI `:29520`, Northbound `:7782`, metrics `:8080`) with `qosVoNR` (5QI=1) and `qosViNR` profiles, registered with `aether-nrf` over HTTPS + OAuth2.
- **`docker/aether-dn/gen-certs.sh`:** Added `af` (`10.53.10.13`) to the shared Aether SBI TLS certificate generator.
- **`configs/aether/amfcfg.yaml`:** Added `"ims"` to `supportDnnList`.
- **`configs/aether/smfcfg.yaml`:** Enabled `pcscfInfos` pointing to `10.53.20.20` (`ims-pcscf`) so SMF advertises the P-CSCF IPv4 address in NAS PCO during `ims` PDU session establishment.
- **`configs/aether/simapp.yaml`:** Added the `ims` IP domain (`ue-ip-pool: 10.46.0.0/16`, `dns-primary: 10.53.20.10`, `pcscf-primary: 10.53.20.20`, `qci: 5`, `arp: 1`) and enabled both `internet` and `ims` DNNs on the subscriber slice.
- **`configs/aether/upf.jsonc`:** Added `{"dnn": "ims", "pool": "10.46.0.0/16"}` to BESS-UPF's DNN pool configuration.
- **`docker/aether-upf/bess-entrypoint.sh`:** Added ARP keepalive pings to `10.53.20.20` (P-CSCF/RTPengine) and `10.53.20.10` (IMS DNS) so `aether-upf-routectl` always maintains fresh L2 neighbor entries in BESS for IMS servers.
- **`docker/aether-dn/entrypoint.sh` & `Dockerfile`:** Added return route `10.46.0.0/16 via 10.53.20.3` + NAT masquerade for the IMS UE pool, and installed `python3` in `aether-dn` so the peer SIP UA can run inside `aether-dn`.

### Step 2: Add Official Intel Aether Kamailio IMS Stack (`docker-compose.aether-ims.yml`)
- Imported the official Intel Aether `opennetworkinglab/ims-helm-charts` configuration templates into `configs/ims/` (`dns/`, `pyhss/`, `icscf/`, `scscf/`, `pcscf/`, `smsc/`, `rtpengine/`, `provision/`).
- Created `docker-compose.aether-ims.yml` and included it in `docker-compose.yml` alongside `docker-compose.aether-core.yml`.
- Configured `ims-pcscf` in 5G mode (`DEPLOY_MODE=5G`, `N5_PROXY_IP=10.53.10.13`, `N5_PROXY_PORT=7782`), dual-homed on `aether_n6_net` (`10.53.20.20`) and `aether_cp_net` (`10.53.10.21`) so it reaches both 5G UEs via BESS-UPF and `aether-af` directly over the 5GC control plane network.
- Co-located `ims-rtpengine` in `ims-pcscf`'s network namespace (`network_mode: "service:ims-pcscf"`) so Kamailio reaches RTPengine over `10.53.20.20:2223` and RTP media shares the P-CSCF N6 IP (`10.53.20.20:49000-50000`).

### Step 3: WSL2 / Docker / Upstream Fixes Applied
1. **Static Return Routes in IMS Containers:** Patched `configs/ims/pcscf/pcscf_init.sh` and `configs/ims/dns/dns_init.sh` to install `ip route replace 10.45.0.0/16 via 10.53.20.3` and `10.46.0.0/16 via 10.53.20.3` (requiring `NET_ADMIN`) so SIP, RTP, and DNS responses route back to UEs through BESS-UPF.
2. **RTPengine Userspace Mode for WSL2:** Patched `configs/ims/rtpengine/rtpengine_init.sh` to skip `modprobe xt_RTPENGINE` when `TABLE=-1` (the custom WSL2 SCTP kernel does not ship the out-of-tree `xt_RTPENGINE` kernel module; userspace relay handles VoNR RTP cleanly with zero packet loss).
3. **Kamailio SMSC Upstream `dcs=<null>` Fix:** In `configs/ims/smsc/kamailio_smsc.cfg`, `route[SMS_FROM_SIP]` (OTT/SIP `text/plain` messages) omitted `$avp(dcs) = 0;`, causing MySQL `INSERT INTO messages ... VALUES (..., <null>, now())` syntax errors. Initializing `$avp(dcs) = 0;` fixes store-and-forward SIP `MESSAGE` delivery end-to-end.
4. **Healthcheck Bind Addresses:** Kamailio (`icscf`/`scscf`/`smsc`/`pcscf`) and `pyhss` bind only their static `10.53.20.x` IP (not `127.0.0.1`), and `ims-dns` does not include `dig`; Docker healthchecks probe each service's static IP and port directly.
5. **Duranta UE Dual-PDU Interface Naming:** Added explicit `ifname = "oaitun_ue1"` and `ifname = "oaitun_ims1"` in `configs/duranta/ue_zmq_broker_ims.conf` (without `ifname`, OAI auto-names the second TUN device `oaitun_ue1_2`).
6. **Dual TCP/UDP SIP Transport Support:** Kamailio P-CSCF's `ipsec_forward()` (`IPSEC_FORWARD_FLAGS = 897`, which includes `IPSEC_FORWARD_TRYTCP`) prefers TCP for terminating `INVITE` delivery. `scripts/ims_sip_probe.py` listens on both UDP and TCP on its registered contact port with `Content-Length`-aware TCP SIP framing.

---

## 4. Phone Numbers (MSISDNs) & Server Configuration Reference

### 4.1 Do Devices Get a Phone Number?
**Yes.** Every subscriber provisioned in the IMS core is assigned a **phone number (MSISDN)** mapped 1-to-1 to their SIM's **IMSI**, along with standard 3GPP IMS Public User Identities (`IMPU`) in both `sip:` and `tel:` URI formats:

| SIM `IMSI` | Phone Number (`MSISDN`) | Public SIP / TEL Identities (`IMPU`) | Private Identity (`IMPI`) |
| :--- | :--- | :--- | :--- |
| `001010123456780` | **`9000000001`** | `sip:9000000001@ims.mnc001.mcc001.3gppnetwork.org`, `tel:9000000001` | `001010123456780@ims.mnc001.mcc001.3gppnetwork.org` |
| `001010123456781` | **`9000000002`** | `sip:9000000002@ims.mnc001.mcc001.3gppnetwork.org`, `tel:9000000002` | `001010123456781@ims.mnc001.mcc001.3gppnetwork.org` |
| `001010123456782`–`.789` | **`9000000003`–`9000000010`** | `sip:9000000003..10@ims.mnc001.mcc001.3gppnetwork.org`, `tel:9000000003..10` | `001010123456782..9@ims.mnc001.mcc001.3gppnetwork.org` |

- **Where numbers are defined:**
  1. **5G Core (SIM authentication & `ims` DNN):** `configs/aether/simapp.yaml` (`imsi` range `001010123456780`–`789`, `key`, `opc`, `ims` IP domain).
  2. **IMS Core (phone number ↔ IMSI mapping & iFC):** `configs/ims/provision/subscribers.json` (`imsiStart: "001010123456780"`, `imsiEnd: "001010123456789"`, `msisdnStart: "9000000001"`). On `make up`, the `ims-provision` container automatically seeds PyHSS (`ims-pyhss` → `ims-mysql`) with all 10 subscribers.
  3. **Number dialing (`ENUM`):** `configs/ims/dns/e164.arpa` contains a wildcard NAPTR rule (`!(^.*$)!sip:\1@ims.mnc001.mcc001.3gppnetwork.org!`) that translates dialed phone numbers (`tel:+9000000002` / `9000000002`) directly into local IMS SIP URIs.
- **Adding a new phone number / device:** Extend `imsiEnd` (or add a new subscriber block) in both `configs/aether/simapp.yaml` and `configs/ims/provision/subscribers.json`, then run `docker compose up -d aether-simapp && docker compose up ims-provision`. You can also add subscribers live via the PyHSS REST API (`http://10.53.20.12:8080/docs`).

### 4.2 How Each IMS & 5GC Server Is Configured
Each container mounts its config directory from `configs/ims/<component>/` (or `configs/aether/`) and runs an init script (`*_init.sh`) at startup that substitutes environment variables from `docker-compose.aether-ims.yml` (`IMS_DOMAIN`, `PCSCF_IP`, `ICSCF_IP`, `SCSCF_IP`, `SMSC_IP`, `PYHSS_IP`, `MYSQL_IP`, `N5_PROXY_IP`, etc.) into the runtime config:

| Server | Primary Config Files | Key Settings Configured |
| :--- | :--- | :--- |
| **`ims-dns`** (BIND9) | `configs/ims/dns/{named.conf,ims_zone,epc_zone,e164.arpa,dns_init.sh}` | Authoritative DNS for `ims.mnc001.mcc001.3gppnetwork.org` (`pcscf`, `icscf`, `scscf`, `hss`, `smsc` A/SRV/NAPTR records), `epc.mnc001.mcc001.3gppnetwork.org`, and `e164.arpa` ENUM. Installs static return routes `10.45.0.0/16` & `10.46.0.0/16 via 10.53.20.3`. |
| **`ims-pyhss`** (HSS) | `configs/ims/pyhss/{config.yaml,default_ifc.xml,pyhss_init.sh}` | Diameter Cx server on `10.53.20.12:3875` (`hss.ims.mnc001.mcc001.3gppnetwork.org`), REST API on `:8080`, backed by `ims-mysql` (`10.53.20.11:3306`). `default_ifc.xml` defines Initial Filter Criteria (iFC) that route `SIP MESSAGE` to `sip:smsc.ims.mnc001.mcc001.3gppnetwork.org:7090`. |
| **`ims-icscf`** (Kamailio) | `configs/ims/icscf/{icscf.cfg,kamailio_icscf.cfg,icscf.xml,icscf_init.sh}` | SIP `:4060` (UDP/TCP), Diameter Cx peer (`:3869`) to PyHSS (`UAR`/`UAA`, `LIR`/`LIA`), MySQL `icscf` DB (`nds_trusted_domains`, `s_cscf` capability table). |
| **`ims-scscf`** (Kamailio) | `configs/ims/scscf/{scscf.cfg,kamailio_scscf.cfg,scscf.xml,scscf_init.sh}` | SIP `:6060` (UDP/TCP), Diameter Cx peer (`:3870`) to PyHSS (`MAR`/`MAA`, `SAR`/`SAA`), registrar/usrloc in MySQL `scscf` DB, `ENUM_SUFFIX "e164.arpa."`, iFC application-server triggering (`ims-smsc`). **Auth setting:** `##!define WITH_AUTH` is commented out by default (upstream Intel Aether dev default; `REG_AUTH_DEFAULT_ALG "MD5"`), allowing quick lab/softphone testing. For strict 3GPP USIM authentication with commercial VoNR handsets, uncomment `#!define WITH_AUTH` and `#!define REG_AUTH_DEFAULT_ALG "AKAv1-MD5"` in `configs/ims/scscf/scscf.cfg` and restart `ims-scscf`. |
| **`ims-pcscf`** (Kamailio) | `configs/ims/pcscf/{pcscf.cfg,kamailio_pcscf.cfg,route/*.cfg,pcscf_init.sh}` | SIP `:5060` (UDP/TCP) on `10.53.20.20`, IPsec ports `5100`/`6100` (`WITH_IPSEC`), NAT + forced media relay (`WITH_NAT`, `FORCE_RTPRELAY` → RTPengine `:2223`), `DEPLOY_MODE=5G` (`WITH_N5` → `http://10.53.10.13:7782/api/nf/*`), static UE return routes `10.45.0.0/16` & `10.46.0.0/16 via 10.53.20.3`. |
| **`ims-rtpengine`** | `configs/ims/rtpengine/rtpengine_init.sh` | Co-located in `ims-pcscf` netns (`10.53.20.20`), NG control UDP `:2223`, RTP media ports `49000–50000`, `TABLE=-1` (userspace relay for WSL2). |
| **`ims-smsc`** (Kamailio) | `configs/ims/smsc/{smsc.cfg,kamailio_smsc.cfg,smsc-create.sql,smsc_init.sh}` | SIP `:7090` (UDP/TCP), MySQL `smsc.messages` store-and-forward queue polled every 1 s (`SMS_WORKER`), S-CSCF `reginfo` `SUBSCRIBE`/`NOTIFY` tracker, supports both 3GPP binary `application/vnd.3gpp.sms` (RP-DATA/TPDU) and SIP/OTT `text/plain` (`$avp(dcs) = 0`). |
| **`aether-af`** (5GC AF) | `configs/aether/afcfg.yaml` | Northbound HTTP `:7782` (`/api/nf/createPDUAudio`, `/api/nf/createPDUVideo`, `/api/nf/deletePDU`), N5 HTTPS SBI `:29520` → `aether-pcf` (`https://pcf:29507`), QoS profiles `qosVoNR` (5QI=1 audio) and `qosViNR` (video). |

---

## 5. How Devices Call and Text Each Other

### 5.1 What Happens When a Device Connects
1. **5G Attach & `ims` PDU Session:** The device attaches to the 5G cell (`PLMN 00101`, `S-NSSAI SST=1 / SD=0x010203`) and establishes a PDU session to DNN **`ims`**. Aether SMF + BESS-UPF assign an IP from `10.46.0.0/16` (e.g. `10.46.0.2`) and return **P-CSCF = `10.53.20.20`** and **DNS = `10.53.20.10`** in NAS Protocol Configuration Options (PCO).
2. **IMS Registration:** The device sends `SIP REGISTER` to `10.53.20.20:5060` identifying its SIM (`IMSI@ims.mnc001.mcc001.3gppnetwork.org`) and phone number (`sip:9000000001@ims.mnc001.mcc001.3gppnetwork.org`). P-CSCF forwards to I-CSCF → PyHSS (`UAR`/`UAA`) → S-CSCF → PyHSS (`SAR`/`SAA`), binding phone number `9000000001` to the device's active IP/port and returning `200 OK` with `Service-Route`.

### 5.2 Making a Voice Call (Device A → Device B)
Once Device A (`9000000001`) and Device B (`9000000002`) are registered:
1. Device A dials **`9000000002`** (or `sip:9000000002@ims.mnc001.mcc001.3gppnetwork.org` / `tel:9000000002`), sending a `SIP INVITE` with audio SDP (e.g. AMR-WB / G.711 PCMU) to P-CSCF (`10.53.20.20:5060`).
2. **Originating QoS & Media Anchor:** `ims-pcscf` anchors RTP on `ims-rtpengine` (`10.53.20.20:49000–50000`) and calls `aether-af` `POST /api/nf/createPDUAudio`, which authorizes a **5QI=1 GBR dedicated VoNR bearer** via `aether-pcf` → `aether-smf` → `aether-amf` → OCUDU → UE (**DRB 3 / QFI 3**).
3. **Routing to Callee:** `ims-pcscf` → `ims-scscf` → `ims-icscf` (queries PyHSS `LIR`/`LIA` for `9000000002`) → `ims-scscf` → `ims-pcscf` → Device B.
4. **Ringing & Voice Media:** Device B rings (`180 Ringing`) and answers (`200 OK` + SDP). `ims-pcscf` completes the RTPengine media pair (and sets up Device B's dedicated VoNR bearer if Device B is also a 5G UE). Bidirectional RTP voice flows over the dedicated 5G bearers through `ims-rtpengine`.
5. **Hang Up:** Either device sends `SIP BYE` → `200 OK`; `ims-pcscf` calls `aether-af` `POST /api/nf/deletePDU`, releasing **DRB 3 / QFI 3** automatically.

### 5.3 Sending a Text Message (SMS over IMS / SMSoNR)
1. Device A sends a `SIP MESSAGE` addressed to **`9000000002`** (`sip:9000000002@ims.mnc001.mcc001.3gppnetwork.org`), with body type either:
   - `application/vnd.3gpp.sms` (3GPP binary RP-DATA/TPDU — used automatically by native VoNR/5G phone SMS apps), or
   - `text/plain` (plain text — used by SIP softphones and `scripts/ims_sip_probe.py`).
2. `ims-scscf` matches the subscriber's iFC (`configs/ims/pyhss/default_ifc.xml`) and forwards the `MESSAGE` to **`ims-smsc`** (`10.53.20.15:7090`).
3. `ims-smsc` acknowledges receipt (`202 Accepted` for 3GPP SMS or `200 OK` for `text/plain`), stores the SMS in MySQL (`smsc.messages`), subscribes to `ims-scscf` for Device B's registration state (`SUBSCRIBE` / `NOTIFY application/reginfo+xml`), and delivers the `MESSAGE` to Device B's active contact (even if Device B registers slightly later, thanks to store-and-forward).

### 5.4 Ways to Connect Real or Simulated Devices
- **Commercial 5G VoNR Handsets (OTA with USRP B210):**
  - Program test USIMs with `PLMN=00101`, `IMSI=001010123456780` (Phone 1 = `9000000001`) and `IMSI=001010123456781` (Phone 2 = `9000000002`), `K=00112233445566778899aabbccddeeff`, `OPc=63bfa50ee6523365ff14c1f45f88737d`.
  - Add an `ims` APN (`APN=ims`, `APN type=ims`, `Protocol=IPv4`) on the handset and enable VoNR/VoLTE calling.
  - Because commercial handsets typically expect a `401 Unauthorized` AKA challenge (`AKAv1-MD5`) + IPsec negotiation during `REGISTER`, enable `#!define WITH_AUTH` and `#!define REG_AUTH_DEFAULT_ALG "AKAv1-MD5"` in `configs/ims/scscf/scscf.cfg` and restart `ims-scscf`. Then simply dial `9000000002` from Phone 1's dialer or send an SMS to `9000000002` from the native Messages app!
- **SIP Softphones (Linphone, PJSUA, Zoiper, Baresip) over Duranta UE (`oaitun_ims1`) or `aether_n6_net`:**
  - Configure SIP Account:
    - **SIP URI / Identity:** `sip:9000000001@ims.mnc001.mcc001.3gppnetwork.org` (Phone 1) or `sip:9000000002@...` (Phone 2)
    - **Auth Username (IMPI):** `001010123456780@ims.mnc001.mcc001.3gppnetwork.org`
    - **Outbound Proxy (P-CSCF):** `sip:10.53.20.20:5060` (enable TCP or accept incoming TCP on the registered contact port)
    - **Domain / Realm:** `ims.mnc001.mcc001.3gppnetwork.org`
  - Dial `9000000002` to call or send a SIP chat/MESSAGE to `9000000002` to text.
- **Built-in CLI Probe (`scripts/ims_sip_probe.py`):** See Section 6.3 below for exact copy-paste commands to place a live VoNR call and text between `duranta-ue` (`9000000001`) and `aether-dn` (`9000000002`).

---

## 6. How to Use

### 6.1 Bring Up the Full Stack (5GC + AF + Kamailio IMS + RAN/UE)
Run inside WSL2 Ubuntu (`~/ocudu-duranta-5g-workspace`):
```bash
make images          # Builds local images (including updated aether-dn with python3)
make up              # Starts Intel Aether 5GC, aether-af, Kamailio IMS, PyHSS, RTPengine, ZMQ broker, RAN/UE
docker compose ps    # Confirm all aether-* and ims-* services are healthy (ims-provision exits 0)
```

### 6.2 Run the Automated End-to-End VoNR + IMS Verification
```bash
make e2e-ims
```
This single command executes 7 stages:
1. Validates health of all 19 core + AF + IMS + broker services and confirms PyHSS subscriber `001010123456780` (`9000000001`).
2. Cleans stale RAN/UE processes, PCAPs, and restarts `zmq-rf-broker` + `aether-amf`.
3. Starts OCUDU `ocucp` → `ocuup` → `odu`.
4. Starts Duranta UE with `configs/duranta/ue_zmq_broker_ims.conf` and waits for **both** `oaitun_ue1` (`10.45.x.x`) and `oaitun_ims1` (`10.46.x.x`).
5. Pings `10.53.20.2` over `oaitun_ue1` (`internet`) and `10.53.20.20` over `oaitun_ims1` (`ims`).
6. Runs `scripts/ims_sip_probe.py` (peer callee `9000000002` in `aether-dn`, caller `9000000001` over 5G NR in `duranta-ue`) to verify:
   - IMS DNS A-record resolution (`pcscf.ims.mnc001.mcc001.3gppnetwork.org -> 10.53.20.20`)
   - SIP `REGISTER 200 OK` (with Diameter Cx to PyHSS)
   - VoNR `INVITE` → `180 Ringing` → `200 OK` → `ACK`
   - Bidirectional RTP voice packets (`10/10` echoed through `ims-rtpengine`)
   - `BYE 200 OK` call teardown
   - SMSoIMS `SIP MESSAGE` via `ims-smsc`
7. Confirms `aether-af` received `/api/nf/createPDUAudio` and `/api/nf/deletePDU` from `ims-pcscf` and Duranta UE established dedicated VoNR bearer **DRB 3** (`PduSessionModificationComplete`).

### 6.3 Interactive Manual Usage (4 Terminals + Live Call)
Start the split RAN and dual-PDU UE interactively:
```bash
# Terminal 1
make run-cu-cp

# Terminal 2
make run-cu-up

# Terminal 3
make run-du

# Terminal 4 (dual PDU: oaitun_ue1 internet + oaitun_ims1 ims)
make run-ue-ims
```

Once `oaitun_ims1` has an IP (e.g., `10.46.0.2`), route the IMS subnet over `oaitun_ims1` inside `duranta-ue`:
```bash
docker exec duranta-ue ip route replace 10.53.20.0/24 dev oaitun_ims1
```

You can then run `scripts/ims_sip_probe.py` manually (or connect any SIP UA / softphone like `pjsua`, `linphone`, or `sipp` bound to `oaitun_ims1` using P-CSCF `10.53.20.20:5060` and realm `ims.mnc001.mcc001.3gppnetwork.org`):
```bash
# Copy probe into containers
docker cp scripts/ims_sip_probe.py aether-dn:/tmp/ims_sip_probe.py
docker cp scripts/ims_sip_probe.py duranta-ue:/tmp/ims_sip_probe.py

# Terminal A — Peer subscriber 9000000002 on aether-dn
docker exec -it aether-dn python3 /tmp/ims_sip_probe.py \
  --mode callee --local-ip 10.53.20.2 --sip-port 5080 --rtp-port 40100 \
  --msisdn 9000000002 --imsi 001010123456781 --expect-message

# Terminal B — 5G UE subscriber 9000000001 on duranta-ue (replace 10.46.0.2 with actual oaitun_ims1 IP)
docker exec -it duranta-ue python3 /tmp/ims_sip_probe.py \
  --mode caller --local-ip 10.46.0.2 --sip-port 5070 --rtp-port 40000 \
  --dns-ip 10.53.20.10 --msisdn 9000000001 --imsi 001010123456780 \
  --target-msisdn 9000000002 --rtp-packets 10 --send-message
```

### 6.4 Querying Subscribers via PyHSS REST API
Inspect or manage provisioned subscribers (listed in Section 4.1) via the PyHSS REST API (`http://10.53.20.12:8080`):
```bash
# Query subscriber by IMSI
docker exec aether-dn curl -s http://10.53.20.12:8080/ims_subscriber/ims_subscriber_imsi/001010123456780

# List all provisioned IMS subscribers
docker exec aether-dn curl -s http://10.53.20.12:8080/ims_subscriber/list
```

### 6.5 Inspecting Logs, Metrics & Live Packet Captures
```bash
make logs-ims                                   # Tail all Kamailio IMS + PyHSS + RTPengine + AF logs
make shell-ims                                  # Interactive bash shell in ims-pcscf
docker logs -f aether-af                        # Watch N5 createPDUAudio / deletePDU -> PCF calls
docker exec ims-pcscf curl -s http://10.53.10.13:8080/metrics   # Prometheus metrics for aether-af
docker exec ims-pcscf tcpdump -ni any port 5060 or port 7782    # Live SIP + N5 HTTP capture
```

---

## 7. Verified End-to-End Test Results

The following results were captured live via `make e2e-ims` on this workspace:

| Verification Check | Observed Result |
| :--- | :--- |
| **Dual PDU Sessions** | `oaitun_ue1 = 10.45.0.x` (`internet`) and `oaitun_ims1 = 10.46.0.x` (`ims`) both established simultaneously |
| **Dual Data-Plane Ping** | `oaitun_ue1 -> 10.53.20.2` (`0%` loss) and `oaitun_ims1 -> 10.53.20.20` (`0%` loss) |
| **3GPP IMS DNS** | `pcscf.ims.mnc001.mcc001.3gppnetwork.org -> ['10.53.20.20']` over `oaitun_ims1` |
| **IMS SIP Registration** | `REGISTER 200 OK` for `9000000001` (5G UE) & `9000000002` (peer) via P-CSCF → I-CSCF → S-CSCF ↔ PyHSS Diameter Cx |
| **VoNR Call Signaling** | `INVITE` → `100 Trying` → `180 Ringing` → `200 OK` → `ACK` → `BYE 200 OK` |
| **N5 Dynamic VoNR QoS Bearer** | `ims-pcscf` → `aether-af` (`/api/nf/createPDUAudio`, HTTP `201`) → `aether-pcf` → `aether-smf` → `aether-amf` (`PDUSessionResourceModifyRequest`) → OCUDU CU-CP/CU-UP/DU → Duranta UE **`Added DRB 3`** (`QFI=3`, 4 packet filters, `PduSessionModificationComplete`) |
| **RTP Voice Media via RTPengine** | `10/10` bidirectional G.711 PCMU RTP packets echoed via `ims-rtpengine` (`10.53.20.20:490xx`) carried over dedicated **DRB 3 / QFI 3** on NG-U |
| **Automatic Bearer Release** | On `BYE`, `ims-pcscf` → `aether-af` (`/api/nf/deletePDU`, HTTP `200`) → Duranta UE released **DRB 3 / QFI 3** (`PduSessionModificationComplete`) |
| **SMS over IMS (SMSoIMS)** | `SIP MESSAGE 200 OK` queued in `ims-smsc` MySQL, S-CSCF `SUBSCRIBE`/`NOTIFY` reginfo resolved contact, delivered to `9000000002` with `200 OK` |
| **Baseline Regression (`make e2e-baseline`)** | Full baseline 5G SA attach, ping, and `tshark` NGAP/F1AP PCAP verification PASS |

---

## 8. Troubleshooting

- **`ims-provision` failed or missing subscriber:** Inspect `docker logs ims-provision` and confirm `ims-pyhss` is healthy (`docker exec aether-dn curl -fsS http://10.53.20.12:8080/apn/list`). Re-run provisioning safely at any time with `docker compose up ims-provision`.
- **No replies to SIP/RTP over `oaitun_ims1`:**
  1. Ensure `10.53.20.0/24` is routed via `oaitun_ims1` inside `duranta-ue` (`ip route replace 10.53.20.0/24 dev oaitun_ims1`).
  2. Check `docker exec ims-pcscf ip route` confirms `10.46.0.0/16 via 10.53.20.3`.
  3. Check `docker logs aether-upf-routectl` confirms BESS learned the MAC address of `10.53.20.20`.
- **SIP `INVITE` gets `477/TM` on terminating leg:** Kamailio P-CSCF's `ipsec_forward()` tries TCP to the callee's registered Contact (`IPSEC_FORWARD_TRYTCP`). Ensure the callee SIP UA accepts TCP (in addition to UDP) on its registered Contact port, or registers an explicit `;transport=udp` contact if TCP is unsupported.
- **Dedicated VoNR bearer (`DRB 3`) not triggered:** Check `docker logs aether-af` and `docker logs ims-pcscf` for `/api/nf/createPDUAudio`. Confirm `aether-af` is registered with `aether-nrf` and `aether-pcf` is reachable on `https://pcf:29507`.
