"""Display-Messmodus: feste 60-s-Szene über den echten RPi-Ausgabepfad (#1703).

Misst den Avatar so, wie der Dienst ihn zeigt: derselbe Renderer (Bestand oder
``--rig-v2``), dieselbe Verdrahtung (:func:`~elder_berry.robot.rpi5_avatar.
build_controller`), dasselbe Present mit Rotation, ``display.flip`` und
30-FPS-Begrenzung. Gezählt werden tatsächlich präsentierte Frames.

Szene (Zeiten bei 60 s, bei anderer Dauer proportional):

- 0–15 s: Neutral mit Idle und Blink
- 15–30 s: Sprechen mit fester synthetischer Lautstärkekurve (Lip-Sync)
- 30–45 s: Emotionswechsel cheerful → angry → sad → thoughtful
- 45–60 s: Rückkehr zu Neutral
- mit beweglichen Armen (``--rig-arm``, #1732) zusätzlich Winken bei 6 s
  (Idle), 20 s (Sprechen), 30,5 s (Emotionswechsel) und 50 s; ohne Arme sind
  diese Ereignisse wirkungslos, die Szene bleibt sonst gleich

Reproduzierbar: Blink/Idle laufen mit festem Seed, die Mundfolge kommt aus
einer festen Kurve (kein Zufall), die Kopfneigung im Rig aus der Sinus-
Automatik. Vor der Messung läuft eine Aufwärmphase (Neutral), die nicht zählt.

Kennzahlen je Lauf: Frames, effektive FPS, Frame-Intervall (Mittel/p95/Max),
Kompositionszeit vor dem Present (Mittel/p95/Max) und Budgetüberschreitungen.
Im Rig-Modus zusätzlich Rig- und Rückfall-Frames, mit Armen die Frames mit
bewegtem Arm.
"""

from __future__ import annotations

import json
import logging
import math
import random
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from elder_berry.avatar.layered_renderer import (
    FPS,
    CrossfadeScope,
    LayeredSpriteRenderer,
)
from elder_berry.core.audio_analyzer import AmplitudeTrack

logger = logging.getLogger(__name__)

DEFAULT_DURATION_S = 60.0
DEFAULT_WARMUP_S = 3.0
DEFAULT_SEED = 1703
FRAME_BUDGET_MS = 1000.0 / FPS
# Ein Frame-Intervall gilt als Budgetüberschreitung, wenn es das Budget um mehr
# als 10 % übersteigt (Takt-Jitter von clock.tick bleibt darunter).
INTERVAL_OVERRUN_FACTOR = 1.1
_BUCKET_MS = 50
_REPO_ROOT = Path(__file__).resolve().parents[3]

# (Sekunde bei 60 s, Emotion oder None, Sprechen oder None)
_SCENE_60S: tuple[tuple[float, str | None, bool | None], ...] = (
    (0.0, "neutral", False),
    (15.0, None, True),
    (30.0, "cheerful", False),
    (34.0, "angry", None),
    (38.0, "sad", None),
    (42.0, "thoughtful", None),
    (45.0, "neutral", None),
)
# Winken (Sekunde bei 60 s); je 3,45 s laut Manifest (#1732).
_GESTURES_60S: tuple[tuple[float, str], ...] = (
    (6.0, "wave"),
    (20.0, "wave_left"),
    (30.5, "wave_both"),
    (50.0, "wave_both"),
)
SCENE_DESCRIPTION = (
    "0-15 s neutral/Idle/Blink; 15-30 s Sprechen (synthetische Kurve); "
    "30-45 s cheerful/angry/sad/thoughtful je 4 s (thoughtful 3 s); "
    "45-60 s neutral"
)
GESTURE_DESCRIPTION = "Winken rechts 6 s, links 20 s, beide 30,5/50 s"
AUDIO_SOURCE = "synthetisch: |sin(2π·4 Hz·t)| mit Pause 0,3 s je 2 s, 50-ms-Buckets"


def scene_events(duration_s: float) -> list[tuple[float, str | None, bool | None]]:
    """Szenen-Ereignisse, proportional auf ``duration_s`` skaliert."""
    scale = duration_s / 60.0
    return [(at * scale, emotion, speak) for at, emotion, speak in _SCENE_60S]


def gesture_times(duration_s: float) -> list[tuple[float, str]]:
    """Startzeiten und Namen der Gesten, proportional auf ``duration_s`` skaliert."""
    scale = duration_s / 60.0
    return [(at * scale, name) for at, name in _GESTURES_60S]


def synthetic_track(seconds: float) -> AmplitudeTrack:
    """Feste Lautstärkekurve für reproduzierbare Lippen (keine Audiodatei)."""
    count = max(1, round(seconds * 1000 / _BUCKET_MS))
    samples = []
    for i in range(count):
        t = i * _BUCKET_MS / 1000
        pause = (t % 2.0) > 1.7
        samples.append(0.0 if pause else abs(math.sin(2 * math.pi * 4 * t)))
    return AmplitudeTrack(samples=samples, duration_ms=count * _BUCKET_MS)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank-Perzentil (``q`` 0–100); leere Liste → 0."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


