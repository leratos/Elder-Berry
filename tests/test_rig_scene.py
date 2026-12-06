"""Tests für RigScene/RigManifest – Saleria-V2-Kopf-Rig (M3, elder-berry#1657).

Gegen die getrackten V2-Assets in ``assets_rig/saleria_v2`` (Stand
Brauenprobe 03, #1694-#1696) und ihre 21 Sollbilder (Ausschnitte 430x486 auf
Schwarz; je Eintrag Winkel, Augen, Mund und Brauen-Pose im Manifest). Ohne
pygame (CI ohne ``[avatar]``) werden die Bildtests übersprungen.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from elder_berry.avatar.rig_brows import BrowPose
from elder_berry.avatar.rig_scene import (
    DEFAULT_RIG_DIR,
    RigAssetError,
    RigManifest,
    fit_size,
)

OPEN = ("eye_left_open", "eye_right_open")
CLOSED = ("eye_left_close", "eye_right_close")
SIDE = ("eye_left_side_open", "eye_right_side_open")
SURPRISE = ("eye_left_surprise_open", "eye_right_surprise_open")
GLANCE_LEFT = ("eye_left_glance_left_open", "eye_right_glance_left_open")
ANGRY = ("eye_left_angry_open", "eye_right_angry_open")
NEUTRAL_MOUTH = "mouth_neutral_close"

# Die Sollbilder wurden mit diesem Build aufgenommen (START_HIER.md). Nur dort
# wird Pixelgleichheit verlangt; andere Builds (z.B. pygame-ce auf dem RPi5)
# müssen innerhalb der Toleranz der Vorschau-Selbstprüfung liegen.
REFERENCE_BUILD = ("2.6.1", (2, 28, 4))
FOREIGN_BUILD_TOLERANCE = 4


def _manifest_json() -> dict:
    return json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Manifest (ohne pygame)
# ---------------------------------------------------------------------------


class TestManifest:
    def test_loads_contract_values(self) -> None:
        m = RigManifest.load(DEFAULT_RIG_DIR)
        assert m.version == "saleria-v2-armprobe-links-01"
        assert m.body_key == "relaxed"
        assert m.canvas == (887, 1774)
        assert m.view_rect == (228, 0, 430, 486)
        assert m.head_rect == (294, 0, 296, 310)
        assert m.pivot == (444, 292)
        assert m.max_head_angle == 10.0
        assert m.nape_angle_factor == 0.5
        assert m.eye_pairs[:5] == (OPEN, CLOSED, SIDE, SURPRISE, GLANCE_LEFT)
        assert len(m.eye_pairs) == 11
        assert m.mouth_keys[:6] == (
            NEUTRAL_MOUTH,
            "mouth_tiny",
            "mouth_halfopen",
            "mouth_open",
            "mouth_wide",
            "mouth_friendly_open",
        )
        assert len(m.mouth_keys) == 12
        assert len(m.layers) == 55  # 45 Kopf/Körper + 5 Arm rechts + 5 links (#1740)
        assert m.brows is not None
        assert m.brow_keys == ("brow_left", "brow_right")
        assert m.brows.pivots == {"brow_left": (383, 164), "brow_right": (495, 164)}
        assert set(m.brows.poses) >= {
            "neutral",
            "angry",
            "sad",
            "shy",
            "surprise",
            "brow_raise",
        }
        assert m.brows.poses["angry"]["brow_left"] == BrowPose(2, 8, 6, 11)

    def test_every_configured_emotion_has_brow_pose(self) -> None:
        from elder_berry.avatar.avatar_config_loader import (
            DEFAULT_CONFIG_PATH,
            load_avatar_config,
        )

        config = load_avatar_config(DEFAULT_CONFIG_PATH)
        m = RigManifest.load(DEFAULT_RIG_DIR)
        assert m.brows is not None
        assert {e.value for e in config.emotions} <= set(m.brows.poses)
        idle_brows = {a.brows for a in config.idle_actions if a.brows}
        assert idle_brows == {"surprise", "brow_raise"}
        assert idle_brows <= set(m.brows.poses)

    def test_legacy_static_brows_without_brows_section(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        del raw["brows"]
        order = raw["head_back_to_front"]
        order[order.index("brow_left")] = "brows_neutral"
        order.remove("brow_right")
        raw["layers"].append(
            {
                "key": "brows_neutral",
                "path": "ebenen/brows_neutral.png",
                "origin_xy": [365, 148],
                "size_wh": [148, 36],
                "sha256": "0" * 64,
            }
        )
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        m = RigManifest.load(tmp_path)
        assert m.brows is None
        assert m.brow_keys == ("brows_neutral",)

    def test_brows_without_neutral_pose_raises(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        del raw["brows"]["poses"]["neutral"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="neutral"):
            RigManifest.load(tmp_path)

    def test_brow_layer_missing_raises(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        raw["layers"] = [e for e in raw["layers"] if e["key"] != "brow_right"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="brow_right"):
            RigManifest.load(tmp_path)

    def test_covers_every_configured_face_key(self) -> None:
        """Alle Augen-/Mund-Keys der getrackten Config (Emotionen, Idle,
        Lip-Sync) sind V2-Ebenen."""
        from elder_berry.avatar.avatar_config_loader import (
            DEFAULT_CONFIG_PATH,
            load_avatar_config,
        )

        config = load_avatar_config(DEFAULT_CONFIG_PATH)
        m = RigManifest.load(DEFAULT_RIG_DIR)
        pairs = set(m.eye_pairs)
        mouths = set(m.mouth_keys)
        for layers in config.emotions.values():
            assert (layers.eye_left, layers.eye_right) in pairs
            assert layers.mouth in mouths
        for action in config.idle_actions:
            if action.eye_left is not None:
                assert (action.eye_left, action.eye_right) in pairs
            if action.mouth is not None:
                assert action.mouth in mouths
        assert set(config.lip_sync_weights) <= mouths

    def test_without_idle_sections_only_base_face(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        for key in (
            "idle_eye_pairs",
            "idle_mouth_keys",
            "emotion_eye_pairs",
            "emotion_mouth_keys",
            "body_key",
        ):
            del raw[key]
        base = {k for pair in raw["eye_pairs_open_then_closed"] for k in pair}
        base |= set(raw["mouth_keys_in_preview_order"])
        base |= {"hair_back", "bald_head_clean", "brow_left", "brow_right"}
        base.add("hair_front")
        raw["head_back_to_front"] = [k for k in raw["head_back_to_front"] if k in base]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        m = RigManifest.load(tmp_path)
        assert m.eye_pairs == (OPEN, CLOSED)
        assert len(m.mouth_keys) == 5
        assert m.body_key == "relaxed"

    def test_unassigned_head_layer_raises(self, tmp_path: Path) -> None:
        """Ein Gesichtsteil ohne Paar/Mund-Zuordnung würde fest eingebacken."""
        raw = _manifest_json()
        del raw["idle_eye_pairs"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="eye_left_glance_left_open"):
            RigManifest.load(tmp_path)

    def test_tracked_files_match_checksums(self) -> None:
        RigManifest.load(DEFAULT_RIG_DIR).verify_files()

    def test_missing_manifest_raises(self, tmp_path: Path) -> None:
        with pytest.raises(RigAssetError, match="nicht lesbar"):
            RigManifest.load(tmp_path)

    def test_missing_layer_entry_raises(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        raw["layers"] = [e for e in raw["layers"] if e["key"] != "nape_bridge"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="nape_bridge"):
            RigManifest.load(tmp_path)

    def test_incomplete_manifest_raises(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        del raw["pivot_xy"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="unvollständig"):
            RigManifest.load(tmp_path)

    def test_face_layer_outside_head_order_raises(self, tmp_path: Path) -> None:
        raw = _manifest_json()
        raw["head_back_to_front"].remove("mouth_tiny")
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="mouth_tiny"):
            RigManifest.load(tmp_path)

    def test_modified_png_fails_checksum(self, tmp_path: Path) -> None:
        rig = tmp_path / "rig"
        shutil.copytree(DEFAULT_RIG_DIR, rig)
        png = rig / "ebenen" / "mouth_open.png"
        png.write_bytes(png.read_bytes() + b"\x00")
        with pytest.raises(RigAssetError, match="mouth_open.png"):
            RigManifest.load(rig).verify_files()

    def test_missing_png_fails_checksum(self, tmp_path: Path) -> None:
        rig = tmp_path / "rig"
        shutil.copytree(DEFAULT_RIG_DIR, rig)
        (rig / "ebenen" / "body.png").unlink()
        with pytest.raises(RigAssetError, match="fehlt"):
            RigManifest.load(rig).verify_files()


def test_fit_size_matches_layered_renderer_scaling() -> None:
    assert fit_size((887, 1774), (720, 1280)) == (640, 1280)
    assert fit_size((887, 1774), (512, 1024)) == (512, 1024)
    assert fit_size((887, 1774), (887, 1774)) == (887, 1774)


# ---------------------------------------------------------------------------
# Bildtests (pygame)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pg():
    return pytest.importorskip("pygame")


@pytest.fixture(scope="module")
def native(pg):
    from elder_berry.avatar.rig_scene import RigScene

    return RigScene.from_dir()


@pytest.fixture(scope="module")
def scaled(pg):
    from elder_berry.avatar.rig_scene import RigScene

    return RigScene.from_dir(output_size=(640, 1280))


def _flat(pg, surface, color=(0, 0, 0)):
    flat = pg.Surface(surface.get_size(), depth=32)
    flat.fill(color)
    flat.blit(surface, (0, 0), special_flags=pg.BLEND_PREMULTIPLIED)
    return flat


def _rgb(pg, surface) -> bytes:
    return pg.image.tobytes(surface, "RGB")


def _assert_matches(pg, actual: bytes, expected: bytes) -> None:
    assert len(actual) == len(expected)
    if (pg.version.ver, pg.get_sdl_version()) == REFERENCE_BUILD:
        assert actual == expected
    else:
        delta = max(abs(a - b) for a, b in zip(actual, expected, strict=True))
        assert delta <= FOREIGN_BUILD_TOLERANCE


def _manifest_cases() -> list[dict]:
    return _manifest_json()["reference_frames"]


class TestReferenceFrames:
    def test_twentyone_manifest_reference_frames(self) -> None:
        cases = _manifest_cases()
        assert len(cases) == 21
        assert all((DEFAULT_RIG_DIR / c["path"]).exists() for c in cases)

    @pytest.mark.parametrize(
        "case", _manifest_cases(), ids=lambda c: Path(c["path"]).stem
    )
    def test_manifest_view(self, pg, native, case) -> None:
        """Ausschnitt 430x486 auf Schwarz mit Augen/Mund/Brauen aus dem Manifest."""
        brows = native.manifest.brows.pose(case["brow_pose"])
        view = native.render_view(
            case["angle_deg"], tuple(case["eyes"]), case["mouth"], brows=brows
        )
        expected = pg.image.load(str(DEFAULT_RIG_DIR / case["path"]))
        _assert_matches(pg, _rgb(pg, _flat(pg, view)), _rgb(pg, expected))


class TestBrows:
    def _view(self, pg, native, pose, angle=0, eyes=OPEN):
        brows = native.manifest.brows.pose(pose) if isinstance(pose, str) else pose
        return _rgb(pg, native.render_view(angle, eyes, NEUTRAL_MOUTH, brows=brows))

    def test_none_means_neutral_pose(self, pg, native) -> None:
        assert _rgb(pg, native.render_view(5, OPEN, NEUTRAL_MOUTH)) == self._view(
            pg, native, "neutral", angle=5
        )

    def test_every_pose_differs_from_neutral(self, pg, native) -> None:
        neutral = self._view(pg, native, "neutral")
        for name in native.manifest.brows.poses:
            if name != "neutral":
                assert self._view(pg, native, name) != neutral, name

    def test_return_to_neutral_is_identical(self, pg, native) -> None:
        start = self._view(pg, native, "neutral", angle=10)
        for name in ("angry", "brow_raise", "sad"):
            self._view(pg, native, name, angle=10)
        assert self._view(pg, native, "neutral", angle=10) == start

    def test_interpolation_lies_between(self, pg, native) -> None:
        from elder_berry.avatar.rig_brows import lerp_set

        spec = native.manifest.brows
        half = lerp_set(spec.pose("neutral"), spec.pose("angry"), 0.5)
        mid = self._view(pg, native, half, eyes=ANGRY)
        assert mid != self._view(pg, native, "neutral", eyes=ANGRY)
        assert mid != self._view(pg, native, "angry", eyes=ANGRY)

    def test_max_dy_limits_downward_offset(self, pg, native) -> None:
        spec = native.manifest.brows
        capped = {
            k: BrowPose(0, 50, 0, p.max_dy) for k, p in spec.pose("neutral").items()
        }
        at_limit = {
            k: BrowPose(0, p.max_dy, 0, p.max_dy)
            for k, p in spec.pose("neutral").items()
        }
        assert self._view(pg, native, capped) == self._view(pg, native, at_limit)

    def test_brows_only_change_head_region(self, pg, native) -> None:
        """Brauen bewegen sich in der Kopfgruppe; Körper/Kragen bleiben gleich."""
        a = native.render_view(0, OPEN, NEUTRAL_MOUTH, brows=None)
        b = native.render_view(
            0, OPEN, NEUTRAL_MOUTH, brows=native.manifest.brows.pose("surprise")
        )
        hx, hy, hw, hh = native.manifest.head_rect
        vx, vy, _, _ = native.view_rect
        for surface in (a, b):
            surface.fill((0, 0, 0, 0), (hx - vx, hy - vy, hw, hh))
        assert _rgb(pg, a) == _rgb(pg, b)

    def test_scaled_brows_close_to_downscaled_native(self, pg, native, scaled) -> None:
        for name, angle in (("angry", -10), ("brow_raise", 10), ("sad", 0)):
            big = pg.Surface(native.size, depth=32)
            big.fill((0, 0, 0))
            native.draw(
                big,
                (0, 0),
                angle,
                ANGRY,
                NEUTRAL_MOUTH,
                brows=native.manifest.brows.pose(name),
            )
            expected = _rgb(pg, pg.transform.smoothscale(big, (640, 1280)))
            small = pg.Surface((640, 1280), depth=32)
            small.fill((0, 0, 0))
            scaled.draw(
                small,
                (0, 0),
                angle,
                ANGRY,
                NEUTRAL_MOUTH,
                brows=scaled.manifest.brows.pose(name),
            )
            diffs = [abs(a - b) for a, b in zip(_rgb(pg, small), expected, strict=True)]
            assert sum(diffs) / len(diffs) < 0.25, name
            assert sum(d > 20 for d in diffs) < 0.0005 * len(diffs), name


class TestMotion:
    def test_return_to_zero_is_identical(self, pg, native) -> None:
        start = _rgb(pg, native.render_view(0, OPEN, NEUTRAL_MOUTH))
        for angle in (5, 10, -10, -3.7):
            native.render_view(angle, CLOSED, "mouth_wide")
        assert _rgb(pg, native.render_view(0, OPEN, NEUTRAL_MOUTH)) == start

    def test_angle_is_clamped(self, pg, native) -> None:
        def view(angle):
            return _rgb(pg, native.render_view(angle, OPEN, NEUTRAL_MOUTH))

        assert view(25) == view(10)
        assert view(-40) == view(-10)

    def test_every_face_state_differs(self, pg, native) -> None:
        frames = {
            _rgb(pg, native.render_view(10, eyes, mouth))
            for eyes in native.manifest.eye_pairs
            for mouth in native.manifest.mouth_keys
        }
        assert len(frames) == 11 * 12

    def test_unsupported_face_raises(self, native) -> None:
        with pytest.raises(KeyError):
            native.render_view(0, ("eye_left_open", "eye_right_close"), NEUTRAL_MOUTH)
        with pytest.raises(KeyError):
            native.render_view(0, OPEN, "mouth_confident_halfopen")

    def test_supports(self, native) -> None:
        assert native.supports(OPEN, NEUTRAL_MOUTH)
        assert native.supports(CLOSED, "mouth_wide")
        assert native.supports(SIDE, NEUTRAL_MOUTH)
        assert native.supports(SURPRISE, "mouth_open")
        assert native.supports(OPEN, "mouth_friendly_open")
        assert native.supports(GLANCE_LEFT, NEUTRAL_MOUTH)
        assert native.supports(
            ("eye_left_cheerful_open", "eye_right_cheerful_open"), "mouth_grin"
        )
        assert not native.supports(
            ("eye_left_welcome_open", "eye_right_welcome_open"), NEUTRAL_MOUTH
        )
        assert not native.supports(OPEN, "mouth_confident_halfopen")


class TestScaled:
    def test_size_and_view_rect(self, scaled) -> None:
        assert scaled.size == (640, 1280)
        x, y, w, h = scaled.view_rect
        assert (x, y) == (164, 0)
        assert w >= 310 and h >= 350

    def _frame(self, pg, scene, angle, topleft=(0, 0), size=(640, 1280)):
        frame = pg.Surface(size, depth=32)
        frame.fill((0, 0, 0))
        scene.draw(frame, topleft, angle, OPEN, NEUTRAL_MOUTH)
        return frame

    def test_close_to_downscaled_native(self, pg, native, scaled) -> None:
        """Skalierung pro Ebene weicht nur an wenigen Kanten merklich ab."""
        for angle in (0, 10):
            big = self._frame(pg, native, angle, size=native.size)
            expected = _rgb(pg, pg.transform.smoothscale(big, (640, 1280)))
            actual = _rgb(pg, self._frame(pg, scaled, angle))
            diffs = [abs(a - b) for a, b in zip(actual, expected, strict=True)]
            assert sum(diffs) / len(diffs) < 0.25
            assert sum(d > 20 for d in diffs) < 0.0005 * len(diffs)

    def test_rotation_only_changes_view(self, pg, scaled) -> None:
        still = self._frame(pg, scaled, 0)
        tilted = self._frame(pg, scaled, 10)
        x, y, w, h = scaled.view_rect
        for surface in (still, tilted):
            surface.fill((0, 0, 0), (x, y, w, h))
        assert _rgb(pg, still) == _rgb(pg, tilted)

    def test_offset_moves_whole_compound(self, pg, scaled) -> None:
        base = self._frame(pg, scaled, 7, size=(640, 1290))
        shifted = self._frame(pg, scaled, 7, topleft=(0, 2), size=(640, 1290))
        assert _rgb(pg, base.subsurface((0, 0, 640, 1280))) == _rgb(
            pg, shifted.subsurface((0, 2, 640, 1280))
        )
