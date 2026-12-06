"""Tests für RigRenderer – Opt-in-Anbindung des V2-Kopf-Rigs (M3, elder-berry#1657).

Echtes pygame mit SDL-Dummy-Treiber. Der Bestandspfad läuft auf synthetischen,
einfarbig blauen Ebenen, damit ein Rückfall eindeutig erkennbar ist. Ohne
pygame (CI ohne ``[avatar]``) werden die Tests übersprungen.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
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


def _expected(r: RigRenderer, angle: float, eyes, mouth, y_offset: int = 0, brows=None):
    target = pg.Surface((WIDTH, HEIGHT), depth=32)
    target.fill((0, 0, 0))
    sw, sh = r._scene.size
    r._scene.draw(
        target,
        ((WIDTH - sw) // 2, (HEIGHT - sh) // 2 + y_offset),
        angle,
        eyes,
        mouth,
        brows=brows,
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


# ---------------------------------------------------------------------------
# Brauen (#1696)
# ---------------------------------------------------------------------------

ANGRY_EYES = ("eye_left_angry_open", "eye_right_angry_open")


def _pose(r: RigRenderer, name: str):
    return r._scene.manifest.brows.pose(name)


class TestBrows:
    def test_emotion_brow_pose_applied(self, renderer) -> None:
        plan = RenderPlan("angry", *ANGRY_EYES, "mouth_angry_open", brow_pose="angry")
        renderer.render(plan)
        assert _screen(renderer) == _expected(
            renderer, 0, ANGRY_EYES, "mouth_angry_open", brows=_pose(renderer, "angry")
        )

    def test_without_brow_pose_neutral(self, renderer) -> None:
        renderer.render(NEUTRAL)
        assert _screen(renderer) == _expected(
            renderer, 0, OPEN, "mouth_neutral_close", brows=_pose(renderer, "neutral")
        )

    def test_update_uses_current_emotion_brows(self, renderer) -> None:
        """Der Bestandspfad _build_plan setzt die Emotion als Brauen-Pose."""
        from elder_berry.character.base import Emotion

        renderer.show_emotion(Emotion.ANGRY)
        renderer.update()
        assert _screen(renderer) == _expected(
            renderer, 0, ANGRY_EYES, "mouth_angry_open", brows=_pose(renderer, "angry")
        )

    def test_idle_surprise_brows_replace_emotion(self, renderer) -> None:
        renderer.update(
            idle_blink=IdleBlinkOverrides(
                idle_eyes=SURPRISE, idle_mouth="mouth_open", idle_brows="surprise"
            )
        )
        assert _screen(renderer) == _expected(
            renderer, 0, SURPRISE, "mouth_open", brows=_pose(renderer, "surprise")
        )

    def test_idle_brow_raise_envelope_right_only(self, renderer) -> None:
        plan = replace(NEUTRAL, idle_brows="brow_raise")
        neutral = _pose(renderer, "neutral")
        raised = _pose(renderer, "brow_raise")
        with patch("elder_berry.avatar.rig_renderer.time.monotonic") as clock:
            clock.return_value = 100.0
            renderer.render(plan)  # Start der Hüllkurve, Stärke 0
            assert _screen(renderer) == _expected(
                renderer, 0, OPEN, "mouth_neutral_close", brows=neutral
            )
            clock.return_value = 100.7  # Mitte: volle Stärke
            renderer.render(plan)
            peak = {
                "brow_left": neutral["brow_left"],
                "brow_right": replace(
                    raised["brow_right"], max_dy=neutral["brow_right"].max_dy
                ),
            }
            assert _screen(renderer) == _expected(
                renderer, 0, OPEN, "mouth_neutral_close", brows=peak
            )
            clock.return_value = 101.5  # Hüllkurve vorbei, Aktion noch aktiv
            renderer.render(plan)
            assert _screen(renderer) == _expected(
                renderer, 0, OPEN, "mouth_neutral_close", brows=neutral
            )
            clock.return_value = 102.0  # Aktion endet → nächste startet neu
            renderer.render(NEUTRAL)
            assert renderer._idle_raise_started is None

    def test_crossfade_interpolates_brows(self, renderer) -> None:
        from elder_berry.avatar.rig_brows import lerp_set

        old = replace(NEUTRAL, brow_pose="neutral")
        new = RenderPlan(
            "angry", *ANGRY_EYES, "mouth_angry_open", alpha=102, brow_pose="angry"
        )
        renderer._composite_crossfade_to_screen(old, new)
        expected = lerp_set(
            _pose(renderer, "neutral"), _pose(renderer, "angry"), 102 / 255
        )
        assert renderer._frame_brows == expected

    def test_b_cycles_brow_poses_and_x_resets(self, renderer) -> None:
        names = list(renderer._scene.manifest.brows.poses)
        renderer.cycle_brows()
        renderer.cycle_brows()  # zweite Pose
        renderer.render(NEUTRAL)
        assert _screen(renderer) == _expected(
            renderer, 0, OPEN, "mouth_neutral_close", brows=_pose(renderer, names[1])
        )
        renderer.clear_face_override()
        renderer.render(NEUTRAL)
        assert _screen(renderer) == _expected(renderer, 0, OPEN, "mouth_neutral_close")

    @pytest.mark.parametrize("side", ["brow_right", "brow_left"])
    def test_key_raise_lifts_one_side(self, renderer, side) -> None:
        from elder_berry.avatar.rig_brows import mirrored

        neutral = _pose(renderer, "neutral")
        target = _pose(renderer, "brow_raise")["brow_right"]
        if side == "brow_left":
            target = mirrored(target)
        with patch("elder_berry.avatar.rig_renderer.time.monotonic") as clock:
            clock.return_value = 50.0
            renderer.raise_brow(side)
            clock.return_value = 50.7
            renderer.render(NEUTRAL)
            peak = dict(neutral)
            peak[side] = replace(target, max_dy=neutral[side].max_dy)
            assert _screen(renderer) == _expected(
                renderer, 0, OPEN, "mouth_neutral_close", brows=peak
            )
            clock.return_value = 52.0
            renderer.render(NEUTRAL)
            assert renderer._key_raise is None
            assert _screen(renderer) == _expected(
                renderer, 0, OPEN, "mouth_neutral_close", brows=neutral
            )

    def test_keys_b_r_l_mapped(self, renderer) -> None:
        with (
            patch.object(renderer, "cycle_brows") as cycle,
            patch.object(renderer, "raise_brow") as lift,
        ):
            for key in (pg.K_b, pg.K_r, pg.K_l):
                pg.event.post(pg.event.Event(pg.KEYDOWN, key=key))
            assert renderer._pump_events()
        cycle.assert_called_once()
        assert [c.args[0] for c in lift.call_args_list] == ["brow_right", "brow_left"]


def test_idle_action_brows_from_tracked_config(make_renderer, monkeypatch) -> None:
    """Die getrackte YAML liefert die Brauen der Idle-Aktionen an die Policy."""
    from elder_berry.avatar import avatar_config_loader as acl

    tracked = Path(acl.__file__).parent / "assets" / "avatar_config.yaml"
    monkeypatch.setattr(acl, "DEFAULT_CONFIG_PATH", tracked)
    r = make_renderer()
    assert r.idle_action_brows == {"surprise": "surprise", "brow_raise": "brow_raise"}


class TestArmGesture:
    """Bewegliche Arme per Opt-in (M4, elder-berry#1732/#1740)."""

    @pytest.fixture
    def arm_renderer(self, make_renderer) -> RigRenderer:
        return make_renderer(arm=True)

    def test_arm_off_by_default(self, renderer) -> None:
        assert not renderer.arm_active
        assert renderer.start_gesture("wave") is False
        assert not renderer.gesture_active

    def test_arm_loaded_on_request(self, arm_renderer) -> None:
        assert arm_renderer.arm_active
        assert arm_renderer._scene.dynamic_rect != arm_renderer._scene.view_rect

    def test_unknown_gesture_rejected(self, arm_renderer) -> None:
        assert arm_renderer.start_gesture("point") is False

    def test_wave_runs_and_returns_to_rest(self, arm_renderer, monkeypatch) -> None:
        clock = {"t": 100.0}
        monkeypatch.setattr(
            "elder_berry.avatar.rig_renderer.time.monotonic", lambda: clock["t"]
        )
        arm_renderer.render(NEUTRAL)
        rest = _screen(arm_renderer)
        assert arm_renderer.start_gesture("wave") is True
        assert arm_renderer.start_gesture("wave") is False  # läuft schon
        clock["t"] = 101.5
        arm_renderer.render(NEUTRAL)
        assert _screen(arm_renderer) != rest
        assert arm_renderer.arm_frames == 1
        assert arm_renderer.gesture_active
        clock["t"] = 104.0  # nach 3,45 s
        arm_renderer.render(NEUTRAL)
        assert _screen(arm_renderer) == rest
        assert not arm_renderer.gesture_active
        assert arm_renderer.start_gesture("wave") is True

    def test_face_keeps_running_during_wave(self, arm_renderer, monkeypatch) -> None:
        """Blinzeln/Lip-Sync während des Winkens: Gesicht ändert sich, Arm bleibt."""
        clock = {"t": 50.0}
        monkeypatch.setattr(
            "elder_berry.avatar.rig_renderer.time.monotonic", lambda: clock["t"]
        )
        arm_renderer.start_gesture("wave")
        clock["t"] = 51.3
        arm_renderer.render(NEUTRAL)
        open_mouth = _screen(arm_renderer)
        arm_renderer.render(
            replace(
                NEUTRAL, eye_left=CLOSED[0], eye_right=CLOSED[1], mouth="mouth_open"
            )
        )
        assert _screen(arm_renderer) != open_mouth
        assert arm_renderer.arm_frames == 2

    def test_crossfade_draws_arm(self, arm_renderer, monkeypatch) -> None:
        clock = {"t": 10.0}
        monkeypatch.setattr(
            "elder_berry.avatar.rig_renderer.time.monotonic", lambda: clock["t"]
        )
        arm_renderer.start_gesture("wave")
        clock["t"] = 11.0
        new = replace(NEUTRAL, eye_left=SURPRISE[0], eye_right=SURPRISE[1], alpha=128)
        arm_renderer._composite_crossfade_to_screen(NEUTRAL, new)
        assert arm_renderer._frame_arms is not None
        assert not arm_renderer._frame_arms["arm_right"].is_rest
        assert arm_renderer._frame_arms["arm_left"].is_rest

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("K_w", {"wave"}),
            ("K_q", {"wave_left"}),
            ("K_SPACE", {"wave", "wave_left"}),
        ],
    )
    def test_keys_start_gestures(self, arm_renderer, key, expected) -> None:
        arm_renderer._handle_key(getattr(pg, key))
        assert arm_renderer.gesture_active
        driver = arm_renderer._arm_driver
        assert set(driver.running_gestures(time.monotonic())) == expected

    def test_both_arms_wave_independently(self, arm_renderer, monkeypatch) -> None:
        clock = {"t": 100.0}
        monkeypatch.setattr(
            "elder_berry.avatar.rig_renderer.time.monotonic", lambda: clock["t"]
        )
        arm_renderer.render(NEUTRAL)
        rest = _screen(arm_renderer)
        assert arm_renderer.start_gesture("wave_left") is True
        clock["t"] = 101.0
        assert arm_renderer.start_gesture("wave") is True  # andere Kette
        assert arm_renderer.start_gesture("wave_both") is False  # beide belegt
        arm_renderer.render(NEUTRAL)
        assert _screen(arm_renderer) != rest
        clock["t"] = 105.0  # beide vorbei
        arm_renderer.render(NEUTRAL)
        assert _screen(arm_renderer) == rest
        assert arm_renderer.start_gesture("wave_both") is True

    def test_posture_glides_and_gets_baked(self, arm_renderer, monkeypatch) -> None:
        """Gehaltene Haltung wird gebacken: danach kein Arm-Frame mehr."""
        clock = {"t": 100.0}
        monkeypatch.setattr(
            "elder_berry.avatar.rig_renderer.time.monotonic", lambda: clock["t"]
        )
        arm_renderer.render(NEUTRAL)
        rest = _screen(arm_renderer)
        arm_renderer._handle_key(pg.K_p)  # Ruhe → slight_bend
        assert arm_renderer._arm_driver.posture == "slight_bend"
        clock["t"] = 100.2
        arm_renderer.render(NEUTRAL)
        assert arm_renderer.arm_frames == 1  # gleitet noch
        clock["t"] = 101.0
        arm_renderer.render(NEUTRAL)
        held = _screen(arm_renderer)
        assert held != rest
        assert arm_renderer.arm_frames == 1  # gebacken statt bewegt
        assert arm_renderer._scene.baked_arms["arm_left"].angles == (3.0, 11.0, -3.0)
        arm_renderer.render(NEUTRAL)
        assert _screen(arm_renderer) == held
        arm_renderer._handle_key(pg.K_p)  # zurück in Ruhe
        clock["t"] = 102.0
        arm_renderer.render(NEUTRAL)
        assert _screen(arm_renderer) == rest

    def test_posture_without_arm(self, renderer) -> None:
        assert renderer.set_arm_posture("slight_bend") is False
        renderer.cycle_arm_posture()  # wirkungslos

    def test_manifest_without_arms_warns(self, make_renderer, tmp_path, caplog) -> None:
        import json
        import shutil

        from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR

        rig = tmp_path / "rig"
        shutil.copytree(DEFAULT_RIG_DIR, rig)
        raw = json.loads((rig / "manifest.json").read_text(encoding="utf-8"))
        del raw["arms"]
        (rig / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with caplog.at_level(logging.WARNING):
            r = make_renderer(arm=True, rig_dir=rig)
        assert r._scene is not None and not r.arm_active
        assert "keinen arms-Abschnitt" in caplog.text


def test_expired_gesture_does_not_block_after_fallback(
    make_renderer, monkeypatch
) -> None:
    """Zeichnet nach dem Start nur der Bestand, verfällt die Geste trotzdem (Codex P2)."""
    clock = {"t": 200.0}
    monkeypatch.setattr(
        "elder_berry.avatar.rig_renderer.time.monotonic", lambda: clock["t"]
    )
    r = make_renderer(arm=True)
    assert r.start_gesture("wave") is True
    clock["t"] = 201.0
    r.render(replace(NEUTRAL, eye_left=WELCOME_EYES[0], eye_right=WELCOME_EYES[1]))
    assert r.start_gesture("wave") is False  # läuft noch
    clock["t"] = 204.0  # 3,45 s vorbei, nur Bestand gezeichnet
    r.render(replace(NEUTRAL, eye_left=WELCOME_EYES[0], eye_right=WELCOME_EYES[1]))
    assert r.start_gesture("wave") is True
