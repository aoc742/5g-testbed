# Deploying, Operating, and Scaling an OCUDU Tactical & Commercial 5G SA Network

*Complete OAM / FCAPS Service Catalog, Startup Runbook, and Multi-Network Federation Blueprint (Target: `feat/unified-all-features`)*

| Document Attribute | Details |
| --- | --- |
| Target Baseline Branches | OCUDU: feat/unified-all-features (237ef7e363)  |  5G-Testbed: feat/unified-all-features (b23fea5) |
| Verified Capabilities Included | 38 Defense & Mobile Ops Requirements (23 DEF-* + 15 MOB-*), 100% YAML-Toggleable, Rel-18 IAB/mIAB, Intel Aether SD-Core, Kamailio VoNR/IMS, NTPF, TAK Server + TAKX, Beam-Nulling & PRB-Blanking dApps |
| Primary Focus | End-to-End OAM / FCAPS Service Additions, Production Startup & Commissioning Runbook, and Multi-Network Scaling (Connected Federation + Disconnected Island Survival + Auto-Reconvergence) |
| Audience | Systems Architects, NetOps / S6 Engineers, Platform Integrators, Program Managers |
| Design Philosophy | 85% Mature Drop-In Open-Source/COTS Services + 15% Purpose-Built Glue Adapters (Zero Heavyweight Vendor Lock-In or ONAP Bloat at the Tactical Edge) |

> **Executive Takeaway — How to Reach Production Without Reinventing Telecom OAM**  
> Your unified branch already delivers a hardened, soldier-operable 5G SA RAN, micro-core, VoNR IMS, TAK overlay, and PACE/attrition stack at the node level. To turn this into a repeatable, multi-site, fleet-scalable network, you do NOT need to buy Ericsson ENM/Nokia NetAct or deploy heavyweight ONAP on tactical vehicles. Roughly 85% of the remaining OAM/FCAPS layer already exists as lightweight, DDIL-capable open-source services (Netopeer2/sysrepo, VictoriaMetrics + vmagent, Grafana, Alertmanager/Keep, NetBox, RAUC/Mender, Smallstep step-ca/Vault, Keycloak, Wazuh, Intel Aether ROC, and FRR BGP). Pairing those drop-in services with 4 thin custom adapters (~15%) and a collision-free per-site addressing/PKI architecture lets you run 2 to 100+ networks that federate seamlessly when linked and survive indefinitely as independent islands when severed.


# 1. Executive Context: Baseline Readiness & What Tier-1 Telecoms Use


## 1.1 What You Already Have Verified on feat/unified-all-features

Before adding OAM and fleet-scaling services, it is essential to recognize the substantial operational foundation already implemented, unit-tested, and live-E2E verified on feat/unified-all-features across both OCUDU and 5G-Testbed:

- **Defense-Hardened OCUDU Split-RAN (23 DEF-* + 6 MOB-*):** CNSA 2.0 / FIPS 140-3 AES-only crypto, deterministic key zeroization & log redaction, Split 7.2x OFH MACsec, CSfC DTLS/UDP/IPsec hardening, instant EMCON RF silence, LPI SSB/SIB1, stealth power control, per-PRB anti-jam notching & escape-channel agility, GNSS-denied CSAC/OTA PNT holdover & anti-spoofing, DDIL AMF holdover, SATCOM orbit timer profiles, ARP preemption & live SIB1 UAC barring, UL-heavy ISR TDD, NATO/DoD spectrum presets, hardened HMAC/RBAC WebSocket OAM, health watchdog, Tactical SON, SFN synchronized bubble hopping, OTM multi-hop IAB MBB re-parenting, signed remote stun/kill revocation, closed-loop EW OODA, and PC5 Sidelink EMCON fallback—all 100% toggleable via YAML.
- **Tactical Mobile Ops Services (9 MOB-*):** Automated multi-transport PACE orchestrator (5G -> SATCOM -> MANET -> HF/VHF), Linux tc/DSCP priority traffic shedding, 3GPP MCPTT floor control + UDP RoIP bridge + 78.4% lossless CoT compression, <3s leaderless donor failover (3->2->1), offline subscriber/revocation CRDT (revocation tombstones always win), RFC 9171 priority DTN store-and-forward, AES-256-GCM encrypted .mdl zero-touch boot, dark NVG 5-drill Soldier C2 Console, and A/B dual-slot watchdog rollback.
- **Full 5G Core, VoNR IMS, Topology, TAK & Real-Time dApps:** Intel Aether SD-Core (AMF, SMF, BESS-UPF, NRF, UDM, UDR, AUSF, PCF, NSSF, AF, WebUI, SIMApp), Kamailio IMS + PyHSS + RTPengine + N5 QoS bearer setup, 3GPP NTPF topology/position service, containerized TAK Server (:8087) + TAKX plugin, and DeepSig-compatible Beam-Nulling IRC & Class-B PRB-Blanking dApps.


## 1.2 What Tier-1 Telecom Providers Use vs. What Fits Tactical & Private 5G

Large commercial carriers split into two operational models: legacy monolithic vendor NMS stacks and modern cloud-native Open RAN stacks. Understanding the difference prevents spending millions or deploying unmaintainable bloatware onto edge kits.

