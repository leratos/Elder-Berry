"""ContactUpdateParser -- versteht Änderungswünsche an Kontakten (F16 E1/E2).

Formale Formen (E1, ``CONTACT_UPDATE_PATTERN``):
    kontakt [ändern|bearbeiten|update|aktualisieren] #<ID>[:] feld=wert
    kontakt #<ID> feld: wert
    kontakt [ändern …] <Name>: feld=wert

Natürliche Formen (E2, ``CONTACT_UPDATE_NATURAL_PATTERNS``):
    ändere|ändre|aktualisiere <Name>s <Feld> auf|in|zu|nach <Wert>
    ändere [die|den|das] <Feld> von|für <Name> auf|in|zu|nach <Wert>
    <Name>s <Feld> ist jetzt <Wert>
    <Name> ist umgezogen nach|in <Wert>            (Feld = Adresse)
    neue|zusätzliche <Feld> von|für <Name>: <Wert>  / … ist <Wert>

Felder aus K1 (Adresse, Telefon, E-Mail, Geburtstag, Notiz) mit Typen, dazu
Rolle und Anrede (lokal geführt, Nachpflege Lera 2026-12-22)
(Handy/Festnetz/Arbeit, privat/Arbeit). Genau EIN Feld pro Befehl.
"""

from __future__ import annotations

import re

from elder_berry.tools.contact_change import FIELD_KINDS, ContactChange, FieldName
from elder_berry.tools.parsed_update import ParsedUpdate

#: Feldwort -> (Feld, Typ). Nur K1 (#1790).
FIELD_WORDS: dict[str, tuple[FieldName, str]] = {
    "adresse": ("address", ""),
    "anschrift": ("address", ""),
    "privatadresse": ("address", "home"),
    "wohnadresse": ("address", "home"),
    "heimadresse": ("address", "home"),
    "arbeitsadresse": ("address", "work"),
    "firmenadresse": ("address", "work"),
    "dienstadresse": ("address", "work"),
    "telefon": ("phone", ""),
    "telefonnummer": ("phone", ""),
    "nummer": ("phone", ""),
    "tel": ("phone", ""),
    "handy": ("phone", "cell"),
    "handynummer": ("phone", "cell"),
    "mobil": ("phone", "cell"),
    "mobilnummer": ("phone", "cell"),
    "festnetz": ("phone", "home"),
    "festnetznummer": ("phone", "home"),
    "privatnummer": ("phone", "home"),
    "arbeitsnummer": ("phone", "work"),
    "dienstnummer": ("phone", "work"),
    "diensttelefon": ("phone", "work"),
    "email": ("email", ""),
    "e-mail": ("email", ""),
    "mail": ("email", ""),
    "mailadresse": ("email", ""),
    "e-mail-adresse": ("email", ""),
    "emailadresse": ("email", ""),
    "private e-mail": ("email", "home"),
    "private email": ("email", "home"),
    "privatmail": ("email", "home"),
    "arbeitsmail": ("email", "work"),
    "dienstmail": ("email", "work"),
    "arbeits-e-mail": ("email", "work"),
    "geburtstag": ("birthday", ""),
    "geburtsdatum": ("birthday", ""),
    "notiz": ("note", ""),
    "notizen": ("note", ""),
    "anmerkung": ("note", ""),
    "vermerk": ("note", ""),
    "rolle": ("role", ""),
    "beziehung": ("role", ""),
    "anrede": ("formality", ""),
}

#: Bewusst NICHT änderbar in F16 (K1): freundliche Absage statt Fallthrough.
NAME_WORDS = frozenset({"name", "namen", "vorname", "nachname"})

ALLOWED_DISPLAY = "Adresse, Telefon, E-Mail, Geburtstag, Notiz, Rolle, Anrede"

_FIELD_ALT = "|".join(
    re.escape(w)
    for w in sorted(
        set(FIELD_WORDS) | NAME_WORDS | {"name", "namen"},
        key=len,
        reverse=True,
    )
)
_VERB = r"(?:ändere|ändre|änder|aendere|aendre|aktualisiere|aktualisier)"
_TARGET = r"(?:auf|in|zu|nach)"
_NO_ARTICLE = (
    r"(?!(?:die|der|das|den|dem|des|ein|eine[mnrs]?|kein|keine[mnrs]?"
    r"|mein|meine[mnrs]?|dein|deine[mnrs]?|sein|seine[mnrs]?|ihr|ihre[mnrs]?"
    r"|unser|unsere[mnrs]?|euer|eure[mnrs]?)\s)"
)

