"""CLI entrypoint for the Co-Located Mobile 5G Network Deconfliction (CND-ICI) service."""

from __future__ import annotations

import argparse
import json
import signal
import threading
from pathlib import Path
from typing import Optional

from .actuators import InMemoryMockActuator, OcuduOamActuator
from .models import DeconflictionConfig, get_json_logger
from .orchestrator import DeconflictionOrchestrator
from .peer_protocol import PeerHttpClient, PeerMessageSigner
from .server import DeconflictionHttpServer

logger = get_json_logger("cnd_ici.cli")

DEFAULT_CONFIG_PATH = Path("configs/deconfliction/network_a.yml")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cnd-ici",
        description="Co-Located Mobile 5G Network Deconfliction & ICI Resolution (CND-ICI) Service",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run the CND-ICI closed-loop orchestrator and HTTP server")
    p_run.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to CND-ICI YAML configuration file",
    )
    p_run.add_argument("--host", default=None, help="Override HTTP API bind host")
    p_run.add_argument("--port", type=int, default=None, help="Override HTTP API bind port")
    p_run.add_argument(
        "--mock-actuator",
        action="store_true",
        help="Run with InMemoryMockActuator instead of live OCUDU WebSocket OAM connections",
    )

    p_val = sub.add_parser("validate", help="Validate a CND-ICI YAML configuration file")
    p_val.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to CND-ICI YAML configuration file",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    cfg = DeconflictionConfig.from_yaml(args.config)

    if args.command == "validate":
        print(
            json.dumps(
                {
                    "valid": True,
                    "network_id": cfg.network_id,
                    "enabled": cfg.enabled,
                    "config": cfg.to_dict(),
                },
                indent=2,
            )
        )
        return 0

    if args.command == "run":
        peer_signer = PeerMessageSigner(
            shared_secret=cfg.peer_coordination.shared_secret,
            max_skew_ms=cfg.peer_coordination.max_skew_ms,
        )
        peer_client = PeerHttpClient(
            signer=peer_signer,
            timeout_s=cfg.peer_coordination.http_timeout_s,
        )

        if args.mock_actuator:
            actuator = InMemoryMockActuator()
            oam_actuator: Optional[OcuduOamActuator] = None
        else:
            oam_actuator = OcuduOamActuator.from_config(cfg)
            actuator = oam_actuator

        orchestrator = DeconflictionOrchestrator(
            config=cfg,
            actuator=actuator,
            peer_client=peer_client,
        )
        server = DeconflictionHttpServer(
            orchestrator=orchestrator,
            host=args.host,
            port=args.port,
            peer_signer=peer_signer,
        )

        stop_evt = threading.Event()

        def _handle_sig(_signum: int, _frame: object) -> None:
            stop_evt.set()

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)

        if oam_actuator is not None:
            oam_actuator.start()
        orchestrator.start()
        server.start()
        try:
            while not stop_evt.is_set():
                stop_evt.wait(0.5)
        finally:
            server.stop()
            orchestrator.stop()
            if oam_actuator is not None:
                oam_actuator.stop()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
