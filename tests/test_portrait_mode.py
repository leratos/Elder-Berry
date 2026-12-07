"""Tests fuer PortraitMode (Phase 111, E5). pygame dummy, Rotation 90 (M3-B).

Echter PortraitWorker mit Fake-Pipeline und Fake-Generator; die Zeit wird
als ``now`` vorgegeben, nur der Worker-Thread laeuft echt.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
pygame = pytest.importorskip("pygame")

from elder_berry.avatar.attention import AttentionProvider, AttentionState  # noqa: E402
from elder_berry.llm.image_generator import (  # noqa: E402
    ImageGenerator,
    ImageResult,
    ImageStatus,
)
from elder_berry.room_display.oriented_display import OrientedDisplay  # noqa: E402
from elder_berry.room_display.portrait.photo_pipeline import PhotoResult  # noqa: E402
from elder_berry.room_display.portrait.portrait_mode import PortraitMode  # noqa: E402
from elder_berry.room_display.portrait.portrait_state_machine import (  # noqa: E402
    FallbackReason,
    PortraitPhase,
    PortraitStateMachine,
    PortraitTimings,
)
from elder_berry.room_display.portrait.portrait_worker import PortraitWorker  # noqa: E402
from elder_berry.room_display.portrait.scene_catalog import SceneCatalog  # noqa: E402


class Sensor(AttentionProvider):
    def __init__(self):
        self.state = AttentionState.AWAY

    def current(self):
        return self.state


class Pipeline:
    detector_name = "none"

    def __init__(self, has_face=True):
        self.has_face = has_face
        self.captures = 0

    def capture(self):
        self.captures += 1
        return PhotoResult(
            has_face=self.has_face,
            checked=True,
            chosen_index=0,
            jpeg=b"jpg" if self.has_face else None,
        )


class Generator(ImageGenerator):
    def __init__(self, status=ImageStatus.OK, gate: threading.Event | None = None):
        self.status = status
        self.gate = gate
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(10)
        if self.status is ImageStatus.OK:
            return ImageResult(
                ImageStatus.OK, 0.1, image_bytes=b"png", media_type="image/png"
            )
        return ImageResult(self.status, 0.1)


def _painting(_data, _mt):
    surface = pygame.Surface((1536, 864))
    surface.fill((20, 180, 40))
    return surface


@pytest.fixture
def display():
    pygame.display.init()
    screen = pygame.display.set_mode((720, 1280))
    yield OrientedDisplay(screen, 90)
    pygame.display.quit()


def _mode(display, sensor, pipeline=None, generator=None, **timings):
    values = {
        "idle_variant_s": 0.0,
        "reveal_min_s": 2.0,
        "reveal_max_s": 4.0,
        "min_cycle_s": 0.0,
    }
    values.update(timings)
    worker = PortraitWorker(
        pipeline if pipeline is not None else Pipeline(),
        SceneCatalog.load(),
        generator if generator is not None else Generator(),
        None,
        decode=_painting,
    )
    mode = PortraitMode(
        PortraitStateMachine(PortraitTimings(**values)),
        worker,
        sensor,
        timeout_s=values.get("timeout_s", 90.0),
        idle_variant_s=values["idle_variant_s"],
        watchdog_grace_s=1.0,
    )
    mode.on_enter(display)
    return mode


def _drive(mode, display, start, end, step=0.1, sensor=None, at=None, wait_worker=True):
    """Fuehrt update/render aus; ``at``: {Zeit: Sensorzustand}. Liefert Phasenfolge."""
    phases = []
    now = start
    while now <= end + 1e-9:
        if sensor is not None and at:
            for when, state in at.items():
                if abs(now - when) < step / 2:
                    sensor.state = state
        if mode.update(now):
            mode.render(display)
        phase = mode._machine.phase
        if not phases or phases[-1] is not phase:
            phases.append(phase)
        if wait_worker:
            deadline = time.monotonic() + 2
            while (
                mode._worker.busy
                and time.monotonic() < deadline
                and phase in (PortraitPhase.CAPTURE,)
            ):
                time.sleep(0.005)
        now = round(now + step, 6)
    return phases


def test_full_cycle_reveal_cooldown_idle(display):
    sensor = Sensor()
    mode = _mode(display, sensor)
    phases = _drive(
        mode,
        display,
        0.0,
        20.0,
        sensor=sensor,
        at={
            1.0: AttentionState.FOCUSED,
            2.0: AttentionState.PRESENT,
            9.0: AttentionState.AWAY,
        },
    )
    assert phases[:2] == [PortraitPhase.IDLE, PortraitPhase.CAPTURE]
    assert PortraitPhase.REVEAL in phases
    assert phases[-1] is PortraitPhase.IDLE
    assert phases.index(PortraitPhase.COOLDOWN) > phases.index(PortraitPhase.REVEAL)
    assert mode.reveals == 1 and mode.cycles == 1
    mode.on_exit()


def test_door_opens_not_before_end_of_noticed(display):
    sensor = Sensor()
    mode = _mode(display, sensor)
    sensor.state = AttentionState.FOCUSED
    _drive(mode, display, 0.0, 2.9, sensor=sensor)
    assert mode._machine.phase is PortraitPhase.GENERATING
    _drive(mode, display, 3.0, 4.6)
    assert mode._machine.phase is PortraitPhase.REVEAL
    mode.on_exit()


def test_no_face_goes_to_fallback_without_api_call(display):
    sensor = Sensor()
    generator = Generator()
    mode = _mode(
        display, sensor, pipeline=Pipeline(has_face=False), generator=generator
    )
    phases = _drive(
        mode, display, 0.0, 6.0, sensor=sensor, at={0.5: AttentionState.FOCUSED}
    )
    assert PortraitPhase.FALLBACK in phases and PortraitPhase.REVEAL not in phases
    assert generator.calls == 0
    assert mode.fallbacks == {FallbackReason.NO_FACE: 1}
    mode.on_exit()


def test_credit_exhausted_locks_next_trigger(display):
    sensor = Sensor()
    generator = Generator(ImageStatus.CREDIT_EXHAUSTED)
    pipeline = Pipeline()
    mode = _mode(
        display, sensor, pipeline=pipeline, generator=generator, rearm_away_s=0.5
    )
    _drive(
        mode,
        display,
        0.0,
        12.0,
        sensor=sensor,
        at={
            0.5: AttentionState.FOCUSED,
            4.0: AttentionState.AWAY,
            10.0: AttentionState.FOCUSED,
        },
    )
    assert generator.calls == 1 and pipeline.captures == 1
    assert mode.fallbacks.get(FallbackReason.CREDIT_LOCKED) == 1
    mode.on_exit()


def test_timeout_fallback_and_late_result_dropped(display):
    sensor = Sensor()
    gate = threading.Event()
    mode = _mode(display, sensor, generator=Generator(gate=gate), timeout_s=5.0)
    sensor.state = AttentionState.FOCUSED
    phases = _drive(mode, display, 0.0, 5.5, sensor=sensor)
    assert phases[-1] is PortraitPhase.FALLBACK
    gate.set()
    phases = _drive(mode, display, 5.6, 12.0)
    assert PortraitPhase.REVEAL not in phases
    assert mode.fallbacks == {FallbackReason.TIMEOUT: 1}
    mode.on_exit()


def test_watchdog_requests_exit_when_cycle_hangs(display):
    sensor = Sensor()
    gate = threading.Event()
    mode = _mode(display, sensor, generator=Generator(gate=gate), timeout_s=5.0)
    sensor.state = AttentionState.FOCUSED
    _drive(mode, display, 0.0, 0.2, sensor=sensor)
    assert not mode.wants_exit()
    # busy_for misst echte monotone Zeit -> Uhr des Workers vorstellen
    mode._worker._busy_since = time.monotonic() - 10.0
    mode.update(7.0)
    assert mode.wants_exit()
    gate.set()
    mode.on_exit()


def test_without_sensor_never_triggers(display):
    mode = _mode(display, None)
    phases = _drive(mode, display, 0.0, 5.0)
    assert phases == [PortraitPhase.IDLE]
    mode.on_exit()


def test_unavailable_camera_falls_back_without_worker(display):
    sensor = Sensor()
    worker = PortraitWorker(
        None, SceneCatalog.load(), Generator(), None, decode=_painting
    )
    mode = PortraitMode(
        PortraitStateMachine(PortraitTimings(idle_variant_s=0.0)),
        worker,
        sensor,
        timeout_s=90.0,
        idle_variant_s=0.0,
    )
    mode.on_enter(display)
    sensor.state = AttentionState.FOCUSED
    phases = _drive(mode, display, 0.0, 4.0, sensor=sensor)
    assert PortraitPhase.FALLBACK in phases
    assert mode.fallbacks == {FallbackReason.UNAVAILABLE: 1}
    assert not worker.busy
    mode.on_exit()


def test_idle_is_static_and_animation_reports(display):
    mode = _mode(display, Sensor())
    assert mode.update(0.0) is True  # erste Zeichnung
    mode.render(display)
    assert mode.update(0.1) is False  # Standbild: kein Neuzeichnen
    assert not mode.is_animating()
    mode.on_exit()
