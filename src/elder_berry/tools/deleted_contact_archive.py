"""DeletedContactArchive – Sicherungskopie vor jedem Kontakt-Löschen (F17 E3).

Vor JEDEM Entfernen eines Kontakts (Löschen mit Rückfrage, Lösch-Abgleich
beim Sync, Reset) wird eine .vcf-Datei im Ordner ``deleted_contacts`` neben
der ``contacts.db`` geschrieben. Scheitert das, wird nicht gelöscht.

Grund: Nextcloud Contacts hat (Annahme, B8 in elder-berry#1906) keinen
Papierkorb, und nach einem Lösch-Abgleich kann die lokale Kopie die letzte
sein.

- Dateiname aus Zeitstempel (UTC) und lokaler id, ohne Personennamen.
- Ordner 0700, Datei 0600 (unter Windows wirkt chmod nur eingeschränkt).
- Aufbewahrung 30 Tage; :meth:`cleanup` läuft beim nächsten Sync und wirft
  nie.
- Wiederherstellen: Datei in Nextcloud Contacts importieren, dann
  "kontakte sync". Einen eigenen Befehl dafür gibt es nicht.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from elder_berry.tools.fetched_vcard import FILENAME_UID_PREFIX

if TYPE_CHECKING:
    from elder_berry.tools.contact_store import Contact, ContactStore

#: Kontakt -> vCard-Text (``CardDAVSyncClient.contact_to_vcard``). Injiziert,
#: damit dieses Modul carddav_sync nicht importiert (kein Importzyklus,
#: CodeQL py/unsafe-cyclic-import, PR #461).
VCardConverter = Callable[["Contact", str], str]

logger = logging.getLogger(__name__)

#: V-1 (elder-berry#1909): Sicherungskopien 30 Tage aufbewahren.
RETENTION_DAYS = 30

ARCHIVE_DIR_NAME = "deleted_contacts"

_STAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"
_FILE_RE = re.compile(r"^(\d{8}T\d{12}Z)-(\d+)\.vcf$")


class DeletedContactArchiveError(Exception):
    """Sicherungskopie konnte nicht geschrieben werden -> nicht löschen."""


class DeletedContactArchive:
    """Schreibt und räumt die .vcf-Sicherungskopien gelöschter Kontakte."""

    def __init__(
        self,
        directory: Path,
        retention_days: int = RETENTION_DAYS,
        clock: Callable[[], datetime] | None = None,
        to_vcard: VCardConverter | None = None,
    ) -> None:
        self._dir = directory
        self._to_vcard = to_vcard
        self._retention = timedelta(days=retention_days)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @classmethod
    def for_store(
        cls, contact_store: ContactStore, to_vcard: VCardConverter | None = None
    ) -> DeletedContactArchive | None:
        """Archiv neben der contacts.db oder None (z.B. Store-Attrappe).

        Ohne Archiv löscht kein Pfad: Aufrufer behandeln None wie eine
        gescheiterte Sicherung.
        """
        db_path = getattr(contact_store, "db_path", None)
        if not isinstance(db_path, Path):
            return None
        return cls(db_path.parent / ARCHIVE_DIR_NAME, to_vcard=to_vcard)

    @property
    def directory(self) -> Path:
        return self._dir

    def save(self, contact_id: int, vcard_text: str) -> Path:
        """vCard-Text unverändert sichern (z.B. aus Nextcloud, mit Foto).

        Raises:
            DeletedContactArchiveError: Ordner/Datei nicht schreibbar.
        """
        if not vcard_text.strip():
            raise DeletedContactArchiveError("leere vCard, nichts zu sichern")
        stamp = self._clock().astimezone(timezone.utc).strftime(_STAMP_FORMAT)
        path = self._dir / f"{stamp}-{int(contact_id)}.vcf"
        try:
            self._ensure_dir()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(vcard_text)
            os.chmod(path, 0o600)
        except OSError as exc:
            raise DeletedContactArchiveError(
                f"Sicherungskopie nicht geschrieben: {exc}"
            ) from exc
        logger.info("Sicherungskopie Kontakt-id %d: %s", contact_id, path.name)
        return path

    def save_contact(self, contact: Contact) -> Path:
        """Lokalen Kontakt als vCard sichern (ohne Foto, mit Rolle/Notiz/Anrede).

        Eine Ersatz-UID ``href:<Datei>`` (vCard ohne UID in Nextcloud) kommt
        NICHT in die Sicherung, sondern eine frische echte UID: Nach dem
        Import wäre ``UID:href:b`` sonst eine echte UID, die über den
        Dateinamen nie gefunden wird (N2, elder-berry#1920).

        Raises:
            DeletedContactArchiveError: Ordner/Datei nicht schreibbar oder
                Kontakt nicht in eine vCard umwandelbar (N1: ein defekter
                Kontakt darf den Sync nicht abbrechen).
        """
        if self._to_vcard is None:
            raise DeletedContactArchiveError("kein vCard-Umwandler, nichts gesichert")
        uid = contact.vcard_uid
        if uid.startswith(FILENAME_UID_PREFIX):
            uid = f"elderberry-restored-{uuid.uuid4()}"
        try:
            text = self._to_vcard(contact, uid)
        except Exception as exc:  # noqa: BLE001 -- jeder Umwandlungsfehler = keine Sicherung
            raise DeletedContactArchiveError(
                f"Kontakt-id {contact.id} nicht als vCard sicherbar: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        return self.save(contact.id, text)

    def cleanup(self) -> int:
        """Sicherungskopien älter als die Aufbewahrung löschen. Wirft nie.

        Returns:
            Anzahl gelöschter Dateien.
        """
        try:
            if not self._dir.is_dir():
                return 0
            cutoff = self._clock().astimezone(timezone.utc) - self._retention
            removed = 0
            for path in self._dir.iterdir():
                match = _FILE_RE.match(path.name)
                if match is None:
                    continue
                written = datetime.strptime(match.group(1), _STAMP_FORMAT).replace(
                    tzinfo=timezone.utc
                )
                if written < cutoff:
                    path.unlink()
                    removed += 1
            if removed:
                logger.info("Sicherungskopien: %d älter als %s entfernt", removed, self._retention)
            return removed
        except (OSError, ValueError) as exc:
            logger.warning("Sicherungskopien aufräumen fehlgeschlagen: %s", exc)
            return 0

    def _ensure_dir(self) -> None:
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self._dir, 0o700)
