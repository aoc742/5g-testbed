# NTPF API Communication & Integration Guide

**Network Function:** Network Topology & Position Function (**NTPF**)
**API Versions:** `v1` (OpenAPI 3.1.0)
**3GPP Alignment:** TS 29.500 (SBA Technical Realization), TS 29.501 (SBA Principles & Guidelines), TS 29.510 (`Nnrf`), TS 29.522 (NEF Northbound Exposure), TS 29.571 (Common Data Types & `ProblemDetails`), TS 29.572 (`Nlmf_Location` GAD Shapes)

---

## 1. Overview: Two Standardized Access Planes

NTPF follows the exact same RESTful **HTTP/2 + JSON + OpenAPI 3.1** conventions as every other 3GPP 5G Core Network Function (`NRF`, `AMF`, `SMF`, `UDM`, `LMF`, `NWDAF`, `NEF`):

| Access Plane | Base Path Pattern | Target Consumers | Format & Standards Alignment |
| :--- | :--- | :--- | :--- |
| **External Service Exposure (Northbound / NEF Pattern)** | `/3gpp-topology-position/v1/{afId}/...` | **External services**, third-party UIs, C2 / fleet platforms, OSS/BSS, Application Functions (AFs) | Strict **3GPP `camelCase`** JSON (`TS 29.522` + `TS 29.571` + `TS 29.572` `LocationData` GAD shapes), `ETag`/`304`, `201 Created` + `Location` header, `ProblemDetails` |
| **Internal 5GC Service-Based Interface (`Nntpf`)** | `/nntpf-{service}/v1/...` | Core NFs (`AMF`, `SMF`, `LMF`, `NWDAF`, `NEF`), RAN/IAB/GNSS collectors, internal NOC UI | 3GPP SBA service URI layout (`nntpf-registry`, `nntpf-position`, `nntpf-topology`, `nntpf-events`, `nntpf-ops`), WebSocket & SSE real-time push, `ProblemDetails` |

### Interactive & Machine-Readable API Documentation

When NTPF is running (`make ntpf-up` or `make ntpf-local`), live interactive documentation is automatically served on the same port:

| Documentation Resource | Local Host URL | Docker 5GC SBI Network URL |
| :--- | :--- | :--- |
| **Swagger UI (Interactive Try-It-Out)** | `http://localhost:8085/docs` | `http://10.53.1.8:8085/docs` |
| **ReDoc (Reference Manual)** | `http://localhost:8085/redoc` | `http://10.53.1.8:8085/redoc` |
| **Live OpenAPI 3.1 JSON Schema** | `http://localhost:8085/openapi.json` | `http://10.53.1.8:8085/openapi.json` |
| **Formal Stage-3 OpenAPI 3.1 YAML** | [`docs/ntpf/openapi/Nntpf_TopologyPosition.yaml`](openapi/Nntpf_TopologyPosition.yaml) | — |
| **Visualization UI** | `http://localhost:8085/` | `http://10.53.1.8:8085/` |

---

## 2. Common 3GPP Protocol Conventions (Same as AMF / SMF / NRF / LMF)

### 2.1 Discovery via NRF (`Nnrf_NFDiscovery` — TS 29.510)
Internal 5GC NFs and gateways discover NTPF dynamically from the 5GC NRF rather than hardcoding IPs:

```bash
curl -s "http://10.53.1.2:7777/nnrf-disc/v1/nf-instances?target-nf-type=CUSTOM_NTPF&service-names=nntpf-topology"
```

When running directly in the workspace Docker Compose stack (`ocudu_ran_net`), NTPF listens at:
- **Container SBI IP:** `http://10.53.1.8:8085`
- **Host-mapped URL:** `http://localhost:8085`

### 2.2 Standard 3GPP HTTP Headers

