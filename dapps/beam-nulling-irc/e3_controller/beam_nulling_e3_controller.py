#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause-Clear
"""
Commercial E3 Operations Controller for OCUDU Beam Nulling & Interference Cancellation dApps.

Wraps DeepSig's OCUDU E3 management surface (`ocudu-dappctl` / `ocudu_dappctl.py` over local
AF_UNIX APER socket) to provide:
  - One-command staged lifecycle rollout: load -> prepare -> arm -> shadow -> activate
  - Atomic policy preset application with dry-run pre-validation & generation CAS
  - Live algorithm mode hot-swap (hybrid_fcme_fast_mvdr <-> fast_mvdr <-> fcme_excision <-> conventional_mmse)
  - Continuous health, circuit-breaker, and incident monitoring
  - Instant zero-drop rollback to OCUDU's conventional PHY path (`enabled=false` or `deactivate`)
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


DEFAULT_SOCKET = "/run/ocudu/dapp-management.sock"
DEFAULT_POLICY = Path(__file__).resolve().parents[3] / "configs" / "dapp" / "beam_nulling_policy.yaml"


class DappCtlClient:
    """Thin typed wrapper around OCUDU's ocudu-dappctl CLI."""

    def __init__(self, socket_path: str, dappctl_bin: Optional[str] = None, timeout_ms: int = 3000, dry_run: bool = False):
        self.socket_path = socket_path
        self.timeout_ms = timeout_ms
        self.dry_run = dry_run
        self.dappctl_bin = dappctl_bin or shutil.which("ocudu-dappctl") or "/opt/ocudu/bin/ocudu-dappctl"

    def _run(self, args: List[str]) -> Dict[str, Any]:
        cmd = [self.dappctl_bin, "--socket", self.socket_path, "--timeout-ms", str(self.timeout_ms), *args]
        if self.dry_run:
            print(f"[DRY-RUN] {' '.join(cmd)}")
            return {"status": "dry_run", "command": cmd, "instanceId": "dry-run-inst-1", "instanceGeneration": 1}

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ocudu-dappctl failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        out = proc.stdout.strip()
        try:
            return json.loads(out) if out else {}
        except json.JSONDecodeError:
            return {"raw": out}

    def inventory(self) -> Dict[str, Any]:
        return self._run(["inventory"])

    def load(self, package_id: str, placement: str = "in-process", backend: str = "cpu") -> Dict[str, Any]:
        return self._run(["load", "--package", package_id, "--placement", placement, "--backend", backend])

    def lifecycle(self, action: str, instance_id: str, expected_gen: int, timeout_us: int = 5_000_000) -> Dict[str, Any]:
        return self._run([
            "lifecycle", action,
            "--instance", instance_id,
            "--expected-generation", str(expected_gen),
            "--timeout-us", str(timeout_us),
        ])

    def set_config(self, instance_id: str, kv_pairs: Dict[str, Any], validate_only: bool = False) -> Dict[str, Any]:
        args = ["set-config", "--instance", instance_id]
        if validate_only:
            args.append("--dry-run")
        for k, v in kv_pairs.items():
            val_str = str(v).lower() if isinstance(v, bool) else str(v)
            args.extend(["--set", f"{k}={val_str}"])
        return self._run(args)

    def metrics(self, instance_id: str) -> Dict[str, Any]:
        return self._run(["metrics", "--instance", instance_id])

    def incidents(self, instance_id: str) -> Dict[str, Any]:
        return self._run(["incidents", "--instance", instance_id])


def extract_id_and_gen(resp: Dict[str, Any]) -> tuple[str, int]:
    inst = resp.get("instanceId") or resp.get("instance_id") or "unknown"
    gen = int(resp.get("instanceGeneration") or resp.get("instance_generation") or 1)
    return str(inst), gen


def cmd_deploy(client: DappCtlClient, policy: Dict[str, Any], profile_name: str, shadow_only: bool) -> None:
    if profile_name not in policy["profiles"]:
        raise ValueError(f"Unknown profile '{profile_name}'. Available: {list(policy['profiles'].keys())}")

    profile = policy["profiles"][profile_name]
    pkg_a = policy["package"]["class_a_equalizer"]
    pkg_c = policy["package"]["class_c_spectrum"]

    print(f"=== Deploying Beam Nulling & IRC dApp Suite (profile: {profile_name}) ===")
    print(f"    {profile['description']}")

    # 1. Load & walk Class A Equalizer dApp
    resp = client.load(pkg_a["package_id"], pkg_a["placement"], pkg_a["backend"])
    inst_a, gen_a = extract_id_and_gen(resp)
    print(f"[Class A] Loaded instance={inst_a} gen={gen_a}")

    # Validate & apply config BEFORE activation (shadow safety gate)
    client.set_config(inst_a, profile["class_a"], validate_only=True)
    client.set_config(inst_a, profile["class_a"], validate_only=False)
    print(f"[Class A] Applied profile '{profile_name}' ({profile['class_a']['algorithm_mode']})")

    steps = ["prepare", "arm", "shadow"] if shadow_only else ["prepare", "arm", "shadow", "activate"]
    for step in steps:
        r = client.lifecycle(step, inst_a, gen_a)
        _, gen_a = extract_id_and_gen(r)
        print(f"[Class A] Lifecycle '{step}' complete (gen={gen_a})")

    # 2. Load & walk Class C Spectrum Guardian dApp
    if profile["class_c"].get("enabled", True):
        resp_c = client.load(pkg_c["package_id"], pkg_c["placement"], pkg_c["backend"])
        inst_c, gen_c = extract_id_and_gen(resp_c)
        client.set_config(inst_c, profile["class_c"], validate_only=True)
        client.set_config(inst_c, profile["class_c"], validate_only=False)
        for step in steps:
            r = client.lifecycle(step, inst_c, gen_c)
            _, gen_c = extract_id_and_gen(r)
        print(f"[Class C] Spectrum Guardian active (instance={inst_c}, gen={gen_c})")


