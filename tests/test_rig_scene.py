"""Tests für RigScene/RigManifest – Saleria-V2-Kopf-Rig (M3, elder-berry#1657).

Gegen die getrackten Probe-14-Assets und Sollbilder. Ohne pygame (CI ohne
``[avatar]``) werden die Bildtests übersprungen.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from elder_berry.avatar.rig_scene import (
    DEFAULT_RIG_DIR,
    RigAssetError,
    RigManifest,
    fit_size,
)

OPEN = ("eye_left_open", "eye_right_open")
CLOSED = ("eye_left_close", "eye_right_close")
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
        assert m.version == "saleria-v2-probe-14"
        assert m.canvas == (887, 1774)
        assert m.view_rect == (228, 0, 430, 486)
        assert m.head_rect == (294, 0, 296, 310)
        assert m.pivot == (444, 292)
        assert m.max_head_angle == 10.0
        assert m.nape_angle_factor == 0.5
        assert m.eye_pairs == (OPEN, CLOSED)
        assert m.mouth_keys[0] == NEUTRAL_MOUTH
        assert len(m.mouth_keys) == 5
        assert len(m.layers) == 19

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


def _reference_cases() -> list[dict]:
    return [
        case
        for case in _manifest_json()["reference_frames"]
        if (DEFAULT_RIG_DIR / case["path"]).exists()
    ]


class TestReferenceFrames:
    def test_six_tracked_reference_frames(self) -> None:
        assert len(_reference_cases()) == 6

    @pytest.mark.parametrize(
        "case", _reference_cases(), ids=lambda c: Path(c["path"]).stem
    )
    def test_view_matches_reference(self, pg, native, case) -> None:
        manifest = native.manifest
        eyes = manifest.eye_pairs[1 if case["eyes_closed"] else 0]
        mouth = manifest.mouth_keys[case["mouth_index"]]
        view = native.render_view(
            case["angle_deg"], eyes, mouth, tuple(case["hair_front_offset_xy"])
        )
        actual = _rgb(pg, _flat(pg, view, tuple(case["background_rgb"])))
        expected = _rgb(pg, pg.image.load(str(DEFAULT_RIG_DIR / case["path"])))
        assert len(actual) == len(expected)
        build = (pg.version.ver, pg.get_sdl_version())
        if build == REFERENCE_BUILD:
            assert actual == expected
        else:
            delta = max(abs(a - b) for a, b in zip(actual, expected, strict=True))
            assert delta <= FOREIGN_BUILD_TOLERANCE

    def test_full_draw_contains_reference_view(self, pg, native) -> None:
        frame = pg.Surface(native.size, depth=32)
        frame.fill((0, 0, 0))
        native.draw(frame, (0, 0), 10, OPEN, NEUTRAL_MOUTH)
        crop = frame.subsurface(native.view_rect)
        expected = pg.image.load(
            str(DEFAULT_RIG_DIR / "sollbilder/standard_plus10.png")
        )
        if (pg.version.ver, pg.get_sdl_version()) == REFERENCE_BUILD:
            assert _rgb(pg, crop) == _rgb(pg, expected)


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
        assert len(frames) == 10

    def test_unsupported_face_raises(self, native) -> None:
        with pytest.raises(KeyError):
            native.render_view(0, ("eye_left_open", "eye_right_close"), NEUTRAL_MOUTH)
        with pytest.raises(KeyError):
            native.render_view(0, OPEN, "mouth_grin")

    def test_supports(self, native) -> None:
        assert native.supports(OPEN, NEUTRAL_MOUTH)
        assert native.supports(CLOSED, "mouth_wide")
        assert not native.supports(
            ("eye_left_side_open", "eye_right_side_open"), NEUTRAL_MOUTH
        )
        assert not native.supports(OPEN, "mouth_friendly_open")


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