| Header | Direction | Purpose |
| :--- | :--- | :--- |
| `Content-Type: application/json` | Request / Response | Standard UTF-8 JSON payload |
| `Content-Type: application/problem+json` | Error Response | RFC 7807 / 3GPP TS 29.571 `ProblemDetails` |
| `3gpp-Sbi-Sender-Timestamp` | Response | RFC 7231 UTC timestamp of response generation (TS 29.500 §5.2.3.2.4) |
| `ETag` / `If-None-Match` | Response / Request | Revision-based conditional GET (`"rev-42"` → `304 Not Modified`) |
| `Location` | Response (`201 Created`) | Canonical URI of newly created subscription resource |
| `X-NTPF-Revision` | Response | Monotonic topology graph revision number |
| `Authorization: Bearer <jwt>` | Request (Production) | OAuth2 `Nnrf_AccessToken` (TS 29.510 §5.4.2) when mTLS/OAuth2 is enforced |

### 2.3 Standard 3GPP Error Format (`ProblemDetails` — TS 29.571 §5.2.7)
All `4xx` and `5xx` responses across **every** endpoint return `Content-Type: application/problem+json` in the exact 3GPP `ProblemDetails` format:

```json
{
  "type": "urn:3gpp:ntpf:problem:context-not-found",
  "title": "Resource Not Found",
  "status": 404,
  "detail": "Node 'ue-unknown' not found",
  "instance": "/3gpp-topology-position/v1/fleet-dashboard/nodes/ue-unknown",
  "cause": "CONTEXT_NOT_FOUND"
}
```

Validation errors (`422 Unprocessable Entity`) populate `invalidParams`:

```json
{
  "type": "urn:3gpp:ntpf:problem:mandatory-ie-incorrect",
  "title": "Validation Error",
  "status": 422,
  "detail": "One or more request parameters failed schema validation.",
  "instance": "/3gpp-topology-position/v1/fleet-dashboard/subscriptions",
  "cause": "MANDATORY_IE_INCORRECT",
  "invalidParams": [
    {
      "param": "/body/notificationDestination",
      "reason": "Field required"
    }
  ]
}
```

---

## 3. External Service API (`/3gpp-topology-position/v1/{afId}/...`)

External services identify themselves with `{afId}` (Application Function identifier, e.g. `noc-ui`, `fleet-c2`, `digital-twin`), matching 3GPP TS 29.522 (`3gpp-monitoring-event/v1/{scsAsId}/...`).

### Endpoint Summary

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/3gpp-topology-position/v1/{afId}/topology` | Full or filtered network topology + positions (`layer`, `nodeType`, `cellId`, `bapAddress`, `bbox`). Supports `ETag` / `If-None-Match` (`304`). |
| `GET` | `/3gpp-topology-position/v1/{afId}/nodes` | List all nodes (`CORE`, `CU`, `DU`, `RU`, `UE`) with 3GPP `locationData`. Filter by `layer` or `nodeType`. |
| `GET` | `/3gpp-topology-position/v1/{afId}/nodes/{nodeId}` | Retrieve one node's 3GPP identifiers, IP/TNL addresses, serving cell, and kinematics. |
| `GET` | `/3gpp-topology-position/v1/{afId}/nodes/{nodeId}/location` | Retrieve a **TS 29.572 `LocationData`** estimate for any Core NF, CU, DU, RU, or UE. |
| `GET` | `/3gpp-topology-position/v1/{afId}/cells` | List all NR cells (`nrCgi`, `pci`, `dlArfcn`, `band`, RF `sectorGeometry`, IAB/mIAB flags, attached UEs). |
| `GET` | `/3gpp-topology-position/v1/{afId}/cells/{cellId}` | Retrieve cell subgraph (DU, RU, CU-CP, attached UEs/IAB-MTs, RF/FH/F1 links). |
| `GET` | `/3gpp-topology-position/v1/{afId}/iab-routes` | List all active/standby multi-hop BAP/IAB routes (`bapRoutingId`, `hopBapAddresses`, MCG/SCG, F1-anchor CU). |
| `GET` | `/3gpp-topology-position/v1/{afId}/iab-routes/{routeId}` | Retrieve one IAB/BAP route with its ordered hop nodes, wireless BH links, and total 3D distance. |
| `GET` | `/3gpp-topology-position/v1/{afId}/paths/{nodeId}` | Trace the active end-to-end forwarding path from any UE/IAB-MT/DU/RU up to UPF (or AMF). |
| `GET` | `/3gpp-topology-position/v1/{afId}/subscriptions` | List active webhook subscriptions for `{afId}`. |
| `POST` | `/3gpp-topology-position/v1/{afId}/subscriptions` | Create a webhook subscription (returns `201 Created` + `Location` header + `self` URI). |
| `DELETE` | `/3gpp-topology-position/v1/{afId}/subscriptions/{subscriptionId}` | Delete a webhook subscription (`204 No Content`). |

### Worked Examples (`curl`)

#### A. Fetch Full Topology (with `ETag` Conditional Polling)
```bash
# Initial fetch (inspect ETag response header, e.g. ETag: "rev-26")
curl -i -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/topology"

