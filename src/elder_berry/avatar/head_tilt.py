"""Kopfneigungs-Quelle für den Rig-Test (M3, elder-berry#1657).

Das Bestandssystem erzeugt keinen Kopfwinkel. Für die Laptop- und
Geräteabnahme liefert dieser Treiber den Winkel aus zwei Quellen (Entscheidung
Lera 2026-12-04):

- **Automatik:** langsame Sinus-Neigung zwischen ``-max`` und ``+max``
  (wie die A-Taste der Laptop-Vorschau), auf 0,1° gerundet.
- **Tasten:** ← / → in 5°-Schritten (schaltet die Automatik ab), ``0`` setzt auf
  0° zurück und beendet die Automatik, ``A`` schaltet die Automatik um.

Kein REST-Endpunkt, keine Verhaltenslogik: Emotion, Blink/Idle und Lip-Sync
bleiben in ihren bestehenden Komponenten.
"""

from __future__ import annotations

import math

DEFAULT_PERIOD_S = 6.0
DEFAULT_STEP_DEG = 5.0


class HeadTiltDriver:
    """Liefert pro Frame den Kopfwinkel in Grad (positiv = im Uhrzeigersinn).

    Args:
        max_angle: Symmetrische Grenze in Grad.
        period_s: Periodendauer der Automatik in Sekunden.
        step_deg: Schrittweite der Pfeiltasten.
        auto: Automatik beim Start aktiv.
    """

    def __init__(
        self,
        *,
        max_angle: float = 10.0,
        period_s: float = DEFAULT_PERIOD_S,
        step_deg: float = DEFAULT_STEP_DEG,
        auto: bool = True,
    ) -> None:
        if max_angle <= 0:
            raise ValueError("max_angle muss positiv sein")
        if period_s <= 0:
            raise ValueError("period_s muss positiv sein")
        self._max = float(max_angle)
        self._period = float(period_s)
        self._step = float(step_deg)
        self._manual = 0.0
        self._auto = auto
        # Startzeit der Automatik; wird beim ersten Abruf gesetzt, damit die
        # Sinus-Neigung immer bei 0° beginnt.
        self._auto_start: float | None = None

    @property
    def auto(self) -> bool:
        return self._auto

    def angle_at(self, now: float) -> float:
        """Kopfwinkel zum Zeitpunkt ``now`` (monotone Sekunden)."""
        if not self._auto:
            return self._manual
        if self._auto_start is None:
            self._auto_start = now
        phase = (now - self._auto_start) * math.tau / self._period
        return round(self._max * math.sin(phase), 1)

    def nudge(self, direction: int) -> None:
        """Manuell um einen Schritt neigen (beendet die Automatik)."""
        self._auto = False
        self._auto_start = None
        target = self._manual + (self._step if direction > 0 else -self._step)
        self._manual = max(-self._max, min(self._max, target))

    def reset(self) -> None:
        """Zurück auf 0°, Automatik aus."""
        self._auto = False
        self._auto_start = None
        self._manual = 0.0

    def toggle_auto(self) -> None:
        """Automatik an/aus; beim Einschalten beginnt sie wieder bei 0°."""
        self._auto = not self._auto
        self._auto_start = None
