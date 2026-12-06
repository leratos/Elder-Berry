"""Abdeckungsmatrix: welche Avatar-Zustände das V2-Rig zeichnet (#1704).

Wertet die wirksame Avatar-Config gegen das V2-Manifest aus, mit derselben
Regel wie ``RigRenderer.supports``: Augenpaar und Mund als V2-Ebene, kein
Effekt. Der Body wird ignoriert (gemeinsamer V2-Körper, #1666). Zustände ohne
Abdeckung zeichnet vollständig der Bestandsrenderer.
"""

from __future__ import annotations

from dataclasses import dataclass

from elder_berry.avatar.avatar_config_loader import AvatarConfig
from elder_berry.avatar.rig_scene import RigManifest

STATUS_V2 = "V2"
STATUS_FALLBACK = "Bestand"
STATUS_NEUTRAL = "-"


@dataclass(frozen=True)
class CoverageRow:
    """Eine Zeile der Matrix.

    Attributes:
        category: ``Emotion``, ``Idle``, ``Lip-Sync`` oder ``Brauen``.
        name: Emotion, Idle-Aktion oder Mund-Key.
        status: ``V2``, ``Bestand`` (Rückfall) oder ``-`` (nicht betroffen).
        detail: Begründung bzw. verwendete Keys.
    """

    category: str
    name: str
    status: str
    detail: str


def coverage_rows(config: AvatarConfig, manifest: RigManifest) -> list[CoverageRow]:
    """Erstellt die Matrix für Emotionen, Idle-Aktionen, Lip-Sync und Brauen."""
    pairs = set(manifest.eye_pairs)
    mouths = set(manifest.mouth_keys)
    brow_poses = set(manifest.brows.poses) if manifest.brows is not None else set()
    rows: list[CoverageRow] = []

    for emotion, layers in config.emotions.items():
        eyes = (layers.eye_left, layers.eye_right)
        missing = []
        if eyes not in pairs:
            missing.append(f"Augen {eyes[0]}/{eyes[1]}")
        if layers.mouth not in mouths:
            missing.append(f"Mund {layers.mouth}")
        if layers.effect:
            missing.append(f"Effekt {layers.effect}")
        if missing:
            rows.append(
                CoverageRow(
                    "Emotion",
                    emotion.value,
                    STATUS_FALLBACK,
                    "fehlt in V2: " + ", ".join(missing),
                )
            )
        else:
            brows = (
                "Brauen-Pose"
                if emotion.value in brow_poses
                else "Brauen neutral (keine Pose)"
            )
            rows.append(
                CoverageRow(
                    "Emotion",
                    emotion.value,
                    STATUS_V2,
                    f"{eyes[0]}/{eyes[1]}, {layers.mouth}, {brows}",
                )
            )

    for action in config.idle_actions:
        problems = []
        if action.eye_left is not None and (
            (action.eye_left, action.eye_right or "") not in pairs
        ):
            problems.append(f"Augen {action.eye_left}/{action.eye_right}")
        if action.mouth is not None and action.mouth not in mouths:
            problems.append(f"Mund {action.mouth}")
        if action.brows is not None and action.brows not in brow_poses:
            problems.append(f"Brauen {action.brows}")
        keys = [k for k in (action.eye_left, action.mouth, action.brows) if k]
        rows.append(
            CoverageRow(
                "Idle",
                action.name,
                STATUS_FALLBACK if problems else STATUS_V2,
                ("fehlt in V2: " + ", ".join(problems))
                if problems
                else ", ".join(keys) or "keine Ebenen",
            )
        )

    for mouth in config.lip_sync_weights:
        rows.append(
            CoverageRow(
                "Lip-Sync",
                mouth,
                STATUS_V2 if mouth in mouths else STATUS_FALLBACK,
                "" if mouth in mouths else "Mund fehlt in V2",
            )
        )

    if manifest.brows is None:
        rows.append(
            CoverageRow("Brauen", "alle", STATUS_NEUTRAL, "statische Neutralbrauen")
        )
    return rows


def format_rows(rows: list[CoverageRow]) -> list[str]:
    """Tabellarische Textzeilen für Konsole und Log."""
    width = max((len(r.name) for r in rows), default=4)
    return [
        f"{r.category:<9} {r.name:<{width}}  {r.status:<7} {r.detail}" for r in rows
    ]
