"""Tests für rig_arm – Manifest, Winkzeitplan und Kinematik (M4, elder-berry#1732).

Ohne pygame. Die Kennwerte stammen aus Armprobe 03 (#1730): 0,9 s Heben,
1,65 s Pendeln, 0,9 s Senken; Spitze −16/−139/−11°; Rampe 0,18 s.
"""

from __future__ import annotations

import copy
import json
import math

import pytest

from elder_berry.avatar.rig_arm import ArmSpec
from elder_berry.avatar.rig_arm_pose import REST, ArmPose, rotate, smoothstep
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigAssetError, RigManifest


def _raw() -> dict:
    return json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def spec() -> ArmSpec:
    arms = RigManifest.load(DEFAULT_RIG_DIR).arms
    assert arms is not None
    return arms


class TestSpec:
    def test_contract_values(self, spec) -> None:
        chain = spec.chain
        assert spec.body_key == "body_arm_right_base"
        assert spec.dynamic_rect == (220, 0, 658, 986)
        assert (chain.upper, chain.forearm, chain.hand, chain.open_hand) == (
            "upper_arm_right",
            "forearm_right",
            "hand_right",
            "hand_open_right",
        )
        assert (chain.shoulder, chain.elbow, chain.wrist) == (
            (590.0, 371.0),
            (613.0, 585.0),
            (699.0, 840.0),
        )
        assert spec.poses["wave_peak"] == (-16.0, -139.0, -11.0)
        assert spec.wave.duration == pytest.approx(3.45)
        assert spec.layer_keys[0] == "body_arm_right_base"

    def test_all_arm_layers_in_manifest(self) -> None:
        manifest = RigManifest.load(DEFAULT_RIG_DIR)
        assert manifest.arms is not None
        assert set(manifest.arms.layer_keys) <= set(manifest.layers)

    def test_unsupported_draw_order_rejected(self) -> None:
        raw = _raw()
        arms = copy.deepcopy(raw["arms"])
        arms["draw_order"] = list(reversed(arms["draw_order"]))
        with pytest.raises(ValueError, match="draw_order"):
            ArmSpec.from_raw(arms, raw["dynamic_rect_xywh"])

    def test_arm_in_front_of_head_rejected(self) -> None:
        raw = _raw()
        arms = copy.deepcopy(raw["arms"])
        arms["layer_order"]["relative_to_head"] = "front"
        with pytest.raises(ValueError, match="vor dem Kopf"):
            ArmSpec.from_raw(arms, raw["dynamic_rect_xywh"])

    def test_missing_arm_layer_rejected(self, tmp_path) -> None:
        raw = _raw()
        raw["layers"] = [l for l in raw["layers"] if l["key"] != "forearm_right"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="Armebenen"):
            RigManifest.load(tmp_path)

    def test_dynamic_rect_must_contain_view(self, tmp_path) -> None:
        raw = _raw()
        raw["dynamic_rect_xywh"] = [300, 0, 400, 900]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="dynamic_rect"):
            RigManifest.load(tmp_path)

    def test_manifest_without_arms(self, tmp_path) -> None:
        raw = _raw()
        del raw["arms"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        assert RigManifest.load(tmp_path).arms is None


class TestWave:
    def test_rest_outside_gesture(self, spec) -> None:
        wave = spec.wave
        for t in (-1.0, 0.0, wave.duration, wave.duration + 1):
            assert wave.pose_at(t) == REST
        assert REST.is_rest

    def test_deepest_projection_mid_lift(self, spec) -> None:
        pose = spec.wave.pose_at(spec.wave.lift_seconds / 2)
        assert pose.forearm_length == pytest.approx(0.43)
        assert pose.hand_length == pytest.approx(0.69)

    def test_peak_reached_after_lift(self, spec) -> None:
        wave = spec.wave
        pose = wave.pose_at(wave.lift_seconds)
        assert pose.angles == pytest.approx((-16.0, -139.0, -11.0))
        assert pose.openness == 1.0
        assert (pose.forearm_length, pose.hand_length) == (1.0, 1.0)

    def test_three_wags_around_peak(self, spec) -> None:
        wave = spec.wave
        for cycle in range(3):
            left = wave.pose_at(
                wave.lift_seconds + wave.wave_seconds * (cycle + 0.25) / 3
            )
            right = wave.pose_at(
                wave.lift_seconds + wave.wave_seconds * (cycle + 0.75) / 3
            )
            assert left.angles[2] > -11 > right.angles[2]
        # Mittlerer Zyklus außerhalb der Rampen: volle Ausschläge.
        middle = wave.pose_at(wave.lift_seconds + wave.wave_seconds * 1.25 / 3)
        assert middle.angles[2] == pytest.approx(-1.0)  # ±10° am Handgelenk
        assert middle.angles[1] == pytest.approx(-137.0)  # ±2° am Ellbogen

    def test_amplitude_ramp_softens_edges(self, spec) -> None:
        """Erster/letzter 30-FPS-Schritt: 0,34° statt 3,72° (#1730)."""
        wave = spec.wave
        for t in (
            wave.lift_seconds + 1 / 30,
            wave.lift_seconds + wave.wave_seconds - 1 / 30,
        ):
            deviation = abs(wave.pose_at(t).angles[2] + 11)
            assert deviation == pytest.approx(0.34, abs=0.01)

    def test_lower_mirrors_lift(self, spec) -> None:
        wave = spec.wave
        for t in (0.1, 0.3, 0.6, 0.85):
            up, down = wave.pose_at(t), wave.pose_at(wave.duration - t)
            assert up.angles == pytest.approx(down.angles)
            assert up.openness == pytest.approx(down.openness)
            assert up.forearm_length == pytest.approx(down.forearm_length)
            assert up.hand_length == pytest.approx(down.hand_length)

    def test_angles_within_limits(self, spec) -> None:
        wave = spec.wave
        for i in range(601):
            pose = wave.pose_at(wave.duration * i / 600)
            assert spec.chain.clamp(pose.angles) == pose.angles


class TestKinematics:
    def test_rest_keeps_pivots(self, spec) -> None:
        chain = spec.chain
        joints, absolute = chain.solve(REST)
        assert joints == (chain.shoulder, chain.elbow, chain.wrist)
        assert absolute == (0.0, 0.0, 0.0)

    def test_shoulder_carries_elbow_and_wrist(self, spec) -> None:
        chain = spec.chain
        (_, elbow, wrist), absolute = chain.solve(ArmPose(angles=(-10.0, 0.0, 0.0)))
        ex, ey = rotate((chain.elbow[0] - 590, chain.elbow[1] - 371), -10)
        assert elbow == pytest.approx((590 + ex, 371 + ey))
        upper = math.dist(chain.shoulder, chain.elbow)
        assert math.dist(chain.shoulder, elbow) == pytest.approx(upper)
        assert math.dist(elbow, wrist) == pytest.approx(
            math.dist(chain.elbow, chain.wrist)
        )
        assert absolute == (-10.0, -10.0, -10.0)

    def test_projection_shortens_forearm(self, spec) -> None:
        chain = spec.chain
        (_, elbow, wrist), _ = chain.solve(ArmPose(forearm_length=0.5))
        full = math.dist(chain.elbow, chain.wrist)
        assert math.dist(elbow, wrist) == pytest.approx(full / 2)

    def test_angles_clamped_to_limits(self, spec) -> None:
        _, absolute = spec.chain.solve(ArmPose(angles=(-90.0, 30.0, 40.0)))
        assert absolute == (-20.0, -20.0, -15.0)  # Grenzen −20/0/5

    def test_hand_width(self, spec) -> None:
        assert spec.hand_width(0.0) == spec.hand_width(1.0) == 1.0
        assert spec.hand_width(0.5) == pytest.approx(0.57)


def test_smoothstep_clamps() -> None:
    assert smoothstep(-1) == 0.0
    assert smoothstep(2) == 1.0
    assert smoothstep(0.5) == 0.5
