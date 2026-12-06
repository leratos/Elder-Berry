"""Tests fuer die Rahmen-Erweiterung von RPi5Camera (Phase 111, E4, Ae10).

Fake-picamera2 statt Hardware. Prueft capture_image (RGB, BGR korrigiert),
Ausrichtung, Autofokus nur wenn vorhanden, Warmhalten, und dass der
Stamm-Pfad (capture_jpeg, Defaults) unveraendert bleibt.
"""

from __future__ import annotations

import io
import logging

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from elder_berry.robot.camera_controller import (  # noqa: E402
    CameraCaptureError,
    RPi5Camera,
    orient_image,
)

RED = (255, 0, 0)
BLACK = (0, 0, 0)


class FakePicamera2:
    """Minimaler Ersatz: liefert BGR-Arrays wie picamera2 bei RGB888."""

    instances = 0

    def __init__(
        self, *, with_af=True, wait_result=True, wait_error=None, size=(64, 36)
    ):
        FakePicamera2.instances += 1
        self.camera_controls = {"AfMode": (0, 2, 0)} if with_af else {}
        self.wait_result = wait_result
        self.wait_error = wait_error
        self.size = size
        self.set_controls_calls = []
        self.af_cycles = 0
        self.started = False
        self.closed = False
        self.config = None

    def create_still_configuration(self, main):
        return {"main": main}

    def configure(self, config):
        self.config = config

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True

    def set_controls(self, controls):
        self.set_controls_calls.append(controls)

    def autofocus_cycle(self, wait=True):
        assert wait is False
        self.af_cycles += 1
        return "job"

    def wait(self, job, timeout=None):
        assert job == "job"
        if self.wait_error is not None:
            raise self.wait_error
        return self.wait_result

    def capture_array(self):
        width, height = self.size
        bgr = np.zeros((height, width, 3), dtype=np.uint8)
        bgr[0:4, 0:4] = (0, 0, 255)  # BGR-Rot oben links
        return bgr


def _camera(fake, **kwargs):
    return RPi5Camera((64, 36), picamera2_factory=lambda: fake, **kwargs)


def _rgb(image, pos):
    return image.convert("RGB").getpixel(pos)


def test_capture_image_is_rgb_with_bgr_corrected():
    image = _camera(FakePicamera2()).capture_image()
    assert image.mode == "RGB"
    assert image.size == (64, 36)
    assert _rgb(image, (1, 1)) == RED  # nicht Blau
    assert _rgb(image, (40, 20)) == BLACK


@pytest.mark.parametrize(
    ("kwargs", "size", "corner"),
    [
        ({}, (64, 36), (1, 1)),
        ({"rotation": 90}, (36, 64), (1, 62)),
        ({"rotation": 180}, (64, 36), (62, 34)),
        ({"rotation": 270}, (36, 64), (34, 1)),
        ({"hflip": True}, (64, 36), (62, 1)),
        ({"vflip": True}, (64, 36), (1, 34)),
    ],
)
def test_orientation_moves_marker(kwargs, size, corner):
    image = _camera(FakePicamera2(), **kwargs).capture_image()
    assert image.size == size
    assert _rgb(image, corner) == RED


def test_orient_image_flips_before_rotation():
    base = Image.new("RGB", (10, 6))
    base.putpixel((0, 0), RED)
    image = orient_image(base, rotation=90, hflip=True)
    # hflip: Marke nach oben rechts; dann 90 Grad gg. Uhrzeigersinn: oben links
    assert image.getpixel((0, 0)) == RED


def test_invalid_rotation():
    with pytest.raises(ValueError):
        RPi5Camera(rotation=45)
    with pytest.raises(ValueError):
        orient_image(Image.new("RGB", (2, 2)), rotation=30)


def test_autofocus_cycle_when_available():
    fake = FakePicamera2(with_af=True)
    camera = _camera(fake, autofocus=True)
    camera.capture_image()
    camera.capture_image()
    assert camera.has_autofocus
    assert fake.af_cycles == 2
    assert camera.last_af_ok is True
    assert len(fake.set_controls_calls) == 1
    assert "AfMode" in fake.set_controls_calls[0]


def test_no_autofocus_logs_info_once(caplog):
    caplog.set_level(logging.INFO)
    fake = FakePicamera2(with_af=False)
    camera = _camera(fake, autofocus=True)
    for _ in range(3):
        camera.capture_image()
    assert fake.af_cycles == 0
    assert not camera.has_autofocus
    assert caplog.text.count("ohne Autofokus") == 1
    assert fake.set_controls_calls == []


def test_autofocus_timeout_warns_and_still_captures(caplog):
    caplog.set_level(logging.WARNING)
    fake = FakePicamera2(wait_error=TimeoutError("af"))
    camera = _camera(fake, autofocus=True)
    image = camera.capture_image()
    assert image.size == (64, 36)
    assert camera.last_af_ok is False
    assert "Autofokus-Zyklus abgebrochen" in caplog.text


def test_autofocus_unsharp_result():
    camera = _camera(FakePicamera2(wait_result=False), autofocus=True)
    camera.capture_image()
    assert camera.last_af_ok is False