| OAM / FCAPS Domain | Traditional Tier-1 Telcos (Verizon / AT&T / T-Mobile) | Cloud-Native Open RAN & DoD 5G (Dish / Rakuten / Pilots) | Recommendation for This Network |
| --- | --- | --- | --- |
| SMO / RAN Config (O1 / M-Plane) | Ericsson ENM/EIAP, Nokia MantaRay/NetAct, Samsung USM | ONAP, O-RAN SC SMO, OpenDaylight, Netopeer2 + sysrepo | USE Netopeer2 + sysrepo (edge) + lightweight SMO at Tier-2 NOC; AVOID full ONAP on vehicles |
| Fault Management & Correlation | IBM Netcool, BMC Helix, ServiceNow TSM | Prometheus Alertmanager, Keep, Zabbix, Alerta | USE Alertmanager (edge/hub) + Keep (Tier-2 RCA & TAK webhook) |
| Performance KPIs & Logging | Splunk, Dynatrace, Teoco, NetScout | VictoriaMetrics / Prometheus, Grafana, Fluent Bit, Loki | USE VictoriaMetrics + vmagent (native local disk spooling for DDIL) + Grafana + Fluent Bit/Loki |
| Fleet Inventory & GitOps | Netcracker, Amdocs, Cisco NSO | NetBox, Ansible, ArgoCD, Rancher Fleet (K3s) | USE NetBox (inventory/IPAM) + Ansible / Rancher Fleet for staged rolling updates |
| OS / Firmware A/B OTA | Proprietary vendor element managers | RAUC or Mender + Eclipse HawkBit | USE RAUC + HawkBit (or Mender) for OS-level atomic A/B delta OTA over SATCOM/MANET |
| PKI, Keys & Operator AAA | CyberArk, Venafi, Okta/AD, Cisco ISE | Smallstep step-ca / HashiCorp Vault, SPIRE, Keycloak, Wazuh | USE step-ca (Root + Offline Intermediate CA) + Keycloak (CAC/PIV SSO) + Wazuh (SIEM/STIG) |
| Hardware / Server Sensors | Dell OpenManage, HPE iLO, SNMP traps | node_exporter, redfish_exporter, smartctl_exporter, gpsd_exporter | USE drop-in Prometheus exporters + thin SDR/PA/CSAC hardware exporter |
| Subscriber, Core & eSIM | Vendor UDM + Thales/IDEMIA/G+D SM-DP+ | Intel Aether ROC + Sysmocom pySim / Kigen private eSIM | USE Intel Aether ROC + thin Unified Provisioner (Aether + PyHSS + TAK + Revocation) + pySim |

> **Critical Architectural Warning — Avoid the 'Cloud-Only NOC' & 'ONAP-at-the-Edge' Traps**  
> Never deploy full ONAP on a tactical vehicle or small field site (it requires 128-256 GB RAM across a multi-node Kubernetes cluster and constant cloud connectivity). Likewise, never centralize 5GC, IMS, TAK, or PKI certificate issuance exclusively in a rear cloud NOC: the moment backhaul is cut or jammed, every forward bubble would fail to attach UEs, place VoNR calls, or renew short-lived certificates. Every autonomous site MUST run a self-sufficient local footprint that federates upward when connected.


# 2. Complete OAM & Fleet Service Catalog (What to Add)

The architecture below layers drop-in open-source/COTS services (~85%) and four thin custom adapters (~15%) directly on top of your existing feat/unified-all-features stack, cleanly covering every FCAPS requirement from single-node turn-up to 100+ site scale.

![Figure 1: Complete Production & Tactical OAM Stack — 85% Drop-In Open-Source/COTS Services + 15% Thin Adapters atop feat/unified-all-features.](images/oam_fig_01_full_stack.png)
*Figure 1: Complete Production & Tactical OAM Stack — 85% Drop-In Open-Source/COTS Services + 15% Thin Adapters atop feat/unified-all-features.*


## 2.1 Standards-Based RAN Management: O-RAN O1 & Open Fronthaul M-Plane

- **Netopeer2 + sysrepo + libnetconf2 (Drop-In, BSD-3, ~25 MB RAM):** Industry-standard NETCONF over SSH/TLS server implementing 3GPP TS 28.622 NR NRM YANG models (_3gpp-nr-nrm-gnbcucpfunction, _3gpp-nr-nrm-gnbdufunction) and O-RAN software/hardware YANG modules. Allows any external SMO, NMS, or DoD C2 tool to manage OCUDU nodes using standard NETCONF <edit-config> and <commit-confirmed> transactions.
- **Open Fronthaul M-Plane Controller (for Commercial Split 7.2x O-RUs):** Uses libnetconf2 NETCONF Call-Home over TLS (TCP :4334) to discover commercial O-RUs (Foxconn, Benetel, Lite-On, Fujitsu, tactical SDR RUs), push firmware, validate PTP/SyncE lock, activate carrier arrays, and subscribe to O-RU hardware/transceiver alarms.
- **Custom Adapter #1 — OCUDU O1-to-WebSocket/YAML Mediator (~1-2 eng-weeks):** Subscribes to sysrepo YANG datastore changes and translates them cleanly into OCUDU YAML config updates (all 38 feature toggles) or live WebSocket OAM commands (emcon_set, antijam_notch_set, uac_barring_set, sync_hop_schedule, revoke_node, defense_health) plus orchestrated Graceful Cell Drain (handing over active UEs/IAB children before applying non-hot-reloadable restarts).


## 2.2 DDIL-Resilient Performance Management, 3GPP KPIs & Logging

