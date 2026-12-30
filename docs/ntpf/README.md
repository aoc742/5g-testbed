# NTPF — 5G Core Network Topology & Position Function

This directory contains the formal 3GPP-style Technical Specification, OpenAPI 3.1.0 Stage 3 Service-Based Interface (`Nntpf`) contract, and requirements traceability registry for the **Network Topology & Position Function (NTPF)** in the OCUDU + Duranta + Open5GS 5G SA / Rel-18 Mobile IAB (`mIAB`) workspace.

## Why NTPF?

Standardized 3GPP LMF (`TS 23.273` / `TS 29.572`) tracks only Access UEs against fixed, statically surveyed cell towers. When **the entire 5G network is mobile and modular** — vehicle-mounted 5GC/CU shelters, UAV/convoy Rel-18 `mIAB-DU`/`mIAB-MT` relays, NR-DC dual-parent backhaul, and disaggregated `O-RU`s — LMF cannot represent infrastructure kinematics, physical hosting platforms, multi-hop BAP routing, or closed-loop RF channel dynamics.

**NTPF** sits directly on the 5GC Service-Based Architecture (`Nntpf`) alongside `NRF`, `AMF`, `SMF`, `UPF`, `LMF`, `NWDAF`, and `NEF`, maintaining a unified 3D geospatial + multi-layer topological digital twin across **17 node types (5 layers: `CORE`, `CU`, `DU`, `RU`, `UE`)**, **14 interface types**, **10-tier PNT source fusion**, **TS 29.572 LMF interworking**, **Rel-18 mIAB route tracking**, and **TR 38.901 closed-loop `zmq-rf-broker` synchronization**.

## Key Documents

| Document | Purpose |
| :--- | :--- |
| **[NTPF_Overview_and_Deployment_Deck.pptx](NTPF_Overview_and_Deployment_Deck.pptx)** | 12-slide widescreen executive & engineering PowerPoint deck covering NTPF architecture, data model, live UI screenshots (`images/`), 3GPP External/SBA APIs, setup guide, verification scorecard, and roadmap (regenerable via `generate_deck.py`) |
| **[API_GUIDE.md](API_GUIDE.md)** | Developer & External Service Integration Guide covering `/3gpp-topology-position/v1/{afId}/...` (TS 29.522/29.572 `camelCase` + `ProblemDetails` + `ETag`), internal `Nntpf` SBA APIs, NRF discovery, WebSocket/SSE streams, and worked `curl`/Python/JS examples |
| **[TS_NTPF_Architecture_and_SBI.md](TS_NTPF_Architecture_and_SBI.md)** | Formal Stage 1 / Stage 2 / Stage 3 Technical Specification (proposed 3GPP TS 23.5xx / TS 29.5xx), Mermaid SBA & sequence diagrams, information model, procedures, security, and deployment profiles |
| **[openapi/Nntpf_TopologyPosition.yaml](openapi/Nntpf_TopologyPosition.yaml)** | Machine-validated OpenAPI 3.1.0 Stage 3 contract covering `/nntpf-registry/v1`, `/nntpf-position/v1`, `/nntpf-topology/v1`, `/nntpf-events/v1` (incl. SSE & WebSocket `/stream`), `/nntpf-ops/v1`, `/healthz`, `/readyz`, and `/metrics` |
| **[requirements.yaml](requirements.yaml)** | Machine-readable traceability registry (`REQ-NTPF-ARCH-001` through `REQ-NTPF-UI-002`) mapping specification clauses to `services/ntpf/`, `web/ntpf-ui/`, and pytest test suites |

## Architecture at a Glance

- **5GC Network Function:** `open5gs-ntpf0` (`ntpf-00101-01`), PLMN `00101`, IP `10.53.1.8:8085` on `ocudu_ran_net` (`10.53.1.0/24`).
- **NRF Registration:** Registers via `Nnrf_NFManagement` (`TS 29.510`) at `http://10.53.1.2:7777` with automatic `LMF`-compat and `STANDALONE` fallback.
- **Stage 3 SBI Services:**
  - `Nntpf_NodeRegistry` (`/nntpf-registry/v1`) — Platforms, Nodes, Heartbeats, Cells, Links, BAP IAB Routes
  - `Nntpf_PositionIngestion` (`/nntpf-position/v1`) — Single/Batch Position Reports, TS 29.572 LMF Reports, Trajectory History, Geofences
  - `Nntpf_TopologyQuery` (`/nntpf-topology/v1`) — Revisioned Snapshots, Cell & IAB Route Subgraphs, End-to-End UE-to-UPF Path Tracing, Spatial Proximity, `zmq-rf-broker` RF Sync
  - `Nntpf_EventExposure` (`/nntpf-events/v1`) — Webhook Subscriptions, Event Ring-Buffer History, SSE (`/sse`), WebSocket (`/stream`)
  - `Nntpf_Ops` (`/nntpf-ops/v1`) — Runtime Status, Built-in Mobility Scenarios, Kinematic Simulator Control & Fault/Handover Injection
- **Embedded Command Center UI:** Served directly at `http://127.0.0.1:8085/` (or `http://10.53.1.8:8085/`) from `web/ntpf-ui/` with live Geospatial Map Canvas, 5-layer Logical Graph Canvas, UE-to-UPF Path Tracer, and Ops Console.

## Quickstart

Run from the workspace root:

```bash
# 1. Start NTPF containerized alongside Open5GS / OCUDU / Duranta / ZMQ RF Broker
make ntpf-up

# 2. Or run NTPF locally in standalone development mode (http://127.0.0.1:8085)
make ntpf-local

# 3. Execute the NTPF unit & Stage 3 SBI API pytest suite
make ntpf-test
```

### Quick Verification Probes

```bash
# Liveness & runtime status
curl -s http://127.0.0.1:8085/healthz
curl -s http://127.0.0.1:8085/nntpf-ops/v1/status

# Fetch full revisioned topology snapshot
curl -s http://127.0.0.1:8085/nntpf-topology/v1/snapshot

# Interactive Swagger / OpenAPI docs (FastAPI)
# Open http://127.0.0.1:8085/docs or http://127.0.0.1:8085/
```
