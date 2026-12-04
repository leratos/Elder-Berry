"""Saleria-V2-Kopf-Rig: Assetvertrag laden und Frames komponieren (M3).

Setzt den Assetvertrag aus dem Übergabepaket Probe 14 um (elder-berry#1657),
erweitert um Idle- (#1668) und Emotionsgesichter (#1679) sowie bewegliche
Brauen (#1696, :mod:`elder_berry.avatar.rig_brows`;
``assets_rig/saleria_v2/manifest.json``). Die Komposition folgt exakt
der freigegebenen Laptop-Vorschau (``referenz/vorschau.py`` im Paket):

1. ``body`` und ``rear_collar`` stehen fest.
2. ``neck_fixed`` bleibt fest, ``nape_bridge`` dreht mit ``nape_angle_factor``
   (0,5) des Kopfwinkels um den gemeinsamen Pivot.
3. ``chin_shadow`` dreht voll mit dem Kopf und multipliziert ausschließlich die
   RGB-Kanäle der zusammengesetzten Halshaut (Alpha bleibt, Hintergrund und
   Kragen bleiben unberührt).
4. Kopfgruppe (``hair_back`` → ``bald_head_clean`` → Gesichtsebenen →
   ``hair_front``) dreht als Einheit um den Pivot.
5. ``front_collar`` liegt fest vor der Kopfgruppe.

Alle Ebenen werden vormultipliziert (``premul_alpha``) und mit
``BLEND_PREMULTIPLIED`` komponiert, die Rotation läuft über ``rotozoom``; bei
0° wird der Ausgangssprite direkt verwendet. Beides ist Teil der Bildreferenz:
bei nativer Größe (Faktor 1) ist das Ergebnis pixelgleich zu den Sollbildern.

Skalierung: Jede Ebene wird beim Laden auf der vollen Leinwand platziert und
gemeinsam mit derselben Zielgröße skaliert wie im ``LayeredSpriteRenderer``
(``smoothscale``, ``min(W/w, H/h)``). Damit liegen alle festen Ebenen auf
demselben Pixelraster; die Rotation läuft danach in Ausgabeauflösung. Pro
Frame wird nur der Ausschnitt ``preview_rect_xywh`` neu komponiert, der Rest der
Figur ist ein vorab berechneter, statischer Hintergrund.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from elder_berry.avatar.rig_brows import BrowPose, BrowSet, BrowSpec

try:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
except ImportError:
    pygame = None  # type: ignore[assignment, unused-ignore]

logger = logging.getLogger(__name__)

DEFAULT_RIG_DIR = Path(__file__).parent / "assets_rig" / "saleria_v2"
MANIFEST_NAME = "manifest.json"

# Feste Ebenen laut Assetvertrag (START_HIER.md, "Komposition").
_BACK_KEYS = ("body", "rear_collar")
_NECK_KEY = "neck_fixed"
_NAPE_KEY = "nape_bridge"
_SHADOW_KEY = "chin_shadow"
_FRONT_KEYS = ("front_collar",)
_HAIR_FRONT_KEY = "hair_front"
# Statische Brauen bis Brauenprobe 03; danach ersetzt der ``brows``-Abschnitt sie.
_BROWS_KEY = "brows_neutral"
# Kopfebenen, die fest in der Kopfgruppe liegen (alles andere ist Gesicht).
_HEAD_BASE_KEYS = frozenset({"hair_back", "bald_head_clean"})
DEFAULT_BODY_KEY = "relaxed"
_SCENE_KEYS = (*_BACK_KEYS, _NECK_KEY, _NAPE_KEY, _SHADOW_KEY, *_FRONT_KEYS)

Rect = tuple[int, int, int, int]


class RigAssetError(Exception):
    """Rig-Assets fehlen, weichen vom Manifest ab oder sind inkonsistent."""


@dataclass(frozen=True)
class RigLayerSpec:
    """Eine Ebene laut Manifest (Assetkoordinaten, Ursprung links oben)."""

    key: str
    path: Path
    origin: tuple[int, int]
    size: tuple[int, int]
    sha256: str


@dataclass(frozen=True)
class RigManifest:
    """Validierter Assetvertrag eines Kopf-Rigs."""

    version: str
    canvas: tuple[int, int]
    view_rect: Rect
    head_rect: Rect
    pivot: tuple[int, int]
    max_head_angle: float
    nape_angle_factor: float
    shadow_rgb: tuple[int, int, int]
    head_back_to_front: tuple[str, ...]
    eye_pairs: tuple[tuple[str, str], ...]
    mouth_keys: tuple[str, ...]
    layers: Mapping[str, RigLayerSpec]
    body_key: str = DEFAULT_BODY_KEY
    brows: BrowSpec | None = None

    @property
    def brow_keys(self) -> tuple[str, ...]:
        """Ebenen der Brauen: bewegliche Brauen oder die statische Altebene."""
        return self.brows.keys if self.brows is not None else (_BROWS_KEY,)

    @classmethod
    def load(cls, rig_dir: Path) -> RigManifest:
        """Liest und prüft ``manifest.json`` (ohne Bilddaten).

        Raises:
            RigAssetError: wenn das Manifest fehlt, unlesbar oder in sich
                unvollständig ist.
        """
        path = rig_dir / MANIFEST_NAME
        try:
            raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RigAssetError(f"Rig-Manifest nicht lesbar: {path}") from exc

        try:
            layers = {
                entry["key"]: RigLayerSpec(
                    key=entry["key"],
                    path=rig_dir / entry["path"],
                    origin=_pair(entry["origin_xy"]),
                    size=_pair(entry["size_wh"]),
                    sha256=str(entry["sha256"]),
                )
                for entry in raw["layers"]
            }
            manifest = cls(
                version=str(raw["version"]),
                canvas=_pair(raw["canvas_wh"]),
                view_rect=_rect(raw["preview_rect_xywh"]),
                head_rect=_rect(raw["head_rect_xywh"]),
                pivot=_pair(raw["pivot_xy"]),
                max_head_angle=float(raw["max_head_angle_deg"]),
                nape_angle_factor=float(raw["nape_angle_factor"]),
                shadow_rgb=_rgb(raw["shadow_rgb"]),
                head_back_to_front=tuple(raw["head_back_to_front"]),
                # Grundpaare/-münder plus Idle- (ab idle-01) und Emotions-
                # Varianten (ab emotions-01); Duplikate nur einmal.
                eye_pairs=tuple(
                    dict.fromkeys(
                        _str_pair(p)
                        for p in (
                            *raw["eye_pairs_open_then_closed"],
                            *raw.get("idle_eye_pairs", {}).values(),
                            *raw.get("emotion_eye_pairs", {}).values(),
                        )
                    )
                ),
                mouth_keys=tuple(
                    dict.fromkeys(
                        str(k)
                        for k in (
                            *raw["mouth_keys_in_preview_order"],
                            *raw.get("idle_mouth_keys", {}).values(),
                            *raw.get("emotion_mouth_keys", {}).values(),
                        )
                    )
                ),
                layers=layers,
                body_key=str(raw.get("body_key", DEFAULT_BODY_KEY)),
                brows=BrowSpec.from_raw(raw["brows"]) if "brows" in raw else None,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RigAssetError(f"Rig-Manifest unvollständig: {exc}") from exc

        manifest._validate()
        return manifest

    def _validate(self) -> None:
        missing = [
            key
            for key in (*_SCENE_KEYS, *self.head_back_to_front)
            if key not in self.layers
        ]
        if missing:
            raise RigAssetError(f"Rig-Ebenen fehlen im Manifest: {missing}")
        face = {key for pair in self.eye_pairs for key in pair} | set(self.mouth_keys)
        face.update(self.brow_keys)
        missing_brows = [key for key in self.brow_keys if key not in self.layers]
        if missing_brows:
            raise RigAssetError(f"Brauenebenen fehlen im Manifest: {missing_brows}")
        not_in_head = sorted(face.difference(self.head_back_to_front))
        if not_in_head:
            raise RigAssetError(f"Gesichtsebenen ohne Kopfreihenfolge: {not_in_head}")
        # Eine Kopfebene, die weder Gesicht noch bekannte Basis ist, würde fest
        # in die Kopfgruppe gebacken und immer sichtbar sein.
        unknown = sorted(
            set(self.head_back_to_front) - face - _HEAD_BASE_KEYS - {_HAIR_FRONT_KEY}
        )
        if unknown:
            raise RigAssetError(f"Kopfebenen ohne Zuordnung: {unknown}")
        if self.head_back_to_front[-1] != _HAIR_FRONT_KEY:
            raise RigAssetError("Die vorderste Kopfebene muss hair_front sein")
        if self.max_head_angle <= 0:
            raise RigAssetError("max_head_angle_deg muss positiv sein")

    def verify_files(self) -> None:
        """Prüft SHA-256 aller Ebenen gegen das Manifest.

        Raises:
            RigAssetError: bei fehlender Datei oder abweichender Prüfsumme.
        """
        for spec in self.layers.values():
            try:
                digest = hashlib.sha256(spec.path.read_bytes()).hexdigest()
            except OSError as exc:
                raise RigAssetError(f"Rig-Ebene fehlt: {spec.path}") from exc
            if digest != spec.sha256:
                raise RigAssetError(f"Prüfsumme weicht ab: {spec.path.name}")


def _pair(value: Any) -> tuple[int, int]:
    x, y = value
    return int(x), int(y)


def _str_pair(value: Any) -> tuple[str, str]:
    left, right = value
    return str(left), str(right)


def _rect(value: Any) -> Rect:
    x, y, w, h = value
    return int(x), int(y), int(w), int(h)


def _rgb(value: Any) -> tuple[int, int, int]:
    r, g, b = value
    return int(r), int(g), int(b)


def fit_size(canvas: tuple[int, int], target: tuple[int, int]) -> tuple[int, int]:
    """Skaliert die Leinwand wie ``LayeredSpriteRenderer._scale_components``."""
    scale = min(target[0] / canvas[0], target[1] / canvas[1])
    return int(canvas[0] * scale), int(canvas[1] * scale)


class RigScene:
    """Komponiert Saleria-V2-Frames mit geneigtem Kopf.

    Args:
        manifest: Validierter Assetvertrag.
        output_size: Größe der skalierten Leinwand. ``None`` → native Größe
            (``canvas_wh``); dann ist das Ergebnis pixelgleich zur Vorschau.
        verify: SHA-256 aller Ebenen vor dem Laden prüfen.

    Raises:
        RuntimeError: wenn pygame fehlt.
        RigAssetError: bei fehlerhaften Assets.
    """

    def __init__(
        self,
        manifest: RigManifest,
        output_size: tuple[int, int] | None = None,
        *,
        verify: bool = True,
    ) -> None:
        if pygame is None:
            raise RuntimeError("RigScene benötigt pygame")
        if verify:
            manifest.verify_files()

        self._manifest = manifest
        canvas = manifest.canvas
        self._size = output_size or canvas
        self._sx = self._size[0] / canvas[0]
        self._sy = self._size[1] / canvas[1]

        self._view = self._scale_rect(manifest.view_rect)
        self._head = self._scale_rect(manifest.head_rect)
        self._pivot = (
            round(manifest.pivot[0] * self._sx),
            round(manifest.pivot[1] * self._sy),
        )
        self._pivot_in_view = (
            self._pivot[0] - self._view[0],
            self._pivot[1] - self._view[1],
        )
        self._head_in_view = (
            self._head[0] - self._view[0],
            self._head[1] - self._view[1],
        )
        px = self._pivot[0] - self._head[0]
        py = self._pivot[1] - self._head[1]
        radius_x = max(px, self._head[2] - px)
        radius_y = max(py, self._head[3] - py)
        self._padded_size = (radius_x * 2, radius_y * 2)
        self._head_offset = (radius_x - px, radius_y - py)

        layers = {key: self._load_layer(spec) for key, spec in manifest.layers.items()}

        # Statische Figur: volle Leinwand mit Body + Hinterkragen. Der neu
        # komponierte Ausschnitt startet mit einer Kopie seines Bereichs; im
        # Hintergrund bleibt der Ausschnitt transparent, damit sich dort nichts
        # doppelt überblendet.
        static = self._translucent(self._size)
        for key in _BACK_KEYS:
            self._blit_layer(static, layers[key], (0, 0))
        view_rect = pygame.Rect(self._view)
        self._back_view = static.subsurface(view_rect).copy()
        static.fill((0, 0, 0, 0), view_rect)
        self._static = static

        view_origin = (self._view[0], self._view[1])
        head_origin = (self._head[0], self._head[1])
        self._neck_view = self._translucent(view_rect.size)
        self._blit_layer(self._neck_view, layers[_NECK_KEY], view_origin)
        self._collar_view = self._translucent(view_rect.size)
        for key in _FRONT_KEYS:
            self._blit_layer(self._collar_view, layers[key], view_origin)

        head_size = (self._head[2], self._head[3])
        self._nape_head = self._translucent(head_size)
        self._blit_layer(self._nape_head, layers[_NAPE_KEY], head_origin)
        self._shadow_head = self._translucent(head_size)
        self._blit_layer(self._shadow_head, layers[_SHADOW_KEY], head_origin)

        face = {key for pair in manifest.eye_pairs for key in pair}
        face.update(manifest.mouth_keys)
        face.update(manifest.brow_keys)
        # Bewegliche Brauen: Drehpunkt in Kopfkoordinaten des Ausgaberasters.
        self._brow_pivots: dict[str, tuple[int, int]] = {}
        if manifest.brows is not None:
            for key, (bx, by) in manifest.brows.pivots.items():
                self._brow_pivots[key] = (
                    round(bx * self._sx) - head_origin[0],
                    round(by * self._sy) - head_origin[1],
                )
        self._head_base = self._translucent(head_size)
        self._features: list[tuple[str, pygame.Surface, tuple[int, int]]] = []
        for key in manifest.head_back_to_front:
            if key == _HAIR_FRONT_KEY:
                continue
            if key in face:
                surface, (x, y) = layers[key]
                self._features.append(
                    (key, surface, (x - head_origin[0], y - head_origin[1]))
                )
            else:
                self._blit_layer(self._head_base, layers[key], head_origin)
        front_surface, (fx, fy) = layers[_HAIR_FRONT_KEY]
        self._hair_front = (front_surface, (fx - head_origin[0], fy - head_origin[1]))

        self._eye_pairs = frozenset(manifest.eye_pairs)
        self._mouths = frozenset(manifest.mouth_keys)

    # -- Öffentliche API ------------------------------------------------------

    @classmethod
    def from_dir(
        cls, rig_dir: Path = DEFAULT_RIG_DIR, output_size: tuple[int, int] | None = None
    ) -> RigScene:
        """Lädt Manifest und Ebenen aus ``rig_dir``."""
        return cls(RigManifest.load(rig_dir), output_size)

    @property
    def manifest(self) -> RigManifest:
        return self._manifest

    @property
    def size(self) -> tuple[int, int]:
        """Größe der (skalierten) Leinwand."""
        return self._size

    @property
    def view_rect(self) -> Rect:
        """Pro Frame neu komponierter Ausschnitt in Leinwandkoordinaten."""
        return self._view

    def supports(self, eyes: tuple[str, str], mouth: str) -> bool:
        """``True``, wenn Augenpaar und Mund als V2-Ebenen vorliegen."""
        return eyes in self._eye_pairs and mouth in self._mouths

    def clamp_angle(self, angle: float) -> float:
        limit = self._manifest.max_head_angle
        return max(-limit, min(limit, float(angle)))

    def render_view(
        self,
        angle: float,
        eyes: tuple[str, str],
        mouth: str,
        hair_front_offset: tuple[int, int] = (0, 0),
        brows: BrowSet | None = None,
    ) -> pygame.Surface:
        """Komponiert den beweglichen Ausschnitt (vormultipliziert, transparent).

        ``brows`` gibt je Brauenebene eine :class:`BrowPose`; ``None`` → die
        Neutralpose des Manifests. Ohne beweglichen Brauen-Abschnitt wird es
        ignoriert.

        Raises:
            KeyError: wenn Augenpaar oder Mund keine V2-Ebene ist.
        """
        if not self.supports(eyes, mouth):
            raise KeyError(f"Keine V2-Ebenen für Augen {eyes} / Mund {mouth}")
        angle = self.clamp_angle(angle)
        frame = self._back_view.copy()

        neck = self._neck_view.copy()
        nape, position = self._pose(
            self._nape_head, angle * self._manifest.nape_angle_factor
        )
        neck.blit(nape, position, special_flags=pygame.BLEND_PREMULTIPLIED)
        shade = pygame.Surface(neck.get_size(), depth=32)
        shade.fill((255, 255, 255))
        imprint, position = self._pose(self._shadow_head, angle)
        shade.blit(imprint, position, special_flags=pygame.BLEND_PREMULTIPLIED)
        # Multipliziert nur RGB der Halshaut: Licht ändert sich, Deckung nicht.
        neck.blit(shade, (0, 0), special_flags=pygame.BLEND_RGB_MULT)
        frame.blit(neck, (0, 0), special_flags=pygame.BLEND_PREMULTIPLIED)

        head = self._head_base.copy()
        visible = {eyes[0], eyes[1], mouth, _BROWS_KEY}
        brow_set = self._brow_set(brows)
        for key, surface, position in self._features:
            if key in brow_set:
                self._paint_brow(head, key, surface, position, brow_set[key])
            elif key in visible:
                head.blit(surface, position, special_flags=pygame.BLEND_PREMULTIPLIED)
        front, (fx, fy) = self._hair_front
        head.blit(
            front,
            (fx + hair_front_offset[0], fy + hair_front_offset[1]),
            special_flags=pygame.BLEND_PREMULTIPLIED,
        )
        posed, position = self._pose(head, angle)
        frame.blit(posed, position, special_flags=pygame.BLEND_PREMULTIPLIED)
        frame.blit(self._collar_view, (0, 0), special_flags=pygame.BLEND_PREMULTIPLIED)
        return frame

    def draw(
        self,
        target: pygame.Surface,
        topleft: tuple[int, int],
        angle: float,
        eyes: tuple[str, str],
        mouth: str,
        hair_front_offset: tuple[int, int] = (0, 0),
        brows: BrowSet | None = None,
    ) -> None:
        """Zeichnet die komplette Figur mit ``topleft`` als Leinwandursprung.

        Statischer Hintergrund und beweglicher Ausschnitt werden gemeinsam
        verschoben (Atmung bewegt den Verbund).
        """
        view = self.render_view(angle, eyes, mouth, hair_front_offset, brows)
        x, y = topleft
        target.blit(self._static, (x, y), special_flags=pygame.BLEND_PREMULTIPLIED)
        target.blit(
            view,
            (x + self._view[0], y + self._view[1]),
            special_flags=pygame.BLEND_PREMULTIPLIED,
        )

    # -- Intern ---------------------------------------------------------------

    def _brow_set(self, brows: BrowSet | None) -> BrowSet:
        spec = self._manifest.brows
        if spec is None:
            return {}
        if brows is None:
            return spec.pose(None)
        neutral = spec.pose(None)
        return {key: brows.get(key, neutral[key]) for key in spec.keys}

    def _paint_brow(
        self,
        head: pygame.Surface,
        key: str,
        sprite: pygame.Surface,
        origin: tuple[int, int],
        pose: BrowPose,
    ) -> None:
        """Verschiebt/dreht eine Braue in Kopfkoordinaten (wie ``paint_brow``)."""
        dx, dy = pose.offset()
        offset = (round(dx * self._sx), round(dy * self._sy))
        if pose.angle == 0:
            head.blit(
                sprite,
                (origin[0] + offset[0], origin[1] + offset[1]),
                special_flags=pygame.BLEND_PREMULTIPLIED,
            )
            return
        pivot = self._brow_pivots[key]
        px, py = pivot[0] - origin[0], pivot[1] - origin[1]
        rx = max(px, sprite.get_width() - px)
        ry = max(py, sprite.get_height() - py)
        padded = self._translucent((2 * rx, 2 * ry))
        padded.blit(
            sprite, (rx - px, ry - py), special_flags=pygame.BLEND_PREMULTIPLIED
        )
        turned = pygame.transform.rotozoom(padded, -pose.angle, 1.0)
        center = (pivot[0] + offset[0], pivot[1] + offset[1])
        head.blit(
            turned,
            turned.get_rect(center=center),
            special_flags=pygame.BLEND_PREMULTIPLIED,
        )

    def _pose(
        self, sprite: pygame.Surface, angle: float
    ) -> tuple[pygame.Surface, tuple[int, int] | pygame.Rect]:
        """Dreht einen kopfgroßen Sprite um den Pivot (wie ``pose_sprite``)."""
        if angle == 0:
            return sprite, self._head_in_view
        padded = self._translucent(self._padded_size)
        padded.blit(sprite, self._head_offset, special_flags=pygame.BLEND_PREMULTIPLIED)
        turned = pygame.transform.rotozoom(padded, -angle, 1.0)
        return turned, turned.get_rect(center=self._pivot_in_view)

    def _scale_rect(self, rect: Rect) -> Rect:
        x, y, w, h = rect
        x0 = math.floor(x * self._sx)
        y0 = math.floor(y * self._sy)
        x1 = min(self._size[0], math.ceil((x + w) * self._sx))
        y1 = min(self._size[1], math.ceil((y + h) * self._sy))
        return x0, y0, x1 - x0, y1 - y0

    def _load_layer(self, spec: RigLayerSpec) -> tuple[pygame.Surface, tuple[int, int]]:
        """Lädt eine Ebene vormultipliziert und auf das Ausgaberaster skaliert."""
        try:
            bitmap = pygame.image.load(str(spec.path))
        except (OSError, pygame.error) as exc:
            raise RigAssetError(f"Rig-Ebene nicht ladbar: {spec.path}") from exc
        if bitmap.get_size() != spec.size:
            raise RigAssetError(f"Ebenengröße weicht ab: {spec.path.name}")
        if bitmap.get_bitsize() != 32 or not bitmap.get_flags() & pygame.SRCALPHA:
            raise RigAssetError(f"Ebene ist kein RGBA-PNG: {spec.path.name}")
        if spec.key == _SHADOW_KEY:
            bitmap.fill((0, 0, 0), special_flags=pygame.BLEND_RGB_MULT)
            bitmap.fill(self._manifest.shadow_rgb, special_flags=pygame.BLEND_RGB_ADD)
        bitmap = bitmap.premul_alpha()
        if self._size == self._manifest.canvas:
            return bitmap, spec.origin
        full = self._translucent(self._manifest.canvas)
        full.blit(bitmap, spec.origin, special_flags=pygame.BLEND_PREMULTIPLIED)
        scaled = pygame.transform.smoothscale(full, self._size)
        x, y, w, h = self._scale_rect((*spec.origin, *spec.size))
        return scaled.subsurface((x, y, w, h)).copy(), (x, y)

    @staticmethod
    def _blit_layer(
        target: pygame.Surface,
        layer: tuple[pygame.Surface, tuple[int, int]],
        region_origin: tuple[int, int],
    ) -> None:
        surface, (x, y) = layer
        target.blit(
            surface,
            (x - region_origin[0], y - region_origin[1]),
            special_flags=pygame.BLEND_PREMULTIPLIED,
        )

    @staticmethod
    def _translucent(size: tuple[int, int]) -> pygame.Surface:
        return pygame.Surface(size, flags=pygame.SRCALPHA, depth=32)
