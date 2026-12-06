"""Bewegliche Arme des Saleria-V2-Rigs: Manifest, Gesten, Kinematik (M4).

Setzt den Abschnitt ``arms`` aus Armprobe 03 um (elder-berry#1730, Sichtfreigabe
#1731, Auftrag #1732). Rechenvorschrift wie ``arm.py`` im Übergabepaket:

- Kette Schulter → Ellbogen → Handgelenk. Der Oberarm trägt Unterarm und Hand,
  der Unterarm trägt die Hand. Positive Winkel drehen im Uhrzeigersinn
  (Bildschirmkoordinaten, Y nach unten); jeder Winkel wird auf die Grenzen
  seines Gelenks begrenzt.
- Tiefenprojektion: Während Heben/Senken dreht der Unterarm kurz zum Betrachter.
  Seine Länge (und damit die Lage des Handgelenks) sowie die Handlänge
  schrumpfen mit ``1 - (1 - min) * sin(pi * s) ** depth_envelope_exponent``.
- Winken: Heben (smoothstep, Schulter mit ``s ** shoulder_phase_exponent``),
  Pendeln mit ``repeats`` Zyklen (Handgelenk ±``wobble.wrist``, Ellbogen
  ±``wobble.elbow``; Amplitude an beiden Rändern über ``amplitude_ramp_seconds``
  per smoothstep weich ein- bzw. ausgeblendet), Senken auf derselben Bahn.
- Offene Hand: ``smoothstep((s - 0.43) / 0.27)``; ab 0,5 ersetzt
  ``open_hand`` die Ruhehand, beim Wechsel wird die Hand bis auf
  ``hand_turn_min_width_factor`` schmal gedreht.

Das Modul rechnet nur (kein pygame); gezeichnet wird in
:class:`~elder_berry.avatar.rig_scene.RigScene`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

JOINTS = ("shoulder", "elbow", "wrist")
GESTURE_WAVE = "wave"
# Kurve der offenen Hand laut Manifest: smoothstep((s - 0.43) / 0.27).
_HAND_OPEN_START = 0.43
_HAND_OPEN_SPAN = 0.27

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


@dataclass(frozen=True)
class WaveGesture:
    """Zeitplan der Winkgeste (Abschnitt ``arms.gestures.wave``)."""

    peak: Angles
    lift_seconds: float
    wave_seconds: float
    lower_seconds: float
    repeats: int
    elbow_wobble: float
    wrist_wobble: float
    shoulder_phase_exponent: float
    depth_envelope_exponent: float
    min_forearm_length: float
    min_hand_length: float
    ramp_seconds: float

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any], peak: Angles) -> WaveGesture:
        return cls(
            peak=peak,
            lift_seconds=float(raw["lift_seconds"]),
            wave_seconds=float(raw["wave_seconds"]),
            lower_seconds=float(raw["lower_seconds"]),
            repeats=int(raw["repeats"]),
            elbow_wobble=float(raw["wobble_deg"]["elbow"]),
            wrist_wobble=float(raw["wobble_deg"]["wrist"]),
            shoulder_phase_exponent=float(raw["shoulder_phase_exponent"]),
            depth_envelope_exponent=float(raw["depth_envelope_exponent"]),
            min_forearm_length=float(raw["min_projected_length"]["forearm"]),
            min_hand_length=float(raw["min_projected_length"]["hand"]),
            ramp_seconds=float(raw.get("amplitude_ramp_seconds", 0.0)),
        )

    @property
    def duration(self) -> float:
        return self.lift_seconds + self.wave_seconds + self.lower_seconds

    def pose_at(self, elapsed: float) -> ArmPose:
        """Armpose ``elapsed`` Sekunden nach dem Start (außerhalb: Ruhepose)."""
        lift, wave = self.lift_seconds, self.wave_seconds
        if elapsed <= 0 or elapsed >= self.duration:
            return REST
        if elapsed < lift or elapsed > lift + wave:
            progress = min(
                elapsed / lift, (self.duration - elapsed) / self.lower_seconds
            )
            ratio = smoothstep(progress)
            depth = math.sin(math.pi * ratio) ** self.depth_envelope_exponent
            shoulder, elbow, wrist = self.peak
            return ArmPose(
                angles=(
                    shoulder * ratio**self.shoulder_phase_exponent,
                    elbow * ratio,
                    wrist * ratio,
                ),
                openness=smoothstep((ratio - _HAND_OPEN_START) / _HAND_OPEN_SPAN),
                forearm_length=1 - (1 - self.min_forearm_length) * depth,
                hand_length=1 - (1 - self.min_hand_length) * depth,
            )
        phase = max(0.0, min(1.0, (elapsed - lift) / wave))
        wag = math.sin(phase * self.repeats * math.tau) if 0 < phase < 1 else 0.0
        if self.ramp_seconds > 0:
            edge = min(elapsed - lift, lift + wave - elapsed)
            wag *= smoothstep(edge / self.ramp_seconds)
        shoulder, elbow, wrist = self.peak
        return ArmPose(
            angles=(
                shoulder,
                elbow + self.elbow_wobble * wag,
                wrist + self.wrist_wobble * wag,
            ),
            openness=1.0,
        )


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


@dataclass(frozen=True)
class ArmSpec:
    """Abschnitt ``arms`` des Manifests (ab ``saleria-v2-armprobe-03``)."""

    body_key: str
    chain: ArmChain
    poses: Mapping[str, Angles]
    wave: WaveGesture
    hand_switch_openness: float
    hand_turn_min_width: float
    dynamic_rect: tuple[int, int, int, int]

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any], dynamic_rect: Any) -> ArmSpec:
        """Liest den Abschnitt; Fehler als ``KeyError``/``TypeError``/``ValueError``.

        Unterstützt genau eine Kette ``arm_right`` (Armprobe 03). Zeichenfolge:
        Rumpf, Oberarm, Hand, Unterarm (die Manschette deckt den Handansatz),
        alles hinter Kopf und Kragen.
        """
        chain_raw = raw["chains"]["arm_right"]
        upper, forearm, hand = chain_raw["layers"]
        pivots = chain_raw["pivots"]
        limits = chain_raw["limits"]
        chain = ArmChain(
            name="arm_right",
            upper=str(upper),
            forearm=str(forearm),
            hand=str(hand),
            open_hand=str(chain_raw["open_hand"]) if "open_hand" in chain_raw else None,
            shoulder=_point(pivots["shoulder"]),
            elbow=_point(pivots["elbow"]),
            wrist=_point(pivots["wrist"]),
            limits=(
                _range(limits["shoulder"]),
                _range(limits["elbow"]),
                _range(limits["wrist"]),
            ),
        )
        expected = [str(raw["body_key"]), chain.upper, chain.hand, chain.forearm]
        if list(raw["draw_order"]) != expected:
            raise ValueError(f"arms.draw_order nicht unterstützt: {raw['draw_order']}")
        if raw.get("layer_order", {}).get("relative_to_head", "behind") != "behind":
            raise ValueError("Arm vor dem Kopf wird noch nicht unterstützt")
        poses = {
            str(name): _angles(values["arm_right"])
            for name, values in raw["poses"].items()
        }
        if poses.get("rest") != (0.0, 0.0, 0.0):
            raise ValueError("arms.poses.rest muss alle Winkel 0 haben")
        gesture = raw["gestures"][GESTURE_WAVE]
        x, y, w, h = dynamic_rect
        return cls(
            body_key=str(raw["body_key"]),
            chain=chain,
            poses=poses,
            wave=WaveGesture.from_raw(gesture, poses["wave_peak"]),
            hand_switch_openness=float(gesture.get("hand_switch_openness", 0.5)),
            hand_turn_min_width=float(gesture.get("hand_turn_min_width_factor", 0.57)),
            dynamic_rect=(int(x), int(y), int(w), int(h)),
        )

    @property
    def layer_keys(self) -> tuple[str, ...]:
        return (self.body_key, *self.chain.layer_keys)

    def gesture(self, name: str) -> WaveGesture | None:
        return self.wave if name == GESTURE_WAVE else None

    def hand_width(self, openness: float) -> float:
        """Breitenfaktor der Hand beim Drehen zwischen Ruhe- und offener Hand."""
        if 0 < openness < 1:
            return 1 - (1 - self.hand_turn_min_width) * math.sin(math.pi * openness)
        return 1.0


def _point(value: Any) -> Point:
    x, y = value
    return float(x), float(y)


def _range(value: Any) -> tuple[float, float]:
    lo, hi = value
    lo, hi = float(lo), float(hi)
    if lo > hi:
        raise ValueError(f"Gelenkgrenze vertauscht: {value}")
    return lo, hi


def _angles(value: Mapping[str, Any]) -> Angles:
    return float(value["shoulder"]), float(value["elbow"]), float(value["wrist"])
