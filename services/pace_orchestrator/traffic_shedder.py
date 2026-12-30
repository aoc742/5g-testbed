"""Application-Aware Priority Traffic Shedding & Linux TC/DSCP Policy Engine (MOB-PACE-002)."""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

from .models import PaceTier, get_json_logger, validate_interface_name

logger = get_json_logger("pace.traffic_shedder")


class TrafficClass(str, Enum):
    """Tactical DiffServ traffic classes ordered from highest to lowest priority."""

    EF = "EF"      # DSCP 46: Fires, C2, VoNR/Emergency, Compressed Emergency CoT
    AF41 = "AF41"  # DSCP 34: MCPTT Tactical Voice, ATAK CoT SA
    AF21 = "AF21"  # DSCP 18: Standard-Definition (SD) ISR Video & Sensor Telemetry
    BE = "BE"      # DSCP 0:  High-Definition (HD) ISR Video & Bulk Synchronization


class AdmissionAction(str, Enum):
    """Traffic class enforcement disposition under the active PACE tier."""

    ADMIT = "ADMIT"
    THROTTLE = "THROTTLE"
    DROP = "DROP"


@dataclass(frozen=True)
class TrafficClassSpec:
    """Static DiffServ metadata and tactical port classification hints."""

    traffic_class: TrafficClass
    dscp: int
    htb_classid: str
    htb_prio: int
    description: str
    udp_ports: tuple[int, ...] = ()
    tcp_ports: tuple[int, ...] = ()

    @property
    def tos_hex(self) -> str:
        """IPv4 DS field byte (DSCP << 2, ECN bits zeroed)."""
        return f"0x{(self.dscp << 2):02x}"


TRAFFIC_CLASS_SPECS: dict[TrafficClass, TrafficClassSpec] = {
    TrafficClass.EF: TrafficClassSpec(
        traffic_class=TrafficClass.EF,
        dscp=46,
        htb_classid="1:10",
        htb_prio=1,
        description="Fires / C2 / Emergency VoNR / Compressed CoT Emergency Bursts",
        udp_ports=(5060, 5061, 49152, 8087),
        tcp_ports=(8089,),
    ),
    TrafficClass.AF41: TrafficClassSpec(
        traffic_class=TrafficClass.AF41,
        dscp=34,
        htb_classid="1:20",
        htb_prio=2,
        description="3GPP MCPTT Voice / RoIP & Standard ATAK CoT",
        udp_ports=(5004, 5005, 4242, 6969),
        tcp_ports=(8088,),
    ),
    TrafficClass.AF21: TrafficClassSpec(
        traffic_class=TrafficClass.AF21,
        dscp=18,
        htb_classid="1:30",
        htb_prio=3,
        description="SD ISR Full-Motion Video & Tactical Sensor Telemetry",
        udp_ports=(5600, 5601),
        tcp_ports=(8554,),
    ),
    TrafficClass.BE: TrafficClassSpec(
        traffic_class=TrafficClass.BE,
        dscp=0,
        htb_classid="1:40",
        htb_prio=4,
        description="HD ISR Video Streams & Bulk Data Replication",
        udp_ports=(5602,),
        tcp_ports=(443, 8443, 9000),
    ),
}

# Deterministic PACE Tier -> TrafficClass -> (AdmissionAction, rate_share, ceil_share)
# Guarantees:
#   P: All 4 classes ADMIT
#   A: EF/AF41/AF21 ADMIT; BE (HD ISR/Bulk) THROTTLE (capped strictly at 12%)
#   C: EF/AF41 ADMIT; AF21/BE (All ISR video & bulk) DROP
#   E: EF (Compressed CoT / Fires / Emergency bursts) ADMIT; AF41/AF21/BE DROP
PACE_SHEDDING_MATRIX: dict[
    PaceTier, dict[TrafficClass, tuple[AdmissionAction, float, float]]
] = {
    PaceTier.PRIMARY: {
        TrafficClass.EF: (AdmissionAction.ADMIT, 0.15, 1.00),
        TrafficClass.AF41: (AdmissionAction.ADMIT, 0.20, 1.00),
        TrafficClass.AF21: (AdmissionAction.ADMIT, 0.30, 1.00),
        TrafficClass.BE: (AdmissionAction.ADMIT, 0.35, 1.00),
    },
    PaceTier.ALTERNATE: {
        TrafficClass.EF: (AdmissionAction.ADMIT, 0.20, 1.00),
        TrafficClass.AF41: (AdmissionAction.ADMIT, 0.30, 1.00),
        TrafficClass.AF21: (AdmissionAction.ADMIT, 0.38, 0.88),
        TrafficClass.BE: (AdmissionAction.THROTTLE, 0.12, 0.12),
    },
    PaceTier.CONTINGENT: {
        TrafficClass.EF: (AdmissionAction.ADMIT, 0.45, 1.00),
        TrafficClass.AF41: (AdmissionAction.ADMIT, 0.55, 1.00),
        TrafficClass.AF21: (AdmissionAction.DROP, 0.0, 0.0),
        TrafficClass.BE: (AdmissionAction.DROP, 0.0, 0.0),
    },
    PaceTier.EMERGENCY: {
        TrafficClass.EF: (AdmissionAction.ADMIT, 1.00, 1.00),
        TrafficClass.AF41: (AdmissionAction.DROP, 0.0, 0.0),
        TrafficClass.AF21: (AdmissionAction.DROP, 0.0, 0.0),
        TrafficClass.BE: (AdmissionAction.DROP, 0.0, 0.0),
    },
}


