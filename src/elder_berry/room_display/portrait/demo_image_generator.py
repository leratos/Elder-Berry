"""DemoImageGenerator -- simulierte Bildgenerierung ohne Netz (Phase 111, E5).

Fuer Abnahmen am Rahmen ohne API-Kosten: Sichttests A-W1 bis A-W4 mit 13 und
45 s simulierter Wartezeit (#1754), Ausloesetests A2 und die Rueckfaelle aus
A4 (Fehler, Timeout, 402). Liefert nach ``delay_s`` das mitgelieferte
Demo-Portraet oder die konfigurierte Fehlerkategorie.

Die Kamera nimmt im Demo-Betrieb trotzdem auf (echter Ablauf bis zur
Generierung); das Foto verlaesst den Pi nicht und wird wie sonst verworfen.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from elder_berry.llm.image_generator import (
    ImageGenerator,
    ImageRequest,
    ImageResult,
    ImageStatus,
)

logger = logging.getLogger(__name__)

DEMO_OUTCOMES = {
    "ok": ImageStatus.OK,
    "fehler": ImageStatus.ERROR,
    "timeout": ImageStatus.TIMEOUT,
    "402": ImageStatus.CREDIT_EXHAUSTED,
    "abgelehnt": ImageStatus.REFUSED,
}


class DemoImageGenerator(ImageGenerator):
    """Wartet ``delay_s`` und liefert Demo-Bild oder simulierten Fehler.

    Args:
        portrait_path: Bild, das bei ``ok`` geliefert wird.
        delay_s: Simulierte Antwortzeit.
        outcome: Schluessel aus :data:`DEMO_OUTCOMES`.
        stop_event: Bricht das Warten ab (Shutdown).
        clock: Monotone Zeitquelle.
    """

    def __init__(
        self,
        portrait_path: Path,
        *,
        delay_s: float,
        outcome: str = "ok",
        stop_event: threading.Event | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if outcome not in DEMO_OUTCOMES:
            raise ValueError(f"outcome muss eins von {sorted(DEMO_OUTCOMES)} sein")
        if delay_s < 0:
            raise ValueError("delay_s muss >= 0 sein")
        self._portrait_path = portrait_path
        self._delay_s = delay_s
        self._status = DEMO_OUTCOMES[outcome]
        self._stop = stop_event if stop_event is not None else threading.Event()
        self._clock = clock

    def __repr__(self) -> str:
        return (
            f"DemoImageGenerator(delay_s={self._delay_s}, "
            f"outcome={self._status.value!r})"
        )

    def generate(self, request: ImageRequest) -> ImageResult:
        start = self._clock()
        self._stop.wait(self._delay_s)
        duration = self._clock() - start
        if self._status is not ImageStatus.OK:
            logger.info(
                "Demo-Generator: simuliert %s nach %.1fs", self._status.value, duration
            )
            return ImageResult(
                status=self._status,
                duration_s=duration,
                http_status=402
                if self._status is ImageStatus.CREDIT_EXHAUSTED
                else None,
                detail="simuliert",
            )
        try:
            image = self._portrait_path.read_bytes()
        except OSError as exc:
            return ImageResult(
                status=ImageStatus.ERROR,
                duration_s=duration,
                detail=f"Demo-Bild nicht lesbar ({type(exc).__name__})",
            )
        logger.info("Demo-Generator: Demo-Portraet nach %.1fs", duration)
        return ImageResult(
            status=ImageStatus.OK,
            duration_s=duration,
            image_bytes=image,
            media_type="image/jpeg",
        )