- **vmagent (Edge Node) + VictoriaMetrics (Tier-2 NOC) (Drop-In, Apache 2.0, ~60 MB RAM on Edge):** vmagent scrapes OCUDU metrics, Aether UPF/AMF/SMF counters, Kamailio IMS SIP stats, PACE/CRDT/DTN telemetry, and hardware exporters locally every 5-15s. Crucially, vmagent includes native persistent disk-backed remote-write queuing (-remoteWrite.tmpDataPath): if backhaul is severed for hours or days, metrics spool safely to local SSD and automatically backfill to Tier-2 VictoriaMetrics on reconnect with zero gaps.
- **Grafana (Drop-In, AGPLv3, ~150 MB RAM):** Pre-built dashboards computing standard 3GPP TS 28.554 KPIs: Accessibility (RRC/NGAP/PDU setup success %), Retainability (call drop rate), Mobility (Xn/IAB re-parent success %), Integrity (UL/DL throughput, PRB utilization, BLER, p99 latency), VoNR MOS/RTP jitter, PACE active tier timeline, and EW jammed PRB ratio.
- **Fluent Bit (Edge) + Grafana Loki (Tier-2) (Drop-In, Apache 2.0, ~30 MB RAM on Edge):** Lightweight C log shipper with local filesystem ring-buffer chunking. Ships redacted OCUDU logs (guaranteed key-redacted by DEF-SEC-002), Aether 5GC logs, and Kamailio SIP traces without losing logs during outages.


## 2.3 Centralized Fault Management, Alarm Correlation & Hardware Sensors

- **Prometheus Alertmanager + Keep (Drop-In, Apache 2.0, ~80 MB RAM):** Ingests threshold and health alerts from VictoriaMetrics/vmalert and OCUDU defense_watchdog (DEF-OAM-002). Implements ITU-T X.733 alarm lifecycle (raised -> acknowledged -> escalated -> cleared), deduplication, flap damping, and topology-aware inhibition rules (e.g., if Donor ALPHA-1 power/N2 fails, suppress 50 downstream DU/UE alerts into a single root-cause incident). Pushes critical incidents via webhook directly into TAK Server as CoT 2.0 alert markers.
- **Drop-In Hardware Exporters (node_exporter, redfish_exporter / ipmi_exporter, smartctl_exporter, gpsd_exporter):** Provide immediate host CPU/RAM/thermal throttling, chassis BMC power/fan/voltage, SSD wear/SMART failure prediction, and GNSS receiver lock metrics with zero custom code.
- **Custom Adapter #3 — SDR / RF Front-End & CSAC Exporter (~3-5 days):** Exposes Prometheus metrics for your tactical RF hardware: Power Amplifier (PA) VSWR / reflected power (catches broken/disconnected antennas immediately), PA junction temperature, battery pack State-of-Charge (SoC) & runtime remaining, and Chip-Scale Atomic Clock (CSAC) lock/discipline registers feeding DEF-PNT-001.


## 2.4 Fleet Inventory, Day-2 Config Management & Unbrickable A/B OTA

- **NetBox (Tier-2 NOC, Drop-In, Apache 2.0):** Single source of truth for fleet DCIM & IPAM—tracks every vehicle/site ID, hardware serials, SDR serials, deterministic UE/IMS/RAN IP blocks (10.45.N.0/24, 10.46.N.0/24, 10.53.N.0/24), BGP ASNs, gNB-IDs, TACs, PCI pools, active software slot, and active .mdl mission ID.
- **Ansible + Rancher Fleet / K3s (Drop-In, Apache 2.0):** Automates repeatable node commissioning, container stack deployment, and configuration drift detection. For fixed/regional sites, K3s + Rancher Fleet provides declarative GitOps; for rugged single-box vehicles, Docker Compose + Ansible pull/MDL keeps RAM footprint minimal.
- **RAUC + Eclipse HawkBit (or Mender) (Drop-In, LGPL/Apache 2.0):** Upgrades MOB-OPS-003 from a service-level A/B state manager to true OS/rootfs dual-partition atomic OTA updates. Supports binary delta patches (critical over slow SATCOM/MANET links), staged canary rollout rings (Lab -> 1 Vehicle -> Company -> Brigade), and hardware/systemd watchdog boot-counter rollback if any critical container fails to come healthy.


## 2.5 Automated PKI, Key Lifecycle, Operator AAA & SIEM Compliance

- **Smallstep step-ca (or HashiCorp Vault) + SPIFFE/SPIRE (Drop-In, Apache 2.0):** Eliminates static keys and certificates in YAML. Deploys an offline/garrison Root CA at Tier-2 and a dedicated Intermediate CA at every autonomous site/vehicle. Automatically issues and rotates short-lived X.509 certificates via EST/ACME for N2/E1/F1 DTLS, IPsec IKEv2, WireGuard/mTLS OAM, TAK TLS (:8089), and O1 NETCONF—and continues issuing local certificates indefinitely even when disconnected from HQ.
- **MACsec Key Agreement (802.1X-2020 MKA / wpa_supplicant macsec) (Drop-In):** Automates periodic SAK rotation for Split 7.2x Open Fronthaul L2 MACsec (DEF-SEC-003), removing static macsec_sak_hex keys from du.yml.
- **Keycloak (Drop-In, Apache 2.0):** Centralized OIDC/SAML/LDAP Identity Provider supporting DoD CAC/PIV X.509 smartcard authentication mapped cleanly to OCUDU RBAC roles (viewer, operator, admin) across Grafana, Keep, NetBox, Aether ROC, and Soldier C2 Console. Edge sites cache offline emergency break-glass credentials synced via encrypted .mdl.
- **Wazuh (Drop-In, GPLv2/Apache 2.0):** Open-source SIEM + Host Intrusion Detection (HIDS) + Security Configuration Assessment (SCA). Ingests DEF-OAM-001 JSON audit logs from Fluent Bit, detects unauthorized file/binary tampering, and continuously evaluates DISA STIG / CIS benchmark compliance for ATO ConMon.


