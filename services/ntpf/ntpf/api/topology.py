"""Nntpf_TopologyQuery router (/nntpf-topology/v1)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ..models import PathTraceResult, TopologySnapshot
from ..store import TopologyPositionStore

router = APIRouter(prefix="/nntpf-topology/v1", tags=["Nntpf_TopologyQuery"])


def _store(request: Request) -> TopologyPositionStore:
    return request.app.state.store


@router.get("/snapshot", response_model=TopologySnapshot)
def get_snapshot(
    request: Request,
    layer: str | None = None,
    node_type: str | None = None,
    plmn: str | None = None,
    tac: int | None = None,
    cell_id: str | None = None,
    cu_id: str | None = None,
    du_id: str | None = None,
    bap_address: int | None = None,
    bbox: str | None = Query(
        None, description="Bounding box: minLon,minLat,maxLon,maxLat"
    ),
) -> TopologySnapshot:
    parsed_bbox: tuple[float, float, float, float] | None = None
    if bbox:
        try:
            parts = [float(x.strip()) for x in bbox.split(",")]
            if len(parts) != 4:
                raise ValueError("bbox must have 4 comma-separated floats")
            parsed_bbox = (parts[0], parts[1], parts[2], parts[3])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return _store(request).snapshot(
        layer=layer,
        node_type=node_type,
        plmn=plmn,
        tac=tac,
        cell_id=cell_id,
        cu_id=cu_id,
        du_id=du_id,
        bap_address=bap_address,
        bbox=parsed_bbox,
    )


@router.get("/by-cell/{cell_id}")
def get_by_cell(cell_id: str, request: Request) -> dict[str, Any]:
    res = _store(request).query_by_cell(cell_id)
    if res is None:
        raise HTTPException(status_code=404, detail=f"Cell '{cell_id}' not found")
    return res


@router.get("/by-iab-route/{route_id}")
def get_by_iab_route(route_id: str, request: Request) -> dict[str, Any]:
    res = _store(request).query_by_iab_route(route_id)
    if res is None:
        raise HTTPException(status_code=404, detail=f"IAB route '{route_id}' not found")
    return res


@router.get("/path/{node_id}", response_model=PathTraceResult)
def trace_path(node_id: str, request: Request) -> PathTraceResult:
    store = _store(request)
    if node_id not in store.nodes:
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
    return store.trace_path_to_core(node_id)


@router.get("/proximity")
def query_proximity(
    request: Request,
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    radius_m: float = Query(500.0, gt=0.0, le=500000.0),
) -> dict[str, Any]:
    matches = _store(request).query_proximity(lat, lon, radius_m)
    return {
        "center": {"lat": lat, "lon": lon},
        "radius_m": radius_m,
        "count": len(matches),
        "nodes": matches,
    }


@router.post("/sync-rf-broker")
async def sync_rf_broker(
    request: Request,
    dry_run: bool = Query(True, description="If false, pushes set_bidir updates to zmq-rf-broker"),
) -> dict[str, Any]:
    collectors = request.app.state.collectors
    return await collectors.zmq_broker.sync_rf_from_positions(_store(request), dry_run=dry_run)