@dataclass(frozen=True)
class TrafficClassPolicy:
    """Computed bandwidth budget and enforcement action for a single traffic class."""

    traffic_class: TrafficClass
    dscp: int
    tos_hex: str
    htb_classid: str
    priority: int
    action: AdmissionAction
    rate_kbps: int
    ceil_kbps: int
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "traffic_class": self.traffic_class.value,
            "dscp": self.dscp,
            "tos_hex": self.tos_hex,
            "htb_classid": self.htb_classid,
            "priority": self.priority,
            "action": self.action.value,
            "rate_kbps": self.rate_kbps,
            "ceil_kbps": self.ceil_kbps,
            "description": self.description,
        }


@dataclass(frozen=True)
class SheddingPlan:
    """Complete priority traffic-shedding policy & generated Linux tc/iptables rules."""

    tier: PaceTier
    interface: str
    total_bw_kbps: int
    admitted_bw_kbps: int
    policies: dict[TrafficClass, TrafficClassPolicy]
    tc_commands: tuple[tuple[str, ...], ...]
    iptables_commands: tuple[tuple[str, ...], ...]

    @property
    def admitted_classes(self) -> tuple[str, ...]:
        return tuple(
            tc.value
            for tc, pol in self.policies.items()
            if pol.action in (AdmissionAction.ADMIT, AdmissionAction.THROTTLE)
        )

    @property
    def throttled_classes(self) -> tuple[str, ...]:
        return tuple(
            tc.value
            for tc, pol in self.policies.items()
            if pol.action == AdmissionAction.THROTTLE
        )

    @property
    def shed_classes(self) -> tuple[str, ...]:
        return tuple(
            tc.value
            for tc, pol in self.policies.items()
            if pol.action == AdmissionAction.DROP
        )

    def all_commands(self) -> list[list[str]]:
        return [list(cmd) for cmd in self.tc_commands] + [
            list(cmd) for cmd in self.iptables_commands
        ]

    def shell_script(self) -> str:
        lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"# PACE Tier {self.tier.value} ({self.tier.label}) on {self.interface} "
            f"({self.total_bw_kbps} kbps)",
        ]
        for cmd in self.all_commands():
            lines.append(" ".join(shlex.quote(arg) for arg in cmd))
        return "\n".join(lines) + "\n"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "interface": self.interface,
            "total_bw_kbps": self.total_bw_kbps,
            "admitted_bw_kbps": self.admitted_bw_kbps,
            "admitted_classes": list(self.admitted_classes),
            "throttled_classes": list(self.throttled_classes),
            "shed_classes": list(self.shed_classes),
            "policies": {tc.value: pol.to_dict() for tc, pol in self.policies.items()},
            "tc_commands": [list(cmd) for cmd in self.tc_commands],
            "iptables_commands": [list(cmd) for cmd in self.iptables_commands],
        }


@dataclass(frozen=True)
class CommandExecutionRecord:
    """Result of executing (or dry-running) a single policy command."""

    command: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    executed: bool = False


@dataclass(frozen=True)
class ApplyResult:
    """Aggregated result of applying a SheddingPlan."""

    tier: PaceTier
    interface: str
    dry_run: bool
    success: bool
    records: tuple[CommandExecutionRecord, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "interface": self.interface,
            "dry_run": self.dry_run,
            "success": self.success,
            "commands_count": len(self.records),
            "records": [
                {
                    "command": list(r.command),
                    "returncode": r.returncode,
                    "executed": r.executed,
                    "stderr": r.stderr,
                }
                for r in self.records
            ],
        }


