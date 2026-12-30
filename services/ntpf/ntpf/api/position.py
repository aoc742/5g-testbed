"""Nntpf_PositionIngestion router (/nntpf-position/v1)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ..models import (
    GeofenceZone,
    LmfLocationReport,
    PositionBatchReport,
    PositionReport,
)
from ..store import TopologyPositionStore

router = APIRouter(prefix="/nntpf-position/v1", tags=["Nntpf_PositionIngestion"])


def _store(request: Request) -> TopologyPositionStore:
    return request.app.state.store


@router.post("/reports")
def ingest_position_report(body: PositionReport, request: Request) -> dict[str, Any]:
    res = _store(request).ingest_position(body, emit_event=True)
    if not res.get("accepted") and "Unknown node_id" in str(res.get("reason", "")):
        raise HTTPException(status_code=404, detail=res["reason"])
    return res


@router.post("/reports/batch")
def ingest_position_batch(body: PositionBatchReport, request: Request) -> dict[str, Any]:
    store = _store(request)
    results = [store.ingest_position(rep, emit_event=True) for rep in body.reports]
    accepted = sum(1 for r in results if r.get("accepted"))
    return {
        "total": len(results),
        "accepted": accepted,
        "rejected": len(results) - accepted,
        "revision": store.revision,
        "results": results,
    }


@router.post("/lmf-reports")
def ingest_lmf_location(body: LmfLocationReport, request: Request) -> dict[str, Any]:
    """Accept 3GPP TS 29.572 Nlmf_Location LocationData and fuse into NTPF."""
    return _store(request).ingest_lmf_report(body)


@router.get("/nodes/{node_id}/history")
def get_node_history(
    node_id: str,
    request: Request,
    limit: int = Query(120, ge=1, le=500),
) -> dict[str, Any]:
    store = _store(request)
    if node_id not in store.nodes:
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
    pts = store.get_position_history(node_id, limit=limit)
    return {
        "node_id": node_id,
        "count": len(pts),
        "points": [p.model_dump(mode="json") for p in pts],
    }


@router.get("/geofences", response_model=list[GeofenceZone])
def list_geofences(request: Request) -> list[GeofenceZone]:
    return list(_store(request).geofences.values())


@router.put("/geofences/{zone_id}", response_model=GeofenceZone)
def upsert_geofence(zone_id: str, body: GeofenceZone, request: Request) -> GeofenceZone:
    body.zone_id = zone_id
    return _store(request).upsert_geofence(body)


@router.delete("/geofences/{zone_id}")
def delete_geofence(zone_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_geofence(zone_id):
        raise HTTPException(status_code=404, detail=f"Geofence '{zone_id}' not found")
    return {"deleted": True}
