"""Tests für render_selfie – Selfie über V2-Rig oder Bestand (elder-berry#1704)."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from elder_berry.avatar.avatar_config_loader import EmotionLayers
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR
from elder_berry.avatar.selfie import (
    PATH_LEGACY,
    PATH_LEGACY_FALLBACK,
    PATH_V2,
    clear_cache,
    render_selfie,
)
from elder_berry.character.base import Emotion

NEUTRAL = EmotionLayers(
    body="relaxed",
    eye_left="eye_left_open",
    eye_right="eye_right_open",
    mouth="mouth_neutral_close",
    can_blink=True,
)
ANGRY = EmotionLayers(
    body="angry",
    eye_left="eye_left_angry_open",
    eye_right="eye_right_angry_open",
    mouth="mouth_angry_open",
    can_blink=False,
)


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_cache()
    yield
    clear_cache()


def _legacy(mode: str, emotion_map=None) -> MagicMock:
    legacy = MagicMock()
    legacy.renderer_mode = mode
    legacy.emotion_map = (
        emotion_map
        if emotion_map is not None
        else {Emotion.NEUTRAL: NEUTRAL, Emotion.ANGRY: ANGRY}
    )
    legacy.output_size = (512, 1024)
    return legacy


class TestLegacyPath:
    def test_legacy_mode_uses_render_to_file(self, tmp_path: Path) -> None:
        legacy = _legacy("legacy")
        result = render_selfie(tmp_path / "s.png", Emotion.ANGRY, legacy)
        legacy.render_to_file.assert_called_once_with(tmp_path / "s.png", Emotion.ANGRY)
        assert result.render_path == PATH_LEGACY

    def test_renderer_without_mode_is_legacy(self, tmp_path: Path) -> None:
        legacy = MagicMock(spec=["render_to_file"])
        result = render_selfie(tmp_path / "s.png", Emotion.NEUTRAL, legacy)
        legacy.render_to_file.assert_called_once()
        assert result.render_path == PATH_LEGACY

    def test_legacy_errors_propagate(self, tmp_path: Path) -> None:
        legacy = _legacy("legacy")
        legacy.render_to_file.side_effect = NotImplementedError()
        with pytest.raises(NotImplementedError):
            render_selfie(tmp_path / "s.png", Emotion.NEUTRAL, legacy)


@pytest.fixture
def pg():
    return pytest.importorskip("pygame")


class TestV2Path:
    def _expected(self, pg, eyes, mouth, brow_pose):
        from elder_berry.avatar.rig_scene import RigScene, fit_size

        scene = RigScene.from_dir(output_size=fit_size((887, 1774), (512, 1024)))
        surface = pg.Surface((512, 1024))
        surface.fill((0, 0, 0))
        sw, sh = scene.size
        scene.draw(
            surface,
            ((512 - sw) // 2, (1024 - sh) // 2),
            0.0,
            eyes,
            mouth,
            brows=scene.manifest.brows.pose(brow_pose),
        )
        return pg.image.tobytes(surface, "RGB")

    @pytest.mark.parametrize(
        ("emotion", "layers"), [(Emotion.NEUTRAL, NEUTRAL), (Emotion.ANGRY, ANGRY)]
    )
    def test_renders_rig_with_emotion_face_and_brows(
        self, pg, tmp_path: Path, emotion, layers
    ) -> None:
        legacy = _legacy("v2")
        target = tmp_path / "s.png"
        with patch.object(pg, "init") as init:
            result = render_selfie(target, emotion, legacy)
        init.assert_not_called()  # kein Mixer/ALSA auf dem Server
        legacy.render_to_file.assert_not_called()
        assert result.render_path == PATH_V2
        assert result.reason == "saleria-v2-armprobe-links-01"
        image = pg.image.load(str(target))
        assert image.get_size() == (512, 1024)
        assert pg.image.tobytes(image, "RGB") == self._expected(
            pg, (layers.eye_left, layers.eye_right), layers.mouth, emotion.value
        )

    def test_unknown_emotion_mapping_falls_back_to_neutral_layers(
        self, pg, tmp_path: Path
    ) -> None:
        """Emotion ohne Eintrag in der Map → Neutral-Ebenen (wie der Bestand)."""
        legacy = _legacy("v2", emotion_map={Emotion.NEUTRAL: NEUTRAL})
        result = render_selfie(tmp_path / "s.png", Emotion.SAD, legacy)
        assert result.render_path == PATH_V2

    def test_layers_missing_in_v2_fall_back_completely(
        self, pg, tmp_path: Path
    ) -> None:
        welcome = EmotionLayers(
            body="welcome",
            eye_left="eye_left_welcome_open",
            eye_right="eye_right_welcome_open",
            mouth="mouth_friendly_open",
            can_blink=True,
        )
        legacy = _legacy("v2", emotion_map={Emotion.CHEERFUL: welcome})
        result = render_selfie(tmp_path / "s.png", Emotion.CHEERFUL, legacy)
        assert result.render_path == PATH_LEGACY_FALLBACK
        assert "eye_left_welcome_open" in result.reason
        legacy.render_to_file.assert_called_once()

    def test_effect_falls_back(self, pg, tmp_path: Path) -> None:
        sparkle = EmotionLayers(
            body="relaxed",
            eye_left="eye_left_open",
            eye_right="eye_right_open",
            mouth="mouth_neutral_close",
            can_blink=True,
            effect="sparkle",
        )
        legacy = _legacy("v2", emotion_map={Emotion.NEUTRAL: sparkle})
        result = render_selfie(tmp_path / "s.png", Emotion.NEUTRAL, legacy)
        assert result.render_path == PATH_LEGACY_FALLBACK
        assert "sparkle" in result.reason

    def test_broken_assets_fall_back(self, pg, tmp_path: Path, caplog) -> None:
        rig = tmp_path / "rig"
        shutil.copytree(DEFAULT_RIG_DIR, rig)
        png = rig / "ebenen" / "mouth_open.png"
        png.write_bytes(png.read_bytes() + b"\x00")
        legacy = _legacy("v2")
        result = render_selfie(tmp_path / "s.png", Emotion.NEUTRAL, legacy, rig_dir=rig)
        assert result.render_path == PATH_LEGACY_FALLBACK
        assert "mouth_open.png" in result.reason
        assert "Bestand-Rückfall" in caplog.text
        legacy.render_to_file.assert_called_once()

    def test_scene_is_cached(self, pg, tmp_path: Path) -> None:
        from elder_berry.avatar import selfie

        legacy = _legacy("v2")
        with patch.object(selfie, "RigScene", wraps=selfie.RigScene) as scene_cls:
            render_selfie(tmp_path / "a.png", Emotion.NEUTRAL, legacy)
            render_selfie(tmp_path / "b.png", Emotion.ANGRY, legacy)
        assert scene_cls.call_count == 1


def test_local_selfie_command_uses_render_selfie(tmp_path: Path) -> None:
    """Der Befehl ``avatar`` (Rootserver) läuft über render_selfie."""
    from elder_berry.comms.commands.system_commands import SystemCommandHandler

    handler = SystemCommandHandler.__new__(SystemCommandHandler)
    handler._avatar_renderer = _legacy("v2")
    with patch("elder_berry.avatar.selfie.render_selfie") as selfie_call:
        result = handler._avatar_local("angry")
    assert result is not None and result.success
    selfie_call.assert_called_once()
    assert selfie_call.call_args.args[1] is Emotion.ANGRY
    assert result.text == "Saleria (angry)"
    Path(result.image_path).unlink(missing_ok=True)


def test_uses_public_output_size(tmp_path: Path) -> None:
    """Größe über die öffentliche Schnittstelle, nicht über Interna (Codex P1)."""
    pytest.importorskip("pygame")
    import pygame

    legacy = _legacy("v2")
    legacy.output_size = (256, 512)
    target = tmp_path / "small.png"
    assert render_selfie(target, Emotion.NEUTRAL, legacy).render_path == PATH_V2
    assert pygame.image.load(str(target)).get_size() == (256, 512)


def test_layered_renderer_output_size() -> None:
    pytest.importorskip("pygame")
    from elder_berry.avatar.layered_renderer import LayeredSpriteRenderer

    assert LayeredSpriteRenderer().output_size == (512, 1024)
