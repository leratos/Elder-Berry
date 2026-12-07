"""Tests fuer HouseTimeline (Phase 111, E5): Zeitraffer und Tuerzeit wie im Paket."""

from __future__ import annotations

import pytest

from elder_berry.room_display.portrait.house_timeline import (
    MAX_RUSH_S,
    NOTICED_END_S,
    THRESHOLD_S,
    HouseTimeline,
)


def _door_after(answer_s: float) -> float:
    timeline = HouseTimeline()
    timeline.start(100.0)
    return timeline.ready(100.0 + answer_s) - 100.0


@pytest.mark.parametrize(
    ("answer_s", "door_s"),
    [
        # Referenz #1757: Tuer bei 5,43/7,74/13,06/45,05 s (Echtzeitlaeufe mit
        # Frame-Latenz); rechnerisch 4+1,38 / 7+0,69 / 13 / 45.
        (4.0, 5.38),
        (7.0, 7.69),
        (13.0, 13.0),
        (45.0, 45.0),
    ],
)
def test_door_times_match_package(answer_s, door_s):
    assert _door_after(answer_s) == pytest.approx(door_s, abs=0.01)


def test_early_answer_waits_for_end_of_noticed_and_rush_is_capped():
    door = _door_after(0.5)
    assert door == pytest.approx(NOTICED_END_S + MAX_RUSH_S)


def test_house_time_reaches_threshold_exactly_at_door():
    timeline = HouseTimeline()
    timeline.start(0.0)
    door = timeline.ready(5.0)
    assert timeline.house_time(5.0) == pytest.approx(5.0)
    assert timeline.house_time(door) == pytest.approx(THRESHOLD_S)
    samples = [timeline.house_time(5.0 + i * 0.05) for i in range(40)]
    assert samples == sorted(samples)


def test_house_time_runs_in_real_time_without_answer_and_late_answer():
    timeline = HouseTimeline()
    timeline.start(10.0)
    assert timeline.house_time(30.0) == pytest.approx(20.0)
    door = timeline.ready(40.0)
    assert door == pytest.approx(40.0)
    assert timeline.house_time(40.0) == pytest.approx(30.0)


def test_ready_is_idempotent_and_requires_start():
    timeline = HouseTimeline()
    with pytest.raises(RuntimeError):
        timeline.ready(1.0)
    timeline.start(0.0)
    first = timeline.ready(4.0)
    assert timeline.ready(6.0) == first
    timeline.reset()
    assert timeline.house_time(50.0) == 0.0
    assert timeline.door_at is None