## 2.6 Unified Subscriber, SIM/eSIM, BIST & AAR Diagnostics

- **Intel Aether ROC (Runtime Operational Control) (Drop-In, Apache 2.0):** Aether's native multi-site 5GC configuration portal providing versioned REST/gNMI APIs for slices, device groups, QoS profiles, and UPF bindings across multiple connected Aether clusters.
- **Custom Adapter #2 — Unified Atomic Subscriber & EUD Provisioner (~1 eng-week):** Provides a single REST API and operator UI so adding, modifying, or revoking a soldier's handset executes atomically across all four subsystems: (1) Intel Aether 5GC (IMSI/K/OPc/slice/ARP), (2) Kamailio PyHSS (IMPI/IMPU/MSISDN for VoNR/SMS), (3) TAK Server (client cert, callsign, team), and (4) OCUDU Revocation Manager + CRDT tombstone broadcast.
- **SIM / eSIM Provisioning (Sysmocom pySim / Commercial SGP.32 SM-DP+):** For private defense/tactical 5G, Sysmocom programmable USIMs + open-source pySim allow instant local K/OPc/PLMN programming with zero external carrier dependency. For commercial carrier eSIM roaming (GSMA SGP.22/SGP.32), integrate a GSMA SAS-certified SM-DP+ service (Thales, IDEMIA, G+D, or Kigen).
- **Custom Adapter #4 — Pre-Mission BIST (GO/NO-GO) & Redacted AAR Bundle (~3-5 days):** One-click pre-mission test verifying RF loopback/VSWR, CSAC lock, FIPS POST, core/IMS attach, TAK reachability, and disk space—emitting a clear GREEN GO / RED NO-GO readiness certificate. On demand, packages logs, PCAPs, config dumps, and watchdog snapshots through a mandatory DEF-SEC-002 key-redaction filter for safe post-mission troubleshooting.


## 2.7 Hardware Sizing & Service Placement Matrix Across Network Tiers

| Service / Component | Tier 0: Autonomous Vehicle / Micro-Site | Tier 1: Company / Regional Hub | Tier 2: Brigade / Enterprise NOC | Key Ports & Protocols |
| --- | --- | --- | --- | --- |
| OCUDU Split-RAN + Aether 5GC + Kamailio IMS | Required (Full local 5G + VoNR) | Required (Hub Donor + Core) | Optional (Lab / Reference) | N2 :38412 SCTP, F1/E1, N3 :2152, SIP :5060/5061 |
| PACE, Attrition Mesh (CRDT/DTN), Soldier C2 | Required (Local survival) | Required (Multi-node coord) | Master .mdl Signer | C2 :8090, PACE :8088, OAM :8000/8001 |
| TAK Server + NTPF + TAK Bridge | Required (Local COP) | Required (Hub TAK Fed) | Required (Master TAK Hub) | CoT :8087/:8089, Fed :9000, NTPF :8085 |
| Netopeer2 + sysrepo + O1 Mediator | Required (~25 MB) | Required | Central NETCONF Client | NETCONF SSH :830 / TLS :6513, M-Plane :4334 |
| vmagent + Fluent Bit + HW Exporters | Required (Local SSD spool) | Required (Local + Relay) | VictoriaMetrics + Loki + Grafana | Prom :9100/:9428, VM :8428, Grafana :3000 |
| Alertmanager + Keep (FM / RCA) | Alertmanager (Local) | Alertmanager (Hub) | Keep + Alertmanager Cluster | AM :9093, Keep :8080 |
| step-ca (PKI) + Keycloak + Wazuh | Interm CA + Wazuh Agent | Interm CA + Keycloak Cache | Root CA + Keycloak + Wazuh Mgr | CA :9000, KC :8443, Wazuh :1514/1515 |
| NetBox + RAUC/HawkBit + Aether ROC | RAUC Client (A/B rootfs) | Local OTA Mirror / Cache | NetBox + HawkBit + Aether ROC | NetBox :8008, HawkBit :8082, ROC :8181 |
| FRR (BGP) + CSfC IPsec / WireGuard | Required (Multi-WAN PACE) | Required (Hub Route Reflector) | Required (Core Gateway) | BGP :179, IKEv2 :500/4500, WG :51820 |
| Recommended Hardware BOM | 8-12 vCPU, 32 GB RAM, 512 GB NVMe (Rugged Edge Box) | 16-32 vCPU, 64 GB RAM, 2 TB NVMe (Transit Case) | 64+ vCPU, 128-256 GB RAM, 10 TB RAID (3-Node HA) | 10GbE SFP+ / 2.5GbE + Dual WAN + SDR/O-RU |


# 3. Step-by-Step Network Startup & Commissioning Runbook

