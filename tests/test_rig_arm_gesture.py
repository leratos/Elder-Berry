"""Tests für rig_arm_gesture – Zeitplan der Winkgesten (M4, elder-berry#1732/#1740).

Kennwerte rechts aus Armprobe 03 (#1730), links aus Armprobe links 01 (#1740): 0,9 s Heben, 1,65 s Pendeln, 0,9 s Senken;
Spitze −16/−139/−11°; Rampe 0,18 s.
"""

from __future__ import annotations

import pytest

from elder_berry.avatar.rig_arm_gesture import WaveGesture
from elder_berry.avatar.rig_arm_pose import REST

from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigManifest


@pytest.fixture(scope="module")
def spec():
    arms = RigManifest.load(DEFAULT_RIG_DIR).arms
    assert arms is not None
    return arms


class TestWave:
    def test_rest_outside_gesture(self, spec) -> None:
        wave = spec.gesture("wave")
        for t in (-1.0, 0.0, wave.duration, wave.duration + 1):
            assert wave.pose_at(t) == REST
        assert REST.is_rest

    def test_deepest_projection_mid_lift(self, spec) -> None:
        pose = spec.gesture("wave").pose_at(spec.gesture("wave").lift_seconds / 2)
        assert pose.forearm_length == pytest.approx(0.43)
        assert pose.hand_length == pytest.approx(0.69)

    def test_peak_reached_after_lift(self, spec) -> None:
        wave = spec.gesture("wave")
        pose = wave.pose_at(wave.lift_seconds)
        assert pose.angles == pytest.approx((-16.0, -139.0, -11.0))
        assert pose.openness == 1.0
        assert (pose.forearm_length, pose.hand_length) == (1.0, 1.0)

    def test_three_wags_around_peak(self, spec) -> None:
        wave = spec.gesture("wave")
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
        wave = spec.gesture("wave")
        for t in (
            wave.lift_seconds + 1 / 30,
            wave.lift_seconds + wave.wave_seconds - 1 / 30,
        ):
            deviation = abs(wave.pose_at(t).angles[2] + 11)
            assert deviation == pytest.approx(0.34, abs=0.01)

    def test_lower_mirrors_lift(self, spec) -> None:
        wave = spec.gesture("wave")
        for t in (0.1, 0.3, 0.6, 0.85):
            up, down = wave.pose_at(t), wave.pose_at(wave.duration - t)
            assert up.angles == pytest.approx(down.angles)
            assert up.openness == pytest.approx(down.openness)
            assert up.forearm_length == pytest.approx(down.forearm_length)
            assert up.hand_length == pytest.approx(down.hand_length)

    def test_angles_within_limits(self, spec) -> None:
        wave = spec.gesture("wave")
        for i in range(601):
            pose = wave.pose_at(wave.duration * i / 600)
            assert spec.chains["arm_right"].clamp(pose.angles) == pose.angles


def test_without_ramp_full_amplitude_at_edge(spec) -> None:
    from dataclasses import replace

    wave: WaveGesture = replace(spec.gesture("wave"), ramp_seconds=0.0)
    deviation = abs(wave.pose_at(wave.lift_seconds + 1 / 30).angles[2] + 11)
    assert deviation == pytest.approx(3.72, abs=0.01)


class TestWaveLeft:
    """Linker Gruß (#1740): 0,8/1,05/0,8 s, zwei Winker, Spitze 15/137/12°."""

    def test_timing_and_peak(self, spec) -> None:
        wave = spec.gesture("wave_left")
        assert wave.chain == "arm_left"
        assert wave.duration == pytest.approx(2.65)
        assert wave.repeats == 2
        pose = wave.pose_at(wave.lift_seconds)
        assert pose.angles == pytest.approx((15.0, 137.0, 12.0))
        assert pose.openness == 1.0

    def test_two_wags_mirrored(self, spec) -> None:
        wave = spec.gesture("wave_left")
        for cycle in range(2):
            first = wave.pose_at(
                wave.lift_seconds + wave.wave_seconds * (cycle + 0.25) / 2
            )
            second = wave.pose_at(
                wave.lift_seconds + wave.wave_seconds * (cycle + 0.75) / 2
            )
            # Gespiegelt zum rechten Arm: Wobble mit −10° statt +10°.
            assert first.angles[2] < 12 < second.angles[2]

    def test_angles_within_limits(self, spec) -> None:
        wave = spec.gesture("wave_left")
        chain = spec.chains["arm_left"]
        for i in range(601):
            pose = wave.pose_at(wave.duration * i / 600)
            assert chain.clamp(pose.angles) == pose.angles


class TestHand:
    def test_hand_width(self, spec) -> None:
        wave = spec.gesture("wave")
        assert wave.hand_width(0.0) == wave.hand_width(1.0) == 1.0
        assert wave.hand_width(0.5) == pytest.approx(0.57)

    def test_hand_open_window_from_raw(self) -> None:
        raw = {
            "lift_seconds": 1,
            "wave_seconds": 1,
            "lower_seconds": 1,
            "repeats": 1,
            "wobble_deg": {"elbow": 0, "wrist": 0},
            "shoulder_phase_exponent": 1,
            "depth_envelope_exponent": 1,
            "min_projected_length": {"forearm": 1, "hand": 1},
            "hand_open_window": [0.2, 0.5],
        }
        wave = WaveGesture.from_raw(raw, "arm_x", (0.0, 10.0, 0.0))
        assert (wave.hand_open_start, wave.hand_open_span) == (0.2, 0.5)
        assert wave.hand_switch_openness == 0.5
        # Heben: s = smoothstep(t); Hand offen ab s = 0,7 (statt 0,43 + 0,27).
        assert wave.pose_at(0.2).openness == 0.0  # s ≈ 0,10 < 0,2
        assert wave.pose_at(0.85).openness == 1.0  # s ≈ 0,94 > 0,7
