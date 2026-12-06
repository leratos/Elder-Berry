"""Abschnitt ``arms`` des Saleria-V2-Manifests (M4, elder-berry#1732/#1740).

Ab ``saleria-v2-armprobe-links-01`` beliebig viele Armketten mit einem
gemeinsamen Rumpf. Bausteine:

- :mod:`elder_berry.avatar.rig_arm_pose`: Armpose eines Frames, Rechenhelfer
- :mod:`elder_berry.avatar.rig_arm_chain`: Kette und Vorwärtskinematik
- :mod:`elder_berry.avatar.rig_arm_gesture`: Winkgeste (Zeitplan) je Kette
- :mod:`elder_berry.avatar.rig_arm_driver`: Haltungen gleiten, Gesten obendrauf
- :mod:`elder_berry.avatar.rig_arm_piece`: Zeichnen eines Armteils (pygame)

Gezeichnet wird in :class:`~elder_berry.avatar.rig_scene.RigScene`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from elder_berry.avatar.rig_arm_chain import ArmChain
from elder_berry.avatar.rig_arm_gesture import WaveGesture
from elder_berry.avatar.rig_arm_pose import Angles

REST_POSE = "rest"
HEAD_GROUP = "head_group"
# Gleitzeit einer Haltung, wenn ``arms.transitions`` nichts angibt.
DEFAULT_POSTURE_SECONDS = 0.45

Rect = tuple[int, int, int, int]


@dataclass(frozen=True)
class ArmSpec:
    """Abschnitt ``arms`` des Manifests.

    Attributes:
        body_key: Gemeinsamer Rumpf unter allen Ketten.
        chains: Ketten in Manifest-Reihenfolge.
        draw_order: Armebenen von hinten nach vorn (ohne Rumpf); eine offene
            Hand ersetzt die Hand ihrer Kette an deren Stelle.
        poses: Benannte Posen, je Kette drei Gelenkwinkel.
        gestures: Gesten nach Name; jede bewegt genau eine Kette.
        chain_rects: Bewegungsbereich je Kette (Assetkoordinaten).
        dynamic_rect: Kopf und alle Bewegungsbereiche.
        posture_seconds: Gleitzeit zwischen Haltungen (smoothstep).
    """

    body_key: str
    chains: Mapping[str, ArmChain]
    draw_order: tuple[str, ...]
    poses: Mapping[str, Mapping[str, Angles]]
    gestures: Mapping[str, WaveGesture]
    chain_rects: Mapping[str, Rect]
    dynamic_rect: Rect
    posture_seconds: float = DEFAULT_POSTURE_SECONDS
    peak_poses: frozenset[str] = frozenset()

    @classmethod
    def from_raw(
        cls,
        raw: Mapping[str, Any],
        dynamic_rect: Any,
        chain_rects: Mapping[str, Any] | None = None,
    ) -> ArmSpec:
        """Liest den Abschnitt; Fehler als ``KeyError``/``TypeError``/``ValueError``.

        ``chain_rects`` ist ``dynamic_rect_by_chain_xywh``; fehlt es, gilt
        ``dynamic_rect`` für jede Kette.
        """
        body_key = str(raw["body_key"])
        chains = {
            str(name): ArmChain.from_raw(str(name), spec)
            for name, spec in raw["chains"].items()
        }
        if not chains:
            raise ValueError("arms.chains ist leer")
        draw_order = tuple(str(key) for key in raw["draw_order"])
        if not draw_order or draw_order[0] != body_key:
            raise ValueError("arms.draw_order muss mit dem Rumpf beginnen")
        parts = [key for chain in chains.values() for key in _drawn(chain)]
        if sorted(draw_order[1:]) != sorted(parts):
            raise ValueError(f"arms.draw_order passt nicht zu den Ketten: {draw_order}")
        layer_order = raw.get("layer_order", {})
        for name in chains:
            if HEAD_GROUP not in layer_order.get(name, {}).get("behind", [HEAD_GROUP]):
                raise ValueError(f"Arm {name} vor dem Kopf wird noch nicht unterstützt")
        poses = {
            str(pose): {str(chain): _angles(values[chain]) for chain in values}
            for pose, values in raw["poses"].items()
        }
        rest = poses.get(REST_POSE, {})
        if set(rest) != set(chains) or any(a != (0.0, 0.0, 0.0) for a in rest.values()):
            raise ValueError("arms.poses.rest muss alle Ketten mit Winkel 0 enthalten")
        for pose, values in poses.items():
            unknown = set(values) - set(chains)
            if unknown:
                raise ValueError(f"arms.poses.{pose}: unbekannte Ketten {unknown}")
        gestures: dict[str, WaveGesture] = {}
        peak_poses: set[str] = set()
        for chain, binding in raw["wave_bindings"].items():
            name = str(binding["gesture"])
            if chain not in chains:
                raise ValueError(f"wave_bindings: unbekannte Kette {chain}")
            if name in gestures:
                raise ValueError(f"Geste {name} ist mehreren Ketten zugeordnet")
            peak_pose = str(binding["peak_pose"])
            peak_poses.add(peak_pose)
            peak = poses[peak_pose][chain]
            gestures[name] = WaveGesture.from_raw(raw["gestures"][name], chain, peak)
        rects = {
            name: _rect((chain_rects or {}).get(name, dynamic_rect)) for name in chains
        }
        transitions = raw.get("transitions", {})
        seconds = [float(v) for k, v in transitions.items() if k.endswith("_seconds")]
        return cls(
            body_key=body_key,
            chains=chains,
            draw_order=draw_order[1:],
            poses=poses,
            gestures=gestures,
            chain_rects=rects,
            dynamic_rect=_rect(dynamic_rect),
            posture_seconds=max(seconds) if seconds else DEFAULT_POSTURE_SECONDS,
            peak_poses=frozenset(peak_poses),
        )

    @property
    def layer_keys(self) -> tuple[str, ...]:
        """Rumpf und alle Ebenen aller Ketten."""
        keys = [self.body_key]
        for chain in self.chains.values():
            keys.extend(chain.layer_keys)
        return tuple(keys)

    @property
    def postures(self) -> tuple[str, ...]:
        """Haltungen: alle Posen außer Ruhe und Spitzen der Gesten."""
        return tuple(
            name
            for name in self.poses
            if name != REST_POSE and name not in self.peak_poses
        )

    def gesture(self, name: str) -> WaveGesture | None:
        return self.gestures.get(name)

    def chain_gesture(self, chain: str) -> WaveGesture | None:
        """Geste einer Kette (bestimmt Handwechsel und Handbreite)."""
        return next((g for g in self.gestures.values() if g.chain == chain), None)


def _drawn(chain: ArmChain) -> tuple[str, str, str]:
    return chain.upper, chain.hand, chain.forearm


def _angles(value: Mapping[str, Any]) -> Angles:
    return float(value["shoulder"]), float(value["elbow"]), float(value["wrist"])


def _rect(value: Any) -> Rect:
    x, y, w, h = value
    return int(x), int(y), int(w), int(h)
