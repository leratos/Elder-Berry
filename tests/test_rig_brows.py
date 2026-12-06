"""Tests für rig_brows – bewegliche Brauen des V2-Rigs (elder-berry#1696)."""

from __future__ import annotations

import math

import pytest

from elder_berry.avatar.rig_brows import (
    RAISE_SECONDS,
    BrowPose,
    BrowSpec,
    lerp_set,
    mirrored,
    raise_strength,
)

RAW = {
    "keys": ["brow_left", "brow_right"],
    "pivots": {"brow_left": [383, 164], "brow_right": [495, 164]},
    "poses": {
        "neutral": {
            "brow_left": {"dx": 0, "dy": 0, "angle": 0, "max_dy": 4},
            "brow_right": {"dx": 0, "dy": 0, "angle": 0, "max_dy": 3},
        },
        "angry": {
            "brow_left": {"dx": 2, "dy": 8, "angle": 6, "max_dy": 11},
            "brow_right": {"dx": -2, "dy": 8, "angle": -6, "max_dy": 10},
        },
    },
}


class TestBrowPose:
    def test_from_raw(self) -> None:
        assert BrowPose.from_raw({"dx": 2, "dy": -3, "angle": 4, "max_dy": 5}) == (
            BrowPose(2.0, -3.0, 4.0, 5.0)
        )
        assert BrowPose.from_raw({}).max_dy == math.inf

    def test_offset_rounds_and_caps_downward_only(self) -> None:
        assert BrowPose(1.4, 2.6, 0, 10).offset() == (1, 3)
        assert BrowPose(0, 12, 0, 8).offset() == (0, 8)
        assert BrowPose(0, -12, 0, 8).offset() == (0, -12)  # nach oben frei
        assert BrowPose(0, 99).offset() == (0, 99)  # ohne Grenze

    def test_lerp_endpoints_are_exact(self) -> None:
        a, b = BrowPose(0, 0, 0, 4), BrowPose(2, 8, 6, 11)
        assert a.lerp(b, 0.0) is a
        assert a.lerp(b, 1.0) is b
        assert a.lerp(b, -1.0) is a
        assert a.lerp(b, 2.0) is b

    def test_lerp_midpoint_includes_max_dy(self) -> None:
        assert BrowPose(0, 0, 0, 4).lerp(BrowPose(2, 8, 6, 12), 0.5) == BrowPose(
            1, 4, 3, 8
        )

    def test_lerp_with_infinite_limit_uses_minimum(self) -> None:
        mid = BrowPose(0, 0, 0).lerp(BrowPose(0, 4, 0, 6), 0.5)
        assert mid.max_dy == 6

    def test_mirrored(self) -> None:
        assert mirrored(BrowPose(1, -8, 6, 6)) == BrowPose(-1, -8, -6, 6)


class TestBrowSpec:
    def test_from_raw_and_pose_lookup(self) -> None:
        spec = BrowSpec.from_raw(RAW)
        assert spec.keys == ("brow_left", "brow_right")
        assert spec.pivots["brow_right"] == (495, 164)
        assert spec.pose("angry")["brow_left"] == BrowPose(2, 8, 6, 11)

    @pytest.mark.parametrize("name", [None, "unbekannt"])
    def test_unknown_pose_is_neutral(self, name) -> None:
        spec = BrowSpec.from_raw(RAW)
        assert spec.pose(name) == spec.pose("neutral")

    def test_neutral_required(self) -> None:
        raw = {**RAW, "poses": {"angry": RAW["poses"]["angry"]}}
        with pytest.raises(ValueError, match="neutral"):
            BrowSpec.from_raw(raw)

    def test_pose_missing_a_brow_raises(self) -> None:
        raw = {
            **RAW,
            "poses": {
                **RAW["poses"],
                "half": {"brow_left": {"dx": 0, "dy": 0, "angle": 0}},
            },
        }
        with pytest.raises(KeyError):
            BrowSpec.from_raw(raw)

    def test_lerp_set(self) -> None:
        spec = BrowSpec.from_raw(RAW)
        mid = lerp_set(spec.pose("neutral"), spec.pose("angry"), 0.5)
        assert mid["brow_right"] == BrowPose(-1, 4, -3, 6.5)


class TestRaiseStrength:
    def test_envelope(self) -> None:
        assert raise_strength(None, 5.0) == 0.0
        assert raise_strength(10.0, 10.0) == 0.0
        assert raise_strength(10.0, 10.0 + RAISE_SECONDS / 2) == pytest.approx(1.0)
        assert raise_strength(10.0, 10.0 + RAISE_SECONDS / 4) == pytest.approx(0.5)
        assert raise_strength(10.0, 10.0 + RAISE_SECONDS) == 0.0
        assert raise_strength(10.0, 9.0) == 0.0