Follow this exact dependency-ordered runbook to bring up a production-grade autonomous site (Tier 0/1) from cold power-on to verified 5G SA data, VoNR voice, TAK situational awareness, and full OAM telemetry.


## Phase 0 — Pre-Mission Site Allocation & Encrypted .mdl Preparation (At Tier-2 NOC)

- **1. Reserve Site Identity in NetBox:** Assign a unique Site ID N (1..250). This deterministically assigns UE Pool 10.45.N.0/24, IMS Pool 10.46.N.0/24, RAN Subnet 10.53.N.0/24, BGP ASN 65000+N, gNB-ID 100+N, TAC 100+N, and non-overlapping PCI pool (e.g., [N*10 .. N*10+9]).
- **2. Issue Site Intermediate CA Certificate:** Sign the site's offline-capable step-ca Intermediate CA certificate against the Tier-2 Root CA so the site can autonomously mint and rotate local TLS/DTLS/IPsec/TAK certificates while disconnected.
- **3. Select YAML Feature Toggles & Pack Encrypted .mdl:** Edit mission_manifest.yml (selecting exact features.cu_cp.*, features.du.*, and features.services.* flags per docs/mobile-ops/YAML_FEATURE_TOGGLES.md) and encrypt into a tamper-evident .mdl mission cartridge:

```bash
# On Tier-2 NOC or Mission Planning Laptop:
python3 -m services.mission_data_load.mdl_tool pack \
  --manifest configs/mobile/site_01_manifest.yml \
  --output /media/usb/site_01_mission.mdl \
  --key-hex "$MISSION_AES256_KEY_HEX"

# Verify cartridge integrity & expiration window before handing USB to operator:
python3 -m services.mission_data_load.mdl_tool inspect \
  --bundle /media/usb/site_01_mission.mdl \
  --key-hex "$MISSION_AES256_KEY_HEX"
```


## Phase 1 — Cold Boot, Host Readiness & Zero-Touch Provisioning (On Site/Vehicle)

- **1. Verify Kernel SCTP, IPsec XFRM & Timing:** Confirm kernel SCTP, tc/htb, netlink XFRM, and hardware CSAC/GNSS/PTP lock before starting RAN containers.
- **2. Execute Zero-Touch .mdl Unpack:** Insert USB cartridge (or let systemd auto-detect it). zero_touch_boot.py decrypts the .mdl in memory, renders hardened cu_cp.yml, du.yml, pace_plan.yml, attrition_mesh.yml, and subscribers.json, and validates configs via ocucp --dryrun and odu --dryrun.

```bash
# 1. Verify WSL2/Linux host SCTP & container runtime health
make check-sctp

# 2. Zero-touch decrypt .mdl -> render validated OCUDU & Mobile Ops configs
python3 -m services.mission_data_load.zero_touch_boot \
  --bundle /media/usb/site_01_mission.mdl \
  --output-dir /etc/ocudu-mission/active \
  --key-hex "$MISSION_AES256_KEY_HEX" \
  --validate-cmd "docker exec ocudu-cu-cp /workspace/ocudu-build/apps/cu_cp/ocucp --dryrun -c /etc/ocudu-mission/active/cu_cp.yml"
```


## Phase 2 — Strict Dependency-Ordered Service Startup

Bring services online in strict dependency order so PKI, observability, 5GC, IMS, TAK, RAN, and orchestration establish clean handshakes without race conditions:

```bash
# Step 1: Start Local PKI Intermediate CA, Observability (vmagent/Fluent Bit/Exporters) & FRR BGP/IPsec Overlay
docker compose -f docker-compose.oam-edge.yml up -d

# Step 2: Start Intel Aether 5G Core (MongoDB rs0, NRF, UDR, UDM, AUSF, PCF, NSSF, AMF, SMF, AF, BESS-UPF) + Kamailio IMS
make up

# Step 3: Start NTPF Topology Engine, Containerized TAK Server (:8087/:8089) & Bidirectional NTPF-TAK Bridge
make ntpf-up
make tak-server-up
make ue-tak-route

# Step 4: Start OCUDU Split-RAN in strict N2 -> E1 -> F1 -> RF dependency order
make run-cu-cp   # Wait for: NGAP Setup Complete with Aether AMF (10.53.N.2:38412)
make run-cu-up   # Wait for: E1 Setup Complete with CU-CP (10.53.N.10)
make run-du      # Wait for: F1 Setup Complete + Cell Active + PNT/Defense YAML toggles logged

# Step 5: Start Tactical Mobile Ops Orchestration (PACE Engine, Attrition Mesh/CRDT/DTN, Soldier C2 Console)
python3 -m services.pace_orchestrator.cli run --config configs/mobile/pace_plan.yml &
python3 -m services.attrition_mesh.mesh_node --config configs/mobile/attrition_mesh.yml &
python3 -m services.soldier_c2_console.c2_server --port 8090 --tak-host tak-server --tak-port 8087 &
```


## Phase 3 — Automated Pre-Mission BIST & End-to-End Verification Gates

Before declaring the site GREEN / MISSION-READY (and committing an A/B trial image slot), run the automated verification gates:

