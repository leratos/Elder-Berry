"""RigRenderer – Opt-in-Renderer mit Saleria-V2-Kopf-Rig (M3, elder-berry#1657).

Unterklasse des :class:`LayeredSpriteRenderer`: Emotion, Crossfade-Timing,
Lip-Sync-Auswahl (Driver oder Inline-Random), Idle/Blink-Overrides und Atmung
laufen unverändert über den Bestand und kommen als :class:`RenderPlan` an.
Dieser Renderer entscheidet pro Frame nur, **wie** ein Plan gezeichnet wird:

- Hat der Plan einen passenden V2-Layersatz (Augenpaar und Mund als V2-Ebene,
  kein Effekt), zeichnet die :class:`~elder_berry.avatar.rig_scene.RigScene` die
  Figur mit geneigtem Kopf. V2 hat einen gemeinsamen Körper für alle Emotionen
  (``body_key`` des Manifests, Entscheidung #1666): ``plan.body`` wird im Rig
  ignoriert, solange ``rig_body_keys`` nicht ausdrücklich gesetzt ist.
  ``plan.y_offset`` (Atmung) verschiebt den kompletten Verbund.
- Sonst geht der **gesamte** Zustand an den bisherigen Renderer. Alte und neue
  Ebenen werden nie in einem Frame gemischt; ein Crossfade läuft nur dann im
  Rig, wenn beide Pläne V2-fähig sind.

Der Kopfwinkel kommt aus dem :class:`HeadTiltDriver` (Automatik + Tasten).

Testtasten im Fenster (nur Sichtprüfung, kein REST): ``E`` schaltet ein festes
Augenpaar, ``M`` einen festen Mund aus dem Manifest durch, ``X`` gibt beides
wieder an Blink/Idle/Lip-Sync zurück. Der feste Ausdruck gilt nur für Zustände,
die das Rig zeichnet; andere Emotionen zeigt weiter der Bestand.
``render_to_file`` (Selfie) bleibt beim Bestandspfad.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path

from elder_berry.avatar.head_tilt import HeadTiltDriver
from elder_berry.avatar.idle_policy import IdleBlinkOverrides
from elder_berry.avatar.layered_renderer import (
    BG_COLOR,
    CrossfadeScope,
    LayeredSpriteRenderer,
)
from elder_berry.avatar.render_plan import OPAQUE_ALPHA, RenderPlan, TransitionState
from elder_berry.avatar.rig_scene import (
    DEFAULT_RIG_DIR,
    RigAssetError,
    RigManifest,
    RigScene,
    fit_size,
)

try:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
except ImportError:
    pygame = None  # type: ignore[assignment, unused-ignore]

logger = logging.getLogger(__name__)


class RigRenderer(LayeredSpriteRenderer):
    """Layered-Renderer mit V2-Kopf-Rig für unterstützte Zustände."""

    def __init__(
        self,
        assets_dir: Path | None = None,
        crossfade_scope: CrossfadeScope = CrossfadeScope.FULL,
        *,
        rig_dir: Path = DEFAULT_RIG_DIR,
        head_tilt: HeadTiltDriver | None = None,
        rig_body_keys: Collection[str] | None = None,
    ) -> None:
        super().__init__(assets_dir=assets_dir, crossfade_scope=crossfade_scope)
        self._rig_dir = rig_dir
        # None → jeder Body-Key; V2 zeichnet den gemeinsamen Körper (#1666).
        self._rig_body_keys = (
            frozenset(rig_body_keys) if rig_body_keys is not None else None
        )
        self._scene: RigScene | None = None
        self._head_tilt = head_tilt or HeadTiltDriver()
        self._head_angle = 0.0
        # Während eines im Rig gerenderten Crossfades zeichnet _blit_plan_to
        # über die Szene statt über die Bestands-Komponenten.
        self._rig_blend_active = False
        # Letzter Darstellungsweg (True = Rig) – nur für Wechsel-Logging.
        self._last_rig_mode: bool | None = None
        # Testtasten E/M: fest gewähltes Augenpaar/Mund (Index ins Manifest).
        self._eye_override: int | None = None
        self._mouth_override: int | None = None

    # -- Setup ----------------------------------------------------------------

    def initialize(
        self,
        width: int = 512,
        height: int = 1024,
        fullscreen: bool = False,
        rotation: int = 0,
    ) -> None:
        super().initialize(
            width=width, height=height, fullscreen=fullscreen, rotation=rotation
        )
        self.load_rig()

    def load_rig(self) -> bool:
        """Lädt die Rig-Szene passend zur Fenstergröße.

        Bei fehlerhaften Assets bleibt der Renderer vollständig im Bestandspfad
        (ERROR-Log), statt die Anzeige zu beenden.

        Returns:
            ``True``, wenn das Rig aktiv ist.
        """
        try:
            manifest = RigManifest.load(self._rig_dir)
            output = fit_size(manifest.canvas, (self._width, self._height))
            self._scene = RigScene(manifest, output)
        except (RigAssetError, RuntimeError) as exc:
            self._scene = None
            logger.error("V2-Rig nicht geladen, nur Bestandsrenderer: %s", exc)
            return False
        logger.info(
            "V2-Rig geladen: %s (%dx%d)",
            self._scene.manifest.version,
            *self._scene.size,
        )
        return True

    @property
    def component_keys(self) -> Collection[str]:
        """Bestands-Komponenten plus V2-Gesichtsebenen.

        Die IdleBehaviorPolicy und der Lip-Sync-Guard filtern Keys, die der
        Renderer nicht kennt. Ohne die V2-Keys würde eine nur in V2 vorhandene
        Ebene (z.B. ``eye_*_glance_left_open``) nie ausgewählt.
        """
        keys = set(super().component_keys)
        if self._scene is not None:
            manifest = self._scene.manifest
            keys.update(key for pair in manifest.eye_pairs for key in pair)
            keys.update(manifest.mouth_keys)
        return keys

    @property
    def head_angle(self) -> float:
        """Zuletzt verwendeter Kopfwinkel in Grad."""
        return self._head_angle

    @property
    def head_tilt(self) -> HeadTiltDriver:
        return self._head_tilt

    def supports(self, plan: RenderPlan) -> bool:
        """``True``, wenn der Plan vollständig mit V2-Ebenen darstellbar ist."""
        return (
            self._scene is not None
            and plan.effect is None
            and (self._rig_body_keys is None or plan.body in self._rig_body_keys)
            and self._scene.supports((plan.eye_left, plan.eye_right), plan.mouth)
        )

    # -- Frame ----------------------------------------------------------------

    def update(
        self,
        transition: TransitionState | None = None,
        speaking_mouth: str | None = None,
        idle_blink: IdleBlinkOverrides | None = None,
    ) -> None:
        self._head_angle = self._head_tilt.angle_at(time.monotonic())
        super().update(
            transition=transition,
            speaking_mouth=speaking_mouth,
            idle_blink=idle_blink,
        )

    def _pump_events(self) -> bool:
        """Wie der Bestand, zusätzlich Tasten für Kopfneigung und festen Ausdruck."""
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self._running = False
                return False
            if event.type == pygame.KEYDOWN:
                self._handle_key(event.key)
        return True

    def _handle_key(self, key: int) -> None:
        if key == pygame.K_LEFT:
            self._head_tilt.nudge(-1)
        elif key == pygame.K_RIGHT:
            self._head_tilt.nudge(1)
        elif key in (pygame.K_0, pygame.K_KP0):
            self._head_tilt.reset()
        elif key == pygame.K_a:
            self._head_tilt.toggle_auto()
        elif key == pygame.K_e:
            self.cycle_eyes()
        elif key == pygame.K_m:
            self.cycle_mouth()
        elif key == pygame.K_x:
            self.clear_face_override()

    # -- Testtasten: fester Ausdruck -------------------------------------------

    def cycle_eyes(self) -> None:
        """Nächstes Augenpaar aus dem Manifest fest anzeigen (danach Automatik)."""
        if self._scene is None:
            return
        pairs = self._scene.manifest.eye_pairs
        self._eye_override = _next_index(self._eye_override, len(pairs))
        self._log_face_override()

    def cycle_mouth(self) -> None:
        """Nächsten Mund aus dem Manifest fest anzeigen (danach Automatik)."""
        if self._scene is None:
            return
        mouths = self._scene.manifest.mouth_keys
        self._mouth_override = _next_index(self._mouth_override, len(mouths))
        self._log_face_override()

    def clear_face_override(self) -> None:
        """Augen und Mund wieder automatisch (Blink/Idle/Lip-Sync)."""
        self._eye_override = None
        self._mouth_override = None
        self._log_face_override()

    def _log_face_override(self) -> None:
        eyes, mouth = self._override_keys()
        logger.info(
            "Fester Ausdruck: augen=%s, mund=%s",
            "/".join(eyes) if eyes else "automatisch",
            mouth or "automatisch",
        )

    def _override_keys(self) -> tuple[tuple[str, str] | None, str | None]:
        if self._scene is None:
            return None, None
        manifest = self._scene.manifest
        eyes = (
            manifest.eye_pairs[self._eye_override]
            if self._eye_override is not None
            else None
        )
        mouth = (
            manifest.mouth_keys[self._mouth_override]
            if self._mouth_override is not None
            else None
        )
        return eyes, mouth

    def _with_face_override(self, plan: RenderPlan) -> RenderPlan:
        """Legt den per Taste gewählten Ausdruck auf einen Plan."""
        eyes, mouth = self._override_keys()
        if eyes is None and mouth is None:
            return plan
        return replace(
            plan,
            eye_left=eyes[0] if eyes else plan.eye_left,
            eye_right=eyes[1] if eyes else plan.eye_right,
            mouth=mouth or plan.mouth,
        )

    def _rig_plan(self, plan: RenderPlan) -> RenderPlan | None:
        """Plan mit festem Ausdruck, falls das Rig ihn zeichnen kann, sonst None."""
        candidate = self._with_face_override(plan)
        return candidate if self.supports(candidate) else None

    def render(self, plan: RenderPlan) -> None:
        if self._screen is None:
            return
        rig_plan = self._rig_plan(plan)
        if rig_plan is None:
            self._note_mode(False, plan)
            super().render(plan)
            return
        plan = rig_plan
        self._note_mode(True, plan)
        self._screen.fill(BG_COLOR)
        self._draw_rig(self._screen, plan)
        if plan.alpha < OPAQUE_ALPHA:
            # Fade-from-Black wie im Bestand: auf Schwarz entspricht das dem
            # Überblenden der flachgeklopften Figur mit alpha/255.
            weight = max(0, plan.alpha)
            self._screen.fill(
                (weight, weight, weight), special_flags=pygame.BLEND_RGB_MULT
            )
        self._finish_frame()

    def _composite_crossfade_to_screen(
        self, old_plan: RenderPlan, new_plan: RenderPlan, full_blend: bool = False
    ) -> None:
        rig_old = self._rig_plan(old_plan)
        rig_new = self._rig_plan(new_plan)
        if rig_old is None or rig_new is None:
            self._note_mode(False, new_plan)
            super()._composite_crossfade_to_screen(old_plan, new_plan, full_blend)
            return
        old_plan, new_plan = rig_old, rig_new
        self._note_mode(True, new_plan)
        # Im Rig immer der volle Cross-Dissolve: MOUTH_ONLY würde einen
        # Bestands-Mund über das Rig legen.
        self._rig_blend_active = True
        try:
            self._composite_full(old_plan, new_plan)
        finally:
            self._rig_blend_active = False
        self._apply_rotation()

    def _blit_plan_to(self, target: pygame.Surface, plan: RenderPlan) -> None:
        if self._rig_blend_active:
            self._draw_rig(target, plan)
        else:
            super()._blit_plan_to(target, plan)

    def _draw_rig(self, target: pygame.Surface, plan: RenderPlan) -> None:
        """Zeichnet die Figur auf ein schwarz gefülltes, opakes Ziel."""
        assert self._scene is not None  # nur nach supports() aufgerufen
        sw, sh = self._scene.size
        x = (self._width - sw) // 2
        y = (self._height - sh) // 2 + plan.y_offset
        self._scene.draw(
            target,
            (x, y),
            self._head_angle,
            (plan.eye_left, plan.eye_right),
            plan.mouth,
        )

    def _note_mode(self, rig: bool, plan: RenderPlan) -> None:
        """Loggt Wechsel zwischen Rig und Bestandspfad (nicht pro Frame)."""
        if rig == self._last_rig_mode:
            return
        self._last_rig_mode = rig
        if rig:
            logger.info("Avatar-Darstellung: V2-Rig")
        else:
            logger.info(
                "Avatar-Darstellung: Bestandsrenderer (body=%s, augen=%s/%s, "
                "mund=%s, effekt=%s)",
                plan.body,
                plan.eye_left,
                plan.eye_right,
                plan.mouth,
                plan.effect,
            )


def _next_index(current: int | None, count: int) -> int | None:
    """Zyklus None → 0 → … → count-1 → None (None = automatisch)."""
    if count == 0:
        return None
    if current is None:
        return 0
    return current + 1 if current + 1 < count else None
