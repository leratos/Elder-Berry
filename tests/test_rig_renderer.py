"""Tests für RigRenderer – Opt-in-Anbindung des V2-Kopf-Rigs (M3, elder-berry#1657).

Echtes pygame mit SDL-Dummy-Treiber. Der Bestandspfad läuft auf synthetischen,
einfarbig blauen Ebenen, damit ein Rückfall eindeutig erkennbar ist. Ohne
pygame (CI ohne ``[avatar]``) werden die Tests übersprungen.
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

pg = pytest.importorskip("pygame")

from elder_berry.avatar.head_tilt import HeadTiltDriver  # noqa: E402
from elder_berry.avatar.idle_policy import IdleBlinkOverrides  # noqa: E402
from elder_berry.avatar.layered_renderer import (  # noqa: E402
    CrossfadeScope,
    LayeredSpriteRenderer,
)
from elder_berry.avatar.render_plan import RenderPlan  # noqa: E402
from elder_berry.avatar.rig_renderer import RigRenderer  # noqa: E402

OPEN = ("eye_left_open", "eye_right_open")
CLOSED = ("eye_left_close", "eye_right_close")
SIDE = ("eye_left_side_open", "eye_right_side_open")
SURPRISE = ("eye_left_surprise_open", "eye_right_surprise_open")
CHEERFUL = ("eye_left_cheerful_open", "eye_right_cheerful_open")
GLANCE_LEFT = ("eye_left_glance_left_open", "eye_right_glance_left_open")
# Gibt es nur im Bestand, nicht in V2.
WELCOME_EYES = ("eye_left_welcome_open", "eye_right_welcome_open")
NEUTRAL = RenderPlan("relaxed", *OPEN, "mouth_neutral_close")
OLD_BLUE = (0, 0, 255)
WIDTH, HEIGHT = 720, 1280


@pytest.fixture
def old_assets(tmp_path: Path, monkeypatch) -> Path:
    """Synthetischer Bestands-Satz; isoliert von User-/Repo-Avatar-Config."""
    from elder_berry.avatar import avatar_config_loader as acl

    monkeypatch.setattr(acl, "DEFAULT_CONFIG_PATH", tmp_path / "_none_default.yaml")
    monkeypatch.setattr(acl, "USER_CONFIG_PATH", tmp_path / "_none_user.yaml")
    assets = tmp_path / "old_assets"
    body = pg.Surface((100, 200), flags=pg.SRCALPHA)
    body.fill((*OLD_BLUE, 255))
    (assets / "body").mkdir(parents=True)
    for name in ("relaxed", "welcome"):
        pg.image.save(body, str(assets / "body" / f"{name}.png"))
    return assets


@pytest.fixture
def make_renderer(old_assets, monkeypatch):
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    created: list[RigRenderer] = []

    def factory(**kwargs) -> RigRenderer:
        kwargs.setdefault("head_tilt", HeadTiltDriver(auto=False))
        r = RigRenderer(assets_dir=old_assets, **kwargs)
        r.initialize(width=WIDTH, height=HEIGHT)
        r._breathing_enabled = False
        r._clock = None  # kein 30-FPS-Throttle in Tests
        created.append(r)
        return r

    yield factory
    for r in created:
        r.shutdown()


@pytest.fixture
def renderer(make_renderer) -> RigRenderer:
    return make_renderer()


def _expected(r: RigRenderer, angle: float, eyes, mouth, y_offset: int = 0):
    target = pg.Surface((WIDTH, HEIGHT), depth=32)
    target.fill((0, 0, 0))
    sw, sh = r._scene.size
    r._scene.draw(
        target, ((WIDTH - sw) // 2, (HEIGHT - sh) // 2 + y_offset), angle, eyes, mouth
    )
    return pg.image.tobytes(target, "RGB")


def _screen(r: RigRenderer) -> bytes:
    return pg.image.tobytes(r._screen, "RGB")


def _has_old_blue(r: RigRenderer) -> bool:
    return r._screen.get_at((WIDTH // 2, HEIGHT // 2))[:3] == OLD_BLUE


class TestPlanSelection:
    def test_rig_loaded(self, renderer) -> None:
        assert renderer._scene is not None
        assert renderer._scene.size == (640, 1280)

    def test_neutral_plan_is_rig(self, renderer) -> None:
        assert renderer.supports(NEUTRAL)
        renderer.render(NEUTRAL)
        assert _screen(renderer) == _expected(renderer, 0, OPEN, "mouth_neutral_close")

    @pytest.mark.parametrize(
        "plan",
        [
            RenderPlan("relaxed", "eye_left_open", "eye_right_close", "mouth_tiny"),
            RenderPlan("relaxed", *WELCOME_EYES, "mouth_tiny"),
            RenderPlan("relaxed", *OPEN, "mouth_confident_halfopen"),
            RenderPlan("relaxed", *OPEN, "mouth_neutral_close", effect="sparkle"),
        ],
        ids=["mixed_eyes", "old_only_eyes", "old_only_mouth", "effect"],
    )
    def test_unsupported_plan_falls_back_completely(self, renderer, plan) -> None:
        assert not renderer.supports(plan)
        renderer.render(plan)
        assert _has_old_blue(renderer)

    def test_emotion_body_uses_shared_v2_body(self, renderer) -> None:
        """#1666/#1679: V2-Emotionen zeichnen den gemeinsamen relaxed-Körper."""
        plan = RenderPlan("welcome", *CHEERFUL, "mouth_friendly_open")
        assert renderer.supports(plan)
        renderer.render(plan)
        assert _screen(renderer) == _expected(
            renderer, 0, CHEERFUL, "mouth_friendly_open"
        )

    @pytest.mark.parametrize(
        ("body", "eyes", "mouth"),
        [
            (
                "angry",
                ("eye_left_angry_open", "eye_right_angry_open"),
                "mouth_angry_open",
            ),
            ("idle", ("eye_left_side_open", "eye_right_side_open"), "mouth_smirk_open"),
            (
                "confident",
                ("eye_left_confident_open", "eye_right_confident_open"),
                "mouth_grin",
            ),
            (
                "thinking",
                ("eye_left_side_open", "eye_right_side_open"),
                "mouth_think_close",
            ),
            (
                "relaxed",
                ("eye_left_tired_open", "eye_right_tired_open"),
                "mouth_halfopen",
            ),
            ("shy", ("eye_left_shy_open", "eye_right_shy_open"), "mouth_shy_close"),
            ("tired", ("eye_left_tired_open", "eye_right_tired_open"), "mouth_pout"),
            ("shy", ("eye_left_sad_open", "eye_right_sad_open"), "mouth_pout"),
        ],
        ids=[
            "angry",
            "sarcastic",
            "motivated",
            "thoughtful",
            "whisper",
            "shy",
            "depressed",
            "sad",
        ],
    )
    def test_all_configured_emotions_render_in_rig(
        self, renderer, body, eyes, mouth
    ) -> None:
        plan = RenderPlan(body, *eyes, mouth)
        assert renderer.supports(plan)
        renderer.render(plan)
        assert _screen(renderer) == _expected(renderer, 0, eyes, mouth)

    def test_component_keys_include_v2_faces(self, renderer) -> None:
        """Sonst filtert die IdleBehaviorPolicy glance_left (nur V2) heraus."""
        keys = renderer.component_keys
        assert "eye_left_glance_left_open" in keys
        assert "mouth_grin" in keys
        assert "relaxed" in keys  # Bestand bleibt enthalten

    def test_custom_body_keys(self, make_renderer) -> None:
        r = make_renderer(rig_body_keys=("idle",))
        assert not r.supports(NEUTRAL)
        assert r.supports(RenderPlan("idle", *OPEN, "mouth_open"))

    def test_broken_rig_dir_keeps_old_renderer(
        self, make_renderer, tmp_path, caplog
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="elder_berry.avatar.rig_renderer"):
            r = make_renderer(rig_dir=tmp_path / "missing")
        assert r._scene is None
        assert "V2-Rig nicht geladen" in caplog.text
        r.render(NEUTRAL)
        assert _has_old_blue(r)


