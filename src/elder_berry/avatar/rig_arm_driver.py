"""Steuerung der Armketten über die Zeit (M4, elder-berry#1737/#1740).

Jede Kette hat eine Haltung als Zielwert, zu der sie per smoothstep über
``posture_seconds`` gleitet (aus der aktuellen Lage, auch mitten im Gleiten).
Gesten laufen obendrauf und je Kette unabhängig: Steht die Kette beim Start
nicht in Ruhe, gleitet sie zuerst zurück und die Geste beginnt danach (wie
``ArmPlayer`` in der Laptop-Vorschau von Armprobe links 01). Nach der Geste
ruht die Kette. Ohne pygame.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from elder_berry.avatar.rig_arm import REST_POSE, ArmSpec
from elder_berry.avatar.rig_arm_gesture import WaveGesture
from elder_berry.avatar.rig_arm_pose import REST, Angles, ArmPose, smoothstep

_ZERO: Angles = (0.0, 0.0, 0.0)
# Gleiten einer Kette: (Startzeit, Ausgangswinkel, Zielwinkel).
_Glide = tuple[float, Angles, Angles]


class ArmDriver:
    """Haltungen und Gesten aller Ketten eines :class:`ArmSpec`."""

    def __init__(self, spec: ArmSpec) -> None:
        self._spec = spec
        self._glides: dict[str, _Glide] = {
            name: (-math.inf, _ZERO, _ZERO) for name in spec.chains
        }
        self._gestures: dict[str, tuple[str, WaveGesture, float]] = {}
        self._posture: str = REST_POSE

    @property
    def spec(self) -> ArmSpec:
        return self._spec

    @property
    def posture(self) -> str:
        """Zuletzt gesetzte Haltung (Name aus ``arms.poses``)."""
        return self._posture

    def start_gesture(self, name: str, now: float) -> bool:
        """Startet eine Geste auf ihrer Kette (siehe :meth:`start_gestures`)."""
        return bool(self.start_gestures((name,), now))

    def start_gestures(self, names: Iterable[str], now: float) -> tuple[str, ...]:
        """Startet Gesten gemeinsam, je Kette unabhängig.

        Unbekannte Gesten und Gesten, deren Kette schon eine Geste hat (auch
        eine, die noch auf das Zurückgleiten wartet), werden übersprungen. Muss
        eine der Ketten erst in die Ruhe gleiten, beginnen alle gestarteten
        Gesten danach gemeinsam (Leertaste der Laptop-Vorschau).

        Returns:
            Namen der gestarteten Gesten.
        """
        self._expire(now)
        chosen: dict[str, tuple[str, WaveGesture]] = {}
        for name in names:
            gesture = self._spec.gesture(name)
            if gesture is None or gesture.chain in self._gestures:
                continue
            chosen.setdefault(gesture.chain, (name, gesture))
        start = now
        for chain in chosen:
            if self._angles(chain, now) != _ZERO or self._glides[chain][2] != _ZERO:
                self._glide(chain, _ZERO, now)
                self._posture = REST_POSE
                start = now + self._spec.posture_seconds
        for chain, (name, gesture) in chosen.items():
            self._gestures[chain] = (name, gesture, start)
        return tuple(name for name, _ in chosen.values())

    def set_posture(self, name: str, now: float) -> bool:
        """Gleitet alle Ketten der Pose ``name`` in ihre Haltung.

        Ketten mit laufender Geste bleiben unberührt.

        Returns:
            ``False`` bei unbekannter Pose oder wenn keine Kette folgen kann.
        """
        values = self._spec.poses.get(name)
        if values is None:
            return False
        self._expire(now)
        moved = False
        for chain, angles in values.items():
            if chain in self._gestures:
                continue
            self._glide(chain, angles, now)
            moved = True
        if moved:
            self._posture = name
        return moved

    def running_gestures(self, now: float) -> tuple[str, ...]:
        """Namen der Gesten, die laufen oder auf ihren Start warten."""
        self._expire(now)
        return tuple(name for name, _, _ in self._gestures.values())

    def steady(self, now: float) -> bool:
        """``True``, wenn keine Geste läuft und alle Haltungen erreicht sind."""
        self._expire(now)
        return not self._gestures and all(
            now - started >= self._spec.posture_seconds
            for started, _, _ in self._glides.values()
        )

    def poses_at(self, now: float) -> dict[str, ArmPose]:
        """Pose jeder Kette zum Zeitpunkt ``now``."""
        self._expire(now)
        poses: dict[str, ArmPose] = {}
        for chain in self._spec.chains:
            running = self._gestures.get(chain)
            if running is not None and now >= running[2]:
                poses[chain] = running[1].pose_at(now - running[2])
                continue
            angles = self._angles(chain, now)
            poses[chain] = REST if angles == _ZERO else ArmPose(angles=angles)
        return poses

    # -- Intern ---------------------------------------------------------------

    def _expire(self, now: float) -> None:
        for chain, (_, gesture, start) in list(self._gestures.items()):
            if now - start >= gesture.duration:
                del self._gestures[chain]
                # Nach der Geste ruht die Kette (kein erneutes Gleiten).
                self._glides[chain] = (start + gesture.duration, _ZERO, _ZERO)

    def _glide(self, chain: str, target: Angles, now: float) -> None:
        self._glides[chain] = (now, self._angles(chain, now), target)

    def _angles(self, chain: str, now: float) -> Angles:
        started, start, end = self._glides[chain]
        weight = smoothstep((now - started) / self._spec.posture_seconds)
        if weight >= 1.0:
            return end
        a, b, c = (s + (e - s) * weight for s, e in zip(start, end, strict=True))
        return a, b, c
