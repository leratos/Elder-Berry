"""Tests fuer PortraitWorker (Phase 111, E5): Ablauf, Loeschregel §4.7, kein Datei-I/O."""

from __future__ import annotations

import builtins
import gc
import os
import threading
import time
import weakref

import pytest

from elder_berry.llm.image_generator import ImageGenerator, ImageResult, ImageStatus
from elder_berry.room_display.portrait.painting_store import PaintingStore
from elder_berry.room_display.portrait.photo_pipeline import PhotoResult
from elder_berry.room_display.portrait.portrait_state_machine import FallbackReason
from elder_berry.room_display.portrait.portrait_worker import (
    PortraitWorker,
    WorkerEventKind,
)
from elder_berry.room_display.portrait.scene_catalog import SceneCatalog

JPEG = b"\xff\xd8GAESTEFOTO"
PNG = b"\x89PNGPORTRAET"


class FakePipeline:
    detector_name = "haar"

    def __init__(self, has_face=True, error=None):
        self.has_face = has_face
        self.error = error
        self.results: list[PhotoResult] = []

    def capture(self):
        if self.error:
            raise self.error
        result = PhotoResult(
            has_face=self.has_face,
            checked=True,
            chosen_index=0 if self.has_face else None,
            jpeg=JPEG if self.has_face else None,
        )
        self.results.append(result)
        return result


class FakeGenerator(ImageGenerator):
    def __init__(
        self, status=ImageStatus.OK, wait: threading.Event | None = None, raises=None
    ):
        self.status = status
        self.wait = wait
        self.raises = raises
        self.requests: list[weakref.ref] = []
        self.prompts: list[str] = []

    def generate(self, request):
        self.requests.append(weakref.ref(request))
        self.prompts.append(request.prompt)
        assert request.input_images == (JPEG,)
        if self.wait is not None:
            self.wait.wait(5)
        if self.raises:
            raise self.raises
        if self.status is ImageStatus.OK:
            return ImageResult(
                ImageStatus.OK, 1.0, image_bytes=PNG, media_type="image/png"
            )
        return ImageResult(self.status, 1.0)


def _worker(pipeline, generator, store=None, decode=None):
    return PortraitWorker(
        pipeline,
        SceneCatalog.load(),
        generator,
        store,
        decode=decode or (lambda data, _mt: ("decoded", len(data))),
    )


def _events(worker, timeout=5.0):
    deadline = time.monotonic() + timeout
    while worker.busy and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not worker.busy
    return worker.poll()


def test_happy_path_captured_then_painting_and_saved(tmp_path):
    store = PaintingStore(tmp_path, free_bytes=lambda _p: 10**12)
    pipeline, generator = FakePipeline(), FakeGenerator()
    worker = _worker(pipeline, generator, store)
    worker.start(1, flash_at=time.monotonic())
    events = _events(worker)
    assert [e.kind for e in events] == [
        WorkerEventKind.CAPTURED,
        WorkerEventKind.PAINTING,
    ]
    assert events[1].painting == ("decoded", len(PNG))
    assert events[1].scene_id
    assert "no blood" in generator.prompts[0]  # fester Kern angehaengt
    saved = list(tmp_path.iterdir())
    assert len(saved) == 1 and saved[0].read_bytes() == PNG


def test_no_face_means_no_api_call():
    pipeline, generator = FakePipeline(has_face=False), FakeGenerator()
    worker = _worker(pipeline, generator)
    worker.start(1, flash_at=time.monotonic())
    events = _events(worker)
    assert [(e.kind, e.reason) for e in events] == [
        (WorkerEventKind.FAILURE, FallbackReason.NO_FACE)
    ]
    assert generator.prompts == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (ImageStatus.REFUSED, FallbackReason.REFUSED),
        (ImageStatus.ERROR, FallbackReason.ERROR),
        (ImageStatus.TIMEOUT, FallbackReason.TIMEOUT),
        (ImageStatus.CREDIT_EXHAUSTED, FallbackReason.CREDIT_EXHAUSTED),
    ],
)
def test_generator_failures_are_mapped(status, reason, tmp_path):
    store = PaintingStore(tmp_path, free_bytes=lambda _p: 10**12)
    worker = _worker(FakePipeline(), FakeGenerator(status), store)
    worker.start(1, flash_at=time.monotonic())
    events = _events(worker)
    assert events[-1].kind is WorkerEventKind.FAILURE and events[-1].reason is reason
    assert list(tmp_path.iterdir()) == []


