"""PaintingStore -- fertige Gemaelde persistent ablegen (Phase 111, E5, §4.7).

* Ort: ``~/.elder-berry/portrait/paintings/`` (konfigurierbar), nie ein
  Temp-Verzeichnis.
* Dateiname ``YYYYMMDD-HHMMSS_<szene>.<ext>``; bei Gleichstand ``-2``, ``-3``.
* Atomar: exklusiv angelegte Zwischendatei im selben Verzeichnis, ``fsync``,
  dann ``os.replace``. Ein Stromausfall hinterlaesst nie eine halbe Datei
  unter dem Zielnamen (hoechstens eine ``.tmp``-Datei, die beim Start
  aufgeraeumt wird).
* Unter ``min_free_mb`` freiem Speicher wird nicht gespeichert: WARNING, die
  Anzeige laeuft weiter.

Hier landen nur generierte Gemaelde -- nie Gaestefotos (die existieren nur
im RAM, §4.7).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_TMP_SUFFIX = ".tmp"
_SAFE_RE = re.compile(r"[^a-z0-9_]+")
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class PaintingStore:
    """Speichert Gemaelde atomar.

    Args:
        directory: Zielverzeichnis (wird angelegt).
        min_free_mb: Mindestens so viel freier Speicher nach dem Schreiben.
        now: Zeitquelle fuer den Dateinamen (lokale Zeit).
        free_bytes: Freier Speicher eines Pfads (Tests).
    """

    def __init__(
        self,
        directory: Path,
        *,
        min_free_mb: int = 200,
        now: Callable[[], datetime] = datetime.now,
        free_bytes: Callable[[Path], int] | None = None,
    ) -> None:
        self._dir = directory
        self._min_free = min_free_mb * 1024 * 1024
        self._now = now
        self._free_bytes = free_bytes or (lambda path: shutil.disk_usage(path).free)

    @property
    def directory(self) -> Path:
        return self._dir

    def prepare(self) -> None:
        """Verzeichnis anlegen und liegengebliebene Zwischendateien entfernen."""
        self._dir.mkdir(parents=True, exist_ok=True)
        for stale in self._dir.glob(f".*{_TMP_SUFFIX}"):
            try:
                stale.unlink()
                logger.info("Zwischendatei entfernt: %s", stale.name)
            except OSError as exc:
                logger.warning("Zwischendatei %s nicht entfernbar: %s", stale.name, exc)

    def count(self) -> int:
        """Anzahl gespeicherter Gemaelde (fuer A6 und das Startlog)."""
        if not self._dir.is_dir():
            return 0
        return sum(
            1
            for path in self._dir.iterdir()
            if path.is_file() and not path.name.startswith(".")
        )

    def save(
        self, data: bytes, scene_id: str, media_type: str = "image/png"
    ) -> Path | None:
        """Schreibt ein Gemaelde. ``None``, wenn nicht gespeichert wurde."""
        if not data:
            return None
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            free = self._free_bytes(self._dir)
        except OSError as exc:
            logger.warning("Gemaelde nicht gespeichert: Verzeichnis (%s).", exc)
            return None
        if free - len(data) < self._min_free:
            logger.warning(
                "Gemaelde nicht gespeichert: nur %d MB frei (Grenze %d MB).",
                free // (1024 * 1024),
                self._min_free // (1024 * 1024),
            )
            return None
        target = self._target(scene_id, _EXTENSIONS.get(media_type, "png"))
        tmp = self._dir / f".{target.name}{_TMP_SUFFIX}"
        try:
            # 0o600: Die Gemaelde zeigen Gaeste -- nur der Dienst-Benutzer liest.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            written = False
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                written = True
            finally:
                if not written:  # auch bei Abbruch keine halbe Datei liegen lassen
                    tmp.unlink(missing_ok=True)
            os.replace(tmp, target)
            self._fsync_dir()
        except OSError as exc:
            logger.warning("Gemaelde nicht gespeichert (%s).", type(exc).__name__)
            tmp.unlink(missing_ok=True)
            return None
        logger.info("Gemaelde gespeichert: %s (%d kB)", target.name, len(data) // 1024)
        return target

    def _target(self, scene_id: str, extension: str) -> Path:
        stamp = self._now().strftime("%Y%m%d-%H%M%S")
        safe = _SAFE_RE.sub("_", scene_id.lower()).strip("_") or "szene"
        candidate = self._dir / f"{stamp}_{safe}.{extension}"
        number = 2
        while candidate.exists():
            candidate = self._dir / f"{stamp}_{safe}-{number}.{extension}"
            number += 1
        return candidate

    def _fsync_dir(self) -> None:
        """Verzeichniseintrag sichern (POSIX; unter Windows nicht moeglich)."""
        if os.name != "posix":
            return
        fd = os.open(self._dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