class TestFrame:
    def test_breathing_offset_moves_compound(self, renderer) -> None:
        plan = RenderPlan("relaxed", *OPEN, "mouth_neutral_close", y_offset=2)
        renderer.render(plan)
        assert _screen(renderer) == _expected(
            renderer, 0, OPEN, "mouth_neutral_close", y_offset=2
        )

    def test_fade_from_black(self, renderer) -> None:
        renderer.render(NEUTRAL)
        opaque = _screen(renderer)
        renderer.render(NEUTRAL.with_alpha(0))
        assert set(_screen(renderer)) == {0}
        renderer.render(NEUTRAL.with_alpha(128))
        half = _screen(renderer)
        assert half != opaque
        assert all(h <= o for h, o in zip(half, opaque, strict=True))

    def test_update_applies_blink_lipsync_and_angle(self, renderer) -> None:
        renderer.head_tilt.nudge(1)
        renderer.show_speaking(True)
        renderer.update(
            speaking_mouth="mouth_wide",
            idle_blink=IdleBlinkOverrides(blink_eyes=CLOSED),
        )
        assert renderer.head_angle == 5.0
        assert _screen(renderer) == _expected(renderer, 5.0, CLOSED, "mouth_wide")

    def test_return_to_zero_is_identical(self, renderer) -> None:
        renderer.update()
        start = _screen(renderer)
        renderer.head_tilt.nudge(1)
        renderer.head_tilt.nudge(1)
        renderer.update()
        assert _screen(renderer) != start
        renderer.head_tilt.reset()
        renderer.update()
        assert _screen(renderer) == start

    @pytest.mark.parametrize(
        ("idle", "eyes", "mouth"),
        [
            (IdleBlinkOverrides(idle_eyes=SIDE), SIDE, "mouth_neutral_close"),
            (
                IdleBlinkOverrides(idle_eyes=GLANCE_LEFT),
                GLANCE_LEFT,
                "mouth_neutral_close",
            ),
            (
                IdleBlinkOverrides(idle_eyes=SURPRISE, idle_mouth="mouth_open"),
                SURPRISE,
                "mouth_open",
            ),
            (
                IdleBlinkOverrides(idle_mouth="mouth_friendly_open"),
                OPEN,
                "mouth_friendly_open",
            ),
        ],
        ids=["glance_right", "glance_left", "surprise", "smile"],
    )
    def test_idle_actions_stay_in_rig(self, renderer, idle, eyes, mouth) -> None:
        """Seit #1668 laufen alle Neutral-Idle-Aktionen ohne Figurwechsel."""
        renderer.update(idle_blink=idle)
        assert _screen(renderer) == _expected(renderer, 0, eyes, mouth)

    def test_blink_beats_idle_eyes(self, renderer) -> None:
        renderer.update(
            idle_blink=IdleBlinkOverrides(blink_eyes=CLOSED, idle_eyes=SIDE)
        )
        assert _screen(renderer) == _expected(
            renderer, 0, CLOSED, "mouth_neutral_close"
        )

    def test_unsupported_state_switches_to_old_renderer_and_back(
        self, renderer
    ) -> None:
        renderer.update()
        rig_frame = _screen(renderer)
        renderer.update(idle_blink=IdleBlinkOverrides(idle_eyes=WELCOME_EYES))
        assert _has_old_blue(renderer)
        renderer.update()
        assert _screen(renderer) == rig_frame


