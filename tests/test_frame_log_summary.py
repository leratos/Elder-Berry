"""Tests fuer scripts/frame_log_summary.py (Phase 111, E6): Abnahme-Auswertung."""

from __future__ import annotations

import importlib.util
import io
import logging
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "frame_log_summary.py"
_spec = importlib.util.spec_from_file_location("frame_log_summary", _SCRIPT)
assert _spec is not None and _spec.loader is not None
tool = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = tool
_spec.loader.exec_module(tool)

LOG = """\
2026-12-27 20:00:00,000 [INFO] elder_berry.room_display.portrait.portrait_mode: Ausloesung 1: Blitz und Aufnahme.
2026-12-27 20:00:00,001 [INFO] elder_berry.room_display.portrait.portrait_state_machine: Portrait: idle -> capture
2026-12-27 20:00:08,000 [INFO] elder_berry.room_display.portrait.painting_store: Gemaelde gespeichert: 20261227-200008_s1.png (900 kB)
2026-12-27 20:00:08,100 [INFO] elder_berry.room_display.portrait.portrait_mode: Zyklus 1: Portraet nach 8.1 s (Szene s1_moonlit_parlour).
2026-12-27 20:00:09,000 [INFO] elder_berry.room_display.portrait.portrait_state_machine: Portrait: generating -> reveal
2026-12-27 20:00:09,500 [INFO] elder_berry.room_display.frame_rate_meter: FPS (Ueberblendung): mittel 28.4, min 19.0 | Frame mittel 35.2 ms, max 52.0 ms (n=28)
2026-12-27 20:02:00,000 [INFO] elder_berry.room_display.portrait.portrait_mode: Ausloesung 2: Blitz und Aufnahme.
2026-12-27 20:02:01,500 [INFO] elder_berry.room_display.portrait.portrait_state_machine: Portrait: capture -> fallback
2026-12-27 20:02:01,500 [INFO] elder_berry.room_display.portrait.portrait_mode: Zyklus 2: Rueckfall (no_face).
2026-12-27 20:04:00,000 [INFO] elder_berry.room_display.portrait.portrait_mode: Ausloesung 3: Blitz und Aufnahme.
2026-12-27 20:05:30,000 [WARNING] elder_berry.room_display.portrait.portrait_state_machine: Portrait: Zeitlimit 90 s erreicht -- Rueckfall.
2026-12-27 20:05:30,000 [INFO] elder_berry.room_display.portrait.portrait_state_machine: Portrait: generating -> fallback
2026-12-27 20:07:00,000 [INFO] elder_berry.room_display.portrait.portrait_state_machine: Portrait: idle -> fallback
2026-12-27 20:07:00,000 [INFO] elder_berry.room_display.portrait.portrait_mode: Ausloesung 4: Rueckfall ohne Aufnahme (credit_locked).
irgendeine andere Zeile
"""


def test_summary_counts_and_durations():
    summary = tool.summarize(io.StringIO(LOG))
    outcomes = [(c.number, c.outcome) for c in summary.cycles]
    assert outcomes == [
        (1, "portraet"),
        (2, "rueckfall:no_face"),
        (3, "rueckfall:timeout"),
        (4, "rueckfall:credit_locked"),
    ]
    assert summary.cycles[0].shown_s == pytest.approx(9.0 + 1.35)
    assert summary.cycles[0].scene == "s1_moonlit_parlour"
    assert summary.cycles[2].shown_s == pytest.approx(90.0 + 0.57)
    assert summary.cycles[3].shown_s == pytest.approx(0.57)
    assert summary.saved == 1
    assert summary.fps_mean_min == 28.4 and summary.fps_min == 19.0
    assert summary.passed()
    assert "BESTANDEN" in tool.render(summary)


def test_hang_fails():
    log = LOG.splitlines()[:1]
    summary = tool.summarize(log)
    assert len(summary.hangs) == 1
    assert not summary.passed()
    assert "HAENGER" in tool.render(summary)


def test_over_limit_fails():
    summary = tool.summarize(io.StringIO(LOG))
    assert not summary.passed(limit=50.0)


def test_format_matches_start_rpi5_logging(caplog):
    """Das Muster passt zum Logformat von start_rpi5.py (asctime [LEVEL] name: msg)."""
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    record = logging.LogRecord(
        "elder_berry.room_display.portrait.portrait_mode",
        logging.INFO,
        __file__,
        1,
        "Ausloesung %d: Blitz und Aufnahme.",
        (5,),
        None,
    )
    summary = tool.summarize([formatter.format(record)])
    assert [c.number for c in summary.cycles] == [5]
