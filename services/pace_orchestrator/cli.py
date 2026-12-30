"""CLI entrypoint for the Multi-Transport PACE Orchestrator & Traffic Shedding Engine."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path
from typing import Optional

from .api import PaceApiServer
from .models import PacePlanConfig, PaceTier, get_json_logger
from .pace_engine import PaceEngine
from .traffic_shedder import TrafficShedder

logger = get_json_logger("pace.cli")

DEFAULT_CONFIG_PATH = Path("configs/mobile/pace_plan.yml")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pace-orchestrator",
        description="5G-Testbed Multi-Transport PACE Orchestrator & Priority Traffic Shedder",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to PACE plan YAML configuration (default: configs/mobile/pace_plan.yml)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the PACE probe loop and HTTP JSON API")
    serve.add_argument("--host", default="127.0.0.1", help="API bind address")
    serve.add_argument("--port", type=int, default=8085, help="API bind port")
    serve.add_argument(
        "--apply-live",
        action="store_true",
        help="Execute live tc/iptables rules (default is safe dry-run mode)",
    )

    plan = sub.add_parser(
        "plan", help="Generate and print traffic shedding tc/iptables plan for a PACE tier"
    )
    plan.add_argument("--tier", required=True, help="PACE tier (P, A, C, E)")
    plan.add_argument("--interface", default=None, help="Override Linux interface name")
    plan.add_argument("--bw-kbps", type=int, default=None, help="Override link bandwidth (kbps)")
    plan.add_argument(
        "--format",
        choices=("json", "shell"),
        default="json",
        help="Output format (json or shell script)",
    )

    sub.add_parser("validate", help="Validate a PACE plan YAML configuration")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config = PacePlanConfig.from_yaml(args.config)

    if args.command == "validate":
        print(
            json.dumps(
                {
                    "valid": True,
                    "node_id": config.node_id,
                    "callsign": config.callsign,
                    "tiers": {t.value: c.to_dict() for t, c in config.transports.items()},
                },
                indent=2,
            )
        )
        return 0

    if args.command == "plan":
        tier = PaceTier.parse(args.tier)
        t_cfg = config.transports[tier]
        shedder = TrafficShedder()
        shed_plan = shedder.build_plan(
            tier=tier,
            interface=args.interface or t_cfg.interface,
            total_bw_kbps=args.bw_kbps or t_cfg.nominal_bw_kbps,
        )
        if args.format == "shell":
            sys.stdout.write(shed_plan.shell_script())
        else:
            print(json.dumps(shed_plan.to_dict(), indent=2))
        return 0

    if args.command == "serve":
        engine = PaceEngine(config=config, dry_run_shedding=not args.apply_live)
        api = PaceApiServer(engine=engine, host=args.host, port=args.port)
        stop_evt = threading.Event()

        def _handle_sig(_signum: int, _frame: object) -> None:
            stop_evt.set()

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)

        engine.start()
        api.start()
        try:
            while not stop_evt.is_set():
                stop_evt.wait(0.5)
        finally:
            api.stop()
            engine.stop()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
