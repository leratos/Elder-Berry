"""Tests fuer die Sektion portrait der frame_config (Phase 111, E5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from elder_berry.room_display.frame_config import (
    FrameConfigError,
    apply_overrides,
    load_frame_config,
)


def _load(tmp_path: Path, text: str | None = None):
    if text is None:
        return load_frame_config(user_path=tmp_path / "keiner.yaml")
    path = tmp_path / "u.yaml"
    path.write_text(text, encoding="utf-8")
    return load_frame_config(user_path=path)


def test_defaults(tmp_path):
    config = _load(tmp_path)
    p = config.portrait
    assert config.mode == "diagnostic"  # Handstart loest nichts aus
    assert p.provider == "openrouter"
    assert p.timeout_s == 90 and p.hourly_limit == 40
    assert (p.reveal_min_s, p.reveal_max_s) == (30, 90)
    assert p.rearm_away_s == 3 and p.min_cycle_s == 20
    assert p.paintings_dir == Path.home() / ".elder-berry" / "portrait" / "paintings"
    assert config.camera.exposure_value is None


def test_user_override_switches_provider_and_mode(tmp_path):
    config = _load(
        tmp_path,
        "mode:\n  name: portrait\nportrait:\n  provider: openai\ncamera:\n  exposure_value: 0.5\n",
    )
    assert config.mode == "portrait"
    assert config.portrait.provider == "openai"
    assert config.portrait.timeout_s == 90  # Rest bleibt Default
    assert config.camera.exposure_value == 0.5


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("portrait:\n  provider: beide\n", "provider"),
        ("portrait:\n  demo_outcome: vielleicht\n", "demo_outcome"),
        ("portrait:\n  timeout_s: 1\n", "timeout_s"),
        ("portrait:\n  hourly_limit: 0\n", "hourly_limit"),
        ("portrait:\n  reveal_min_s: 60\n  reveal_max_s: 30\n", "reveal_max_s"),
        (
            "portrait:\n  idle_variant_min_s: 90\n  idle_variant_max_s: 30\n",
            "idle_variant_max_s",
        ),
        ("portrait:\n  paintings_dir: ''\n", "paintings_dir"),
        ("camera:\n  exposure_value: 12\n", "exposure_value"),
    ],
)
def test_invalid_values_abort(tmp_path, text, match):
    with pytest.raises(FrameConfigError, match=match):
        _load(tmp_path, text)


def test_cli_mode_and_view_overrides(tmp_path):
    config = _load(tmp_path)
    assert apply_overrides(config, mode="portrait").mode == "portrait"
    portrait = _load(tmp_path, "mode:\n  name: portrait\n")
    assert apply_overrides(portrait, view="kamera").mode == "diagnostic"
    assert apply_overrides(portrait, view="kamera", mode="portrait").mode == "portrait"
    with pytest.raises(FrameConfigError):
        apply_overrides(config, mode="galerie")
