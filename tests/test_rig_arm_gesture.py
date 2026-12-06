"""Tests für rig_arm_gesture – Zeitplan der Winkgeste (M4, elder-berry#1732).

Kennwerte aus Armprobe 03 (#1730): 0,9 s Heben, 1,65 s Pendeln, 0,9 s Senken;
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


def test_without_ramp_full_amplitude_at_edge(spec) -> None:
    from dataclasses import replace

    wave: WaveGesture = replace(spec.wave, ramp_seconds=0.0)
    deviation = abs(wave.pose_at(wave.lift_seconds + 1 / 30).angles[2] + 11)
    assert deviation == pytest.approx(3.72, abs=0.01)
