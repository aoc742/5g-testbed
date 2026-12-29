"""Typed configuration loader for NTPF (Network Topology & Position Function)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class NfConfig:
    instance_id: str = "ntpf-00101-01"
    name: str = "open5gs-ntpf0"
    mcc: str = "001"
    mnc: str = "01"
    bind_host: str = "0.0.0.0"
    bind_port: int = 8085
    advertised_ip: str = "10.53.1.8"
    ui_dir: str = ""

    @property
    def plmn(self) -> str:
        return f"{self.mcc}{self.mnc}"


@dataclass
class NrfConfig:
    enabled: bool = True
    uri: str = "http://10.53.1.2:7777"
    heartbeat_interval_s: int = 15
    nf_type_override: str = "CUSTOM_NTPF"


@dataclass
class StorageConfig:
    sqlite_path: str = ":memory:"
    history_max_points_per_node: int = 240
    event_history_limit: int = 500


@dataclass
class LifecycleConfig:
    default_node_ttl_s: int = 30
    reaper_interval_s: int = 5
    position_stale_after_s: int = 20


@dataclass
class ReferenceOriginConfig:
    lat: float = 38.8977
    lon: float = -77.0365
    alt_m: float = 15.0


@dataclass
class CollectorsConfig:
    enabled: bool = True
    poll_interval_s: float = 2.0
    configs_dir: str = ""
    logs_dir: str = ""
    open5gs_amf_metrics_url: str = "http://10.53.1.2:9090/metrics"
    zmq_broker_host: str = "10.53.1.15"
    zmq_broker_port: int = 5555
    zmq_broker_sync_rf: bool = False


@dataclass
class SimulationConfig:
    default_scenario: str = "iab-2hop-convoy"
    auto_start: bool = True
    tick_interval_s: float = 1.0
    speed: float = 1.0


@dataclass
class NtpfConfig:
    nf: NfConfig = field(default_factory=NfConfig)
    nrf: NrfConfig = field(default_factory=NrfConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    reference_origin: ReferenceOriginConfig = field(default_factory=ReferenceOriginConfig)
    collectors: CollectorsConfig = field(default_factory=CollectorsConfig)
    simulation: SimulationConfig = field(default_factory=SimulationConfig)


def _repo_root() -> Path:
    # services/ntpf/ntpf/config.py -> repo root is 3 levels up
    return Path(__file__).resolve().parents[3]


def load_config(config_path: str | None = None) -> NtpfConfig:
    """Load NTPF configuration from YAML file and environment overrides."""
    cfg = NtpfConfig()
    root = _repo_root()

    # Auto-resolve sensible defaults for local dev vs container
    default_ui = root / "web" / "ntpf-ui"
    if default_ui.is_dir():
        cfg.nf.ui_dir = str(default_ui)
    default_cfgs = root / "configs"
    if default_cfgs.is_dir():
        cfg.collectors.configs_dir = str(default_cfgs)
    default_logs = root / "logs"
    if default_logs.is_dir():
        cfg.collectors.logs_dir = str(default_logs)

    path_str = config_path or os.environ.get("NTPF_CONFIG")
    if not path_str:
        candidate = root / "configs" / "ntpf" / "ntpf.yaml"
        if candidate.is_file():
            path_str = str(candidate)

    if path_str and Path(path_str).is_file():
        with open(path_str, "r", encoding="utf-8") as fh:
            raw: dict[str, Any] = yaml.safe_load(fh) or {}

        nf = raw.get("nf", {})
        if nf:
            cfg.nf.instance_id = str(nf.get("instance_id", cfg.nf.instance_id))
            cfg.nf.name = str(nf.get("name", cfg.nf.name))
            plmn = nf.get("plmn", {})
            cfg.nf.mcc = str(plmn.get("mcc", cfg.nf.mcc))
            cfg.nf.mnc = str(plmn.get("mnc", cfg.nf.mnc))
            cfg.nf.bind_host = str(nf.get("bind_host", cfg.nf.bind_host))
            cfg.nf.bind_port = int(nf.get("bind_port", cfg.nf.bind_port))
            cfg.nf.advertised_ip = str(nf.get("advertised_ip", cfg.nf.advertised_ip))
            ui_candidate = nf.get("ui_dir")
            if ui_candidate and Path(ui_candidate).is_dir():
                cfg.nf.ui_dir = str(ui_candidate)

        nrf = raw.get("nrf", {})
        if nrf:
            cfg.nrf.enabled = bool(nrf.get("enabled", cfg.nrf.enabled))
            cfg.nrf.uri = str(nrf.get("uri", cfg.nrf.uri))
            cfg.nrf.heartbeat_interval_s = int(
                nrf.get("heartbeat_interval_s", cfg.nrf.heartbeat_interval_s)
            )
            cfg.nrf.nf_type_override = str(
                nrf.get("nf_type_override", cfg.nrf.nf_type_override)
            )

        storage = raw.get("storage", {})
        if storage:
            db_path = str(storage.get("sqlite_path", cfg.storage.sqlite_path))
            # In local dev if /data isn't writable, fall back to workspace data dir
            if db_path.startswith("/data/") and not Path("/data").is_dir():
                local_db = root / "logs" / "ntpf" / "ntpf.db"
                local_db.parent.mkdir(parents=True, exist_ok=True)
                db_path = str(local_db)
            cfg.storage.sqlite_path = db_path
            cfg.storage.history_max_points_per_node = int(
                storage.get(
                    "history_max_points_per_node", cfg.storage.history_max_points_per_node
                )
            )
            cfg.storage.event_history_limit = int(
                storage.get("event_history_limit", cfg.storage.event_history_limit)
            )

        lc = raw.get("lifecycle", {})
        if lc:
            cfg.lifecycle.default_node_ttl_s = int(
                lc.get("default_node_ttl_s", cfg.lifecycle.default_node_ttl_s)
            )
            cfg.lifecycle.reaper_interval_s = int(
                lc.get("reaper_interval_s", cfg.lifecycle.reaper_interval_s)
            )
            cfg.lifecycle.position_stale_after_s = int(
                lc.get("position_stale_after_s", cfg.lifecycle.position_stale_after_s)
            )

        origin = raw.get("reference_origin", {})
        if origin:
            cfg.reference_origin.lat = float(origin.get("lat", cfg.reference_origin.lat))
            cfg.reference_origin.lon = float(origin.get("lon", cfg.reference_origin.lon))
            cfg.reference_origin.alt_m = float(
                origin.get("alt_m", cfg.reference_origin.alt_m)
            )

        col = raw.get("collectors", {})
        if col:
            cfg.collectors.enabled = bool(col.get("enabled", cfg.collectors.enabled))
            cfg.collectors.poll_interval_s = float(
                col.get("poll_interval_s", cfg.collectors.poll_interval_s)
            )
            if col.get("configs_dir") and Path(col["configs_dir"]).is_dir():
                cfg.collectors.configs_dir = str(col["configs_dir"])
            if col.get("logs_dir") and Path(col["logs_dir"]).is_dir():
                cfg.collectors.logs_dir = str(col["logs_dir"])
            cfg.collectors.open5gs_amf_metrics_url = str(
                col.get("open5gs_amf_metrics_url", cfg.collectors.open5gs_amf_metrics_url)
            )
            cfg.collectors.zmq_broker_host = str(
                col.get("zmq_broker_host", cfg.collectors.zmq_broker_host)
            )
            cfg.collectors.zmq_broker_port = int(
                col.get("zmq_broker_port", cfg.collectors.zmq_broker_port)
            )
            cfg.collectors.zmq_broker_sync_rf = bool(
                col.get("zmq_broker_sync_rf", cfg.collectors.zmq_broker_sync_rf)
            )

        sim = raw.get("simulation", {})
        if sim:
            cfg.simulation.default_scenario = str(
                sim.get("default_scenario", cfg.simulation.default_scenario)
            )
            cfg.simulation.auto_start = bool(
                sim.get("auto_start", cfg.simulation.auto_start)
            )
            cfg.simulation.tick_interval_s = float(
                sim.get("tick_interval_s", cfg.simulation.tick_interval_s)
            )
            cfg.simulation.speed = float(sim.get("speed", cfg.simulation.speed))

    # Environment variable overrides
    if "NTPF_PORT" in os.environ:
        cfg.nf.bind_port = int(os.environ["NTPF_PORT"])
    if "NTPF_HOST" in os.environ:
        cfg.nf.bind_host = os.environ["NTPF_HOST"]
    if "NTPF_SQLITE_PATH" in os.environ:
        cfg.storage.sqlite_path = os.environ["NTPF_SQLITE_PATH"]
    if "NTPF_NRF_URI" in os.environ:
        cfg.nrf.uri = os.environ["NTPF_NRF_URI"]
    if "NTPF_NRF_ENABLED" in os.environ:
        cfg.nrf.enabled = os.environ["NTPF_NRF_ENABLED"].lower() in ("1", "true", "yes")
    if "NTPF_DEFAULT_SCENARIO" in os.environ:
        cfg.simulation.default_scenario = os.environ["NTPF_DEFAULT_SCENARIO"]
    if "NTPF_SIM_AUTO_START" in os.environ:
        cfg.simulation.auto_start = os.environ["NTPF_SIM_AUTO_START"].lower() in (
            "1",
            "true",
            "yes",
        )
    if "NTPF_UI_DIR" in os.environ:
        cfg.nf.ui_dir = os.environ["NTPF_UI_DIR"]
    if "NTPF_CONFIGS_DIR" in os.environ:
        cfg.collectors.configs_dir = os.environ["NTPF_CONFIGS_DIR"]
    if "NTPF_LOGS_DIR" in os.environ:
        cfg.collectors.logs_dir = os.environ["NTPF_LOGS_DIR"]
    if "NTPF_COLLECTORS_ENABLED" in os.environ:
        cfg.collectors.enabled = os.environ["NTPF_COLLECTORS_ENABLED"].lower() in (
            "1",
            "true",
            "yes",
        )

    return cfg
