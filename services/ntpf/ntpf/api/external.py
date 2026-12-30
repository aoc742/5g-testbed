"""3GPP TS 29.522 / TS 29.571 / TS 29.572 Northbound External Exposure API.

Provides external services (Application Functions / AFs, external UIs, OSS/BSS,
C2 systems) with standardized 3GPP camelCase REST interfaces at:
    /3gpp-topology-position/v1/{afId}/...

Follows the exact same conventions as 3GPP NEF (3gpp-monitoring-event), LMF
(Nlmf_Location), AMF (Namf_EventExposure), and NRF (Nnrf_NFManagement):
  - camelCase JSON schemas (TS 29.571 / TS 29.572 GAD shapes)
  - RFC 7807 ProblemDetails (application/problem+json) on errors
  - HTTP 201 Created + Location header + self URI on subscriptions
  - ETag / If-None-Match (304 Not Modified) conditional caching on snapshots
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ..models import (
    CellInfo,
    EventSubscriptionCreate,
    EventType,
    IabRoute,
    NetworkNode,
    NodeLayer,
    TopologyLink,
)
from ..store import TopologyPositionStore

router = APIRouter(
    prefix="/3gpp-topology-position/v1/{afId}",
    tags=["3gpp-topology-position (External AF / NEF API)"],
)

SUPPORTED_FEATURES = "000f"  # Bit 0: MobileRAN, Bit 1: IAB/mIAB, Bit 2: PathTrace, Bit 3: Geofence


def _store(request: Request) -> TopologyPositionStore:
    return request.app.state.store


# ------------------------------------------------------------------
# 3GPP TS 29.572 / TS 23.032 camelCase External Schemas
# ------------------------------------------------------------------
class PointAltitude(BaseModel):
    lat: float
    lon: float
    altitude: float = 0.0


class GeographicArea3gpp(BaseModel):
    """3GPP TS 29.572 / TS 23.032 GAD GeographicArea (camelCase)."""

    shape: str
    point: PointAltitude
    uncertainty: float | None = None
    uncertaintyAltitude: float | None = None
    confidence: int | None = None
    localEnu: dict[str, float] | None = None


class VelocityEstimate3gpp(BaseModel):
    """3GPP TS 29.572 HorizontalWithVerticalVelocity."""

    hSpeed: float = Field(..., description="Horizontal speed in m/s")
    bearing: float = Field(..., description="Bearing in degrees [0, 360)")
    vSpeed: float = Field(0.0, description="Vertical speed in m/s")
    vDirection: Literal["UPWARD", "DOWNWARD"] = "UPWARD"


class LocationData3gpp(BaseModel):
    """3GPP TS 29.572 LocationData extended for mobile RAN & Core nodes."""

    nodeId: str
    nodeType: str
    supi: str | None = None
    platformId: str | None = None
    locationEstimate: GeographicArea3gpp | None = None
    velocityEstimate: VelocityEstimate3gpp | None = None
    ageOfLocationEstimate: int = Field(0, description="Age in seconds")
    fixSource: str
    inheritedFromPlatform: bool = False
    servingNrCgi: str | None = None
    timestampOfLocationEstimate: datetime | None = None
    supportedFeatures: str = SUPPORTED_FEATURES


class ExternalSubscriptionRequest(BaseModel):
    """3GPP TS 29.522 MonitoringEventSubscription-style subscription request."""

    notificationDestination: str = Field(
        ..., description="HTTP(S) callback URI where NTPF will POST event notifications"
    )
    eventTypes: list[EventType] = Field(
        default_factory=lambda: [
            "NODE_UPSERT",
            "NODE_STATE_CHANGED",
            "LINK_STATE_CHANGED",
            "IAB_ROUTE_UPDATED",
            "HANDOVER_EVENT",
            "GEOFENCE_ENTER",
            "GEOFENCE_EXIT",
        ]
    )
    nodeIds: list[str] = Field(default_factory=list, description="Optional node ID filter")
    layers: list[NodeLayer] = Field(default_factory=list, description="Optional 5G layer filter")
    requestTestNotification: bool = False
    supportedFeatures: str = SUPPORTED_FEATURES
    description: str = ""


class ExternalSubscriptionResponse(BaseModel):
    self: str
    subscriptionId: str
    afId: str
    notificationDestination: str
    eventTypes: list[EventType]
    nodeIds: list[str]
    layers: list[NodeLayer]
    createdAt: datetime
    deliveredCount: int = 0
    supportedFeatures: str = SUPPORTED_FEATURES


# ------------------------------------------------------------------
# Converters: Internal Store Models -> 3GPP camelCase Representation
# ------------------------------------------------------------------
def _node_to_location_3gpp(node: NetworkNode, store: TopologyPositionStore) -> LocationData3gpp:
    geo: GeographicArea3gpp | None = None
    if node.position is not None:
        enu = None
        if node.position.enu_e_m is not None:
            enu = {
                "eastM": node.position.enu_e_m,
                "northM": node.position.enu_n_m or 0.0,
                "upM": node.position.enu_u_m or 0.0,
            }
        geo = GeographicArea3gpp(
            shape=node.uncertainty.gad_shape.value
            if node.uncertainty
            else "ELLIPSOID_POINT_ALTITUDE",
            point=PointAltitude(
                lat=node.position.lat,
                lon=node.position.lon,
                altitude=node.position.alt_m,
            ),
            uncertainty=node.uncertainty.horizontal_m if node.uncertainty else None,
            uncertaintyAltitude=node.uncertainty.vertical_m if node.uncertainty else None,
            confidence=node.uncertainty.confidence_pct if node.uncertainty else None,
            localEnu=enu,
        )

    vel: VelocityEstimate3gpp | None = None
    if node.velocity is not None:
        vel = VelocityEstimate3gpp(
            hSpeed=node.velocity.speed_mps,
            bearing=node.velocity.heading_deg,
            vSpeed=abs(node.velocity.vertical_speed_mps),
            vDirection="UPWARD" if node.velocity.vertical_speed_mps >= 0 else "DOWNWARD",
        )

    age_s = 0
    if node.position_timestamp is not None:
        age_s = max(0, int((datetime.now(timezone.utc) - node.position_timestamp).total_seconds()))

    nr_cgi = None
    if node.serving_cell_id and node.serving_cell_id in store.cells:
        nr_cgi = store.cells[node.serving_cell_id].nr_cgi

    return LocationData3gpp(
        nodeId=node.node_id,
        nodeType=node.node_type.value,
        supi=node.supi,
        platformId=node.platform_id,
        locationEstimate=geo,
        velocityEstimate=vel,
        ageOfLocationEstimate=age_s,
        fixSource=node.fix_source.value,
        inheritedFromPlatform=node.position_inherited_from_platform,
        servingNrCgi=nr_cgi,
        timestampOfLocationEstimate=node.position_timestamp,
    )


def _node_to_3gpp(node: NetworkNode, store: TopologyPositionStore) -> dict[str, Any]:
    loc = _node_to_location_3gpp(node, store)
    return {
        "nodeId": node.node_id,
        "name": node.name,
        "nodeType": node.node_type.value,
        "layer": node.layer.value if node.layer else None,
        "state": node.state.value,
        "platformId": node.platform_id,
        "plmnId": {"mcc": node.plmn[:3], "mnc": node.plmn[3:]},
        "tac": node.tac,
        "globalRanNodeId": {"gNbId": node.gnb_id, "gNbDuId": node.gnb_du_id}
        if node.gnb_id is not None
        else None,
        "bapAddress": f"0x{node.bap_address:03x}" if node.bap_address is not None else None,
        "supi": node.supi,
        "ipAddresses": node.ip_addresses,
        "servingCellId": node.serving_cell_id,
        "locationData": loc.model_dump(mode="json", exclude_none=True),
        "lastSeen": node.last_seen.isoformat(),
    }


def _cell_to_3gpp(cell: CellInfo) -> dict[str, Any]:
    return {
        "cellId": cell.cell_id,
        "nrCgi": cell.nr_cgi,
        "pci": cell.pci,
        "plmnId": {"mcc": cell.plmn[:3], "mnc": cell.plmn[3:]},
        "tac": cell.tac,
        "dlArfcn": cell.dl_arfcn,
        "band": cell.band,
        "bandwidthMhz": cell.bandwidth_mhz,
        "scsKhz": cell.scs_khz,
        "duNodeId": cell.du_node_id,
        "ruNodeId": cell.ru_node_id,
        "cuCpNodeId": cell.cu_cp_node_id,
        "iabSupport": cell.iab_support,
        "mobileIabSupport": cell.mobile_iab_support,
        "mobileIabCell": cell.mobile_iab_cell,
        "state": cell.state.value,
        "sectorGeometry": {
            "azimuthDeg": cell.sector.azimuth_deg,
            "beamwidthDeg": cell.sector.beamwidth_deg,
            "rangeM": cell.sector.range_m,
            "txPowerDbm": cell.sector.tx_power_dbm,
            "tiltDeg": cell.sector.tilt_deg,
            "omni": cell.sector.omni,
        },
        "attachedUeIds": cell.attached_ue_ids,
    }


def _link_to_3gpp(link: TopologyLink) -> dict[str, Any]:
    return {
        "linkId": link.link_id,
        "sourceNodeId": link.source_node_id,
        "targetNodeId": link.target_node_id,
        "interfaceType": link.interface_type.value,
        "plane": link.plane.value if link.plane else None,
        "state": link.state.value,
        "cellId": link.cell_id,
        "distanceM": link.distance_m,
        "latencyMs": link.latency_ms,
        "rsrpDbm": link.rsrp_dbm,
        "sinrDb": link.sinr_db,
        "attenDb": link.atten_db,
        "bapRlcChannelId": link.bap_rlc_channel_id,
        "metric": link.metric,
    }


def _route_to_3gpp(route: IabRoute) -> dict[str, Any]:
    return {
        "routeId": route.route_id,
        "bapRoutingId": route.bap_routing_id,
        "sourceBapAddress": f"0x{route.source_bap_address:03x}",
        "destBapAddress": f"0x{route.dest_bap_address:03x}",
        "pathId": route.path_id,
        "direction": route.direction,
        "pathRole": route.path_role,
        "state": route.state,
        "hopNodeIds": route.hop_node_ids,
        "hopBapAddresses": [f"0x{b:03x}" for b in route.hop_bap_addresses],
        "hopCount": route.hop_count,
        "f1TerminatingCuId": route.f1_terminating_cu_id,
        "nonF1TerminatingCuId": route.non_f1_terminating_cu_id,
        "dscpList": route.dscp_list,
        "tnlIpv4Addrs": route.tnl_ipv4_addrs,
    }


# ------------------------------------------------------------------
# External AF / NEF Endpoints (3GPP TS 29.522 Pattern)
# ------------------------------------------------------------------
@router.get("/topology")
def get_external_topology(
    afId: str,
    request: Request,
    response: Response,
    layer: str | None = None,
    nodeType: str | None = None,
    cellId: str | None = None,
    bapAddress: int | None = None,
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    if_none_match: str | None = Header(None, alias="If-None-Match"),
) -> Any:
    """Retrieve complete or filtered 5G network topology and positions in 3GPP camelCase format."""
    store = _store(request)
    etag = f'"rev-{store.revision}"'
    if if_none_match and if_none_match.strip() == etag:
        return Response(status_code=304, headers={"ETag": etag})

    parsed_bbox: tuple[float, float, float, float] | None = None
    if bbox:
        try:
            parts = [float(x.strip()) for x in bbox.split(",")]
            if len(parts) != 4:
                raise ValueError("bbox must contain 4 comma-separated floats")
            parsed_bbox = (parts[0], parts[1], parts[2], parts[3])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    snap = store.snapshot(
        layer=layer,
        node_type=nodeType,
        cell_id=cellId,
        bap_address=bapAddress,
        bbox=parsed_bbox,
    )
    response.headers["ETag"] = etag
    return {
        "afId": afId,
        "revision": snap.revision,
        "generatedAt": snap.generated_at.isoformat(),
        "nfInstanceId": snap.nf_instance_id,
        "plmnId": {"mcc": snap.plmn[:3], "mnc": snap.plmn[3:]},
        "scenario": snap.scenario,
        "supportedFeatures": SUPPORTED_FEATURES,
        "platforms": [
            {
                "platformId": p.platform_id,
                "name": p.name,
                "platformType": p.platform_type.value,
                "fixSource": p.fix_source.value,
                "position": {
                    "lat": p.position.lat,
                    "lon": p.position.lon,
                    "altitude": p.position.alt_m,
                }
                if p.position
                else None,
            }
            for p in snap.platforms
        ],
        "nodes": [_node_to_3gpp(n, store) for n in snap.nodes],
        "cells": [_cell_to_3gpp(c) for c in snap.cells],
        "links": [_link_to_3gpp(l) for l in snap.links],
        "iabRoutes": [_route_to_3gpp(r) for r in snap.iab_routes],
        "geofences": [
            {
                "zoneId": g.zone_id,
                "name": g.name,
                "zoneType": g.zone_type,
                "center": {"lat": g.center_lat, "lon": g.center_lon},
                "radiusM": g.radius_m,
                "activeNodeIds": g.active_node_ids,
            }
            for g in snap.geofences
        ],
        "summary": snap.summary,
    }


@router.get("/nodes")
def list_external_nodes(
    afId: str,
    request: Request,
    layer: str | None = None,
    nodeType: str | None = None,
) -> dict[str, Any]:
    store = _store(request)
    snap = store.snapshot(layer=layer, node_type=nodeType)
    return {
        "afId": afId,
        "revision": snap.revision,
        "count": len(snap.nodes),
        "nodes": [_node_to_3gpp(n, store) for n in snap.nodes],
    }


@router.get("/nodes/{nodeId}")
def get_external_node(afId: str, nodeId: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    node = store.nodes.get(nodeId)
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node '{nodeId}' not found")
    return _node_to_3gpp(node, store)


@router.get("/nodes/{nodeId}/location", response_model=LocationData3gpp)
def get_external_node_location(
    afId: str, nodeId: str, request: Request
) -> LocationData3gpp:
    """Retrieve a node's 3GPP TS 29.572 LocationData estimate (works for Core, CU, DU, RU, UE)."""
    store = _store(request)
    node = store.nodes.get(nodeId)
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node '{nodeId}' not found")
    return _node_to_location_3gpp(node, store)


