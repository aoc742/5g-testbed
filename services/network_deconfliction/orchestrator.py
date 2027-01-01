"""Thread-safe closed-loop CND-ICI state machine and mitigation orchestrator."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Optional, Sequence

from .actuators import ActuatorBackend
from .ici_detector import IciAssessment, IciDetector
from .models import (
    CoordinationRole,
    DeconflictionConfig,
    DeconflictionStatus,
    DeconflictionTier,
    ForeignNeighborObservation,
    InterferenceSeverity,
    MitigationActionRecord,
    PeerState,
    PrbPartitionPlan,
    RanTelemetrySample,
    get_json_logger,
)
from .peer_protocol import (
    PeerHttpClient,
    PeerRoleDecision,
    resolve_autonomous_partition,
    resolve_peer_roles,
)
from .prb_partitioner import compute_orthogonal_prb_partition

logger = get_json_logger("cnd_ici.orchestrator")


class DeconflictionOrchestrator:
    """Closed-loop Co-Located Mobile 5G Network Deconfliction & ICI Resolution engine.

    Mitigation escalation ladder:
      - TIER_0_NOMINAL:           Full PRB grid, 0 dB power backoff.
      - TIER_1_POWER_BACKOFF:     Adaptive DL TX & UL SINR backoff respecting own-UE CQI/SNR floor.
      - TIER_2_ORTHOGONAL_ICIC:   Complementary UL/DL ICIC PRB masks (0 ms UE downtime) + light backoff.
      - TIER_3_CARRIER_MIGRATION: Feed foreign neighbors into OCUDU SON (`son_observe_neighbor` + `son_plan`).
    """

    def __init__(
        self,
        config: DeconflictionConfig,
        actuator: ActuatorBackend,
        *,
        detector: Optional[IciDetector] = None,
        peer_client: Optional[PeerHttpClient] = None,
        clock: Optional[Callable[[], float]] = None,
        wall_clock: Optional[Callable[[], float]] = None,
    ) -> None:
        config.validate()
        self._cfg = config
        self._actuator = actuator
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._detector = detector or IciDetector(
            local_pci=config.cell.pci,
            local_dl_arfcn=config.cell.dl_arfcn,
            config=config.detector,
            clock=self._clock,
        )
        self._peer_client = peer_client

        self._lock = threading.RLock()
        self._active_tier: DeconflictionTier = DeconflictionTier.TIER_0_NOMINAL
        self._role: CoordinationRole = CoordinationRole.AUTONOMOUS
        self._partition_plan: Optional[PrbPartitionPlan] = None
        self._tx_backoff_db: float = 0.0
        self._ul_sinr_backoff_db: float = 0.0
        self._icic_active: bool = False
        self._son_plan_result: Optional[dict[str, Any]] = None

        self._override_tier: Optional[DeconflictionTier] = None
        self._override_reason: Optional[str] = None
        self._override_operator: Optional[str] = None

        self._last_transition_mono: Optional[float] = None
        self._tier_entered_mono: Optional[float] = None
        self._flaps_prevented: int = 0
        self._transitions_total: int = 0

        self._latest_telemetry: Optional[RanTelemetrySample] = None
        self._latest_neighbors: tuple[ForeignNeighborObservation, ...] = ()
        self._last_assessment: Optional[IciAssessment] = None

        # Cached peer states keyed by network_id -> (PeerState, last_seen_mono)
        self._peer_cache: dict[str, tuple[PeerState, float]] = {}
        self._audit_history: deque[MitigationActionRecord] = deque(
            maxlen=config.server.audit_history_size
        )

        self._stop_event = threading.Event()
        self._bg_thread: Optional[threading.Thread] = None

    @property
    def config(self) -> DeconflictionConfig:
        return self._cfg

    @property
    def detector(self) -> IciDetector:
        return self._detector

    @property
    def active_tier(self) -> DeconflictionTier:
        with self._lock:
            return self._active_tier

    @property
    def role(self) -> CoordinationRole:
        with self._lock:
            return self._role

    @property
    def partition_plan(self) -> Optional[PrbPartitionPlan]:
        with self._lock:
            return self._partition_plan

    @property
    def audit_history(self) -> list[MitigationActionRecord]:
        with self._lock:
            return list(self._audit_history)

    def _active_peers(self, now_mono: float) -> list[PeerState]:
        ttl = self._cfg.peer_coordination.peer_ttl_s
        stale_ids = [
            nid for nid, (_, seen_mono) in self._peer_cache.items() if (now_mono - seen_mono) > ttl
        ]
        for nid in stale_ids:
            del self._peer_cache[nid]
        return [st for st, _ in self._peer_cache.values()]

    def build_local_peer_state(self) -> PeerState:
        with self._lock:
            ue_count = self._latest_telemetry.active_ue_count if self._latest_telemetry else 0
            sev = (
                self._last_assessment.confirmed_severity
                if self._last_assessment is not None
                else InterferenceSeverity.CLEAN
            )
            return PeerState(
                network_id=self._cfg.network_id,
                gnb_id=self._cfg.cell.gnb_id,
                pci=self._cfg.cell.pci,
                dl_arfcn=self._cfg.cell.dl_arfcn,
                nof_prbs=self._cfg.cell.nof_prbs,
                mission_priority=self._cfg.mission_priority,
                active_ue_count=ue_count,
                current_tier=self._active_tier,
                severity=sev,
                assigned_partition_index=(
                    self._partition_plan.partition_index if self._partition_plan else None
                ),
                timestamp_ms=int(self._wall_clock() * 1000),
                endpoint_url=f"http://{self._cfg.server.host}:{self._cfg.server.port}",
            )

    def handle_peer_negotiation(self, remote_peer: PeerState) -> PeerState:
        """Record an authenticated peer's state and return our updated local PeerState."""
        with self._lock:
            now_mono = self._clock()
            if remote_peer.network_id != self._cfg.network_id:
                self._peer_cache[remote_peer.network_id] = (remote_peer, now_mono)
            return self.build_local_peer_state()

    def _resolve_role_and_partition(
        self,
        now_mono: float,
        neighbors: Sequence[ForeignNeighborObservation],
    ) -> tuple[PeerRoleDecision, bool, int]:
        peers = self._active_peers(now_mono) if self._cfg.peer_coordination.enabled else []
        if self._cfg.peer_coordination.enabled and peers:
            decision = resolve_peer_roles(self.build_local_peer_state(), peers)
            return decision, True, len(peers)

        decision = resolve_autonomous_partition(
            local_pci=self._cfg.cell.pci,
            local_network_id=self._cfg.network_id,
            observed_neighbors=neighbors,
            num_networks=self._cfg.peer_coordination.num_networks,
            local_dl_arfcn=self._cfg.cell.dl_arfcn,
        )
        return decision, False, 0

    def _compute_adaptive_tier1_backoff(
        self,
        telemetry: Optional[RanTelemetrySample],
    ) -> tuple[float, float]:
        mit = self._cfg.mitigation
        tx_backoff = mit.tier1_tx_backoff_db
        ul_backoff = mit.tier1_ul_sinr_backoff_db

        if telemetry is not None:
            # Respect own-UE CQI floor: scale down DL TX backoff if our own UE CQI is near floor.
            cqi_floor = mit.tier1_min_ue_cqi_floor
            if telemetry.dl_cqi <= cqi_floor:
                tx_backoff = 0.0
            elif telemetry.dl_cqi < cqi_floor + 3.0:
                headroom_ratio = (telemetry.dl_cqi - cqi_floor) / 3.0
                tx_backoff = round(tx_backoff * headroom_ratio, 3)

            # Respect own-UE PUSCH SNR floor: scale down UL SINR backoff if SNR is near floor.
            snr_floor = mit.tier1_min_pusch_snr_floor_db
            if telemetry.pusch_snr_db <= snr_floor:
                ul_backoff = 0.0
            elif telemetry.pusch_snr_db < snr_floor + 4.0:
                snr_ratio = (telemetry.pusch_snr_db - snr_floor) / 4.0
                ul_backoff = round(ul_backoff * snr_ratio, 3)

        tx_backoff = min(tx_backoff, mit.tier1_max_tx_backoff_db)
        return max(0.0, tx_backoff), max(0.0, ul_backoff)

    def _eligible_for_carrier_migration(
        self,
        role_decision: PeerRoleDecision,
        assessment: IciAssessment,
        peer_connected: bool,
    ) -> bool:
        if not self._cfg.mitigation.carrier_migration_enabled:
            return False
        if role_decision.role == CoordinationRole.SECONDARY_YIELD:
            return True
        if role_decision.role == CoordinationRole.PRIMARY_HOLD and peer_connected:
            # Coordinated primary holds carrier while secondary migrates away.
            return False
        # Autonomous (DDIL) fallback: yield partition or exact PCI collision migrates.
        return (
            role_decision.partition_index > 0
            or assessment.collision.exact_pci_collision
            or assessment.confirmed_severity == InterferenceSeverity.CRITICAL_COLLISION
        )

    def _determine_target_tier(
        self,
        now_mono: float,
        assessment: IciAssessment,
        role_decision: PeerRoleDecision,
        peer_connected: bool,
    ) -> tuple[DeconflictionTier, str]:
        mit = self._cfg.mitigation
        sev = assessment.confirmed_severity
        cur = self._active_tier
        time_in_tier = (now_mono - self._tier_entered_mono) if self._tier_entered_mono is not None else 0.0
        can_migrate = self._eligible_for_carrier_migration(role_decision, assessment, peer_connected)

        if sev == InterferenceSeverity.CLEAN:
            return DeconflictionTier.TIER_0_NOMINAL, "rf_clean_recovery"

        if cur == DeconflictionTier.TIER_0_NOMINAL:
            if sev == InterferenceSeverity.CRITICAL_COLLISION:
                if can_migrate:
                    return DeconflictionTier.TIER_3_CARRIER_MIGRATION, "critical_collision_migrate"
                if mit.prb_partitioning_enabled:
                    return DeconflictionTier.TIER_2_ORTHOGONAL_ICIC, "critical_collision_icic_hold"
                if mit.power_backoff_enabled:
                    return DeconflictionTier.TIER_1_POWER_BACKOFF, "critical_collision_power_backoff"
                return DeconflictionTier.TIER_0_NOMINAL, "mitigations_disabled"

            if sev == InterferenceSeverity.SEVERE_ICI:
                if mit.prb_partitioning_enabled:
                    return DeconflictionTier.TIER_2_ORTHOGONAL_ICIC, "severe_ici_orthogonal_icic"
                if mit.power_backoff_enabled:
                    return DeconflictionTier.TIER_1_POWER_BACKOFF, "severe_ici_power_backoff_fallback"
                if can_migrate:
                    return DeconflictionTier.TIER_3_CARRIER_MIGRATION, "severe_ici_migration_fallback"
                return DeconflictionTier.TIER_0_NOMINAL, "mitigations_disabled"

            # MILD_ICI
            if mit.power_backoff_enabled:
                return DeconflictionTier.TIER_1_POWER_BACKOFF, "mild_ici_power_backoff"
            if mit.prb_partitioning_enabled:
                return DeconflictionTier.TIER_2_ORTHOGONAL_ICIC, "mild_ici_icic_fallback"
            return DeconflictionTier.TIER_0_NOMINAL, "mitigations_disabled"

        if cur == DeconflictionTier.TIER_1_POWER_BACKOFF:
            if sev == InterferenceSeverity.CRITICAL_COLLISION:
                if can_migrate:
                    return DeconflictionTier.TIER_3_CARRIER_MIGRATION, "tier1_to_tier3_critical_collision"
                if mit.prb_partitioning_enabled:
                    return DeconflictionTier.TIER_2_ORTHOGONAL_ICIC, "tier1_to_tier2_critical_hold"
            if sev == InterferenceSeverity.SEVERE_ICI and mit.prb_partitioning_enabled:
                return DeconflictionTier.TIER_2_ORTHOGONAL_ICIC, "tier1_to_tier2_severe_ici"
            if time_in_tier >= mit.tier1_to_tier2_persist_s and mit.prb_partitioning_enabled:
                return DeconflictionTier.TIER_2_ORTHOGONAL_ICIC, "tier1_to_tier2_persistent_ici"
            return cur, "hold_tier1"

        if cur == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC:
            if sev == InterferenceSeverity.CRITICAL_COLLISION and can_migrate:
                return DeconflictionTier.TIER_3_CARRIER_MIGRATION, "tier2_to_tier3_critical_collision"
            if (
                sev.rank >= InterferenceSeverity.SEVERE_ICI.rank
                and time_in_tier >= mit.tier2_to_tier3_persist_s
                and can_migrate
            ):
                return DeconflictionTier.TIER_3_CARRIER_MIGRATION, "tier2_to_tier3_persistent_severe_ici"
            return cur, "hold_tier2"

        # Already in TIER_3_CARRIER_MIGRATION while ICI is non-clean
        return cur, "hold_tier3"

    def _apply_tier(
        self,
        target: DeconflictionTier,
        *,
        role_decision: PeerRoleDecision,
        severity: InterferenceSeverity,
        reason: str,
        now_mono: float,
        telemetry: Optional[RanTelemetrySample],
        neighbors: Sequence[ForeignNeighborObservation],
        is_override: bool = False,
    ) -> MitigationActionRecord:
        prev_tier = self._active_tier
        mit = self._cfg.mitigation
        cell = self._cfg.cell
        cmds: list[str] = []
        details: dict[str, Any] = {
            "role_reason": role_decision.reason,
            "partition_index": role_decision.partition_index,
        }

        if target == DeconflictionTier.TIER_0_NOMINAL:
            if self._icic_active or prev_tier.rank >= DeconflictionTier.TIER_2_ORTHOGONAL_ICIC.rank:
                self._actuator.set_icic_mask(cell.cell_index, [], [], clear=True)
                cmds.append("icic_mask_set(clear=true)")
            if self._tx_backoff_db > 0.0 or self._ul_sinr_backoff_db > 0.0 or prev_tier != DeconflictionTier.TIER_0_NOMINAL:
                self._actuator.set_power_backoff(0.0, 0.0)
                cmds.append("stealth_power_set(0.0,0.0)")
            self._icic_active = False
            self._partition_plan = None
            self._tx_backoff_db = 0.0
            self._ul_sinr_backoff_db = 0.0
            self._son_plan_result = None

        elif target == DeconflictionTier.TIER_1_POWER_BACKOFF:
            if self._icic_active:
                self._actuator.set_icic_mask(cell.cell_index, [], [], clear=True)
                cmds.append("icic_mask_set(clear=true)")
                self._icic_active = False
                self._partition_plan = None
            tx_bo, ul_bo = self._compute_adaptive_tier1_backoff(telemetry)
            self._actuator.set_power_backoff(tx_bo, ul_bo)
            cmds.append(f"stealth_power_set({tx_bo},{ul_bo})")
            self._tx_backoff_db = tx_bo
            self._ul_sinr_backoff_db = ul_bo
            details["tx_backoff_db"] = tx_bo
            details["ul_sinr_backoff_db"] = ul_bo

        elif target == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC:
            plan = compute_orthogonal_prb_partition(
                nof_prbs=cell.nof_prbs,
                num_networks=role_decision.num_networks,
                partition_index=role_decision.partition_index,
                guard_prbs=mit.tier2_guard_prbs,
            )
            self._actuator.set_icic_mask(
                cell.cell_index,
                dl_masked_prbs=plan.masked_prbs,
                ul_masked_prbs=plan.masked_prbs,
                clear=False,
            )
            cmds.append(f"icic_mask_set(masked={len(plan.masked_prbs)})")
            self._icic_active = True
            self._partition_plan = plan
            details["allowed_ranges"] = [list(r) for r in plan.allowed_ranges]
            details["masked_ranges"] = [list(r) for r in plan.masked_ranges]

            if mit.power_backoff_enabled:
                self._actuator.set_power_backoff(mit.tier2_tx_backoff_db, mit.tier2_ul_sinr_backoff_db)
                cmds.append(f"stealth_power_set({mit.tier2_tx_backoff_db},{mit.tier2_ul_sinr_backoff_db})")
                self._tx_backoff_db = mit.tier2_tx_backoff_db
                self._ul_sinr_backoff_db = mit.tier2_ul_sinr_backoff_db

        elif target == DeconflictionTier.TIER_3_CARRIER_MIGRATION:
            # Ensure orthogonal ICIC stays engaged during SON migration prep for zero UE downtime.
            if not self._icic_active and mit.prb_partitioning_enabled:
                plan = compute_orthogonal_prb_partition(
                    nof_prbs=cell.nof_prbs,
                    num_networks=role_decision.num_networks,
                    partition_index=role_decision.partition_index,
                    guard_prbs=mit.tier2_guard_prbs,
                )
                self._actuator.set_icic_mask(
                    cell.cell_index,
                    dl_masked_prbs=plan.masked_prbs,
                    ul_masked_prbs=plan.masked_prbs,
                    clear=False,
                )
                cmds.append(f"icic_mask_set(masked={len(plan.masked_prbs)})")
                self._icic_active = True
                self._partition_plan = plan

            for nb in neighbors:
                self._actuator.observe_neighbor(
                    pci=nb.pci,
                    dl_arfcn=nb.dl_arfcn,
                    rsrp_dbm=nb.rsrp_dbm,
                    prach_root_seq_idx=nb.prach_root_seq_idx or 0,
                    is_friendly_blue=nb.is_friendly_blue,
                )
                cmds.append(f"son_observe_neighbor(pci={nb.pci},arfcn={nb.dl_arfcn})")

            force_flag = bool(
                is_override
                or (
                    mit.force_son_plan_on_critical
                    and severity == InterferenceSeverity.CRITICAL_COLLISION
                )
            )
            son_res = self._actuator.trigger_son_plan(force=force_flag)
            cmds.append(f"son_plan(force={str(force_flag).lower()})")
            self._son_plan_result = son_res
            details["son_plan_result"] = son_res

        self._active_tier = target
        self._role = role_decision.role
        self._last_transition_mono = now_mono
        self._tier_entered_mono = now_mono
        self._transitions_total += 1

        record = MitigationActionRecord(
            timestamp_s=self._wall_clock(),
            from_tier=prev_tier,
            to_tier=target,
            severity=severity,
            role=role_decision.role,
            reason=reason,
            commands_dispatched=tuple(cmds),
            details=details,
            is_override=is_override,
        )
        self._audit_history.append(record)
        logger.warning(
            "CND-ICI tier transition executed",
            extra={
                "extra_fields": {
                    "network_id": self._cfg.network_id,
                    "from_tier": prev_tier.value,
                    "to_tier": target.value,
                    "severity": severity.value,
                    "role": role_decision.role.value,
                    "reason": reason,
                    "commands": cmds,
                    "is_override": is_override,
                }
            },
        )
        return record

    def step(
        self,
        telemetry: Optional[RanTelemetrySample] = None,
        neighbors: Optional[Sequence[ForeignNeighborObservation]] = None,
        peer_states: Optional[Sequence[PeerState]] = None,
    ) -> DeconflictionStatus:
        """Execute one closed-loop detect -> coordinate -> mitigate evaluation cycle."""
        with self._lock:
            now_mono = self._clock()

            if telemetry is None:
                telemetry = self._actuator.get_latest_telemetry()
            if telemetry is not None:
                self._latest_telemetry = telemetry

            if neighbors is None:
                try:
                    neighbor_max_age_ms = max(4000, int(self.config.detector.clear_dwell_s * 1000))
                    fetched_neighbors = self._actuator.get_observed_neighbors(max_age_ms=neighbor_max_age_ms)
                except Exception as exc:
                    logger.warning(
                        "Failed fetching CU-CP observed neighbors; continuing with DU telemetry",
                        extra={"extra_fields": {"error": str(exc)}},
                    )
                    fetched_neighbors = []
                obs_neighbors = tuple(fetched_neighbors)
            else:
                obs_neighbors = tuple(neighbors)
            self._latest_neighbors = obs_neighbors

            if peer_states is not None:
                for p in peer_states:
                    if p.network_id != self._cfg.network_id:
                        self._peer_cache[p.network_id] = (p, now_mono)

            assessment = self._detector.update(telemetry=telemetry, neighbors=obs_neighbors)
            self._last_assessment = assessment

            role_decision, peer_connected, _ = self._resolve_role_and_partition(now_mono, obs_neighbors)
            self._role = role_decision.role

            # Observe-only mode when disabled via YAML, or hold when operator override is active.
            if not self._cfg.enabled or self._override_tier is not None:
                return self.get_status()

            target, reason = self._determine_target_tier(
                now_mono=now_mono,
                assessment=assessment,
                role_decision=role_decision,
                peer_connected=peer_connected,
            )

            cooldown_rem = (
                max(0.0, self._cfg.mitigation.cooldown_s - (now_mono - self._last_transition_mono))
                if self._last_transition_mono is not None
                else 0.0
            )

            if target != self._active_tier:
                if cooldown_rem > 0.0:
                    self._flaps_prevented += 1
                    logger.info(
                        "CND-ICI transition held by anti-flap cooldown",
                        extra={
                            "extra_fields": {
                                "network_id": self._cfg.network_id,
                                "current_tier": self._active_tier.value,
                                "candidate_tier": target.value,
                                "cooldown_remaining_s": round(cooldown_rem, 3),
                            }
                        },
                    )
                else:
                    self._apply_tier(
                        target,
                        role_decision=role_decision,
                        severity=assessment.confirmed_severity,
                        reason=reason,
                        now_mono=now_mono,
                        telemetry=self._latest_telemetry,
                        neighbors=obs_neighbors,
                        is_override=False,
                    )
            elif (
                self._active_tier == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC
                and self._partition_plan is not None
                and (
                    self._partition_plan.partition_index != role_decision.partition_index
                    or self._partition_plan.num_networks != role_decision.num_networks
                )
                and cooldown_rem == 0.0
            ):
                # Re-sync orthogonal PRB mask if peer topology changed.
                self._apply_tier(
                    DeconflictionTier.TIER_2_ORTHOGONAL_ICIC,
                    role_decision=role_decision,
                    severity=assessment.confirmed_severity,
                    reason="tier2_partition_rebalance",
                    now_mono=now_mono,
                    telemetry=self._latest_telemetry,
                    neighbors=obs_neighbors,
                    is_override=False,
                )

            return self.get_status()

    def force_tier(
        self,
        tier: DeconflictionTier | str | int,
        *,
        reason: str = "operator_manual_override",
        operator: str = "operator",
    ) -> MitigationActionRecord:
        """Manually force a specific deconfliction tier until clear_override() is called."""
        target = DeconflictionTier.parse(tier)
        with self._lock:
            now_mono = self._clock()
            self._override_tier = target
            self._override_reason = reason
            self._override_operator = operator
            role_decision, _, _ = self._resolve_role_and_partition(now_mono, self._latest_neighbors)
            sev = (
                self._last_assessment.confirmed_severity
                if self._last_assessment is not None
                else InterferenceSeverity.CLEAN
            )
            return self._apply_tier(
                target,
                role_decision=role_decision,
                severity=sev,
                reason=f"manual_override({operator}):{reason}",
                now_mono=now_mono,
                telemetry=self._latest_telemetry,
                neighbors=self._latest_neighbors,
                is_override=True,
            )

    def clear_override(self, *, operator: str = "operator") -> bool:
        """Release active operator manual override and resume closed-loop control."""
        with self._lock:
            was_active = self._override_tier is not None
            self._override_tier = None
            self._override_reason = None
            self._override_operator = None
            if was_active:
                self._last_transition_mono = None
                logger.info(
                    "CND-ICI manual override cleared",
                    extra={
                        "extra_fields": {
                            "network_id": self._cfg.network_id,
                            "operator": operator,
                            "active_tier": self._active_tier.value,
                        }
                    },
                )
            return was_active

    def get_status(self) -> DeconflictionStatus:
        """Return a complete immutable status snapshot."""
        with self._lock:
            now_mono = self._clock()
            peers = self._active_peers(now_mono) if self._cfg.peer_coordination.enabled else []
            sev = (
                self._last_assessment.confirmed_severity
                if self._last_assessment is not None
                else InterferenceSeverity.CLEAN
            )
            return DeconflictionStatus(
                network_id=self._cfg.network_id,
                enabled=self._cfg.enabled,
                active_tier=self._active_tier,
                severity=sev,
                role=self._role,
                partition_plan=self._partition_plan,
                tx_backoff_db=self._tx_backoff_db,
                ul_sinr_backoff_db=self._ul_sinr_backoff_db,
                override_active=self._override_tier is not None,
                override_tier=self._override_tier,
                peer_connected=bool(peers),
                peer_count=len(peers),
                observed_neighbors=self._latest_neighbors,
                latest_telemetry=self._latest_telemetry,
                son_plan_result=self._son_plan_result,
                transitions_total=self._transitions_total,
                flaps_prevented=self._flaps_prevented + self._detector.flaps_suppressed,
            )

    def get_telemetry_snapshot(self) -> dict[str, Any]:
        """Return latest raw telemetry, EWMA detector assessment, and observed neighbors."""
        with self._lock:
            return {
                "network_id": self._cfg.network_id,
                "latest_telemetry": (
                    self._latest_telemetry.to_dict() if self._latest_telemetry else None
                ),
                "assessment": self._last_assessment.to_dict() if self._last_assessment else None,
                "observed_neighbors": [n.to_dict() for n in self._latest_neighbors],
            }

    def poll_peers(self) -> list[PeerState]:
        """Contact all configured peer coordinators via HMAC-signed HTTP negotiation."""
        if not self._cfg.peer_coordination.enabled or self._peer_client is None:
            return []
        local = self.build_local_peer_state()
        received: list[PeerState] = []
        now_mono = self._clock()
        for url in self._cfg.peer_coordination.peer_urls:
            peer_state = self._peer_client.negotiate(url, local)
            if peer_state is not None and peer_state.network_id != self._cfg.network_id:
                with self._lock:
                    self._peer_cache[peer_state.network_id] = (peer_state, now_mono)
                received.append(peer_state)
        return received

    def start(self) -> None:
        """Start background closed-loop polling thread."""
        with self._lock:
            if self._bg_thread and self._bg_thread.is_alive():
                return
            self._stop_event.clear()
            self._bg_thread = threading.Thread(
                target=self._loop,
                name=f"cnd-ici-orch-{self._cfg.network_id}",
                daemon=True,
            )
            self._bg_thread.start()

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.poll_peers()
                self.step()
            except Exception:
                logger.exception("Unhandled error in CND-ICI orchestrator loop")
            self._stop_event.wait(self._cfg.server.loop_interval_s)

    def stop(self) -> None:
        """Stop background polling thread cleanly."""
        self._stop_event.set()
        if self._bg_thread:
            self._bg_thread.join(timeout=2.0)
