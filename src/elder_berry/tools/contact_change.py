"""ContactChange -- DTO für "Kontakte bearbeiten" (F16, #1790).

``ContactChange`` beschreibt GENAU EINE gewünschte Änderung an einem Kontakt
(Adresse, Telefon, E-Mail, Geburtstag, Notiz, Rolle, Anrede). Die Planung
gegen die vCard liefert ``PatchPlan`` (patch_plan.py), der Parser
``ParsedUpdate`` (parsed_update.py) -- eine Klasse pro Datei (AGENTS.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

FieldName = Literal[
    "address", "phone", "email", "birthday", "note", "role", "formality"
]

#: Elder-Berry-eigene Felder: nur lokal geändert, der Sync überträgt sie
#: (unsichtbar als X-ELDERBERRY-ROLE bzw. X-ELDERBERRY-FORMALITY, F19).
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
    target: int = -1
    """Index des zu ändernden Eintrags (aus einer Typ-Auswahl, STOPP-5
    #1837 S5-1); -1 = nach Typ bzw. eindeutig wählen."""

    @property
    def label(self) -> str:
        base = _LABELS.get((self.field, self.kind), _LABELS[(self.field, "")])
        return f"zusätzliche {base}" if self.add else base

    def as_command_key(self) -> str:
        """Feldwort, das der formale Parser wieder genau so versteht (Pick)."""
        key = f"{self.field}:{self.kind}" if self.kind else self.field
        if self.target >= 0:
            key = f"{key}@{self.target}"
        return f"+{key}" if self.add else key