# Filter to DU/IAB layer only
curl -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/topology?layer=DU" | jq .

# Filter by geographic bounding box (minLon,minLat,maxLon,maxLat)
curl -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/topology?bbox=-77.05,38.89,-77.01,38.91" | jq .

# Efficient polling: returns 304 Not Modified if topology revision has not changed
curl -i -s -H 'If-None-Match: "rev-26"' \
  "http://localhost:8085/3gpp-topology-position/v1/my-external-app/topology"
```

#### B. Query Any Node's Position in 3GPP TS 29.572 `LocationData` Format
Works identically for UEs, airborne UAV IAB-DUs, mobile CUs, RUs, or Core NFs:

```bash
curl -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/nodes/iab-du-2/location" | jq .
```

Example response:
```json
{
  "nodeId": "iab-du-2",
  "nodeType": "IAB_DU",
  "platformId": "plat-iab2-uav",
  "locationEstimate": {
    "shape": "ELLIPSOID_POINT_ALTITUDE_UNCERTAINTY_ELLIPSOID",
    "point": {
      "lat": 38.9023,
      "lon": -77.0255,
      "altitude": 135.0
    },
    "uncertainty": 2.5,
    "uncertaintyAltitude": 4.0,
    "confidence": 95,
    "localEnu": {
      "eastM": 953.4,
      "northM": 510.6,
      "upM": 119.9
    }
  },
  "velocityEstimate": {
    "hSpeed": 15.0,
    "bearing": 110.0,
    "vSpeed": 0.0,
    "vDirection": "UPWARD"
  },
  "ageOfLocationEstimate": 1,
  "fixSource": "INS",
  "inheritedFromPlatform": true,
  "timestampOfLocationEstimate": "2026-12-29T12:15:00Z",
  "supportedFeatures": "000f"
}
```

#### C. Query by Cell, IAB Route, or End-to-End UE → UPF Path
```bash
# By NR Cell
curl -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/cells/00101-0x66c003" | jq .

# By Multi-Hop BAP/IAB Route
curl -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/iab-routes/bap:0x001->0x003:p0" | jq .

# End-to-end UE -> RU -> IAB-DU -> IAB-MT -> ... -> Donor-DU -> CU-UP -> UPF path trace
curl -s "http://localhost:8085/3gpp-topology-position/v1/my-external-app/paths/ue-field-01" | jq .
```

#### D. Subscribe to Push Notifications (Webhooks — TS 29.522 Pattern)
```bash
curl -i -s -X POST "http://localhost:8085/3gpp-topology-position/v1/my-external-app/subscriptions" \
  -H "Content-Type: application/json" \
  -d '{
    "notificationDestination": "https://external-service.example/webhooks/ntpf",
    "eventTypes": [
      "HANDOVER_EVENT",
      "IAB_ROUTE_UPDATED",
      "LINK_STATE_CHANGED",
      "GEOFENCE_ENTER",
      "GEOFENCE_EXIT"
    ],
    "layers": ["DU", "UE"],
    "description": "Fleet mobility and backhaul failover monitor"
  }'