CONTACT_UPDATE_PATTERN = re.compile(
    r"^kontakt\s+(?:(?:ändern|aendern|bearbeiten|update|aktualisieren)\s+)?"
    r"(?:#?(?P<id>\d+)\s*:?\s*|#?(?P<name>[^:=#\n]+?)\s*:\s*)"
    r"(?P<key>\+?[\wäöüÄÖÜß-]+(?::(?:home|work|cell))?(?:@\d+)?)\s*[=:]\s*(?P<value>.+)$",
    re.IGNORECASE | re.DOTALL,
)

CONTACT_UPDATE_NATURAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # ändere Lisas Adresse auf …
    re.compile(
        rf"^(?:bitte\s+)?{_VERB}\s+{_NO_ARTICLE}(?P<gen>\S.*?)\s+"
        rf"(?P<field>{_FIELD_ALT})\s+{_TARGET}\s+(?P<value>.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
    # ändere die Adresse von Lisa auf …
    re.compile(
        rf"^(?:bitte\s+)?{_VERB}\s+(?:(?:die|den|das|seine|ihre)\s+)?"
        rf"(?P<field>{_FIELD_ALT})\s+(?:von|für)\s+(?P<name>.+?)\s+"
        rf"{_TARGET}\s+(?P<value>.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
    # Lisas Adresse ist jetzt …
    re.compile(
        rf"^{_NO_ARTICLE}(?P<gen>\S.*?)\s+(?P<field>{_FIELD_ALT})\s+ist\s+jetzt\s+"
        r"(?P<value>.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
    # Lisa ist umgezogen nach …
    re.compile(
        rf"^{_NO_ARTICLE}(?P<name>\S.*?)\s+ist\s+umgezogen\s+(?:nach|in|zu)\s+"
        r"(?P<value>.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
    # Lisa ist umgezogen.  (Ziel fehlt -> ganzen Satz verlangen, S5-1b)
    re.compile(
        rf"^{_NO_ARTICLE}(?P<moved>\S.*?)\s+ist\s+umgezogen\s*[.!]?$",
        re.IGNORECASE,
    ),
    # neue Handynummer für Lisa: … / zusätzliche E-Mail von Lisa ist …
    re.compile(
        r"^(?P<new>neue[nrs]?|zusätzliche[nrs]?|weitere[nrs]?)\s+"
        rf"(?P<field>{_FIELD_ALT})\s+(?:von|für)\s+(?P<name>.+?)"
        r"(?:\s*:\s*|\s+(?P<ist>ist)\s+)(?P<value>.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
)

_ONE_FIELD_HINT = re.compile(r",\s*\+?[\wäöüß-]+(?::\w+)?\s*=", re.IGNORECASE)


class ContactUpdateParser:
    """Zerlegt einen Änderungssatz in Kontakt-Ziel und genau eine Änderung."""

    @classmethod
    def parse_formal(cls, text: str) -> ParsedUpdate | None:
        m = CONTACT_UPDATE_PATTERN.match(text.strip())
        if not m:
            return None
        value = m.group("value").strip()
        names: tuple[str, ...] = ()
        contact_id = int(m.group("id")) if m.group("id") else None
        if contact_id is None:
            names = (m.group("name").strip(),)
        change, problem = cls._change(m.group("key"), value, add=False)
        # Freitext (Notiz/Rolle) darf "x=y" enthalten -- sonst scheiterte z.B.
        # "WLAN=Gastnetz" nach der Listen-Auswahl (Codex PR #456).
        free_text = change is not None and change.field in ("note", "role")
        if not free_text and _ONE_FIELD_HINT.search(value):
            return ParsedUpdate(
                problem="Bitte immer nur ein Feld pro Befehl ändern."
            )
        return ParsedUpdate(
            contact_id=contact_id, names=names, change=change, problem=problem
        )

    @classmethod
    def parse_natural(cls, text: str) -> ParsedUpdate | None:
        # Satzzeichen am Ende NICHT pauschal entfernen: bei Notiz/Rolle
        # gehören sie zum Wert ("… anrufen!", "..."), Codex PR #456.
        stripped = text.strip()
        for pattern in CONTACT_UPDATE_NATURAL_PATTERNS:
            m = pattern.match(stripped)
            if not m:
                continue
            groups = m.groupdict()
            if groups.get("moved"):
                name = groups["moved"].strip()
                return ParsedUpdate(
                    names=(name,),
                    problem=(
                        f"Wohin ist {name} umgezogen? Sag bitte den ganzen Satz, "
                        f"z.B. '{name} ist umgezogen nach Musterweg 3, 04109 Leipzig'."
                    ),
                    ask_full_sentence=True,
                )
            if groups.get("gen"):
                names = cls.genitive_candidates(groups["gen"])
            else:
                names = (groups["name"].strip(),)
            key = groups.get("field") or "adresse"
            add = bool(groups.get("new")) and groups["new"].lower().startswith(
                ("zusätzlich", "weitere")
            )
            change, problem = cls._change(key, groups["value"], add=add)
            if groups.get("ist") and not cls._is_complete_contact_value(change):
                # "Neue Mail von Chef ist da" ist Chat, keine Änderung.
                continue
            return ParsedUpdate(names=names, change=change, problem=problem)
        return None

    @staticmethod
    def _is_complete_contact_value(change: ContactChange | None) -> bool:
        """Für die "ist"-Form: nur vollständige Telefonnummer oder E-Mail."""
        from elder_berry.tools.vcard_patcher import VCardPatcher, VCardPatchQuestion

        if change is None or change.field not in ("phone", "email"):
            return False
        try:
            if change.field == "phone":
                VCardPatcher.normalize_phone(change.value)
            else:
                VCardPatcher.normalize_email(change.value)
        except VCardPatchQuestion:
            return False
        return True

    @staticmethod
    def genitive_candidates(word: str) -> tuple[str, ...]:
        """"Lisas" -> ("Lisa", "Lisas"); "Klaus'" -> ("Klaus",)."""
        word = word.strip()
        if word.endswith(("'", "’")):
            return (word[:-1],)
        if len(word) > 2 and word.lower().endswith("s"):
            return (word[:-1], word)
        return (word,)

    @classmethod
    def _change(
        cls, key: str, value: str, add: bool
    ) -> tuple[ContactChange | None, str]:
        raw = key.strip().lower()
        if raw.startswith("+"):
            add, raw = True, raw[1:]
        target = -1
        if "@" in raw:
            raw, _, idx = raw.partition("@")
            target = int(idx) if idx.isdigit() else -1
        field_kind = cls._resolve_key(raw)
        if field_kind is None:
            if raw in NAME_WORDS:
                return None, (
                    "Den Namen kann ich (noch) nicht ändern -- nur "
                    f"{ALLOWED_DISPLAY}."
                )
            return None, (
                f"'{key.strip()}' kann ich hier nicht ändern. Änderbar: "
                f"{ALLOWED_DISPLAY}."
            )
        field, kind = field_kind
        value = cls._unquote(value.strip())
        if field not in ("note", "role"):
            # Strukturierte Werte: Satzende-Zeichen sind kein Teil des Werts.
            value = value.rstrip(".!").strip()
        if not value:
            return None, "Mir fehlt der neue Wert."
        if add and field not in ("phone", "email"):
            add = False
        return (
            ContactChange(field=field, value=value, kind=kind, add=add, target=target),
            "",
        )

    @staticmethod
    def _unquote(value: str) -> str:
        """Nur ein vollständig umschließendes Paar entfernen (Copilot #456)."""
        pairs = {"'": "'", '"': '"', "„": "“", "“": "”", "»": "«"}
        if len(value) >= 2 and pairs.get(value[0]) == value[-1]:
            return value[1:-1].strip()
        return value

    @staticmethod
    def _resolve_key(raw: str) -> tuple[FieldName, str] | None:
        if raw in FIELD_WORDS:
            return FIELD_WORDS[raw]
        # Maschinen-Schlüssel aus ContactChange.as_command_key (Listen-Pick)
        field, _, kind = raw.partition(":")
        if field in FIELD_KINDS and (not kind or kind in FIELD_KINDS[field]):
            return field, kind  # type: ignore[return-value]
        return None
