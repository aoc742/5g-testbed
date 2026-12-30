"""3GPP TS 24.380-inspired MCPTT Talkgroup Floor Control Server (MOB-PACE-003)."""

from __future__ import annotations

import heapq
import json
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

from services.pace_orchestrator.models import get_json_logger

logger = get_json_logger("mcptt.floor_server")

MIN_PRIORITY = 1   # Highest: Emergency / Commander
MAX_PRIORITY = 15  # Lowest: Routine


class FloorMessageType(str, Enum):
    """MCPTT Floor Control PDU types (3GPP TS 24.380)."""

    FLOOR_REQUEST = "FLOOR_REQUEST"
    FLOOR_GRANTED = "FLOOR_GRANTED"
    FLOOR_TAKEN = "FLOOR_TAKEN"
    FLOOR_DENY = "FLOOR_DENY"
    FLOOR_RELEASE = "FLOOR_RELEASE"
    FLOOR_REVOKE = "FLOOR_REVOKE"
    FLOOR_IDLE = "FLOOR_IDLE"
    FLOOR_QUEUE_POSITION_INFO = "FLOOR_QUEUE_POSITION_INFO"


class FloorCause(str, Enum):
    """Standardized MCPTT floor denial and revocation reason codes."""

    NONE = "NONE"
    ANOTHER_USER_HAS_PERMISSION = "ANOTHER_USER_HAS_PERMISSION"
    QUEUE_FULL = "QUEUE_FULL"
    INVALID_PRIORITY = "INVALID_PRIORITY"
    NOT_FLOOR_HOLDER = "NOT_FLOOR_HOLDER"
    ALREADY_IN_QUEUE = "ALREADY_IN_QUEUE"
    PREEMPTED_BY_HIGHER_PRIORITY = "PREEMPTED_BY_HIGHER_PRIORITY"
    MAX_FLOOR_DURATION_EXCEEDED = "MAX_FLOOR_DURATION_EXCEEDED"
    OPERATOR_FORCED_RELEASE = "OPERATOR_FORCED_RELEASE"


@dataclass(frozen=True)
class FloorMessage:
    """Immutable MCPTT Floor Control signaling message."""

    msg_type: FloorMessageType
    talkgroup_id: str
    recipient_id: str
    sender_id: str
    priority: int = MAX_PRIORITY
    ssrc: int = 0
    timestamp: float = field(default_factory=time.time)
    duration_sec: float = 0.0
    queue_position: int = 0
    cause: FloorCause = FloorCause.NONE
    preempted_user: Optional[str] = None
    late_entry: bool = False
    emergency: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "msg_type": self.msg_type.value,
            "talkgroup_id": self.talkgroup_id,
            "recipient_id": self.recipient_id,
            "sender_id": self.sender_id,
            "priority": self.priority,
            "ssrc": self.ssrc,
            "timestamp": round(self.timestamp, 6),
            "duration_sec": round(self.duration_sec, 3),
            "queue_position": self.queue_position,
            "cause": self.cause.value,
            "preempted_user": self.preempted_user,
            "late_entry": self.late_entry,
            "emergency": self.emergency,
        }

    def to_bytes(self) -> bytes:
        return json.dumps(self.to_dict(), separators=(",", ":")).encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes) -> "FloorMessage":
        raw = json.loads(data.decode("utf-8"))
        return cls(
            msg_type=FloorMessageType(raw["msg_type"]),
            talkgroup_id=str(raw["talkgroup_id"]),
            recipient_id=str(raw["recipient_id"]),
            sender_id=str(raw["sender_id"]),
            priority=int(raw.get("priority", MAX_PRIORITY)),
            ssrc=int(raw.get("ssrc", 0)),
            timestamp=float(raw.get("timestamp", time.time())),
            duration_sec=float(raw.get("duration_sec", 0.0)),
            queue_position=int(raw.get("queue_position", 0)),
            cause=FloorCause(raw.get("cause", FloorCause.NONE.value)),
            preempted_user=raw.get("preempted_user"),
            late_entry=bool(raw.get("late_entry", False)),
            emergency=bool(raw.get("emergency", False)),
        )


@dataclass
class ActiveFloorGrant:
    """State of the currently active talkgroup speaker."""

    user_id: str
    priority: int
    ssrc: int
    granted_mono: float
    expires_mono: float
    emergency: bool = False


