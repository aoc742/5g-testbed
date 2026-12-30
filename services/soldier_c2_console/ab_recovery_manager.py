"""Immutable A/B Rollback & Autonomous Watchdog Recovery Manager.

Requirement: MOB-OPS-003
Manages persistent atomic JSON boot state across immutable slots `slot_a` and
`slot_b`, verifying consecutive healthy probes across critical tactical 5G
subsystems (`ocucp`, `ocuup`, `odu`, `pace`, `mesh`) before committing an
updated slot, and executing deterministic automatic rollback to `last_good_slot`
on repeated boot crashes/brownouts or sustained watchdog probe failures.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

logger = logging.getLogger("ocudu.mobile.ab_recovery")

VALID_SLOTS = ("slot_a", "slot_b")
DEFAULT_REQUIRED_SUBSYSTEMS = ("ocucp", "ocuup", "odu", "pace", "mesh")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _other_slot(slot: str) -> str:
    if slot == "slot_a":
        return "slot_b"
    if slot == "slot_b":
        return "slot_a"
    raise ValueError(f"Invalid A/B slot {slot!r}; expected one of {VALID_SLOTS}")


@dataclass
class SlotInfo:
    """Metadata describing an immutable OS/RAN image installed in an A/B slot."""

    slot: str
    version: str
    image_sha256: str = ""
    status: str = "healthy"  # healthy | trial | failed | empty
    staged_at_utc: str | None = None
    committed_at_utc: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "version": self.version,
            "image_sha256": self.image_sha256,
            "status": self.status,
            "staged_at_utc": self.staged_at_utc,
            "committed_at_utc": self.committed_at_utc,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SlotInfo":
        return cls(
            slot=str(data["slot"]),
            version=str(data.get("version", "")),
            image_sha256=str(data.get("image_sha256", "")),
            status=str(data.get("status", "empty")),
            staged_at_utc=data.get("staged_at_utc"),
            committed_at_utc=data.get("committed_at_utc"),
            metadata=dict(data.get("metadata", {})),
        )


@dataclass
class ABBootState:
    """Persistent A/B boot & watchdog recovery state."""

    active_slot: str = "slot_a"
    standby_slot: str = "slot_b"
    last_good_slot: str = "slot_a"
    boot_attempts: int = 0
    max_failed_boots: int = 3
    healthy_probes_required: int = 3
    consecutive_healthy_probes: int = 0
    consecutive_unhealthy_probes: int = 0
    committed: bool = True
    rollback_count: int = 0
    last_event: str = "initialized"
    updated_at_utc: str = field(default_factory=_utc_now)
    slots: dict[str, SlotInfo] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_slot": self.active_slot,
            "standby_slot": self.standby_slot,
            "last_good_slot": self.last_good_slot,
            "boot_attempts": self.boot_attempts,
            "max_failed_boots": self.max_failed_boots,
            "healthy_probes_required": self.healthy_probes_required,
            "consecutive_healthy_probes": self.consecutive_healthy_probes,
            "consecutive_unhealthy_probes": self.consecutive_unhealthy_probes,
            "committed": self.committed,
            "rollback_count": self.rollback_count,
            "last_event": self.last_event,
            "updated_at_utc": self.updated_at_utc,
            "slots": {k: v.to_dict() for k, v in self.slots.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ABBootState":
        slots = {
            k: SlotInfo.from_dict(v)
            for k, v in dict(data.get("slots", {})).items()
        }
        return cls(
            active_slot=str(data.get("active_slot", "slot_a")),
            standby_slot=str(data.get("standby_slot", "slot_b")),
            last_good_slot=str(data.get("last_good_slot", "slot_a")),
            boot_attempts=int(data.get("boot_attempts", 0)),
            max_failed_boots=int(data.get("max_failed_boots", 3)),
            healthy_probes_required=int(data.get("healthy_probes_required", 3)),
            consecutive_healthy_probes=int(data.get("consecutive_healthy_probes", 0)),
            consecutive_unhealthy_probes=int(data.get("consecutive_unhealthy_probes", 0)),
            committed=bool(data.get("committed", True)),
            rollback_count=int(data.get("rollback_count", 0)),
            last_event=str(data.get("last_event", "loaded")),
            updated_at_utc=str(data.get("updated_at_utc", _utc_now())),
            slots=slots,
        )


@dataclass(frozen=True)
class RecoveryDecision:
    """Deterministic outcome returned from boot and health probe evaluations."""

    action: str  # continue | commit | rollback | alert
    active_slot: str
    last_good_slot: str
    committed: bool
    boot_attempts: int
    rollback_triggered: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "active_slot": self.active_slot,
            "last_good_slot": self.last_good_slot,
            "committed": self.committed,
            "boot_attempts": self.boot_attempts,
            "rollback_triggered": self.rollback_triggered,
            "detail": self.detail,
        }


class ABRecoveryManager:
    """Manages immutable A/B slot transitions, watchdog commit, and deterministic rollback."""

    def __init__(
        self,
        state_path: str | Path,
        *,
        audit_log_path: str | Path | None = None,
        max_failed_boots: int = 3,
        healthy_probes_required: int = 3,
        required_subsystems: Sequence[str] = DEFAULT_REQUIRED_SUBSYSTEMS,
        initial_version: str = "1.0.0-baseline",
        enabled: bool = True,
    ) -> None:
        if max_failed_boots < 1:
            raise ValueError("max_failed_boots must be >= 1")
        if healthy_probes_required < 1:
            raise ValueError("healthy_probes_required must be >= 1")

        self.enabled = bool(enabled)
        self.state_path = Path(state_path)
        self.audit_log_path = (
            Path(audit_log_path)
            if audit_log_path is not None
            else self.state_path.with_name(self.state_path.stem + "_audit.jsonl")
        )
        self.required_subsystems = tuple(required_subsystems)
        self.audit_records: list[dict[str, Any]] = []

        if self.state_path.exists():
            self.state = self._load_state()
            self._load_audit_log()
        else:
            now = _utc_now()
            self.state = ABBootState(
                active_slot="slot_a",
                standby_slot="slot_b",
                last_good_slot="slot_a",
                boot_attempts=0,
                max_failed_boots=int(max_failed_boots),
                healthy_probes_required=int(healthy_probes_required),
                consecutive_healthy_probes=0,
                consecutive_unhealthy_probes=0,
                committed=True,
                rollback_count=0,
                last_event="initialized",
                updated_at_utc=now,
                slots={
                    "slot_a": SlotInfo(
                        slot="slot_a",
                        version=initial_version,
                        status="healthy",
                        staged_at_utc=now,
                        committed_at_utc=now,
                    ),
                    "slot_b": SlotInfo(
                        slot="slot_b",
                        version="",
                        status="empty",
                    ),
                },
            )
            self._persist_state()
            self._emit_audit(
                "ab_state_initialized",
                detail=f"Initialized slot_a with baseline version {initial_version}",
            )

    def _load_state(self) -> ABBootState:
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        return ABBootState.from_dict(raw)

    def _load_audit_log(self) -> None:
        if not self.audit_log_path.exists():
            return
        records: list[dict[str, Any]] = []
        for line in self.audit_log_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        self.audit_records = records

    def _persist_state(self) -> None:
        self.state.updated_at_utc = _utc_now()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        payload = json.dumps(self.state.to_dict(), indent=2, sort_keys=True) + "\n"
        tmp.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(tmp, self.state_path)

    def _emit_audit(self, event: str, *, detail: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        record: dict[str, Any] = {
            "event": event,
            "ts_utc": _utc_now(),
            "active_slot": self.state.active_slot,
            "standby_slot": self.state.standby_slot,
            "last_good_slot": self.state.last_good_slot,
            "active_version": self.state.slots[self.state.active_slot].version,
            "boot_attempts": self.state.boot_attempts,
            "max_failed_boots": self.state.max_failed_boots,
            "committed": self.state.committed,
            "rollback_count": self.state.rollback_count,
            "detail": detail,
        }
        if extra:
            record.update(extra)

        self.audit_records.append(record)
        self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_log_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        logger.info(json.dumps(record, sort_keys=True))
        return record

    def stage_update(
        self,
        version: str,
        *,
        image_sha256: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Stage a new immutable image into standby_slot and activate it as uncommitted trial."""
        if not version or not version.strip():
            raise ValueError("Staged update version must be non-empty")

        target_slot = self.state.standby_slot
        previous_slot = self.state.active_slot
        now = _utc_now()

        self.state.slots[target_slot] = SlotInfo(
            slot=target_slot,
            version=version.strip(),
            image_sha256=image_sha256,
            status="trial",
            staged_at_utc=now,
            committed_at_utc=None,
            metadata=dict(metadata or {}),
        )
        self.state.active_slot = target_slot
        self.state.standby_slot = previous_slot
        self.state.committed = False
        self.state.boot_attempts = 0
        self.state.consecutive_healthy_probes = 0
        self.state.consecutive_unhealthy_probes = 0
        self.state.last_event = "update_staged"
        self._persist_state()

        self._emit_audit(
            "slot_update_staged",
            detail=f"Staged version {version.strip()} into {target_slot} (fallback={self.state.last_good_slot})",
            extra={"staged_slot": target_slot, "staged_version": version.strip()},
        )
        return self.state.to_dict()

    def _execute_rollback(self, reason: str) -> RecoveryDecision:
        failed_slot = self.state.active_slot
        failed_version = self.state.slots[failed_slot].version
        rollback_target = self.state.last_good_slot

        self.state.slots[failed_slot].status = "failed"
        self.state.active_slot = rollback_target
        self.state.standby_slot = _other_slot(rollback_target)
        self.state.slots[rollback_target].status = "healthy"
        self.state.committed = True
        self.state.boot_attempts = 0
        self.state.consecutive_healthy_probes = 0
        self.state.consecutive_unhealthy_probes = 0
        self.state.rollback_count += 1
        self.state.last_event = "automatic_rollback"
        self._persist_state()

        detail = (
            f"Automatic rollback from {failed_slot} ({failed_version}) "
            f"to last_good_slot={rollback_target} ({self.state.slots[rollback_target].version}): {reason}"
        )
        self._emit_audit(
            "automatic_rollback",
            detail=detail,
            extra={
                "failed_slot": failed_slot,
                "failed_version": failed_version,
                "rollback_target": rollback_target,
                "reason": reason,
            },
        )
        return RecoveryDecision(
            action="rollback",
            active_slot=self.state.active_slot,
            last_good_slot=self.state.last_good_slot,
            committed=self.state.committed,
            boot_attempts=self.state.boot_attempts,
            rollback_triggered=True,
            detail=detail,
        )

    def on_boot(self) -> RecoveryDecision:
        """Early-boot hook called before launching RAN services.

        If the active slot is uncommitted:
          - If prior uncommitted boot_attempts already reached `max_failed_boots`,
            deterministically rolls back to `last_good_slot` before booting the bad image again.
          - Otherwise increments `boot_attempts`, resets runtime probe counters, and continues trial boot.
        """
        self.state.consecutive_healthy_probes = 0
        self.state.consecutive_unhealthy_probes = 0

        if self.state.committed:
            self.state.last_event = "committed_boot"
            self._persist_state()
            detail = f"Booting committed slot {self.state.active_slot} ({self.state.slots[self.state.active_slot].version})"
            self._emit_audit("slot_boot_committed", detail=detail)
            return RecoveryDecision(
                action="continue",
                active_slot=self.state.active_slot,
                last_good_slot=self.state.last_good_slot,
                committed=True,
                boot_attempts=self.state.boot_attempts,
                rollback_triggered=False,
                detail=detail,
            )

        if self.state.boot_attempts >= self.state.max_failed_boots:
            return self._execute_rollback(
                f"uncommitted boot attempts reached max_failed_boots ({self.state.max_failed_boots})"
            )

        self.state.boot_attempts += 1
        self.state.last_event = "trial_boot"
        self._persist_state()
        detail = (
            f"Trial boot {self.state.boot_attempts}/{self.state.max_failed_boots} "
            f"on {self.state.active_slot} ({self.state.slots[self.state.active_slot].version})"
        )
        self._emit_audit("slot_boot_trial", detail=detail)
        return RecoveryDecision(
            action="continue",
            active_slot=self.state.active_slot,
            last_good_slot=self.state.last_good_slot,
            committed=False,
            boot_attempts=self.state.boot_attempts,
            rollback_triggered=False,
            detail=detail,
        )

    def record_health_check(
        self,
        healthy: bool,
        detail: str = "",
        *,
        subsystems: Mapping[str, bool] | None = None,
    ) -> RecoveryDecision:
        """Record a watchdog health probe across `ocucp`/`ocuup`/`odu`/`pace`/`mesh`.

        - If `subsystems` is provided, every required subsystem must report True
          for the probe to be considered healthy (fail-closed).
        - After `healthy_probes_required` consecutive healthy probes on an
          uncommitted slot, commits `active_slot` as the new `last_good_slot`.
        - After `max_failed_boots` consecutive unhealthy probes on an uncommitted
          slot, executes deterministic automatic rollback to `last_good_slot`.
        """
        if not self.enabled:
            return RecoveryDecision(
                action="continue",
                active_slot=self.state.active_slot,
                last_good_slot=self.state.last_good_slot,
                committed=self.state.committed,
                boot_attempts=self.state.boot_attempts,
                rollback_triggered=False,
                detail="ab_recovery_disabled_in_config",
            )

        failed_subsystems: list[str] = []
        effective_healthy = bool(healthy)
        if subsystems is not None:
            for name in self.required_subsystems:
                if not bool(subsystems.get(name, False)):
                    failed_subsystems.append(name)
            if failed_subsystems:
                effective_healthy = False

        probe_detail = detail or (
            "all required subsystems healthy"
            if effective_healthy
            else f"unhealthy subsystems: {', '.join(failed_subsystems) or 'unspecified'}"
        )

        if effective_healthy:
            self.state.consecutive_healthy_probes += 1
            self.state.consecutive_unhealthy_probes = 0

            if (
                not self.state.committed
                and self.state.consecutive_healthy_probes >= self.state.healthy_probes_required
            ):
                now = _utc_now()
                self.state.committed = True
                self.state.last_good_slot = self.state.active_slot
                self.state.boot_attempts = 0
                self.state.slots[self.state.active_slot].status = "healthy"
                self.state.slots[self.state.active_slot].committed_at_utc = now
                self.state.last_event = "slot_committed"
                self._persist_state()
                commit_msg = (
                    f"Committed {self.state.active_slot} "
                    f"({self.state.slots[self.state.active_slot].version}) after "
                    f"{self.state.consecutive_healthy_probes} consecutive healthy probes"
                )
                self._emit_audit(
                    "slot_committed",
                    detail=commit_msg,
                    extra={"subsystems": dict(subsystems) if subsystems else {}},
                )
                return RecoveryDecision(
                    action="commit",
                    active_slot=self.state.active_slot,
                    last_good_slot=self.state.last_good_slot,
                    committed=True,
                    boot_attempts=0,
                    rollback_triggered=False,
                    detail=commit_msg,
                )

            self.state.last_event = "health_probe_ok"
            self._persist_state()
            self._emit_audit(
                "watchdog_probe_healthy",
                detail=probe_detail,
                extra={
                    "consecutive_healthy_probes": self.state.consecutive_healthy_probes,
                    "subsystems": dict(subsystems) if subsystems else {},
                },
            )
            return RecoveryDecision(
                action="continue",
                active_slot=self.state.active_slot,
                last_good_slot=self.state.last_good_slot,
                committed=self.state.committed,
                boot_attempts=self.state.boot_attempts,
                rollback_triggered=False,
                detail=probe_detail,
            )

        # Unhealthy probe path
        self.state.consecutive_unhealthy_probes += 1
        self.state.consecutive_healthy_probes = 0
        self.state.last_event = "health_probe_failed"
        self._persist_state()

        self._emit_audit(
            "watchdog_probe_unhealthy",
            detail=probe_detail,
            extra={
                "consecutive_unhealthy_probes": self.state.consecutive_unhealthy_probes,
                "failed_subsystems": failed_subsystems,
                "subsystems": dict(subsystems) if subsystems else {},
            },
        )

        if self.state.consecutive_unhealthy_probes >= self.state.max_failed_boots:
            if not self.state.committed and self.state.last_good_slot != self.state.active_slot:
                return self._execute_rollback(
                    f"{self.state.consecutive_unhealthy_probes} consecutive unhealthy watchdog probes ({probe_detail})"
                )
            # If already committed, rollback to standby only if standby holds a known-healthy image.
            standby_info = self.state.slots.get(self.state.standby_slot)
            if standby_info is not None and standby_info.status == "healthy" and standby_info.version:
                self.state.last_good_slot = self.state.standby_slot
                return self._execute_rollback(
                    f"committed slot failed {self.state.consecutive_unhealthy_probes} consecutive watchdog probes ({probe_detail})"
                )
            return RecoveryDecision(
                action="alert",
                active_slot=self.state.active_slot,
                last_good_slot=self.state.last_good_slot,
                committed=self.state.committed,
                boot_attempts=self.state.boot_attempts,
                rollback_triggered=False,
                detail=f"Watchdog threshold reached on {self.state.active_slot}, no healthy standby slot available: {probe_detail}",
            )

        return RecoveryDecision(
            action="continue",
            active_slot=self.state.active_slot,
            last_good_slot=self.state.last_good_slot,
            committed=self.state.committed,
            boot_attempts=self.state.boot_attempts,
            rollback_triggered=False,
            detail=probe_detail,
        )

    def status_dict(self) -> dict[str, Any]:
        return {
            **self.state.to_dict(),
            "required_subsystems": list(self.required_subsystems),
            "audit_records_count": len(self.audit_records),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ab-recovery-manager",
        description="OCUDU Tactical 5G Immutable A/B Rollback & Watchdog Recovery Manager (MOB-OPS-003)",
    )
    parser.add_argument("--state-file", required=True, help="Persistent JSON A/B boot state path")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show current A/B slot state")

    p_stage = sub.add_parser("stage", help="Stage a new immutable image version into standby slot")
    p_stage.add_argument("--version", required=True, help="Version tag for the staged image")
    p_stage.add_argument("--sha256", default="", help="Optional image SHA-256 digest")

    sub.add_parser("boot", help="Run early-boot hook (increments attempts or rolls back)")

    p_probe = sub.add_parser("probe", help="Record a watchdog health probe")
    p_probe.add_argument("--healthy", choices=("true", "false"), required=True)
    p_probe.add_argument("--detail", default="")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    mgr = ABRecoveryManager(args.state_file)

    if args.command == "status":
        print(json.dumps(mgr.status_dict(), indent=2))
        return 0
    if args.command == "stage":
        state = mgr.stage_update(args.version, image_sha256=args.sha256)
        print(json.dumps(state, indent=2))
        return 0
    if args.command == "boot":
        decision = mgr.on_boot()
        print(json.dumps(decision.to_dict(), indent=2))
        return 0
    if args.command == "probe":
        decision = mgr.record_health_check(args.healthy == "true", detail=args.detail)
        print(json.dumps(decision.to_dict(), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
