"""Tests für scripts/avatar_v2_check.py (elder-berry#1704)."""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "avatar_v2_check.py"


def _load():
    spec = importlib.util.spec_from_file_location("avatar_v2_check", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reports_config_manifest_and_coverage(caplog) -> None:
    with caplog.at_level(logging.INFO):
        assert _load().main([]) == 0
    text = caplog.text
    assert "Wirksame Avatar-Config" in text
    assert "saleria-v2-armprobe-links-01" in text
    assert "Abdeckung: Emotion   neutral" in text


def test_render_writes_selfies(tmp_path: Path, caplog) -> None:
    pytest.importorskip("pygame")
    with caplog.at_level(logging.INFO):
        assert _load().main(["--render", str(tmp_path), "--emotion", "neutral"]) == 0
    assert (tmp_path / "selfie_neutral.png").exists()
    assert "Selfie neutral:" in caplog.text


def test_unknown_emotion_exit_code(tmp_path: Path) -> None:
    pytest.importorskip("pygame")
    assert _load().main(["--render", str(tmp_path), "--emotion", "grumpy"]) == 2
