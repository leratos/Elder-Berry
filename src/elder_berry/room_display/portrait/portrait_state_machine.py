"""PortraitStateMachine -- Ablauf des Grusel-Portraits (Phase 111, E5, §4.4).

Reine Logik, keine Hardware, keine pygame-Abhaengigkeit; die Zeit kommt als
Argument (``now``, monotone Sekunden). :class:`PortraitMode` fuettert sie mit
dem Naeherungszustand und den Meldungen des Worker-Threads.

Phasen::

    IDLE <-> IDLE_VARIANT                 Standardgemaelde, Ausloesung scharf
    -> CAPTURE                            Blitz, Aufnahme im Worker
    -> GENERATING                         Wartefolge, genau eine Anfrage
    -> REVEAL                             Tuer, Enthuellung, Haltezeit
    -> COOLDOWN                           Ueberblendung zurueck -> IDLE
    CAPTURE/GENERATING -> FALLBACK        Tuerschlag, Schockbild -> IDLE

Ausloesung (#1767 "pro Anwesenheit ein Zyklus"): FOCUSED, solange
``armed``. Nach einer Ausloesung ist der Rahmen erst wieder scharf, wenn
(a) die Anzeige zurueck im Leerlauf ist, (b) ununterbrochen AWAY seit
``rearm_away_s``, (c) ``min_cycle_s`` seit der letzten Ausloesung vergangen
sind und (d) keine Anfrage mehr laeuft (der Worker ist frei). UNKNOWN
(Sensorfehler, kein Sensor) loest nie aus und schaerft nie.

Rueckfall ohne Aufnahme und ohne API-Aufruf: Kredit-Sperre (nach
CREDIT_EXHAUSTED bis zum Neustart), lokale Obergrenze je gleitender Stunde
oder fehlende Kamera/fehlender Generator (``unavailable``).
"""

from __future__ import annotations

import logging
import random
from collections import deque
from dataclasses import dataclass
from enum import Enum

from elder_berry.avatar.attention import AttentionState
from elder_berry.room_display.portrait.house_timeline import (
    FALLBACK_S,
    REVEAL_S,
    HouseTimeline,
)

logger = logging.getLogger(__name__)

#: Rueckfall ohne Aufnahme beginnt mit dieser Hauszeit (nach dem Blitz).
_NO_CAPTURE_HOUSE_OFFSET_S = 0.5


class PortraitPhase(Enum):
    IDLE = "idle"
    IDLE_VARIANT = "idle_variant"
    CAPTURE = "capture"
    GENERATING = "generating"
    REVEAL = "reveal"
    FALLBACK = "fallback"
    COOLDOWN = "cooldown"


class FallbackReason(Enum):
    NO_FACE = "no_face"
    REFUSED = "refused"
    ERROR = "error"
    TIMEOUT = "timeout"
    CREDIT_EXHAUSTED = "credit_exhausted"
    CREDIT_LOCKED = "credit_locked"
    HOURLY_LIMIT = "hourly_limit"
    CAMERA_ERROR = "camera_error"
    UNAVAILABLE = "unavailable"


#: Phasen, in denen ein Zyklus laeuft (Worker-Meldungen werden angenommen).
ACTIVE_PHASES = frozenset({PortraitPhase.CAPTURE, PortraitPhase.GENERATING})
_IDLE_PHASES = frozenset({PortraitPhase.IDLE, PortraitPhase.IDLE_VARIANT})


@dataclass(frozen=True)
class PortraitTimings:
    timeout_s: float = 90.0
    rearm_away_s: float = 3.0
    min_cycle_s: float = 20.0
    hourly_limit: int = 40
    reveal_min_s: float = 30.0
    reveal_max_s: float = 90.0
    cooldown_s: float = 1.0
    idle_variant_min_s: float = 45.0
    idle_variant_max_s: float = 120.0
    idle_variant_s: float = 4.0


