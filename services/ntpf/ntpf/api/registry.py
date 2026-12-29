"""Nntpf_NodeRegistry router (/nntpf-registry/v1)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ..models import CellInfo, IabRoute, NetworkNode, Platform, TopologyLink
from ..store import TopologyPositionStore

router = APIRouter(prefix="/nntpf-registry/v1", tags=["Nntpf_NodeRegistry"])


def _store(request: Request) -> TopologyPositionStore:
    return request.app.state.store


# --- Platforms ---
@router.get("/platforms", response_model=list[Platform])
def list_platforms(request: Request) -> list[Platform]:
    return list(_store(request).platforms.values())


@router.put("/platforms/{platform_id}", response_model=Platform)
def upsert_platform(platform_id: str, body: Platform, request: Request) -> Platform:
    body.platform_id = platform_id
    return _store(request).upsert_platform(body)


@router.delete("/platforms/{platform_id}")
def delete_platform(platform_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_platform(platform_id):
        raise HTTPException(status_code=404, detail=f"Platform '{platform_id}' not found")
    return {"deleted": True}


# --- Nodes ---
@router.get("/nodes", response_model=list[NetworkNode])
def list_nodes(
    request: Request, layer: str | None = None, node_type: str | None = None
) -> list[NetworkNode]:
    nodes = list(_store(request).nodes.values())
    if layer:
        nodes = [n for n in nodes if n.layer and n.layer.value == layer.upper()]
    if node_type:
        nodes = [n for n in nodes if n.node_type.value == node_type.upper()]
    return nodes


@router.get("/nodes/{node_id}", response_model=NetworkNode)
def get_node(node_id: str, request: Request) -> NetworkNode:
    node = _store(request).nodes.get(node_id)
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
    return node


@router.put("/nodes/{node_id}", response_model=NetworkNode)
def upsert_node(node_id: str, body: NetworkNode, request: Request) -> NetworkNode:
    body.node_id = node_id
    return _store(request).upsert_node(body)


@router.post("/nodes/{node_id}/heartbeat", response_model=NetworkNode)
def heartbeat_node(node_id: str, request: Request) -> NetworkNode:
    node = _store(request).heartbeat_node(node_id)
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
    return node


@router.delete("/nodes/{node_id}")
def delete_node(node_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_node(node_id):
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
    return {"deleted": True}


# --- Cells ---
@router.get("/cells", response_model=list[CellInfo])
def list_cells(request: Request) -> list[CellInfo]:
    return list(_store(request).cells.values())


@router.put("/cells/{cell_id}", response_model=CellInfo)
def upsert_cell(cell_id: str, body: CellInfo, request: Request) -> CellInfo:
    body.cell_id = cell_id
    return _store(request).upsert_cell(body)


@router.delete("/cells/{cell_id}")
def delete_cell(cell_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_cell(cell_id):
        raise HTTPException(status_code=404, detail=f"Cell '{cell_id}' not found")
    return {"deleted": True}


# --- Links ---
@router.get("/links", response_model=list[TopologyLink])
def list_links(request: Request) -> list[TopologyLink]:
    return list(_store(request).links.values())


@router.put("/links/{link_id}", response_model=TopologyLink)
def upsert_link(link_id: str, body: TopologyLink, request: Request) -> TopologyLink:
    body.link_id = link_id
    return _store(request).upsert_link(body)


@router.delete("/links/{link_id}")
def delete_link(link_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_link(link_id):
        raise HTTPException(status_code=404, detail=f"Link '{link_id}' not found")
    return {"deleted": True}


# --- IAB Routes ---
@router.get("/iab-routes", response_model=list[IabRoute])
def list_iab_routes(request: Request) -> list[IabRoute]:
    return list(_store(request).iab_routes.values())


@router.put("/iab-routes/{route_id}", response_model=IabRoute)
def upsert_iab_route(route_id: str, body: IabRoute, request: Request) -> IabRoute:
    body.route_id = route_id
    return _store(request).upsert_iab_route(body)


@router.delete("/iab-routes/{route_id}")
def delete_iab_route(route_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_iab_route(route_id):
        raise HTTPException(status_code=404, detail=f"IAB Route '{route_id}' not found")
    return {"deleted": True}
