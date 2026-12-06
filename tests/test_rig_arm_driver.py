"""Tests für rig_arm_driver – Haltungen gleiten, Gesten je Kette (#1740).

Ohne pygame. Verhalten wie ``ArmPlayer`` in der Laptop-Vorschau von Armprobe
links 01 (dort an 1.200 Zeitpunkten mit Abweichung 0 verglichen).
"""

from __future__ import annotations

import pytest

from elder_berry.avatar.rig_arm_driver import ArmDriver
from elder_berry.avatar.rig_arm_pose import REST, smoothstep
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigManifest

LEFT, RIGHT = "arm_left", "arm_right"
BEND = (3.0, 11.0, -3.0)


@pytest.fixture(scope="module")
def spec():
    arms = RigManifest.load(DEFAULT_RIG_DIR).arms
    assert arms is not None
    return arms


@pytest.fixture
def driver(spec) -> ArmDriver:
    return ArmDriver(spec)


class TestInitial:
    def test_all_chains_rest_and_steady(self, driver) -> None:
        assert driver.poses_at(0.0) == {RIGHT: REST, LEFT: REST}
        assert driver.steady(0.0)
        assert driver.posture == "rest"
        assert driver.running_gestures(0.0) == ()


class TestGestures:
    def test_independent_chains(self, driver, spec) -> None:
        assert driver.start_gesture("wave_left", 10.0)
        poses = driver.poses_at(11.0)
        assert poses[LEFT] == spec.gesture("wave_left").pose_at(1.0)
        assert poses[RIGHT] == REST
        assert driver.start_gesture("wave", 11.0)
        both = driver.poses_at(11.6)
        assert both[LEFT] != REST and both[RIGHT] != REST
        assert set(driver.running_gestures(11.6)) == {"wave", "wave_left"}
        assert not driver.steady(11.6)

    def test_second_gesture_on_same_chain_ignored(self, driver) -> None:
        assert driver.start_gesture("wave", 0.0)
        assert not driver.start_gesture("wave", 1.0)
        assert driver.start_gesture("wave", 3.45)  # abgelaufen

    def test_unknown_gesture(self, driver) -> None:
        assert not driver.start_gesture("bow", 0.0)
        assert driver.start_gestures(("bow", "wave"), 0.0) == ("wave",)

    def test_returns_to_rest(self, driver) -> None:
        driver.start_gestures(("wave", "wave_left"), 10.0)
        assert driver.poses_at(16.0) == {RIGHT: REST, LEFT: REST}
        assert driver.steady(16.0)
        assert driver.running_gestures(16.0) == ()

    def test_expired_gesture_cleared_without_frames(self, driver) -> None:
        """Ohne poses_at dazwischen (Bestand zeichnet) blockiert nichts."""
        driver.start_gesture("wave", 0.0)
        assert driver.start_gesture("wave", 100.0)


class TestPosture:
    def test_glides_smoothly(self, driver, spec) -> None:
        assert driver.set_posture("slight_bend", 17.0)
        assert driver.posture == "slight_bend"
        mid = driver.poses_at(17.2)[LEFT]
        weight = smoothstep(0.2 / spec.posture_seconds)
        assert mid.angles == pytest.approx(tuple(a * weight for a in BEND))
        assert mid.openness == 0.0
        assert not driver.steady(17.2)
        assert driver.poses_at(18.0)[LEFT].angles == BEND
        assert driver.poses_at(18.0)[RIGHT] == REST
        assert driver.steady(18.0)

    def test_glide_starts_from_current_angles(self, driver, spec) -> None:
        driver.set_posture("slight_bend", 0.0)
        half = driver.poses_at(0.2)[LEFT].angles
        driver.set_posture("rest", 0.2)
        assert driver.poses_at(0.2)[LEFT].angles == pytest.approx(half)
        assert driver.poses_at(0.2 + spec.posture_seconds)[LEFT] == REST

    def test_unknown_posture(self, driver) -> None:
        assert not driver.set_posture("hand_on_hip", 0.0)
        assert driver.posture == "rest"

    def test_gesture_from_posture_glides_back_first(self, driver, spec) -> None:
        """Leertaste aus der Armbeuge: beide starten nach dem Zurückgleiten."""
        driver.set_posture("slight_bend", 17.0)
        started = driver.start_gestures(("wave_left", "wave"), 19.0)
        assert set(started) == {"wave", "wave_left"}
        assert driver.posture == "rest"
        begin = 19.0 + spec.posture_seconds
        assert driver.poses_at(19.2)[LEFT].angles != BEND  # gleitet zurück
        assert driver.poses_at(19.2)[RIGHT] == REST  # wartet auf links
        assert driver.poses_at(begin) == {RIGHT: REST, LEFT: REST}
        after = driver.poses_at(begin + 1.0)
        assert after[LEFT] == spec.gesture("wave_left").pose_at(1.0)
        assert after[RIGHT] == spec.gesture("wave").pose_at(1.0)

    def test_posture_skips_chain_with_gesture(self, driver) -> None:
        driver.start_gesture("wave_left", 0.0)
        assert not driver.set_posture("slight_bend", 1.0)
        assert driver.posture == "rest"
        # Die Ruhepose betrifft auch die freie rechte Kette.
        assert driver.set_posture("rest", 1.0)