@router.get("/cells")
def list_external_cells(afId: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    cells = [_cell_to_3gpp(c) for c in store.cells.values()]
    return {"afId": afId, "revision": store.revision, "count": len(cells), "cells": cells}


@router.get("/cells/{cellId}")
def get_external_cell(afId: str, cellId: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    res = store.query_by_cell(cellId)
    if res is None:
        raise HTTPException(status_code=404, detail=f"Cell '{cellId}' not found")
    return {
        "cell": _cell_to_3gpp(res["cell"]),
        "duNode": _node_to_3gpp(res["du_node"], store) if res["du_node"] else None,
        "ruNode": _node_to_3gpp(res["ru_node"], store) if res["ru_node"] else None,
        "cuCpNode": _node_to_3gpp(res["cu_cp_node"], store) if res["cu_cp_node"] else None,
        "attachedUes": [_node_to_3gpp(u, store) for u in res["attached_ues"]],
        "links": [_link_to_3gpp(l) for l in res["links"]],
    }


@router.get("/iab-routes")
def list_external_iab_routes(afId: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    routes = [_route_to_3gpp(r) for r in store.iab_routes.values()]
    return {"afId": afId, "revision": store.revision, "count": len(routes), "iabRoutes": routes}


@router.get("/iab-routes/{routeId}")
def get_external_iab_route(afId: str, routeId: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    res = store.query_by_iab_route(routeId)
    if res is None:
        raise HTTPException(status_code=404, detail=f"IAB route '{routeId}' not found")
    return {
        "route": _route_to_3gpp(res["route"]),
        "nodes": [_node_to_3gpp(n, store) for n in res["nodes"]],
        "links": [_link_to_3gpp(l) for l in res["links"]],
        "totalDistanceM": res["total_distance_m"],
    }


@router.get("/paths/{nodeId}")
def trace_external_path(afId: str, nodeId: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    if nodeId not in store.nodes:
        raise HTTPException(status_code=404, detail=f"Node '{nodeId}' not found")
    tr = store.trace_path_to_core(nodeId)
    return {
        "afId": afId,
        "startNodeId": tr.start_node_id,
        "targetNodeId": tr.target_node_id,
        "reachable": tr.reachable,
        "hopCount": tr.hop_count,
        "nodeIds": tr.node_ids,
        "linkIds": tr.link_ids,
        "cellIds": tr.cell_ids,
        "iabRouteIds": tr.iab_route_ids,
        "totalDistanceM": tr.total_distance_m,
        "estimatedLatencyMs": tr.estimated_latency_ms,
        "hops": [
            {
                "fromNodeId": h.from_node_id,
                "toNodeId": h.to_node_id,
                "linkId": h.link_id,
                "interfaceType": h.interface_type.value,
                "distanceM": h.distance_m,
                "latencyMs": h.latency_ms,
            }
            for h in tr.hops
        ],
    }


@router.get("/subscriptions", response_model=list[ExternalSubscriptionResponse])
def list_external_subscriptions(
    afId: str, request: Request
) -> list[ExternalSubscriptionResponse]:
    store = _store(request)
    base = str(request.base_url).rstrip("/")
    return [
        ExternalSubscriptionResponse(
            self=f"{base}/3gpp-topology-position/v1/{afId}/subscriptions/{sub.subscription_id}",
            subscriptionId=sub.subscription_id,
            afId=afId,
            notificationDestination=sub.callback_uri,
            eventTypes=sub.event_types,
            nodeIds=sub.node_filter,
            layers=sub.layer_filter,
            createdAt=sub.created_at,
            deliveredCount=sub.delivered_count,
        )
        for sub in store.subscriptions.values()
    ]


@router.post(
    "/subscriptions",
    response_model=ExternalSubscriptionResponse,
    status_code=201,
)
def create_external_subscription(
    afId: str,
    body: ExternalSubscriptionRequest,
    request: Request,
    response: Response,
) -> ExternalSubscriptionResponse:
    """Create a 3GPP TS 29.522-style event subscription (returns 201 Created + Location header)."""
    store = _store(request)
    sub = store.create_subscription(
        EventSubscriptionCreate(
            callback_uri=body.notificationDestination,
            event_types=body.eventTypes,
            node_filter=body.nodeIds,
            layer_filter=body.layers,
            description=body.description or f"AF {afId} subscription",
        )
    )
    base = str(request.base_url).rstrip("/")
    self_uri = f"{base}/3gpp-topology-position/v1/{afId}/subscriptions/{sub.subscription_id}"
    response.headers["Location"] = self_uri
    return ExternalSubscriptionResponse(
        self=self_uri,
        subscriptionId=sub.subscription_id,
        afId=afId,
        notificationDestination=sub.callback_uri,
        eventTypes=sub.event_types,
        nodeIds=sub.node_filter,
        layers=sub.layer_filter,
        createdAt=sub.created_at,
        deliveredCount=sub.delivered_count,
    )


@router.delete("/subscriptions/{subscriptionId}", status_code=204)
def delete_external_subscription(
    afId: str, subscriptionId: str, request: Request
) -> Response:
    if not _store(request).delete_subscription(subscriptionId):
        raise HTTPException(
            status_code=404, detail=f"Subscription '{subscriptionId}' not found"
        )
    return Response(status_code=204)