def test_keep_warm_opens_once():
    FakePicamera2.instances = 0
    fake = FakePicamera2()
    calls = []

    def factory():
        calls.append(1)
        return fake

    camera = RPi5Camera((64, 36), picamera2_factory=factory)
    camera.start()
    assert fake.started
    for _ in range(3):
        camera.capture_image()
    assert len(calls) == 1
    assert camera.last_capture_s is not None


def test_start_without_picamera2_raises_runtime_error():
    def missing():
        raise ImportError("No module named 'picamera2'")

    with pytest.raises(RuntimeError, match="python3-picamera2"):
        RPi5Camera(picamera2_factory=missing).start()


def test_stamm_defaults_unchanged():
    """Stamm-Pfad: Defaults ohne AF/Drehung, capture_jpeg wie bisher."""
    fake = FakePicamera2(with_af=True)
    camera = RPi5Camera(picamera2_factory=lambda: fake)
    assert camera.get_resolution() == (1920, 1080)
    data = camera.capture_jpeg(quality=80)
    assert data[:2] == b"\xff\xd8"
    with Image.open(io.BytesIO(data)) as decoded:
        assert decoded.size == (64, 36)
    assert fake.af_cycles == 0
    assert fake.set_controls_calls == []
    assert fake.config == {"main": {"size": (1920, 1080), "format": "RGB888"}}


def test_close():
    fake = FakePicamera2()
    camera = _camera(fake)
    camera.start()
    camera.close()
    assert fake.closed


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_af_reused_within_window_once_per_burst():
    """Ein AF-Zyklus pro Burst: Wiederverwendung innerhalb af_reuse_s."""
    fake, clock = FakePicamera2(), FakeClock()
    camera = RPi5Camera(
        (64, 36),
        autofocus=True,
        af_reuse_s=2.0,
        picamera2_factory=lambda: fake,
        clock=clock,
    )
    for t in (0.0, 0.4, 0.8):  # ein Burst
        clock.now = t
        camera.capture_image()
    assert fake.af_cycles == 1
    assert camera.last_af_reused is True
    clock.now = 3.0  # naechster Burst
    camera.capture_image()
    assert fake.af_cycles == 2
    assert camera.last_af_reused is False


def test_failed_af_is_not_reused():
    fake, clock = FakePicamera2(wait_result=False), FakeClock()
    camera = RPi5Camera(
        (64, 36),
        autofocus=True,
        af_reuse_s=2.0,
        picamera2_factory=lambda: fake,
        clock=clock,
    )
    camera.capture_image()
    clock.now = 0.4
    camera.capture_image()
    assert fake.af_cycles == 2  # unscharf -> beim naechsten Bild erneut


def test_af_reuse_default_zero_focuses_every_capture():
    fake = FakePicamera2()
    camera = _camera(fake, autofocus=True)
    for _ in range(3):
        camera.capture_image()
    assert fake.af_cycles == 3


# ---------------------------------------------------------------------------
# Haengende Jobs (#1772, Befund P1 aus #1496)
# ---------------------------------------------------------------------------


class FakeJob:
    """picamera2-Job: ``get_result(timeout)`` wie ``Future.result``."""

    def __init__(self, kind, result=None, hangs=False):
        self.kind = kind
        self.result = result
        self.hangs = hangs
        self.timeouts = []

    def get_result(self, timeout=None):
        self.timeouts.append(timeout)
        if self.hangs:
            if timeout is None:  # wuerde real ewig blockieren
                raise AssertionError("get_result ohne Zeitlimit auf haengendem Job")
            raise TimeoutError
        return self.result


class JobPicamera2(FakePicamera2):
    """Fake mit Job-Warteschlange wie picamera2 0.3.x.

    ``wait(job, timeout)`` = ``job.get_result(timeout)``; ein abgelaufener
    Job bleibt stehen, bis ``cancel_all_and_flush`` ihn abraeumt.
    """

    def __init__(self, *, af_hangs=False, capture_hangs=False, old_wait=False, **kw):
        super().__init__(**kw)
        self.af_hangs = af_hangs
        self.capture_hangs = capture_hangs
        self.old_wait = old_wait
        self.flushes = 0
        self.jobs = []
        self.capture_calls = []

    def autofocus_cycle(self, wait=True):
        assert wait is False
        self.af_cycles += 1
        job = FakeJob("af", result=self.wait_result, hangs=self.af_hangs)
        self.jobs.append(job)
        return job

    def wait(self, job, timeout=None):
        if self.old_wait and timeout is not None:
            raise TypeError("wait() got an unexpected keyword argument 'timeout'")
        return job.get_result(timeout=timeout)

    def capture_array(self, *args, **kwargs):
        self.capture_calls.append((args, kwargs))
        if kwargs.get("wait") is False:
            if any(j.hangs for j in self.jobs):
                # Seriell: haengt hinter dem nicht abgeraeumten AF-Job
                job = FakeJob("capture", hangs=True)
            else:
                job = FakeJob(
                    "capture", result=super().capture_array(), hangs=self.capture_hangs
                )
            self.jobs.append(job)
            return job
        assert not args and not kwargs, "Stamm-Pfad ruft capture_array() ohne Argumente"
        return super().capture_array()

    def cancel_all_and_flush(self):
        self.flushes += 1
        self.jobs = []