def test_camera_error_and_unexpected_exception():
    worker = _worker(FakePipeline(error=RuntimeError("kamera")), FakeGenerator())
    worker.start(1, flash_at=time.monotonic())
    assert _events(worker)[-1].reason is FallbackReason.CAMERA_ERROR

    worker2 = _worker(FakePipeline(), FakeGenerator(raises=KeyError("x")))
    worker2.start(1, flash_at=time.monotonic())
    assert _events(worker2)[-1].reason is FallbackReason.ERROR


def test_decode_error_is_error():
    def bad(_data, _mt):
        raise ValueError("kaputt")

    worker = _worker(FakePipeline(), FakeGenerator(), decode=bad)
    worker.start(1, flash_at=time.monotonic())
    assert _events(worker)[-1].reason is FallbackReason.ERROR


def test_cancelled_cycle_is_discarded_and_not_saved(tmp_path):
    store = PaintingStore(tmp_path, free_bytes=lambda _p: 10**12)
    gate = threading.Event()
    worker = _worker(FakePipeline(), FakeGenerator(wait=gate), store)
    worker.start(7, flash_at=time.monotonic())
    time.sleep(0.05)
    assert worker.busy
    worker.cancel(7)
    gate.set()
    events = _events(worker)
    assert all(e.kind is not WorkerEventKind.PAINTING for e in events)
    assert list(tmp_path.iterdir()) == []


def test_only_one_cycle_at_a_time():
    gate = threading.Event()
    worker = _worker(FakePipeline(), FakeGenerator(wait=gate))
    worker.start(1, flash_at=time.monotonic())
    with pytest.raises(RuntimeError):
        worker.start(2, flash_at=time.monotonic())
    assert worker.busy_for(time.monotonic() + 10) >= 10
    gate.set()
    _events(worker)
    assert worker.busy_for(time.monotonic()) == 0.0


def test_unavailable_without_camera_or_generator():
    worker = _worker(None, FakeGenerator())
    assert not worker.available
    worker.start(1, flash_at=time.monotonic())
    assert _events(worker)[-1].reason is FallbackReason.UNAVAILABLE


def test_photo_and_request_released_and_no_file_written(monkeypatch):
    """§4.7/§6: Kein Datei-I/O im Zyklus, Foto und Anfrage nach dem Ausgang frei."""
    writes = []
    real_open, real_os_open = builtins.open, os.open

    def spy_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    def spy_os_open(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            writes.append(str(path))
        return real_os_open(path, flags, *args, **kwargs)

    pipeline, generator = FakePipeline(), FakeGenerator()
    worker = _worker(pipeline, generator, store=None)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(os, "open", spy_os_open)
    worker.start(1, flash_at=time.monotonic())
    events = _events(worker)
    monkeypatch.undo()
    assert events[-1].kind is WorkerEventKind.PAINTING
    assert writes == []
    assert all(result.jpeg is None for result in pipeline.results)
    del events
    gc.collect()
    assert all(ref() is None for ref in generator.requests)


def test_stop_drops_pending_events():
    worker = _worker(FakePipeline(), FakeGenerator())
    worker.start(1, flash_at=time.monotonic())
    deadline = time.monotonic() + 5
    while worker.busy and time.monotonic() < deadline:
        time.sleep(0.01)
    worker.stop()
    assert worker.poll() == []