@dataclass(frozen=True)
class BenchmarkReport:
    """Ergebnis eines Messlaufs (alle Zeiten in ms bzw. s)."""

    mode: str
    commit: str
    manifest_version: str | None
    width: int
    height: int
    rotation: int
    fullscreen: bool
    driver: str
    crossfade_scope: str
    fps_cap: int
    seed: int
    warmup_s: float
    duration_s: float
    scene: str
    audio_source: str
    frames: int
    effective_fps: float
    interval_mean_ms: float
    interval_p95_ms: float
    interval_max_ms: float
    interval_overruns: int
    composition_mean_ms: float
    composition_p95_ms: float
    composition_max_ms: float
    composition_overruns: int
    budget_ms: float
    rig_frames: int | None = None
    fallback_frames: int | None = None
    arm_frames: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def lines(self) -> list[str]:
        """Kompakte Textfassung für Log und Konsole."""
        rig = (
            f", Rig-Frames {self.rig_frames}, Rückfall-Frames {self.fallback_frames}"
            if self.rig_frames is not None
            else ""
        )
        if self.arm_frames is not None:
            rig += f", Arm-Frames {self.arm_frames}"
        return [
            f"Modus {self.mode} @ {self.commit}"
            + (f", Manifest {self.manifest_version}" if self.manifest_version else ""),
            f"{self.width}x{self.height}, rotation {self.rotation}, "
            f"fullscreen {self.fullscreen}, Treiber {self.driver}, "
            f"Scope {self.crossfade_scope}, Cap {self.fps_cap} FPS, Seed {self.seed}",
            f"{self.frames} Frames in {self.duration_s:.2f} s = "
            f"{self.effective_fps:.2f} FPS{rig}",
            f"Intervall mittel {self.interval_mean_ms:.2f} / p95 "
            f"{self.interval_p95_ms:.2f} / max {self.interval_max_ms:.2f} ms, "
            f"über Budget: {self.interval_overruns}",
            f"Komposition mittel {self.composition_mean_ms:.2f} / p95 "
            f"{self.composition_p95_ms:.2f} / max {self.composition_max_ms:.2f} ms, "
            f"über {self.budget_ms:.2f} ms: {self.composition_overruns}",
        ]


class FrameProbe:
    """Misst am Present des Renderers (nach Rotation, inklusive flip und tick).

    Ersetzt ``renderer._present`` auf der Instanz. ``start_frame`` markiert den
    Frame-Beginn; die Kompositionszeit reicht von dort bis zum Present.
    """

    def __init__(
        self, renderer: LayeredSpriteRenderer, clock: Callable[[], float]
    ) -> None:
        self._clock = clock
        self._original = renderer._present
        renderer._present = self._present  # type: ignore[method-assign]
        self.recording = False
        self._frame_start: float | None = None
        self._last_present: float | None = None
        self.intervals_ms: list[float] = []
        self.compositions_ms: list[float] = []

    def start_frame(self) -> None:
        self._frame_start = self._clock()

    def start_recording(self) -> None:
        self.recording = True
        self._last_present = None

    def _present(self) -> None:
        before = self._clock()
        self._original()
        after = self._clock()
        if not self.recording:
            return
        if self._frame_start is not None:
            self.compositions_ms.append((before - self._frame_start) * 1000)
        if self._last_present is not None:
            self.intervals_ms.append((after - self._last_present) * 1000)
        self._last_present = after


