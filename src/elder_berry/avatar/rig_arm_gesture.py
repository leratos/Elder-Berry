"""Winkgeste des V2-Arm-Rigs (Abschnitt ``arms.gestures.wave``, M4, #1732).

Heben (smoothstep, Schulter mit ``s ** shoulder_phase_exponent``), Pendeln mit
``repeats`` Zyklen (Handgelenk ±``wobble.wrist``, Ellbogen ±``wobble.elbow``;
Amplitude an beiden Rändern über ``amplitude_ramp_seconds`` per smoothstep weich
ein- bzw. ausgeblendet), Senken auf derselben Bahn. Tiefenprojektion während
Heben/Senken: ``1 - (1 - min) * sin(pi * s) ** depth_envelope_exponent``. Offene
Hand: ``smoothstep((s - 0.43) / 0.27)``. Rechenvorschrift wie ``arm.py`` im
Übergabepaket Armprobe 03.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from elder_berry.avatar.rig_arm_pose import REST, Angles, ArmPose, smoothstep

GESTURE_WAVE = "wave"
# Kurve der offenen Hand laut Manifest: smoothstep((s - 0.43) / 0.27).
_HAND_OPEN_START = 0.43
_HAND_OPEN_SPAN = 0.27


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
