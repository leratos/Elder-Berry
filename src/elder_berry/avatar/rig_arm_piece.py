"""Ein Armteil des V2-Rigs zeichnen (pygame, M4, elder-berry#1732)."""

from __future__ import annotations

import os

try:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
except ImportError:
    pygame = None  # type: ignore[assignment, unused-ignore]


class ArmPiece:
    """Ein Armteil mit Drehpunkt (Rechenvorschrift ``Piece`` aus arm.py).

    Bei 0° ohne Stauchung wird der Sprite unverändert geblittet. Sonst wird er
    um den Drehpunkt gepolstert, für die Tiefenprojektion entlang seiner Achse
    (``axis``) gestaucht und per ``rotozoom`` gedreht.
    """

    def __init__(
        self,
        layer: tuple[pygame.Surface, tuple[int, int]],
        pivot: tuple[int, int],
        axis: float = 0.0,
    ) -> None:
        image, origin = layer
        self.image = image
        px, py = pivot[0] - origin[0], pivot[1] - origin[1]
        rx = max(px, image.get_width() - px)
        ry = max(py, image.get_height() - py)
        self.padded = pygame.Surface((2 * rx, 2 * ry), pygame.SRCALPHA, 32)
        self.padded.blit(
            image, (rx - px, ry - py), special_flags=pygame.BLEND_PREMULTIPLIED
        )
        self.pivot_local = (px, py)
        self.axis = axis
        self.aligned = (
            pygame.transform.rotozoom(self.padded, axis, 1) if axis else self.padded
        )

    def place(
        self,
        pivot: tuple[float, float],
        angle: float,
        width_factor: float = 1.0,
        length: float = 1.0,
    ) -> tuple[pygame.Surface, pygame.Rect]:
        if angle == 0 and width_factor == 1.0 and length == 1.0:
            x = round(pivot[0]) - self.pivot_local[0]
            y = round(pivot[1]) - self.pivot_local[1]
            return self.image, self.image.get_rect(topleft=(x, y))
        sprite = self.padded
        if length < 1.0:
            sprite = self.aligned
            angle += self.axis
        width = max(2, 2 * round(sprite.get_width() * width_factor / 2))
        height = max(2, 2 * round(sprite.get_height() * length / 2))
        if (width, height) != sprite.get_size():
            sprite = pygame.transform.smoothscale(sprite, (width, height))
        turned = pygame.transform.rotozoom(sprite, -angle, 1) if angle else sprite
        return turned, turned.get_rect(center=(round(pivot[0]), round(pivot[1])))
