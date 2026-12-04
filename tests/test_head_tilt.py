"""Tests für HeadTiltDriver – Kopfwinkel-Quelle des Rig-Tests (elder-berry#1657)."""

from __future__ import annotations

import pytest

from elder_berry.avatar.head_tilt import HeadTiltDriver


def test_auto_starts_at_zero_and_sweeps() -> None:
    d = HeadTiltDriver(period_s=4.0)
    assert d.angle_at(100.0) == 0.0
    assert d.angle_at(101.0) == 10.0  # Viertelperiode
    assert d.angle_at(102.0) == 0.0
    assert d.angle_at(103.0) == -10.0


def test_auto_rounds_to_tenth_degree() -> None:
    d = HeadTiltDriver(period_s=6.0)
    d.angle_at(0.0)
    value = d.angle_at(0.37)
    assert value == round(value, 1)
    assert -10.0 <= value <= 10.0


def test_manual_start_without_auto() -> None:
    d = HeadTiltDriver(auto=False)
    assert d.angle_at(5.0) == 0.0


def test_nudge_steps_and_clamps() -> None:
    d = HeadTiltDriver()
    d.nudge(1)
    assert not d.auto
    assert d.angle_at(0.0) == 5.0
    d.nudge(1)
    d.nudge(1)
    assert d.angle_at(0.0) == 10.0
    for _ in range(5):
        d.nudge(-1)
    assert d.angle_at(0.0) == -10.0


def test_reset_returns_to_zero_and_stops_auto() -> None:
    d = HeadTiltDriver()
    d.nudge(-1)
    d.toggle_auto()
    d.reset()
    assert not d.auto
    assert d.angle_at(42.0) == 0.0


def test_toggle_auto_restarts_at_zero() -> None:
    d = HeadTiltDriver(period_s=4.0, auto=False)
    d.toggle_auto()
    assert d.auto
    assert d.angle_at(50.0) == 0.0
    assert d.angle_at(51.0) == 10.0
    d.toggle_auto()
    assert d.angle_at(51.5) == 0.0  # manueller Wert bleibt 0


@pytest.mark.parametrize("kwargs", [{"max_angle": 0}, {"period_s": 0}])
def test_invalid_parameters(kwargs) -> None:
    with pytest.raises(ValueError):
        HeadTiltDriver(**kwargs)
