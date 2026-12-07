"""Pfad der Landhaus-Assets (Phase 111, E5).

Eigene Datei ohne pygame-Import: ``frame_portrait`` (Schluessel-CLI, Demo-
Anbieter) braucht nur den Pfad und soll auch ohne pygame importierbar sein
(Windows-CI ohne ``[frame]``-Extras, #438).
"""

from __future__ import annotations

from pathlib import Path

LANDHAUS_ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "landhaus"