```

Response (`201 Created` with `Location` header):
```http
HTTP/1.1 201 Created
Location: http://localhost:8085/3gpp-topology-position/v1/my-external-app/subscriptions/sub-a1b2c3d4
Content-Type: application/json
```
```json
{
  "self": "http://localhost:8085/3gpp-topology-position/v1/my-external-app/subscriptions/sub-a1b2c3d4",
  "subscriptionId": "sub-a1b2c3d4",
  "afId": "my-external-app",
  "notificationDestination": "https://external-service.example/webhooks/ntpf",
  "eventTypes": ["HANDOVER_EVENT", "IAB_ROUTE_UPDATED", "LINK_STATE_CHANGED", "GEOFENCE_ENTER", "GEOFENCE_EXIT"],
  "nodeIds": [],
  "layers": ["DU", "UE"],
  "createdAt": "2026-12-29T12:15:00Z",
  "deliveredCount": 0,
  "supportedFeatures": "000f"
}
```

---

## 4. Internal 5GC Service-Based Interfaces (`Nntpf`)

Internal 5GC NFs, RAN telemetry agents, GNSS/INS platform daemons, and LMF interworking adapters use the five `Nntpf` SBA services:

### 4.1 `Nntpf_NodeRegistry` (`/nntpf-registry/v1`)
Register, update, heartbeat, and remove mobile network components:
- `GET/PUT/DELETE /nntpf-registry/v1/platforms/{platform_id}`
- `GET/PUT/DELETE /nntpf-registry/v1/nodes/{node_id}` and `POST /nntpf-registry/v1/nodes/{node_id}/heartbeat`
- `GET/PUT/DELETE /nntpf-registry/v1/cells/{cell_id}`
- `GET/PUT/DELETE /nntpf-registry/v1/links/{link_id}`
- `GET/PUT/DELETE /nntpf-registry/v1/iab-routes/{route_id}`

### 4.2 `Nntpf_PositionIngestion` (`/nntpf-position/v1`)
Ingest kinematics from mobile platforms, RAN nodes, or 3GPP LMF:

```bash
# 1. Platform GNSS/INS update (automatically propagates to co-located IAB-MT + IAB-DU + RU!)
curl -s -X POST "http://localhost:8085/nntpf-position/v1/reports" \
  -H "Content-Type: application/json" \
  -d '{
    "entity_type": "platform",
    "entity_id": "plat-iab2-uav",
    "position": { "lat": 38.9035, "lon": -77.0241, "alt_m": 140.0 },
    "velocity": { "speed_mps": 16.2, "heading_deg": 95.0, "vertical_speed_mps": 0.5 },
    "fix_source": "RTK_GNSS"
  }'

# 2. 3GPP TS 29.572 LMF Nlmf_Location ingestion (UE positioning via DL-TDOA / Multi-RTT / NR-ECID)
curl -s -X POST "http://localhost:8085/nntpf-position/v1/lmf-reports" \
  -H "Content-Type: application/json" \
  -d '{
    "supi": "imsi-001010123456782",
    "location_estimate": {
      "shape": "POINT_UNCERTAINTY_CIRCLE",
      "lat": 38.9031,
      "lon": -77.0225,
      "altitude": 16.5,
      "uncertainty": 4.2,
      "confidence": 95
    },
    "positioning_modes": ["DL_TDOA", "MULTI_RTT"]
  }'