class TrafficShedder:
    """Generates and applies deterministic Linux tc/iptables QoS shedding policies."""

    CHAIN_MANGLE = "PACE_DSCP_MARK"
    CHAIN_FILTER = "PACE_SHED_DROP"

    def __init__(
        self,
        command_runner: Optional[Callable[[list[str]], subprocess.CompletedProcess[str]]] = None,
    ) -> None:
        self._runner = command_runner or self._default_runner

    @staticmethod
    def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=10.0,
        )

    def build_plan(
        self,
        tier: PaceTier,
        interface: str,
        total_bw_kbps: int,
    ) -> SheddingPlan:
        """Compute per-class bandwidth budgets and Linux tc/iptables commands."""
        iface = validate_interface_name(interface)
        if total_bw_kbps < 8:
            raise ValueError(f"total_bw_kbps must be >= 8 kbps, got {total_bw_kbps}")

        tier_matrix = PACE_SHEDDING_MATRIX[tier]
        policies: dict[TrafficClass, TrafficClassPolicy] = {}

        # Allocate integer kbps budgets cleanly so sum(rate_kbps) <= total_bw_kbps
        active_classes = [
            tc for tc, (act, _, _) in tier_matrix.items() if act != AdmissionAction.DROP
        ]
        allocated = 0
        raw_rates: dict[TrafficClass, int] = {}
        raw_ceils: dict[TrafficClass, int] = {}

        for tc, (action, rate_share, ceil_share) in tier_matrix.items():
            if action == AdmissionAction.DROP:
                raw_rates[tc] = 0
                raw_ceils[tc] = 0
                continue
            rate = max(1, int(total_bw_kbps * rate_share))
            ceil = max(rate, int(total_bw_kbps * ceil_share))
            if action == AdmissionAction.THROTTLE:
                ceil = rate  # Strict ceiling enforcement for throttled HD ISR/bulk
            raw_rates[tc] = rate
            raw_ceils[tc] = min(total_bw_kbps, ceil)
            allocated += rate

        # Reconcile rounding remainder against highest-priority active class (EF)
        if active_classes:
            delta = total_bw_kbps - allocated
            if delta != 0:
                lead = active_classes[0]
                adjusted = max(1, raw_rates[lead] + delta)
                raw_rates[lead] = adjusted
                raw_ceils[lead] = max(raw_ceils[lead], adjusted)
                raw_ceils[lead] = min(total_bw_kbps, raw_ceils[lead])

        for tc, (action, _, _) in tier_matrix.items():
            spec = TRAFFIC_CLASS_SPECS[tc]
            policies[tc] = TrafficClassPolicy(
                traffic_class=tc,
                dscp=spec.dscp,
                tos_hex=spec.tos_hex,
                htb_classid=spec.htb_classid,
                priority=spec.htb_prio,
                action=action,
                rate_kbps=raw_rates[tc],
                ceil_kbps=raw_ceils[tc],
                description=spec.description,
            )

        tc_commands = self._build_tc_commands(iface, total_bw_kbps, policies)
        iptables_commands = self._build_iptables_commands(iface, policies)
        admitted_bw = sum(
            pol.rate_kbps
            for pol in policies.values()
            if pol.action != AdmissionAction.DROP
        )

        return SheddingPlan(
            tier=tier,
            interface=iface,
            total_bw_kbps=total_bw_kbps,
            admitted_bw_kbps=admitted_bw,
            policies=policies,
            tc_commands=tuple(tuple(c) for c in tc_commands),
            iptables_commands=tuple(tuple(c) for c in iptables_commands),
        )

    def _build_tc_commands(
        self,
        interface: str,
        total_bw_kbps: int,
        policies: dict[TrafficClass, TrafficClassPolicy],
    ) -> list[list[str]]:
        # Determine lowest active classid for default HTB bucket
        default_minor = "40"
        for tc in (TrafficClass.BE, TrafficClass.AF21, TrafficClass.AF41, TrafficClass.EF):
            if policies[tc].action != AdmissionAction.DROP:
                default_minor = policies[tc].htb_classid.split(":")[1]
                break

        cmds: list[list[str]] = [
            ["tc", "qdisc", "del", "dev", interface, "root"],
            [
                "tc",
                "qdisc",
                "replace",
                "dev",
                interface,
                "root",
                "handle",
                "1:",
                "htb",
                "default",
                default_minor,
            ],
            [
                "tc",
                "class",
                "replace",
                "dev",
                interface,
                "parent",
                "1:",
                "classid",
                "1:1",
                "htb",
                "rate",
                f"{total_bw_kbps}kbit",
                "ceil",
                f"{total_bw_kbps}kbit",
            ],
        ]

        for tc in (TrafficClass.EF, TrafficClass.AF41, TrafficClass.AF21, TrafficClass.BE):
            pol = policies[tc]
            if pol.action == AdmissionAction.DROP:
                continue
            leaf_handle = f"{pol.htb_classid.split(':')[1]}:"
            cmds.append(
                [
                    "tc",
                    "class",
                    "replace",
                    "dev",
                    interface,
                    "parent",
                    "1:1",
                    "classid",
                    pol.htb_classid,
                    "htb",
                    "rate",
                    f"{pol.rate_kbps}kbit",
                    "ceil",
                    f"{pol.ceil_kbps}kbit",
                    "prio",
                    str(pol.priority),
                ]
            )
            cmds.append(
                [
                    "tc",
                    "qdisc",
                    "replace",
                    "dev",
                    interface,
                    "parent",
                    pol.htb_classid,
                    "handle",
                    leaf_handle,
                    "fq_codel",
                ]
            )
            cmds.append(
                [
                    "tc",
                    "filter",
                    "replace",
                    "dev",
                    interface,
                    "protocol",
                    "ip",
                    "parent",
                    "1:",
                    "prio",
                    str(pol.priority),
                    "u32",
                    "match",
                    "ip",
                    "dsfield",
                    pol.tos_hex,
                    "0xfc",
                    "flowid",
                    pol.htb_classid,
                ]
            )

        return cmds

    def _build_iptables_commands(
        self,
        interface: str,
        policies: dict[TrafficClass, TrafficClassPolicy],
    ) -> list[list[str]]:
        cmds: list[list[str]] = [
            # Ensure dedicated chains exist and are clean (idempotent reconciliation)
            ["iptables", "-t", "mangle", "-N", self.CHAIN_MANGLE],
            ["iptables", "-t", "mangle", "-F", self.CHAIN_MANGLE],
            ["iptables", "-t", "filter", "-N", self.CHAIN_FILTER],
            ["iptables", "-t", "filter", "-F", self.CHAIN_FILTER],
        ]

        # DSCP port-based marking in mangle chain for tactical application classes
        for tc in (TrafficClass.EF, TrafficClass.AF41, TrafficClass.AF21, TrafficClass.BE):
            spec = TRAFFIC_CLASS_SPECS[tc]
            for port in spec.udp_ports:
                cmds.append(
                    [
                        "iptables",
                        "-t",
                        "mangle",
                        "-A",
                        self.CHAIN_MANGLE,
                        "-o",
                        interface,
                        "-p",
                        "udp",
                        "--dport",
                        str(port),
                        "-j",
                        "DSCP",
                        "--set-dscp",
                        str(spec.dscp),
                    ]
                )
            for port in spec.tcp_ports:
                cmds.append(
                    [
                        "iptables",
                        "-t",
                        "mangle",
                        "-A",
                        self.CHAIN_MANGLE,
                        "-o",
                        interface,
                        "-p",
                        "tcp",
                        "--dport",
                        str(port),
                        "-j",
                        "DSCP",
                        "--set-dscp",
                        str(spec.dscp),
                    ]
                )

        # Shedding rules in filter chain: explicitly DROP any shed traffic class by DSCP
        for tc in (TrafficClass.EF, TrafficClass.AF41, TrafficClass.AF21, TrafficClass.BE):
            pol = policies[tc]
            if pol.action == AdmissionAction.DROP:
                cmds.append(
                    [
                        "iptables",
                        "-t",
                        "filter",
                        "-A",
                        self.CHAIN_FILTER,
                        "-o",
                        interface,
                        "-m",
                        "dscp",
                        "--dscp",
                        str(pol.dscp),
                        "-j",
                        "DROP",
                    ]
                )

        return cmds

    def apply(self, plan: SheddingPlan, dry_run: bool = True) -> ApplyResult:
        """Apply a SheddingPlan (or validate and log commands in dry_run mode)."""
        records: list[CommandExecutionRecord] = []
        all_ok = True

        for cmd in plan.all_commands():
            if dry_run:
                records.append(
                    CommandExecutionRecord(
                        command=tuple(cmd),
                        returncode=0,
                        stdout="",
                        stderr="",
                        executed=False,
                    )
                )
                continue

            proc = self._runner(cmd)
            # Tolerate non-fatal cleanup commands (e.g., tc qdisc del when no root exists,
            # or iptables -N when chain already exists)
            is_tolerant_prep = (
                (cmd[:3] == ["tc", "qdisc", "del"])
                or (len(cmd) >= 4 and cmd[0] == "iptables" and cmd[3] == "-N")
            )
            if proc.returncode != 0 and not is_tolerant_prep:
                all_ok = False
            records.append(
                CommandExecutionRecord(
                    command=tuple(cmd),
                    returncode=proc.returncode,
                    stdout=proc.stdout,
                    stderr=proc.stderr,
                    executed=True,
                )
            )

        logger.info(
            "Applied traffic shedding plan",
            extra={
                "extra_fields": {
                    "tier": plan.tier.value,
                    "interface": plan.interface,
                    "dry_run": dry_run,
                    "success": all_ok,
                    "admitted_classes": list(plan.admitted_classes),
                    "shed_classes": list(plan.shed_classes),
                    "commands": len(records),
                }
            },
        )
        return ApplyResult(
            tier=plan.tier,
            interface=plan.interface,
            dry_run=dry_run,
            success=all_ok,
            records=tuple(records),
        )