class TestCrossfade:
    def test_both_supported_blends_in_rig(self, renderer) -> None:
        new = RenderPlan("relaxed", *CLOSED, "mouth_open", alpha=128)
        with (
            patch.object(LayeredSpriteRenderer, "_blit_centered") as old_blit,
            patch.object(LayeredSpriteRenderer, "_blit_to") as old_to,
        ):
            renderer._composite_crossfade_to_screen(NEUTRAL, new)
        old_blit.assert_not_called()
        old_to.assert_not_called()
        frame = _screen(renderer)
        assert frame != _expected(renderer, 0, OPEN, "mouth_neutral_close")
        assert frame != _expected(renderer, 0, CLOSED, "mouth_open")

    def test_mouth_only_scope_uses_full_blend_in_rig(self, make_renderer) -> None:
        r = make_renderer(crossfade_scope=CrossfadeScope.MOUTH_ONLY)
        new = RenderPlan("relaxed", *OPEN, "mouth_open", alpha=100)
        with patch.object(RigRenderer, "_composite_mouth_only") as mouth_only:
            r._composite_crossfade_to_screen(NEUTRAL, new)
        mouth_only.assert_not_called()
        assert not _has_old_blue(r)

    def test_one_unsupported_plan_falls_back(self, renderer) -> None:
        new = RenderPlan("welcome", *WELCOME_EYES, "mouth_neutral_close", alpha=128)
        renderer._composite_crossfade_to_screen(NEUTRAL, new)
        # Neu hat Bestands-Augen → beide Pläne zeichnet der Bestand: nur Blau.
        assert _has_old_blue(renderer)


