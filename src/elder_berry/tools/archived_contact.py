"""ArchivedContact – eine gelesene Sicherungskopie (F20 E1, elder-berry#1945).

Reine Leseseite zu :class:`DeletedContactArchive`. Der vCard-Text bleibt
zeichengleich (Foto); nur eine fehlende UID wird fürs Zurückschreiben ergänzt.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from elder_berry.tools.eb_vcard_fields import EbVCardFields

RESTORED_UID_PREFIX = "elderberry-restored-"

_NAMESPACE = uuid.NAMESPACE_URL
_END_RE = re.compile(r"^END:VCARD", re.IGNORECASE | re.MULTILINE)
_EMPTY_UID_RE = re.compile(r"^UID(?:;[^:\r\n]*)?:[ \t]*(?=\r?$)", re.IGNORECASE | re.MULTILINE)


def stable_id(value: str) -> str:
    """uuid5 zu ``value``: gleicher Wert, gleiche ID, nur unbedenkliche Zeichen."""
    return str(uuid.uuid5(_NAMESPACE, value))


@dataclass(frozen=True)
class ArchivedContact:
    """Eine Sicherungskopie mit den Merkmalen zum Wiedererkennen."""

    key: str
    """"<Zeitstempel>-<id>", der Dateiname ohne Endung."""
    deleted_at: datetime
    """Zeitpunkt der Sicherung (UTC)."""
    contact_id: int
    name: str
    uid: str
    """UID der Karte, leer wenn sie keine hat (B6)."""
    has_photo: bool
    text: str
    """vCard-Text, zeichengleich wie gesichert."""
    role: str = ""
    phone: str = ""
    address: str = ""
    """"PLZ Ort", für die Rückfrage."""

    @classmethod
    def parse(
        cls, key: str, deleted_at: datetime, contact_id: int, text: str
    ) -> ArchivedContact:
        """Merkmale aus dem vCard-Text lesen.

        Raises:
            ValueError: Karte nicht lesbar oder ohne Namen. Die Meldung
                enthält bewusst keinen Karteninhalt.
        """
        import vobject

        try:
            card = vobject.readOne(text)
            name = " ".join(str(card.fn.value).split()) if hasattr(card, "fn") else ""
            uid = str(card.uid.value).strip() if hasattr(card, "uid") else ""
            has_photo = any(p.value for p in card.contents.get("photo", []))
            role = EbVCardFields.of(card).role
            phone = cls._first_phone(card)
            address = cls._city(card)
        except Exception as exc:  # noqa: BLE001 -- vobject wirft je nach Defekt alles Mögliche
            raise ValueError(f"vCard nicht lesbar ({type(exc).__name__})") from None
        if not name:
            raise ValueError("vCard ohne Namen")
        return cls(
            key=key,
            deleted_at=deleted_at,
            contact_id=contact_id,
            name=name,
            uid=uid,
            has_photo=has_photo,
            text=text,
            role=role,
            phone=phone,
            address=address,
        )

    @property
    def restore_uid(self) -> str:
        """UID, unter der die Karte zurückgeschrieben wird.

        Ohne eigene UID aus dem key abgeleitet: Ein zweiter Versuch trifft so
        dieselbe Karte, statt eine Kopie anzulegen.
        """
        return self.uid or f"{RESTORED_UID_PREFIX}{stable_id(self.key)}"

    @property
    def restore_text(self) -> str:
        """Text fürs Zurückschreiben: zeichengleich, nur eine fehlende UID ergänzt.

        Nextcloud lehnt Karten ohne UID ab (B5/B6).
        """
        if self.uid:
            return self.text
        line = f"UID:{self.restore_uid}"
        if _EMPTY_UID_RE.search(self.text):
            return _EMPTY_UID_RE.sub(line, self.text, count=1)
        ends = list(_END_RE.finditer(self.text))
        if not ends:  # nicht erreichbar: parse() verlangt eine ganze Karte
            return self.text
        newline = "\r\n" if "\r\n" in self.text else "\n"
        at = ends[-1].start()
        return f"{self.text[:at]}{line}{newline}{self.text[at:]}"

    @staticmethod
    def _first_phone(card: Any) -> str:
        for tel in card.contents.get("tel", []):
            if number := str(tel.value).strip():
                return number
        return ""

    @staticmethod
    def _city(card: Any) -> str:
        if not hasattr(card, "adr"):
            return ""
        adr = card.adr.value
        parts = (getattr(adr, "code", ""), getattr(adr, "city", ""))
        return " ".join(str(p) for p in parts if p)