def current_commit() -> str:
    """Kurzer Git-Commit des Checkouts oder ``unbekannt``."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "unbekannt"
    return result.stdout.strip() or "unbekannt"


def run_display_benchmark(
    *,
    rig: bool,
    arm: bool = False,
    width: int,
    height: int,
    fullscreen: bool,
    rotation: int,
    crossfade_scope: CrossfadeScope = CrossfadeScope.FULL,
    duration_s: float = DEFAULT_DURATION_S,
    warmup_s: float = DEFAULT_WARMUP_S,
    seed: int = DEFAULT_SEED,
    assets_dir: Path | None = None,
    renderer_factory: Callable[[], LayeredSpriteRenderer] | None = None,
) -> BenchmarkReport:
    """Spielt die Szene über den echten Ausgabepfad ab und misst.

    Args:
        rig: ``True`` → RigRenderer (wie ``--rig-v2``), sonst Bestand.
        arm: Bewegliche Arme (wie ``--rig-arm``, impliziert ``rig``); die Szene
            winkt dann zu festen Zeiten.
        renderer_factory: Nur für Tests; ersetzt den Renderer-Aufbau.

    Returns:
        Der :class:`BenchmarkReport` des Messfensters (ohne Aufwärmphase).
    """
    import pygame

    from elder_berry.robot.rpi5_avatar import build_controller

    if renderer_factory is not None:
        renderer = renderer_factory()
    elif rig or arm:
        from elder_berry.avatar.rig_renderer import RigRenderer

        renderer = RigRenderer(
            assets_dir=assets_dir, crossfade_scope=crossfade_scope, arm=arm
        )
    else:
        renderer = LayeredSpriteRenderer(
            assets_dir=assets_dir, crossfade_scope=crossfade_scope
        )
    renderer.initialize(
        width=width, height=height, fullscreen=fullscreen, rotation=rotation
    )
    try:
        controller = build_controller(renderer, rng=random.Random(seed))
        controller.set_emotion("neutral")
        probe = FrameProbe(renderer, time.perf_counter)
        manifest_version = _manifest_version(renderer)
        if manifest_version is None and (rig or arm):
            logger.warning("Rig-Modus angefordert, aber V2-Rig nicht geladen")
        if arm and not getattr(renderer, "arm_active", False):
            logger.warning("Arme angefordert, aber nicht aktiv (Manifest ohne arms?)")

        def frame() -> None:
            probe.start_frame()
            now = time.monotonic()
            renderer.update(
                transition=controller.current_transition(now),
                speaking_mouth=controller.current_speaking_mouth(now),
                idle_blink=controller.current_idle_blink(now),
            )

        warm_end = time.monotonic() + warmup_s
        while time.monotonic() < warm_end and renderer.is_running():
            frame()

        rig_start = getattr(renderer, "rig_frames", None)
        fallback_start = getattr(renderer, "fallback_frames", None)
        arm_start = getattr(renderer, "arm_frames", None) if arm else None
        gestures = gesture_times(duration_s) if arm else []
        next_gesture = 0
        events = scene_events(duration_s)
        speak_seconds = events[2][0] - events[1][0]
        track = synthetic_track(speak_seconds)
        probe.start_recording()
        start = time.monotonic()
        next_event = 0
        while renderer.is_running():
            elapsed = time.monotonic() - start
            if elapsed >= duration_s:
                break
            while next_event < len(events) and events[next_event][0] <= elapsed:
                _, emotion, speaking = events[next_event]
                if emotion is not None:
                    controller.set_emotion(emotion)
                if speaking is True:
                    controller.set_speaking(True, audio_meta=track)
                elif speaking is False:
                    controller.set_speaking(False)
                next_event += 1
            while next_gesture < len(gestures) and gestures[next_gesture][0] <= elapsed:
                renderer.start_gesture(gestures[next_gesture][1])  # type: ignore[attr-defined]
                next_gesture += 1
            frame()
        measured = time.monotonic() - start
        driver = pygame.display.get_driver() if pygame.display.get_init() else "-"
    finally:
        renderer.shutdown()

    frames = len(probe.compositions_ms)
    intervals = probe.intervals_ms
    compositions = probe.compositions_ms
    report = BenchmarkReport(
        mode="rig-v2-arm" if arm else ("rig-v2" if rig else "bestand"),
        commit=current_commit(),
        manifest_version=manifest_version,
        width=width,
        height=height,
        rotation=rotation,
        fullscreen=fullscreen,
        driver=driver,
        crossfade_scope=crossfade_scope.value,
        fps_cap=FPS,
        seed=seed,
        warmup_s=warmup_s,
        duration_s=round(measured, 3),
        scene=SCENE_DESCRIPTION + ("; " + GESTURE_DESCRIPTION if arm else ""),
        audio_source=AUDIO_SOURCE,
        frames=frames,
        effective_fps=round(frames / measured, 2) if measured > 0 else 0.0,
        interval_mean_ms=_mean(intervals),
        interval_p95_ms=round(percentile(intervals, 95), 2),
        interval_max_ms=round(max(intervals, default=0.0), 2),
        interval_overruns=sum(
            i > FRAME_BUDGET_MS * INTERVAL_OVERRUN_FACTOR for i in intervals
        ),
        composition_mean_ms=_mean(compositions),
        composition_p95_ms=round(percentile(compositions, 95), 2),
        composition_max_ms=round(max(compositions, default=0.0), 2),
        composition_overruns=sum(c > FRAME_BUDGET_MS for c in compositions),
        budget_ms=round(FRAME_BUDGET_MS, 2),
        rig_frames=(
            renderer.rig_frames - rig_start  # type: ignore[attr-defined]
            if rig_start is not None
            else None
        ),
        fallback_frames=(
            renderer.fallback_frames - fallback_start  # type: ignore[attr-defined]
            if fallback_start is not None
            else None
        ),
        arm_frames=(
            renderer.arm_frames - arm_start  # type: ignore[attr-defined]
            if arm_start is not None
            else None
        ),
    )
    for line in report.lines():
        logger.info("Display-Messung: %s", line)
    return report


def write_report(report: BenchmarkReport, path: Path) -> None:
    """Schreibt den Bericht als JSON (UTF-8)."""
    path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def _manifest_version(renderer: LayeredSpriteRenderer) -> str | None:
    scene = getattr(renderer, "_scene", None)
    return scene.manifest.version if scene is not None else None
