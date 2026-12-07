"""PortraitWorker -- Aufnahme und Generierung im Hintergrund (Phase 111, E5).

Ein Zyklus laeuft in einem eigenen Daemon-Thread, damit die Wartefolge
fluessig weiterlaeuft (§4.2 PortraitMode). Es laeuft hoechstens ein Zyklus
gleichzeitig (:attr:`busy`); die Zustandsmaschine schaerft den Rahmen erst
wieder, wenn der Worker frei ist.

Ablauf: Burst ueber die PhotoPipeline -> kein Gesicht: Meldung NO_FACE ohne
API-Aufruf -> sonst CAPTURED, Szene aus dem Shuffle-Bag, eine Anfrage an den
Generator -> OK: Gemaelde speichern, im Thread dekodieren, PAINTING melden;
sonst FAILURE mit Kategorie.

Datenschutz (§4.7, Ae2): Das Gaestefoto lebt nur im RAM. Nach jedem Ausgang
(auch Ausnahme, Abbruch, verspaetete Antwort) werden PhotoResult und
ImageRequest im ``finally`` freigegeben. Geloggt werden nur Metadaten
(Dauern, Szene, Kategorie, Gesichtszahl) -- nie Bild- oder Base64-Daten.

Ein Ergebnis, das erst nach dem Zeitlimit kommt (:meth:`cancel`), wird
verworfen und nicht gespeichert: Der Gast hat es nie gesehen.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from elder_berry.llm.image_generator import (
    ImageGenerator,
    ImageRequest,
    ImageResult,
    ImageStatus,
)
from elder_berry.room_display.portrait.painting_store import PaintingStore
from elder_berry.room_display.portrait.photo_pipeline import PhotoPipeline, PhotoResult
from elder_berry.room_display.portrait.portrait_state_machine import FallbackReason
from elder_berry.room_display.portrait.scene_catalog import (
    Scene,
    SceneCatalog,
    compose_prompt,
)

logger = logging.getLogger(__name__)

_STATUS_TO_REASON = {
    ImageStatus.REFUSED: FallbackReason.REFUSED,
    ImageStatus.ERROR: FallbackReason.ERROR,
    ImageStatus.TIMEOUT: FallbackReason.TIMEOUT,
    ImageStatus.CREDIT_EXHAUSTED: FallbackReason.CREDIT_EXHAUSTED,
}

#: Dekodiert Bildbytes (mit MIME-Typ) in das Anzeigeformat (pygame-Surface).
Decoder = Callable[[bytes, str | None], Any]


class WorkerEventKind(Enum):
    CAPTURED = "captured"
    PAINTING = "painting"
    FAILURE = "failure"


@dataclass
class WorkerEvent:
    kind: WorkerEventKind
    cycle: int
    reason: FallbackReason | None = None
    scene_id: str | None = None
    painting: Any = field(default=None, repr=False)


class PortraitWorker:
    """Fuehrt je Ausloesung genau einen Zyklus im Hintergrund aus.

    Args:
        pipeline: Burst und Gesichtspruefung; ``None`` = keine Kamera.
        catalog: Szenen (Shuffle-Bag); nur dieser Worker zieht Szenen.
        generator: Bildgenerierung; ``None`` = kein Anbieter/Schluessel.
        store: Ablage fertiger Gemaelde; ``None`` = nicht speichern.
        decode: Bytes -> Anzeigeobjekt (im Worker-Thread).
        flash_capture_delay_s: Abstand Blitzbeginn -> erste Aufnahme.
        scene_prefix: Vorsatz im Dateinamen (``demo_`` im Demo-Betrieb).
        clock: Monotone Zeitquelle.
    """

    def __init__(
        self,
        pipeline: PhotoPipeline | None,
        catalog: SceneCatalog,
        generator: ImageGenerator | None,
        store: PaintingStore | None,
        *,
        decode: Decoder,
        flash_capture_delay_s: float = 0.0,
        scene_prefix: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pipeline = pipeline
        self._catalog = catalog
        self._generator = generator
        self._store = store
        self._decode = decode
        self._delay = flash_capture_delay_s
        self._prefix = scene_prefix
        self._clock = clock
        self._events: queue.Queue[WorkerEvent] = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._busy_since: float | None = None
        self._cancelled: set[int] = set()
        self._stop = threading.Event()

    @property
    def available(self) -> bool:
        """Kamera und Generator vorhanden; sonst Rueckfall ohne Aufnahme."""
        return self._pipeline is not None and self._generator is not None

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def busy_for(self, now: float | None = None) -> float:
        """Sekunden seit Start des laufenden Zyklus (0, wenn frei).

        Ohne ``now`` gilt die eigene Uhr des Workers (Watchdog).
        """
        if now is None:
            now = self._clock()
        with self._lock:
            if self._busy_since is None or self._thread is None:
                return 0.0
            if not self._thread.is_alive():
                return 0.0
            return now - self._busy_since

    def start(self, cycle: int, flash_at: float) -> None:
        """Zyklus starten. Raises RuntimeError, wenn schon einer laeuft."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("PortraitWorker: Zyklus laeuft noch")
            self._busy_since = self._clock()
            self._thread = threading.Thread(
                target=self._run,
                args=(cycle, flash_at),
                name=f"portrait-zyklus-{cycle}",
                daemon=True,
            )
            self._thread.start()

    def cancel(self, cycle: int) -> None:
        """Ergebnis dieses Zyklus verwerfen (Zeitlimit oder Shutdown)."""
        with self._lock:
            self._cancelled.add(cycle)

    def poll(self) -> list[WorkerEvent]:
        """Alle seit dem letzten Aufruf eingegangenen Meldungen."""
        events: list[WorkerEvent] = []
        while True:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                return events

    def stop(self, timeout_s: float = 2.0) -> None:
        """Beim Beenden: laufendes Ergebnis verwerfen, kurz auf den Thread warten."""
        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout_s)
            if thread.is_alive():
                logger.warning(
                    "Portrait-Zyklus laeuft beim Beenden noch (Daemon-Thread)."
                )
        while not self._events.empty():  # Gemaelde-Referenzen freigeben
            self._events.get_nowait()

    # ------------------------------------------------------------------
    # Thread
    # ------------------------------------------------------------------

    def _is_cancelled(self, cycle: int) -> bool:
        with self._lock:
            return cycle in self._cancelled or self._stop.is_set()

    def _emit(self, event: WorkerEvent) -> None:
        if self._is_cancelled(event.cycle):
            event.painting = None
            return
        self._events.put(event)

    def _fail(
        self, cycle: int, reason: FallbackReason, scene_id: str | None = None
    ) -> None:
        self._emit(WorkerEvent(WorkerEventKind.FAILURE, cycle, reason, scene_id))

    def _run(self, cycle: int, flash_at: float) -> None:
        try:
            self._cycle(cycle, flash_at)
        except Exception as exc:  # noqa: BLE001 -- Worker darf nie still sterben
            logger.error(
                "Portrait-Zyklus %d abgebrochen (%s).", cycle, type(exc).__name__
            )
            self._fail(cycle, FallbackReason.ERROR)

    def _cycle(self, cycle: int, flash_at: float) -> None:
        pipeline, generator = self._pipeline, self._generator
        if pipeline is None or generator is None:
            self._fail(cycle, FallbackReason.UNAVAILABLE)
            return
        if self._delay > 0:
            self._stop.wait(self._delay)
        capture_start = self._clock()
        photo = None
        result: ImageResult | None = None
        try:
            try:
                photo = pipeline.capture()
            except (RuntimeError, OSError) as exc:
                logger.warning("Aufnahme fehlgeschlagen (%s).", type(exc).__name__)
                self._fail(cycle, FallbackReason.CAMERA_ERROR)
                return
            logger.info(
                "Aufnahme %.0f ms nach Blitz, Burst %.0f ms, Gesicht %s (%d), Pruefung %s",
                (capture_start - flash_at) * 1000,
                (self._clock() - capture_start) * 1000,
                "ja" if photo.has_face else "nein",
                len(photo.faces),
                pipeline.detector_name if photo.checked else "keine",
            )
            if not photo.has_face or photo.jpeg is None:
                self._fail(cycle, FallbackReason.NO_FACE)
                return
            scene = self._catalog.next_scene()
            result = self._request_painting(cycle, generator, scene, photo)
        finally:
            if photo is not None:
                photo.release()  # Gaestefoto freigeben, egal wie der Zyklus endet
        if result is not None:
            self._finish(cycle, scene.id, result)

    def _request_painting(
        self,
        cycle: int,
        generator: ImageGenerator,
        scene: Scene,
        photo: PhotoResult,
    ) -> ImageResult:
        """Genau eine Anfrage. Die ``ImageRequest`` mit dem Gaestefoto lebt nur
        in dieser Methode und ist mit ihrer Rueckkehr freigegeben (§4.7)."""
        if photo.jpeg is None:  # vom Aufrufer geprueft; hier fuer den Typ
            raise ValueError("Aufnahme ohne JPEG")
        request = ImageRequest(compose_prompt(scene), (photo.jpeg,))
        photo.release()  # waehrend der Anfrage haelt nur noch sie das JPEG
        self._emit(WorkerEvent(WorkerEventKind.CAPTURED, cycle, scene_id=scene.id))
        return generator.generate(request)

    def _finish(self, cycle: int, scene_id: str, result: ImageResult) -> None:
        if self._is_cancelled(cycle):
            logger.info(
                "Portrait-Zyklus %d: Antwort (%s) nach Zeitlimit verworfen.",
                cycle,
                result.status.value,
            )
            return
        if not result.ok or result.image_bytes is None:
            self._fail(
                cycle,
                _STATUS_TO_REASON.get(result.status, FallbackReason.ERROR),
                scene_id,
            )
            return
        if self._store is not None:
            self._store.save(
                result.image_bytes,
                self._prefix + scene_id,
                result.media_type or "image/png",
            )
        try:
            painting = self._decode(result.image_bytes, result.media_type)
        except (ValueError, OSError, RuntimeError) as exc:
            logger.warning("Gemaelde nicht dekodierbar (%s).", type(exc).__name__)
            self._fail(cycle, FallbackReason.ERROR, scene_id)
            return
        self._emit(
            WorkerEvent(
                WorkerEventKind.PAINTING, cycle, scene_id=scene_id, painting=painting
            )
        )
