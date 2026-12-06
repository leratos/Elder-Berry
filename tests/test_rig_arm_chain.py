"""Tests für rig_arm_chain – Armkette und Vorwärtskinematik (M4, elder-berry#1732)."""

from __future__ import annotations

import math

import pytest

from elder_berry.avatar.rig_arm_chain import ArmChain
from elder_berry.avatar.rig_arm_pose import REST, ArmPose, rotate

from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigManifest


@pytest.fixture(scope="module")
def spec():
    arms = RigManifest.load(DEFAULT_RIG_DIR).arms
    assert arms is not None
    return arms


class TestKinematics:
    def test_rest_keeps_pivots(self, spec) -> None:
        chain = spec.chains["arm_right"]
        joints, absolute = chain.solve(REST)
        assert joints == (chain.shoulder, chain.elbow, chain.wrist)
        assert absolute == (0.0, 0.0, 0.0)

    def test_shoulder_carries_elbow_and_wrist(self, spec) -> None:
        chain = spec.chains["arm_right"]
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
        chain = spec.chains["arm_right"]
        (_, elbow, wrist), _ = chain.solve(ArmPose(forearm_length=0.5))
        full = math.dist(chain.elbow, chain.wrist)
        assert math.dist(elbow, wrist) == pytest.approx(full / 2)

    def test_angles_clamped_to_limits(self, spec) -> None:
        _, absolute = spec.chains["arm_right"].solve(
            ArmPose(angles=(-90.0, 30.0, 40.0))
        )
        assert absolute == (-20.0, -20.0, -15.0)  # Grenzen −20/0/5


class TestFromRaw:
    RAW = {
        "layers": ["u", "f", "h"],
        "pivots": {"shoulder": [0, 0], "elbow": [0, 10], "wrist": [0, 20]},
        "limits": {"shoulder": [-20, 0], "elbow": [-90, 0], "wrist": [-5, 5]},
    }

    def test_without_open_hand(self) -> None:
        chain = ArmChain.from_raw("arm_x", self.RAW)
        assert chain.open_hand is None
        assert chain.layer_keys == ("u", "f", "h")
        assert chain.forearm_axis == 0.0  # senkrecht nach unten

    def test_swapped_limit_rejected(self) -> None:
        raw = {**self.RAW, "limits": {**self.RAW["limits"], "elbow": [0, -90]}}
        with pytest.raises(ValueError, match="vertauscht"):
            ArmChain.from_raw("arm_x", raw)
