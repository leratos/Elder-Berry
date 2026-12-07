"""HouseTimeline -- Zeitachse der textfreien Landhaus-Wartefolge (Phase 111, E5).

Reine Logik ohne pygame, uebernommen aus ``vorschau.py`` des freigegebenen
PC-Testpakets (#1757, Freigabe #1766). Die Animation selbst
(:class:`~elder_berry.room_display.portrait.house_animation.HouseAnimation`)
bekommt nur eine "Hauszeit" und zeichnet danach.

Ablauf (#1754): BLITZ ab 0 s, BEMERKT bis 3 s, ANNAEHERUNG bis 10 s, danach
SCHWELLE als offene Schleife. Kommt das fertige Portraet frueh, laeuft die
restliche Annaeherung im Zeitraffer ab -- frueheste Beschleunigung am Ende
von BEMERKT, Dauer ``min(1,5 s, Rest * 0,23)`` --, danach oeffnet die Tuer
(Enthuellung). Spaete Antworten oeffnen die Tuer sofort.
"""

from __future__ import annotations

#: Ende der Phase BEMERKT; vorher oeffnet die Tuer nie.
NOTICED_END_S = 3.0
#: Beginn der SCHWELLE (Gestalt an der Tuer).
THRESHOLD_S = 10.0
#: Hoechstdauer des Zeitraffers (#1754: gesamt <= 1,5 s).
MAX_RUSH_S = 1.5
#: Anteil der Restzeit bis zur Schwelle, der als Zeitraffer abgespielt wird.
RUSH_FACTOR = 0.23
#: Dauer der Enthuellung (Tuer, Gegenlicht, Portraet), wie im Paket.
REVEAL_S = 1.35
#: Dauer des Rueckfalls (Tuerschlag, Dunkel, Schockbild, zurueck), wie im Paket.
FALLBACK_S = 2.85


class HouseTimeline:
    """Hauszeit eines Zyklus: Start, Antwort, Zeitraffer, Tuer."""

    def __init__(self) -> None:
        self._started: float | None = None
        self._accelerate_at: float | None = None
        self._door_at: float | None = None

    @property
    def started_at(self) -> float | None:
        return self._started

    @property
    def door_at(self) -> float | None:
        return self._door_at

    def start(self, now: float) -> None:
        """Neuer Zyklus: Blitz bei ``now``."""
        self._started = now
        self._accelerate_at = None
        self._door_at = None

    def reset(self) -> None:
        self._started = None
        self._accelerate_at = None
        self._door_at = None

    def ready(self, now: float) -> float:
        """Das Portraet ist da: Zeitraffer planen, Tuerzeit zurueckgeben."""
        if self._started is None:
            raise RuntimeError("ready() ohne start()")
        if self._door_at is not None:
            return self._door_at
        self._accelerate_at = max(now, self._started + NOTICED_END_S)
        remaining = max(0.0, self._started + THRESHOLD_S - self._accelerate_at)
        self._door_at = self._accelerate_at + min(MAX_RUSH_S, remaining * RUSH_FACTOR)
        return self._door_at

    def house_time(self, now: float) -> float:
        """Hauszeit fuer die Animation; im Zeitraffer bis zur Schwelle gestaucht."""
        if self._started is None:
            return 0.0
        if (
            self._accelerate_at is None
            or self._door_at is None
            or now <= self._accelerate_at
        ):
            return now - self._started
        duration = self._door_at - self._accelerate_at
        if duration <= 0:
            return now - self._started
        origin = self._accelerate_at - self._started
        fraction = min(1.0, (now - self._accelerate_at) / duration)
        return origin + fraction * (THRESHOLD_S - origin)
