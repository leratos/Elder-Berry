"""Tests fuer PortraitStateMachine (Phase 111, E5, §4.4/§6). Fake-Uhr per ``now``."""

from __future__ import annotations

import random

import pytest

from elder_berry.avatar.attention import AttentionState
from elder_berry.room_display.portrait.house_timeline import FALLBACK_S
from elder_berry.room_display.portrait.portrait_state_machine import (
    FallbackReason,
    PortraitPhase,
    PortraitStateMachine,
    PortraitTimings,
)

AWAY = AttentionState.AWAY
PRESENT = AttentionState.PRESENT
FOCUSED = AttentionState.FOCUSED
UNKNOWN = AttentionState.UNKNOWN


def _machine(**overrides) -> PortraitStateMachine:
    values = {"idle_variant_s": 0.0, "min_cycle_s": 20.0, "reveal_min_s": 30.0}
    values.update(overrides)
    return PortraitStateMachine(PortraitTimings(**values), rng=random.Random(1))


def _run(machine, start, end, attention, step=0.1, busy=False):
    """Tickt von start bis end; Rueckgabe: Zeitpunkte, an denen ausgeloest wuerde."""
    triggers = []
    now = start
    while now <= end + 1e-9:
        if machine.tick(now, attention, worker_busy=busy):
            triggers.append(round(now, 2))
        now += step
    return triggers


def _full_cycle_to_idle(machine, t0=0.0):
    """Ausloesen, Portraet nach 5 s, Gast geht nach der Enthuellung."""
    assert machine.tick(t0, FOCUSED, worker_busy=False)
    assert machine.trigger(t0) is None
    cycle = machine.cycle
    assert machine.on_captured(t0 + 1, cycle)
    assert machine.on_painting(t0 + 5, cycle)
    _run(machine, t0 + 5, t0 + 40, AWAY)
    return cycle


class TestTrigger:
    def test_focused_triggers_capture(self):
        machine = _machine()
        assert machine.tick(0.0, FOCUSED, worker_busy=False)
        assert machine.trigger(0.0) is None
        assert machine.phase is PortraitPhase.CAPTURE
        assert machine.cycle == 1
        assert not machine.armed

    def test_present_and_unknown_never_trigger(self):
        machine = _machine()
        assert _run(machine, 0, 10, PRESENT) == []
        assert _run(machine, 10, 20, UNKNOWN) == []

    def test_trigger_outside_idle_raises(self):
        machine = _machine()
        machine.trigger(0.0)
        with pytest.raises(RuntimeError):
            machine.trigger(1.0)

    def test_no_retrigger_while_someone_stays(self):
        machine = _machine()
        _full_cycle_to_idle(machine)  # endet AWAY ab t=5 -> wird scharf
        machine2 = _machine()
        machine2.tick(0.0, FOCUSED, worker_busy=False)
        machine2.trigger(0.0)
        machine2.on_captured(1.0, 1)
        machine2.on_painting(5.0, 1)
        # Gast bleibt die ganze Zeit FOCUSED: Haltezeit bis max 90 s, danach
        # Leerlauf, aber KEINE neue Ausloesung.
        assert _run(machine2, 5.0, 200.0, FOCUSED) == []
        assert machine2.phase is PortraitPhase.IDLE
        assert not machine2.armed

    def test_rearm_needs_away_for_rearm_s_and_min_cycle(self):
        machine = _machine(rearm_away_s=3.0, min_cycle_s=60.0)
        _full_cycle_to_idle(machine)
        assert machine.phase is PortraitPhase.IDLE
        # min_cycle 60 s ab Ausloesung (t=0) noch nicht vorbei
        assert not machine.armed
        _run(machine, 40.1, 59.9, AWAY)
        assert not machine.armed
        _run(machine, 60.0, 60.2, AWAY)
        assert machine.armed

    def test_short_away_does_not_rearm(self):
        machine = _machine(rearm_away_s=3.0, min_cycle_s=0.0)
        _full_cycle_to_idle(machine)
        machine2 = _machine(rearm_away_s=3.0, min_cycle_s=0.0)
        machine2.tick(0.0, FOCUSED, worker_busy=False)
        machine2.trigger(0.0)
        machine2.on_failure(2.0, 1, FallbackReason.ERROR)
        _run(machine2, 2.0, 2.0 + FALLBACK_S + 0.2, PRESENT)
        assert machine2.phase is PortraitPhase.IDLE
        _run(machine2, 5.2, 7.0, AWAY)  # nur 1,8 s weg
        assert _run(machine2, 7.1, 8.0, FOCUSED) == []
        assert not machine2.armed

    def test_busy_worker_blocks_rearm(self):
        machine = _machine(rearm_away_s=1.0, min_cycle_s=0.0)
        machine.tick(0.0, FOCUSED, worker_busy=False)
        machine.trigger(0.0)
        _run(machine, 0.0, 95.0, AWAY, busy=True)  # Zeitlimit -> Rueckfall -> IDLE
        assert machine.phase is PortraitPhase.IDLE
        assert not machine.armed
        _run(machine, 95.1, 96.0, AWAY, busy=False)
        assert machine.armed


