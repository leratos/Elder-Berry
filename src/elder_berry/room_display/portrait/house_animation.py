"""HouseAnimation -- textfreie Landhaus-Wartefolge (Phase 111, E5).

Port von ``hausanimation.py`` aus dem freigegebenen PC-Testpaket
(elder-berry#1757, Freigabe #1766, ZIP-SHA-256 in ``assets/landhaus/
manifest.json``). Zeiten, Ebenen, Easing und Zufallsereignisse sind
unveraendert; geaendert ist nur das Laden: Statt Vollbildern liegen die
Box-Ausschnitte im Repo (``scripts/import_landhaus_assets.py`` prueft, dass
die Ebenen ausserhalb ihrer Box dem Grundgemaelde entsprechen).

Gezeichnet wird auf eine LOGISCHE 1280x720-Flaeche; das Drehen aufs Panel
macht ``OrientedDisplay``. In keinem Zustand wird Text gerendert (A-W1):
Das Modul nutzt weder ``pygame.font`` noch ``pygame.freetype``.

Neu gegenueber dem Paket ist nur :meth:`idle_variant` (Leerlauf-Variante
aus #1745/§4.4: die Gestalt erscheint kurz im oberen Fenster, G1).
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

import pygame

from elder_berry.room_display.portrait.landhaus_assets import LANDHAUS_ASSETS_DIR

from elder_berry.room_display.portrait.house_timeline import (
    FALLBACK_S,
    REVEAL_S,
    THRESHOLD_S,
)

DEFAULT_ASSETS_DIR = LANDHAUS_ASSETS_DIR
SIZE = (1280, 720)
REQUIRED_LAYERS = ("F1", "G1", "G2", "G3", "N1", "T1", "T2", "T3")


def ease(fraction: float) -> float:
    fraction = min(1.0, max(0.0, fraction))
    return fraction * fraction * (3 - 2 * fraction)


def appearance(t: float, start: float, end: float, edge: float = 0.24) -> float:
    return ease((t - start) / edge) * ease((end - t) / edge)


class HouseAnimation:
    """Zeichnet Leerlauf, Wartefolge, Enthuellung und Rueckfall.

    Braucht ein initialisiertes Display (``convert``). Args:
        assets_dir: Verzeichnis mit ``manifest.json``.
        rng: Zufallsquelle fuer die Schwellen-Ereignisse.
    """

    def __init__(
        self, assets_dir: Path = DEFAULT_ASSETS_DIR, rng: random.Random | None = None
    ):
        manifest = json.loads(
            (assets_dir / "manifest.json").read_text(encoding="utf-8")
        )
        files = manifest["files"]
        self.landscape = pygame.image.load(
            assets_dir / files["landscape"]["file"]
        ).convert()
        self.shock = pygame.image.load(assets_dir / files["shock"]["file"]).convert()
        if self.landscape.get_size() != SIZE:
            raise ValueError(
                f"Grundgemaelde hat {self.landscape.get_size()}, erwartet {SIZE}"
            )
        self.parts: dict[str, tuple[pygame.Surface, pygame.Rect]] = {}
        for name in REQUIRED_LAYERS:
            entry = manifest["layers"][name]
            x0, y0, x1, y1 = entry["box"]
            box = pygame.Rect(x0, y0, x1 - x0, y1 - y0)
            source = pygame.image.load(assets_dir / entry["file"])
            if source.get_size() != box.size:
                raise ValueError(
                    f"Ebene {name}: {source.get_size()} passt nicht zu Box {box}"
                )
            surface = source.convert_alpha() if name == "N1" else source.convert()
            self.parts[name] = (surface, box)
        door = self.parts["T3"][1]
        self.closed = self.landscape.subsurface(door).copy()
        self.flash = self._plain((232, 241, 252))
        self.cold = self._plain((11, 28, 54))
        self.glare = self._plain((255, 246, 224))
        self.dark = self._plain((0, 0, 0))
        self.rng = rng or random.Random()
        self.next_event = 0.0
        self.event_at = -10.0
        self.event = ""
        self.reset()

    @staticmethod
    def _plain(color: tuple[int, int, int]) -> pygame.Surface:
        surface = pygame.Surface(SIZE).convert()
        surface.fill(color)
        return surface

    def reset(self) -> None:
        """Vor jedem Zyklus: Zufallsereignisse der Schwelle neu planen."""
        self.next_event = THRESHOLD_S + self.rng.uniform(4.0, 8.0)
        self.event_at = -10.0
        self.event = ""

    @staticmethod
    def lay(
        canvas: pygame.Surface,
        surface: pygame.Surface,
        position: tuple[int, int],
        opacity: float,
    ) -> None:
        if opacity > 0:
            surface.set_alpha(round(255 * min(1.0, opacity)))
            canvas.blit(surface, position)

    def part(self, canvas: pygame.Surface, name: str, opacity: float) -> None:
        surface, box = self.parts[name]
        self.lay(canvas, surface, box.topleft, opacity)

    def idle(self, canvas: pygame.Surface) -> None:
        canvas.blit(self.landscape, (0, 0))

    def idle_variant(self, canvas: pygame.Surface, t: float, duration: float) -> None:
        """Leerlauf-Variante: Gestalt im oberen Fenster, weich ein und aus."""
        self.idle(canvas)
        self.part(canvas, "G1", appearance(t, 0.0, duration, min(0.8, duration / 3)))

    def cue(self, t: float) -> float:
        if t >= self.next_event:
            self.event_at = t
            self.event = self.rng.choice(("lightning", "shadow", "flicker"))
            self.next_event = t + self.rng.uniform(4.0, 8.0)
        return appearance(t, self.event_at, self.event_at + 0.92, 0.21)

    def waiting(self, canvas: pygame.Surface, t: float) -> None:
        self.idle(canvas)
        if t < 0.12:
            level = (0.78, 0.53, 0.30)[min(2, int(t / 0.04))]
            self.lay(canvas, self.flash, (0, 0), level)
            return

        flicker = 0.24 * (1 + math.sin(17 * t + 0.65 * math.sin(36 * t)))
        dark_window = max(flicker * appearance(t, 0.48, 3.35), ease((t - 2.96) / 0.34))
        self.part(canvas, "F1", dark_window)
        self.part(canvas, "G1", appearance(t, 0.54, 3.05, 0.10))
        self.part(canvas, "G2", appearance(t, 4.12, 6.40))
        self.part(canvas, "G3", appearance(t, 6.93, 9.32))
        self.lay(canvas, self.cold, (0, 0), 0.44 * (1 - ease((t - 0.12) / 0.98)))

        if t >= 9.6:
            at_door = ease((t - 9.6) / 0.40)
            cue = self.cue(t)
            pulse = 0.80 + 0.20 * math.sin(t * math.tau / 3.15)
            if self.event == "flicker":
                pulse *= 1 - 0.55 * cue * (0.55 + 0.45 * math.cos(40 * t))
            silhouette = ease((t - 9.87) / 0.35)
            if self.event == "shadow":
                silhouette *= 1 - 0.76 * cue
            self.part(canvas, "T1", at_door * pulse)
            self.part(canvas, "T2", at_door * pulse * silhouette)
            fog, box = self.parts["N1"]
            drift = (
                box.x + round(29 * math.sin(t * 0.30)),
                box.y + round(5 * math.sin(t * 0.61)),
            )
            self.lay(canvas, fog, drift, at_door * (0.42 + 0.13 * math.sin(t * 0.92)))
            if self.event == "lightning":
                self.lay(canvas, self.flash, (0, 0), 0.23 * cue)

    def reveal(
        self,
        canvas: pygame.Surface,
        door_time: float,
        elapsed: float,
        portrait: pygame.Surface,
    ) -> None:
        cut = 0.60
        if elapsed < cut:
            self.waiting(canvas, door_time)
            opened, box = self.parts["T3"]
            width = round(box.width * ease(elapsed / 0.45))
            if width:
                left = box.width - width
                area = pygame.Rect(left, 0, width, box.height)
                opened.set_alpha(255)
                canvas.blit(opened, (box.x + left, box.y), area)
            self.lay(canvas, self.glare, (0, 0), ease((elapsed - 0.34) / 0.23))
        else:
            canvas.blit(portrait, (0, 0))
            self.lay(
                canvas,
                self.glare,
                (0, 0),
                1 - ease((elapsed - cut) / (REVEAL_S - cut)),
            )

    def fallback(
        self, canvas: pygame.Surface, house_time: float, elapsed: float
    ) -> None:
        if elapsed < 0.25:
            self.waiting(canvas, house_time)
            if house_time < 9.6:
                self.part(canvas, "T1", ease(elapsed / 0.08))
            box = self.parts["T3"][1]
            slam = ease((elapsed - 0.04) / 0.15)
            width = round(box.width * slam)
            if width:
                canvas.blit(
                    self.closed, box.topleft, pygame.Rect(0, 0, width, box.height)
                )
            self.part(canvas, "F1", slam)
            self.lay(canvas, self.dark, (0, 0), ease((elapsed - 0.13) / 0.12))
        elif elapsed < 0.57:
            canvas.fill((0, 0, 0))
        elif elapsed < 1.72:
            canvas.blit(self.shock, (0, 0))
            blackout = ease((elapsed - 1.45) / 0.27)
            self.lay(canvas, self.dark, (0, 0), blackout)
        else:
            self.idle(canvas)
            self.lay(
                canvas,
                self.dark,
                (0, 0),
                1 - ease((elapsed - 1.72) / (FALLBACK_S - 1.72)),
            )
