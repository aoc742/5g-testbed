"""Atomic One-Tap Soldier Battle-Drill Presets & Execution Engine.

Requirement: MOB-OPS-002
Defines 5 tactical battle-drill presets that expand into ordered, DEF-OAM-001
HMAC-SHA256 signed OCUDU remote-control payloads + PACE tier policies:
  1. convoy_otm            — Active mobility posture, moderate LPI, auto anti-jam
  2. emcon_silent_approach — Instant zero-emission RF silence + DTN holdover
  3. isr_surge             — High-UL ISR surge, UAC mission-priority bypass
  4. fob_overwatch         — Minimal-beacon LPI + stealth power + full-auto EW
  5. emergency_zeroize     — Mandatory two-step safety confirmation -> RF mute + key wipe
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from services.soldier_c2_console.ocudu_oam_client import OcuduOamClient

logger = logging.getLogger("ocudu.mobile.battle_drills")

ZEROIZE_CONFIRM_PHRASE = "CONFIRM-ZEROIZE"
ZEROIZE_CHALLENGE_TTL_S = 30.0


class BattleDrillError(Exception):
    """Base error for Battle-Drill execution."""


class UnknownBattleDrillError(BattleDrillError):
    """Raised when an unknown drill identifier is requested."""


class ZeroizeConfirmationError(BattleDrillError):
    """Raised when emergency_zeroize is invoked without valid two-step confirmation."""


class BattleDrillId(str, Enum):
    CONVOY_OTM = "convoy_otm"
    EMCON_SILENT_APPROACH = "emcon_silent_approach"
    ISR_SURGE = "isr_surge"
    FOB_OVERWATCH = "fob_overwatch"
    EMERGENCY_ZEROIZE = "emergency_zeroize"


@dataclass(frozen=True)
class PacePolicyDirective:
    """PACE tier policy coupled to a Battle-Drill posture."""

    target_tier: str  # P | A | C | E | ZEROIZED
    bubble_health_hint: str  # GREEN | AMBER | RED
    tx_allowed: bool
    shed_traffic_classes: tuple[str, ...]
    preserve_traffic_classes: tuple[str, ...]
    dtn_store_and_forward: bool
    auto_escalate_on_jam: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_tier": self.target_tier,
            "bubble_health_hint": self.bubble_health_hint,
            "tx_allowed": self.tx_allowed,
            "shed_traffic_classes": list(self.shed_traffic_classes),
            "preserve_traffic_classes": list(self.preserve_traffic_classes),
            "dtn_store_and_forward": self.dtn_store_and_forward,
            "auto_escalate_on_jam": self.auto_escalate_on_jam,
        }


@dataclass(frozen=True)
class BattleDrillSpec:
    """Complete atomic definition of a soldier one-tap Battle-Drill."""

    drill_id: BattleDrillId
    label: str
    short_code: str
    description: str
    severity: str  # normal | caution | critical
    requires_two_step_confirm: bool
    pace_policy: PacePolicyDirective
    commands: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "drill_id": self.drill_id.value,
            "label": self.label,
            "short_code": self.short_code,
            "description": self.description,
            "severity": self.severity,
            "requires_two_step_confirm": self.requires_two_step_confirm,
            "pace_policy": self.pace_policy.to_dict(),
            "commands": [dict(c) for c in self.commands],
        }


BATTLE_DRILLS: dict[BattleDrillId, BattleDrillSpec] = {
    BattleDrillId.CONVOY_OTM: BattleDrillSpec(
        drill_id=BattleDrillId.CONVOY_OTM,
        label="CONVOY OTM",
        short_code="OTM",
        description="Active mobile bubble with moderate LPI, 3 dB TX backoff, auto anti-jam, and unrestricted convoy UE access.",
        severity="normal",
        requires_two_step_confirm=False,
        pace_policy=PacePolicyDirective(
            target_tier="P",
            bubble_health_hint="GREEN",
            tx_allowed=True,
            shed_traffic_classes=(),
            preserve_traffic_classes=("c2_cot", "mcptt_voice", "isr_fmv", "bulk_data"),
            dtn_store_and_forward=True,
            auto_escalate_on_jam=True,
        ),
        commands=(
            {"cmd": "emcon_set", "mode": "active"},
            {
                "cmd": "lpi_set",
                "ssb_period_ms": 40,
                "ssb_beam_mask": 255,
                "sib1_period_ms": 40,
                "on_demand_sib1_only": False,
            },
            {
                "cmd": "stealth_power_set",
                "tx_backoff_db": 3.0,
                "ul_sinr_backoff_db": 1.5,
                "ul_power_cap_db": 12.0,
            },
            {"cmd": "antijam_notch_set", "cell_index": 0, "mode": "auto"},
            {"cmd": "uac_barring_set", "enabled": False},
            {
                "cmd": "ooda_policy_set",
                "autonomy_mode": "semi_auto",
                "auto_notch": True,
                "auto_escape": True,
                "pace_escalation_enabled": True,
                "mobility_profile": "convoy_otm",
            },
        ),
    ),
    BattleDrillId.EMCON_SILENT_APPROACH: BattleDrillSpec(
        drill_id=BattleDrillId.EMCON_SILENT_APPROACH,
        label="EMCON SILENT",
        short_code="EMCON",
        description="Immediate zero-emission RF silence with 120 s UE holdover, max LPI/stealth pre-arming, and DTN CoT buffering.",
        severity="caution",
        requires_two_step_confirm=False,
        pace_policy=PacePolicyDirective(
            target_tier="E",
            bubble_health_hint="AMBER",
            tx_allowed=False,
            shed_traffic_classes=("isr_fmv", "bulk_data", "mcptt_voice"),
            preserve_traffic_classes=("c2_cot",),
            dtn_store_and_forward=True,
            auto_escalate_on_jam=False,
        ),
        commands=(
            {
                "cmd": "stealth_power_set",
                "tx_backoff_db": 24.0,
                "ul_sinr_backoff_db": 12.0,
                "ul_power_cap_db": -6.0,
            },
            {
                "cmd": "lpi_set",
                "ssb_period_ms": 160,
                "ssb_beam_mask": 1,
                "sib1_period_ms": 160,
                "on_demand_sib1_only": True,
            },
            {"cmd": "emcon_set", "mode": "rx_only_silent", "holdover_ms": 120000},
            {"cmd": "antijam_notch_set", "cell_index": 0, "mode": "auto"},
            {
                "cmd": "uac_barring_set",
                "enabled": True,
                "uac_barring_factor": "p00",
                "uac_barring_time_s": 128,
                "uac_barring_for_access_identity": "0000000",
                "per_cat_list": [3, 7],
            },
            {
                "cmd": "ooda_policy_set",
                "autonomy_mode": "passive_listen",
                "auto_notch": True,
                "auto_escape": False,
                "pace_escalation_enabled": False,
                "mobility_profile": "silent_approach",
            },
        ),
    ),
    BattleDrillId.ISR_SURGE: BattleDrillSpec(
        drill_id=BattleDrillId.ISR_SURGE,
        label="ISR SURGE",
        short_code="ISR",
        description="Full nominal RF power for UAS/FMV uplink surge, UAC barring normal UEs while exempting Mission Priority AI 1,2,11-15.",
        severity="normal",
        requires_two_step_confirm=False,
        pace_policy=PacePolicyDirective(
            target_tier="P",
            bubble_health_hint="GREEN",
            tx_allowed=True,
            shed_traffic_classes=("bulk_data",),
            preserve_traffic_classes=("c2_cot", "mcptt_voice", "isr_fmv"),
            dtn_store_and_forward=False,
            auto_escalate_on_jam=True,
        ),
        commands=(
            {"cmd": "emcon_set", "mode": "active"},
            {
                "cmd": "lpi_set",
                "ssb_period_ms": 20,
                "ssb_beam_mask": 18446744073709551615,
                "sib1_period_ms": 20,
                "on_demand_sib1_only": False,
            },
            {
                "cmd": "stealth_power_set",
                "tx_backoff_db": 0.0,
                "ul_sinr_backoff_db": 0.0,
                "ul_power_cap_db": None,
            },
            {"cmd": "antijam_notch_set", "cell_index": 0, "mode": "auto"},
            {
                "cmd": "uac_barring_set",
                "enabled": True,
                "uac_barring_factor": "p00",
                "uac_barring_time_s": 64,
                "uac_barring_for_access_identity": "0000000",
                "per_cat_list": [3, 7],
            },
            {
                "cmd": "ooda_policy_set",
                "autonomy_mode": "full_auto",
                "auto_notch": True,
                "auto_escape": True,
                "pace_escalation_enabled": True,
                "tdd_profile": "isr_ul_heavy_5ms",
            },
        ),
    ),
    BattleDrillId.FOB_OVERWATCH: BattleDrillSpec(
        drill_id=BattleDrillId.FOB_OVERWATCH,
        label="FOB OVERWATCH",
        short_code="FOB",
        description="Minimal-beacon low-signature perimeter defense, 12 dB DL stealth backoff, selective UAC throttle, autonomous EW OODA.",
        severity="caution",
        requires_two_step_confirm=False,
        pace_policy=PacePolicyDirective(
            target_tier="P",
            bubble_health_hint="GREEN",
            tx_allowed=True,
            shed_traffic_classes=("bulk_data",),
            preserve_traffic_classes=("c2_cot", "mcptt_voice", "isr_fmv"),
            dtn_store_and_forward=True,
            auto_escalate_on_jam=True,
        ),
        commands=(
            {"cmd": "emcon_set", "mode": "tx_minimal_beacon"},
            {
                "cmd": "lpi_set",
                "ssb_period_ms": 80,
                "ssb_beam_mask": 15,
                "sib1_period_ms": 160,
                "on_demand_sib1_only": True,
            },
            {
                "cmd": "stealth_power_set",
                "tx_backoff_db": 12.0,
                "ul_sinr_backoff_db": 6.0,
                "ul_power_cap_db": 0.0,
            },
            {"cmd": "antijam_notch_set", "cell_index": 0, "mode": "auto"},
            {
                "cmd": "uac_barring_set",
                "enabled": True,
                "uac_barring_factor": "p25",
                "uac_barring_time_s": 32,
                "uac_barring_for_access_identity": "0000000",
                "per_cat_list": [3, 7],
            },
            {
                "cmd": "ooda_policy_set",
                "autonomy_mode": "full_auto",
                "auto_notch": True,
                "auto_escape": True,
                "pace_escalation_enabled": True,
                "mobility_profile": "fob_overwatch",
            },
        ),
    ),
    BattleDrillId.EMERGENCY_ZEROIZE: BattleDrillSpec(
        drill_id=BattleDrillId.EMERGENCY_ZEROIZE,
        label="EMERGENCY ZEROIZE",
        short_code="ZEROIZE",
        description="IRREVERSIBLE TWO-STEP ACTION: Kills all RF emissions and deterministically wipes all RAN/OFH/IPsec/MDL key material.",
        severity="critical",
        requires_two_step_confirm=True,
        pace_policy=PacePolicyDirective(
            target_tier="E",
            bubble_health_hint="RED",
            tx_allowed=False,
            shed_traffic_classes=("c2_cot", "mcptt_voice", "isr_fmv", "bulk_data"),
            preserve_traffic_classes=(),
            dtn_store_and_forward=False,
            auto_escalate_on_jam=False,
        ),
        commands=(
            {"cmd": "emcon_set", "mode": "rx_only_silent", "holdover_ms": 0},
            {"cmd": "emergency_zeroize", "confirm": True},
        ),
    ),
}


@dataclass(frozen=True)
class ZeroizeChallenge:
    """Short-lived one-time confirmation challenge for two-step emergency zeroize."""

    confirm_token: str
    confirm_phrase: str
    issued_at_s: float
    expires_at_s: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "confirm_token": self.confirm_token,
            "confirm_phrase": self.confirm_phrase,
            "expires_in_s": max(0.0, round(self.expires_at_s - self.issued_at_s, 1)),
        }


@dataclass(frozen=True)
class DrillExecutionReport:
    """Structured result from executing a Battle-Drill."""

    drill_id: str
    label: str
    executed_at_utc: str
    pace_policy: dict[str, Any]
    commands_sent: list[dict[str, Any]]
    responses: list[dict[str, Any]]
    zeroized: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "drill_id": self.drill_id,
            "label": self.label,
            "executed_at_utc": self.executed_at_utc,
            "pace_policy": self.pace_policy,
            "commands_count": len(self.commands_sent),
            "commands_executed": [c.get("cmd") for c in self.commands_sent],
            "responses": self.responses,
            "zeroized": self.zeroized,
        }


def get_battle_drill(drill_id: str | BattleDrillId) -> BattleDrillSpec:
    """Lookup a Battle-Drill preset by enum or string identifier."""
    if isinstance(drill_id, BattleDrillId):
        return BATTLE_DRILLS[drill_id]
    try:
        key = BattleDrillId(str(drill_id).strip().lower())
    except ValueError as exc:
        raise UnknownBattleDrillError(
            f"Unknown battle drill {drill_id!r}; valid drills: {[d.value for d in BattleDrillId]}"
        ) from exc
    return BATTLE_DRILLS[key]


def list_battle_drills() -> list[dict[str, Any]]:
    """Return metadata for all 5 registered soldier Battle-Drills."""
    return [spec.to_dict() for spec in BATTLE_DRILLS.values()]


class BattleDrillEngine:
    """Stateful executor translating Battle-Drill taps into signed OCUDU OAM batches."""

    def __init__(
        self,
        oam_client: OcuduOamClient,
        *,
        clock_s: Callable[[], float] | None = None,
        challenge_ttl_s: float = ZEROIZE_CHALLENGE_TTL_S,
    ) -> None:
        self.oam_client = oam_client
        self._clock_s = clock_s or time.monotonic
        self._challenge_ttl_s = float(challenge_ttl_s)
        self.active_drill: BattleDrillId = BattleDrillId.CONVOY_OTM
        self.active_pace_policy: PacePolicyDirective = BATTLE_DRILLS[BattleDrillId.CONVOY_OTM].pace_policy
        self.zeroized: bool = False
        self.history: list[DrillExecutionReport] = []
        self._pending_challenge: ZeroizeChallenge | None = None

    def request_zeroize_challenge(self) -> ZeroizeChallenge:
        """Step 1 of mandatory two-step confirmation for emergency_zeroize."""
        now = self._clock_s()
        challenge = ZeroizeChallenge(
            confirm_token=secrets.token_hex(16),
            confirm_phrase=ZEROIZE_CONFIRM_PHRASE,
            issued_at_s=now,
            expires_at_s=now + self._challenge_ttl_s,
        )
        self._pending_challenge = challenge
        logger.warning(
            json.dumps(
                {
                    "event": "zeroize_challenge_issued",
                    "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "expires_in_s": self._challenge_ttl_s,
                },
                sort_keys=True,
            )
        )
        return challenge

    def _validate_zeroize_confirmation(
        self,
        *,
        confirm: bool,
        confirm_token: str | None,
        confirm_phrase: str | None,
    ) -> None:
        if confirm is not True:
            raise ZeroizeConfirmationError(
                "emergency_zeroize refused: explicit confirm=True is mandatory"
            )
        challenge = self._pending_challenge
        if challenge is None:
            raise ZeroizeConfirmationError(
                "emergency_zeroize refused: no active two-step challenge (call request_zeroize_challenge first)"
            )
        now = self._clock_s()
        if now > challenge.expires_at_s:
            self._pending_challenge = None
            raise ZeroizeConfirmationError(
                "emergency_zeroize refused: two-step confirmation challenge expired"
            )
        if not confirm_token or not hmac.compare_digest(challenge.confirm_token, str(confirm_token)):
            raise ZeroizeConfirmationError(
                "emergency_zeroize refused: invalid two-step confirmation token"
            )
        if confirm_phrase is not None and str(confirm_phrase).strip() != challenge.confirm_phrase:
            raise ZeroizeConfirmationError(
                f"emergency_zeroize refused: confirm_phrase must equal {challenge.confirm_phrase!r}"
            )
        # Single-use token: consume immediately upon verification.
        self._pending_challenge = None

    def execute_drill(
        self,
        drill_id: str | BattleDrillId,
        *,
        actor: str | None = None,
        confirm: bool = False,
        confirm_token: str | None = None,
        confirm_phrase: str | None = None,
    ) -> DrillExecutionReport:
        """Execute an atomic Battle-Drill, signing every OCUDU command with DEF-OAM-001 HMAC."""
        spec = get_battle_drill(drill_id)

        if spec.requires_two_step_confirm:
            self._validate_zeroize_confirmation(
                confirm=confirm,
                confirm_token=confirm_token,
                confirm_phrase=confirm_phrase,
            )

        executed_commands: list[dict[str, Any]] = []
        responses: list[dict[str, Any]] = []

        for raw_cmd in spec.commands:
            payload = dict(raw_cmd)
            resp = self.oam_client.execute(payload, actor=actor)
            executed_commands.append(payload)
            responses.append(resp)

        self.active_drill = spec.drill_id
        self.active_pace_policy = spec.pace_policy
        if spec.drill_id == BattleDrillId.EMERGENCY_ZEROIZE:
            self.zeroized = True

        ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        report = DrillExecutionReport(
            drill_id=spec.drill_id.value,
            label=spec.label,
            executed_at_utc=ts_utc,
            pace_policy=spec.pace_policy.to_dict(),
            commands_sent=executed_commands,
            responses=responses,
            zeroized=self.zeroized,
        )
        self.history.append(report)
        logger.info(
            json.dumps(
                {
                    "event": "battle_drill_executed",
                    "ts_utc": ts_utc,
                    "drill_id": spec.drill_id.value,
                    "pace_tier": spec.pace_policy.target_tier,
                    "commands_count": len(executed_commands),
                    "zeroized": self.zeroized,
                },
                sort_keys=True,
            )
        )
        return report
