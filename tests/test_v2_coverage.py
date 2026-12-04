"""Tests für die V2-Abdeckungsmatrix (elder-berry#1704)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from elder_berry.avatar import avatar_config_loader as acl
from elder_berry.avatar.avatar_config_loader import (
    EmotionLayers,
    IdleAction,
    load_avatar_config,
)
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigManifest
from elder_berry.avatar.v2_coverage import (
    STATUS_FALLBACK,
    STATUS_NEUTRAL,
    STATUS_V2,
    coverage_rows,
    format_rows,
)
from elder_berry.character.base import Emotion


def _config():
    config = load_avatar_config(acl.DEFAULT_CONFIG_PATH)
    assert config is not None
    return config


def _manifest() -> RigManifest:
    return RigManifest.load(DEFAULT_RIG_DIR)


def test_tracked_config_fully_covered() -> None:
    rows = coverage_rows(_config(), _manifest())
    assert {r.category for r in rows} == {"Emotion", "Idle", "Lip-Sync"}
    assert all(r.status == STATUS_V2 for r in rows), [
        r for r in rows if r.status != STATUS_V2
    ]
    assert len([r for r in rows if r.category == "Emotion"]) == 10
    assert all("Brauen-Pose" in r.detail for r in rows if r.category == "Emotion")


def test_missing_layers_and_effect_are_fallback() -> None:
    config = _config()
    config.emotions[Emotion.CHEERFUL] = EmotionLayers(
        body="welcome",
        eye_left="eye_left_welcome_open",
        eye_right="eye_right_welcome_open",
        mouth="mouth_confident_halfopen",
        can_blink=True,
        effect="sparkle",
    )
    row = next(r for r in coverage_rows(config, _manifest()) if r.name == "cheerful")
    assert row.status == STATUS_FALLBACK
    assert "eye_left_welcome_open" in row.detail
    assert "mouth_confident_halfopen" in row.detail
    assert "sparkle" in row.detail


def test_idle_and_lip_sync_fallbacks() -> None:
    config = dataclasses.replace(
        _config(),
        idle_actions=[
            IdleAction("wink", "eye_left_wink", "eye_right_open", None, 1.0),
            IdleAction("frown", None, None, None, 1.0, brows="frown"),
        ],
        lip_sync_weights={"mouth_open": 1.0, "mouth_ooh": 1.0},
    )
    rows = {r.name: r for r in coverage_rows(config, _manifest())}
    assert rows["wink"].status == STATUS_FALLBACK
    assert rows["frown"].status == STATUS_FALLBACK
    assert rows["mouth_open"].status == STATUS_V2
    assert rows["mouth_ooh"].status == STATUS_FALLBACK


def test_manifest_without_brows_reports_static(tmp_path: Path) -> None:
    raw = json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))
    del raw["brows"]
    order = raw["head_back_to_front"]
    order[order.index("brow_left")] = "brows_neutral"
    order.remove("brow_right")
    raw["layers"].append(
        {
            "key": "brows_neutral",
            "path": "x.png",
            "origin_xy": [0, 0],
            "size_wh": [1, 1],
            "sha256": "0",
        }
    )
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    rows = coverage_rows(_config(), RigManifest.load(tmp_path))
    assert rows[-1].category == "Brauen"
    assert rows[-1].status == STATUS_NEUTRAL
    neutral = next(r for r in rows if r.name == "neutral")
    assert "Brauen neutral" in neutral.detail


def test_format_rows_aligned() -> None:
    lines = format_rows(coverage_rows(_config(), _manifest()))
    assert lines[0].startswith("Emotion   neutral")
    assert all("V2" in line for line in lines)
