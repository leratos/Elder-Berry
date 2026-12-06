"""PortraitMode -- Inhaltsmodus Grusel-Portrait (Phase 111, E5, §4.2/§4.4).

Verbindet :class:`PortraitStateMachine` (Logik), :class:`PortraitWorker`
(Aufnahme und Generierung im Thread), den Naeherungssensor und die textfreie
:class:`HouseAnimation`. Zeichnet nur auf die logische 1280x720-Flaeche;
das Drehen aufs Panel macht ``OrientedDisplay``.

Render-Last: Standbilder (Leerlauf, gehaltenes Portraet) werden einmal
vorbereitet und nur bei Aenderung gezeichnet. Animierte Phasen
(Variante, Wartefolge, Enthuellung, Rueckfall, Ueberblendung) melden
``is_animating`` -- die App rendert dann mit voller Bildrate und loggt die
FPS (Pruefgroesse am Pi).

Watchdog: Laeuft ein Zyklus laenger als ``timeout_s + watchdog_grace_s``
(z.B. haengender Kamera-Job trotz #1772-Flush), meldet der Modus
``wants_exit``.
Der Prozess endet, systemd startet ihn neu (``Restart=always``) und die
Kamera wird freigegeben. Ohne Unit (Handstart) endet das Programm.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path

import pygame

from elder_berry.avatar.attention import AttentionProvider, AttentionState
from elder_berry.room_display.content_mode import ContentMode
from elder_berry.room_display.oriented_display import OrientedDisplay, fit_into
from elder_berry.room_display.portrait.house_animation import (
    DEFAULT_ASSETS_DIR,
    SIZE,
    HouseAnimation,
)
from elder_berry.room_display.portrait.house_timeline import REVEAL_S
from elder_berry.room_display.portrait.portrait_state_machine import (
    FallbackReason,
    PortraitPhase,
    PortraitStateMachine,
)
from elder_berry.room_display.portrait.portrait_worker import (
    PortraitWorker,
    WorkerEvent,
    WorkerEventKind,
)

logger = logging.getLogger(__name__)

_ANIMATED = frozenset(
    {
        PortraitPhase.IDLE_VARIANT,
        PortraitPhase.CAPTURE,
        PortraitPhase.GENERATING,
        PortraitPhase.FALLBACK,
        PortraitPhase.COOLDOWN,
    }
)


class PortraitMode(ContentMode):
    """Silvester-Ablauf am Rahmen.

    Args:
        machine: Zustandsmaschine.
        worker: Hintergrund-Zyklen.
        attention: Naeherungssensor; ``None`` = kein Sensor (reines Gemaelde).
        timeout_s: Zeitlimit der Zustandsmaschine (fuer den Watchdog).
        idle_variant_s: Dauer der Leerlauf-Variante.
        assets_dir: Landhaus-Assets.
        watchdog_grace_s: Spielraum ueber ``timeout_s`` hinaus.
        clock: Monotone Zeitquelle.
    """

    def __init__(
        self,
        machine: PortraitStateMachine,
        worker: PortraitWorker,
        attention: AttentionProvider | None,
        *,
        timeout_s: float,
        idle_variant_s: float,
        assets_dir: Path = DEFAULT_ASSETS_DIR,
        watchdog_grace_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._machine = machine
        self._worker = worker
        self._attention = attention
        self._timeout_s = timeout_s
        self._variant_s = idle_variant_s
        self._assets_dir = assets_dir
        self._grace = watchdog_grace_s
        self._clock = clock
        self._display: OrientedDisplay | None = None
        self._house: HouseAnimation | None = None
        self._canvas: pygame.Surface | None = None
        self._landscape: pygame.Surface | None = None
        self._portrait_logical: pygame.Surface | None = None
        self._portrait_prepared: pygame.Surface | None = None
        self._now = 0.0
        self._last_phase: PortraitPhase | None = None
        self._exit = False
        self.cycles = 0
        self.reveals = 0
        self.fallbacks: dict[FallbackReason, int] = {}

    # ------------------------------------------------------------------
    # ContentMode
    # ------------------------------------------------------------------

    def on_enter(self, display: OrientedDisplay) -> None:
        self._display = display
        self._house = HouseAnimation(self._assets_dir)
        self._canvas = pygame.Surface(SIZE).convert()
        self._landscape = display.prepare(self._house.landscape)
        if self._attention is None:
            logger.warning(
                "Portrait ohne Naeherungssensor: reines Gemaelde, keine Ausloesung."
            )
        if not self._worker.available:
            logger.warning(
                "Portrait ohne Kamera oder Generator: Ausloesungen enden im Rueckfall "
                "ohne Aufnahme und ohne API-Aufruf."
            )
        logger.info("Portrait-Modus bereit (Landhaus, textfrei).")

    def update(self, now: float) -> bool:
        self._now = now
        machine = self._machine
        for event in self._worker.poll():
            self._handle(now, event)
        attention = (
            self._attention.current() if self._attention else AttentionState.UNKNOWN
        )
        if machine.tick(now, attention, worker_busy=self._worker.busy):
            self._trigger(now)
        if (
            machine.phase is PortraitPhase.FALLBACK
            and machine.fallback_reason is FallbackReason.TIMEOUT
        ):
            self._worker.cancel(machine.cycle)
        self._watchdog()
        phase = machine.phase
        changed = phase is not self._last_phase
        if changed:
            self._on_phase(phase)
            self._last_phase = phase
        return changed or self.is_animating()

    def render(self, display: OrientedDisplay) -> None:
        house, canvas, landscape = self._house, self._canvas, self._landscape
        if house is None or canvas is None or landscape is None:
            return
        machine, now = self._machine, self._now
        phase = machine.phase
        if phase is PortraitPhase.IDLE:
            display.show(landscape)
            return
        if phase is PortraitPhase.IDLE_VARIANT:
            house.idle_variant(canvas, now - machine.phase_at, self._variant_s)
        elif phase in (PortraitPhase.CAPTURE, PortraitPhase.GENERATING):
            house.waiting(canvas, machine.timeline.house_time(now))
        elif phase is PortraitPhase.FALLBACK:
            fallback_at = (
                machine.fallback_at if machine.fallback_at is not None else now
            )
            house.fallback(canvas, machine.fallback_house_time, now - fallback_at)
        elif phase is PortraitPhase.REVEAL:
            door_at = machine.timeline.door_at or machine.phase_at
            elapsed = now - door_at
            if elapsed >= REVEAL_S and self._portrait_prepared is not None:
                display.show(self._portrait_prepared)
                return
            if self._portrait_logical is None:
                display.show(landscape)
                return
            house.reveal(
                canvas,
                machine.timeline.house_time(door_at),
                elapsed,
                self._portrait_logical,
            )
        elif phase is PortraitPhase.COOLDOWN:
            if self._portrait_prepared is None:
                display.show(landscape)
                return
            progress = (now - machine.phase_at) / max(0.01, self._cooldown_s())
            display.blend(self._portrait_prepared, landscape, progress)
            return
        display.show_dynamic(canvas)

    def on_exit(self) -> None:
        self._worker.cancel(self._machine.cycle)
        self._worker.stop()
        self._release_portrait()
        logger.info(
            "Portrait-Modus beendet: %d Zyklen, %d Enthuellungen, Rueckfaelle %s",
            self.cycles,
            self.reveals,
            {reason.value: n for reason, n in self.fallbacks.items()},
        )

    def is_animating(self) -> bool:
        phase = self._machine.phase
        if phase in _ANIMATED:
            return True
        if phase is PortraitPhase.REVEAL:
            door_at = self._machine.timeline.door_at or self._machine.phase_at
            return self._now - door_at < REVEAL_S
        return False

    def wants_exit(self) -> bool:
        return self._exit

    # ------------------------------------------------------------------
    # intern
    # ------------------------------------------------------------------

    def _cooldown_s(self) -> float:
        return self._machine.timings.cooldown_s

    def _trigger(self, now: float) -> None:
        machine = self._machine
        reason = machine.trigger(now, unavailable=not self._worker.available)
        self.cycles += 1
        if reason is not None:
            logger.info(
                "Ausloesung %d: Rueckfall ohne Aufnahme (%s).",
                machine.cycle,
                reason.value,
            )
            return
        logger.info("Ausloesung %d: Blitz und Aufnahme.", machine.cycle)
        if self._house is not None:
            self._house.reset()
        self._worker.start(machine.cycle, flash_at=now)

    def _handle(self, now: float, event: WorkerEvent) -> None:
        machine = self._machine
        if event.kind is WorkerEventKind.CAPTURED:
            machine.on_captured(now, event.cycle)
            return
        if event.kind is WorkerEventKind.FAILURE:
            reason = event.reason or FallbackReason.ERROR
            if machine.on_failure(now, event.cycle, reason):
                logger.info("Zyklus %d: Rueckfall (%s).", event.cycle, reason.value)
            return
        accepted = event.painting is not None and machine.on_painting(now, event.cycle)
        if not accepted:
            event.painting = None
            return
        trigger_at = machine.trigger_at if machine.trigger_at is not None else now
        logger.info(
            "Zyklus %d: Portraet nach %.1f s (Szene %s).",
            event.cycle,
            now - trigger_at,
            event.scene_id,
        )
        self._set_portrait(event.painting)
        event.painting = None

    def _set_portrait(self, painting: pygame.Surface) -> None:
        logical = fit_into(painting, SIZE)
        if pygame.display.get_surface() is not None:
            logical = logical.convert()
        self._portrait_logical = logical
        self._portrait_prepared = None  # wird beim Eintritt in REVEAL vorbereitet

    def _release_portrait(self) -> None:
        self._portrait_logical = None
        self._portrait_prepared = None

    def _on_phase(self, phase: PortraitPhase) -> None:
        if phase is PortraitPhase.REVEAL:
            self.reveals += 1
            if self._portrait_logical is not None and self._display is not None:
                self._portrait_prepared = self._display.prepare(self._portrait_logical)
        elif phase is PortraitPhase.FALLBACK:
            reason = self._machine.fallback_reason or FallbackReason.ERROR
            self.fallbacks[reason] = self.fallbacks.get(reason, 0) + 1
            self._release_portrait()
        elif phase in (PortraitPhase.IDLE, PortraitPhase.IDLE_VARIANT):
            self._release_portrait()

    def _watchdog(self) -> None:
        busy_for = self._worker.busy_for()  # Uhr des Workers, nicht die der App
        if busy_for > self._timeout_s + self._grace and not self._exit:
            logger.error(
                "Portrait-Zyklus haengt seit %.0f s (Grenze %.0f s) -- Neustart noetig, "
                "Raumdisplay beendet sich (systemd startet neu).",
                busy_for,
                self._timeout_s + self._grace,
            )
            self._exit = True
