"""Armpose eines Frames und Rechenhelfer für das V2-Arm-Rig (M4, #1732).

Ohne pygame. Winkel in Grad, positiv im Uhrzeigersinn (Bildschirm, Y nach unten).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[float, float]
Angles = tuple[float, float, float]


def smoothstep(value: float) -> float:
    """Hermite-Rampe 0 → 1 mit waagrechten Enden (begrenzt auf 0..1)."""
    value = max(0.0, min(1.0, value))
    return value * value * (3 - 2 * value)


def rotate(vector: Point, angle: float) -> Point:
    """Dreht ``vector`` um ``angle`` Grad (im Uhrzeigersinn auf dem Bildschirm)."""
    a = math.radians(angle)
    x, y = vector
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


@dataclass(frozen=True)
class ArmPose:
    """Zustand einer Armkette in einem Frame.

    Attributes:
        angles: Gelenkwinkel Schulter/Ellbogen/Handgelenk (Grad, relativ).
        openness: 0 = Ruhehand, 1 = offene Hand.
        forearm_length: Projizierte Länge des Unterarms (1 = voll).
        hand_length: Projizierte Länge der Hand (1 = voll).
    """

    angles: Angles = (0.0, 0.0, 0.0)
    openness: float = 0.0
    forearm_length: float = 1.0
    hand_length: float = 1.0

    @property
    def is_rest(self) -> bool:
        """``True`` für die Ruhepose (dann ist der Arm im Hintergrund gebacken)."""
        return self == REST


REST = ArmPose()