@dataclass(order=True)
class QueuedFloorRequest:
    """Priority-ordered floor queue entry (lower priority int = higher precedence)."""

    priority: int
    enqueue_seq: int
    user_id: str = field(compare=False)
    ssrc: int = field(compare=False)
    emergency: bool = field(compare=False, default=False)


@dataclass
class TalkgroupState:
    """Per-talkgroup floor ownership, membership, and priority wait queue."""

    talkgroup_id: str
    members: set[str] = field(default_factory=set)
    active_grant: Optional[ActiveFloorGrant] = None
    queue: list[QueuedFloorRequest] = field(default_factory=list)


class McpttFloorServer:
    """3GPP MCPTT Talkgroup Floor Control Server with Emergency Preemption & Timeout Guard."""

    def __init__(
        self,
        max_floor_duration_sec: float = 30.0,
        emergency_priority_threshold: int = 3,
        max_queue_size: int = 8,
        clock: Optional[Callable[[], float]] = None,
        wall_clock: Optional[Callable[[], float]] = None,
        on_message: Optional[Callable[[FloorMessage], None]] = None,
    ) -> None:
        if max_floor_duration_sec <= 0:
            raise ValueError("max_floor_duration_sec must be > 0")
        if not (MIN_PRIORITY <= emergency_priority_threshold <= MAX_PRIORITY):
            raise ValueError("emergency_priority_threshold must be within [1, 15]")
        if max_queue_size < 0:
            raise ValueError("max_queue_size must be >= 0")

        self._max_floor_duration = max_floor_duration_sec
        self._emergency_threshold = emergency_priority_threshold
        self._max_queue_size = max_queue_size
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._on_message = on_message

        self._lock = threading.RLock()
        self._talkgroups: dict[str, TalkgroupState] = {}
        self._enqueue_counter = 0

        # Audit metrics
        self.grants_total = 0
        self.preemptions_total = 0
        self.denials_total = 0
        self.timeouts_total = 0
        self.late_entries_total = 0

    def _get_or_create_tg(self, talkgroup_id: str) -> TalkgroupState:
        if not talkgroup_id or not talkgroup_id.strip():
            raise ValueError("talkgroup_id must be non-empty")
        tg = self._talkgroups.get(talkgroup_id)
        if tg is None:
            tg = TalkgroupState(talkgroup_id=talkgroup_id)
            self._talkgroups[talkgroup_id] = tg
        return tg

    def _dispatch(self, messages: list[FloorMessage]) -> list[FloorMessage]:
        if self._on_message is not None:
            for msg in messages:
                self._on_message(msg)
        return messages

    def join_talkgroup(self, talkgroup_id: str, user_id: str) -> list[FloorMessage]:
        """Register a user in a talkgroup and emit a late-entry notification if floor is active."""
        if not user_id or not user_id.strip():
            raise ValueError("user_id must be non-empty")
        with self._lock:
            out = self._check_timeouts_locked(talkgroup_id)
            tg = self._get_or_create_tg(talkgroup_id)
            tg.members.add(user_id)
            if tg.active_grant is not None and tg.active_grant.user_id != user_id:
                rem = max(0.0, tg.active_grant.expires_mono - self._clock())
                self.late_entries_total += 1
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_TAKEN,
                        talkgroup_id=talkgroup_id,
                        recipient_id=user_id,
                        sender_id=tg.active_grant.user_id,
                        priority=tg.active_grant.priority,
                        ssrc=tg.active_grant.ssrc,
                        timestamp=self._wall_clock(),
                        duration_sec=rem,
                        late_entry=True,
                        emergency=tg.active_grant.emergency,
                    )
                )
            return self._dispatch(out)

    def leave_talkgroup(self, talkgroup_id: str, user_id: str) -> list[FloorMessage]:
        """Remove a user from a talkgroup, releasing floor or queue entry if held."""
        with self._lock:
            tg = self._talkgroups.get(talkgroup_id)
            if tg is None:
                return []
            out: list[FloorMessage] = []
            tg.members.discard(user_id)
            tg.queue = [q for q in tg.queue if q.user_id != user_id]
            heapq.heapify(tg.queue)
            if tg.active_grant is not None and tg.active_grant.user_id == user_id:
                out.extend(self._release_and_promote_locked(tg))
            return self._dispatch(out)

    def request_floor(
        self,
        talkgroup_id: str,
        user_id: str,
        priority: int = MAX_PRIORITY,
        ssrc: int = 0,
        emergency: bool = False,
        preempt_capable: bool = False,
    ) -> list[FloorMessage]:
        """Process FLOOR_REQUEST with priority queueing and Emergency Preemption."""
        if not (MIN_PRIORITY <= priority <= MAX_PRIORITY):
            raise ValueError(
                f"MCPTT priority must be in [{MIN_PRIORITY}, {MAX_PRIORITY}], got {priority}"
            )
        if not user_id or not user_id.strip():
            raise ValueError("user_id must be non-empty")

        with self._lock:
            out = self._check_timeouts_locked(talkgroup_id)
            tg = self._get_or_create_tg(talkgroup_id)
            tg.members.add(user_id)
            now_mono = self._clock()
            now_wall = self._wall_clock()
            is_emergency = emergency or (priority <= self._emergency_threshold)

            # Case 1: Floor is currently IDLE -> immediate grant
            if tg.active_grant is None:
                out.extend(
                    self._grant_floor_locked(
                        tg=tg,
                        user_id=user_id,
                        priority=priority,
                        ssrc=ssrc,
                        now_mono=now_mono,
                        now_wall=now_wall,
                        emergency=is_emergency,
                    )
                )
                return self._dispatch(out)

            active = tg.active_grant

            # Case 2: Current floor holder re-requesting -> confirm grant
            if active.user_id == user_id:
                rem = max(0.0, active.expires_mono - now_mono)
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_GRANTED,
                        talkgroup_id=talkgroup_id,
                        recipient_id=user_id,
                        sender_id=user_id,
                        priority=active.priority,
                        ssrc=active.ssrc,
                        timestamp=now_wall,
                        duration_sec=rem,
                        emergency=active.emergency,
                    )
                )
                return self._dispatch(out)

            # Case 3: Emergency / Higher-Priority Preemption
            can_preempt = (is_emergency or preempt_capable) and (priority < active.priority)
            if can_preempt:
                evicted_user = active.user_id
                evicted_prio = active.priority
                self.preemptions_total += 1
                logger.warning(
                    "MCPTT emergency floor preemption executed",
                    extra={
                        "extra_fields": {
                            "talkgroup_id": talkgroup_id,
                            "preemptor": user_id,
                            "preemptor_priority": priority,
                            "evicted_user": evicted_user,
                            "evicted_priority": evicted_prio,
                        }
                    },
                )
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_REVOKE,
                        talkgroup_id=talkgroup_id,
                        recipient_id=evicted_user,
                        sender_id=user_id,
                        priority=priority,
                        ssrc=active.ssrc,
                        timestamp=now_wall,
                        cause=FloorCause.PREEMPTED_BY_HIGHER_PRIORITY,
                        preempted_user=evicted_user,
                        emergency=is_emergency,
                    )
                )
                out.extend(
                    self._grant_floor_locked(
                        tg=tg,
                        user_id=user_id,
                        priority=priority,
                        ssrc=ssrc,
                        now_mono=now_mono,
                        now_wall=now_wall,
                        emergency=is_emergency,
                        preempted_user=evicted_user,
                    )
                )
                return self._dispatch(out)

            # Case 4: Equal or lower priority -> enqueue or deny
            if any(q.user_id == user_id for q in tg.queue):
                self.denials_total += 1
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_DENY,
                        talkgroup_id=talkgroup_id,
                        recipient_id=user_id,
                        sender_id=active.user_id,
                        priority=priority,
                        ssrc=ssrc,
                        timestamp=now_wall,
                        cause=FloorCause.ALREADY_IN_QUEUE,
                    )
                )
                return self._dispatch(out)

            if self._max_queue_size == 0 or len(tg.queue) >= self._max_queue_size:
                self.denials_total += 1
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_DENY,
                        talkgroup_id=talkgroup_id,
                        recipient_id=user_id,
                        sender_id=active.user_id,
                        priority=priority,
                        ssrc=ssrc,
                        timestamp=now_wall,
                        cause=FloorCause.QUEUE_FULL
                        if self._max_queue_size > 0
                        else FloorCause.ANOTHER_USER_HAS_PERMISSION,
                    )
                )
                return self._dispatch(out)

            self._enqueue_counter += 1
            entry = QueuedFloorRequest(
                priority=priority,
                enqueue_seq=self._enqueue_counter,
                user_id=user_id,
                ssrc=ssrc,
                emergency=is_emergency,
            )
            heapq.heappush(tg.queue, entry)
            pos = self._queue_position_locked(tg, user_id)
            out.append(
                FloorMessage(
                    msg_type=FloorMessageType.FLOOR_QUEUE_POSITION_INFO,
                    talkgroup_id=talkgroup_id,
                    recipient_id=user_id,
                    sender_id=active.user_id,
                    priority=priority,
                    ssrc=ssrc,
                    timestamp=now_wall,
                    queue_position=pos,
                    cause=FloorCause.ANOTHER_USER_HAS_PERMISSION,
                )
            )
            return self._dispatch(out)

    def release_floor(self, talkgroup_id: str, user_id: str) -> list[FloorMessage]:
        """Process FLOOR_RELEASE from the current active speaker."""
        with self._lock:
            out = self._check_timeouts_locked(talkgroup_id)
            tg = self._talkgroups.get(talkgroup_id)
            if tg is None or tg.active_grant is None or tg.active_grant.user_id != user_id:
                self.denials_total += 1
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_DENY,
                        talkgroup_id=talkgroup_id,
                        recipient_id=user_id,
                        sender_id=user_id,
                        timestamp=self._wall_clock(),
                        cause=FloorCause.NOT_FLOOR_HOLDER,
                    )
                )
                return self._dispatch(out)

            out.extend(self._release_and_promote_locked(tg))
            return self._dispatch(out)

    def handle_message(self, msg: FloorMessage) -> list[FloorMessage]:
        """Dispatch an inbound FloorMessage PDU (e.g., from UDP transport)."""
        if msg.msg_type == FloorMessageType.FLOOR_REQUEST:
            if not (MIN_PRIORITY <= msg.priority <= MAX_PRIORITY):
                self.denials_total += 1
                return self._dispatch(
                    [
                        FloorMessage(
                            msg_type=FloorMessageType.FLOOR_DENY,
                            talkgroup_id=msg.talkgroup_id,
                            recipient_id=msg.sender_id,
                            sender_id="floor-server",
                            priority=msg.priority,
                            timestamp=self._wall_clock(),
                            cause=FloorCause.INVALID_PRIORITY,
                        )
                    ]
                )
            return self.request_floor(
                talkgroup_id=msg.talkgroup_id,
                user_id=msg.sender_id,
                priority=msg.priority,
                ssrc=msg.ssrc,
                emergency=msg.emergency,
            )
        if msg.msg_type == FloorMessageType.FLOOR_RELEASE:
            return self.release_floor(msg.talkgroup_id, msg.sender_id)
        return []

    def check_timeouts(self, talkgroup_id: Optional[str] = None) -> list[FloorMessage]:
        """Enforce floor-timeout safety guard to revoke stuck PTT holders."""
        with self._lock:
            out = self._check_timeouts_locked(talkgroup_id)
            return self._dispatch(out)

    def _check_timeouts_locked(self, talkgroup_id: Optional[str]) -> list[FloorMessage]:
        now_mono = self._clock()
        now_wall = self._wall_clock()
        out: list[FloorMessage] = []
        targets = (
            [self._talkgroups[talkgroup_id]]
            if (talkgroup_id is not None and talkgroup_id in self._talkgroups)
            else list(self._talkgroups.values())
        )
        for tg in targets:
            if tg.active_grant is not None and now_mono >= tg.active_grant.expires_mono:
                expired = tg.active_grant
                self.timeouts_total += 1
                logger.warning(
                    "MCPTT floor timeout guard revoked speaker",
                    extra={
                        "extra_fields": {
                            "talkgroup_id": tg.talkgroup_id,
                            "revoked_user": expired.user_id,
                            "max_duration_sec": self._max_floor_duration,
                        }
                    },
                )
                out.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_REVOKE,
                        talkgroup_id=tg.talkgroup_id,
                        recipient_id=expired.user_id,
                        sender_id="floor-server",
                        priority=expired.priority,
                        ssrc=expired.ssrc,
                        timestamp=now_wall,
                        cause=FloorCause.MAX_FLOOR_DURATION_EXCEEDED,
                    )
                )
                out.extend(self._release_and_promote_locked(tg))
        return out

    def _grant_floor_locked(
        self,
        tg: TalkgroupState,
        user_id: str,
        priority: int,
        ssrc: int,
        now_mono: float,
        now_wall: float,
        emergency: bool,
        preempted_user: Optional[str] = None,
    ) -> list[FloorMessage]:
        # Remove user from wait queue if present
        tg.queue = [q for q in tg.queue if q.user_id != user_id]
        heapq.heapify(tg.queue)

        tg.active_grant = ActiveFloorGrant(
            user_id=user_id,
            priority=priority,
            ssrc=ssrc,
            granted_mono=now_mono,
            expires_mono=now_mono + self._max_floor_duration,
            emergency=emergency,
        )
        self.grants_total += 1

        messages = [
            FloorMessage(
                msg_type=FloorMessageType.FLOOR_GRANTED,
                talkgroup_id=tg.talkgroup_id,
                recipient_id=user_id,
                sender_id=user_id,
                priority=priority,
                ssrc=ssrc,
                timestamp=now_wall,
                duration_sec=self._max_floor_duration,
                preempted_user=preempted_user,
                emergency=emergency,
            )
        ]
        for member in sorted(tg.members):
            if member == user_id:
                continue
            messages.append(
                FloorMessage(
                    msg_type=FloorMessageType.FLOOR_TAKEN,
                    talkgroup_id=tg.talkgroup_id,
                    recipient_id=member,
                    sender_id=user_id,
                    priority=priority,
                    ssrc=ssrc,
                    timestamp=now_wall,
                    duration_sec=self._max_floor_duration,
                    preempted_user=preempted_user,
                    emergency=emergency,
                )
            )
        return messages

    def _release_and_promote_locked(self, tg: TalkgroupState) -> list[FloorMessage]:
        tg.active_grant = None
        now_mono = self._clock()
        now_wall = self._wall_clock()

        if tg.queue:
            nxt = heapq.heappop(tg.queue)
            msgs = self._grant_floor_locked(
                tg=tg,
                user_id=nxt.user_id,
                priority=nxt.priority,
                ssrc=nxt.ssrc,
                now_mono=now_mono,
                now_wall=now_wall,
                emergency=nxt.emergency,
            )
            # Notify remaining queued users of updated queue positions
            for idx, q in enumerate(sorted(tg.queue), start=1):
                msgs.append(
                    FloorMessage(
                        msg_type=FloorMessageType.FLOOR_QUEUE_POSITION_INFO,
                        talkgroup_id=tg.talkgroup_id,
                        recipient_id=q.user_id,
                        sender_id=nxt.user_id,
                        priority=q.priority,
                        ssrc=q.ssrc,
                        timestamp=now_wall,
                        queue_position=idx,
                        cause=FloorCause.ANOTHER_USER_HAS_PERMISSION,
                    )
                )
            return msgs

        return [
            FloorMessage(
                msg_type=FloorMessageType.FLOOR_IDLE,
                talkgroup_id=tg.talkgroup_id,
                recipient_id=member,
                sender_id="floor-server",
                timestamp=now_wall,
            )
            for member in sorted(tg.members)
        ]

    @staticmethod
    def _queue_position_locked(tg: TalkgroupState, user_id: str) -> int:
        for idx, item in enumerate(sorted(tg.queue), start=1):
            if item.user_id == user_id:
                return idx
        return 0

    def get_active_speaker(self, talkgroup_id: str) -> Optional[str]:
        """Return the current floor holder's user_id, or None if talkgroup is IDLE."""
        with self._lock:
            self._check_timeouts_locked(talkgroup_id)
            tg = self._talkgroups.get(talkgroup_id)
            if tg is None or tg.active_grant is None:
                return None
            return tg.active_grant.user_id

    def get_talkgroup_status(self, talkgroup_id: str) -> dict[str, Any]:
        with self._lock:
            self._check_timeouts_locked(talkgroup_id)
            tg = self._talkgroups.get(talkgroup_id)
            if tg is None:
                return {
                    "talkgroup_id": talkgroup_id,
                    "state": "IDLE",
                    "active_speaker": None,
                    "members": [],
                    "queue": [],
                }
            return {
                "talkgroup_id": talkgroup_id,
                "state": "TAKEN" if tg.active_grant else "IDLE",
                "active_speaker": tg.active_grant.user_id if tg.active_grant else None,
                "active_priority": tg.active_grant.priority if tg.active_grant else None,
                "remaining_sec": round(
                    max(0.0, tg.active_grant.expires_mono - self._clock()), 3
                )
                if tg.active_grant
                else 0.0,
                "members": sorted(tg.members),
                "queue": [
                    {"user_id": q.user_id, "priority": q.priority}
                    for q in sorted(tg.queue)
                ],
            }
