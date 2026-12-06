"""build_face_detector -- FaceDetector nach Konfiguration (Phase 111, E4, D2).

Waehlt ``haar`` | ``none``. Fehlt cv2 oder die Kaskade, gibt es EINMAL eine
WARNING und den Rueckfall auf ``none``. Keine Umschaltung zur Laufzeit (D2
entscheidet Lera).

Eigene Datei (#1772, CodeQL py/cyclic-import): ``haar_face_detector``
importiert ``face_detector``; laege die Fabrik dort, entstuende ein
Modulzyklus.
"""

from __future__ import annotations

import logging
from pathlib import Path

from elder_berry.room_display.portrait.face_detector import (
    DETECTOR_KINDS,
    FaceDetector,
    NullFaceDetector,
)

logger = logging.getLogger(__name__)


def build_face_detector(
    kind: str, *, cascade_path: Path | None = None, detect_width: int = 640
) -> FaceDetector:
    """Detector nach Konfiguration; bei fehlendem cv2/Kaskade Rueckfall auf none."""
    if kind == "none":
        return NullFaceDetector()
    if kind != "haar":
        raise ValueError(
            f"face.detector muss eins von {DETECTOR_KINDS} sein (war: {kind!r})"
        )
    # Spaet importiert: haar_face_detector zieht beim Bauen cv2 nach.
    from elder_berry.room_display.portrait.haar_face_detector import (
        HaarFaceDetector,
        HaarUnavailableError,
    )

    try:
        return HaarFaceDetector(cascade_path=cascade_path, detect_width=detect_width)
    except HaarUnavailableError as exc:
        logger.warning(
            "Gesichtspruefung 'haar' nicht verfuegbar (%s) -- Rueckfall auf 'none' "
            "(keine Pruefung). Pi: sudo apt install python3-opencv opencv-data",
            exc,
        )
        return NullFaceDetector()
