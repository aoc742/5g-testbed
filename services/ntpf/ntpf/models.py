"""Formal Pydantic v2 data models for NTPF (Nntpf Stage 3 SBA Contract)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PlatformType(str, Enum):
    FIXED_SITE = "FIXED_SITE"
    GROUND_VEHICLE = "GROUND_VEHICLE"
    AIRBORNE_UAV = "AIRBORNE_UAV"
    MARITIME_VESSEL = "MARITIME_VESSEL"
    PORTABLE_KIT = "PORTABLE_KIT"
    HANDHELD = "HANDHELD"
    SATELLITE = "SATELLITE"


class NodeType(str, Enum):
    CORE_AMF = "CORE_AMF"
    CORE_SMF = "CORE_SMF"
    CORE_UPF = "CORE_UPF"
    CORE_NRF = "CORE_NRF"
    CORE_LMF = "CORE_LMF"
    CORE_NTPF = "CORE_NTPF"
    CORE_NF = "CORE_NF"
    CU_CP = "CU_CP"
    CU_UP = "CU_UP"
    DU = "DU"
    DONOR_DU = "DONOR_DU"
    IAB_DU = "IAB_DU"
    MIAB_DU = "MIAB_DU"
    RU = "RU"
    UE = "UE"
    IAB_MT = "IAB_MT"
    MIAB_MT = "MIAB_MT"


class NodeLayer(str, Enum):
    CORE = "CORE"
    CU = "CU"
    DU = "DU"
    RU = "RU"
    UE = "UE"


NODE_TYPE_TO_LAYER: dict[NodeType, NodeLayer] = {
    NodeType.CORE_AMF: NodeLayer.CORE,
    NodeType.CORE_SMF: NodeLayer.CORE,
    NodeType.CORE_UPF: NodeLayer.CORE,
    NodeType.CORE_NRF: NodeLayer.CORE,
    NodeType.CORE_LMF: NodeLayer.CORE,
    NodeType.CORE_NTPF: NodeLayer.CORE,
    NodeType.CORE_NF: NodeLayer.CORE,
    NodeType.CU_CP: NodeLayer.CU,
    NodeType.CU_UP: NodeLayer.CU,
    NodeType.DU: NodeLayer.DU,
    NodeType.DONOR_DU: NodeLayer.DU,
    NodeType.IAB_DU: NodeLayer.DU,
    NodeType.MIAB_DU: NodeLayer.DU,
    NodeType.RU: NodeLayer.RU,
    NodeType.UE: NodeLayer.UE,
    NodeType.IAB_MT: NodeLayer.UE,
    NodeType.MIAB_MT: NodeLayer.UE,
}


class NodeState(str, Enum):
    ONLINE = "ONLINE"
    DEGRADED = "DEGRADED"
    STALE = "STALE"
    OFFLINE = "OFFLINE"


class PositionFixSource(str, Enum):
    RTK_GNSS = "RTK_GNSS"
    INS = "INS"
    GNSS = "GNSS"
    LMF_NRPPA = "LMF_NRPPA"
    LMF_LPP = "LMF_LPP"
    RF_RANGING = "RF_RANGING"
    DEAD_RECKONING = "DEAD_RECKONING"
    STATIC = "STATIC"
    SIMULATED = "SIMULATED"
    UNKNOWN = "UNKNOWN"


# Priority ranking for multi-source position fusion (higher wins when equally fresh)
FIX_SOURCE_PRIORITY: dict[PositionFixSource, int] = {
    PositionFixSource.RTK_GNSS: 100,
    PositionFixSource.INS: 90,
    PositionFixSource.GNSS: 85,
    PositionFixSource.LMF_NRPPA: 75,
    PositionFixSource.LMF_LPP: 70,
    PositionFixSource.RF_RANGING: 60,
    PositionFixSource.DEAD_RECKONING: 50,
    PositionFixSource.STATIC: 40,
    PositionFixSource.SIMULATED: 30,
    PositionFixSource.UNKNOWN: 0,
}


class GadShape(str, Enum):
    POINT = "POINT"
    POINT_UNCERTAINTY_CIRCLE = "POINT_UNCERTAINTY_CIRCLE"
    POINT_UNCERTAINTY_ELLIPSE = "POINT_UNCERTAINTY_ELLIPSE"
    ELLIPSOID_POINT_ALTITUDE = "ELLIPSOID_POINT_ALTITUDE"
    ELLIPSOID_POINT_ALTITUDE_UNCERTAINTY_ELLIPSOID = (
        "ELLIPSOID_POINT_ALTITUDE_UNCERTAINTY_ELLIPSOID"
    )


class InterfaceType(str, Enum):
    SBI = "SBI"
    N2 = "N2"
    N3 = "N3"
    N4 = "N4"
    XN_C = "XN_C"
    XN_U = "XN_U"
    E1 = "E1"
    F1_C = "F1_C"
    F1_U = "F1_U"
    O_FH = "O_FH"
    UU_ACCESS = "UU_ACCESS"
    UU_BH_MCG = "UU_BH_MCG"
    UU_BH_SCG = "UU_BH_SCG"
    COLOCATED_IPC = "COLOCATED_IPC"


class LinkPlane(str, Enum):
    CONTROL = "CONTROL"
    USER = "USER"
    RF_ACCESS = "RF_ACCESS"
    RF_BACKHAUL = "RF_BACKHAUL"
    FRONTHAUL = "FRONTHAUL"
    INTERNAL = "INTERNAL"


INTERFACE_TO_PLANE: dict[InterfaceType, LinkPlane] = {
    InterfaceType.SBI: LinkPlane.CONTROL,
    InterfaceType.N2: LinkPlane.CONTROL,
    InterfaceType.N3: LinkPlane.USER,
    InterfaceType.N4: LinkPlane.CONTROL,
    InterfaceType.XN_C: LinkPlane.CONTROL,
    InterfaceType.XN_U: LinkPlane.USER,
    InterfaceType.E1: LinkPlane.CONTROL,
    InterfaceType.F1_C: LinkPlane.CONTROL,
    InterfaceType.F1_U: LinkPlane.USER,
    InterfaceType.O_FH: LinkPlane.FRONTHAUL,
    InterfaceType.UU_ACCESS: LinkPlane.RF_ACCESS,
    InterfaceType.UU_BH_MCG: LinkPlane.RF_BACKHAUL,
    InterfaceType.UU_BH_SCG: LinkPlane.RF_BACKHAUL,
    InterfaceType.COLOCATED_IPC: LinkPlane.INTERNAL,
}


class LinkState(str, Enum):
    UP = "UP"
    DEGRADED = "DEGRADED"
    DOWN = "DOWN"


class CellState(str, Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    BARRED = "BARRED"


class GeoPosition(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0, description="WGS-84 latitude in degrees")
    lon: float = Field(..., ge=-180.0, le=180.0, description="WGS-84 longitude in degrees")
    alt_m: float = Field(0.0, description="Height above WGS-84 ellipsoid in meters")
    enu_e_m: float | None = Field(None, description="Local ENU East offset in meters")
    enu_n_m: float | None = Field(None, description="Local ENU North offset in meters")
    enu_u_m: float | None = Field(None, description="Local ENU Up offset in meters")


class Velocity3D(BaseModel):
    speed_mps: float = Field(0.0, ge=0.0, description="Ground speed in m/s")
    heading_deg: float = Field(0.0, ge=0.0, lt=360.0, description="True heading in degrees")
    vertical_speed_mps: float = Field(0.0, description="Climb/descent rate in m/s")


class Attitude3D(BaseModel):
    roll_deg: float = Field(0.0, ge=-180.0, le=180.0)
    pitch_deg: float = Field(0.0, ge=-90.0, le=90.0)
    yaw_deg: float = Field(0.0, ge=0.0, lt=360.0)


class PositionUncertainty(BaseModel):
    horizontal_m: float = Field(5.0, ge=0.0)
    vertical_m: float = Field(10.0, ge=0.0)
    confidence_pct: int = Field(95, ge=1, le=100)
    gad_shape: GadShape = GadShape.ELLIPSOID_POINT_ALTITUDE_UNCERTAINTY_ELLIPSOID


class Platform(BaseModel):
    platform_id: str
    name: str
    platform_type: PlatformType = PlatformType.FIXED_SITE
    position: GeoPosition | None = None
    velocity: Velocity3D | None = None
    attitude: Attitude3D | None = None
    uncertainty: PositionUncertainty | None = None
    fix_source: PositionFixSource = PositionFixSource.UNKNOWN
    last_seen: datetime = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class NetworkNode(BaseModel):
    node_id: str
    name: str
    node_type: NodeType
    layer: NodeLayer | None = None
    state: NodeState = NodeState.ONLINE
    platform_id: str | None = None
    plmn: str = "00101"
    tac: int | None = None
    gnb_id: int | None = None
    gnb_du_id: int | None = None
    bap_address: int | None = Field(None, ge=0, le=1023)
    supi: str | None = None
    ip_addresses: list[str] = Field(default_factory=list)
    serving_cell_id: str | None = None
    position: GeoPosition | None = None
    velocity: Velocity3D | None = None
    attitude: Attitude3D | None = None
    uncertainty: PositionUncertainty | None = None
    fix_source: PositionFixSource = PositionFixSource.UNKNOWN
    position_timestamp: datetime | None = None
    position_inherited_from_platform: bool = False
    ttl_seconds: int = Field(30, ge=5, le=86400)
    last_seen: datetime = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        if self.layer is None:
            self.layer = NODE_TYPE_TO_LAYER[self.node_type]


class SectorGeometry(BaseModel):
    azimuth_deg: float = Field(0.0, ge=0.0, lt=360.0)
    beamwidth_deg: float = Field(120.0, gt=0.0, le=360.0)
    range_m: float = Field(800.0, gt=0.0)
    tx_power_dbm: float = Field(30.0)
    tilt_deg: float = Field(-3.0)
    omni: bool = False


class CellInfo(BaseModel):
    cell_id: str
    nr_cgi: str
    pci: int = Field(..., ge=0, le=1007)
    plmn: str = "00101"
    tac: int = 7
    dl_arfcn: int = 632628
    band: int = 78
    bandwidth_mhz: int = 20
    scs_khz: int = 30
    du_node_id: str
    ru_node_id: str | None = None
    cu_cp_node_id: str | None = None
    iab_support: bool = False
    mobile_iab_support: bool = False
    mobile_iab_cell: bool = False
    state: CellState = CellState.ACTIVE
    sector: SectorGeometry = Field(default_factory=SectorGeometry)
    attached_ue_ids: list[str] = Field(default_factory=list)
    last_seen: datetime = Field(default_factory=utc_now)


class TopologyLink(BaseModel):
    link_id: str
    source_node_id: str
    target_node_id: str
    interface_type: InterfaceType
    plane: LinkPlane | None = None
    state: LinkState = LinkState.UP
    cell_id: str | None = None
    distance_m: float | None = None
    latency_ms: float | None = None
    rsrp_dbm: float | None = None
    sinr_db: float | None = None
    atten_db: float | None = None
    bap_rlc_channel_id: int | None = None
    metric: int = Field(1, ge=1)
    last_seen: datetime = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        if self.plane is None:
            self.plane = INTERFACE_TO_PLANE[self.interface_type]


class IabRoute(BaseModel):
    route_id: str
    bap_routing_id: str
    source_bap_address: int = Field(..., ge=0, le=1023)
    dest_bap_address: int = Field(..., ge=0, le=1023)
    path_id: int = Field(0, ge=0, le=1023)
    direction: Literal["DOWNLINK", "UPLINK", "BIDIRECTIONAL"] = "BIDIRECTIONAL"
    path_role: Literal["MCG_PRIMARY", "SCG_SECONDARY", "BACKUP"] = "MCG_PRIMARY"
    state: Literal["ACTIVE", "STANDBY", "FAILED"] = "ACTIVE"
    hop_node_ids: list[str] = Field(default_factory=list)
    hop_bap_addresses: list[int] = Field(default_factory=list)
    hop_count: int = Field(0, ge=0)
    f1_terminating_cu_id: str | None = None
    non_f1_terminating_cu_id: str | None = None
    dscp_list: list[int] = Field(default_factory=list)
    tnl_ipv4_addrs: list[str] = Field(default_factory=list)
    last_seen: datetime = Field(default_factory=utc_now)


class PositionReport(BaseModel):
    entity_type: Literal["node", "platform"] = "node"
    entity_id: str
    position: GeoPosition
    velocity: Velocity3D | None = None
    attitude: Attitude3D | None = None
    uncertainty: PositionUncertainty | None = None
    fix_source: PositionFixSource = PositionFixSource.GNSS
    timestamp: datetime = Field(default_factory=utc_now)
    force_override: bool = False


class PositionBatchReport(BaseModel):
    reports: list[PositionReport]


class PositionHistoryPoint(BaseModel):
    lat: float
    lon: float
    alt_m: float = 0.0
    speed_mps: float = 0.0
    heading_deg: float = 0.0
    fix_source: PositionFixSource = PositionFixSource.UNKNOWN
    timestamp: datetime


class LmfGeographicArea(BaseModel):
    """3GPP TS 29.572 / TS 23.032 GAD GeographicArea subset."""

    shape: Literal[
        "POINT",
        "POINT_UNCERTAINTY_CIRCLE",
        "ELLIPSOID_POINT_ALTITUDE",
        "ELLIPSOID_POINT_ALTITUDE_UNCERTAINTY_ELLIPSOID",
    ] = "POINT_UNCERTAINTY_CIRCLE"
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    altitude: float = 0.0
    uncertainty: float = 10.0
    uncertainty_altitude: float = 15.0
    confidence: int = Field(90, ge=1, le=100)


class LmfLocationReport(BaseModel):
    """3GPP TS 29.572 Nlmf_Location LocationData ingestion payload."""

    supi: str | None = None
    node_id: str | None = None
    location_estimate: LmfGeographicArea
    age_of_location_estimate: int = Field(0, ge=0, description="Age in seconds")
    positioning_modes: list[str] = Field(
        default_factory=lambda: ["NR_ECID"],
        description="e.g. DL_TDOA, UL_TDOA, MULTI_RTT, A_GNSS, NR_ECID",
    )
    velocity_estimate: Velocity3D | None = None
    serving_nr_cgi: str | None = None
    timestamp: datetime = Field(default_factory=utc_now)


class GeofenceZone(BaseModel):
    zone_id: str
    name: str
    center_lat: float = Field(..., ge=-90.0, le=90.0)
    center_lon: float = Field(..., ge=-180.0, le=180.0)
    radius_m: float = Field(..., gt=0.0)
    zone_type: Literal[
        "COVERAGE_AOI", "RESTRICTED", "HANDOVER_TRIGGER", "MISSION_BOX"
    ] = "COVERAGE_AOI"
    active_node_ids: list[str] = Field(default_factory=list)


EventType = Literal[
    "SNAPSHOT",
    "NODE_UPSERT",
    "NODE_REMOVED",
    "NODE_STATE_CHANGED",
    "POSITION_UPDATED",
    "CELL_UPSERT",
    "LINK_UPSERT",
    "LINK_STATE_CHANGED",
    "IAB_ROUTE_UPDATED",
    "HANDOVER_EVENT",
    "GEOFENCE_ENTER",
    "GEOFENCE_EXIT",
    "SCENARIO_LOADED",
]


class TopologyEvent(BaseModel):
    event_id: str
    revision: int
    timestamp: datetime = Field(default_factory=utc_now)
    event_type: EventType
    entity_id: str | None = None
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)


class EventSubscriptionCreate(BaseModel):
    callback_uri: str = Field(..., description="HTTP(S) webhook URL for Nntpf_EventExposure")
    event_types: list[EventType] = Field(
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
    node_filter: list[str] = Field(default_factory=list)
    layer_filter: list[NodeLayer] = Field(default_factory=list)
    description: str = ""


class EventSubscription(EventSubscriptionCreate):
    subscription_id: str
    created_at: datetime = Field(default_factory=utc_now)
    delivered_count: int = 0
    last_error: str | None = None


class TopologySnapshot(BaseModel):
    revision: int
    generated_at: datetime = Field(default_factory=utc_now)
    nf_instance_id: str
    plmn: str
    scenario: str
    nrf_status: dict[str, Any] = Field(default_factory=dict)
    platforms: list[Platform] = Field(default_factory=list)
    nodes: list[NetworkNode] = Field(default_factory=list)
    cells: list[CellInfo] = Field(default_factory=list)
    links: list[TopologyLink] = Field(default_factory=list)
    iab_routes: list[IabRoute] = Field(default_factory=list)
    geofences: list[GeofenceZone] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class PathHopDetail(BaseModel):
    from_node_id: str
    to_node_id: str
    link_id: str
    interface_type: InterfaceType
    distance_m: float | None = None
    latency_ms: float | None = None


class PathTraceResult(BaseModel):
    start_node_id: str
    target_node_id: str | None = None
    reachable: bool
    hop_count: int = 0
    node_ids: list[str] = Field(default_factory=list)
    link_ids: list[str] = Field(default_factory=list)
    cell_ids: list[str] = Field(default_factory=list)
    iab_route_ids: list[str] = Field(default_factory=list)
    total_distance_m: float = 0.0
    estimated_latency_ms: float = 0.0
    hops: list[PathHopDetail] = Field(default_factory=list)