class PortraitStateMachine:
    """Zustand eines Rahmens; siehe Modul-Docstring."""

    def __init__(
        self, timings: PortraitTimings, *, rng: random.Random | None = None
    ) -> None:
        self._t = timings
        self._rng = rng if rng is not None else random.Random()
        self.timeline = HouseTimeline()
        self._phase = PortraitPhase.IDLE
        self._phase_at = 0.0
        self._armed = True
        self._cycle = 0
        self._trigger_at: float | None = None
        self._away_since: float | None = None
        self._fallback_at: float | None = None
        self._fallback_house_time = 0.0
        self._fallback_reason: FallbackReason | None = None
        self._credit_locked = False
        self._api_calls: deque[float] = deque()
        self._next_variant_at: float | None = None
        self._painting_ready = False

    # ------------------------------------------------------------------
    # Zustand
    # ------------------------------------------------------------------

    @property
    def timings(self) -> PortraitTimings:
        return self._t

    @property
    def phase(self) -> PortraitPhase:
        return self._phase

    @property
    def phase_at(self) -> float:
        return self._phase_at

    @property
    def cycle(self) -> int:
        return self._cycle

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def credit_locked(self) -> bool:
        return self._credit_locked

    @property
    def trigger_at(self) -> float | None:
        return self._trigger_at

    @property
    def fallback_at(self) -> float | None:
        return self._fallback_at

    @property
    def fallback_house_time(self) -> float:
        return self._fallback_house_time

    @property
    def fallback_reason(self) -> FallbackReason | None:
        return self._fallback_reason

    def api_calls_last_hour(self, now: float) -> int:
        self._prune(now)
        return len(self._api_calls)

    def _set(self, phase: PortraitPhase, now: float) -> None:
        if phase is not self._phase:
            logger.info("Portrait: %s -> %s", self._phase.value, phase.value)
        self._phase = phase
        self._phase_at = now

    def _prune(self, now: float) -> None:
        while self._api_calls and now - self._api_calls[0] >= 3600.0:
            self._api_calls.popleft()

    # ------------------------------------------------------------------
    # Takt
    # ------------------------------------------------------------------

    def tick(self, now: float, attention: AttentionState, *, worker_busy: bool) -> bool:
        """Zeit fortschreiben. True = jetzt ausloesen (dann :meth:`trigger`)."""
        self._track_away(now, attention)
        phase = self._phase
        if phase in ACTIVE_PHASES:
            self._tick_active(now)
        elif phase is PortraitPhase.REVEAL:
            self._tick_reveal(now, attention)
        elif phase is PortraitPhase.FALLBACK:
            if self._fallback_at is not None and now - self._fallback_at >= FALLBACK_S:
                self._enter_idle(now)
        elif phase is PortraitPhase.COOLDOWN:
            if now - self._phase_at >= self._t.cooldown_s:
                self._enter_idle(now)
        if self._phase in _IDLE_PHASES:
            self._tick_idle_variant(now)
            if not self._armed and self._may_rearm(now, worker_busy):
                self._armed = True
                logger.info("Portrait: wieder scharf.")
            if self._armed and attention is AttentionState.FOCUSED:
                return True
        return False

    def _track_away(self, now: float, attention: AttentionState) -> None:
        if attention is AttentionState.AWAY:
            if self._away_since is None:
                self._away_since = now
        else:
            self._away_since = None

    def _may_rearm(self, now: float, worker_busy: bool) -> bool:
        if worker_busy or self._away_since is None:
            return False
        if now - self._away_since < self._t.rearm_away_s:
            return False
        return self._trigger_at is None or now - self._trigger_at >= self._t.min_cycle_s

    def _tick_active(self, now: float) -> None:
        door_at = self.timeline.door_at
        if self._painting_ready and door_at is not None and now >= door_at:
            self._set(PortraitPhase.REVEAL, now)
            return
        if (
            not self._painting_ready
            and self._trigger_at is not None
            and now - self._trigger_at >= self._t.timeout_s
        ):
            logger.warning(
                "Portrait: Zeitlimit %.0f s erreicht -- Rueckfall.", self._t.timeout_s
            )
            self._enter_fallback(now, FallbackReason.TIMEOUT)

    def _tick_reveal(self, now: float, attention: AttentionState) -> None:
        shown = now - self._phase_at
        if shown >= self._t.reveal_max_s:
            self._set(PortraitPhase.COOLDOWN, now)
            return
        someone_there = attention in (AttentionState.PRESENT, AttentionState.FOCUSED)
        if shown >= max(self._t.reveal_min_s, REVEAL_S) and not someone_there:
            self._set(PortraitPhase.COOLDOWN, now)

    def _tick_idle_variant(self, now: float) -> None:
        if self._t.idle_variant_s <= 0:
            return
        if self._phase is PortraitPhase.IDLE_VARIANT:
            if now - self._phase_at >= self._t.idle_variant_s:
                self._set(PortraitPhase.IDLE, now)
                self._schedule_variant(now)
            return
        if self._next_variant_at is None:
            self._schedule_variant(now)
        elif now >= self._next_variant_at:
            self._next_variant_at = None
            self._set(PortraitPhase.IDLE_VARIANT, now)

    def _schedule_variant(self, now: float) -> None:
        self._next_variant_at = now + self._rng.uniform(
            self._t.idle_variant_min_s, self._t.idle_variant_max_s
        )

    def _enter_idle(self, now: float) -> None:
        self.timeline.reset()
        self._painting_ready = False
        self._fallback_at = None
        self._set(PortraitPhase.IDLE, now)
        self._schedule_variant(now)

    def _enter_fallback(
        self, now: float, reason: FallbackReason, house_time: float | None = None
    ) -> None:
        self._fallback_reason = reason
        self._fallback_at = now
        self._fallback_house_time = (
            self.timeline.house_time(now) if house_time is None else house_time
        )
        self._set(PortraitPhase.FALLBACK, now)

    # ------------------------------------------------------------------
    # Ereignisse
    # ------------------------------------------------------------------

    def trigger(
        self, now: float, *, unavailable: bool = False
    ) -> FallbackReason | None:
        """Ausloesung. ``None`` = Aufnahme starten (Phase CAPTURE, neue
        :attr:`cycle`), sonst der Grund fuer den Rueckfall ohne Aufnahme."""
        if self._phase not in _IDLE_PHASES or not self._armed:
            raise RuntimeError(f"trigger() in Phase {self._phase.value} oder unscharf")
        self._armed = False
        self._trigger_at = now
        self._cycle += 1
        self._painting_ready = False
        reason: FallbackReason | None = None
        if self._credit_locked:
            reason = FallbackReason.CREDIT_LOCKED
        elif unavailable:
            reason = FallbackReason.UNAVAILABLE
        elif self.api_calls_last_hour(now) >= self._t.hourly_limit:
            reason = FallbackReason.HOURLY_LIMIT
            logger.warning(
                "Portrait: lokale Obergrenze %d/h erreicht -- Rueckfall ohne Aufruf.",
                self._t.hourly_limit,
            )
        if reason is not None:
            self.timeline.start(now - _NO_CAPTURE_HOUSE_OFFSET_S)
            self._enter_fallback(now, reason, house_time=_NO_CAPTURE_HOUSE_OFFSET_S)
            return reason
        self.timeline.start(now)
        self._set(PortraitPhase.CAPTURE, now)
        return None

    def on_captured(self, now: float, cycle: int) -> bool:
        """Foto mit Gesicht liegt vor, die API-Anfrage beginnt."""
        if cycle != self._cycle or self._phase is not PortraitPhase.CAPTURE:
            return False
        self._api_calls.append(now)
        self._set(PortraitPhase.GENERATING, now)
        return True

    def on_painting(self, now: float, cycle: int) -> bool:
        """Fertiges Portraet. False = verspaetet (Zyklus vorbei), verwerfen."""
        if cycle != self._cycle or self._phase not in ACTIVE_PHASES:
            return False
        self._painting_ready = True
        self.timeline.ready(now)
        if self._phase is PortraitPhase.CAPTURE:
            self._set(PortraitPhase.GENERATING, now)
        self._tick_active(now)
        return True

    def on_failure(self, now: float, cycle: int, reason: FallbackReason) -> bool:
        """Fehlschlag des Zyklus. CREDIT_EXHAUSTED sperrt bis zum Neustart --
        auch wenn die Meldung erst nach dem Zeitlimit kommt."""
        if reason is FallbackReason.CREDIT_EXHAUSTED and not self._credit_locked:
            self._credit_locked = True
            logger.warning(
                "Portrait: Kreditlimit erreicht -- keine weiteren Anfragen bis zum Neustart."
            )
        if cycle != self._cycle or self._phase not in ACTIVE_PHASES:
            return False
        self._enter_fallback(now, reason)
        return True
