"""Deterministic weighted term-based Leader Election for tactical attrition meshes.

Implements MOB-MESH-001 consensus mechanics:
- Weighted capability scoring (SATCOM backhaul > PACE tier > RF health > battery > UEs).
- Heartbeat-timeout failure detection with deterministic < 3 s failover.
- Cascading attrition tolerance down to 1 last-man-standing autonomous node.
- Split-brain dual-leader detection & deterministic (term, score, node_id) reconciliation.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Iterable

from services.attrition_mesh.models import (
    ElectionProposal,
    ElectionRole,
    ElectionVote,
    ElectionWeights,
    HeartbeatMessage,
    NodeCapabilities,
    SplitBrainResolution,
    get_logger,
)

logger = get_logger("attrition_mesh.leader_election")


@dataclass
class PeerObservation:
    """Tracked liveness and latest capabilities of a remote mesh peer."""

    capabilities: NodeCapabilities
    last_seen_ts: float
    suspected_dead: bool = False


class LeaderElectionNode:
    """Per-vehicle deterministic weighted leader election state machine."""

    def __init__(
        self,
        capabilities: NodeCapabilities,
        weights: ElectionWeights | None = None,
        heartbeat_interval_s: float = 0.4,
        heartbeat_timeout_s: float = 1.5,
        initial_time: float | None = None,
    ) -> None:
        if heartbeat_interval_s <= 0 or heartbeat_timeout_s <= heartbeat_interval_s:
            raise ValueError("heartbeat_timeout_s must be greater than heartbeat_interval_s > 0")
        self.capabilities = capabilities
        self.weights = weights or ElectionWeights()
        self.heartbeat_interval_s = float(heartbeat_interval_s)
        self.heartbeat_timeout_s = float(heartbeat_timeout_s)

        now = time.monotonic() if initial_time is None else float(initial_time)
        self.current_term: int = 0
        self.role: ElectionRole = ElectionRole.FOLLOWER
        self.leader_id: str | None = None
        self.leader_score: float = -1.0
        self.voted_for: dict[int, str] = {}
        self.last_heartbeat_ts: float = now
        self.last_sent_heartbeat_ts: float = 0.0
        self.leader_lost_at: float | None = None

        self.peers: dict[str, PeerObservation] = {}
        self.split_brain_history: list[SplitBrainResolution] = []

    @property
    def node_id(self) -> str:
        return self.capabilities.node_id

    @property
    def alive(self) -> bool:
        return self.capabilities.alive

    @property
    def score(self) -> float:
        return self.capabilities.compute_score(self.weights)

    def ranking_tuple(self) -> tuple[int, float, str]:
        """Deterministic leader precedence tuple: (term, score, node_id)."""
        return (self.current_term, self.score, self.node_id)

    def update_capabilities(self, **kwargs: object) -> None:
        """Update local node capabilities (e.g., SATCOM loss, battery drop, RF degradation)."""
        data = self.capabilities.to_dict()
        data.update(kwargs)
        self.capabilities = NodeCapabilities.from_dict(data)
        if not self.capabilities.alive:
            self.role = ElectionRole.FOLLOWER
            self.leader_id = None

    def register_peer(self, peer_caps: NodeCapabilities, now: float) -> None:
        """Register or refresh a reachable peer's advertised capabilities."""
        if peer_caps.node_id == self.node_id:
            return
        self.peers[peer_caps.node_id] = PeerObservation(
            capabilities=peer_caps,
            last_seen_ts=now,
            suspected_dead=not peer_caps.alive,
        )

    def mark_peer_unreachable(self, peer_id: str) -> None:
        """Mark a peer as suspected-dead / partitioned."""
        if peer_id in self.peers:
            self.peers[peer_id].suspected_dead = True

    def reachable_alive_candidates(self, now: float) -> list[NodeCapabilities]:
        """Return all alive nodes currently reachable in this partition view."""
        candidates: list[NodeCapabilities] = []
        if self.alive:
            candidates.append(self.capabilities)
        for obs in self.peers.values():
            timed_out = (now - obs.last_seen_ts) > self.heartbeat_timeout_s
            if obs.capabilities.alive and not obs.suspected_dead and not timed_out:
                candidates.append(obs.capabilities)
        return candidates

    def best_known_candidate(self, now: float) -> NodeCapabilities | None:
        """Return the highest-scoring alive candidate in the current partition view."""
        candidates = self.reachable_alive_candidates(now)
        if not candidates:
            return None
        return max(candidates, key=lambda c: c.ranking_key(self.weights))

    def needs_election(self, now: float) -> bool:
        """True if this alive node detects missing/timed-out leader and must elect."""
        if not self.alive:
            return False
        if self.role == ElectionRole.LEADER:
            return False
        if self.leader_id is None:
            return True
        if self.leader_id in self.peers and self.peers[self.leader_id].suspected_dead:
            return True
        return (now - self.last_heartbeat_ts) > self.heartbeat_timeout_s

    def detect_leader_timeout(self, now: float) -> bool:
        """Check leader heartbeat timeout; mark leader suspected dead if expired."""
        if not self.alive or self.role == ElectionRole.LEADER:
            return False
        if self.leader_id is not None and (now - self.last_heartbeat_ts) > self.heartbeat_timeout_s:
            if self.leader_id in self.peers:
                self.peers[self.leader_id].suspected_dead = True
            if self.leader_lost_at is None:
                self.leader_lost_at = now
            logger.warning(
                "leader_heartbeat_timeout",
                extra={
                    "structured": {
                        "node_id": self.node_id,
                        "timed_out_leader": self.leader_id,
                        "elapsed_s": round(now - self.last_heartbeat_ts, 4),
                        "timeout_s": self.heartbeat_timeout_s,
                    }
                },
            )
            return True
        return False

    def start_election(self, now: float) -> ElectionProposal | None:
        """Transition to CANDIDATE, bump term, and emit an ElectionProposal."""
        if not self.alive:
            return None
        self.detect_leader_timeout(now)
        self.current_term += 1
        self.role = ElectionRole.CANDIDATE
        self.voted_for[self.current_term] = self.node_id
        if self.leader_lost_at is None:
            self.leader_lost_at = now
        proposal = ElectionProposal(
            term=self.current_term,
            candidate_id=self.node_id,
            candidate_score=self.score,
            timestamp=now,
            capabilities=self.capabilities,
        )
        logger.info(
            "election_started",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "term": self.current_term,
                    "score": self.score,
                }
            },
        )
        return proposal

    def handle_proposal(self, proposal: ElectionProposal, now: float) -> ElectionVote:
        """Evaluate an incoming ElectionProposal using deterministic capability ranking."""
        if not self.alive:
            return ElectionVote(
                term=self.current_term,
                voter_id=self.node_id,
                candidate_id=proposal.candidate_id,
                granted=False,
                voter_score=-1.0,
                reason="voter_not_alive",
            )

        if not proposal.capabilities.alive:
            return ElectionVote(
                term=self.current_term,
                voter_id=self.node_id,
                candidate_id=proposal.candidate_id,
                granted=False,
                voter_score=self.score,
                reason="candidate_not_alive",
            )

        self.register_peer(proposal.capabilities, now)

        if proposal.term < self.current_term:
            return ElectionVote(
                term=self.current_term,
                voter_id=self.node_id,
                candidate_id=proposal.candidate_id,
                granted=False,
                voter_score=self.score,
                reason="stale_term",
            )

        if proposal.term > self.current_term:
            self.current_term = proposal.term
            if self.role != ElectionRole.FOLLOWER:
                self.role = ElectionRole.FOLLOWER

        # Verify candidate score deterministically from capabilities (anti-spoofing)
        verified_score = proposal.capabilities.compute_score(self.weights)
        best = self.best_known_candidate(now)
        best_key = best.ranking_key(self.weights) if best is not None else (-1.0, "")
        candidate_key = (verified_score, proposal.candidate_id)

        already_voted = self.voted_for.get(proposal.term)
        if already_voted is not None and already_voted != proposal.candidate_id:
            # Allow switching vote within the same term ONLY if the new candidate strictly outranks
            prev_obs = self.peers.get(already_voted)
            prev_key = (
                prev_obs.capabilities.ranking_key(self.weights)
                if prev_obs is not None
                else (self.score, self.node_id)
                if already_voted == self.node_id
                else (-1.0, already_voted)
            )
            if candidate_key <= prev_key:
                return ElectionVote(
                    term=self.current_term,
                    voter_id=self.node_id,
                    candidate_id=proposal.candidate_id,
                    granted=False,
                    voter_score=self.score,
                    reason="already_voted_higher_or_equal",
                )

        if candidate_key < best_key:
            return ElectionVote(
                term=self.current_term,
                voter_id=self.node_id,
                candidate_id=proposal.candidate_id,
                granted=False,
                voter_score=self.score,
                reason=f"lower_than_best_known:{best.node_id if best else 'none'}",
            )

        self.voted_for[proposal.term] = proposal.candidate_id
        if proposal.candidate_id != self.node_id:
            self.role = ElectionRole.FOLLOWER
        return ElectionVote(
            term=self.current_term,
            voter_id=self.node_id,
            candidate_id=proposal.candidate_id,
            granted=True,
            voter_score=self.score,
            reason="highest_ranked_candidate",
        )

    def tally_votes(self, votes: Iterable[ElectionVote], now: float) -> bool:
        """Promote to LEADER if votes achieve quorum over reachable alive nodes."""
        if not self.alive or self.role != ElectionRole.CANDIDATE:
            return False

        reachable_ids = {c.node_id for c in self.reachable_alive_candidates(now)}
        quorum = (len(reachable_ids) // 2) + 1  # 3->2, 2->2, 1->1 (last-man-standing)

        granted_voters: set[str] = {self.node_id}
        for vote in votes:
            if vote.term > self.current_term:
                self.current_term = vote.term
                self.role = ElectionRole.FOLLOWER
                return False
            if (
                vote.term == self.current_term
                and vote.candidate_id == self.node_id
                and vote.granted
                and vote.voter_id in reachable_ids
            ):
                granted_voters.add(vote.voter_id)

        if len(granted_voters) >= quorum:
            self.role = ElectionRole.LEADER
            self.leader_id = self.node_id
            self.leader_score = self.score
            self.last_heartbeat_ts = now
            self.last_sent_heartbeat_ts = now
            logger.info(
                "leader_elected",
                extra={
                    "structured": {
                        "leader_id": self.node_id,
                        "term": self.current_term,
                        "score": self.score,
                        "votes": len(granted_voters),
                        "quorum": quorum,
                        "reachable_nodes": len(reachable_ids),
                    }
                },
            )
            return True
        return False

    def create_heartbeat(self, now: float) -> HeartbeatMessage | None:
        """Emit a HeartbeatMessage if this node is the active alive LEADER."""
        if not self.alive or self.role != ElectionRole.LEADER:
            return None
        self.last_heartbeat_ts = now
        self.last_sent_heartbeat_ts = now
        members = tuple(sorted(c.node_id for c in self.reachable_alive_candidates(now)))
        return HeartbeatMessage(
            term=self.current_term,
            leader_id=self.node_id,
            leader_score=self.score,
            timestamp=now,
            capabilities=self.capabilities,
            member_ids=members,
        )

    def receive_heartbeat(
        self, msg: HeartbeatMessage, now: float
    ) -> SplitBrainResolution | None:
        """Process a HeartbeatMessage; resolves split-brain dual-leader conflicts deterministically."""
        if not self.alive or not msg.capabilities.alive:
            return None

        self.register_peer(msg.capabilities, now)
        verified_remote_score = msg.capabilities.compute_score(self.weights)

        # Case 1: Split-brain — this node is ALSO a LEADER!
        if self.role == ElectionRole.LEADER and msg.leader_id != self.node_id:
            local_key = (self.current_term, self.score, self.node_id)
            remote_key = (msg.term, verified_remote_score, msg.leader_id)

            if remote_key > local_key:
                reason = (
                    "remote_higher_term"
                    if msg.term > self.current_term
                    else "remote_higher_weight"
                    if verified_remote_score > self.score
                    else "remote_node_id_tiebreak"
                )
                resolution = SplitBrainResolution(
                    detected_at=now,
                    local_node_id=self.node_id,
                    local_term=self.current_term,
                    local_score=self.score,
                    remote_leader_id=msg.leader_id,
                    remote_term=msg.term,
                    remote_score=verified_remote_score,
                    winner_id=msg.leader_id,
                    stepped_down=True,
                    reason=reason,
                )
                self.role = ElectionRole.FOLLOWER
                self.current_term = max(self.current_term, msg.term)
                self.leader_id = msg.leader_id
                self.leader_score = verified_remote_score
                self.last_heartbeat_ts = now
                self.leader_lost_at = None
                self.split_brain_history.append(resolution)
                logger.warning(
                    "split_brain_step_down",
                    extra={
                        "structured": {
                            "stepped_down_leader": self.node_id,
                            "winning_leader": msg.leader_id,
                            "reason": reason,
                            "new_term": self.current_term,
                        }
                    },
                )
                return resolution

            reason = (
                "local_higher_term"
                if self.current_term > msg.term
                else "local_higher_weight"
                if self.score > verified_remote_score
                else "local_node_id_tiebreak"
            )
            resolution = SplitBrainResolution(
                detected_at=now,
                local_node_id=self.node_id,
                local_term=self.current_term,
                local_score=self.score,
                remote_leader_id=msg.leader_id,
                remote_term=msg.term,
                remote_score=verified_remote_score,
                winner_id=self.node_id,
                stepped_down=False,
                reason=reason,
            )
            self.split_brain_history.append(resolution)
            logger.info(
                "split_brain_retained_leadership",
                extra={
                    "structured": {
                        "winning_leader": self.node_id,
                        "challenger": msg.leader_id,
                        "reason": reason,
                        "term": self.current_term,
                    }
                },
            )
            return resolution

        # Case 2: Non-leader receiving stale term heartbeat -> ignore
        if msg.term < self.current_term:
            return None

        # Case 3: Equal term competing leader heartbeat received by follower
        if (
            msg.term == self.current_term
            and self.leader_id is not None
            and self.leader_id != msg.leader_id
            and (now - self.last_heartbeat_ts) <= self.heartbeat_timeout_s
        ):
            if (verified_remote_score, msg.leader_id) < (self.leader_score, self.leader_id):
                return None

        self.current_term = msg.term
        self.role = ElectionRole.FOLLOWER
        self.leader_id = msg.leader_id
        self.leader_score = verified_remote_score
        self.last_heartbeat_ts = now
        self.leader_lost_at = None
        return None


def run_partition_election(
    nodes: list[LeaderElectionNode], now: float
) -> LeaderElectionNode | None:
    """Run one deterministic election round across a connected set of alive nodes.

    Returns the elected LEADER node, or None if no alive nodes exist.
    """
    alive_nodes = [n for n in nodes if n.alive]
    if not alive_nodes:
        return None

    # Synchronize peer capability views inside this connected partition
    for node in alive_nodes:
        for other in alive_nodes:
            if other.node_id != node.node_id:
                node.register_peer(other.capabilities, now)

    # Mark any known peers NOT in this connected partition as unreachable
    alive_ids = {n.node_id for n in alive_nodes}
    for node in alive_nodes:
        for peer_id in list(node.peers.keys()):
            if peer_id not in alive_ids:
                node.mark_peer_unreachable(peer_id)

    # Align starting term across partition before proposing
    max_term = max(n.current_term for n in alive_nodes)
    for node in alive_nodes:
        if node.current_term < max_term:
            node.current_term = max_term

    # Select highest-ranked alive node to propose (or all propose; deterministic ranking picks winner)
    proposals: list[tuple[LeaderElectionNode, ElectionProposal]] = []
    for node in sorted(alive_nodes, key=lambda n: n.capabilities.ranking_key(n.weights), reverse=True):
        prop = node.start_election(now)
        if prop is not None:
            proposals.append((node, prop))

    # First proposal in descending rank order is guaranteed to be the highest-ranked node;
    # evaluate its proposal across all partition peers to form unanimous/quorum election.
    winner: LeaderElectionNode | None = None
    for candidate, proposal in proposals:
        votes = [
            voter.handle_proposal(proposal, now)
            for voter in alive_nodes
            if voter.node_id != candidate.node_id
        ]
        if candidate.tally_votes(votes, now):
            winner = candidate
            break

    if winner is not None:
        hb = winner.create_heartbeat(now)
        if hb is not None:
            for node in alive_nodes:
                if node.node_id != winner.node_id:
                    node.receive_heartbeat(hb, now)
    return winner
