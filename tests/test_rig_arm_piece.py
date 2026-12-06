"""Tests für rig_arm_piece – ein Armteil zeichnen (M4, elder-berry#1732)."""

from __future__ import annotations

import pytest

pg = pytest.importorskip("pygame")

from elder_berry.avatar.rig_arm_piece import ArmPiece  # noqa: E402


def _piece(axis: float = 0.0) -> ArmPiece:
    image = pg.Surface((10, 40), pg.SRCALPHA, 32)
    image.fill((200, 100, 50, 255))
    # Ursprung (100, 200), Drehpunkt oben mittig (105, 205)
    return ArmPiece((image, (100, 200)), (105, 205), axis)


def test_rest_blits_original_unchanged() -> None:
    piece = _piece()
    surface, rect = piece.place((105.0, 205.0), 0)
    assert surface is piece.image
    assert rect.topleft == (100, 200)


def test_rest_follows_moved_pivot() -> None:
    _, rect = _piece().place((110.4, 199.6), 0)
    assert rect.topleft == (105, 195)


def test_rotation_centres_on_pivot() -> None:
    piece = _piece()
    surface, rect = piece.place((105.0, 205.0), -90)
    assert rect.center == (105, 205)
    # Gepolsterter Sprite um den Drehpunkt: 90° tauschen Breite und Höhe.
    assert surface.get_size() == pytest.approx(piece.padded.get_size()[::-1], abs=2)


def test_length_scales_along_axis() -> None:
    piece = _piece()
    full, _ = piece.place((105.0, 205.0), 0, length=0.999)
    short, _ = piece.place((105.0, 205.0), 0, length=0.5)
    assert short.get_height() < full.get_height()
    assert short.get_width() == full.get_width()


def test_width_factor_narrows() -> None:
    piece = _piece()
    narrow, _ = piece.place((105.0, 205.0), 0, width_factor=0.5)
    assert narrow.get_width() < piece.padded.get_width()
    assert narrow.get_height() == piece.padded.get_height()
