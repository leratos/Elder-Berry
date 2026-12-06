"""Tests fuer DemoImageGenerator (Phase 111, E5): Abnahmen ohne Netz und Kosten."""

from __future__ import annotations

import threading

import pytest

from elder_berry.llm.image_generator import ImageRequest, ImageStatus
from elder_berry.room_display.frame_portrait import DEMO_PORTRAIT
from elder_berry.room_display.portrait.demo_image_generator import (
    DEMO_OUTCOMES,
    DemoImageGenerator,
)

REQUEST = ImageRequest("p", (b"foto",))


def test_ok_returns_bundled_demo_portrait():
    result = DemoImageGenerator(DEMO_PORTRAIT, delay_s=0).generate(REQUEST)
    assert result.ok
    assert result.image_bytes == DEMO_PORTRAIT.read_bytes()
    assert result.media_type == "image/jpeg"


@pytest.mark.parametrize("outcome", sorted(set(DEMO_OUTCOMES) - {"ok"}))
def test_simulated_failures(outcome):
    result = DemoImageGenerator(DEMO_PORTRAIT, delay_s=0, outcome=outcome).generate(
        REQUEST
    )
    assert result.status is DEMO_OUTCOMES[outcome]
    assert not result.ok


def test_402_carries_http_status():
    result = DemoImageGenerator(DEMO_PORTRAIT, delay_s=0, outcome="402").generate(
        REQUEST
    )
    assert result.status is ImageStatus.CREDIT_EXHAUSTED and result.http_status == 402


def test_delay_is_interruptible_by_stop_event():
    stop = threading.Event()
    stop.set()
    result = DemoImageGenerator(DEMO_PORTRAIT, delay_s=60, stop_event=stop).generate(
        REQUEST
    )
    assert result.duration_s < 5


def test_missing_portrait_is_error(tmp_path):
    result = DemoImageGenerator(tmp_path / "fehlt.jpg", delay_s=0).generate(REQUEST)
    assert result.status is ImageStatus.ERROR


def test_invalid_arguments():
    with pytest.raises(ValueError):
        DemoImageGenerator(DEMO_PORTRAIT, delay_s=0, outcome="vielleicht")
    with pytest.raises(ValueError):
        DemoImageGenerator(DEMO_PORTRAIT, delay_s=-1)
