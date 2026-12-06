"""Bildtests für die beweglichen Arme in RigScene (M4, elder-berry#1732/#1740).

Die zwölf Sollbilder aus Armprobe links 01 (``arm_reference_frames``: Ruhe,
linke Armbeuge, linker Gruß, beide Arme, je bei −10/0/+10°) müssen bei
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
LEFT, RIGHT = "arm_left", "arm_right"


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


@pytest.fixture
def fresh(manifest):
    """Eigene Szene für Tests, die etwas backen."""
    from elder_berry.avatar.rig_scene import RigScene

    return RigScene(manifest, (640, 1280), arm=True, verify=False)


def _frame(
    scene,
    angle=0.0,
    arms=None,
    size=None,
    topleft=(0, 0),
    eyes=OPEN,
    mouth=MOUTH,
    brows=None,
):
    target = pg.Surface(size or scene.size, depth=32)
    target.fill((0, 0, 0))
    scene.draw(target, topleft, angle, eyes, mouth, brows=brows, arms=arms)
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


def _both(manifest, elapsed: float) -> dict[str, ArmPose]:
    arms = manifest.arms
    return {
        RIGHT: arms.gesture("wave").pose_at(elapsed),
        LEFT: arms.gesture("wave_left").pose_at(elapsed),
    }


class TestReferenceFrames:
    def test_twelve_arm_reference_frames(self) -> None:
        cases = _cases()
        assert len(cases) == 12
        assert all((DEFAULT_RIG_DIR / c["path"]).exists() for c in cases)

    @pytest.mark.parametrize("case", _cases(), ids=lambda c: Path(c["path"]).stem)
    def test_matches_probe(self, manifest, native, case) -> None:
        """dynamic_rect auf Schwarz (Armprobe links 01)."""
        arms = {
            side: ArmPose(
                manifest.arms.poses[name][side], float(side in case["open_sets"])
            )
            for side, name in case["arm_poses"].items()
        }
        frame = _frame(
            native,
            case["head_angle_deg"],
            arms,
            eyes=tuple(case["eyes"]),
            mouth=case["mouth"],
            brows=manifest.brows.pose(case["brow_pose"]),
        )
        crop = frame.subsurface(manifest.arms.dynamic_rect)
        expected = pg.image.load(str(DEFAULT_RIG_DIR / case["path"]))
        _assert_matches(_rgb(crop), _rgb(expected))


class TestRegions:
    def test_region_contains_view_and_moving_chains(self, scaled) -> None:
        view = pg.Rect(scaled.view_rect)
        left = pg.Rect(scaled.region_for([LEFT]))
        right = pg.Rect(scaled.region_for([RIGHT]))
        both = pg.Rect(scaled.region_for([LEFT, RIGHT]))
        assert left.contains(view) and right.contains(view)
        assert both.contains(left) and both.contains(right)
        assert left.right < right.right and right.left > left.left
        assert pg.Rect(scaled.dynamic_rect).contains(both)
        assert scaled.region_for([]) == scaled.view_rect
        assert scaled.region_for([RIGHT]) is scaled.region_for([RIGHT])

    def test_single_chain_changes_only_its_region(self, manifest, scaled) -> None:
        wave = manifest.arms.gesture("wave_left")
        rest = _frame(scaled, 0.0, {LEFT: REST, RIGHT: REST})
        moving = _frame(scaled, 0.0, {LEFT: wave.pose_at(wave.lift_seconds + 0.3)})
        assert _rgb(rest) != _rgb(moving)
        rect = pg.Rect(scaled.region_for([LEFT]))
        for surface in (rest, moving):
            surface.fill((0, 0, 0), rect)
        assert _rgb(rest) == _rgb(moving)

    @pytest.mark.parametrize("step", range(1, 12))
    def test_region_path_equals_full_composition(self, manifest, fresh, step):
        """Ausschnitt neu komponiert == alles in den Hintergrund gebacken.

        Prüft über die ganze Doppelgeste, dass die Kettenbereiche nichts
        abschneiden (gebacken wird auf der vollen Leinwand).
        """
        arms = _both(manifest, 3.45 * step / 12)
        assert any(pose != REST for pose in arms.values())
        region = _frame(fresh, 4.0, arms)
        fresh.bake_arms(arms)
        assert fresh.baked_arms == arms
        baked = _frame(fresh, 4.0, arms)
        assert _rgb(region) == _rgb(baked)

    def test_bake_rest_restores_background(self, fresh) -> None:
        before = _rgb(_frame(fresh, 2.0))
        fresh.bake_arms({LEFT: ArmPose(angles=(3.0, 11.0, -3.0))})
        assert _rgb(_frame(fresh, 2.0)) != before
        fresh.bake_arms({LEFT: REST})
        assert _rgb(_frame(fresh, 2.0)) == before

    def test_held_posture_draws_baked_pose(self, fresh) -> None:
        """Gebackene Haltung: gleiche Pose zählt nicht als Bewegung."""
        bend = {LEFT: ArmPose(angles=(3.0, 11.0, -3.0))}
        moving = _frame(fresh, 0.0, bend)
        fresh.bake_arms(bend)
        assert _rgb(_frame(fresh, 0.0, bend)) == _rgb(moving)
        # Ohne Armangabe bleibt die gebackene Haltung stehen.
        assert _rgb(_frame(fresh, 0.0)) == _rgb(moving)


class TestScaled:
    def test_arm_ignored_without_arm_scene(self, scaled_plain) -> None:
        wave_pose = ArmPose(angles=(-16.0, -139.0, -11.0), openness=1.0)
        assert _rgb(_frame(scaled_plain, 3.0, {RIGHT: wave_pose})) == _rgb(
            _frame(scaled_plain, 3.0)
        )
        assert not scaled_plain.has_arm
        assert scaled_plain.dynamic_rect == scaled_plain.view_rect
        assert scaled_plain.baked_arms == {}
        scaled_plain.bake_arms({RIGHT: wave_pose})  # wirkungslos

    def test_scaled_close_to_downscaled_native(self, manifest, native, scaled) -> None:
        arms = _both(manifest, 1.4)
        big = _frame(native, 4.0, arms)
        expected = _rgb(pg.transform.smoothscale(big, (640, 1280)))
        actual = _rgb(_frame(scaled, 4.0, arms))
        diffs = [abs(a - b) for a, b in zip(actual, expected, strict=True)]
        # Je bewegtem Arm etwa +0,13 (ein Arm ~0,21, Ruhe ~0,08).
        assert sum(diffs) / len(diffs) < 0.45
        # Gedrehte Armkanten: Rotation im Ausgaberaster statt nativ+Skalierung.
        assert sum(d > 20 for d in diffs) < 0.005 * len(diffs)

    def test_offset_moves_compound_during_gesture(self, manifest, scaled) -> None:
        arms = _both(manifest, 1.2)
        base = _frame(scaled, 5.0, arms, size=(640, 1290))
        shifted = _frame(scaled, 5.0, arms, size=(640, 1290), topleft=(0, 2))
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
