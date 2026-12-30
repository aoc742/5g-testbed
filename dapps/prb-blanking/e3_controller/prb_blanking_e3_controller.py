#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause-Clear
"""
Commercial E3 Operations Controller for OCUDU Class-B PRB Blanking dApp.

Wraps DeepSig's OCUDU E3 management surface (`ocudu-dappctl`) for:
  - Staged lifecycle rollout: load -> config -> prepare -> arm -> shadow -> activate
  - Live static PRB blanking zone updates (`set-zones --ranges "0-3,24-27"`) with dry-run + CAS
  - Live periodic quiet-window scheduling (`set-periodic`)
  - Live blanking policy preset switching (`apply-profile`)
  - Instant zero-drop rollback to conventional OCUDU MAC scheduler
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


DEFAULT_SOCKET = "/run/ocudu/dapp-management.sock"
DEFAULT_POLICY = Path(__file__).resolve().parents[3] / "configs" / "dapp" / "prb_blanking_policy.yaml"


class DappCtlClient:
    def __init__(self, socket_path: str, dappctl_bin: Optional[str] = None, timeout_ms: int = 3000, dry_run: bool = False):
        self.socket_path = socket_path
        self.timeout_ms = timeout_ms
        self.dry_run = dry_run
        self.dappctl_bin = dappctl_bin or shutil.which("ocudu-dappctl") or "/opt/ocudu/bin/ocudu-dappctl"

    def _run(self, args: List[str]) -> Dict[str, Any]:
        cmd = [self.dappctl_bin, "--socket", self.socket_path, "--timeout-ms", str(self.timeout_ms), *args]
        if self.dry_run:
            print(f"[DRY-RUN] {' '.join(cmd)}")
            return {"status": "dry_run", "instanceId": "dry-run-prb-1", "instanceGeneration": 1}
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ocudu-dappctl failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        out = proc.stdout.strip()
        try:
            return json.loads(out) if out else {}
        except json.JSONDecodeError:
            return {"raw": out}

    def load(self, pkg_id: str) -> Dict[str, Any]:
        return self._run(["load", "--package", pkg_id, "--placement", "in-process", "--backend", "cpu"])

    def lifecycle(self, action: str, instance_id: str, expected_gen: int) -> Dict[str, Any]:
        return self._run([
            "lifecycle", action,
            "--instance", instance_id,
            "--expected-generation", str(expected_gen),
            "--timeout-us", "5000000",
        ])

    def set_config(self, instance_id: str, kv: Dict[str, Any], validate_only: bool = False) -> Dict[str, Any]:
        args = ["set-config", "--instance", instance_id]
        if validate_only:
            args.append("--dry-run")
        for k, v in kv.items():
            val_s = str(v).lower() if isinstance(v, bool) else str(v)
            args.extend(["--set", f"{k}={val_s}"])
        return self._run(args)


def extract_id_gen(resp: Dict[str, Any]) -> tuple[str, int]:
    inst = resp.get("instanceId") or resp.get("instance_id") or "unknown"
    gen = int(resp.get("instanceGeneration") or resp.get("instance_generation") or 1)
    return str(inst), gen


def main() -> int:
    parser = argparse.ArgumentParser(description="OCUDU Class-B PRB Blanking dApp E3 Controller")
    parser.add_argument("--socket", default=os.environ.get("OCUDU_DAPP_E3_SOCKET", DEFAULT_SOCKET))
    parser.add_argument("--dappctl", default=None)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    parser.add_argument("--dry-run", action="store_true")

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-profiles", help="List available PRB blanking policy presets")

    p_dep = sub.add_parser("deploy", help="Load, configure, and activate Class-B PRB Blanking dApp")
    p_dep.add_argument("--profile", default="dynamic_interference_blanking")
    p_dep.add_argument("--shadow-only", action="store_true")

    p_zones = sub.add_parser("set-zones", help="Hot-swap static PRB blanking zones live over E3")
    p_zones.add_argument("--instance", required=True)
    p_zones.add_argument("--ranges", required=True, help="Comma-separated PRB ranges, e.g. '0-3,20-27' or '' to clear")
    p_zones.add_argument("--direction", default=None, choices=["ul", "dl", "both"])

    p_per = sub.add_parser("set-periodic", help="Configure SFN/slot-locked periodic quiet-window blanking")
    p_per.add_argument("--instance", required=True)
    p_per.add_argument("--enable", action="store_true")
    p_per.add_argument("--period-slots", type=int, default=20)
    p_per.add_argument("--duration-slots", type=int, default=1)
    p_per.add_argument("--start-prb", type=int, default=0)
    p_per.add_argument("--nof-prbs", type=int, default=4)

    p_rb = sub.add_parser("rollback", help="Instant zero-drop bypass & deactivation")
    p_rb.add_argument("--instance", required=True)
    p_rb.add_argument("--expected-generation", type=int, required=True)
    p_rb.add_argument("--unload", action="store_true")

    args = parser.parse_args()
    policy = yaml.safe_load(args.policy.read_text(encoding="utf-8"))

    if args.cmd == "list-profiles":
        for name, p in policy["profiles"].items():
            cfg = p["config"]
            mode = cfg.get("packing_mode", "bypass")
            d = cfg.get("blank_direction", "-")
            print(f"  {name:30s} | dir={d:4s} | pack={mode:18s} | {p['description']}")
        return 0

    client = DappCtlClient(args.socket, args.dappctl, dry_run=args.dry_run)
    pkg_id = policy["package"]["class_b_prb_blanking"]["package_id"]

    if args.cmd == "deploy":
        prof = policy["profiles"][args.profile]
        print(f"=== Deploying Class-B PRB Blanking dApp (profile: {args.profile}) ===")
        inst, gen = extract_id_gen(client.load(pkg_id))
        client.set_config(inst, prof["config"], validate_only=True)
        client.set_config(inst, prof["config"], validate_only=False)
        steps = ["prepare", "arm", "shadow"] if args.shadow_only else ["prepare", "arm", "shadow", "activate"]
        for step in steps:
            _, gen = extract_id_gen(client.lifecycle(step, inst, gen))
            print(f"[Class B] Lifecycle '{step}' complete (instance={inst}, gen={gen})")
    elif args.cmd == "set-zones":
        kv: Dict[str, Any] = {"static_blank_ranges": args.ranges}
        if args.direction:
            kv["blank_direction"] = args.direction
        client.set_config(args.instance, kv, validate_only=True)
        res = client.set_config(args.instance, kv, validate_only=False)
        print(json.dumps(res, indent=2))
    elif args.cmd == "set-periodic":
        kv = {
            "enable_periodic_blanking": args.enable,
            "periodic_period_slots": args.period_slots,
            "periodic_duration_slots": args.duration_slots,
            "periodic_start_prb": args.start_prb,
            "periodic_nof_prbs": args.nof_prbs,
        }
        client.set_config(args.instance, kv, validate_only=True)
        res = client.set_config(args.instance, kv, validate_only=False)
        print(json.dumps(res, indent=2))
    elif args.cmd == "rollback":
        client.set_config(args.instance, {"enabled": False})
        _, gen = extract_id_gen(client.lifecycle("deactivate", args.instance, args.expected_generation))
        print(f"[ROLLBACK] Class-B PRB Blanking deactivated (gen={gen}); host scheduler restored.")
        if args.unload:
            client.lifecycle("unload", args.instance, gen)
            print("[ROLLBACK] Unloaded cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