# 3. Query historical trajectory breadcrumbs
curl -s "http://localhost:8085/nntpf-position/v1/nodes/iab-du-2/history?limit=50"
```

### 4.3 `Nntpf_TopologyQuery` (`/nntpf-topology/v1`)
- `GET /nntpf-topology/v1/snapshot` (supports `layer`, `node_type`, `plmn`, `tac`, `cell_id`, `cu_id`, `du_id`, `bap_address`, `bbox`)
- `GET /nntpf-topology/v1/by-cell/{cell_id}`
- `GET /nntpf-topology/v1/by-iab-route/{route_id}`
- `GET /nntpf-topology/v1/path/{node_id}`
- `GET /nntpf-topology/v1/proximity?lat=38.8977&lon=-77.0365&radius_m=1000`
- `POST /nntpf-topology/v1/sync-rf-broker?dry_run=true` (computes 3GPP TR 38.901 path loss & 23.04 Msps delay samples for `zmq-rf-broker`)

### 4.4 `Nntpf_EventExposure` Real-Time Streams (`/nntpf-events/v1`)

#### WebSocket Stream (`ws://localhost:8085/nntpf-events/v1/stream`)
On connect, NTPF immediately pushes a `SNAPSHOT` event containing the full graph, followed by real-time incremental `TopologyEvent` frames (`POSITION_UPDATED`, `NODE_UPSERT`, `LINK_STATE_CHANGED`, `IAB_ROUTE_UPDATED`, `HANDOVER_EVENT`, `GEOFENCE_ENTER`, `GEOFENCE_EXIT`).

```javascript
const ws = new WebSocket("ws://localhost:8085/nntpf-events/v1/stream");
ws.onmessage = (evt) => {
  const event = JSON.parse(evt.data);
  if (event.event_type === "SNAPSHOT") {
    console.log("Initial topology rev:", event.revision, "nodes:", event.payload.nodes.length);
  } else {
    console.log(`[rev ${event.revision}] ${event.event_type}: ${event.summary}`);
  }
};
```

#### Server-Sent Events Stream (`GET /nntpf-events/v1/sse`)
For lightweight HTTP/1.1 or CLI consumers:
```bash
curl -N "http://localhost:8085/nntpf-events/v1/sse"
```

---

## 5. Complete Client Examples

### Python (`httpx` — External AF Client)
```python
import httpx

BASE = "http://localhost:8085/3gpp-topology-position/v1/fleet-c2"

with httpx.Client(http2=True, timeout=5.0) as client:
    # 1. Fetch full mobile 5G topology in 3GPP camelCase format
    resp = client.get(f"{BASE}/topology")
    resp.raise_for_status()
    etag = resp.headers["ETag"]
    topo = resp.json()
    print(f"Revision {topo['revision']}: {len(topo['nodes'])} nodes, {len(topo['iabRoutes'])} IAB routes")

    # 2. Query a mobile UAV IAB-DU's TS 29.572 LocationData
    loc = client.get(f"{BASE}/nodes/iab-du-2/location").json()
    pt = loc["locationEstimate"]["point"]
    print(f"UAV IAB-DU-2: ({pt['lat']}, {pt['lon']}, {pt['altitude']} m) via {loc['fixSource']}")

    # 3. Trace end-to-end UE -> UPF forwarding path across wireless IAB hops
    path = client.get(f"{BASE}/paths/ue-field-01").json()
    print(f"UE path ({path['hopCount']} hops, {path['totalDistanceM']} m): {' -> '.join(path['nodeIds'])}")

    # 4. Conditional poll using ETag
    poll = client.get(f"{BASE}/topology", headers={"If-None-Match": etag})
    print("Conditional poll status:", poll.status_code)  # 304 if unchanged
```

### Health, Readiness & Prometheus Telemetry
```bash
curl -s http://localhost:8085/healthz   # Liveness probe
curl -s http://localhost:8085/readyz    # Readiness probe
curl -s http://localhost:8085/metrics   # Prometheus metrics exposition
```