```bash
# 1. Verify all OCUDU defense YAML configs + 14 Defense GTests + 36 Mobile GTests + 60 Python pytests
make verify-defense-fast
make verify-mobile-ops-fast

# 2. Verify live 5G SA Data Plane (0% ICMP loss over oaitun_ue1 -> Aether UPF -> N6 DN + PCAP check)
make e2e-baseline

# 3. Verify live Dual-PDU VoNR Voice + Kamailio IMS + Aether N5 AF QoS Bearer + SMSoIMS
make e2e-ims

# 4. Verify NTPF, TAK Server, TAKX Bridge & real-time Beam-Nulling / PRB-Blanking dApps
make ntpf-test && make tak-server-test && make takx-bridge-test
make dapp-build && make dapp-prb-blanking-build

# 5. Commit A/B image slot once all 5 subsystems (ocucp, ocuup, odu, pace, mesh) report 3/3 healthy probes
```


# 4. Scaling & Federating Multiple Networks (Together or Disconnected)

Scaling from one tactical bubble to 5, 25, or 100+ networks requires a federated-autonomous architecture: every network is a complete, self-healing 5G island that shares routing, voice, situational awareness, subscriber state, and telemetry when inter-network links are present, yet suffers ZERO local service degradation when links are cut.

![Figure 2: Three-Tier Multi-Network Federation Topology — Sites A & B operating federated while Site C survives seamlessly as a disconnected island.](images/oam_fig_02_federation_scale.png)
*Figure 2: Three-Tier Multi-Network Federation Topology — Sites A & B operating federated while Site C survives seamlessly as a disconnected island.*


## 4.1 Collision-Free Multi-Network Addressing & 5G Identity Plan

The #1 reason ad-hoc 5G deployments break when connected together is duplicate IP pools (every site using 10.45.0.0/16 or 10.53.1.0/24) and overlapping PCIs/gNB-IDs. Enforce this deterministic Site-ID (N = 1..250) allocation schema in NetBox from Day 1:

| Resource / Identifier | Deterministic Allocation Rule (Site ID = N) | Site 1 (ALPHA) | Site 2 (BRAVO) | Site 3 (CHARLIE) | Why It Matters for Federation |
| --- | --- | --- | --- | --- | --- |
| PLMN / Slice S-NSSAI | Shared PLMN 00101, SST=1, SD=0x010203 | 00101 / 1-010203 | 00101 / 1-010203 | 00101 / 1-010203 | Allows any soldier UE to roam seamlessly across all sites |
| gNB-ID (22-bit) & TAC | gNB-ID = 100 + N  |  TAC = 100 + N | gNB 101 / TAC 101 | gNB 102 / TAC 102 | gNB 103 / TAC 103 | Unique 3GPP NCGI & TAI for Xn handover and NTPF tracking |
| UE Internet Pool (N6) | 10.45.<N>.0/24 (routed via FRR BGP) | 10.45.1.0/24 | 10.45.2.0/24 | 10.45.3.0/24 | Zero NAT collisions; direct UE-to-UE IP reachability across sites |
| UE IMS/VoNR Pool | 10.46.<N>.0/24 (routed via FRR BGP) | 10.46.1.0/24 | 10.46.2.0/24 | 10.46.3.0/24 | Direct cross-network RTP media & SIP signaling |
| RAN / Core Transit | 10.53.<N>.0/24 (RAN) & 10.54.<N>.0/24 (CP) | 10.53.1.0/24 | 10.53.2.0/24 | 10.53.3.0/24 | Unambiguous Xn-C/U, N2 backup AMF & OAM reachability |
| BGP Autonomous System | Private 2-byte ASN = 65000 + N | AS 65001 | AS 65002 | AS 65003 | Clean dynamic eBGP route propagation over PACE WAN links |
| IMSI / MSISDN Ranges | IMSI 00101<NN>000001..999 / MSISDN 900<NN>0001 | 900010001..999 | 900020001..999 | 900030001..999 | Deterministic Kamailio SIP trunk prefix routing (900NN*) |
| PCI / PRACH Pool | Base PCI [N*10..N*10+9] + MOB-RF-001 SON | PCI 10..19 | PCI 20..29 | PCI 30..39 | Zero PCI mod-3/mod-30 collision when convoys physically merge |


## 4.2 How Multiple Networks Operate TOGETHER (8 Federation Planes)

