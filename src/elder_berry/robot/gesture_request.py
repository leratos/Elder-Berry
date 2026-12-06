"""Pydantic-Request für ``POST /avatar/gesture`` (Saleria V2, elder-berry#1732/#1740)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class GestureRequest(BaseModel):
    """Request: Geste des Avatars auslösen.

    Nur bekannte Gesten (Literal, Unbekanntes → 422): ``wave`` (rechter
    Bildarm), ``wave_left`` (linker Bildarm), ``wave_both`` (beide
    gemeinsam). Greift nur mit beweglichen Armen (``--rig-arm``), sonst
    antwortet der Server mit ``success: false``.
    """

    gesture: Literal["wave", "wave_left", "wave_both"] = "wave"