class TestCycle:
    def test_early_painting_reveals_at_door_time(self):
        machine = _machine()
        machine.trigger(0.0)
        machine.on_captured(1.0, 1)
        assert machine.on_painting(4.0, 1)
        assert machine.phase is PortraitPhase.GENERATING
        _run(machine, 4.0, 5.3, PRESENT)
        assert machine.phase is PortraitPhase.GENERATING
        _run(machine, 5.4, 5.5, PRESENT)
        assert machine.phase is PortraitPhase.REVEAL

    def test_painting_during_capture_is_accepted(self):
        machine = _machine()
        machine.trigger(0.0)
        assert machine.on_painting(20.0, 1)
        assert machine.phase is PortraitPhase.REVEAL

    def test_timeout_after_90_s_and_late_painting_dropped(self):
        machine = _machine()
        machine.trigger(0.0)
        machine.on_captured(1.0, 1)
        _run(machine, 0.0, 89.9, PRESENT)
        assert machine.phase is PortraitPhase.GENERATING
        machine.tick(90.0, PRESENT, worker_busy=True)
        assert machine.phase is PortraitPhase.FALLBACK
        assert machine.fallback_reason is FallbackReason.TIMEOUT
        assert not machine.on_painting(91.0, 1)
        assert machine.phase is PortraitPhase.FALLBACK

    def test_reveal_hold_min_extended_while_present_max_90(self):
        machine = _machine(reveal_min_s=30.0, reveal_max_s=90.0)
        machine.trigger(0.0)
        machine.on_painting(20.0, 1)
        start = machine.phase_at
        _run(machine, 20.0, start + 29.9, AWAY)
        assert machine.phase is PortraitPhase.REVEAL
        _run(machine, start + 30.0, start + 30.1, AWAY)
        assert machine.phase is PortraitPhase.COOLDOWN

        machine2 = _machine(reveal_min_s=30.0, reveal_max_s=90.0)
        machine2.trigger(0.0)
        machine2.on_painting(20.0, 1)
        start2 = machine2.phase_at
        _run(machine2, 20.0, start2 + 89.9, PRESENT)
        assert machine2.phase is PortraitPhase.REVEAL
        _run(machine2, start2 + 90.0, start2 + 90.1, PRESENT)
        assert machine2.phase is PortraitPhase.COOLDOWN

    def test_cooldown_and_fallback_return_to_idle(self):
        machine = _machine(cooldown_s=1.0)
        machine.trigger(0.0)
        machine.on_failure(3.0, 1, FallbackReason.NO_FACE)
        assert machine.phase is PortraitPhase.FALLBACK
        _run(machine, 3.0, 3.0 + FALLBACK_S - 0.1, PRESENT)
        assert machine.phase is PortraitPhase.FALLBACK
        _run(machine, 3.0 + FALLBACK_S, 3.0 + FALLBACK_S + 0.1, PRESENT)
        assert machine.phase is PortraitPhase.IDLE

    def test_events_of_old_cycle_are_ignored(self):
        machine = _machine(min_cycle_s=0.0, rearm_away_s=0.0)
        machine.trigger(0.0)
        machine.on_failure(1.0, 1, FallbackReason.ERROR)
        _run(machine, 1.0, 5.0, AWAY)
        machine.tick(5.1, FOCUSED, worker_busy=False)
        machine.trigger(5.1)
        assert machine.cycle == 2
        assert not machine.on_painting(6.0, 1)
        assert not machine.on_captured(6.0, 1)
        assert machine.phase is PortraitPhase.CAPTURE


