"""Bildtests für die beweglichen Arme in RigScene (M4, elder-berry#1732).

Die sechs Sollbilder aus Armprobe 03 (``arm_reference_frames``) müssen bei
nativer Größe pixelgleich sein (Referenz-Build wie in test_rig_scene). Ohne
pygame werden die Tests übersprungen.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from elder_berry.avatar.rig_arm_pose import REST, ArmPose
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigAssetError, RigManifest

pg = pytest.importorskip("pygame")

REFERENCE_BUILD = ("2.6.1", (2, 28, 4))
FOREIGN_BUILD_TOLERANCE = 4
OPEN = ("eye_left_open", "eye_right_open")
MOUTH = "mouth_neutral_close"


def _cases() -> list[dict]:
    raw = json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))
    return raw["arm_reference_frames"]


@pytest.fixture(scope="module")
def manifest() -> RigManifest:
    return RigManifest.load(DEFAULT_RIG_DIR)


@pytest.fixture(scope="module")
def native(manifest):
    from elder_berry.avatar.rig_scene import RigScene

    return RigScene(manifest, arm=True)


@pytest.fixture(scope="module")
def scaled(manifest):
    from elder_berry.avatar.rig_scene import RigScene

    return RigScene(manifest, (640, 1280), arm=True)


@pytest.fixture(scope="module")
def scaled_plain(manifest):
    from elder_berry.avatar.rig_scene import RigScene

    return RigScene(manifest, (640, 1280))


def _frame(
    scene,
    angle=0.0,
    arm=None,
    size=None,
    topleft=(0, 0),
    eyes=OPEN,
    mouth=MOUTH,
    brows=None,
):
    target = pg.Surface(size or scene.size, depth=32)
    target.fill((0, 0, 0))
    scene.draw(target, topleft, angle, eyes, mouth, brows=brows, arm=arm)
    return target


def _rgb(surface) -> bytes:
    return pg.image.tobytes(surface, "RGB")


def _assert_matches(actual: bytes, expected: bytes) -> None:
    assert len(actual) == len(expected)
    if (pg.version.ver, pg.get_sdl_version()) == REFERENCE_BUILD:
        assert actual == expected
    else:
        delta = max(abs(a - b) for a, b in zip(actual, expected, strict=True))
        assert delta <= FOREIGN_BUILD_TOLERANCE


class TestReferenceFrames:
    def test_six_arm_reference_frames(self) -> None:
        cases = _cases()
        assert len(cases) == 6
        assert all((DEFAULT_RIG_DIR / c["path"]).exists() for c in cases)

    @pytest.mark.parametrize("case", _cases(), ids=lambda c: Path(c["path"]).stem)
    def test_matches_probe(self, manifest, native, case) -> None:
        """dynamic_rect auf Schwarz: Ruhe/Winkspitze bei −10/0/+10° (Armprobe 03)."""
        pose = ArmPose(
            manifest.arms.poses[case["arm_pose"]], float(case["open_hand_weight"])
        )
        frame = _frame(
            native,
            case["head_angle_deg"],
            pose,
            eyes=tuple(case["eyes"]),
            mouth=case["mouth"],
            brows=manifest.brows.pose(case["brow_pose"]),
        )
        crop = frame.subsurface(manifest.arms.dynamic_rect)
        expected = pg.image.load(str(DEFAULT_RIG_DIR / case["path"]))
        _assert_matches(_rgb(crop), _rgb(expected))


class TestRestAndGesture:
    def test_baked_rest_equals_dynamic_rest(self, native) -> None:
        """Ruhe im Hintergrund gebacken == Ruhe über dynamic_rect komponiert."""
        baked = _frame(native, 6.0, REST)
        target = pg.Surface(native.size, depth=32)
        target.fill((0, 0, 0))
        dynamic = native.render_dynamic(6.0, OPEN, MOUTH, REST)
        target.blit(native._static_dyn, (0, 0), special_flags=pg.BLEND_PREMULTIPLIED)
        target.blit(
            dynamic, native.dynamic_rect[:2], special_flags=pg.BLEND_PREMULTIPLIED
        )
        assert _rgb(baked) == _rgb(target)

    def test_gesture_changes_only_dynamic_rect(self, manifest, scaled) -> None:
        wave = manifest.arms.wave
        rest = _frame(scaled, 0.0, REST)
        moving = _frame(scaled, 0.0, wave.pose_at(wave.lift_seconds + 0.3))
        assert _rgb(rest) != _rgb(moving)
        rect = pg.Rect(scaled.dynamic_rect)
        for surface in (rest, moving):
            surface.fill((0, 0, 0), rect)
        assert _rgb(rest) == _rgb(moving)

    def test_whole_gesture_stays_inside_dynamic_rect(self, manifest, scaled) -> None:
        """Über die ganze Geste: nichts außerhalb von dynamic_rect ändert sich."""
        wave = manifest.arms.wave
        rest = _frame(scaled, 0.0, REST)
        rect = pg.Rect(scaled.dynamic_rect)
        rest.fill((0, 0, 0), rect)
        for i in range(1, 24):
            frame = _frame(scaled, 0.0, wave.pose_at(wave.duration * i / 24))
            frame.fill((0, 0, 0), rect)
            assert _rgb(frame) == _rgb(rest), i

    def test_arm_ignored_without_arm_scene(self, scaled_plain) -> None:
        wave_pose = ArmPose(angles=(-16.0, -139.0, -11.0), openness=1.0)
        assert _rgb(_frame(scaled_plain, 3.0, wave_pose)) == _rgb(
            _frame(scaled_plain, 3.0)
        )
        assert not scaled_plain.has_arm
        assert scaled_plain.dynamic_rect == scaled_plain.view_rect

    def test_scaled_close_to_downscaled_native(self, manifest, native, scaled) -> None:
        wave = manifest.arms.wave
        pose = wave.pose_at(wave.lift_seconds + 0.5)
        big = _frame(native, 4.0, pose)
        expected = _rgb(pg.transform.smoothscale(big, (640, 1280)))
        actual = _rgb(_frame(scaled, 4.0, pose))
        diffs = [abs(a - b) for a, b in zip(actual, expected, strict=True)]
        assert sum(diffs) / len(diffs) < 0.3
        # Gedrehte Armkanten: Rotation im Ausgaberaster statt nativ+Skalierung.
        assert sum(d > 20 for d in diffs) < 0.003 * len(diffs)

    def test_offset_moves_compound_during_gesture(self, manifest, scaled) -> None:
        pose = manifest.arms.wave.pose_at(1.2)
        base = _frame(scaled, 5.0, pose, size=(640, 1290))
        shifted = _frame(scaled, 5.0, pose, size=(640, 1290), topleft=(0, 2))
        assert _rgb(base.subsurface((0, 0, 640, 1280))) == _rgb(
            shifted.subsurface((0, 2, 640, 1280))
        )


def test_arm_requires_arms_section(tmp_path) -> None:
    from elder_berry.avatar.rig_scene import RigScene

    raw = json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))
    del raw["arms"]
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    manifest = RigManifest.load(tmp_path)
    with pytest.raises(RigAssetError, match="arms"):
        RigScene(manifest, arm=True, verify=False)
