"""FastAPI application entrypoint for the 5G Core Network Topology & Position Function (NTPF)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import events, external, ops, position, problems, registry, topology
from .collectors import LiveCollectorManager
from .config import NtpfConfig, load_config
from .nrf_client import NrfRegistrationClient
from .scenarios import ScenarioEngine
from .store import TopologyPositionStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ntpf")


def create_app(config: NtpfConfig | None = None) -> FastAPI:
    cfg = config or load_config()
    store = TopologyPositionStore(cfg)
    nrf_client = NrfRegistrationClient(cfg)
    store.nrf_status_provider = nrf_client.status
    collectors = LiveCollectorManager(cfg, store)
    scenarios = ScenarioEngine(cfg, store, collector_mgr=collectors)

    async def _reaper_loop(stop_ev: asyncio.Event) -> None:
        interval = max(2, cfg.lifecycle.reaper_interval_s)
        while not stop_ev.is_set():
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                store.reap_stale_nodes()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        stop_reaper = asyncio.Event()
        reaper_task = asyncio.create_task(_reaper_loop(stop_reaper), name="ntpf-ttl-reaper")

        # Load initial scenario or live collectors
        await scenarios.load_scenario(cfg.simulation.default_scenario)
        nrf_client.start()
        collectors.start()
        scenarios.start()
        logger.info(
            "NTPF %s started on %s:%d (scenario=%s, plmn=%s)",
            cfg.nf.instance_id,
            cfg.nf.bind_host,
            cfg.nf.bind_port,
            cfg.simulation.default_scenario,
            cfg.nf.plmn,
        )
        try:
            yield
        finally:
            stop_reaper.set()
            reaper_task.cancel()
            try:
                await reaper_task
            except asyncio.CancelledError:
                pass
            await scenarios.stop()
            await collectors.stop()
            await nrf_client.stop()
            store.close()

    app = FastAPI(
        title="5G Core Network Topology & Position Function (NTPF)",
        description=(
            "Formal 3GPP SBA-aligned Network Function (Nntpf) tracking real-time 3D positions, "
            "kinematics, cells, multi-layer links, and multi-hop IAB/mIAB BAP routes across "
            "mobile and modular 5G networks."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.cfg = cfg
    app.state.store = store
    app.state.nrf_client = nrf_client
    app.state.collectors = collectors
    app.state.scenarios = scenarios

    problems.register_3gpp_error_handlers(app)

    app.include_router(registry.router)
    app.include_router(position.router)
    app.include_router(topology.router)
    app.include_router(events.router)
    app.include_router(external.router)
    app.include_router(ops.router)

    # Mount Visualization UI if present (mounted last so all /nntpf-* API routes take precedence)
    ui_dir = Path(cfg.nf.ui_dir) if cfg.nf.ui_dir else None
    if ui_dir and ui_dir.is_dir():
        app.mount("/ui", StaticFiles(directory=str(ui_dir), html=True), name="ntpf-ui-alias")
        app.mount("/", StaticFiles(directory=str(ui_dir), html=True), name="ntpf-ui")

    return app


def main() -> None:
    cfg = load_config()
    app = create_app(cfg)
    uvicorn.run(app, host=cfg.nf.bind_host, port=cfg.nf.bind_port, log_level="info")


if __name__ == "__main__":
    main()
