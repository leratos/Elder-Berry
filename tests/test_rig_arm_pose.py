"""Tests für rig_arm_pose – Armpose und Rechenhelfer (M4, elder-berry#1732)."""

from __future__ import annotations

import pytest

from elder_berry.avatar.rig_arm_pose import REST, ArmPose, rotate, smoothstep


def test_smoothstep_clamps() -> None:
    assert smoothstep(-1) == 0.0
    assert smoothstep(2) == 1.0
    assert smoothstep(0.5) == 0.5


def test_rotate_clockwise_on_screen() -> None:
    x, y = rotate((1.0, 0.0), 90)
    assert (x, y) == pytest.approx((0.0, 1.0))  # Y nach unten = im Uhrzeigersinn


def test_rest_detection() -> None:
    assert REST.is_rest and ArmPose().is_rest
    assert not ArmPose(openness=0.1).is_rest
    assert not ArmPose(forearm_length=0.9).is_rest
