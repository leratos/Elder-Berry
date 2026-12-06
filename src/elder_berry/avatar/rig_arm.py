"""Abschnitt ``arms`` des Saleria-V2-Manifests (M4, elder-berry#1732).

Setzt Armprobe 03 um (#1730, Sichtfreigabe #1731). Bausteine:

- :mod:`elder_berry.avatar.rig_arm_pose`: Armpose eines Frames, Rechenhelfer
- :mod:`elder_berry.avatar.rig_arm_chain`: Kette und Vorwärtskinematik
- :mod:`elder_berry.avatar.rig_arm_gesture`: Winkgeste (Zeitplan)
- :mod:`elder_berry.avatar.rig_arm_piece`: Zeichnen eines Armteils (pygame)

Gezeichnet wird in :class:`~elder_berry.avatar.rig_scene.RigScene`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from elder_berry.avatar.rig_arm_chain import ArmChain
from elder_berry.avatar.rig_arm_gesture import GESTURE_WAVE, WaveGesture
from elder_berry.avatar.rig_arm_pose import Angles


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
        chain = ArmChain.from_raw("arm_right", raw["chains"]["arm_right"])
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


def _angles(value: Mapping[str, Any]) -> Angles:
    return float(value["shoulder"]), float(value["elbow"]), float(value["wrist"])
