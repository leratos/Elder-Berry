"""Selfie/Datei-Rendering für Bestand und Saleria-V2-Rig (elder-berry#1704).

Gemeinsamer Einstieg für beide Selfie-Wege, den lokalen Rootserver-Pfad
(``system_commands._avatar_local``) und den Tower (``GET /avatar``). Welcher
Renderer zeichnet, entscheidet ``renderer`` in der wirksamen Avatar-Config
(``legacy``/``v2``):

- ``v2``: Die :class:`~elder_berry.avatar.rig_scene.RigScene` rendert ohne
  Fenster und ohne ``pygame.init`` (kein Mixer). Das Bild ist aufrecht (0°),
  zeigt den gemeinsamen V2-Körper und Augen/Mund der Emotion aus der
  Emotion-Map sowie die Brauen-Pose der Emotion. Größe und schwarzer
  Hintergrund wie beim Bestand (512x1024).
- ``legacy`` oder V2 nicht möglich (Assets fehlen bzw. inkonsistent, Emotion
  ohne V2-Ebenen): komplett der Bestandsrenderer (``render_to_file``), nie
  gemischt.

Das Ergebnis nennt den gewählten Weg; das Log unterscheidet V2, Bestand per
Config und Bestand als Rückfall (mit Grund).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from elder_berry.avatar.avatar_config_loader import RENDERER_V2
from elder_berry.avatar.base import AvatarRenderer
from elder_berry.avatar.rig_scene import (
    DEFAULT_RIG_DIR,
    RigAssetError,
    RigManifest,
    RigScene,
    fit_size,
)
from elder_berry.character.base import Emotion

logger = logging.getLogger(__name__)

PATH_V2 = "v2"
PATH_LEGACY = "legacy"
PATH_LEGACY_FALLBACK = "legacy-fallback"
# Größe, falls der Bestandsrenderer keine ``output_size`` anbietet
# (Default von ``LayeredSpriteRenderer``).
DEFAULT_SELFIE_SIZE = (512, 1024)

# Geladene Szenen je (Rig-Ordner, Größe). Laden prüft 45 SHA-256 und skaliert
# jede Ebene; im langlebigen Server-Prozess nur einmal.
_SCENES: dict[tuple[Path, tuple[int, int]], RigScene] = {}
_LOCK = threading.Lock()


class SelfieError(Exception):
    """V2-Selfie nicht möglich (Grund im Text); Aufrufer fällt auf Bestand zurück."""


@dataclass(frozen=True)
class SelfieResult:
    """Ergebnis eines Selfies.

    Attributes:
        path: Ausgabedatei.
        render_path: ``v2``, ``legacy`` (per Config) oder ``legacy-fallback``.
        reason: Grund für den Rückfall bzw. die Manifest-Version bei V2.
    """

    path: Path
    render_path: str
    reason: str = ""


def render_selfie(
    output_path: Path,
    emotion: Emotion,
    legacy: AvatarRenderer,
    *,
    rig_dir: Path | None = None,
) -> SelfieResult:
    """Rendert ein Selfie über V2 oder den Bestand.

    Args:
        output_path: Ziel-PNG.
        emotion: Gewünschte Emotion (unbekannte Emotionen löst der Aufrufer
            bereits auf ``NEUTRAL`` auf).
        legacy: Bestandsrenderer; liefert die geladene Config (``renderer_mode``,
            ``emotion_map``) und ist der Rückfallweg.
        rig_dir: Nur für Tests; Default ist der getrackte V2-Ordner.

    Raises:
        NotImplementedError/Exception: aus ``legacy.render_to_file`` wie bisher.
    """
    mode = getattr(legacy, "renderer_mode", None)
    if mode != RENDERER_V2:
        legacy.render_to_file(output_path, emotion)
        logger.info("Selfie: Bestand (renderer: %s)", mode or "legacy")
        return SelfieResult(output_path, PATH_LEGACY)

    try:
        version = _render_v2(output_path, emotion, legacy, rig_dir)
    except SelfieError as exc:
        logger.warning("Selfie: Bestand-Rückfall – %s", exc)
        legacy.render_to_file(output_path, emotion)
        return SelfieResult(output_path, PATH_LEGACY_FALLBACK, str(exc))
    logger.info("Selfie: V2-Rig (%s, emotion=%s)", version, emotion.value)
    return SelfieResult(output_path, PATH_V2, version)


def _render_v2(
    output_path: Path,
    emotion: Emotion,
    legacy: AvatarRenderer,
    rig_dir: Path | None,
) -> str:
    """Rendert per RigScene; ``SelfieError`` wenn V2 diesen Zustand nicht kann."""
    try:
        import pygame
    except ImportError as exc:
        raise SelfieError(f"pygame nicht verfügbar: {exc}") from exc

    emotion_map = getattr(legacy, "emotion_map", None) or {}
    layers = emotion_map.get(emotion) or emotion_map.get(Emotion.NEUTRAL)
    if layers is None:
        raise SelfieError("keine Emotion-Zuordnung geladen")
    if layers.effect:
        raise SelfieError(f"Effekt '{layers.effect}' hat keine V2-Ebene")

    size = getattr(legacy, "output_size", DEFAULT_SELFIE_SIZE)
    directory = rig_dir or DEFAULT_RIG_DIR
    with _LOCK:
        try:
            scene = _scene(directory, size)
        except (RigAssetError, RuntimeError) as exc:
            raise SelfieError(f"V2-Rig nicht ladbar: {exc}") from exc
        eyes = (layers.eye_left, layers.eye_right)
        if not scene.supports(eyes, layers.mouth):
            raise SelfieError(
                f"{emotion.value}: Augen {eyes[0]}/{eyes[1]} oder Mund "
                f"{layers.mouth} fehlen in V2"
            )
        brows = (
            scene.manifest.brows.pose(emotion.value)
            if scene.manifest.brows is not None
            else None
        )
        surface = pygame.Surface(size)
        surface.fill((0, 0, 0))
        sw, sh = scene.size
        scene.draw(
            surface,
            ((size[0] - sw) // 2, (size[1] - sh) // 2),
            0.0,
            eyes,
            layers.mouth,
            brows=brows,
        )
        pygame.image.save(surface, str(output_path))
        return scene.manifest.version


def _scene(directory: Path, size: tuple[int, int]) -> RigScene:
    """Gecachte RigScene für Ordner und Ausgabegröße (Aufrufer hält ``_LOCK``)."""
    key = (directory.resolve(), size)
    scene = _SCENES.get(key)
    if scene is None:
        manifest = RigManifest.load(directory)
        scene = RigScene(manifest, fit_size(manifest.canvas, size))
        _SCENES[key] = scene
    return scene


def clear_cache() -> None:
    """Verwirft geladene Szenen (Tests, Asset-Wechsel ohne Neustart)."""
    with _LOCK:
        _SCENES.clear()
