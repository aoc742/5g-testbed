"""Autonomous Donor/CU-CP failover controller and OCUDU DU F1 re-parenting manager.

Implements the 5G RAN/Core operational plane for MOB-MESH-001:
- Promotes standby local micro-5GC (Intel Aether) + OCUDU CU-CP on election victory.
- Generates deterministic OCUDU DU F1-C re-parenting actions (`f1ap.cu_cp_addr`).
- Supports cascading attrition (N -> ... -> 2 -> 1 last-man-standing `ISOLATED_MICRO_CORE`).
- Cleanly demotes stepped-down leaders to `STANDBY_MICRO_CORE` after split-brain merge.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from services.attrition_mesh.leader_election import LeaderElectionNode
from services.attrition_mesh.models import (
    DonorState,
    DuDescriptor,
    DuReparentAction,
    ElectionRole,
    FailoverEvent,
    SplitBrainResolution,
    get_logger,
)

logger = get_logger("attrition_mesh.donor_failover")


@dataclass(frozen=True)
class MicroCoreActivation:
    """Descriptor for promoting or demoting a vehicle's local micro-5GC + OCUDU CU-CP."""

    node_id: str
    state: DonorState
    amf_ip: str
    cu_cp_ip: str
    gnb_id: int
    plmn_id: str
    tac: int
    slice_sst: int
    slice_sd: str
    autonomous_mode: bool