class TestLimits:
    def test_credit_exhausted_locks_until_restart_without_api_call(self):
        machine = _machine(min_cycle_s=0.0, rearm_away_s=0.0)
        machine.trigger(0.0)
        machine.on_captured(1.0, 1)
        machine.on_failure(5.0, 1, FallbackReason.CREDIT_EXHAUSTED)
        assert machine.credit_locked
        _run(machine, 5.0, 10.0, AWAY)
        assert machine.trigger(10.0) is FallbackReason.CREDIT_LOCKED
        assert machine.phase is PortraitPhase.FALLBACK
        assert machine.api_calls_last_hour(10.0) == 1

    def test_credit_exhausted_after_timeout_still_locks(self):
        machine = _machine()
        machine.trigger(0.0)
        machine.on_captured(1.0, 1)
        _run(machine, 0.0, 90.5, PRESENT)
        assert machine.phase is PortraitPhase.FALLBACK
        assert not machine.on_failure(95.0, 1, FallbackReason.CREDIT_EXHAUSTED)
        assert machine.credit_locked

    def test_hourly_limit_blocks_and_recovers(self):
        machine = _machine(hourly_limit=2, min_cycle_s=0.0, rearm_away_s=0.0)
        t = 0.0
        for _ in range(2):
            machine.trigger(t)
            machine.on_captured(t + 1, machine.cycle)
            machine.on_failure(t + 2, machine.cycle, FallbackReason.ERROR)
            _run(machine, t + 2, t + 8, AWAY)
            t += 10
        assert machine.trigger(t) is FallbackReason.HOURLY_LIMIT
        _run(machine, t, t + 8, AWAY)
        assert machine.trigger(3601.5) is None  # erster Aufruf faellt aus dem Fenster

    def test_no_face_does_not_count_as_api_call(self):
        machine = _machine()
        machine.trigger(0.0)
        machine.on_failure(1.5, 1, FallbackReason.NO_FACE)
        assert machine.api_calls_last_hour(2.0) == 0

    def test_unavailable_goes_to_fallback_without_capture(self):
        machine = _machine()
        assert machine.trigger(0.0, unavailable=True) is FallbackReason.UNAVAILABLE
        assert machine.phase is PortraitPhase.FALLBACK
        assert machine.fallback_house_time == pytest.approx(0.5)


class TestIdleVariant:
    def test_variant_appears_in_interval_and_stays_armed(self):
        machine = PortraitStateMachine(
            PortraitTimings(
                idle_variant_min_s=45, idle_variant_max_s=120, idle_variant_s=4
            ),
            rng=random.Random(3),
        )
        seen = []
        now = 0.0
        while now < 300:
            machine.tick(now, AWAY, worker_busy=False)
            if machine.phase is PortraitPhase.IDLE_VARIANT and (
                not seen or now - seen[-1] > 5
            ):
                seen.append(now)
            now += 0.5
        assert seen and 45 <= seen[0] <= 120.5
        assert all(b - a >= 45 for a, b in zip(seen, seen[1:], strict=False))
        assert machine.armed

    def test_trigger_from_variant(self):
        machine = PortraitStateMachine(
            PortraitTimings(
                idle_variant_min_s=1, idle_variant_max_s=1, idle_variant_s=4
            )
        )
        machine.tick(0.0, AWAY, worker_busy=False)
        machine.tick(1.0, AWAY, worker_busy=False)
        assert machine.phase is PortraitPhase.IDLE_VARIANT
        assert machine.tick(2.0, FOCUSED, worker_busy=False)
        assert machine.trigger(2.0) is None
