"""VCardPatcher -- ändert genau EINE Eigenschaft einer vCard (F16 E4, #1790).

Grundsätze (Spezifikation #1790 E4, Nachtrag #1822):
- Nur die Ziel-Eigenschaft wird angefasst. UID, PHOTO, X-*, weitere ADR/TEL/
  EMAIL und ihre TYPE-Parameter bleiben erhalten.
- Mehrdeutig (mehrere ADR/TEL/EMAIL ohne bzw. mit gleichem Typ) oder
  unsicheres Parsing (Adresse ohne PLZ, Datum nicht erkennbar): KEINE
  Vermutung, sondern :class:`VCardPatchQuestion` mit Rückfrage-Text.
- NOTE nur, wenn das Feld "Notiz" ausdrücklich gewählt wurde, und dann nur
  der Notiztext (F19 E2, #1936). Ein alter eigener Marker ``[Rolle: …]`` am
  Anfang wandert dabei nach X-ELDERBERRY-ROLE (lokale Rolle hat Vorrang).
  Vorher/Nachher zeigt den Text ohne Marker.
- Nach einer Typ-Auswahl nennt das Label den Typ des gewählten Eintrags.

Die Klasse arbeitet rein auf Text (vobject), ohne Netz -- dadurch testbar und
für Bestätigungsfrage und PUT identisch.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from elder_berry.tools.contact_change import FIELD_KINDS, ContactChange
from elder_berry.tools.eb_vcard_fields import ROLE_PROPERTY, EbVCardFields
from elder_berry.tools.patch_plan import PatchPlan

_PLZ_ADDRESS = re.compile(
    r"^(?P<street>.+?)[,\s]+(?:in\s+)?(?P<code>\d{4,5})\s+(?P<city>.+)$",
    re.IGNORECASE,
)
_PHONE = re.compile(r"^\+?[\d\s/().-]{4,}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DATE_DE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})?$")
_DATE_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

_KIND_TYPES: dict[str, frozenset[str]] = {
    "cell": frozenset({"CELL", "MOBILE"}),
    "home": frozenset({"HOME"}),
    "work": frozenset({"WORK"}),
}
_NON_VOICE = frozenset({"FAX", "PAGER", "MODEM"})
#: Wörter, mit denen Lera einen Eintrag eines Typs auswählen kann (S5-1).
_KIND_PICK_WORDS: dict[str, tuple[str, ...]] = {
    "home": ("privat", "privatadresse", "zuhause", "daheim", "festnetz", "home"),
    "work": ("arbeit", "arbeitsadresse", "dienstlich", "büro", "firma", "work"),
    "cell": ("handy", "mobil", "handynummer", "cell"),
}
_KIND_LABEL = {"cell": "Handy", "home": "privat", "work": "Arbeit"}
_NONE = "(keine)"


class VCardPatchQuestion(Exception):
    """Änderung nicht eindeutig -> Rückfrage an Lera statt Vermutung."""


class VCardValueQuestion(VCardPatchQuestion):
    """Der neue WERT fehlt oder ist unklar (Adresse ohne PLZ, Datum, Nummer).

    STOPP-5 S5-1b (#1838): bleibt bewusst zustandslos (kein zweiter
    Draft-Speicher); der Ablauf verlangt deshalb den ganzen Satz neu.
    """


class VCardPatchChoice(VCardPatchQuestion):
    """Mehrere passende Einträge -> echte Auswahl statt Freitext (STOPP-5).

    ``options``: (Index im Eintragsliste, Anzeige, Auswahlwörter). Der Index
    wird als ``ContactChange.target`` zurückgegeben, wenn Lera wählt.
    """

    def __init__(
        self, text: str, options: list[tuple[int, str, tuple[str, ...]]]
    ) -> None:
        super().__init__(text)
        self.options = options


class VCardPatcher:
    """Plant und erzeugt die Änderung genau einer vCard-Eigenschaft."""

    @classmethod
    def plan(cls, vcard_text: str, change: ContactChange, role: str = "") -> PatchPlan:
        """Wendet ``change`` auf ``vcard_text`` an.

        Args:
            role: Lokale Rolle des Kontakts (Vorrang vor einem alten
                Rollen-Marker in NOTE).

        Raises:
            VCardPatchQuestion: Mehrdeutig oder Wert nicht sicher erkannt.
        """
        import vobject

        card = vobject.readOne(vcard_text)
        change = cls._with_target_kind(card, change)
        before, after = cls._apply(card, change, role)
        return PatchPlan(
            label=change.label,
            before=before,
            after=after,
            new_vcard=str(card.serialize()),
        )

    # ── Werte normalisieren (auch für den rein lokalen Pfad) ───────────

    @staticmethod
    def normalize_address(value: str) -> tuple[str, str, str]:
        """``(Straße, PLZ, Ort)`` aus Freitext; unsicher -> Rückfrage."""
        text = value.strip().strip("'\"„“”").strip()
        m = _PLZ_ADDRESS.match(text)
        if not m:
            raise VCardValueQuestion(
                "Bei der Adresse bin ich mir nicht sicher. Bitte so: "
                "Straße Nr, PLZ Ort (z.B. Böhlener Straße 7, 04571 Rötha)."
            )
        if "," in m.group("city"):
            raise VCardValueQuestion(
                "Bitte nur Straße Nr, PLZ Ort angeben (ohne Bundesland/Land), "
                "z.B. Böhlener Straße 7, 04571 Rötha."
            )
        street = m.group("street").strip().rstrip(",")
        return street, m.group("code"), m.group("city").strip()

    @staticmethod
    def normalize_phone(value: str) -> str:
        text = value.strip()
        if not _PHONE.match(text) or not any(ch.isdigit() for ch in text):
            raise VCardValueQuestion(
                f"'{text}' sieht nicht wie eine Telefonnummer aus."
            )
        return text

    @staticmethod
    def normalize_email(value: str) -> str:
        text = value.strip()
        if not _EMAIL.match(text):
            raise VCardValueQuestion(f"'{text}' sieht nicht wie eine E-Mail aus.")
        return text

    @staticmethod
    def normalize_birthday(value: str) -> str:
        """``YYYY-MM-DD`` bzw. ``--MM-DD`` (ohne Jahr), wie der Pull es liest."""
        from datetime import date

        text = value.strip().rstrip(".")
        parts: tuple[int | None, int, int] | None = None
        if m := _DATE_ISO.match(text):
            parts = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        # "14.03" (ohne Jahr) wird zu "14.03." ergänzt, damit _DATE_DE greift.
        elif m := _DATE_DE.match(text + ("." if text.count(".") == 1 else "")):
            year = int(m.group(3)) if m.group(3) else None
            parts = (year, int(m.group(2)), int(m.group(1)))
        if parts is not None:
            year_, month, day = parts
            try:
                # Echtes Kalenderdatum prüfen (Codex PR #456): ohne Jahr gegen
                # ein Schaltjahr, damit der 29.02. erlaubt bleibt.
                date(year_ if year_ is not None else 2000, month, day)
            except ValueError:
                pass
            else:
                if year_ is None:
                    return f"--{month:02d}-{day:02d}"
                return f"{year_:04d}-{month:02d}-{day:02d}"
        raise VCardValueQuestion(
            f"Das Datum '{value.strip()}' erkenne ich nicht. Bitte z.B. 14.03.1990."
        )

    # ── intern ─────────────────────────────────────────────────────────

    @classmethod
    def _with_target_kind(cls, card: Any, change: ContactChange) -> ContactChange:
        """Typ des per Auswahl gewählten Eintrags ergänzen (F19 E7, #1854).

        Damit heißt es in der Bestätigung "Privatadresse" statt "Adresse". Die
        Wahl des Eintrags ändert das nicht: ``target`` hat immer Vorrang.
        """
        prop = {"address": "adr", "phone": "tel", "email": "email"}.get(change.field)
        if prop is None or change.kind or change.target < 0:
            return change
        lines = cls._candidates(card, prop)
        if change.target >= len(lines):
            return change  # _choose meldet den fehlenden Eintrag
        kind = cls._kind_of(lines[change.target])
        return replace(change, kind=kind) if kind in FIELD_KINDS[change.field] else change

    @classmethod
    def _candidates(cls, card: Any, prop: str) -> list[Any]:
        """Änderbare Einträge. Fax/Pager/Modem sind keine Sprechnummern: nie
        als Ziel wählen, sonst ginge die Faxnummer verloren (Codex PR #456)."""
        lines = list(card.contents.get(prop, []))
        if prop == "tel":
            return [line for line in lines if not cls._types(line) & _NON_VOICE]
        return lines

    @classmethod
    def _apply(cls, card: Any, change: ContactChange, role: str) -> tuple[str, str]:
        if change.field == "address":
            return cls._apply_address(card, change)
        if change.field == "phone":
            return cls._apply_multi(
                card, "tel", change, cls.normalize_phone(change.value), "Nummern"
            )
        if change.field == "email":
            return cls._apply_multi(
                card, "email", change, cls.normalize_email(change.value), "E-Mails"
            )
        if change.field == "birthday":
            new = cls.normalize_birthday(change.value)
            return cls._apply_single(card, "bday", new)
        if change.field != "note":
            # Rolle/Anrede sind lokal geführt (ContactUpdateFlow), nie per Patch.
            raise ValueError(f"Feld {change.field!r} wird nicht in der vCard gepatcht")
        if len(card.contents.get("note", [])) > 1:
            raise VCardPatchQuestion(
                "Dieser Kontakt hat mehrere Notizen in Nextcloud. Welche gemeint "
                "ist, kann ich nicht erkennen -- bitte in Nextcloud zusammenführen."
            )
        fields = EbVCardFields.of(card)
        EbVCardFields.move_marker(card, role)
        if not fields.has_marker and not fields.role_property and fields.role:
            # Altes Format "Rolle: X" als erste Zeile: Der neue Text ersetzt
            # sie, die Rolle bleibt als unsichtbare Eigenschaft erhalten.
            EbVCardFields.set_property(
                card, ROLE_PROPERTY, EbVCardFields.normalize(role) or fields.role
            )
        return cls._apply_single(card, "note", change.value.strip())

    @staticmethod
    def _types(line: Any) -> set[str]:
        return {str(t).upper() for t in line.params.get("TYPE", [])}

    @classmethod
    def _matching(cls, lines: list[Any], kind: str) -> list[Any]:
        wanted = _KIND_TYPES[kind]
        mobile = _KIND_TYPES["cell"]
        return [
            line
            for line in lines
            if cls._types(line) & wanted
            # TYPE=CELL,HOME ist ein privates Handy, kein Festnetz (Copilot #456).
            and (kind == "cell" or not cls._types(line) & mobile)
        ]

    @classmethod
    def _kind_of(cls, line: Any) -> str:
        labels = [k for k, t in _KIND_TYPES.items() if cls._types(line) & t]
        if "cell" in labels:
            return "cell"
        return labels[0] if labels else ""

    @classmethod
    def _choose(
        cls,
        lines: list[Any],
        targets: list[Any],
        change: ContactChange,
        show: Any,
        what: str,
    ) -> Any:
        """Ziel-Eintrag bestimmen: per ``target``-Index, eindeutig oder Auswahl.

        Raises:
            VCardPatchChoice: mehrere passen -- nummerierte Auswahl.
            VCardPatchQuestion: gewählter Eintrag existiert nicht mehr.
        """
        if change.target >= 0:
            if change.target >= len(lines):
                raise VCardPatchQuestion(
                    "Diesen Eintrag gibt es inzwischen nicht mehr. Bitte noch einmal."
                )
            return lines[change.target]
        if len(targets) <= 1:
            return targets[0] if targets else None
        options = []
        for line in targets:
            kind = cls._kind_of(line)
            label = _KIND_LABEL.get(kind, "ohne Typ")
            options.append(
                (lines.index(line), f"{label}: {show(line)}", _KIND_PICK_WORDS.get(kind, ()))
            )
        raise VCardPatchChoice(f"Es gibt {len(targets)} {what}. Welche?", options)

    @classmethod
    def _apply_address(cls, card: Any, change: ContactChange) -> tuple[str, str]:
        import vobject

        from elder_berry.tools.carddav_sync import CardDAVSyncClient

        street, code, city = cls.normalize_address(change.value)
        new_value = vobject.vcard.Address(street=street, code=code, city=city)
        after = CardDAVSyncClient.adr_to_freetext(new_value)
        lines = list(card.contents.get("adr", []))
        targets = cls._matching(lines, change.kind) if change.kind else lines
        target = cls._choose(
            lines,
            targets,
            change,
            lambda line: CardDAVSyncClient.adr_to_freetext(line.value),
            "Adressen",
        )
        if target is not None:
            before = CardDAVSyncClient.adr_to_freetext(target.value) or _NONE
            target.value = new_value
            return before, after
        line = card.add("adr")
        line.value = new_value
        if change.kind:
            line.type_param = change.kind.upper()
        return _NONE, after

    @classmethod
    def _apply_multi(
        cls, card: Any, prop: str, change: ContactChange, value: str, what: str
    ) -> tuple[str, str]:
        lines = cls._candidates(card, prop)  # Stand VOR dem Hinzufügen
        if change.add:
            line = card.add(prop)
            line.value = value
            if change.kind:
                line.type_param = change.kind.upper()
            current = ", ".join(str(x.value) for x in lines) or _NONE
            return current, f"{current} + {value}" if current != _NONE else value
        targets = cls._matching(lines, change.kind) if change.kind else lines
        target = cls._choose(lines, targets, change, lambda line: str(line.value), what)
        if target is not None:
            before = str(target.value)
            target.value = value
            return before, value
        line = card.add(prop)
        line.value = value
        if change.kind:
            line.type_param = change.kind.upper()
        return _NONE, value

    @staticmethod
    def _apply_single(card: Any, prop: str, value: str) -> tuple[str, str]:
        if hasattr(card, prop):
            line = getattr(card, prop)
            before = str(line.value)
            line.value = value
            return before or _NONE, value
        card.add(prop).value = value
        return _NONE, value
