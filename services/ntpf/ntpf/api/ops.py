"""Nntpf_Ops router (/nntpf-ops/v1) + health/readiness/Prometheus metrics."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

router = APIRouter(tags=["Nntpf_Ops"])


class SimulationControlRequest(BaseModel):
    running: bool | None = None
    speed: float | None = None


class SimulationActionRequest(BaseModel):
    action: str


@router.get("/healthz")
def healthz(request: Request) -> dict[str, Any]:
    store = request.app.state.store
    return {
        "status": "ok",
        "nf_instance_id": store.cfg.nf.instance_id,
        "revision": store.revision,
        "scenario": store.active_scenario,
    }


@router.get("/readyz")
def readyz(request: Request) -> dict[str, Any]:
    store = request.app.state.store
    return {
        "ready": True,
        "nodes": len(store.nodes),
        "links": len(store.links),
        "revision": store.revision,
    }


@router.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics(request: Request) -> str:
    store = request.app.state.store
    snap = store.snapshot()
    s = snap.summary
    nrf = request.app.state.nrf_client.status()
    lines = [
        "# HELP ntpf_topology_revision Monotonic NTPF topology graph revision",
        "# TYPE ntpf_topology_revision counter",
        f"ntpf_topology_revision {snap.revision}",
        "# HELP ntpf_nodes_total Registered 5G network nodes by state",
        "# TYPE ntpf_nodes_total gauge",
        f'ntpf_nodes_total{{state="ONLINE"}} {s.get("online_nodes", 0)}',
        f'ntpf_nodes_total{{state="DEGRADED"}} {s.get("degraded_nodes", 0)}',
        f'ntpf_nodes_total{{state="STALE"}} {s.get("stale_nodes", 0)}',
        f'ntpf_nodes_total{{state="OFFLINE"}} {s.get("offline_nodes", 0)}',
        "# HELP ntpf_cells_active Active 5G NR cells tracked by NTPF",
        "# TYPE ntpf_cells_active gauge",
        f'ntpf_cells_active {s.get("active_cells", 0)}',
        "# HELP ntpf_links_up Active 3GPP/RF topology links",
        "# TYPE ntpf_links_up gauge",
        f'ntpf_links_up {s.get("up_links", 0)}',
        "# HELP ntpf_iab_routes_active Active BAP/IAB routing paths",
        "# TYPE ntpf_iab_routes_active gauge",
        f'ntpf_iab_routes_active {s.get("active_iab_routes", 0)}',
        "# HELP ntpf_nrf_registered 1 if NTPF is registered with Open5GS NRF",
        "# TYPE ntpf_nrf_registered gauge",
        f'ntpf_nrf_registered {1 if nrf.get("registered") else 0}',
    ]
    return "\n".join(lines) + "\n"


@router.get("/nntpf-ops/v1/status")
def ops_status(request: Request) -> dict[str, Any]:
    store = request.app.state.store
    scenarios = request.app.state.scenarios
    collectors = request.app.state.collectors
    nrf = request.app.state.nrf_client
    return {
        "nf_instance_id": store.cfg.nf.instance_id,
        "plmn": store.cfg.nf.plmn,
        "revision": store.revision,
        "active_scenario": store.active_scenario,
        "simulation_running": scenarios.running,
        "simulation_speed": scenarios.speed,
        "nrf": nrf.status(),
        "collectors": collectors.status(),
        "summary": store.snapshot().summary,
    }


@router.get("/nntpf-ops/v1/scenarios")
def list_scenarios(request: Request) -> dict[str, Any]:
    return request.app.state.scenarios.catalog()


@router.post("/nntpf-ops/v1/scenarios/{scenario_id}/load")
async def load_scenario(scenario_id: str, request: Request) -> dict[str, Any]:
    try:
        return await request.app.state.scenarios.load_scenario(scenario_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/nntpf-ops/v1/simulation/control")
def control_simulation(body: SimulationControlRequest, request: Request) -> dict[str, Any]:
    scenarios = request.app.state.scenarios
    if body.running is not None:
        scenarios.running = body.running
    if body.speed is not None:
        scenarios.speed = max(0.2, min(10.0, body.speed))
    return {
        "simulation_running": scenarios.running,
        "simulation_speed": scenarios.speed,
        "active_scenario": request.app.state.store.active_scenario,
    }


@router.post("/nntpf-ops/v1/simulation/action")
def trigger_simulation_action(body: SimulationActionRequest, request: Request) -> dict[str, Any]:
    try:
        return request.app.state.scenarios.perform_action(body.action)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
