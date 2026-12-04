"""Bewegliche Brauen des Saleria-V2-Rigs (elder-berry#1682, #1696).

Die Brauen sind zwei getrennte Ebenen (``brow_left``/``brow_right``, links und
rechts aus Bildansicht) mit je einem Drehpunkt am äußeren Ende. Eine Pose
verschiebt und dreht jede Braue in Kopfkoordinaten, **vor** der gemeinsamen
Kopfrotation. Werte und Rendervorschrift stammen aus Brauenprobe 03
(``manifest.json`` → ``brows``, Referenz ``brauen.py`` im Übergabepaket):

- ``dx``/``dy`` in Assetpixeln (887er Canvas), positives ``dy`` senkt die Braue.
- ``max_dy`` begrenzt nur die Abwärtsbewegung (Abstand zum Oberlid der
  jeweiligen Augenform).
- ``angle`` in Grad, positiv = im Uhrzeigersinn in der Pygame-Ansicht.
- Bei ``angle == 0`` wird die Braue ohne Resampling verschoben, sonst um ihren
  Drehpunkt per ``rotozoom`` gedreht.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

NEUTRAL_POSE = "neutral"
BROW_RAISE_POSE = "brow_raise"
# Dauer des kurzen Brauenhebers; Stärke sin²(π·Phase), danach wieder 0.
RAISE_SECONDS = 1.4

BrowSet = Mapping[str, "BrowPose"]


@dataclass(frozen=True)
class BrowPose:
    """Lage einer Braue relativ zur Neutralposition."""

    dx: float = 0.0
    dy: float = 0.0
    angle: float = 0.0
    max_dy: float = math.inf

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> BrowPose:
        return cls(
            dx=float(raw.get("dx", 0)),
            dy=float(raw.get("dy", 0)),
            angle=float(raw.get("angle", 0)),
            max_dy=float(raw["max_dy"]) if "max_dy" in raw else math.inf,
        )

    def lerp(self, other: BrowPose, t: float) -> BrowPose:
        """Lineare Interpolation (``t`` 0 → self, 1 → other), auch ``max_dy``."""
        t = min(1.0, max(0.0, t))
        if t == 0.0:
            return self
        if t == 1.0:
            return other
        max_dy = (
            self.max_dy + (other.max_dy - self.max_dy) * t
            if math.isfinite(self.max_dy) and math.isfinite(other.max_dy)
            else min(self.max_dy, other.max_dy)
        )
        return BrowPose(
            dx=self.dx + (other.dx - self.dx) * t,
            dy=self.dy + (other.dy - self.dy) * t,
            angle=self.angle + (other.angle - self.angle) * t,
            max_dy=max_dy,
        )

    def offset(self) -> tuple[int, int]:
        """Ganzzahliger Versatz in Assetpixeln, ``dy`` nach unten begrenzt."""
        dy = round(self.dy)
        if math.isfinite(self.max_dy):
            dy = min(dy, math.floor(self.max_dy))
        return round(self.dx), dy


@dataclass(frozen=True)
class BrowSpec:
    """Brauen-Abschnitt des Manifests."""

    keys: tuple[str, ...]
    pivots: Mapping[str, tuple[int, int]]
    poses: Mapping[str, Mapping[str, BrowPose]]

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> BrowSpec:
        """Liest den ``brows``-Abschnitt.

        Raises:
            KeyError/TypeError/ValueError: bei unvollständigen Daten; der
                Manifest-Loader übersetzt das in ``RigAssetError``.
        """
        keys = tuple(str(k) for k in raw["keys"])
        pivots = {k: (int(raw["pivots"][k][0]), int(raw["pivots"][k][1])) for k in keys}
        poses = {
            str(name): {k: BrowPose.from_raw(values[k]) for k in keys}
            for name, values in raw["poses"].items()
        }
        if NEUTRAL_POSE not in poses:
            raise ValueError("brows.poses braucht 'neutral'")
        return cls(keys=keys, pivots=pivots, poses=poses)

    def pose(self, name: str | None) -> dict[str, BrowPose]:
        """Brauen einer benannten Pose; unbekannt oder ``None`` → neutral."""
        values = self.poses.get(name or NEUTRAL_POSE, self.poses[NEUTRAL_POSE])
        return dict(values)


def lerp_set(a: BrowSet, b: BrowSet, t: float) -> dict[str, BrowPose]:
    """Interpoliert zwei Brauen-Sätze Braue für Braue."""
    return {key: a[key].lerp(b[key], t) for key in a}


def raise_strength(started: float | None, now: float) -> float:
    """Stärke des Brauenhebers: sin²(π·Phase) über :data:`RAISE_SECONDS`."""
    if started is None:
        return 0.0
    phase = (now - started) / RAISE_SECONDS
    return math.sin(math.pi * phase) ** 2 if 0 < phase < 1 else 0.0


def mirrored(pose: BrowPose) -> BrowPose:
    """Spiegelt eine Pose auf die Gegenseite (Winkel und dx invertiert)."""
    return BrowPose(dx=-pose.dx, dy=pose.dy, angle=-pose.angle, max_dy=pose.max_dy)
