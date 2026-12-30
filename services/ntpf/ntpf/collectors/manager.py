"""Coordinator for live Open5GS, OCUDU, Duranta, and ZMQ RF Broker collectors."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import NtpfConfig
from ..store import TopologyPositionStore
from .duranta_collector import DurantaCollector
from .open5gs_collector import Open5gsCollector
from .ocudu_collector import OcuduCollector
from .zmq_broker_collector import ZmqBrokerCollector

logger = logging.getLogger("ntpf.collectors")


class LiveCollectorManager:
    """Runs periodic live-stack ingestion when NTPF is in 'live-stack' mode."""

    def __init__(self, cfg: NtpfConfig, store: TopologyPositionStore) -> None:
        self.cfg = cfg
        self.store = store
        cfg_dir = Path(cfg.collectors.configs_dir) if cfg.collectors.configs_dir else None
        log_dir = Path(cfg.collectors.logs_dir) if cfg.collectors.logs_dir else None

        self.open5gs = Open5gsCollector(cfg_dir, log_dir)
        self.ocudu = OcuduCollector(cfg_dir, log_dir)
        self.duranta = DurantaCollector(cfg_dir, log_dir)
        self.zmq_broker = ZmqBrokerCollector(
            cfg.collectors.zmq_broker_host, cfg.collectors.zmq_broker_port
        )
        self.last_poll: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def poll_once(self) -> dict[str, Any]:
        o5 = self.open5gs.collect(self.store)
        oc = self.ocudu.collect(self.store)
        du = self.duranta.collect(self.store)
        zm = await self.zmq_broker.collect(self.store)
        self.last_poll = datetime.now(timezone.utc)
        self.store._recompute_all_link_geometries()
        self.store._emit(
            "NODE_UPSERT",
            f"Live stack poll complete ({len(self.store.nodes)} nodes, {len(self.store.links)} links)",
            payload={"collectors": {"open5gs": o5, "ocudu": oc, "duranta": du, "zmq_broker": zm}},
        )
        return {"open5gs": o5, "ocudu": oc, "duranta": du, "zmq_broker": zm}

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.cfg.collectors.enabled,
            "active": self.store.active_scenario == "live-stack",
            "last_poll": self.last_poll.isoformat() if self.last_poll else None,
            "configs_dir": self.cfg.collectors.configs_dir,
            "logs_dir": self.cfg.collectors.logs_dir,
            "open5gs": self.open5gs.last_stats,
            "ocudu": self.ocudu.last_stats,
            "duranta": self.duranta.last_stats,
            "zmq_broker": self.zmq_broker.last_stats,
        }

    async def _loop(self) -> None:
        interval = max(1.0, self.cfg.collectors.poll_interval_s)
        while not self._stop.is_set():
            try:
                if self.store.active_scenario == "live-stack":
                    await self.poll_once()
                    if self.cfg.collectors.zmq_broker_sync_rf:
                        await self.zmq_broker.sync_rf_from_positions(self.store, dry_run=False)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Live collector poll error: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass

    def start(self) -> None:
        if self.cfg.collectors.enabled and self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._loop(), name="ntpf-live-collectors")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