def test_af_timeout_flushes_and_cancels(caplog):
    caplog.set_level(logging.WARNING)
    fake = JobPicamera2(af_hangs=True)
    camera = _camera(fake, autofocus=True, af_timeout_s=2.0, capture_timeout_s=5.0)
    image = camera.capture_image()  # haengt NICHT hinter dem AF-Job
    assert image.size == (64, 36)
    assert camera.last_af_ok is False
    assert fake.flushes == 1
    assert {"AfTrigger": 1} in fake.set_controls_calls  # Cancel (Fallback-Wert)
    assert "Job abgeraeumt" in caplog.text


def test_af_timeout_without_flush_would_hang_capture():
    """Gegenprobe zum Fake: ohne Abraeumen bleibt die Aufnahme haengen."""
    fake = JobPicamera2(af_hangs=True)
    fake.cancel_all_and_flush = lambda: None  # Flush wirkungslos
    camera = _camera(fake, autofocus=True, capture_timeout_s=5.0)
    with pytest.raises(CameraCaptureError):
        camera.capture_image()


def test_capture_timeout_raises_capture_error_and_flushes():
    fake = JobPicamera2(capture_hangs=True)
    camera = _camera(fake, capture_timeout_s=5.0)
    with pytest.raises(CameraCaptureError, match="5.0 s"):
        camera.capture_image()
    assert fake.flushes == 1
    assert fake.capture_calls[-1] == ((), {"wait": False})
    assert fake.jobs == []  # abgeraeumt
    assert isinstance(CameraCaptureError("x"), RuntimeError)


def test_capture_timeout_passes_limit_to_wait():
    fake = JobPicamera2()
    camera = _camera(fake, capture_timeout_s=4.5)
    camera.capture_image()
    assert fake.jobs[-1].timeouts == [4.5]


def test_old_picamera2_without_wait_timeout_uses_get_result_timeout():
    """Rueckfall: nie wait(job) ohne Zeitlimit, sondern get_result(timeout)."""
    fake = JobPicamera2(af_hangs=True, old_wait=True)
    camera = _camera(fake, autofocus=True, af_timeout_s=1.5, capture_timeout_s=3.0)
    camera.capture_image()
    assert camera.last_af_ok is False
    assert fake.flushes == 1  # AF-Timeout erkannt, abgeraeumt
    fake2 = JobPicamera2(capture_hangs=True, old_wait=True)
    camera2 = _camera(fake2, capture_timeout_s=3.0)
    with pytest.raises(CameraCaptureError):
        camera2.capture_image()


def test_default_without_capture_timeout_is_stamm_behaviour():
    """capture_timeout_s=None: capture_array() ohne wait, wie bisher."""
    fake = JobPicamera2()
    camera = _camera(fake)
    camera.capture_image()
    camera.capture_jpeg()
    assert fake.capture_calls == [((), {}), ((), {})]
    assert fake.flushes == 0


def test_capture_jpeg_ignores_capture_timeout():
    """Stamm-Pfad capture_jpeg bleibt unveraendert, auch mit Zeitlimit."""
    fake = JobPicamera2()
    camera = _camera(fake, capture_timeout_s=5.0)
    camera.capture_jpeg()
    assert fake.capture_calls == [((), {})]


@pytest.mark.parametrize("value", [0, -1.0])
def test_invalid_capture_timeout(value):
    with pytest.raises(ValueError, match="capture_timeout_s"):
        RPi5Camera(capture_timeout_s=value)


def test_cancelled_capture_job_is_capture_error():
    from concurrent.futures import CancelledError

    fake = JobPicamera2()

    def cancelled(job, timeout=None):
        raise CancelledError

    fake.wait = cancelled
    with pytest.raises(CameraCaptureError, match="abgebrochen"):
        _camera(fake, capture_timeout_s=5.0).capture_image()


# ---------------------------------------------------------------------------
# Phase 111 E5: Belichtungskorrektur (camera.exposure_value)
# ---------------------------------------------------------------------------


def test_exposure_value_set_when_supported():
    fake = FakePicamera2()
    fake.camera_controls["ExposureValue"] = (-8.0, 8.0, 0.0)
    _camera(fake, exposure_value=0.7).capture_image()
    assert {"ExposureValue": 0.7} in fake.set_controls_calls


def test_exposure_value_skipped_when_unknown_or_default(caplog):
    fake = FakePicamera2()
    with caplog.at_level(logging.INFO):
        _camera(fake, exposure_value=1.0).capture_image()
    assert not any("ExposureValue" in call for call in fake.set_controls_calls)
    assert "kennt ExposureValue nicht" in caplog.text
    default = FakePicamera2()
    default.camera_controls["ExposureValue"] = (-8.0, 8.0, 0.0)
    _camera(default).capture_image()  # Default None: Stamm unveraendert
    assert not any("ExposureValue" in call for call in default.set_controls_calls)
