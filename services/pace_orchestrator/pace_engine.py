"""Hysteresis-guarded Multi-Transport PACE State Machine & Orchestrator (MOB-PACE-001)."""

from __future__ import annotations

import datetime as dt
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Optional

from .link_prober import LinkProber
from .models import (
    DDIL_PROFILE_PRESETS,
    DdilProfileAction,
    LinkState,
    LinkTelemetry,
    PACE_ORDER,
    PacePlanConfig,
    PaceTier,
    PaceTransitionEvent,
    get_json_logger,
)
from .traffic_shedder import ApplyResult, SheddingPlan, TrafficShedder

logger = get_json_logger("pace.engine")


def _iso_utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class PaceEngine:
    """Automated Multi-Transport PACE Engine with hysteresis anti-flap, DDIL & CoT emission."""

    def __init__(
        self,
        config: PacePlanConfig,
        prober: Optional[LinkProber] = None,
        shedder: Optional[TrafficShedder] = None,
        initial_tier: PaceTier = PaceTier.PRIMARY,
        dry_run_shedding: bool = True,
        clock: Optional[Callable[[], float]] = None,
        wall_clock: Optional[Callable[[], float]] = None,
        on_transition: Optional[Callable[[PaceTransitionEvent], None]] = None,
    ) -> None:
        self._config = config
        self._prober = prober or LinkProber(config.transports)
        self._shedder = shedder or TrafficShedder()
        self._dry_run_shedding = dry_run_shedding
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._on_transition = on_transition

        self._lock = threading.RLock()
        self._active_tier: PaceTier = initial_tier
        self._override_tier: Optional[PaceTier] = None
        self._override_reason: Optional[str] = None
        self._override_operator: Optional[str] = None
        self._last_transition_mono: Optional[float] = None
        self._last_transition_wall: float = self._wall_clock()

        self._link_states: dict[PaceTier, LinkState] = {
            tier: LinkState(tier=tier) for tier in PACE_ORDER
        }
        self._transitions: list[PaceTransitionEvent] = []
        self._flaps_prevented: int = 0
        self._last_apply_result: Optional[ApplyResult] = None
        self._current_plan: SheddingPlan = self._compute_and_apply_shedding(initial_tier)

        self._stop_event = threading.Event()
        self._bg_thread: Optional[threading.Thread] = None

    @property
    def config(self) -> PacePlanConfig:
        return self._config

    @property
    def prober(self) -> LinkProber:
        return self._prober

    @property
    def shedder(self) -> TrafficShedder:
        return self._shedder

    @property
    def active_tier(self) -> PaceTier:
        with self._lock:
            return self._active_tier

    @property
    def effective_ddil_action(self) -> DdilProfileAction:
        with self._lock:
            profile = self._config.transports[self._active_tier].ddil_profile
            return DDIL_PROFILE_PRESETS[profile]

    @property
    def current_shedding_plan(self) -> SheddingPlan:
        with self._lock:
            return self._current_plan

    @property
    def transitions(self) -> list[PaceTransitionEvent]:
        with self._lock:
            return list(self._transitions)

    @property
    def flaps_prevented(self) -> int:
        with self._lock:
            return self._flaps_prevented

    def _compute_and_apply_shedding(self, tier: PaceTier) -> SheddingPlan:
        cfg = self._config.transports[tier]
        plan = self._shedder.build_plan(
            tier=tier,
            interface=cfg.interface,
            total_bw_kbps=cfg.nominal_bw_kbps,
        )
        if not self._config.traffic_shedding_enabled:
            self._last_apply_result = ApplyResult(
                tier=tier,
                interface=cfg.interface,
                dry_run=True,
                success=True,
                records=(),
            )
            return plan
        self._last_apply_result = self._shedder.apply(plan, dry_run=self._dry_run_shedding)
        return plan

    def _dwell_remaining_sec(self, now_mono: float) -> float:
        if self._last_transition_mono is None:
            return 0.0
        dwell = self._config.transports[self._active_tier].thresholds.dwell_sec
        elapsed = now_mono - self._last_transition_mono
        return max(0.0, dwell - elapsed)

    def _transition_to(
        self,
        new_tier: PaceTier,
        reason: str,
        now_mono: float,
        is_override: bool = False,
    ) -> PaceTransitionEvent:
        old_tier = self._active_tier
        self._active_tier = new_tier
        self._last_transition_mono = now_mono
        self._last_transition_wall = self._wall_clock()
        self._current_plan = self._compute_and_apply_shedding(new_tier)
        ddil_action = DDIL_PROFILE_PRESETS[self._config.transports[new_tier].ddil_profile]

        # Reset active tier degraded streak on entry so fresh hysteresis counts apply
        self._link_states[new_tier].degraded_streak = 0

        event = PaceTransitionEvent(
            timestamp=self._last_transition_wall,
            from_tier=old_tier,
            to_tier=new_tier,
            reason=reason,
            ddil_action=ddil_action,
            is_override=is_override,
            admitted_classes=self._current_plan.admitted_classes,
            shed_classes=self._current_plan.shed_classes,
        )
        self._transitions.append(event)
        logger.warning(
            "PACE tier transition executed",
            extra={
                "extra_fields": {
                    "node_id": self._config.node_id,
                    "from_tier": old_tier.value,
                    "to_tier": new_tier.value,
                    "reason": reason,
                    "is_override": is_override,
                    "ddil_profile": ddil_action.profile.value,
                    "admitted_classes": list(event.admitted_classes),
                    "shed_classes": list(event.shed_classes),
                }
            },
        )
        if self._on_transition is not None:
            self._on_transition(event)
        return event

    def step(self) -> Optional[PaceTransitionEvent]:
        """Run one live probe cycle across all transports and evaluate state transitions."""
        telemetry = self._prober.probe_all()
        return self.evaluate(telemetry)

    def evaluate(
        self, telemetry_by_tier: dict[PaceTier, LinkTelemetry]
    ) -> Optional[PaceTransitionEvent]:
        """Ingest a telemetry snapshot for PACE tiers and evaluate hysteresis-guarded transitions."""
        with self._lock:
            now_mono = self._clock()

            # 1. Update per-tier health & hysteresis streaks
            for tier in PACE_ORDER:
                sample = telemetry_by_tier.get(tier)
                if sample is None:
                    continue
                cfg = self._config.transports[tier]
                state = self._link_states[tier]
                is_healthy, violations = sample.evaluate_health(cfg.thresholds)

                prev_degraded = state.degraded_streak
                prev_healthy = state.healthy_streak

                state.last_telemetry = sample
                state.healthy = is_healthy
                state.violations = violations

                if is_healthy:
                    # Transient degradation recovered before triggering demotion -> flap prevented
                    if (
                        tier == self._active_tier
                        and 0 < prev_degraded < cfg.thresholds.demote_hysteresis
                    ):
                        self._flaps_prevented += 1
                    state.healthy_streak += 1
                    state.degraded_streak = 0
                else:
                    # Transient recovery failed before triggering promotion -> flap prevented
                    if (
                        tier.rank < self._active_tier.rank
                        and 0 < prev_healthy < cfg.thresholds.promote_hysteresis
                    ):
                        self._flaps_prevented += 1
                    state.degraded_streak += 1
                    state.healthy_streak = 0

            # 2. If PACE orchestrator is disabled via YAML or operator override is active,
            #    suppress automatic transitions while still recording telemetry.
            if not self._config.enabled or self._override_tier is not None:
                return None

            active = self._active_tier
            active_cfg = self._config.transports[active]
            active_state = self._link_states[active]
            dwell_rem = self._dwell_remaining_sec(now_mono)

            # 3. Check Promotion to a higher-priority healthy tier (P -> A -> C)
            for cand in PACE_ORDER:
                if cand.rank >= active.rank:
                    break
                cand_cfg = self._config.transports[cand]
                cand_state = self._link_states[cand]
                if (
                    cand_state.healthy
                    and cand_state.healthy_streak >= cand_cfg.thresholds.promote_hysteresis
                ):
                    if dwell_rem > 0.0:
                        self._flaps_prevented += 1
                        return None
                    return self._transition_to(
                        cand,
                        reason=(
                            f"promotion:{cand.value}_healthy_streak="
                            f"{cand_state.healthy_streak}"
                        ),
                        now_mono=now_mono,
                        is_override=False,
                    )

            # 4. Check Demotion if active tier has exceeded demote_hysteresis
            if active_state.degraded_streak >= active_cfg.thresholds.demote_hysteresis:
                if active == PaceTier.EMERGENCY:
                    # Already on last-resort Emergency tier
                    return None
                if dwell_rem > 0.0:
                    self._flaps_prevented += 1
                    return None

                target = self._select_demotion_target(active)
                violation_str = ",".join(active_state.violations) or "degraded"
                return self._transition_to(
                    target,
                    reason=(
                        f"demotion:{active.value}_degraded_streak="
                        f"{active_state.degraded_streak}({violation_str})"
                    ),
                    now_mono=now_mono,
                    is_override=False,
                )

            return None

    def _select_demotion_target(self, current: PaceTier) -> PaceTier:
        """Select highest-preference healthy lower tier, or fall back to EMERGENCY."""
        for cand in PACE_ORDER:
            if cand.rank <= current.rank:
                continue
            if self._link_states[cand].healthy:
                return cand
        return PaceTier.EMERGENCY

    def override_tier(
        self,
        tier: PaceTier | str,
        reason: str = "operator_manual_override",
        operator: str = "operator",
    ) -> PaceTransitionEvent:
        """Force the PACE engine to a specific tier until clear_override() is called."""
        target = PaceTier.parse(tier)
        with self._lock:
            now_mono = self._clock()
            self._override_tier = target
            self._override_reason = reason
            self._override_operator = operator
            return self._transition_to(
                target,
                reason=f"manual_override({operator}):{reason}",
                now_mono=now_mono,
                is_override=True,
            )

    def clear_override(self, operator: str = "operator") -> bool:
        """Release any active operator manual override and resume automated PACE control."""
        with self._lock:
            was_active = self._override_tier is not None
            self._override_tier = None
            self._override_reason = None
            self._override_operator = None
            if was_active:
                # Reset dwell timer so automated re-evaluation can restore promptly
                self._last_transition_mono = None
                logger.info(
                    "PACE manual override cleared",
                    extra={
                        "extra_fields": {
                            "node_id": self._config.node_id,
                            "operator": operator,
                            "active_tier": self._active_tier.value,
                        }
                    },
                )
            return was_active

    def render_cot_pace_badge(self, stale_sec: float = 60.0) -> str:
        """Render a valid TAK Cursor-on-Target (CoT v2.0) XML PACE status badge."""
        with self._lock:
            now_wall = self._wall_clock()
            tier = self._active_tier
            cfg = self._config.transports[tier]
            plan = self._current_plan
            ddil = DDIL_PROFILE_PRESETS[cfg.ddil_profile]

            event = ET.Element(
                "event",
                attrib={
                    "version": "2.0",
                    "uid": f"PACE-{self._config.node_id}",
                    "type": "a-f-G-U-C-I",
                    "how": "m-g",
                    "time": _iso_utc(now_wall),
                    "start": _iso_utc(now_wall),
                    "stale": _iso_utc(now_wall + stale_sec),
                },
            )
            ET.SubElement(
                event,
                "point",
                attrib={
                    "lat": f"{self._config.lat:.6f}",
                    "lon": f"{self._config.lon:.6f}",
                    "hae": f"{self._config.hae:.1f}",
                    "ce": "15.0",
                    "le": "15.0",
                },
            )
            detail = ET.SubElement(event, "detail")
            ET.SubElement(
                detail,
                "contact",
                attrib={"callsign": f"{self._config.callsign}[PACE:{tier.value}]"},
            )
            ET.SubElement(
                detail,
                "__group",
                attrib={
                    "name": {
                        PaceTier.PRIMARY: "Green",
                        PaceTier.ALTERNATE: "Cyan",
                        PaceTier.CONTINGENT: "Yellow",
                        PaceTier.EMERGENCY: "Red",
                    }[tier],
                    "role": "HQ",
                },
            )
            ET.SubElement(
                detail,
                "pace",
                attrib={
                    "tier": tier.value,
                    "label": tier.label,
                    "transport": cfg.name,
                    "interface": cfg.interface,
                    "ddil_profile": ddil.profile.value,
                    "override": "true" if self._override_tier is not None else "false",
                    "admitted_classes": ",".join(plan.admitted_classes),
                    "shed_classes": ",".join(plan.shed_classes),
                    "admitted_bw_kbps": str(plan.admitted_bw_kbps),
                },
            )
            remarks = ET.SubElement(detail, "remarks")
            remarks.text = (
                f"PACE={tier.value}({cfg.name}) DDIL={ddil.profile.value} "
                f"ADMIT=[{','.join(plan.admitted_classes)}] "
                f"SHED=[{','.join(plan.shed_classes) or 'NONE'}] "
                f"OVERRIDE={self._override_tier is not None}"
            )
            return ET.tostring(event, encoding="unicode", xml_declaration=False)

    def get_status(self) -> dict[str, Any]:
        """Return a complete JSON-serializable operational status snapshot."""
        with self._lock:
            now_mono = self._clock()
            cfg = self._config.transports[self._active_tier]
            ddil = DDIL_PROFILE_PRESETS[cfg.ddil_profile]
            return {
                "node_id": self._config.node_id,
                "callsign": self._config.callsign,
                "active_tier": self._active_tier.value,
                "active_tier_label": self._active_tier.label,
                "active_transport": cfg.name,
                "active_interface": cfg.interface,
                "effective_ddil_profile": ddil.profile.value,
                "ddil_action": ddil.to_dict(),
                "override_active": self._override_tier is not None,
                "override_tier": self._override_tier.value if self._override_tier else None,
                "override_reason": self._override_reason,
                "override_operator": self._override_operator,
                "dwell_remaining_sec": round(self._dwell_remaining_sec(now_mono), 3),
                "transitions_total": len(self._transitions),
                "flaps_prevented": self._flaps_prevented,
                "link_states": {
                    t.value: self._link_states[t].to_dict() for t in PACE_ORDER
                },
                "shedding_plan": self._current_plan.to_dict(),
                "recent_transitions": [e.to_dict() for e in self._transitions[-10:]],
                "cot_badge_xml": self.render_cot_pace_badge(),
            }

    def render_prometheus_metrics(self) -> str:
        """Render Prometheus exposition metrics for PACE orchestration observability."""
        with self._lock:
            nid = self._config.node_id
            lines = [
                "# HELP pace_active_tier_rank Active PACE tier rank (0=P, 1=A, 2=C, 3=E)",
                "# TYPE pace_active_tier_rank gauge",
                f'pace_active_tier_rank{{node_id="{nid}",tier="{self._active_tier.value}"}} '
                f"{self._active_tier.rank}",
                "# HELP pace_override_active Operator manual PACE override indicator",
                "# TYPE pace_override_active gauge",
                f'pace_override_active{{node_id="{nid}"}} '
                f"{1 if self._override_tier is not None else 0}",
                "# HELP pace_transitions_total Total PACE tier transitions executed",
                "# TYPE pace_transitions_total counter",
                f'pace_transitions_total{{node_id="{nid}"}} {len(self._transitions)}',
                "# HELP pace_flaps_prevented_total Total transient flaps suppressed by hysteresis/dwell",
                "# TYPE pace_flaps_prevented_total counter",
                f'pace_flaps_prevented_total{{node_id="{nid}"}} {self._flaps_prevented}',
                "# HELP pace_admitted_bandwidth_kbps Active admitted traffic bandwidth budget (kbps)",
                "# TYPE pace_admitted_bandwidth_kbps gauge",
                f'pace_admitted_bandwidth_kbps{{node_id="{nid}",tier="{self._active_tier.value}"}} '
                f"{self._current_plan.admitted_bw_kbps}",
                "# HELP pace_link_healthy Link health boolean (1=healthy, 0=degraded)",
                "# TYPE pace_link_healthy gauge",
                "# HELP pace_link_rtt_ms Measured link RTT in milliseconds",
                "# TYPE pace_link_rtt_ms gauge",
                "# HELP pace_link_loss_pct Measured link packet loss percentage",
                "# TYPE pace_link_loss_pct gauge",
                "# HELP pace_link_jitter_ms Measured link jitter in milliseconds",
                "# TYPE pace_link_jitter_ms gauge",
                "# HELP pace_link_bw_kbps Estimated usable link bandwidth in kbps",
                "# TYPE pace_link_bw_kbps gauge",
            ]
            for tier in PACE_ORDER:
                st = self._link_states[tier]
                t_val = tier.value
                t_name = self._config.transports[tier].name
                lbl = f'node_id="{nid}",tier="{t_val}",transport="{t_name}"'
                lines.append(f"pace_link_healthy{{{lbl}}} {1 if st.healthy else 0}")
                if st.last_telemetry:
                    tel = st.last_telemetry
                    lines.append(f"pace_link_rtt_ms{{{lbl}}} {tel.rtt_ms:.3f}")
                    lines.append(f"pace_link_loss_pct{{{lbl}}} {tel.loss_pct:.2f}")
                    lines.append(f"pace_link_jitter_ms{{{lbl}}} {tel.jitter_ms:.3f}")
                    lines.append(f"pace_link_bw_kbps{{{lbl}}} {tel.bw_kbps:.2f}")
            return "\n".join(lines) + "\n"

    def start(self) -> None:
        """Start the background periodic link probing & evaluation loop."""
        with self._lock:
            if self._bg_thread and self._bg_thread.is_alive():
                return
            self._stop_event.clear()
            self._bg_thread = threading.Thread(
                target=self._loop, name=f"pace-engine-{self._config.node_id}", daemon=True
            )
            self._bg_thread.start()

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.step()
            except Exception:
                logger.exception("Unhandled error during PACE probe/evaluate cycle")
            self._stop_event.wait(self._config.probe_interval_sec)

    def stop(self) -> None:
        """Stop the background probing loop cleanly."""
        self._stop_event.set()
        if self._bg_thread:
            self._bg_thread.join(timeout=2.0)