- **1. Dynamic Transport & PACE Routing Overlay (FRR BGP + CSfC IPsec/WireGuard + MOB-PACE-001):** Each site's edge router runs FRRouting (BGP) over encrypted CSfC IPsec or WireGuard tunnels across all available WAN links (Primary Fiber/5G IAB, Alternate LEO SATCOM, Contingent MANET). BGP dynamically advertises 10.45.N.0/24, 10.46.N.0/24, and N6 service subnets; MOB-PACE-001 adjusts BGP Local-Preference/MED and OCUDU DDIL profiles as link quality changes.
- **2. Inter-Network RAN Mobility (Xn-C / Xn-U & Multi-Hop IAB):** When two sites are in RF proximity and linked over the overlay, OCUDU CU-CPs peer over XnAP (10.53.1.10 <-> 10.53.2.10) for seamless active handover. Mobile relay vehicles automatically re-parent across donors using MOB-RF-003 (cycle-free Make-Before-Break + Doppler pre-comp).
- **3. Federated Core & Roaming (Aether Local Breakout + Backup AMF):** Every site runs its own local Aether SD-Core with the full CRDT-replicated subscriber database so any UE from Site 1 can immediately attach at Site 2 with Local Breakout (LBO) and low latency—zero trombone backhaul to Site 1 required. CU-CP extra_amfs can also point to a neighbor site's AMF for N2 redundancy (DEF-DDIL-001).
- **4. Cross-Network VoNR Voice & SMS (Kamailio IMS SIP Trunking):** Each site's Kamailio S-CSCF/I-CSCF routes local MSISDNs (90001*) locally and forwards peer site prefixes (90002* -> 10.54.2.20:5060) over mTLS SIP trunks with RTPengine bridging media across the routed N6 overlay. A soldier on Site 1 dials a soldier on Site 2 with native 5G VoNR QoS (N5 AF DRB 3).
- **5. Cross-Network Situational Awareness (TAK Server Federation + NTPF):** Site TAK Servers peer via native TAK Federation (mTLS TCP :9000) to the Tier-2 TAK Hub or directly peer-to-peer, sharing blue-force CoT, EW jamming rings, and PACE badges. NTPF instances aggregate multi-site 3GPP RF/IAB topology graphs into one unified Common Operating Picture.
- **6. Conflict-Free Security & Subscriber State (CRDT + Shared Root PKI):** Every site trusts the same Tier-2 Root CA, so X.509 certificates minted by Site 1's Intermediate CA are immediately trusted by Site 2. Subscriber adds/updates and HMAC-signed stun/kill revocations synchronize across sites via MOB-MESH-002 CRDT gossip.
- **7. Fleet-Wide Observability & Alarm Correlation:** Every site's vmagent remote-writes metrics to Tier-2 VictoriaMetrics; Fluent Bit forwards logs to Loki & Wazuh; Alertmanager routes alerts to Keep so NOC engineers see all 100 sites in one Grafana/Keep pane.
- **8. Staged Fleet OTA Rollouts:** Tier-2 HawkBit/Mender pushes signed OCUDU/container/OS updates in canary rings (Ring 0 Lab -> Ring 1 Single Node -> Ring 2 Company -> Ring 3 Fleet) using binary deltas and automatic A/B rollback if any node fails health checks.


## 4.3 How Each Network Operates INDEPENDENTLY When Disconnected (Autonomous Island Mode)

Disconnection is treated as a normal operating state—not an error condition. Every site enforces five strict architectural invariants so severing all backhaul links produces ZERO local disruption:

- **Invariant 1 — Full Local 5GC, IMS & TAK Stack:** Because Aether 5GC, Kamailio IMS/PyHSS, RTPengine, and TAK Server run locally inside each site, 100% of intra-site 5G data, VoNR calls, SMS, and ATAK PLI continue uninterrupted when WAN links drop.
- **Invariant 2 — Local Offline-Capable Intermediate CA & Cached RBAC:** Each site's step-ca Intermediate CA continues signing/renewing local TLS/DTLS/IPsec certificates offline, and Keycloak/OAM caches mission-window credentials provisioned in the .mdl.
- **Invariant 3 — Local Disk Spooling for KPIs, Logs & DTN Messages:** vmagent spools Prometheus metrics to local NVMe (-remoteWrite.maxDiskUsagePerURL=5GB), Fluent Bit buffers audit logs locally, and RFC 9171 DTN (MOB-MESH-003) queues cross-site messages in priority order (EXPEDITED > NORMAL > BULK) with custody tracking.
- **Invariant 4 — Local Attrition & PNT Survival:** If a site loses its lead donor vehicle while disconnected, MOB-MESH-001 promotes a surviving vehicle in <3s. If GNSS is simultaneously jammed/spoofed, DEF-PNT-001..003 holds TDD frame alignment on local CSAC + OTA IAB sync.
- **Invariant 5 — Local Security Containment:** If a soldier's handset is captured while the site is disconnected, the local commander hits NODE CAPTURED on the NVG C2 Console: CU-CP immediately kills the handset (MOB-ATT-001) and records a signed revocation tombstone in the local CRDT store + an EXPEDITED DTN bundle waiting for reconnection.

![Figure 3: Complete DDIL Multi-Network Lifecycle — Connected Federation, Autonomous Disconnected Island Survival, and Automated Conflict-Free Reconvergence.](images/oam_fig_03_ddil_lifecycle.png)
*Figure 3: Complete DDIL Multi-Network Lifecycle — Connected Federation, Autonomous Disconnected Island Survival, and Automated Conflict-Free Reconvergence.*


## 4.4 Automatic Reconnection & Conflict-Free Re-Convergence Sequence

When backhaul (Fiber/SATCOM/MANET) or RF line-of-sight between two disconnected networks is restored, reconvergence executes automatically in deterministic priority order:

