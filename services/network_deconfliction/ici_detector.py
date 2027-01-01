"""Inter-Cell Interference (ICI) detector with EWMA smoothing, PCI collision analysis, and dwell timers."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from .models import (
    DetectorConfig,
    ForeignNeighborObservation,
    InterferenceSeverity,
    RanTelemetrySample,
)


@dataclass(frozen=True)
class CollisionAnalysis:
    """Co-channel PCI collision and neighbor signal-to-interference classification."""

    exact_pci_collision: bool = False
    mod3_collision: bool = False
    mod6_collision: bool = False
    mod30_collision: bool = False
    strongest_neighbor_rsrp_dbm: Optional[float] = None
    worst_sir_db: Optional[float] = None
    co_channel_neighbors: tuple[ForeignNeighborObservation, ...] = ()
    collision_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "exact_pci_collision": self.exact_pci_collision,
            "mod3_collision": self.mod3_collision,
            "mod6_collision": self.mod6_collision,
            "mod30_collision": self.mod30_collision,
            "strongest_neighbor_rsrp_dbm": (
                round(self.strongest_neighbor_rsrp_dbm, 3)
                if self.strongest_neighbor_rsrp_dbm is not None
                else None
            ),
            "worst_sir_db": round(self.worst_sir_db, 3) if self.worst_sir_db is not None else None,
            "co_channel_neighbor_count": len(self.co_channel_neighbors),
            "collision_reasons": list(self.collision_reasons),
        }


@dataclass(frozen=True)
class IciAssessment:
    """Single-cycle ICI evaluation output combining instant and dwell-confirmed severity."""

    instant_severity: InterferenceSeverity
    confirmed_severity: InterferenceSeverity
    ewma_dl_bler: Optional[float]
    ewma_ul_bler: Optional[float]
    ewma_pusch_snr_db: Optional[float]
    ewma_dl_cqi: Optional[float]
    collision: CollisionAnalysis
    reasons: tuple[str, ...]
    onset_elapsed_s: float
    clear_elapsed_s: float

    def to_dict(self) -> dict[str, object]:
        return {
            "instant_severity": self.instant_severity.value,
            "confirmed_severity": self.confirmed_severity.value,
            "ewma_dl_bler": round(self.ewma_dl_bler, 6) if self.ewma_dl_bler is not None else None,
            "ewma_ul_bler": round(self.ewma_ul_bler, 6) if self.ewma_ul_bler is not None else None,
            "ewma_pusch_snr_db": (
                round(self.ewma_pusch_snr_db, 3) if self.ewma_pusch_snr_db is not None else None
            ),
            "ewma_dl_cqi": round(self.ewma_dl_cqi, 3) if self.ewma_dl_cqi is not None else None,
            "collision": self.collision.to_dict(),
            "reasons": list(self.reasons),
            "onset_elapsed_s": round(self.onset_elapsed_s, 3),
            "clear_elapsed_s": round(self.clear_elapsed_s, 3),
        }


def _ewma(prev: Optional[float], sample: float, alpha: float) -> float:
    if prev is None:
        return sample
    return alpha * sample + (1.0 - alpha) * prev


def analyze_neighbor_collisions(
    local_pci: int,
    local_dl_arfcn: int,
    neighbors: Sequence[ForeignNeighborObservation],
    serving_rsrp_dbm: Optional[float] = None,
    co_channel_arfcn_guard: int = 667,
) -> CollisionAnalysis:
    """Classify co-channel exact, mod-3 (PSS/DMRS), mod-6, and mod-30 (UL seq group) PCI collisions.

    Uses a default FR1 co-channel ARFCN guard of 667 (~10 MHz at 15 kHz raster) so 3GPP SSB-ARFCN
    offsets inside the same 20 MHz carrier (e.g., ssb_arfcn=632352 vs dl_f_ref_arfcn=632628) are
    recognized as co-channel while adjacent non-overlapping 20 MHz channels (+1334) are excluded.
    """
    co_channel = tuple(
        n for n in neighbors if abs(n.dl_arfcn - local_dl_arfcn) <= co_channel_arfcn_guard
    )
    if not co_channel:
        return CollisionAnalysis()

    exact = False
    mod3 = False
    mod6 = False
    mod30 = False
    strongest_rsrp: Optional[float] = None
    worst_sir: Optional[float] = None
    reasons: list[str] = []

    for nb in co_channel:
        if strongest_rsrp is None or nb.rsrp_dbm > strongest_rsrp:
            strongest_rsrp = nb.rsrp_dbm

        ref_serving = nb.serving_rsrp_dbm if nb.serving_rsrp_dbm is not None else serving_rsrp_dbm
        if ref_serving is not None:
            sir = ref_serving - nb.rsrp_dbm
            if worst_sir is None or sir < worst_sir:
                worst_sir = sir

        if nb.pci == local_pci:
            exact = True
            reasons.append(f"exact_pci_collision(pci={nb.pci},arfcn={nb.dl_arfcn})")
        else:
            if nb.pci % 3 == local_pci % 3:
                mod3 = True
                reasons.append(f"mod3_collision(local={local_pci},foreign={nb.pci})")
            if nb.pci % 6 == local_pci % 6:
                mod6 = True
                reasons.append(f"mod6_collision(local={local_pci},foreign={nb.pci})")
            if nb.pci % 30 == local_pci % 30:
                mod30 = True
                reasons.append(f"mod30_collision(local={local_pci},foreign={nb.pci})")

    return CollisionAnalysis(
        exact_pci_collision=exact,
        mod3_collision=mod3,
        mod6_collision=mod6,
        mod30_collision=mod30,
        strongest_neighbor_rsrp_dbm=strongest_rsrp,
        worst_sir_db=worst_sir,
        co_channel_neighbors=co_channel,
        collision_reasons=tuple(reasons),
    )


class IciDetector:
    """EWMA + hysteresis/dwell ICI detector supporting DU-only, CU-CP-only, or fused signals."""

    def __init__(
        self,
        local_pci: int,
        local_dl_arfcn: int,
        config: Optional[DetectorConfig] = None,
        *,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._local_pci = int(local_pci)
        self._local_dl_arfcn = int(local_dl_arfcn)
        self._cfg = config or DetectorConfig()
        self._clock = clock or time.monotonic

        self._ewma_dl_bler: Optional[float] = None
        self._ewma_ul_bler: Optional[float] = None
        self._ewma_pusch_snr_db: Optional[float] = None
        self._ewma_dl_cqi: Optional[float] = None

        self._confirmed: InterferenceSeverity = InterferenceSeverity.CLEAN
        self._onset_since: Optional[float] = None
        self._clear_since: Optional[float] = None
        self._flaps_suppressed: int = 0
        self._last_assessment: Optional[IciAssessment] = None

    @property
    def confirmed_severity(self) -> InterferenceSeverity:
        return self._confirmed

    @property
    def flaps_suppressed(self) -> int:
        return self._flaps_suppressed

    @property
    def last_assessment(self) -> Optional[IciAssessment]:
        return self._last_assessment

    def reset(self) -> None:
        """Reset all EWMA filters and dwell timers to clean initial state."""
        self._ewma_dl_bler = None
        self._ewma_ul_bler = None
        self._ewma_pusch_snr_db = None
        self._ewma_dl_cqi = None
        self._confirmed = InterferenceSeverity.CLEAN
        self._onset_since = None
        self._clear_since = None
        self._last_assessment = None

    def _classify_telemetry(self, reasons: list[str]) -> InterferenceSeverity:
        if self._ewma_dl_bler is None:
            return InterferenceSeverity.CLEAN

        cfg = self._cfg
        sev = InterferenceSeverity.CLEAN

        if self._ewma_dl_bler >= cfg.severe_dl_bler:
            sev = InterferenceSeverity.SEVERE_ICI
            reasons.append(f"dl_bler_severe({self._ewma_dl_bler:.3f}>={cfg.severe_dl_bler:.3f})")
        elif self._ewma_dl_bler >= cfg.mild_dl_bler:
            sev = max(sev, InterferenceSeverity.MILD_ICI, key=lambda s: s.rank)
            reasons.append(f"dl_bler_mild({self._ewma_dl_bler:.3f}>={cfg.mild_dl_bler:.3f})")

        if self._ewma_ul_bler is not None:
            if self._ewma_ul_bler >= cfg.severe_ul_bler:
                sev = max(sev, InterferenceSeverity.SEVERE_ICI, key=lambda s: s.rank)
                reasons.append(f"ul_bler_severe({self._ewma_ul_bler:.3f}>={cfg.severe_ul_bler:.3f})")
            elif self._ewma_ul_bler >= cfg.mild_ul_bler:
                sev = max(sev, InterferenceSeverity.MILD_ICI, key=lambda s: s.rank)
                reasons.append(f"ul_bler_mild({self._ewma_ul_bler:.3f}>={cfg.mild_ul_bler:.3f})")

        if self._ewma_pusch_snr_db is not None:
            if self._ewma_pusch_snr_db <= cfg.severe_pusch_snr_db:
                sev = max(sev, InterferenceSeverity.SEVERE_ICI, key=lambda s: s.rank)
                reasons.append(f"pusch_snr_severe({self._ewma_pusch_snr_db:.2f}<={cfg.severe_pusch_snr_db:.2f})")
            elif self._ewma_pusch_snr_db <= cfg.mild_pusch_snr_db:
                sev = max(sev, InterferenceSeverity.MILD_ICI, key=lambda s: s.rank)
                reasons.append(f"pusch_snr_mild({self._ewma_pusch_snr_db:.2f}<={cfg.mild_pusch_snr_db:.2f})")

        if self._ewma_dl_cqi is not None:
            if self._ewma_dl_cqi <= cfg.severe_cqi:
                sev = max(sev, InterferenceSeverity.SEVERE_ICI, key=lambda s: s.rank)
                reasons.append(f"dl_cqi_severe({self._ewma_dl_cqi:.2f}<={cfg.severe_cqi:.2f})")
            elif self._ewma_dl_cqi <= cfg.mild_cqi:
                sev = max(sev, InterferenceSeverity.MILD_ICI, key=lambda s: s.rank)
                reasons.append(f"dl_cqi_mild({self._ewma_dl_cqi:.2f}<={cfg.mild_cqi:.2f})")

        return sev

    def _classify_neighbors(
        self, collision: CollisionAnalysis, reasons: list[str]
    ) -> InterferenceSeverity:
        if not collision.co_channel_neighbors:
            return InterferenceSeverity.CLEAN

        cfg = self._cfg
        sev = InterferenceSeverity.CLEAN
        reasons.extend(collision.collision_reasons)

        if collision.exact_pci_collision:
            return InterferenceSeverity.CRITICAL_COLLISION

        has_mod_collision = collision.mod3_collision or collision.mod6_collision or collision.mod30_collision

        if collision.strongest_neighbor_rsrp_dbm is not None:
            rsrp = collision.strongest_neighbor_rsrp_dbm
            if rsrp >= cfg.critical_neighbor_rsrp_dbm and has_mod_collision:
                reasons.append(f"neighbor_rsrp_critical_with_mod({rsrp:.1f}>={cfg.critical_neighbor_rsrp_dbm:.1f})")
                return InterferenceSeverity.CRITICAL_COLLISION
            if rsrp >= cfg.severe_neighbor_rsrp_dbm:
                sev = max(sev, InterferenceSeverity.SEVERE_ICI, key=lambda s: s.rank)
                reasons.append(f"neighbor_rsrp_severe({rsrp:.1f}>={cfg.severe_neighbor_rsrp_dbm:.1f})")
            elif rsrp >= cfg.mild_neighbor_rsrp_dbm:
                sev = max(sev, InterferenceSeverity.MILD_ICI, key=lambda s: s.rank)
                reasons.append(f"neighbor_rsrp_mild({rsrp:.1f}>={cfg.mild_neighbor_rsrp_dbm:.1f})")

        if collision.worst_sir_db is not None:
            sir = collision.worst_sir_db
            if sir <= cfg.severe_sir_db:
                sev = max(sev, InterferenceSeverity.SEVERE_ICI, key=lambda s: s.rank)
                reasons.append(f"sir_severe({sir:.1f}<={cfg.severe_sir_db:.1f})")
            elif sir <= cfg.mild_sir_db:
                sev = max(sev, InterferenceSeverity.MILD_ICI, key=lambda s: s.rank)
                reasons.append(f"sir_mild({sir:.1f}<={cfg.mild_sir_db:.1f})")

        # Mod-3/mod-6/mod-30 collision on co-channel elevates at least to MILD_ICI proactively.
        if has_mod_collision and sev == InterferenceSeverity.CLEAN:
            sev = InterferenceSeverity.MILD_ICI

        return sev

    def update(
        self,
        telemetry: Optional[RanTelemetrySample] = None,
        neighbors: Sequence[ForeignNeighborObservation] = (),
    ) -> IciAssessment:
        """Ingest telemetry and/or neighbor observations and return hysteresis-filtered ICI assessment."""
        now = self._clock()
        alpha = self._cfg.ewma_alpha

        if telemetry is not None:
            self._ewma_dl_bler = _ewma(self._ewma_dl_bler, max(0.0, min(1.0, telemetry.dl_bler)), alpha)
            self._ewma_ul_bler = _ewma(self._ewma_ul_bler, max(0.0, min(1.0, telemetry.ul_bler)), alpha)
            self._ewma_pusch_snr_db = _ewma(self._ewma_pusch_snr_db, telemetry.pusch_snr_db, alpha)
            self._ewma_dl_cqi = _ewma(self._ewma_dl_cqi, telemetry.dl_cqi, alpha)

        serving_rsrp = telemetry.serving_rsrp_dbm if telemetry is not None else None
        collision = analyze_neighbor_collisions(
            self._local_pci,
            self._local_dl_arfcn,
            neighbors,
            serving_rsrp_dbm=serving_rsrp,
        )

        reasons: list[str] = []
        tel_sev = self._classify_telemetry(reasons)
        nb_sev = self._classify_neighbors(collision, reasons)

        instant = max(tel_sev, nb_sev, key=lambda s: s.rank)
        # Fused escalation: severe telemetry + co-channel mod collision indicates critical collision.
        if (
            tel_sev == InterferenceSeverity.SEVERE_ICI
            and (collision.mod3_collision or collision.mod6_collision or collision.mod30_collision)
            and (
                collision.strongest_neighbor_rsrp_dbm is not None
                and collision.strongest_neighbor_rsrp_dbm >= self._cfg.severe_neighbor_rsrp_dbm
            )
        ):
            instant = InterferenceSeverity.CRITICAL_COLLISION
            reasons.append("fused_severe_telemetry_and_mod_collision")

        onset_elapsed = 0.0
        clear_elapsed = 0.0

        if instant.rank > self._confirmed.rank:
            # Escalation candidate: reset clear timer, advance onset dwell timer.
            if self._clear_since is not None:
                self._flaps_suppressed += 1
                self._clear_since = None
            if self._onset_since is None:
                self._onset_since = now
            onset_elapsed = max(0.0, now - self._onset_since)
            if onset_elapsed >= self._cfg.onset_dwell_s:
                self._confirmed = instant
                self._onset_since = None
        elif instant.rank < self._confirmed.rank:
            # De-escalation candidate: reset onset timer, advance clear dwell timer.
            if self._onset_since is not None:
                self._flaps_suppressed += 1
                self._onset_since = None
            if self._clear_since is None:
                self._clear_since = now
            clear_elapsed = max(0.0, now - self._clear_since)
            if clear_elapsed >= self._cfg.clear_dwell_s:
                self._confirmed = instant
                self._clear_since = None
        else:
            # Steady at confirmed severity; if an in-flight onset or clear aborted, count flap prevented.
            if self._onset_since is not None:
                self._flaps_suppressed += 1
                self._onset_since = None
            if self._clear_since is not None:
                self._flaps_suppressed += 1
                self._clear_since = None

        assessment = IciAssessment(
            instant_severity=instant,
            confirmed_severity=self._confirmed,
            ewma_dl_bler=self._ewma_dl_bler,
            ewma_ul_bler=self._ewma_ul_bler,
            ewma_pusch_snr_db=self._ewma_pusch_snr_db,
            ewma_dl_cqi=self._ewma_dl_cqi,
            collision=collision,
            reasons=tuple(reasons),
            onset_elapsed_s=onset_elapsed,
            clear_elapsed_s=clear_elapsed,
        )
        self._last_assessment = assessment
        return assessment