class DonorFailoverController:
    """Coordinates micro-5GC / CU-CP promotion and DU F1 re-parenting for a mesh vehicle."""

    def __init__(
        self,
        election: LeaderElectionNode,
        managed_dus: list[DuDescriptor] | None = None,
        max_failover_window_s: float = 3.0,
        plmn_id: str = "00101",
        tac: int = 7,
        slice_sst: int = 1,
        slice_sd: str = "010203",
    ) -> None:
        self.election = election
        self.max_failover_window_s = float(max_failover_window_s)
        self.plmn_id = plmn_id
        self.tac = int(tac)
        self.slice_sst = int(slice_sst)
        self.slice_sd = slice_sd

        self.donor_state: DonorState = (
            DonorState.STANDBY_MICRO_CORE if election.alive else DonorState.DECOMMISSIONED
        )
        self.managed_dus: dict[tuple[str, int], DuDescriptor] = {}
        for du in managed_dus or []:
            self.managed_dus[(du.host_node_id, du.du_id)] = du

        self.reparent_history: list[DuReparentAction] = []
        self.failover_events: list[FailoverEvent] = []
        self.last_activation: MicroCoreActivation | None = None

    @property
    def node_id(self) -> str:
        return self.election.node_id

    @property
    def is_operational_micro_core(self) -> bool:
        """True if this node's local micro-5GC/CU-CP is actively serving UEs."""
        return self.election.alive and self.donor_state in (
            DonorState.ACTIVE_DONOR,
            DonorState.ISOLATED_MICRO_CORE,
        )

    def register_du(self, du: DuDescriptor) -> None:
        """Register or update a managed OCUDU DU descriptor."""
        self.managed_dus[(du.host_node_id, du.du_id)] = du

    def kill(self, now: float) -> None:
        """Simulate physical/EW destruction of this vehicle node."""
        self.election.update_capabilities(alive=False)
        self.donor_state = DonorState.DECOMMISSIONED
        logger.error(
            "donor_node_destroyed",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "timestamp": now,
                    "donor_state": self.donor_state.value,
                }
            },
        )

    def promote_to_donor(
        self,
        now: float,
        previous_donor_id: str | None,
        surviving_dus: list[DuDescriptor],
        failure_started_at: float | None = None,
        reason: str = "election_win",
    ) -> FailoverEvent:
        """Promote this elected leader's standby micro-5GC/CU-CP and re-parent surviving DUs."""
        if not self.election.alive or self.election.role != ElectionRole.LEADER:
            raise RuntimeError(
                f"Cannot promote node {self.node_id}: alive={self.election.alive}, "
                f"role={self.election.role.value}"
            )

        self.donor_state = DonorState.PROMOTING
        alive_candidates = self.election.reachable_alive_candidates(now)
        alive_count = len(alive_candidates)
        autonomous_last_stand = alive_count <= 1
        target_state = (
            DonorState.ISOLATED_MICRO_CORE if autonomous_last_stand else DonorState.ACTIVE_DONOR
        )

        # Measure failover window from failure detection / last leader contact
        ref_start = failure_started_at if failure_started_at is not None else now
        failover_duration_s = max(0.0, round(now - ref_start, 6))

        target_cu_cp_ip = self.election.capabilities.cu_cp_ip
        target_gnb_id = self.election.capabilities.gnb_id

        actions: list[DuReparentAction] = []
        for du in surviving_dus:
            self.register_du(du)
            if du.current_cu_cp_ip != target_cu_cp_ip:
                action = self._build_reparent_action(
                    du=du,
                    new_cu_cp_ip=target_cu_cp_ip,
                    new_donor_node_id=self.node_id,
                    new_gnb_id=target_gnb_id,
                    reason=reason,
                    now=now,
                )
                du.current_cu_cp_ip = target_cu_cp_ip
                actions.append(action)
                self.reparent_history.append(action)

        self.donor_state = target_state
        self.last_activation = MicroCoreActivation(
            node_id=self.node_id,
            state=target_state,
            amf_ip=self.election.capabilities.amf_ip,
            cu_cp_ip=target_cu_cp_ip,
            gnb_id=target_gnb_id,
            plmn_id=self.plmn_id,
            tac=self.tac,
            slice_sst=self.slice_sst,
            slice_sd=self.slice_sd,
            autonomous_mode=autonomous_last_stand,
        )

        event = FailoverEvent(
            event_id=f"fo-{uuid.uuid4().hex[:10]}",
            term=self.election.current_term,
            previous_donor_id=previous_donor_id,
            new_donor_id=self.node_id,
            new_state=target_state,
            failover_duration_s=failover_duration_s,
            alive_node_count=alive_count,
            autonomous_last_stand=autonomous_last_stand,
            reparent_actions=tuple(actions),
            timestamp=now,
            reason=reason,
        )
        self.failover_events.append(event)

        logger.info(
            "donor_promoted",
            extra={
                "structured": {
                    "event_id": event.event_id,
                    "new_donor_id": self.node_id,
                    "previous_donor_id": previous_donor_id,
                    "new_state": target_state.value,
                    "failover_duration_s": failover_duration_s,
                    "within_sla": failover_duration_s <= self.max_failover_window_s,
                    "alive_node_count": alive_count,
                    "reparent_action_count": len(actions),
                }
            },
        )
        return event

    def demote_to_standby(
        self,
        now: float,
        winning_donor_id: str,
        winning_cu_cp_ip: str,
        winning_gnb_id: int,
        local_dus: list[DuDescriptor],
        resolution: SplitBrainResolution | None = None,
    ) -> list[DuReparentAction]:
        """Demote local micro-5GC/CU-CP back to hot standby and re-parent local DUs to winner."""
        if not self.election.alive:
            return []

        self.donor_state = DonorState.STANDBY_MICRO_CORE
        reason = (
            f"split_brain_step_down:{resolution.reason}"
            if resolution is not None
            else "follower_reparent"
        )
        actions: list[DuReparentAction] = []
        for du in local_dus:
            self.register_du(du)
            if du.current_cu_cp_ip != winning_cu_cp_ip:
                action = self._build_reparent_action(
                    du=du,
                    new_cu_cp_ip=winning_cu_cp_ip,
                    new_donor_node_id=winning_donor_id,
                    new_gnb_id=winning_gnb_id,
                    reason=reason,
                    now=now,
                )
                du.current_cu_cp_ip = winning_cu_cp_ip
                actions.append(action)
                self.reparent_history.append(action)

        logger.info(
            "donor_demoted_to_standby",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "winning_donor_id": winning_donor_id,
                    "winning_cu_cp_ip": winning_cu_cp_ip,
                    "reparented_dus": len(actions),
                }
            },
        )
        return actions

    def _build_reparent_action(
        self,
        du: DuDescriptor,
        new_cu_cp_ip: str,
        new_donor_node_id: str,
        new_gnb_id: int,
        reason: str,
        now: float,
    ) -> DuReparentAction:
        patch: dict[str, Any] = {
            "gnb_id": int(new_gnb_id),
            "gnb_du_id": int(du.du_id),
            "f1ap": {
                "cu_cp_addr": new_cu_cp_ip,
                "bind_addr": du.f1ap_bind_ip,
                "port": 38472,
            },
        }
        return DuReparentAction(
            action_id=f"f1rp-{uuid.uuid4().hex[:10]}",
            du_id=du.du_id,
            du_host_node_id=du.host_node_id,
            old_cu_cp_ip=du.current_cu_cp_ip,
            new_cu_cp_ip=new_cu_cp_ip,
            new_donor_node_id=new_donor_node_id,
            new_gnb_id=new_gnb_id,
            f1ap_port=38472,
            reason=reason,
            timestamp=now,
            ocudu_config_patch=patch,
        )
