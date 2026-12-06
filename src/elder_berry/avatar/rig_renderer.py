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

Brauen (#1696): Die Grundpose kommt aus ``plan.brow_pose`` (Emotion), eine
Idle-Pose (``plan.idle_brows``) ersetzt sie; ``brow_raise`` hebt nur die rechte
Braue (Bildansicht) mit einer sin²-Hüllkurve über 1,4 s. Beim Emotionswechsel
gleiten die Brauen mit dem Crossfade-Fortschritt, statt überblendet zu werden.

Testtasten im Fenster (nur Sichtprüfung, kein REST): ``E`` schaltet ein festes
Augenpaar, ``M`` einen festen Mund, ``B`` eine feste Brauen-Pose aus dem
Manifest durch, ``X`` gibt alles wieder an Emotion/Blink/Idle/Lip-Sync zurück.
``R``/``L`` heben kurz die rechte/linke Braue. Der feste Ausdruck gilt nur für
Zustände, die das Rig zeichnet; andere Emotionen zeigt weiter der Bestand.
Bewegliche Arme (M4, #1732/#1740, Opt-in ``arm=True`` bzw. ``--rig-arm``): Alle
Ketten des Manifests (rechter und linker Bildarm) ruhen in der Grundhaltung.
:meth:`start_gesture` spielt eine Geste aus dem Manifest ab (Taste ``W`` rechts,
``Q`` links, Leertaste beide, oder ``POST /avatar/gesture``), je Kette
unabhängig; :meth:`set_arm_posture` lässt Ketten in eine Haltung gleiten (Taste
``P`` schaltet die Haltungen durch). Kopfneigung, Blinzeln, Lip-Sync und
Emotion laufen dabei unverändert weiter. Eine Geste auf einer Kette mit
laufender Geste wird ignoriert. Ist alles zur Ruhe gekommen, backt die Szene
die Haltung in den Hintergrund (:meth:`RigScene.bake_arms`). Zeichnet ein Frame
der Bestand, läuft die Gestenuhr weiter (die Arme sind dort nicht sichtbar).

``render_to_file`` bleibt der Bestandspfad; das Selfie über V2 läuft über
:func:`elder_berry.avatar.selfie.render_selfie` (#1704).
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
from elder_berry.avatar.rig_arm import REST_POSE
from elder_berry.avatar.rig_arm_driver import ArmDriver
from elder_berry.avatar.rig_arm_gesture import GESTURE_WAVE
from elder_berry.avatar.rig_arm_pose import ArmPose
from elder_berry.avatar.rig_brows import (
    BROW_RAISE_POSE,
    BrowPose,
    BrowSet,
    BrowSpec,
    lerp_set,
    mirrored,
    raise_strength,
)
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

# Löst die Geste jeder Kette gemeinsam aus (kein Manifest-Name).
GESTURE_ALL = "wave_both"
GESTURE_WAVE_LEFT = "wave_left"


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
        arm: bool = False,
    ) -> None:
        super().__init__(assets_dir=assets_dir, crossfade_scope=crossfade_scope)
        self._rig_dir = rig_dir
        # M4-Opt-in (#1732): bewegliche Arme aus dem arms-Abschnitt.
        self._arm_requested = arm
        # Haltungen/Gesten aller Ketten und Armposen des aktuellen Frames.
        self._arm_driver: ArmDriver | None = None
        self._frame_arms: dict[str, ArmPose] | None = None
        # Frames mit bewegtem Arm (Messmodus: Anteil der Gesten ausweisen).
        self.arm_frames = 0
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
        # Gezeichnete Frames je Weg (Messmodus #1703: Rückfälle ausweisen).
        self.rig_frames = 0
        self.fallback_frames = 0
        # Testtasten E/M/B: fest gewähltes Augenpaar/Mund/Brauen-Pose (Index).
        self._eye_override: int | None = None
        self._mouth_override: int | None = None
        self._brow_override: int | None = None
        # Brauenheber: Startzeit des Idle-Hebers bzw. des per Taste ausgelösten
        # (mit Seite). Brauen des aktuellen Frames für _draw_rig.
        self._idle_raise_started: float | None = None
        self._key_raise: tuple[str, float] | None = None
        self._frame_brows: BrowSet | None = None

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
            arm = self._arm_requested and manifest.arms is not None
            if self._arm_requested and not arm:
                logger.warning(
                    "Bewegliche Arme angefordert, Manifest %s hat keinen "
                    "arms-Abschnitt -- Kopf-Rig ohne Arm",
                    manifest.version,
                )
            self._scene = RigScene(manifest, output, arm=arm)
        except (RigAssetError, RuntimeError) as exc:
            self._scene = None
            self._arm_driver = None
            logger.error("V2-Rig nicht geladen, nur Bestandsrenderer: %s", exc)
            return False
        arms = self._scene.manifest.arms if self._scene.has_arm else None
        self._arm_driver = ArmDriver(arms) if arms is not None else None
        logger.info(
            "V2-Rig geladen: %s (%dx%d)%s",
            self._scene.manifest.version,
            *self._scene.size,
            f", bewegliche Arme aktiv ({', '.join(arms.chains)})" if arms else "",
        )
        return True

    @property
    def arm_active(self) -> bool:
        """``True``, wenn das Rig mit beweglichen Armen geladen ist."""
        return self._scene is not None and self._scene.has_arm

    @property
    def gesture_active(self) -> bool:
        """``True``, solange eine Geste läuft oder auf ihren Start wartet."""
        driver = self._arm_driver
        return driver is not None and bool(driver.running_gestures(time.monotonic()))

    def start_gesture(self, name: str = GESTURE_WAVE, now: float | None = None) -> bool:
        """Startet eine Geste aus dem Manifest; ``wave_both`` startet alle.

        Returns:
            ``True``, wenn mindestens eine Geste startet; ``False`` ohne Arme,
            bei unbekannter Geste oder wenn ihre Kette schon eine Geste hat.
        """
        driver = self._arm_driver
        if driver is None:
            logger.info("Geste %s ignoriert: keine beweglichen Arme aktiv", name)
            return False
        names = tuple(driver.spec.gestures) if name == GESTURE_ALL else (name,)
        if not any(driver.spec.gesture(n) is not None for n in names):
            logger.warning("Unbekannte Geste: %s", name)
            return False
        now = time.monotonic() if now is None else now
        started = driver.start_gestures(names, now)
        if not started:
            logger.info("Geste %s ignoriert: Kette bewegt sich noch", name)
            return False
        logger.info("Geste gestartet: %s", ", ".join(started))
        return True

    def set_arm_posture(self, name: str, now: float | None = None) -> bool:
        """Lässt die Ketten der Pose ``name`` in ihre Haltung gleiten."""
        driver = self._arm_driver
        if driver is None:
            return False
        now = time.monotonic() if now is None else now
        moved = driver.set_posture(name, now)
        if moved:
            logger.info("Armhaltung: %s", name)
        return moved

    def cycle_arm_posture(self, now: float | None = None) -> None:
        """Nächste Haltung aus dem Manifest (nach der letzten: Ruhe)."""
        driver = self._arm_driver
        if driver is None:
            return
        cycle = (REST_POSE, *driver.spec.postures)
        current = cycle.index(driver.posture) if driver.posture in cycle else 0
        self.set_arm_posture(cycle[(current + 1) % len(cycle)], now)

    def _arm_for_frame(self, now: float) -> dict[str, ArmPose] | None:
        """Armposen aller Ketten; backt sie, sobald alles ruht."""
        driver = self._arm_driver
        if driver is None or self._scene is None:
            return None
        poses = driver.poses_at(now)
        baked = self._scene.baked_arms
        if any(baked.get(name) != pose for name, pose in poses.items()):
            if driver.steady(now):
                self._scene.bake_arms(poses)
            else:
                self.arm_frames += 1
        return poses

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
        elif key == pygame.K_b:
            self.cycle_brows()
        elif key == pygame.K_r:
            self.raise_brow("brow_right")
        elif key == pygame.K_l:
            self.raise_brow("brow_left")
        elif key == pygame.K_x:
            self.clear_face_override()
        elif key == pygame.K_w:
            self.start_gesture(GESTURE_WAVE)
        elif key == pygame.K_q:
            self.start_gesture(GESTURE_WAVE_LEFT)
        elif key == pygame.K_SPACE:
            self.start_gesture(GESTURE_ALL)
        elif key == pygame.K_p:
            self.cycle_arm_posture()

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

    def cycle_brows(self) -> None:
        """Nächste Brauen-Pose aus dem Manifest fest anzeigen (danach Automatik)."""
        spec = self._brow_spec()
        if spec is None:
            return
        self._brow_override = _next_index(self._brow_override, len(spec.poses))
        self._log_face_override()

    def raise_brow(self, side: str, now: float | None = None) -> None:
        """Hebt eine Braue kurz an (``brow_raise``-Werte, links gespiegelt)."""
        self._key_raise = (side, time.monotonic() if now is None else now)

    def clear_face_override(self) -> None:
        """Augen, Mund und Brauen wieder automatisch (Emotion/Blink/Idle/Lip-Sync)."""
        self._eye_override = None
        self._mouth_override = None
        self._brow_override = None
        self._log_face_override()

    def _log_face_override(self) -> None:
        eyes, mouth = self._override_keys()
        logger.info(
            "Fester Ausdruck: augen=%s, mund=%s, brauen=%s",
            "/".join(eyes) if eyes else "automatisch",
            mouth or "automatisch",
            self._brow_override_name() or "automatisch",
        )

    def _brow_spec(self) -> BrowSpec | None:
        return self._scene.manifest.brows if self._scene is not None else None

    def _brow_override_name(self) -> str | None:
        spec = self._brow_spec()
        if spec is None or self._brow_override is None:
            return None
        return list(spec.poses)[self._brow_override]

    # -- Brauen pro Frame -----------------------------------------------------

    def _track_idle_raise(self, idle_brows: str | None, now: float) -> None:
        """Startet die Heber-Hüllkurve mit der steigenden Flanke der Idle-Aktion."""
        if idle_brows == BROW_RAISE_POSE:
            if self._idle_raise_started is None:
                self._idle_raise_started = now
        else:
            self._idle_raise_started = None

    def _brows_for(self, plan: RenderPlan, now: float) -> BrowSet | None:
        """Brauen eines Plans: Emotion, Idle-Pose, Heber und Testtasten."""
        spec = self._brow_spec()
        if spec is None:
            return None
        fixed = self._brow_override_name()
        idle = plan.idle_brows if plan.idle_brows in spec.poses else None
        if fixed is not None:
            brows = spec.pose(fixed)
        elif idle is not None and idle != BROW_RAISE_POSE:
            brows = spec.pose(idle)
        else:
            brows = spec.pose(plan.brow_pose)
        raised = spec.pose(BROW_RAISE_POSE)
        if idle == BROW_RAISE_POSE and fixed is None:
            brows = _apply_raise(
                brows,
                "brow_right",
                raised["brow_right"],
                raise_strength(self._idle_raise_started, now),
            )
        if self._key_raise is not None:
            side, started = self._key_raise
            strength = raise_strength(started, now)
            if strength == 0.0 and now - started >= 1.0:
                self._key_raise = None
            target = (
                raised["brow_right"]
                if side == "brow_right"
                else mirrored(raised["brow_right"])
            )
            if side in brows:
                brows = _apply_raise(brows, side, target, strength)
        return brows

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
        now = time.monotonic()
        self._track_idle_raise(plan.idle_brows, now)
        self._frame_brows = self._brows_for(plan, now)
        self._frame_arms = self._arm_for_frame(now)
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
        # Brauen gleiten mit dem Fortschritt (beide Pläne mit denselben Brauen),
        # statt alte und neue Braue doppelt überblendet zu zeigen.
        now = time.monotonic()
        self._track_idle_raise(new_plan.idle_brows, now)
        old_brows = self._brows_for(old_plan, now)
        new_brows = self._brows_for(new_plan, now)
        self._frame_brows = (
            lerp_set(old_brows, new_brows, new_plan.alpha / OPAQUE_ALPHA)
            if old_brows is not None and new_brows is not None
            else None
        )
        # Die Arme gehören zu keinem Plan: beide Hälften zeigen dieselbe Pose.
        self._frame_arms = self._arm_for_frame(now)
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
            brows=self._frame_brows,
            arms=self._frame_arms,
        )

    def _note_mode(self, rig: bool, plan: RenderPlan) -> None:
        """Zählt den Frame und loggt Wechsel zwischen Rig und Bestandspfad."""
        if rig:
            self.rig_frames += 1
        else:
            self.fallback_frames += 1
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


def _apply_raise(
    brows: BrowSet, side: str, target: BrowPose, strength: float
) -> dict[str, BrowPose]:
    """Zieht eine Braue mit ``strength`` zum Heber; ``max_dy`` bleibt der Basis."""
    result = dict(brows)
    if strength <= 0.0:
        return result
    base = brows[side]
    lifted = base.lerp(target, strength)
    result[side] = replace(lifted, max_dy=base.max_dy)
    return result
