"""FetchedVCard -- eine geladene vCard mit Ort und ETag (F16, #1790)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FetchedVCard:
    """Eine geladene vCard mit Ort und ETag (für den If-Match-PUT)."""

    href: str
    etag: str
    text: str
