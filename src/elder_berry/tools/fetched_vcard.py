"""FetchedVCard -- eine geladene vCard mit Ort und ETag (F16, #1790)."""

from __future__ import annotations

from dataclasses import dataclass

#: Präfix der Ersatz-UID für vCards ohne UID (Dateiname, #1806 P4). Hier im
#: neutralen Modul, damit carddav_sync und das Lösch-Archiv es teilen, ohne
#: sich gegenseitig zu importieren (CodeQL py/unsafe-cyclic-import, PR #461).
FILENAME_UID_PREFIX = "href:"


@dataclass(frozen=True)
class FetchedVCard:
    """Eine geladene vCard mit Ort und ETag (für den If-Match-PUT)."""

    href: str
    etag: str
    text: str
