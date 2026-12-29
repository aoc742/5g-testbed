# 3GPP TS 23.5xx / TS 29.5xx (Proposed) — Network Topology & Position Function (NTPF)

> **Document Control**
> - **Identifier:** `TS-NTPF-001` (Proposed 3GPP Release 19+ Stage 1 / Stage 2 / Stage 3 Technical Specification)
> - **Title:** 5G System (5GS); Network Topology and Position Function (NTPF) — Architecture, Information Model, Functional Procedures, and `Nntpf` Service-Based Interface
> - **Version:** `1.0.0` (Implementation Baseline `ocudu-ntpf` v0.1.0)
> - **Status:** Active Specification (OCUDU + Duranta + Open5GS 5G SA / Rel-18 mIAB Workspace)
> - **OpenAPI Contract:** [Nntpf_TopologyPosition.yaml](openapi/Nntpf_TopologyPosition.yaml) (OpenAPI 3.1.0)
> - **Traceability Registry:** [requirements.yaml](requirements.yaml)

---

## Table of Contents

1. [Scope & Motivation](#1-scope--motivation)
2. [Normative & Informative References](#2-normative--informative-references)
3. [Definitions, Symbols, and Abbreviations](#3-definitions-symbols-and-abbreviations)
4. [Reference Architecture (Stage 2)](#4-reference-architecture-stage-2)
5. [Unified Spatial & Topological Information Model](#5-unified-spatial--topological-information-model)
6. [Functional Procedures](#6-functional-procedures)
7. [Stage 3 `Nntpf` Service-Based Interfaces](#7-stage-3-nntpf-service-based-interfaces)
8. [Security Architecture](#8-security-architecture)
9. [High Availability, Scalability & Deployment Profiles](#9-high-availability-scalability--deployment-profiles)

---

## 1. Scope & Motivation

### 1.1 Scope

This Technical Specification defines the Stage 1 service requirements, Stage 2 functional architecture and unified spatial/topological information model, and Stage 3 RESTful / streaming Service-Based Interfaces (`Nntpf`) for the **Network Topology & Position Function (NTPF)** — a 5G Core (5GC) Network Function designed to maintain an authoritative, real-time, 3D geospatial and multi-layer topological digital twin of a **fully mobile and modular 5G System**.

NTPF tracks the live position, 3D velocity, attitude, uncertainty, operational state, and logical/RF connectivity of **every entity in the 5GS** — from mobile 5GC Network Functions (`AMF`, `SMF`, `UPF`, `NRF`, `LMF`, `NTPF`) and disaggregated RAN functions (`gNB-CU-CP`, `gNB-CU-UP`, `gNB-DU`, `IAB-donor-DU`, `IAB-DU`, `mIAB-DU`, `O-RU`) down to serving NR cells, multi-hop Integrated Access and Backhaul (IAB) / Mobile IAB (`mIAB`) routes, `IAB-MT`/`mIAB-MT` backhaul terminations, and Access UEs.

### 1.2 Why Standardized LMF (`TS 23.273` / `TS 29.572`) Is Insufficient

In 3GPP Releases 15 through 18, location services in the 5G System are anchored on the **Location Management Function (LMF)** specified in 3GPP TS 23.273 (Stage 2) and TS 29.572 (`Nlmf_Location` Stage 3), using LTE Positioning Protocol (LPP) over N1/NR-Uu and NR Positioning Protocol A (NRPPa, TS 38.455) over N2/NGAP. LMF relies on a fundamental architectural assumption inherited from fixed macro cellular networks: **only the User Equipment (UE) moves, while the RAN (gNB/TRP) and 5GC infrastructure are statically surveyed, fixed-coordinate anchors.**

That assumption breaks down in modern expeditionary, tactical, maritime, aerial, disaster-response, and Rel-18 Mobile IAB (`mIAB`) deployments where **the entire 5G network is mobile and modular**:

- **Mobile 5GC & CU-CP/CU-UP Shelters:** Containerized 5GC NFs and `ocucp`/`ocuup` instances ride on command vehicles, ships, or airborne relays (`GROUND_VEHICLE`, `MARITIME_VESSEL`, `AIRBORNE_UAV`, `PORTABLE_KIT`).
- **Rel-18 Mobile IAB (`mIAB`) Relays & Multi-Hop Backhaul:** Vehicle- or UAV-mounted `mIAB-DU` + `mIAB-MT` nodes continuously move while serving downstream Access UEs and chaining over multi-hop BAP (TS 38.340) wireless backhaul and NR-DC dual-parent (`UU_BH_MCG` + `UU_BH_SCG`) links, dynamically migrating between F1-terminating and Non-F1-terminating IAB-donor-CUs.
- **Disaggregated Modular RAN (`CU-CP` / `CU-UP` / `DU` / `O-RU`):** Physical mounting relationships (e.g., an `O-RU` mast, `mIAB-DU`, and `mIAB-MT` co-located on one UAV platform sharing one RTK-GNSS/INS unit) are invisible to LMF.
- **Closed-Loop Mobility & RF Coupling:** Predicting backhaul RLF, triggering proactive inter-donor mIAB migration, enforcing operational geofences, or driving hardware-in-the-loop virtual RF propagation (`zmq-rf-broker` via TR 38.901) requires simultaneous knowledge of both **3D kinematics** and **multi-layer protocol topology** (`N2`, `N3`, `E1`, `F1-C`, `F1-U`, `O-FH`, `Uu`, `BAP`).

| Capability Dimension | 3GPP LMF (`TS 23.273` / `TS 29.572`) | 3GPP NTPF (`Nntpf`, Proposed) |
| :--- | :--- | :--- |
| **Tracked Subject Scope** | Access UEs only (identified by SUPI/PEI/GUTI) | Entire 5GS: Platforms, 5GC NFs, CU-CP/CU-UP, DUs, Donor/IAB/mIAB DUs, O-RUs, Cells, IAB-MT/mIAB-MT, Access UEs (17 node types, 5 layers) |
| **Infrastructure Anchor Model** | Assumes fixed, statically configured TRP/gNB coordinates | Every infrastructure node and cell is a first-class kinematic object with 3D WGS-84/ENU pose, velocity, and attitude |
| **Physical Hosting / Co-location** | Not modeled | Explicit `Platform` entity with automatic kinematic inheritance to co-hosted logical NFs/RAN nodes |
| **Multi-Layer Topology Graph** | None (flat serving-cell ID only) | Full directed/undirected graph across 14 interface types (`SBI`, `N2`, `N3`, `N4`, `Xn-C/U`, `E1`, `F1-C/U`, `O-FH`, `Uu-Access`, `Uu-BH-MCG/SCG`, `COLOCATED_IPC`) |
| **IAB / Rel-18 mIAB Routing** | Not modeled | Native `IabRoute` modeling: 20-bit BAP Routing ID (10-bit Address + 10-bit Path ID), hop chains, MCG/SCG roles, F1-terminating vs. Non-F1-terminating Donor CU |
| **Position Source Fusion** | Radio positioning (NRPPa/LPP/A-GNSS) per UE request | Continuous 10-tier priority fusion (`RTK_GNSS > INS > GNSS > LMF_NRPPA > LMF_LPP > RF_RANGING > DEAD_RECKONING > STATIC > SIMULATED > UNKNOWN`) |
| **LMF Interworking** | Standalone positioning server | Consumes `Nlmf_Location` GAD estimates as fused UE/MT inputs and supplies live moving-TRP coordinates back to positioning workflows |
| **GNSS-Denied Resilience** | Degrades to radio-only UE fixes (which fail if TRPs move without GNSS) | Automatic kinematic dead-reckoning (`DEAD_RECKONING`) and inter-node `RF_RANGING` fallback with uncertainty expansion |
| **Query & Exposure API** | Request/response UE location (`determine-location`) | Spatial proximity search, end-to-end UE-to-UPF path tracing, cell/IAB-route subgraphs, geofence alerting, WebSocket/SSE/Webhook real-time event exposure |
| **RF Channel / Digital Twin Coupling** | None | Closed-loop TR 38.901 path-loss, SS-RSRP, and sample-accurate TOF synchronization to `zmq-rf-broker` |

### 1.3 Stage 1 Service Requirements Summary

1. **Unified Registry & Freshness:** NTPF shall maintain a live registry of all platforms, network nodes, cells, topology links, and IAB routes with deterministic TTL-based staleness detection (`ONLINE -> DEGRADED -> STALE -> OFFLINE`).
2. **Low-Latency Telemetry & Push:** Position and topology updates shall be ingested at >= 100 reports/s per single-node instance and pushed to WebSocket/SSE/Webhook subscribers within <= 100 ms p95.
3. **Geodesy & Uncertainty Fidelity:** All coordinates shall be normalized in WGS-84 (`EPSG:4326`) with derived local East-North-Up (ENU) tangent-plane coordinates and 3GPP TS 23.032 GAD uncertainty shapes.
4. **Standards-Aligned SBI Interoperability:** NTPF shall register its NFProfile via `Nnrf_NFManagement` (`TS 29.510`), ingest `Nlmf_Location` payloads (`TS 29.572`), and expose an OpenAPI 3.1.0 compliant REST/HTTP2/WebSocket interface under `/nntpf-*/v1`.

---

## 2. Normative & Informative References

The following documents contain provisions which, through reference in this specification, constitute normative or informative provisions of NTPF:

| Reference | Title / Scope | Relevance to NTPF |
| :--- | :--- | :--- |
| **3GPP TS 23.501** | System architecture for the 5G System (5GS) | SBA framework, NF definitions (`AMF`, `SMF`, `UPF`, `NRF`, `LMF`, `NWDAF`, `NEF`), PLMN/TAC/S-NSSAI identifiers |
| **3GPP TS 23.502** | Procedures for the 5G System (5GS) | NF registration, service discovery, event exposure subscription patterns |
| **3GPP TS 23.273** | 5G System (5GS) Location Services (LCS) | Stage 2 LMF positioning architecture and interworking boundaries |
| **3GPP TS 23.032** | Universal Geographical Area Description (GAD) | Ellipsoid point, uncertainty circle/ellipse/ellipsoid, altitude, and confidence encoding |
| **3GPP TS 29.500** | 5G System; Technical Realization of Service Based Architecture | Stage 3 HTTP/2, JSON Patch (`RFC 6902`), ProblemDetails (`RFC 7807`), OAuth2/mTLS SBI conventions |
| **3GPP TS 29.510** | Network Function Repository Services (`Nnrf_NFManagement`) | `NFProfile` registration (`PUT`), heartbeat (`PATCH`), and deregistration (`DELETE`) with Open5GS NRF |
| **3GPP TS 29.572** | Location Management Services (`Nlmf_Location`) | `LocationData` / `GeographicArea` schema ingested via `/nntpf-position/v1/lmf-reports` |
| **3GPP TS 38.401** | NG-RAN; Architecture description | Split `gNB-CU-CP` / `gNB-CU-UP` / `gNB-DU`, IAB-donor, IAB-node, and Rel-18 `mIAB` split F1/Non-F1-terminating Donor CU architecture |
| **3GPP TS 38.473** | NG-RAN; F1 Application Protocol (F1AP) | `gNB-DU ID`, `NR-CGI`, cell status, BAP address/routing configuration over F1-C |
| **3GPP TS 38.340** | NR; Backhaul Adaptation Protocol (BAP) specification | 10-bit BAP Address, 10-bit Path ID (20-bit BAP Routing ID), BH-RLC channel mapping, BH RLF recovery |
| **3GPP TS 38.455** | NG-RAN; NR Positioning Protocol A (NRPPa) | TRP location/positioning measurement exchange feeding `LMF_NRPPA` fixes |
| **3GPP TR 38.901** | Study on channel model for frequencies from 0.5 to 100 GHz | UMi-Street Canyon LOS path loss model (Table 7.4.1-1) used for RF attenuation and SS-RSRP estimation |
| **O-RAN.WG10.O1** | O-RAN Operations and Maintenance Interface (O1) | Southbound O-RU / DU / CU configuration and CM/PM telemetry alignment |
| **O-RAN.WG3.E2AP** | O-RAN Near-RT RIC E2 Application Protocol (E2) | Near-real-time RAN KPM / mobility telemetry collector hook |
| **NGA.STND.0036** | World Geodetic System 1984 (WGS-84) | Reference ellipsoid (`a = 6378137.0 m`, `f = 1/298.257223563`) for ECEF and local ENU transforms |

---

## 3. Definitions, Symbols, and Abbreviations

- **BAP:** Backhaul Adaptation Protocol (TS 38.340).
- **BH-RLC:** Backhaul Radio Link Control channel carried over `UU_BH_MCG` or `UU_BH_SCG`.
- **ENU:** East-North-Up local tangent-plane Cartesian coordinate system anchored at a configurable WGS-84 `reference_origin`.
- **F1-Terminating Donor CU:** In Rel-18 mIAB inter-donor migration (TS 38.401), the IAB-donor-CU that continues terminating the mIAB-DU's F1-C/F1-U interfaces while the co-located mIAB-MT has migrated to a target Donor.
- **Non-F1-Terminating Donor CU:** In Rel-18 mIAB inter-donor migration, the target IAB-donor-CU managing the mIAB-MT's RRC/BAP backhaul path and tunneling F1 traffic back to the F1-terminating Donor CU.
- **GAD:** Universal Geographical Area Description (TS 23.032).
- **mIAB:** Mobile Integrated Access and Backhaul (3GPP Release 18).
- **NR-DC:** New Radio Dual Connectivity (concurrent MCG primary and SCG secondary backhaul legs for IAB-MT).
- **NTPF:** Network Topology & Position Function.
- **PNT:** Positioning, Navigation, and Timing.
- **SBI:** Service-Based Interface (HTTP/2 + JSON over TLS/TCP per TS 29.500).
- **TRP:** Transmission Reception Point (O-RU / sector antenna).

---

## 4. Reference Architecture (Stage 2)

### 4.1 5GC Service-Based Architecture with `NTPF` (`Nntpf`)

NTPF operates as a first-class 5GC Network Function attached to the Service-Based Interface (SBI) bus alongside `NRF`, `AMF`, `SMF`, `UPF`, `LMF`, `NWDAF`, and `NEF`. Southbound collectors ingest live telemetry from OCUDU (`ocucp`, `ocuup`, `odu`), Duranta (`nr-uesoftmodem` Access UE / `IAB-MT` / `mIAB-MT`), Open5GS metrics/NRF, platform PNT agents, O-RAN O1/E2 adapters, and the Multi-Node ZMQ Virtual RF Broker (`zmq-rf-broker`). Northbound interfaces expose unified topology, spatial queries, and live event streams to operations consoles, NWDAF analytics, external AFs via NEF, and closed-loop mobility/RF controllers.

```mermaid
flowchart TB
    subgraph NB["Northbound Consumers & Exposure"]
        UI["NTPF Command Center UI\n(Map / Graph / Path Tracer / Ops)"]
        AF["External AF / Mission C2\n(via NEF)"]
        ORCH["Mobility & RF Orchestrator\n(mIAB / NR-DC Policy)"]
    end

    subgraph SBI_CORE["5G Core Service-Based Architecture (5GC SBI)"]
        NRF["NRF\n(Nnrf)"]
        AMF["AMF\n(Namf)"]
        SMF["SMF\n(Nsmf)"]
        LMF["LMF\n(Nlmf)"]
        NWDAF["NWDAF\n(Nnwdaf)"]
        NEF["NEF\n(Nnef)"]
        NTPF["NTPF\n(Nntpf: Registry / Position /\nTopology / Events / Ops)"]
        BUS(("5GC Service-Based Interface Bus\nHTTP/2 + JSON + OAuth2/mTLS"))

        NRF --- BUS
        AMF --- BUS
        SMF --- BUS
        LMF --- BUS
        NWDAF --- BUS
        NEF --- BUS
        NTPF === BUS
    end

    UPF["UPF\n(N3 / N4 / N6)"]
    SMF -- "N4 (PFCP)" --> UPF

    subgraph SB["Southbound RAN, UE, PNT & Channel Telemetry"]
        CU["OCUDU CU-CP & CU-UP\n(N2 / E1 / F1-C / F1-U / Xn)"]
        DU["OCUDU Donor-DU / IAB-DU / mIAB-DU\n(BAP / F1 / O-FH)"]
        ORAN["O-RAN O-RU / SMO / RIC\n(O1 / E2 Telemetry)"]
        UE["Duranta Access UE & IAB-MT / mIAB-MT\n(NR-Uu / BAP / NR-DC)"]
        PNT["Platform PNT Agents\n(RTK-GNSS / INS / Dead-Reckoning)"]
        ZMQ["ZMQ Virtual RF Broker\n(10.53.1.15:5555 TCP JSON)"]
    end

    NTPF -- "WebSocket / SSE / REST" --> UI
    NEF -- "Nnef Exposure" --> AF
    NTPF -- "Nntpf_EventExposure" --> ORCH

    CU -- "Config / Log / F1-E1 Collector" --> NTPF
    DU -- "Cell / BAP / Link Collector" --> NTPF
    ORAN -- "O1/E2 Adapter" --> NTPF
    UE -- "MT / UE Telemetry" --> NTPF
    PNT -- "Nntpf_PositionIngestion" --> NTPF
    NTPF <-- "TR 38.901 Attenuation & Delay Sync" --> ZMQ
    AMF -- "N2 (NGAP)" --> CU
    UPF -- "N3 (GTP-U)" --> CU
```

### 4.2 End-to-End Mobile IAB Kinematic Update, LMF Interworking & Live Push Sequence

The following sequence diagram illustrates the coordinated control loop when a mobile vehicle/UAV platform carrying a Rel-18 `mIAB-DU` + `mIAB-MT` moves, an LMF radio fix arrives for an attached Access UE, NTPF recomputes topology metrics and geofences, updates the `zmq-rf-broker` channel matrix, and broadcasts delta events over WebSocket/SSE/Webhooks.

```mermaid
sequenceDiagram
    autonumber
    participant PNT as Platform PNT Agent (mIAB UAV/Vehicle)
    participant LMF as 5GC LMF (Nlmf_Location)
    participant NTPF as NTPF Engine (10.53.1.8:8085)
    participant NRF as Open5GS NRF (10.53.1.2:7777)
    participant ZMQ as ZMQ Virtual RF Broker (10.53.1.15:5555)
    participant UI as NTPF UI / Subscribers (WS / SSE / Webhook)

    Note over NTPF,NRF: Startup & Periodic Lifecycle (TS 29.510)
    NTPF->>NRF: PUT /nnrf-nfm/v1/nf-instances/ntpf-00101-01 (NFProfile)
    NRF-->>NTPF: 201 Created (REGISTERED)

    Note over PNT,NTPF: Mobile IAB Platform Kinematic Update
    PNT->>NTPF: POST /nntpf-position/v1/reports (entity_type=platform, fix_source=RTK_GNSS, lat/lon/alt, vel, att)
    NTPF->>NTPF: Enrich WGS-84 -> ENU (geo.py) & apply priority fusion (100 >= prior)
    NTPF->>NTPF: Propagate pose to co-hosted nodes (mIAB-DU, mIAB-MT, O-RU)\nwith position_inherited_from_platform=true
    NTPF->>NTPF: Recompute 3D slant distance, TR 38.901 path loss, SS-RSRP, latency on incident links
    NTPF->>NTPF: Evaluate GeofenceZone enter/exit predicates

    par Real-time Event Fan-out
        NTPF-->>UI: WS /nntpf-events/v1/stream -> POSITION_UPDATED, GEOFENCE_ENTER (revision N)
    and Closed-Loop Virtual RF Coupling
        NTPF->>ZMQ: TCP JSON {"cmd":"set_bidir","a":"donor_du","b":"miab_mt","atten_db":...,"delay_samples":...}
        ZMQ-->>NTPF: {"ok":true,"cmd":"set_bidir"}
    end

    Note over LMF,NTPF: LMF Nlmf_Location Interworking (TS 29.572)
    LMF->>NTPF: POST /nntpf-position/v1/lmf-reports (supi, GAD GeographicArea, positioning_modes=[DL_TDOA, MULTI_RTT])
    NTPF->>NTPF: Resolve SUPI -> UE node_id, map mode -> LMF_NRPPA (priority 75) or LMF_LPP (priority 70)
    NTPF->>NTPF: Apply freshness-weighted fusion & append PositionHistoryPoint
    NTPF-->>LMF: 200 OK (fused NetworkNode state)
    NTPF-->>UI: WS /nntpf-events/v1/stream -> POSITION_UPDATED (revision N+1)
```

### 4.3 Workspace Network Integration Profile

In the OCUDU + Duranta + Open5GS Docker Compose development stack (`ocudu_ran_net` `10.53.1.0/24`), NTPF integrates with zero modifications to core RAN data paths:

| Service / Container | IPv4 (`ocudu_ran_net`) | Port(s) | Protocol / Role |
| :--- | :--- | :--- | :--- |
| `open5gs` (NRF / AMF / SMF / UPF) | `10.53.1.2` | `7777` (NRF SBI), `9090` (AMF Prometheus) | 5GC NF registry (`Nnrf_NFManagement`) & AMF metrics |
| `ntpf` (`open5gs-ntpf0`) | `10.53.1.8` | `8085` (HTTP/2, WS, SSE, UI) | NTPF SBI (`Nntpf`), SQLite persistence, static UI host |
| `ocudu-cu-cp` | `10.53.1.10` | `38412` (N2), `38462` (E1), `38472` (F1-C) | Donor/gNB CU-CP |
| `ocudu-cu-up` | `10.53.1.11` | `2152` (N3/F1-U) | Donor/gNB CU-UP |
| `ocudu-du` | `10.53.1.12` | `4556` (ZMQ TX) | Donor-DU / IAB-DU / mIAB-DU |
| `zmq-rf-broker` | `10.53.1.15` | `5555` (TCP JSON control) | Lockstep multi-node virtual RF channel matrix (`23.04 Msps`) |
| `duranta-ue` | `10.53.1.20` | `4557` (ZMQ TX) | Access UE / IAB-MT / mIAB-MT |

---

## 5. Unified Spatial & Topological Information Model

All NTPF data structures are strictly typed (Pydantic v2 in `services/ntpf/ntpf/models.py` and OpenAPI 3.1.0 in [Nntpf_TopologyPosition.yaml](openapi/Nntpf_TopologyPosition.yaml)).

### 5.1 Coordinate Frames, Kinematics & TS 23.032 Uncertainty

#### 5.1.1 `GeoPosition` (WGS-84 + Local ENU)

| Field | Type | Range / Constraints | Description |
| :--- | :--- | :--- | :--- |
| `lat` | `number` | `[-90.0, 90.0]` | WGS-84 geodetic latitude (degrees) |
| `lon` | `number` | `[-180.0, 180.0]` | WGS-84 geodetic longitude (degrees) |
| `alt_m` | `number` | default `0.0` | Height above WGS-84 ellipsoid (meters) |
| `enu_e_m` | `number \| null` | computed | Local East offset relative to `reference_origin` (meters) |
| `enu_n_m` | `number \| null` | computed | Local North offset relative to `reference_origin` (meters) |
| `enu_u_m` | `number \| null` | computed | Local Up offset relative to `reference_origin` (meters) |

**WGS-84 to ECEF and Local ENU Normative Equations** (`a = 6378137.0 m`, `f = 1 / 298.257223563`, `e^2 = f(2 - f)`):
- Prime vertical radius of curvature: `N(phi) = a / sqrt(1 - e^2 * sin^2(phi))`
- ECEF coordinates: `X = (N + h) cos(phi) cos(lambda)`, `Y = (N + h) cos(phi) sin(lambda)`, `Z = (N(1 - e^2) + h) sin(phi)`
- Local ENU vector relative to origin `(phi_0, lambda_0, h_0)` with `(dX, dY, dZ) = (X - X_0, Y - Y_0, Z - Z_0)`:
  - `E = -sin(lambda_0) dX + cos(lambda_0) dY`
  - `N = -sin(phi_0) cos(lambda_0) dX - sin(phi_0) sin(lambda_0) dY + cos(phi_0) dZ`
  - `U = cos(phi_0) cos(lambda_0) dX + cos(phi_0) sin(lambda_0) dY + sin(phi_0) dZ`

#### 5.1.2 `Velocity3D` and `Attitude3D`

- **`Velocity3D`:** `speed_mps` (`>= 0.0`, horizontal ground speed m/s), `heading_deg` (`[0.0, 360.0)`, true azimuth clockwise from North), `vertical_speed_mps` (climb/descent rate m/s).
- **`Attitude3D`:** `roll_deg` (`[-180.0, 180.0]`), `pitch_deg` (`[-90.0, 90.0]`), `yaw_deg` (`[0.0, 360.0)`). Used to orient directional sector antennas mounted on pitching/rolling aircraft, vehicles, or vessels.

#### 5.1.3 `PositionUncertainty` (3GPP TS 23.032 GAD Shapes)

| Field | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `horizontal_m` | `number` | `>= 0.0`, default `5.0` | Horizontal uncertainty semi-axis / radius (meters) |
| `vertical_m` | `number` | `>= 0.0`, default `10.0` | Vertical altitude uncertainty (meters) |
| `confidence_pct` | `integer` | `[1, 100]`, default `95` | Statistical confidence percentage per TS 23.032 |
| `gad_shape` | `GadShape` | enum (5 values) | `POINT`, `POINT_UNCERTAINTY_CIRCLE`, `POINT_UNCERTAINTY_ELLIPSE`, `ELLIPSOID_POINT_ALTITUDE`, `ELLIPSOID_POINT_ALTITUDE_UNCERTAINTY_ELLIPSOID` |

#### 5.1.4 `PositionFixSource` Multi-Source Fusion Hierarchy

Every position fix carries a provenance enum ranked by a normative integer priority used during multi-source arbitration:

| Priority | `PositionFixSource` | Typical Horizontal Accuracy | Source Description |
| :---: | :--- | :--- | :--- |
| **100** | `RTK_GNSS` | 0.02 – 0.1 m | Real-Time Kinematic / PPP dual-frequency GNSS receiver |
| **90** | `INS` | 0.1 – 1.0 m | GNSS-aided Inertial Navigation System (tactical IMU/FOG) |
| **85** | `GNSS` | 1.5 – 5.0 m | Standard GPS/Galileo/GLONASS/BeiDou receiver |
| **75** | `LMF_NRPPA` | 1.0 – 10.0 m | 5GC LMF network-assisted NRPPa (`UL_TDOA`, `MULTI_RTT`, `UL_AOA`) |
| **70** | `LMF_LPP` | 3.0 – 25.0 m | 5GC LMF UE-assisted LPP (`DL_TDOA`, `A_GNSS`, `NR_ECID`) |
| **60** | `RF_RANGING` | 5.0 – 30.0 m | Inter-node Timing Advance / RTT / ZMQ or UWB RF ranging |
| **50** | `DEAD_RECKONING` | Drifting (`+0.5–2 m/s`) | Kinematic extrapolation from last valid pose + velocity vector |
| **40** | `STATIC` | Surveyed | Manually provisioned fixed site / tower coordinates |
| **30** | `SIMULATED` | Exact (virtual) | Scenario / digital-twin kinematic simulator |
| **0** | `UNKNOWN` | Unbounded | Uninitialized or unverified position fix |

### 5.2 `Platform` (Physical Host Entity)

A `Platform` represents a physical carrier hosting one or more logical 5G `NetworkNode` instances. Updating a platform's kinematics propagates seamlessly to all co-hosted nodes (e.g., an airborne UAV platform carrying `MIAB_DU` + `MIAB_MT` + `RU`, or a command truck carrying `CORE_AMF` + `CORE_SMF` + `CORE_UPF` + `CU_CP` + `CU_UP`).

- **`PlatformType` (7 values):** `FIXED_SITE`, `GROUND_VEHICLE`, `AIRBORNE_UAV`, `MARITIME_VESSEL`, `PORTABLE_KIT`, `HANDHELD`, `SATELLITE`.
- **Key Fields:** `platform_id`, `name`, `platform_type`, `position` (`GeoPosition`), `velocity` (`Velocity3D`), `attitude` (`Attitude3D`), `uncertainty` (`PositionUncertainty`), `fix_source`, `last_seen`, `metadata`.

### 5.3 `NetworkNode` (17 Node Types Across 5 Architectural Layers)

A `NetworkNode` represents any addressable 5G Core, RAN, or UE entity. Each `NodeType` deterministically maps to one of 5 `NodeLayer` values (`CORE`, `CU`, `DU`, `RU`, `UE`):

| Layer (`NodeLayer`) | `NodeType` Values (17 Total) | 3GPP / Workspace Role |
| :--- | :--- | :--- |
| **`CORE`** (7) | `CORE_AMF`, `CORE_SMF`, `CORE_UPF`, `CORE_NRF`, `CORE_LMF`, `CORE_NTPF`, `CORE_NF` | 5GC Control/User Plane NFs (`open5gs` AMF/SMF/UPF/NRF, LMF, NTPF, generic NF such as NWDAF/NEF/PCF) |
| **`CU`** (2) | `CU_CP`, `CU_UP` | Disaggregated gNB-CU / IAB-donor-CU Control Plane (`ocucp`) and User Plane (`ocuup`) |
| **`DU`** (4) | `DU`, `DONOR_DU`, `IAB_DU`, `MIAB_DU` | Standard gNB-DU, IAB-donor-DU, stationary IAB-DU, Rel-18 Mobile IAB-DU (`odu`) |
| **`RU`** (1) | `RU` | O-RAN Radio Unit (`O-RU`) / remote antenna head |
| **`UE`** (3) | `UE`, `IAB_MT`, `MIAB_MT` | Access UE, stationary IAB-MT, Rel-18 Mobile IAB-MT (`nr-uesoftmodem`) |

**Key `NetworkNode` Attributes:**
- **Identity & 3GPP Addressing:** `node_id`, `name`, `node_type`, `layer`, `platform_id`, `plmn` (default `"00101"`), `tac`, `gnb_id`, `gnb_du_id`, `bap_address` (`0..1023`, 10-bit TS 38.340 BAP Address), `supi` (e.g., `imsi-001010123456780`), `ip_addresses[]`, `serving_cell_id`.
- **Kinematics & Provenance:** `position`, `velocity`, `attitude`, `uncertainty`, `fix_source`, `position_timestamp`, `position_inherited_from_platform` (`bool`).
- **Lifecycle:** `state` (`ONLINE`, `DEGRADED`, `STALE`, `OFFLINE`), `ttl_seconds` (`5..86400`, default `30`), `last_seen`, `metadata`.

### 5.4 `CellInfo` & `SectorGeometry`

Models every NR serving/backhaul cell radiated by a `DU`/`DONOR_DU`/`IAB_DU`/`MIAB_DU` (and optionally a decoupled `RU`):
- **3GPP Radio Identity:** `cell_id`, `nr_cgi`, `pci` (`0..1007`), `plmn` (`"00101"`), `tac` (`7`), `dl_arfcn` (`632628`), `band` (`78`), `bandwidth_mhz` (`20`), `scs_khz` (`30`).
- **Functional Bindings:** `du_node_id`, `ru_node_id`, `cu_cp_node_id`, `attached_ue_ids[]`.
- **IAB / Rel-18 mIAB Capabilities:** `iab_support` (SIB1 `iab-Support-r16`), `mobile_iab_support` (parent cell accepts Rel-18 mIAB-MTs), `mobile_iab_cell` (cell itself is radiated by a moving `MIAB_DU`).
- **State & RF Footprint:** `state` (`ACTIVE`, `INACTIVE`, `BARRED`), `sector` (`SectorGeometry`: `azimuth_deg`, `beamwidth_deg`, `range_m`, `tx_power_dbm`, `tilt_deg`, `omni`).

### 5.5 `TopologyLink` (14 Interface Types Across 6 Planes)

Models every control-plane, user-plane, fronthaul, RF access, RF backhaul, and intra-platform IPC link between two `NetworkNode`s:

| `InterfaceType` (14) | `LinkPlane` (6) | 3GPP / O-RAN Protocol |
| :--- | :--- | :--- |
| `SBI` | `CONTROL` | 5GC HTTP/2 Service-Based Interface (`TS 29.500`) |
| `N2` | `CONTROL` | NGAP over SCTP (`AMF <-> CU_CP`, `TS 38.413`) |
| `N3` | `USER` | GTP-U over UDP (`UPF <-> CU_UP`, `TS 29.281`) |
| `N4` | `CONTROL` | PFCP (`SMF <-> UPF`, `TS 29.244`) |
| `XN_C` | `CONTROL` | XnAP over SCTP (`CU_CP <-> CU_CP` inter-donor migration, `TS 38.423`) |
| `XN_U` | `USER` | Xn-U GTP-U (`CU_UP <-> CU_UP` data forwarding) |
| `E1` | `CONTROL` | E1AP over SCTP (`CU_CP <-> CU_UP`, `TS 38.463`) |
| `F1_C` | `CONTROL` | F1AP over SCTP (`CU_CP <-> DU/DONOR_DU/IAB_DU/MIAB_DU`, `TS 38.473`) |
| `F1_U` | `USER` | F1-U GTP-U over UDP (`CU_UP <-> DU/DONOR_DU/IAB_DU/MIAB_DU`) |
| `O_FH` | `FRONTHAUL` | O-RAN Open Fronthaul 7.2x (`DU <-> RU`) |
| `UU_ACCESS` | `RF_ACCESS` | NR-Uu Access Link (`DU/RU <-> UE`) |
| `UU_BH_MCG` | `RF_BACKHAUL` | NR-Uu Backhaul Primary / MCG Leg (`Parent DU <-> IAB_MT/MIAB_MT`) |
| `UU_BH_SCG` | `RF_BACKHAUL` | NR-Uu Backhaul NR-DC Secondary / SCG Leg (`Secondary Parent DU <-> IAB_MT/MIAB_MT`) |
| `COLOCATED_IPC` | `INTERNAL` | Intra-platform BAP/F1/host bridge (`IAB_MT <-> IAB_DU`, `MIAB_MT <-> MIAB_DU`) |

**Live Link Telemetry Fields:** `link_id`, `source_node_id`, `target_node_id`, `interface_type`, `plane`, `state` (`UP`, `DEGRADED`, `DOWN`), `cell_id`, `distance_m` (3D slant range), `latency_ms`, `rsrp_dbm`, `sinr_db`, `atten_db`, `bap_rlc_channel_id`, `metric` (routing weight `>= 1`), `last_seen`, `metadata`.

### 5.6 `IabRoute` (Rel-16/17/18 Multi-Hop & Rel-18 mIAB Inter-Donor Routing)

Models end-to-end TS 38.340 Backhaul Adaptation Protocol routing entries across multi-hop IAB trees and NR-DC dual-parent topologies:
- **BAP Addressing:** `route_id`, `bap_routing_id` (20-bit canonical representation combining 10-bit `dest_bap_address` and 10-bit `path_id`, e.g. `"0x002:0x001"`), `source_bap_address` (`0..1023`), `dest_bap_address` (`0..1023`), `path_id` (`0..1023`).
- **Topology & Redundancy:** `direction` (`DOWNLINK`, `UPLINK`, `BIDIRECTIONAL`), `path_role` (`MCG_PRIMARY`, `SCG_SECONDARY`, `BACKUP`), `state` (`ACTIVE`, `STANDBY`, `FAILED`), `hop_node_ids[]`, `hop_bap_addresses[]`, `hop_count`.
- **Rel-18 mIAB Inter-Donor Migration:** `f1_terminating_cu_id` (anchor Donor CU retaining F1-C/F1-U to the moving `MIAB_DU`) and `non_f1_terminating_cu_id` (target Donor CU managing the migrated `MIAB_MT` wireless backhaul leg).
- **IP / QoS Mapping:** `dscp_list[]` (BH-RLC traffic differentiation), `tnl_ipv4_addrs[]` (F1-C/F1-U TNL IPv4 endpoints anchored on the IAB-node).

### 5.7 `GeofenceZone`, `TopologySnapshot`, `TopologyEvent`, and `PathTraceResult`

- **`GeofenceZone`:** Circular 2D operational boundary (`zone_id`, `name`, `center_lat`, `center_lon`, `radius_m`, `zone_type` in `COVERAGE_AOI | RESTRICTED | HANDOVER_TRIGGER | MISSION_BOX`, `active_node_ids[]`). Crossing triggers `GEOFENCE_ENTER` / `GEOFENCE_EXIT` events.
- **`TopologySnapshot`:** Atomic, monotonically versioned (`revision`) full state dump containing `nf_instance_id`, `plmn`, `scenario`, `nrf_status`, `platforms[]`, `nodes[]`, `cells[]`, `links[]`, `iab_routes[]`, `geofences[]`, and aggregate `summary` counters.
- **`TopologyEvent`:** Monotonically sequenced delta event (`event_id`, `revision`, `timestamp`, `event_type`, `entity_id`, `summary`, `payload`) spanning 13 event types: `SNAPSHOT`, `NODE_UPSERT`, `NODE_REMOVED`, `NODE_STATE_CHANGED`, `POSITION_UPDATED`, `CELL_UPSERT`, `LINK_UPSERT`, `LINK_STATE_CHANGED`, `IAB_ROUTE_UPDATED`, `HANDOVER_EVENT`, `GEOFENCE_ENTER`, `GEOFENCE_EXIT`, `SCENARIO_LOADED`.
- **`PathTraceResult`:** End-to-end shortest-path trace (`start_node_id`, `target_node_id`, `reachable`, `hop_count`, `node_ids[]`, `link_ids[]`, `cell_ids[]`, `iab_route_ids[]`, `total_distance_m`, `estimated_latency_ms`, `hops[]` of `PathHopDetail`).

---

## 6. Functional Procedures

### 6.1 NRF Registration, Heartbeat & Graceful Deregistration (`TS 29.510`)

1. **Startup Registration:** On initialization (when `nrf.enabled == true`), NTPF constructs a 3GPP TS 29.510 `NFProfile` containing `nfInstanceId` (`ntpf-00101-01`), `nfType` (`CUSTOM_NTPF`), `plmnList`, `fqdn`, `ipv4Addresses` (`10.53.1.8`), four `nfServices` (`nntpf-registry`, `nntpf-position`, `nntpf-topology`, `nntpf-events` on port `8085`), and `customInfo.capabilities`. It sends `PUT {nrf_uri}/nnrf-nfm/v1/nf-instances/{nfInstanceId}` over HTTP/2.
2. **Stock NRF Compatibility Fallback:** If an Open5GS/stock NRF rejects `nfType: "CUSTOM_NTPF"` with `HTTP 400 Bad Request` due to strict Rel-17 enum validation, NTPF automatically retries registration with `nfType: "LMF"` while preserving `customInfo.ntpfSpec: "TS-NTPF-v1"` and all four `nntpf-*` service descriptors. If NRF is unreachable, NTPF continues operating in `STANDALONE` mode and periodically retries registration.
3. **Periodic Heartbeat:** Every `heartbeat_interval_s` (default `15 s`), NTPF sends `PATCH /nnrf-nfm/v1/nf-instances/{nfInstanceId}` with `Content-Type: application/json-patch+json` and body `[{"op": "replace", "path": "/nfStatus", "value": "REGISTERED"}]`.
4. **Shutdown Deregistration:** On graceful shutdown (`SIGTERM`/`SIGINT`), NTPF cancels the heartbeat task and sends `DELETE /nnrf-nfm/v1/nf-instances/{nfInstanceId}`.

### 6.2 Platform-to-Node Kinematic Inheritance & Multi-Source Position Fusion

When a `PositionReport` arrives via `POST /nntpf-position/v1/reports` (or `/reports/batch`):

1. **ENU Enrichment:** NTPF transforms `(lat, lon, alt_m)` to `(enu_e_m, enu_n_m, enu_u_m)` relative to `reference_origin` via `geodetic_to_enu()`.
2. **Multi-Source Arbitration Rule:** Given an existing node position with priority `P_cur` and timestamp `T_cur`, and an incoming fix with priority `P_new` and timestamp `T_new`:
   - Accept unconditionally if `force_override == true`, no existing position exists, or `P_new >= P_cur`.
   - Accept a lower-priority source (`P_new < P_cur`) **only if** the higher-priority fix has aged beyond `lifecycle.position_stale_after_s` (default `20 s`), enabling seamless fallback during GNSS jamming/outage without higher-noise sources jittering an active RTK-GNSS/INS lock.
3. **Platform Inheritance:** When `entity_type == "platform"`, NTPF updates the `Platform` record and automatically propagates the fused `position`, `velocity`, `attitude`, `uncertainty`, and `fix_source` to every `NetworkNode` where `node.platform_id == platform_id` (setting `position_inherited_from_platform = true`), unless the node holds a fresher, higher-priority direct fix.
4. **Incident Link Recalculation & Geofence Check:** For every `TopologyLink` touching a moved node, NTPF recomputes 3D ECEF slant distance `d_3D` (`slant_distance_3d_m()`), RF path loss (`compute_rf_path_loss_db()`), estimated SS-RSRP (`estimate_rsrp_dbm()`), relative broker attenuation (`compute_broker_attenuation_db()`), and propagation latency (`d_3D / c` plus per-interface processing budget). Each `GeofenceZone` is re-evaluated using Haversine 2D distance (`haversine_2d_m() <= radius_m`), emitting `GEOFENCE_ENTER` / `GEOFENCE_EXIT` events on membership transitions.
5. **Bounded Position History:** NTPF appends a `PositionHistoryPoint` to the node's circular trail buffer (default `240` points per node).

### 6.3 TTL Staleness Reaping Lifecycle (`ONLINE -> DEGRADED -> STALE -> OFFLINE`)

A background lifecycle reaper executes every `reaper_interval_s` (default `5 s`) and inspects `age_s = now - node.last_seen` against each node's `ttl_seconds` (default `30 s`):

| Condition (`age_s` vs. `ttl_seconds`) | Target `NodeState` | Effect on Topology & Events |
| :--- | :--- | :--- |
| `age_s <= ttl_seconds` | `ONLINE` | Normal healthy participation in routing and path tracing |
| `ttl_seconds < age_s <= 2 * ttl_seconds` | `DEGRADED` | Emits `NODE_STATE_CHANGED`; incident RF links flagged `DEGRADED` |
| `2 * ttl_seconds < age_s <= 3 * ttl_seconds` | `STALE` | Emits `NODE_STATE_CHANGED`; alerts operators of telemetry loss |
| `age_s > 3 * ttl_seconds` | `OFFLINE` | Emits `NODE_STATE_CHANGED`; incident links transition to `DOWN` and are excluded from active path tracing |

Receiving a `POST /nntpf-registry/v1/nodes/{node_id}/heartbeat`, a node upsert, or a fresh position report resets `last_seen` and restores the node to `ONLINE` (unless an explicit degraded override is supplied).

### 6.4 LMF `Nlmf_Location` Interworking (`TS 29.572`)

NTPF ingests 3GPP TS 29.572 `LocationData` reports at `POST /nntpf-position/v1/lmf-reports`:
1. **Target Resolution:** Resolves the target `NetworkNode` by `node_id` or `supi` (auto-creating a UE record if `supi` is newly observed with a valid `serving_nr_cgi`).
2. **Mode-to-Provenance Mapping:** Maps `positioning_modes` to `PositionFixSource`:
   - `UL_TDOA`, `MULTI_RTT`, `UL_AOA`, `NRPPA` -> `LMF_NRPPA` (priority `75`)
   - `DL_TDOA`, `A_GNSS`, `NR_ECID`, `LPP` (default) -> `LMF_LPP` (priority `70`)
3. **GAD Normalization:** Translates `LmfGeographicArea` (`shape`, `lat`, `lon`, `altitude`, `uncertainty`, `uncertainty_altitude`, `confidence`) into `GeoPosition` + `PositionUncertainty` and applies the timestamp adjusted by `age_of_location_estimate` seconds through the multi-source fusion engine.
4. **Serving Cell Correlation:** If `serving_nr_cgi` is provided and matches a registered `CellInfo`, NTPF correlates the UE's `serving_cell_id` and updates/creates the corresponding `UU_ACCESS` link.

### 6.5 IAB / mIAB / NR-DC Route & End-to-End UE-to-UPF Path Tracing

NTPF exposes three topology graph traversal primitives under `Nntpf_TopologyQuery`:
- **Cell Subgraph (`/by-cell/{cell_id}`):** Returns the `CellInfo`, its hosting `DU` / `RU` / `CU_CP`, all attached `UE`/`IAB_MT`/`MIAB_MT` nodes, and all incident links.
- **IAB Route Subgraph (`/by-iab-route/{route_id}`):** Resolves the full hop chain (`hop_node_ids[]`, `hop_bap_addresses[]`), F1-terminating and Non-F1-terminating Donor CUs, and all underlying `UU_BH_MCG`, `UU_BH_SCG`, `COLOCATED_IPC`, `F1_C`, and `F1_U` links along the route.
- **End-to-End Path Tracing (`/path/{node_id}`):** Executes weighted Dijkstra shortest-path traversal over active (`state != DOWN`) `TopologyLink` edges from any starting node (typically an Access `UE`, `IAB_MT`, or `MIAB_MT`) toward a specified `target_node_id` or automatically to the nearest reachable `CORE_UPF` (user-plane) or `CORE_AMF` (control-plane). Returns ordered `PathHopDetail` entries, traversed `cell_ids[]` and `iab_route_ids[]`, cumulative 3D `total_distance_m`, and `estimated_latency_ms`.

### 6.6 Closed-Loop RF Propagation Coupling (`zmq-rf-broker`)

When triggered via `POST /nntpf-topology/v1/sync-rf-broker` (or continuously when `collectors.zmq_broker_sync_rf == true`), NTPF converts live 3D geospatial separation on RF links (`UU_ACCESS`, `UU_BH_MCG`, `UU_BH_SCG`) into real-time physical channel parameters for `zmq-rf-broker` (`10.53.1.15:5555`):

1. **3GPP TR 38.901 UMi-Street Canyon LOS Path Loss (Table 7.4.1-1)** at Band n78 carrier `f_c = 3.48942 GHz` (`dl_arfcn = 632628`):
   - `PL(d_3D) = 32.4 + 21 * log10(max(1.0, d_3D)) + 20 * log10(f_c_GHz)` (dB)
2. **Relative Broker Attenuation** anchored to `0 dB` at `d_ref = 50.0 m` (clamped `[0.0, 60.0] dB`):
   - `atten_db = clamp(PL(max(d_ref, d_3D)) - PL(d_ref), 0.0, 60.0)`
3. **Sample-Accurate Propagation Delay** at workspace `23.04 Msps` (`E = 1` 3/4 FFT):
   - `delay_samples = round((d_3D / 299792458.0) * 23.04e6)` (1 sample ~= `43.4 ns` ~= `13.01 m`)
4. **SS-RSRP Estimation** (51 PRBs / 20 MHz, 30 dBm TX, 12 dBi effective antenna gain):
   - `SS-RSRP_dBm = clamp(P_tx - 27.87 + 12.0 - PL(d_3D), -140.0, -44.0)`
5. **Broker Control Command:** NTPF dispatches line-delimited JSON over TCP port `5555`:
   - `{"cmd": "set_bidir", "a": "<du_broker_name>", "b": "<ue_or_mt_broker_name>", "atten_db": <val>, "delay_samples": <int>, "muted": <bool>}`

### 6.7 GNSS-Denied Resilience (Dead-Reckoning & RF Ranging Fallback)

In contested or indoor/tunnel environments where `RTK_GNSS`/`GNSS` becomes unavailable:
1. Once the last `GNSS`/`RTK_GNSS` fix ages past `position_stale_after_s`, the priority fusion gate unlocks lower-priority sources.
2. Nodes with an active `INS` continue at priority `90`; nodes without `INS` seamlessly accept `RF_RANGING` fixes (priority `60`, derived from NR Timing Advance / Multi-RTT against neighboring DUs/IAB nodes) or `DEAD_RECKONING` kinematic extrapolation (`extrapolate_position(pos, vel, dt_s)`, priority `50`).
3. During dead-reckoning, NTPF linearly inflates `PositionUncertainty.horizontal_m` and `vertical_m` proportional to elapsed un-aided time and exposes the degraded `fix_source` in `TopologySnapshot` and `POSITION_UPDATED` events so mobility policies can widen handover hysteresis margins.

---

## 7. Stage 3 `Nntpf` Service-Based Interfaces

The complete machine-readable Stage 3 contract is defined in [openapi/Nntpf_TopologyPosition.yaml](openapi/Nntpf_TopologyPosition.yaml) (OpenAPI 3.1.0). All REST payloads use `application/json` (UTF-8) with ISO-8601 UTC timestamps (`RFC 3339`) and `RFC 7807` / FastAPI structured error responses.

### 7.1 `Nntpf_NodeRegistry` (`/nntpf-registry/v1`)

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` / `POST` | `/nntpf-registry/v1/platforms` | List all physical platforms or create/upsert a `Platform` |
| `GET` / `PUT` / `DELETE` | `/nntpf-registry/v1/platforms/{platform_id}` | Retrieve, update, or remove a `Platform` |
| `GET` / `POST` | `/nntpf-registry/v1/nodes` | List nodes (filterable by `layer`, `node_type`, `state`, `platform_id`) or register/upsert a `NetworkNode` |
| `GET` / `PUT` / `DELETE` | `/nntpf-registry/v1/nodes/{node_id}` | Retrieve, update, or deregister a `NetworkNode` |
| `POST` | `/nntpf-registry/v1/nodes/{node_id}/heartbeat` | Refresh node TTL, update `last_seen`, optionally refresh `state` or `serving_cell_id` |
| `GET` / `POST` | `/nntpf-registry/v1/cells` | List NR cells or register/upsert a `CellInfo` |
| `GET` / `PUT` / `DELETE` | `/nntpf-registry/v1/cells/{cell_id}` | Retrieve, update, or remove a `CellInfo` |
| `GET` / `POST` | `/nntpf-registry/v1/links` | List links (filterable by `interface_type`, `plane`, `state`, `node_id`) or upsert a `TopologyLink` |
| `GET` / `PUT` / `DELETE` | `/nntpf-registry/v1/links/{link_id}` | Retrieve, update, or remove a `TopologyLink` |
| `GET` / `POST` | `/nntpf-registry/v1/iab-routes` | List BAP IAB/mIAB routes or register/upsert an `IabRoute` |
| `GET` / `PUT` / `DELETE` | `/nntpf-registry/v1/iab-routes/{route_id}` | Retrieve, update, or remove an `IabRoute` |

### 7.2 `Nntpf_PositionIngestion` (`/nntpf-position/v1`)

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `POST` | `/nntpf-position/v1/reports` | Ingest a single node or platform `PositionReport` with priority fusion and platform propagation |
| `POST` | `/nntpf-position/v1/reports/batch` | Ingest a batch of `PositionReport` payloads (`PositionBatchReport`) atomically |
| `POST` | `/nntpf-position/v1/lmf-reports` | Ingest a 3GPP TS 29.572 `LmfLocationReport` (`Nlmf_Location` interworking) |
| `GET` | `/nntpf-position/v1/nodes/{node_id}/history` | Retrieve bounded kinematic trajectory (`PositionHistoryPoint[]`, optional `limit`) |
| `GET` / `POST` | `/nntpf-position/v1/geofences` | List or create/upsert circular `GeofenceZone` definitions |
| `DELETE` | `/nntpf-position/v1/geofences/{zone_id}` | Remove a `GeofenceZone` |

### 7.3 `Nntpf_TopologyQuery` (`/nntpf-topology/v1`)

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/nntpf-topology/v1/snapshot` | Fetch full atomic `TopologySnapshot` with revision number and summary KPIs |
| `GET` | `/nntpf-topology/v1/by-cell/{cell_id}` | Query cell-centric subgraph (cell, DU/RU/CU-CP, attached UEs/MTs, incident links) |
| `GET` | `/nntpf-topology/v1/by-iab-route/{route_id}` | Query BAP IAB/mIAB route subgraph (route, hop nodes, F1/Non-F1 Donor CUs, backhaul links) |
| `GET` | `/nntpf-topology/v1/path/{node_id}` | Compute end-to-end shortest path (`PathTraceResult`) from `node_id` to `target_node_id` (or nearest `CORE_UPF`) |
| `GET` | `/nntpf-topology/v1/proximity` | Spatial radius query (`lat`, `lon`, `radius_m`, optional `layer`) returning distance-sorted nodes |
| `POST` | `/nntpf-topology/v1/sync-rf-broker` | Compute TR 38.901 attenuation + 23.04 Msps delay samples and push RF link updates to `zmq-rf-broker` |

### 7.4 `Nntpf_EventExposure` (`/nntpf-events/v1`)

| Method / Protocol | Path | Purpose |
| :--- | :--- | :--- |
| `GET` / `POST` | `/nntpf-events/v1/subscriptions` | List or create HTTP(S) webhook `EventSubscription` with event/node/layer filters |
| `DELETE` | `/nntpf-events/v1/subscriptions/{subscription_id}` | Delete an active webhook subscription |
| `GET` | `/nntpf-events/v1/history` | Retrieve recent `TopologyEvent` ring buffer (`limit`, `since_revision`, `event_type`) |
| `GET` (SSE) | `/nntpf-events/v1/sse` | Server-Sent Events (`text/event-stream`) real-time topology/position delta stream |
| `WebSocket` | `/nntpf-events/v1/stream` | Bidirectional full-duplex WebSocket pushing initial `SNAPSHOT` followed by live `TopologyEvent` frames (`ws://.../nntpf-events/v1/stream`) |

### 7.5 `Nntpf_Ops` (`/nntpf-ops/v1`) & Operational Probes

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/nntpf-ops/v1/status` | Runtime status (NF identity, NRF registration state, active scenario, simulator state, collector status, revision) |
| `GET` | `/nntpf-ops/v1/scenarios` | List built-in mobility & topology scenarios (e.g., `baseline-sa`, `iab-2hop-convoy`, `miab-interdonor-uav`, `nrdc-dual-parent`) |
| `POST` | `/nntpf-ops/v1/scenarios/{scenario_id}/load` | Reset topology store and load a deterministic multi-layer mobility scenario |
| `POST` | `/nntpf-ops/v1/simulation/control` | Start, pause, step, reset, or adjust playback `speed` (`0.25x..10x`) of the kinematic simulator |
| `POST` | `/nntpf-ops/v1/simulation/action` | Trigger interactive fault/mobility injections (e.g., `trigger_handover`, `cut_backhaul`, `restore_backhaul`, `toggle_gnss_denied`, `trigger_miab_migration`) |
| `GET` | `/healthz` | Liveness probe (`200 OK`) |
| `GET` | `/readyz` | Readiness probe (`200 OK` when store and API routers are initialized) |
| `GET` | `/metrics` | Prometheus text exposition metrics (`ntpf_nodes_total`, `ntpf_links_total`, `ntpf_position_reports_total`, `ntpf_ws_clients`, `ntpf_revision`) |

---

## 8. Security Architecture

NTPF aligns with 3GPP TS 33.501 (Security architecture and procedures for 5G System) and TS 29.500 (SBA transport security):

1. **Transport Security (mTLS):** Production 5GC deployments mandate TLS 1.3 with mutual X.509 certificate authentication (`mTLS`) between NTPF, NRF, LMF, NWDAF, NEF, and southbound collector gateways. Local container-to-container lab deployments on isolated Docker bridge networks (`ocudu_ran_net`) may operate over plaintext HTTP/2 for packet inspection and rapid debugging.
2. **Service Authorization (`Nnrf_AccessToken`, OAuth2 RFC 6749):** Every `Nntpf` API consumer obtains a signed JWT access token from NRF (`POST /oauth2/token`) scoped to the target service name. NTPF validates token signature, issuer, expiration (`exp`), audience (`aud`), and scopes:

| OAuth2 Scope | Authorized Services / Operations | Typical NF / Consumer Role |
| :--- | :--- | :--- |
| `nntpf-registry:read` | `GET /nntpf-registry/v1/*` | NWDAF, UI viewers, AMF/SMF |
| `nntpf-registry:write` | `POST/PUT/DELETE /nntpf-registry/v1/*` | RAN/Core collectors, SMO/O1 adapter, Orchestrator |
| `nntpf-position:ingest` | `POST /nntpf-position/v1/{reports,reports/batch,lmf-reports}` | Platform PNT agents, LMF, E2/O1 collectors |
| `nntpf-position:read` | `GET /nntpf-position/v1/*` | LMF, NWDAF, UI |
| `nntpf-topology:read` | `GET /nntpf-topology/v1/*` | AMF, NWDAF, NEF, UI, Path Orchestrator |
| `nntpf-topology:rf-sync` | `POST /nntpf-topology/v1/sync-rf-broker` | Closed-loop lab/digital-twin controller |
| `nntpf-events:subscribe` | `/nntpf-events/v1/{subscriptions,history,sse,stream}` | NWDAF, NEF, UI, Mission C2 |
| `nntpf-ops:admin` | `/nntpf-ops/v1/*` | Operations / test harness administrators |

3. **Data Sanitization & Privacy:** When exposing topology or UE locations to external Application Functions via `NEF`, NTPF supports SUPI pseudonymization/redaction and geofence-only boolean exposure so raw subscriber identities (`IMSI`/`SUPI`) never leak outside the 5GC trust domain.

---

## 9. High Availability, Scalability & Deployment Profiles

### 9.1 Workspace Docker Compose Profile (OCUDU + Duranta + Open5GS)

- **Topology:** Single `ntpf` container (`10.53.1.8:8085`) attached to `ocudu_ran_net` (`10.53.1.0/24`), with read-only mounts of `./configs` and `./logs` for live collector auto-discovery and a persistent volume for SQLite (`ntpf.db`).
- **UI Hosting:** NTPF serves the embedded single-page Command Center UI (`web/ntpf-ui`) directly on `:8085/` (no separate reverse proxy required), connecting over same-origin `/nntpf-*` REST and `/nntpf-events/v1/stream` WebSocket.
- **Standalone Local Mode:** `make ntpf-local` runs `uvicorn ntpf.app:app` directly on the host with SQLite under `logs/ntpf/ntpf.db` and NRF gracefully falling back to `STANDALONE` mode if Open5GS is not running.

### 9.2 Cloud-Native Kubernetes / Helm Profile

- **Active-Active Stateless API Replicas:** Horizontally scaled `Nntpf` pods behind an HTTP/2-capable ingress/service mesh (Envoy/Istio mTLS), backed by PostgreSQL + PostGIS (spatial indexing for >10,000 mobile nodes) and Redis Streams / NATS JetStream for cross-replica `TopologyEvent` fan-out.
- **Health & Observability:** Kubernetes liveness/readiness probes bind directly to `/healthz` and `/readyz`; Prometheus scrapes `/metrics`.

### 9.3 Tactical Edge / Disconnected Mobile Cell Profile

- **Autonomous Edge NTPF:** Deployed directly on a mobile shelter, vehicle, or vessel alongside local `open5gs`, `ocucp`, `ocuup`, and `odu` with SQLite WAL persistence, zero external internet dependency (offline vector/grid map rendering), and optional asynchronous federation to a higher-echelon regional NTPF whenever SATCOM or multi-hop IAB backhaul connectivity is available.