- **Step 1 (T+0s..15s) — Anti-Flap PACE Promotion & Overlay Restore:** MOB-PACE-001 verifies consecutive healthy probes past the dwell timer before promoting the link, preventing route flapping. CSfC IPsec/WireGuard tunnels re-establish and FRR eBGP exchanges site prefixes (10.45.N.0/24, 10.46.N.0/24).
- **Step 2 (T+2s) — Physical RF Deconfliction (If Moving Convoys Converge):** MOB-RF-001 Tactical SON inspects neighbor cell reports and automatically resolves any exact/mod-3/mod-30 PCI, PRACH root, or adjacent-channel collision without dropping UEs.
- **Step 3 (T+5s) — Security-First CRDT Merge (Revocation Always Wins):** Sites exchange MOB-MESH-002 CRDT state vectors. Vector-clock LWW merges any newly provisioned UEs, while signed revocation tombstones strictly override older OR newer 'active' records—guaranteeing a handset captured in Island A is immediately locked out of Island B and exported cleanly into Aether simapp.yaml.
- **Step 4 (T+5s..60s) — RFC 9171 DTN Priority Burst Drain:** MOB-MESH-003 drains queued cross-site bundles strictly by priority: EXPEDITED (revocations, MEDEVAC, fires) -> NORMAL (CoT tracks, SitReps) -> BULK (ISR clips), respecting the active PACE tier's bandwidth budget and DSCP shedding rules.
- **Step 5 (T+15s..5m) — Telemetry, Audit & COP Backfill:** vmagent flushes disk-spooled KPIs to Tier-2 VictoriaMetrics (rate-limited so backfill never starves live C2/voice), Fluent Bit delivers buffered SIEM audit trails to Wazuh/Loki, and TAK Server Federation + NTPF merge the complete multi-site Common Operating Picture.


## 4.5 Repeatable 7-Step Playbook: Adding Site N to an Existing Federation (<15 Min)

```bash
# Example: Onboarding Site 4 (DELTA — Site ID N=4) into an existing 3-site federation
# 1. Allocate in NetBox: Site=4 -> UE 10.45.4.0/24, IMS 10.46.4.0/24, RAN 10.53.4.0/24, ASN 65004, gNB 104, TAC 104
# 2. Mint Intermediate CA cert for site-04 from Tier-2 Root step-ca
# 3. Pack encrypted site_04.mdl with Site 4 parameters & YAML toggles -> boot Site 4 via zero_touch_boot.py

# 4. FRR BGP peering snippet on Site 4 edge router (/etc/frr/frr.conf):
router bgp 65004
 bgp router-id 10.53.4.1
 neighbor 10.255.0.1 remote-as 65000         # Tier-2 Hub Route Reflector over WireGuard/IPsec
 neighbor 10.255.0.1 timers 5 15
 address-family ipv4 unicast
  network 10.45.4.0/24                       # Site 4 UE Internet Pool
  network 10.46.4.0/24                       # Site 4 UE IMS/VoNR Pool
  network 10.53.4.0/24                       # Site 4 RAN / Xn / OAM Subnet
  network 10.54.4.0/24                       # Site 4 Core / IMS / TAK Subnet
 exit-address-family

# 5. vmagent DDIL-buffered remote-write snippet (docker-compose.oam-edge.yml):
#    -remoteWrite.url=https://vm.noc.internal:8428/api/v1/write
#    -remoteWrite.tmpDataPath=/var/lib/vmagent-spool
#    -remoteWrite.maxDiskUsagePerURL=5GB
#    -remoteWrite.label=site_id=site-04

# 6. Kamailio IMS dialplan prefix route on Site 4 -> Hub/Peers:
#    90001* -> sip:10.54.1.20:5060;transport=tls   (Site 1 ALPHA)
#    90002* -> sip:10.54.2.20:5060;transport=tls   (Site 2 BRAVO)
#    90003* -> sip:10.54.3.20:5060;transport=tls   (Site 3 CHARLIE)

# 7. TAK Server Federation & Verification:
#    Enable outbound mTLS federation link to tak-hub.noc.internal:9000, verify BGP routes (`vtysh -c "show ip bgp"`),
#    place cross-site VoNR test call (900040001 -> 900010001), unplug WAN for 5 min to verify island survival,
#    reconnect WAN and confirm CRDT + DTN + vmagent backfill complete with 0% data loss.
```


# 5. Phased Implementation Roadmap & Effort Summary

| Phase | Target Milestone | Deliverables (Drop-In + Thin Glue) | Estimated Effort |
| --- | --- | --- | --- |
| Phase 1: Deployable Field Pilot | 3-5 autonomous vehicles / outdoor convoy demo | 1. docker-compose.oam-edge.yml (vmagent + Grafana + Fluent Bit + Alertmanager + node/redfish/smartctl exporters); 2. Custom SDR/PA/CSAC exporter + Pre-Mission BIST & Redacted AAR script; 3. Unified Subscriber/EUD Provisioner (Aether + PyHSS + TAK + Revocation); 4. Collision-free multi-site IP/ASN/gNB templates + FRR BGP + WireGuard/IPsec overlay | 3–5 eng-weeks |
| Phase 2: Scalable Multi-Site Fleet | 10–100+ sites with centralized NOC & SMO | 1. Netopeer2 + sysrepo + OCUDU O1/YANG Mediator + OFH M-Plane call-home; 2. Tier-2 NOC stack: VictoriaMetrics cluster, Keep RCA, NetBox, Keycloak (CAC/PIV SSO), Wazuh SIEM/STIG; 3. Smallstep step-ca Root + per-site Offline Intermediate CA + 802.1X MKA; 4. RAUC + Eclipse HawkBit (or Mender) OS-level A/B delta OTA + Graceful Cell Drain | 6–10 eng-weeks |
| Phase 3: Enterprise / Program of Record | Carrier-grade / DoD POR ATO & roaming | 1. Intel Aether ROC multi-site management + 3GPP TS 32.422 Remote Subscriber Call-Trace / MDT; 2. Commercial GSMA SGP.32 eSIM SM-DP+ integration + CDR / SATCOM airtime quota accounting; 3. DoD EKMS/KMI hardware key-fill + automated RMF/STIG ConMon reporting | 3–6 months |
