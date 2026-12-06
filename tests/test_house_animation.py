"""Tests fuer HouseAnimation + Landhaus-Assets (Phase 111, E5). pygame dummy.

Entsprechen den Paket-Tests aus #1757: Ebenen nur in ihrer Box, kein Text in
keinem Zustand, Schwelle ohne Pause > 4 s, Blitz hell.
"""

from __future__ import annotations

import hashlib
import json
import os
import random

import pytest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
pygame = pytest.importorskip("pygame")

from elder_berry.room_display.portrait.house_animation import (  # noqa: E402
    DEFAULT_ASSETS_DIR,
    REQUIRED_LAYERS,
    HouseAnimation,
)
from elder_berry.room_display.portrait.house_timeline import (  # noqa: E402
    FALLBACK_S,
    REVEAL_S,
)

EXPECTED_ZIP_SHA256 = "44ffaf119ce0caa30c94d76c7d0c857cdf61eff568a0a861f4c293465a23a953"


@pytest.fixture(scope="module")
def house():
    pygame.display.init()
    pygame.display.set_mode((1280, 720))
    yield HouseAnimation(rng=random.Random(5))
    pygame.display.quit()


def _small(surface):
    """Verkleinerte Kopie als Bytes (Vergleich ohne numpy)."""
    return pygame.image.tobytes(pygame.transform.smoothscale(surface, (160, 90)), "RGB")


def _visible_change(a: bytes, b: bytes, level: int = 6) -> bool:
    return any(abs(x - y) > level for x, y in zip(a, b, strict=True))


def test_manifest_matches_files_and_source_zip():
    manifest = json.loads(
        (DEFAULT_ASSETS_DIR / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["source_zip_sha256"] == EXPECTED_ZIP_SHA256
    entries = list(manifest["files"].values()) + list(manifest["layers"].values())
    for entry in entries:
        data = (DEFAULT_ASSETS_DIR / entry["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry["file"]
    assert set(manifest["layers"]) == set(REQUIRED_LAYERS)


def test_layers_have_box_size(house):
    for name, (surface, box) in house.parts.items():
        assert surface.get_size() == box.size, name
        assert house.landscape.get_rect().contains(box), name


def test_no_text_in_any_state(house, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Text gerendert")

    monkeypatch.setattr(pygame.font, "Font", forbidden, raising=False)
    monkeypatch.setattr(pygame.font, "SysFont", forbidden, raising=False)
    canvas = pygame.Surface((1280, 720))
    portrait = pygame.Surface((1280, 720))
    house.reset()
    for step in range(0, 600):
        t = step * 0.1
        house.waiting(canvas, t)
        house.idle_variant(canvas, t % 4, 4.0)
    for step in range(30):
        house.reveal(canvas, 12.0, step * REVEAL_S / 29, portrait)
        house.fallback(canvas, 5.0, step * FALLBACK_S / 29)
        house.fallback(canvas, 0.5, step * FALLBACK_S / 29)


def test_threshold_changes_at_least_every_4_seconds(house):
    canvas = pygame.Surface((1280, 720))
    house.reset()
    longest, last_change, previous = 0.0, 10.0, None
    t = 10.0
    while t <= 70.0:
        house.waiting(canvas, t)
        frame = _small(canvas)
        if previous is not None and _visible_change(previous, frame):
            longest = max(longest, t - last_change)
            last_change = t
            previous = frame
        elif previous is None:
            previous = frame
        t += 0.25
    longest = max(longest, 70.0 - last_change)
    assert longest <= 4.0


def test_flash_is_bright_and_idle_variant_shows_figure(house):
    idle = pygame.Surface((1280, 720))
    house.idle(idle)
    flash = pygame.Surface((1280, 720))
    house.waiting(flash, 0.01)
    assert sum(pygame.transform.average_color(flash)[:3]) > 2 * sum(
        pygame.transform.average_color(idle)[:3]
    )
    variant = pygame.Surface((1280, 720))
    house.idle_variant(variant, 2.0, 4.0)
    box = house.parts["G1"][1]
    assert _visible_change(
        pygame.image.tobytes(idle.subsurface(box), "RGB"),
        pygame.image.tobytes(variant.subsurface(box), "RGB"),
    )
    outside = pygame.Rect(0, 0, 400, 200)
    assert pygame.image.tobytes(
        idle.subsurface(outside), "RGB"
    ) == pygame.image.tobytes(variant.subsurface(outside), "RGB")


def test_reveal_ends_on_portrait(house):
    canvas = pygame.Surface((1280, 720))
    portrait = pygame.Surface((1280, 720))
    portrait.fill((10, 200, 30))
    house.reveal(canvas, 12.0, REVEAL_S + 0.01, portrait)
    assert tuple(canvas.get_at((640, 360)))[:3] == (10, 200, 30)