class TestKeys:
    def _press(self, r: RigRenderer, key: int) -> None:
        pg.event.post(pg.event.Event(pg.KEYDOWN, key=key))
        assert r._pump_events()

    def test_arrow_zero_and_auto_keys(self, renderer) -> None:
        tilt = renderer.head_tilt
        self._press(renderer, pg.K_RIGHT)
        assert tilt.angle_at(0.0) == 5.0
        self._press(renderer, pg.K_LEFT)
        self._press(renderer, pg.K_LEFT)
        assert tilt.angle_at(0.0) == -5.0
        self._press(renderer, pg.K_a)
        assert tilt.auto
        self._press(renderer, pg.K_0)
        assert not tilt.auto
        assert tilt.angle_at(0.0) == 0.0

    def test_quit_still_stops(self, renderer) -> None:
        pg.event.post(pg.event.Event(pg.QUIT))
        assert not renderer._pump_events()
        assert not renderer.is_running()


class TestFaceOverride:
    """Testtasten E/M/X: fester Ausdruck für die Sichtprüfung."""

    def _press(self, r: RigRenderer, key: int) -> None:
        pg.event.post(pg.event.Event(pg.KEYDOWN, key=key))
        assert r._pump_events()

    def test_e_cycles_all_eye_pairs_then_auto(self, renderer) -> None:
        pairs = renderer._scene.manifest.eye_pairs
        for eyes in pairs:
            self._press(renderer, pg.K_e)
            renderer.update()
            assert _screen(renderer) == _expected(
                renderer, 0, eyes, "mouth_neutral_close"
            )
        self._press(renderer, pg.K_e)  # zurück auf Automatik
        renderer.update(idle_blink=IdleBlinkOverrides(blink_eyes=CLOSED))
        assert _screen(renderer) == _expected(
            renderer, 0, CLOSED, "mouth_neutral_close"
        )

    def test_m_fixes_mouth_even_while_speaking(self, renderer) -> None:
        mouths = renderer._scene.manifest.mouth_keys
        for _ in range(mouths.index("mouth_friendly_open") + 1):
            self._press(renderer, pg.K_m)
        renderer.show_speaking(True)
        renderer.update(speaking_mouth="mouth_wide")
        assert _screen(renderer) == _expected(renderer, 0, OPEN, "mouth_friendly_open")

    def test_combined_and_x_resets(self, renderer) -> None:
        self._press(renderer, pg.K_e)
        self._press(renderer, pg.K_e)
        self._press(renderer, pg.K_e)  # drittes Paar: Seitenblick
        for _ in range(4):
            self._press(renderer, pg.K_m)  # vierter Mund: mouth_open
        renderer.update()
        assert _screen(renderer) == _expected(renderer, 0, SIDE, "mouth_open")
        self._press(renderer, pg.K_x)
        renderer.update()
        assert _screen(renderer) == _expected(renderer, 0, OPEN, "mouth_neutral_close")

    def test_override_does_not_affect_other_emotions(self, renderer) -> None:
        self._press(renderer, pg.K_e)
        renderer.render(
            RenderPlan("relaxed", *OPEN, "mouth_neutral_close", effect="sparkle")
        )
        assert _has_old_blue(renderer)

    def test_override_applies_to_rig_crossfade(self, renderer) -> None:
        self._press(renderer, pg.K_m)
        self._press(renderer, pg.K_m)  # mouth_tiny
        new = RenderPlan("relaxed", *OPEN, "mouth_wide", alpha=128)
        renderer._composite_crossfade_to_screen(NEUTRAL, new)
        # Beide Pläne tragen nach dem Override denselben Mund → wie Einzelbild.
        frame = _screen(renderer)
        expected = _expected(renderer, 0, OPEN, "mouth_tiny")
        assert max(abs(a - b) for a, b in zip(frame, expected, strict=True)) <= 2