def cmd_hotswap(client: DappCtlClient, instance_id: str, mode: str, shrinkage: Optional[str]) -> None:
    payload: Dict[str, Any] = {"algorithm_mode": mode}
    if shrinkage:
        payload["shrinkage_mode"] = shrinkage
    print(f"[E3 Hot-Swap] Validating {payload} on instance={instance_id}...")
    client.set_config(instance_id, payload, validate_only=True)
    print(f"[E3 Hot-Swap] Committing live config update (zero cell downtime)...")
    res = client.set_config(instance_id, payload, validate_only=False)
    print(json.dumps(res, indent=2))


def cmd_rollback(client: DappCtlClient, instance_id: str, expected_gen: int, unload: bool) -> None:
    print(f"[ROLLBACK] Bypassing dApp instance={instance_id} -> OCUDU conventional PHY...")
    client.set_config(instance_id, {"enabled": False})
    r = client.lifecycle("deactivate", instance_id, expected_gen)
    _, gen = extract_id_and_gen(r)
    print(f"[ROLLBACK] Deactivated (gen={gen}). Conventional PHY active with zero drop.")
    if unload:
        client.lifecycle("unload", instance_id, gen)
        print("[ROLLBACK] Unloaded cleanly after quiescence.")


def cmd_watch(client: DappCtlClient, instance_id: str, interval_s: float, count: int) -> None:
    i = 0
    while count <= 0 or i < count:
        m = client.metrics(instance_id)
        inc = client.incidents(instance_id)
        print(f"[{time.strftime('%H:%M:%S')}] metrics={json.dumps(m)} incidents={json.dumps(inc)}")
        i += 1
        if count <= 0 or i < count:
            time.sleep(interval_s)


def main() -> int:
    parser = argparse.ArgumentParser(description="OCUDU Beam Nulling & IRC dApp E3 Controller")
    parser.add_argument("--socket", default=os.environ.get("OCUDU_DAPP_E3_SOCKET", DEFAULT_SOCKET),
                        help="Local E3 APER management AF_UNIX socket")
    parser.add_argument("--dappctl", default=None, help="Path to ocudu-dappctl binary")
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY, help="Path to beam_nulling_policy.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Print E3 commands without contacting a live DU")

    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list-profiles", help="List available commercial deployment policy profiles")
    sub.add_parser("inventory", help="Query DU dApp catalog & running instances")

    p_dep = sub.add_parser("deploy", help="Staged load -> config -> prepare -> arm -> shadow -> activate")
    p_dep.add_argument("--profile", default="commercial_macro_4rx", help="Policy preset name")
    p_dep.add_argument("--shadow-only", action="store_true", help="Stop at SHADOW state for canary inspection")

    p_swap = sub.add_parser("hotswap", help="Hot-swap algorithm mode live without restarting DU")
    p_swap.add_argument("--instance", required=True, help="Class-A instance ID")
    p_swap.add_argument("--mode", required=True,
                        choices=["hybrid_fcme_fast_mvdr", "fast_mvdr", "fcme_excision", "conventional_mmse"])
    p_swap.add_argument("--shrinkage", default=None, choices=["oas", "fixed", "none"])

    p_rb = sub.add_parser("rollback", help="Instant safe rollback to conventional OCUDU PHY")
    p_rb.add_argument("--instance", required=True)
    p_rb.add_argument("--expected-generation", type=int, required=True)
    p_rb.add_argument("--unload", action="store_true")

    p_w = sub.add_parser("watch", help="Stream E3 metrics and incidents")
    p_w.add_argument("--instance", required=True)
    p_w.add_argument("--interval", type=float, default=1.0)
    p_w.add_argument("--count", type=int, default=10)

    args = parser.parse_args()
    policy = yaml.safe_load(args.policy.read_text(encoding="utf-8"))

    if args.cmd == "list-profiles":
        for name, p in policy["profiles"].items():
            ca = p["class_a"]
            print(f"  {name:28s} | mode={ca['algorithm_mode']:22s} | prg={ca['prg_size_prbs']:2d} | {p['description']}")
        return 0

    client = DappCtlClient(args.socket, args.dappctl, dry_run=args.dry_run)
    if args.cmd == "inventory":
        print(json.dumps(client.inventory(), indent=2))
    elif args.cmd == "deploy":
        cmd_deploy(client, policy, args.profile, args.shadow_only)
    elif args.cmd == "hotswap":
        cmd_hotswap(client, args.instance, args.mode, args.shrinkage)
    elif args.cmd == "rollback":
        cmd_rollback(client, args.instance, args.expected_generation, args.unload)
    elif args.cmd == "watch":
        cmd_watch(client, args.instance, args.interval, args.count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
