"""EbVCardFields -- Elder-Berry-eigene Felder einer vCard (F19, elder-berry#1936).

Rolle und Anrede liegen in Nextcloud unsichtbar als ``X-ELDERBERRY-ROLE`` und
``X-ELDERBERRY-FORMALITY``. NOTE gehört Lera: Saleria schreibt dort keinen
Rollen-Marker mehr. Frühere Versionen setzten ``[Rolle: X]`` an den Anfang der
NOTE; dieser eigene Marker wird noch gelesen und beim nächsten Schreiben
entfernt (Migration).

Lesereihenfolge der Rolle:

1. ``X-ELDERBERRY-ROLE``
2. eigener Marker ``[Rolle: X]``, nur ganz am Anfang der NOTE
3. altes Format ``Rolle: X``, nur als erste Zeile. Es bleibt immer Teil der
   Notiz, weil es auch von Lera stammen kann.

Reine vobject-Logik ohne Netz, genutzt von CardDAVSyncClient und VCardPatcher.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

ROLE_PROPERTY = "X-ELDERBERRY-ROLE"
FORMALITY_PROPERTY = "X-ELDERBERRY-FORMALITY"
DEFAULT_FORMALITY = "förmlich"

#: Eigener Marker samt EINEM direkt folgenden Leerzeichen oder Umbruch.
_MARKER = re.compile(r"^\[Rolle: ([^\]\n]*)\](?:\r\n|\n| )?")
_OLD_ROLE_LINE = re.compile(r"^Rolle: ([^\r\n]+)")


@dataclass(frozen=True)
class EbVCardFields:
    """Was eine vCard an Elder-Berry-Feldern enthält (Momentaufnahme)."""

    role_property: str
    """Wert von X-ELDERBERRY-ROLE, leer wenn nicht vorhanden."""
    formality_property: str
    """Wert von X-ELDERBERRY-FORMALITY, leer wenn nicht vorhanden."""
    has_marker: bool
    """Eigener Marker steht noch am Anfang der NOTE (Migration offen)."""
    role: str
    """Rolle nach der Lesereihenfolge oben."""
    note: str
    """Notiztext ohne eigenen Marker, sonst zeichengleich."""

    @classmethod
    def of(cls, card: Any) -> EbVCardFields:
        """Liest die Felder aus einer geparsten vCard."""
        text = str(card.note.value) if hasattr(card, "note") else ""
        role_property = cls._read(card, ROLE_PROPERTY)
        marker = _MARKER.match(text)
        role = role_property
        if not role and marker:
            role = marker.group(1).strip()
        elif not role and (old := _OLD_ROLE_LINE.match(text)):
            role = old.group(1).strip()
        return cls(
            role_property=role_property,
            formality_property=cls._read(card, FORMALITY_PROPERTY),
            has_marker=marker is not None,
            role=role,
            note=text[marker.end() :] if marker else text,
        )

    @classmethod
    def of_text(cls, vcard_text: str) -> EbVCardFields:
        """Wie :meth:`of`, aus vCard-Text (wirft bei nicht lesbarer vCard)."""
        import vobject

        return cls.of(vobject.readOne(vcard_text))

    def needs_update(self, role: str, formality: str) -> bool:
        """Weichen lokale Rolle/Anrede ab oder steht noch ein Marker?

        Lokal führt. Eine leere lokale Rolle löscht nichts in Nextcloud, eine
        fehlende Anrede dort zählt als "förmlich" (E3).
        """
        return (
            self.has_marker
            or bool(self.normalize(role) and self.normalize(role) != self.role_property)
            or (formality.strip() or DEFAULT_FORMALITY)
            != (self.formality_property or DEFAULT_FORMALITY)
        )

    @staticmethod
    def normalize(role: str) -> str:
        """Rolle so, wie sie nach dem Rundlauf durch die vCard aussieht."""
        return "\n".join(role.strip().splitlines())

    # ── Schreiben ──────────────────────────────────────────────────────

    @classmethod
    def write(cls, card: Any, role: str, formality: str) -> None:
        """Rolle und Anrede setzen, eigenen Marker aus NOTE entfernen (E1/E3).

        "förmlich" kommt nicht in eine Karte ohne Anrede (B5).
        """
        cls.move_marker(card, role)
        wanted_role = cls.normalize(role)
        if wanted_role and wanted_role != cls._read(card, ROLE_PROPERTY):
            cls.set_property(card, ROLE_PROPERTY, wanted_role)
        wanted = formality.strip() or DEFAULT_FORMALITY
        if wanted != (cls._read(card, FORMALITY_PROPERTY) or DEFAULT_FORMALITY):
            cls.set_property(card, FORMALITY_PROPERTY, wanted)

    @classmethod
    def move_marker(cls, card: Any, role: str) -> None:
        """Eigenen Marker aus NOTE nach X-ELDERBERRY-ROLE übernehmen.

        Vorrang: lokale Rolle, dann vorhandene Eigenschaft, dann Marker. Der
        übrige Notiztext bleibt zeichengleich; bleibt nichts übrig, entfällt
        NOTE. Ohne Marker passiert nichts.
        """
        fields = cls.of(card)
        if not fields.has_marker:
            return
        if new_role := cls.normalize(role) or fields.role:
            cls.set_property(card, ROLE_PROPERTY, new_role)
        if fields.note.strip():
            card.note.value = fields.note
        else:
            card.remove(card.note)

    @staticmethod
    def set_property(card: Any, name: str, value: str) -> None:
        """Eigenschaft auf genau einen Eintrag mit ``value`` setzen."""
        for child in list(card.getChildren()):
            if child.name.upper() == name:
                card.remove(child)
        card.add(name.lower()).value = value

    @staticmethod
    def _read(card: Any, name: str) -> str:
        for child in card.getChildren():
            if child.name.upper() == name:
                return str(child.value).strip()
        return ""
