"""Tests für den Display-Messmodus (elder-berry#1703).

Die reinen Hilfsfunktionen laufen ohne pygame. Die Kurzläufe über den echten
Renderer-Pfad brauchen pygame (SDL-Dummy-Treiber) und werden sonst
übersprungen. Repräsentative Zahlen liefert nur der Lauf am RPi5.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from elder_berry.robot.display_benchmark import (
    FRAME_BUDGET_MS,
    BenchmarkReport,
    FrameProbe,
    percentile,
    scene_events,
    synthetic_track,
    write_report,
)


class TestScene:
    def test_events_at_60s(self) -> None:
        events = scene_events(60.0)
        assert events[0] == (0.0, "neutral", False)
        assert (15.0, None, True) in events
        assert (30.0, "cheerful", False) in events
        assert events[-1] == (45.0, "neutral", None)
        assert [e for _, e, _ in events if e] == [
            "neutral",
            "cheerful",
            "angry",
            "sad",
            "thoughtful",
            "neutral",
        ]

    def test_events_scale_proportionally(self) -> None:
        assert [t for t, _, _ in scene_events(6.0)] == pytest.approx(
            [0.0, 1.5, 3.0, 3.4, 3.8, 4.2, 4.5]
        )


class TestSyntheticTrack:
    def test_deterministic_and_sized(self) -> None:
        a, b = synthetic_track(15.0), synthetic_track(15.0)
        assert a == b
        assert len(a.samples) == 300  # 15 s / 50 ms
        assert a.duration_ms == 15000
        assert all(0.0 <= s <= 1.0 for s in a.samples)

    def test_contains_pauses_and_peaks(self) -> None:
        samples = synthetic_track(4.0).samples
        assert min(samples) == 0.0
        assert max(samples) > 0.9


class TestPercentile:
    def test_nearest_rank(self) -> None:
        values = [float(v) for v in range(1, 101)]
        assert percentile(values, 95) == 95.0
        assert percentile(values, 100) == 100.0
        assert percentile([5.0], 95) == 5.0

    def test_empty(self) -> None:
        assert percentile([], 95) == 0.0


class _FakeRenderer:
    def __init__(self, clock: list[float]) -> None:
        self._clock = clock
        self.presents = 0

    def _present(self) -> None:
        self.presents += 1
        self._clock[0] += 0.002  # flip + tick


class TestFrameProbe:
    def test_measures_only_while_recording(self) -> None:
        now = [0.0]
        renderer = _FakeRenderer(now)
        probe = FrameProbe(renderer, lambda: now[0])  # type: ignore[arg-type]

        probe.start_frame()
        renderer._present()  # Aufwärmen: nicht gezählt
        probe.start_recording()
        for work in (0.010, 0.030):
            probe.start_frame()
            now[0] += work
            renderer._present()
        assert renderer.presents == 3
        assert probe.compositions_ms == pytest.approx([10.0, 30.0])
        # Erstes Intervall erst ab dem zweiten aufgezeichneten Present.
        assert probe.intervals_ms == pytest.approx([32.0])


def _report(**overrides) -> BenchmarkReport:
    values = dict(
        mode="rig-v2",
        commit="abc1234",
        manifest_version="saleria-v2-armprobe-links-01",
        width=720,
        height=1280,
        rotation=180,
        fullscreen=True,
        driver="kmsdrm",
        crossfade_scope="full",
        fps_cap=30,
        seed=1703,
        warmup_s=3.0,
        duration_s=60.0,
        scene="s",
        audio_source="a",
        frames=1800,
        effective_fps=30.0,
        interval_mean_ms=33.3,
        interval_p95_ms=34.0,
        interval_max_ms=40.0,
        interval_overruns=2,
        composition_mean_ms=12.0,
        composition_p95_ms=20.0,
        composition_max_ms=30.0,
        composition_overruns=0,
        budget_ms=round(FRAME_BUDGET_MS, 2),
        rig_frames=1800,
        fallback_frames=0,
    )
    values.update(overrides)
    return BenchmarkReport(**values)


class TestReport:
    def test_lines_mention_key_figures(self) -> None:
        text = "\n".join(_report().lines())
        assert "rig-v2 @ abc1234" in text
        assert "saleria-v2-armprobe-links-01" in text
        assert "1800 Frames" in text
        assert "Rückfall-Frames 0" in text
        assert "p95 34.00" in text

    def test_legacy_lines_without_rig_counts(self) -> None:
        text = "\n".join(
            _report(mode="bestand", rig_frames=None, fallback_frames=None).lines()
        )
        assert "Rig-Frames" not in text

    def test_write_report_json(self, tmp_path: Path) -> None:
        path = tmp_path / "bench.json"
        write_report(_report(), path)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["frames"] == 1800
        assert data["mode"] == "rig-v2"


# ---------------------------------------------------------------------------
# Kurzläufe über den echten Renderer-Pfad (pygame, SDL dummy)
# ---------------------------------------------------------------------------


@pytest.fixture
def old_assets(tmp_path: Path, monkeypatch) -> Path:
    pg = pytest.importorskip("pygame")
    from elder_berry.avatar import avatar_config_loader as acl

    monkeypatch.setattr(acl, "DEFAULT_CONFIG_PATH", tmp_path / "_none_default.yaml")
    monkeypatch.setattr(acl, "USER_CONFIG_PATH", tmp_path / "_none_user.yaml")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    assets = tmp_path / "old_assets"
    (assets / "body").mkdir(parents=True)
    body = pg.Surface((100, 200), flags=pg.SRCALPHA)
    body.fill((0, 0, 255, 255))
    for name in ("relaxed", "welcome", "angry", "shy", "thinking"):
        pg.image.save(body, str(assets / "body" / f"{name}.png"))
    return assets


@pytest.mark.parametrize("rig", [False, True], ids=["bestand", "rig-v2"])
def test_short_run_over_real_path(old_assets: Path, rig: bool) -> None:
    from elder_berry.robot.display_benchmark import run_display_benchmark

    report = run_display_benchmark(
        rig=rig,
        width=180,
        height=320,
        fullscreen=False,
        rotation=180,
        duration_s=1.2,
        warmup_s=0.2,
        assets_dir=old_assets,
    )
    assert report.mode == ("rig-v2" if rig else "bestand")
    assert report.frames > 10
    assert report.effective_fps > 10
    assert report.interval_p95_ms > 0
    assert report.driver == "dummy"
    assert report.rotation == 180
    if rig:
        assert report.manifest_version == "saleria-v2-armprobe-links-01"
        assert report.rig_frames == report.frames
        assert report.fallback_frames == 0
    else:
        assert report.manifest_version is None
        assert report.rig_frames is None


def test_short_run_with_arm_waves(old_assets: Path) -> None:
    """``--rig-arm``: Messszene winkt, Arm-Frames werden ausgewiesen (#1732)."""
    from elder_berry.robot.display_benchmark import run_display_benchmark

    report = run_display_benchmark(
        rig=False,
        arm=True,
        width=180,
        height=320,
        fullscreen=False,
        rotation=180,
        duration_s=12.0,
        warmup_s=0.1,
        assets_dir=old_assets,
    )
    assert report.mode == "rig-v2-arm"
    assert report.fallback_frames == 0
    assert report.arm_frames is not None and report.arm_frames > 10
    assert "Winken" in report.scene
    assert any("Arm-Frames" in line for line in report.lines())


def test_gesture_times_scale() -> None:
    from elder_berry.robot.display_benchmark import gesture_times

    assert gesture_times(60.0) == [
        (6.0, "wave"),
        (20.0, "wave_left"),
        (30.5, "wave_both"),
        (50.0, "wave_both"),
    ]
    assert [at for at, _ in gesture_times(30.0)] == [3.0, 10.0, 15.25, 25.0]
