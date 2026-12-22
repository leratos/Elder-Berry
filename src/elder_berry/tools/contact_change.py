"""ContactChange / PatchPlan -- DTOs für "Kontakte bearbeiten" (F16, #1790).

``ContactChange`` beschreibt GENAU EINE gewünschte Änderung an einem Kontakt
(Feld aus K1: Adresse, Telefon, E-Mail, Geburtstag, Notiz). ``PatchPlan`` ist
das Ergebnis der Planung gegen die aktuelle vCard: Vorher/Nachher-Text für die
Bestätigung und die fertige neue vCard für den PUT.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

FieldName = Literal[
    "address", "phone", "email", "birthday", "note", "role", "formality"
]

#: Elder-Berry-eigene Felder: nur lokal geändert, der Sync überträgt sie
#: (Rollen-Marker in NOTE bzw. X-ELDERBERRY-FORMALITY).
LOCAL_FIELDS: frozenset[str] = frozenset({"role", "formality"})

#: Anrede-Synonyme -> gespeicherter Wert (auch von contact_add genutzt).
FORMALITY_FOERMLICH = frozenset({"förmlich", "formell", "sie", "höflich", "distanziert"})
FORMALITY_LOCKER = frozenset(
    {
        "locker",
        "informell",
        "du",
        "persönlich",
        "freundschaftlich",
        "casual",
        "vertraut",
        "familiär",
    }
)

#: Typ-Kürzel je Feld: "" = ohne Typangabe, sonst vCard-TYPE (klein).
FIELD_KINDS: dict[str, tuple[str, ...]] = {
    "address": ("home", "work"),
    "phone": ("cell", "home", "work"),
    "email": ("home", "work"),
    "birthday": (),
    "note": (),
    "role": (),
    "formality": (),
}

_LABELS: dict[tuple[str, str], str] = {
    ("address", ""): "Adresse",
    ("address", "home"): "Privatadresse",
    ("address", "work"): "Arbeitsadresse",
    ("phone", ""): "Telefonnummer",
    ("phone", "cell"): "Handynummer",
    ("phone", "home"): "Festnetznummer",
    ("phone", "work"): "Arbeitsnummer",
    ("email", ""): "E-Mail",
    ("email", "home"): "private E-Mail",
    ("email", "work"): "Arbeits-E-Mail",
    ("birthday", ""): "Geburtstag",
    ("note", ""): "Notiz",
    ("role", ""): "Rolle",
    ("formality", ""): "Anrede",
}


@dataclass(frozen=True)
class ContactChange:
    """Eine gewünschte Änderung an genau einem Feld eines Kontakts."""

    field: FieldName
    value: str
    kind: str = ""
    """vCard-Typ (``home``/``work``/``cell``) oder leer."""
    add: bool = False
    """``True`` = zusätzlichen Eintrag anlegen statt ersetzen (TEL/EMAIL)."""

    @property
    def label(self) -> str:
        base = _LABELS.get((self.field, self.kind), _LABELS[(self.field, "")])
        return f"zusätzliche {base}" if self.add else base

    def as_command_key(self) -> str:
        """Feldwort, das der formale Parser wieder genau so versteht (Pick)."""
        key = f"{self.field}:{self.kind}" if self.kind else self.field
        return f"+{key}" if self.add else key


@dataclass(frozen=True)
class ParsedUpdate:
    """Ergebnis des Parsers: wer, was -- oder ein Problem für die Rückfrage."""

    contact_id: int | None = None
    names: tuple[str, ...] = ()
    """Namens-Kandidaten in Suchreihenfolge (Genitiv: erst ohne, dann mit s)."""
    change: ContactChange | None = None
    problem: str = ""
    """Nicht leer = freundliche Rückfrage/Absage statt Änderung."""


@dataclass(frozen=True)
class PatchPlan:
    """Geplante Änderung: was die Bestätigung zeigt und was geschrieben wird."""

    label: str
    before: str
    after: str
    new_vcard: str = ""
    """Komplette neue vCard (nur Nextcloud-Pfad)."""

    @property
    def unchanged(self) -> bool:
        return self.before == self.after
