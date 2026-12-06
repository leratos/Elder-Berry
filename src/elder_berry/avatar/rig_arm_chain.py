"""Armkette des V2-Rigs: Ebenen, Drehpunkte, Grenzen, Kinematik (M4, #1732).

Kette Schulter → Ellbogen → Handgelenk. Der Oberarm trägt Unterarm und Hand, der
Unterarm trägt die Hand; jeder Winkel wird auf die Grenzen seines Gelenks
begrenzt. Die Tiefenprojektion verkürzt den Unterarm und damit die Lage des
Handgelenks. Ohne pygame.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from elder_berry.avatar.rig_arm_pose import Angles, ArmPose, Point, rotate

JOINTS = ("shoulder", "elbow", "wrist")


@dataclass(frozen=True)
class ArmChain:
    """Eine Armkette (Ebenen, Drehpunkte, Grenzen) in Assetkoordinaten."""

    name: str
    upper: str
    forearm: str
    hand: str
    open_hand: str | None
    shoulder: Point
    elbow: Point
    wrist: Point
    limits: tuple[tuple[float, float], tuple[float, float], tuple[float, float]]

    @classmethod
    def from_raw(cls, name: str, raw: Mapping[str, Any]) -> ArmChain:
        """Liest ``arms.chains.<name>`` (Ebenen, Drehpunkte, Grenzen)."""
        upper, forearm, hand = raw["layers"]
        pivots = raw["pivots"]
        limits = raw["limits"]
        return cls(
            name=name,
            upper=str(upper),
            forearm=str(forearm),
            hand=str(hand),
            open_hand=str(raw["open_hand"]) if "open_hand" in raw else None,
            shoulder=_point(pivots["shoulder"]),
            elbow=_point(pivots["elbow"]),
            wrist=_point(pivots["wrist"]),
            limits=(
                _range(limits["shoulder"]),
                _range(limits["elbow"]),
                _range(limits["wrist"]),
            ),
        )

    @property
    def layer_keys(self) -> tuple[str, ...]:
        keys = (self.upper, self.forearm, self.hand)
        return (*keys, self.open_hand) if self.open_hand else keys

    @property
    def forearm_axis(self) -> float:
        """Winkel, der die Unterarmachse Ellbogen → Handgelenk senkrecht stellt."""
        dx = self.wrist[0] - self.elbow[0]
        dy = self.wrist[1] - self.elbow[1]
        return math.degrees(math.atan2(-dx, dy))

    def clamp(self, angles: Angles) -> Angles:
        a, b, c = (
            max(lo, min(hi, angle))
            for angle, (lo, hi) in zip(angles, self.limits, strict=True)
        )
        return a, b, c

    def solve(self, pose: ArmPose) -> tuple[tuple[Point, Point, Point], Angles]:
        """Vorwärtskinematik: Gelenkpositionen und absolute Winkel je Teil."""
        a, b, c = self.clamp(pose.angles)
        sx, sy = self.shoulder
        ex, ey = rotate((self.elbow[0] - sx, self.elbow[1] - sy), a)
        elbow = (sx + ex, sy + ey)
        fx = (self.wrist[0] - self.elbow[0]) * pose.forearm_length
        fy = (self.wrist[1] - self.elbow[1]) * pose.forearm_length
        wx, wy = rotate((fx, fy), a + b)
        wrist = (elbow[0] + wx, elbow[1] + wy)
        return (self.shoulder, elbow, wrist), (a, a + b, a + b + c)


def _point(value: Any) -> Point:
    x, y = value
    return float(x), float(y)


def _range(value: Any) -> tuple[float, float]:
    lo, hi = value
    lo, hi = float(lo), float(hi)
    if lo > hi:
        raise ValueError(f"Gelenkgrenze vertauscht: {value}")
    return lo, hi
