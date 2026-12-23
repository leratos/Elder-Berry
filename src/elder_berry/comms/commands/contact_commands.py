"""ContactCommandHandler – Kontaktbuch-Commands.

Commands:
- kontakt: Name, Rolle, Email, Anrede       → Kontakt NUR neu anlegen (#1788)
- ändere Lisas Adresse auf <Wert>            → Kontakt ändern (F16, mit Rückfrage)
- kontakt <Name>: feld=wert                  → Kontakt ändern (F16, mit Rückfrage)
- wer ist <Name>?                           → Kontakt abrufen
- kontakte                                   → Alle Kontakte auflisten
- kontakte suche <Begriff>                   → Volltextsuche
- kontakt löschen <Name>                     → Löschen (F17, mit Rückfrage,
                                               in Nextcloud und lokal)
- kontakt wiederherstellen [<Name>]          → Zurückholen (F20, mit Rückfrage);
                                               ohne Namen: Liste
- kontakte sync [pull]                       → CardDAV-Sync (push → normaler
                                               Sync, #1808); fehlen mehr als
                                               5 Kontakte in NC: Rückfrage
- kontakte sync reset                        → Alles neu laden (mit Rückfrage)
- wann hat <Name> geburtstag?               → Feld-Abfrage
- was ist die adresse von <Name>?           → Feld-Abfrage
- kontakte gruppe <Name>                     → Gruppen-Listing
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from elder_berry.comms.commands.base import (
    CommandHandler,
    CommandPlugin,
    CommandResult,
    HandlerContext,
)
from elder_berry.comms.commands.contact_delete_flow import ContactDeleteFlow
from elder_berry.comms.commands.contact_restore_flow import ContactRestoreFlow
from elder_berry.comms.commands.contact_restore_patterns import (
    CONTACT_RESTORE_PATTERNS,
    NOT_DELETED_LIST,
    NOT_RESTORE_AFTER_KONTAKT,
    parse_restore_target,
)
from elder_berry.comms.commands.contact_update_flow import ContactUpdateFlow
from elder_berry.tools.contact_change import FORMALITY_FOERMLICH, FORMALITY_LOCKER
from elder_berry.comms.commands.contact_update_parser import (
    CONTACT_UPDATE_NATURAL_PATTERNS,
    CONTACT_UPDATE_PATTERN,
    ContactUpdateParser,
)

if TYPE_CHECKING:
    from elder_berry.tools.carddav_sync import CardDAVSyncClient, SyncResult
    from elder_berry.tools.contact_store import Contact, ContactStore

logger = logging.getLogger(__name__)

CONTACT_SYNC_PATTERN = re.compile(
    # F17 N4: Satzzeichen am Ende (Spracheingabe, LLM) zulassen.
    r"^kontakte?\s+sync(?:\s+(push|pull|reset))?\s*[.!?]*\s*$",
    re.IGNORECASE,
)

CONTACT_ADD_PATTERN = re.compile(
    r"^(?:neuer?\s+)?kontakt[:\s]+"
    r"(?!ändern\b|aendern\b|bearbeiten\b|update\b|aktualisieren\b|löschen\b"
    r"|lösche\b|loeschen\b|loesche\b|entfernen\b|entferne\b|suche?\b|sync\b)"
    # F17 E1: "kontakt: Lisa, löschen" ist eine Löschung, kein Anlegen.
    r"(?![^\n]*\b(?:löschen|loeschen|lösche|loesche|entfernen|entferne)\s*[.!?]*\s*$)"
    + NOT_RESTORE_AFTER_KONTAKT  # F20 E2
    +
    # F16 E1: "kontakt #20 …" und "kontakt <Name>: feld=wert" sind Änderungen
    # (contact_update), kein Anlegen -- sonst Doppel-Kandidat im Router.
    r"(?!#)(?![^,:=\n]+:\s*\+?[\wäöüÄÖÜß-]+(?::\w+)?\s*[=:])"
    r"(.+)$",
    re.IGNORECASE,
)

CONTACT_ADD_NATURAL_PATTERN = re.compile(
    r"^(?:(?:füge|nimm|trag)\s+(.+?)\s+(?:in\s+(?:meine?\s+)?kontakte|als\s+kontakt)\s*(?:auf|hinzu|ein)?"
    r"|(?:speicher|merke?|notier)\s+(?:dir\s+)?(.+?)\s+als\s+kontakt"
    r"|(?:erstell|leg|mach)\s+(?:einen?\s+)?(?:neuen?\s+)?kontakt\s+(?:für\s+|von\s+)?(.+?))\s*$",
    re.IGNORECASE,
)


CONTACT_WHO_PATTERN = re.compile(
    r"^wer\s+ist\s+(.+?)\??\s*$",
    re.IGNORECASE,
)

CONTACT_LOOKUP_PATTERN = re.compile(
    r"^(?:was\s+wei(?:ss|ß)t?\s+du\s+(?:zu|über)\s+(?:(?:meinen?|den|dem)\s+)?(?:kontakt\s+)?(.+?)"
    # #1644 T-E6: "zeig (mir) (meine) termine ..." ist die Terminliste
    r"|(?:zeig|info|details)\s+" + NOT_DELETED_LIST + r"(?:mir\s+)?(?!(?:(?:meine|die|alle)\s+)?termine?\b)"
    r"(?:zu\s+|von\s+)?(?:kontakt\s+)?(.+?)"
    # F16 E1 (#1781 P2): Änderungsverben und "feld=wert"/"feld: wert" gehören
    # zu contact_update -- früher schluckte dieser Zweig "kontakt ändern …".
    r"|kontakt\s+(?!(?:ändern|aendern|bearbeiten|update|aktualisieren)\b)"
    # F17 E1: Löschformen ("kontakt entfernen Lisa", "kontakt Lisa löschen")
    # gehören zu contact_delete -- früher fielen sie hier ans LLM durch (B5).
    r"(?!(?:löschen|loeschen|lösche|loesche|entfernen|entferne)\b)"
    r"(?![^\n]*\b(?:löschen|loeschen|lösche|loesche|entfernen|entferne)\s*[.!?]*\s*$)"
    + NOT_RESTORE_AFTER_KONTAKT  # F20 E2
    + r"(?![^\n]*[=:])(?:info\s+)?(?:#(\d+)|(\S+.+?)))\??\s*$",
    re.IGNORECASE,
)

CONTACT_SEARCH_PATTERN = re.compile(
    r"^(?:kontakte?\s+suche?\s+(.+)"
    r"|(?:suche?|finde?)\s+kontakte?\s+"
    r"((?!(?:app|android|outlook|importieren|client|server|vergleich|windows|amazon)\b)"
    r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß.'-]*(?:\s+[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß.'-]*){0,2}))$",
    re.IGNORECASE,
)

# F17 E1 (elder-berry#1906): alle Formen führen zu contact_delete, das nie
# direkt löscht, sondern nur fragt (ContactDeleteFlow). "lösche Lisa" ohne das
# Wort Kontakt bekommt bewusst KEIN Pattern (Termin/Notiz/Mail möglich).
_DELETE_VERB_FIRST = r"(?:lösche|lösch|loesche|entferne)"

CONTACT_DELETE_ALL_PATTERN = re.compile(
    rf"^(?:{_DELETE_VERB_FIRST}\s+alle\s+kontakte"
    r"|kontakte?\s+(?:löschen|loeschen|entfernen)\s+alle)\s*[.!?]*\s*$",
    re.IGNORECASE,
)

CONTACT_DELETE_PATTERN = re.compile(
    r"^kontakte?\s+(?:löschen|loeschen|lösche|loesche|entfernen|entferne)\s+"
    r"(?:#(\d+)[.!?]*|(.+?)[.!?]*)\s*$",
    re.IGNORECASE,
)

CONTACT_DELETE_VERB_FIRST_PATTERN = re.compile(
    rf"^{_DELETE_VERB_FIRST}\s+(?:(?:den|meinen)\s+)?kontakt\s+(?:#(\d+)[.!?]*|(.+?)[.!?]*)\s*$",
    re.IGNORECASE,
)

CONTACT_DELETE_VERB_LAST_PATTERN = re.compile(
    r"^kontakt:?\s+(?!(?:löschen|loeschen|lösche|loesche|entfernen|entferne)\b)"
    r"(?:#(\d+)|(.+?)),?\s+(?:löschen|loeschen|lösche|loesche|entfernen|entferne)"
    r"\s*[.!?]*\s*$",
    re.IGNORECASE,
)

CONTACT_DELETE_FROM_PATTERN = re.compile(
    rf"^{_DELETE_VERB_FIRST}\s+(.+?)\s+aus\s+"
    r"(?:(?:meinen|den)\s+kontakten|dem\s+adressbuch)\s*[.!?]*\s*$",
    re.IGNORECASE,
)

CONTACT_DELETE_PATTERNS: tuple[re.Pattern[str], ...] = (
    CONTACT_DELETE_ALL_PATTERN,
    CONTACT_DELETE_PATTERN,
    CONTACT_DELETE_VERB_FIRST_PATTERN,
    CONTACT_DELETE_VERB_LAST_PATTERN,
    CONTACT_DELETE_FROM_PATTERN,
)

#: Bremse-Rückfrage: ab so vielen fehlenden Kontakten Namen kürzen (E4).
_PRUNE_NAMES_SHOWN = 10

# Natürliche Feld-Abfragen
# E4.3: Nur explizite Feldmarker (Geburtstag, Adresse, Telefon, Mailadresse),
# damit der Contact-Feldpfad keine breiten allgemeinen Fragen abfaengt.
CONTACT_FIELD_QUERY_PATTERN = re.compile(
    r"^(?:wann\s+hat\s+(.+?)\s+geburtstag"
    r"|wann\s+ist\s+(.+?)s?\s+geburtstag"
    r"|geburtstag\s+(?:von\s+)?(.+?)"
    r"|(?:was|wie)\s+ist\s+(?:die\s+)?(?:adresse|anschrift)\s+von\s+(.+?)"
    r"|(?:was|wie)\s+ist\s+(?:die\s+)?(?:telefonnummer|nummer|handynummer)\s+von\s+(.+?)"
    r"|(?:was|wie)\s+ist\s+(?:die\s+)?(?:email|e-mail|mailadresse)\s+von\s+(.+?)"
    r")\??\s*$",
    re.IGNORECASE,
)

# Gruppen-Abfrage
CONTACT_GROUP_PATTERN = re.compile(
    r"^kontakte?\s+(?:gruppe|kategorie|group)\s+(.+)$",
    re.IGNORECASE,
)

_FORMALITY_FOERMLICH = FORMALITY_FOERMLICH
_FORMALITY_LOCKER = FORMALITY_LOCKER


_FIELD_ALIASES: dict[str, str] = {
    "name": "name",
    "email": "emails",
    "mail": "emails",
    "e-mail": "emails",
    "emails": "emails",
    "rolle": "role",
    "role": "role",
    "beziehung": "role",
    "anrede": "formality",
    "formality": "formality",
    "notizen": "notes",
    "notes": "notes",
    "notiz": "notes",
    "vermerk": "notes",
    "anmerkung": "notes",
    "geburtstag": "birthday",
    "birthday": "birthday",
    "telefon": "phones",
    "phone": "phones",
    "phones": "phones",
    "tel": "phones",
    "nummer": "phones",
    "handy": "phones",
    "mobil": "phones",
    "telefonnummer": "phones",
    "handynummer": "phones",
    "adresse": "address",
    "address": "address",
    "anschrift": "address",
    "organisation": "organization",
    "organization": "organization",
    "firma": "organization",
    "unternehmen": "organization",
    "titel": "title",
    "title": "title",
    "jobtitel": "title",
    "position": "title",
    "gruppe": "categories",
    "gruppen": "categories",
    "kategorie": "categories",
    "kategorien": "categories",
    "categories": "categories",
    "spitzname": "nickname",
    "nickname": "nickname",
    "jahrestag": "anniversary",
    "anniversary": "anniversary",
    "hochzeitstag": "anniversary",
    "website": "url",
    "url": "url",
    "webseite": "url",
    "homepage": "url",
    "vcard_uid": "vcard_uid",
}


_UPDATE_DESCRIPTION = (
    "ändere <Name>s <Feld> auf <Wert> – Kontakt ändern, mit Rückfrage "
    + "(Felder: Adresse, Handynummer/Festnetz/Telefon, E-Mail, Geburtstag, "
    + "Notiz, Rolle, Anrede; z.B. ändere Lisas Adresse auf Musterstr. 1, "
    + "04109 Leipzig)"
)


class ContactCommandHandler(CommandHandler):
    """Kontaktbuch-Commands für Matrix."""

    def __init__(
        self,
        contact_store: ContactStore | None = None,
        default_user_id: str = "",
        carddav_sync: CardDAVSyncClient | None = None,
    ) -> None:
        self._store = contact_store
        self._default_user_id = default_user_id
        self._carddav_sync = carddav_sync

    @property
    def simple_commands(self) -> set[str]:
        return {"kontakte"}

    @property
    def patterns(self) -> list[tuple[re.Pattern[str], str, bool, bool]]:
        return [
            (CONTACT_SYNC_PATTERN, "contact_sync", False, False),
            (CONTACT_UPDATE_PATTERN, "contact_update", False, False),
            *(
                (pattern, "contact_update", False, False)
                for pattern in CONTACT_UPDATE_NATURAL_PATTERNS
            ),
            *((pattern, "contact_delete", False, False) for pattern in CONTACT_DELETE_PATTERNS),
            *((pattern, "contact_restore", False, False) for pattern in CONTACT_RESTORE_PATTERNS),
            (CONTACT_FIELD_QUERY_PATTERN, "contact_field_query", False, False),
            (CONTACT_GROUP_PATTERN, "contact_group", False, False),
            (CONTACT_WHO_PATTERN, "contact_who", False, False),
            (CONTACT_LOOKUP_PATTERN, "contact_lookup", False, False),
            (CONTACT_SEARCH_PATTERN, "contact_search", False, False),
            (CONTACT_ADD_NATURAL_PATTERN, "contact_add_natural", False, False),
            (CONTACT_ADD_PATTERN, "contact_add", False, False),
        ]

    @property
    def keywords(self) -> dict[str, list[str]]:
        return {
            "kontakte": [
                "kontakte",
                "adressbuch",
                "kontaktliste",
                "meine kontakte",
                "alle kontakte",
            ],
            "contact_add": [
                "neuer kontakt",
                "kontakt speichern",
                "kontakt anlegen",
                "kontakt hinzufügen",
            ],
            "contact_who": [
                "wer ist",
                "kennst du",
            ],
            "contact_search": [
                "kontakt suche",
                "kontakt finden",
                "finde kontakt",
                "suche kontakt",
            ],
            "contact_delete": [
                "kontakt löschen",
                "kontakt entfernen",
                "lösche kontakt",
            ],
            "contact_restore": [
                "kontakt wiederherstellen",
                "gelöschte kontakte",
                "gelöschten kontakte",
            ],
            "contact_update": [
                "kontakt ändern",
                "kontakt bearbeiten",
                "kontakt aktualisieren",
            ],
        }

    @property
    def keyword_yields(self) -> dict[str, str]:
        """F20 E2: "gelöschte kontakte" ist nicht auch die Kontaktliste."""
        return {"kontakte": "contact_restore"}

    @property
    def command_descriptions(self) -> list[str]:
        return [
            "kontakt: Name, Rolle, Email, Anrede – Kontakt anlegen",
            _UPDATE_DESCRIPTION,
            "neue Handynummer für <Name>: <Nummer> – Nummer ersetzen (mit Rückfrage)",
            "kontakt <Name>: feld=wert – Kontakt ändern (mit Rückfrage)",
            "wer ist <Name>? – Kontakt abrufen",
            "wann hat <Name> geburtstag? – Geburtstag abfragen",
            "was ist die adresse von <Name>? – Adresse abfragen",
            "kontakte – Alle Kontakte auflisten",
            "kontakte suche <Begriff> – Kontakt suchen",
            "kontakte gruppe <Name> – Kontakte einer Gruppe anzeigen",
            "kontakt löschen <Name> – Kontakt löschen, in Nextcloud und lokal "
            "(mit Rückfrage)",
            "kontakt wiederherstellen <Name> – gelöschten Kontakt zurückholen, "
            + "bis 30 Tage nach dem Löschen (mit Rückfrage)",
            "gelöschte kontakte – Liste der zurückholbaren Kontakte",
            "kontakte sync – Kontakte mit Nextcloud synchronisieren",
            "kontakte sync pull – Nur Nextcloud → lokal",
            "kontakte sync reset – Alles lokal löschen + frisch aus Nextcloud "
            "laden (mit Rückfrage)",
        ]

    def execute(self, command: str, raw_text: str) -> CommandResult:
        """Führt einen Kontakt-Command aus."""
        if not self._store:
            return self.not_configured(command, "Kontaktbuch")
        dispatch = {
            "kontakte": self._cmd_list,
            "contact_add": self._cmd_add,
            "contact_add_natural": self._cmd_add_natural,
            "contact_update": self._cmd_update,
            "contact_who": self._cmd_who,
            "contact_lookup": self._cmd_lookup,
            "contact_search": self._cmd_search,
            "contact_delete": self._cmd_delete,
            "contact_restore": self._cmd_restore,
            "contact_sync": self._cmd_sync,
            "contact_field_query": self._cmd_field_query,
            "contact_group": self._cmd_group,
        }
        handler = dispatch.get(command)
        if handler:
            return handler(raw_text)
        return CommandResult(
            command=command, success=False, text=f"Unbekannter Command: {command}"
        )

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def _cmd_add(self, raw_text: str) -> CommandResult:
        # Caller (execute) filtert "if not self._store: return".
        assert self._store is not None
        match = CONTACT_ADD_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_add",
                success=False,
                text="Format: kontakt: Name, Rolle, Email, Anrede",
            )
        fields = self._parse_contact_fields(match.group(1))
        if not fields or not fields.get("name"):
            return CommandResult(
                command="contact_add",
                success=False,
                text="Mindestens ein Name ist nötig.",
            )
        return self._add_new_contact("contact_add", fields)

    def _cmd_add_natural(self, raw_text: str) -> CommandResult:
        assert self._store is not None  # caller filtered
        match = CONTACT_ADD_NATURAL_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_add_natural",
                success=False,
                text="Format: kontakt: Name, Rolle, Email, Anrede",
            )
        name = (match.group(1) or match.group(2) or match.group(3) or "").strip()
        if not name:
            return CommandResult(
                command="contact_add_natural",
                success=False,
                text="Mindestens ein Name ist nötig.",
            )
        fields = self._parse_contact_fields(name)
        return self._add_new_contact("contact_add_natural", fields)

    def _add_new_contact(self, command: str, fields: dict[str, str]) -> CommandResult:
        """Legt einen Kontakt NUR neu an; bestehende bleiben unverändert.

        #1788 (STOPP-3 aus #1781): contact_add steht in
        SAFE_PROPOSABLE_COMMANDS und darf daher nie einen bestehenden
        Kontakt überschreiben. Früher war das ein Upsert per Name, der u.a.
        Telefon/E-Mail auf leer setzte.
        """
        assert self._store is not None  # caller filtered
        name = fields.pop("name")
        contact = self._store.add_new(self._default_user_id, name=name, **fields)
        if contact is None:
            # Seit F16 (#1790 E1) routet die Änderungsform korrekt.
            return CommandResult(
                command=command,
                success=False,
                text=(
                    f"📇 {name.strip()} gibt es schon, ich habe nichts geändert. "
                    f"Ändern geht z.B. mit: ändere die Adresse von {name.strip()} "
                    "auf …"
                ),
                kind="needs_input",
            )
        return CommandResult(
            command=command,
            success=True,
            text=f"📇 Kontakt gespeichert: {contact.format_short()}",
        )

    def _cmd_update(self, raw_text: str) -> CommandResult:
        """Kontakt ändern (F16): nie direkt schreiben, immer Vorher/Nachher.

        Formale (E1) und natürliche (E2) Formen; Ziel per ID oder Name
        (Genitiv-Varianten). Mehrere Treffer -> nummerierte Liste, deren Pick
        den Vorgang fortsetzt (E3b). Ergebnis ist eine PendingConfirmation
        (E5) -- geschrieben wird erst nach "ja" (execute_update_confirmed).
        """
        assert self._store is not None  # caller filtered
        parsed = ContactUpdateParser.parse_formal(
            raw_text
        ) or ContactUpdateParser.parse_natural(raw_text)
        if parsed is None:
            # Regex traf, die inhaltliche Prüfung nicht (z.B. "Neue Mail von
            # Chef ist da"): Gesprächssatz -> ans LLM durchreichen statt mit
            # einem Format-Hinweis zu verschlucken (Codex PR #456).
            return CommandResult(
                command="contact_update", success=False, text=None, fallthrough=True
            )
        if parsed.ask_full_sentence:
            # "X ist umgezogen." ohne Ziel: nur nachfragen, wenn X ein Kontakt
            # ist -- sonst Gesprächssatz fürs LLM (STOPP-5 S5-1b).
            known = any(
                self._store.find_by_name(self._default_user_id, n) for n in parsed.names
            )
            if not known:
                return CommandResult(
                    command="contact_update", success=False, text=None, fallthrough=True
                )
            return self._update_needs_input(parsed.problem)
        if parsed.problem or parsed.change is None:
            return self._update_needs_input(parsed.problem or "Was soll ich ändern?")
        change = parsed.change
        if parsed.contact_id is not None:
            contact = self._store.get_by_id(parsed.contact_id)
            if contact is None:
                return self._update_needs_input("Diesen Kontakt finde ich nicht.")
            return self._update_flow().propose(contact, change)

        user_id = self._default_user_id
        hits: dict[int, Contact] = {}
        for name in parsed.names:
            found = self._store.find_by_name(user_id, name)
            if found is not None:
                hits[found.id] = found
        fulltext = False
        if not hits:
            # Volltext trifft auch Rollen/Notizen ("Schwester von Lisa") --
            # solche Treffer nie direkt nehmen, immer zur Auswahl (Copilot #456).
            fulltext = True
            for found in self._store.search(user_id, parsed.names[0], limit=5):
                hits[found.id] = found
        if not hits:
            return self._update_needs_input(
                f"Keinen Kontakt '{parsed.names[0]}' gefunden."
            )
        if len(hits) == 1 and not fulltext:
            return self._update_flow().propose(next(iter(hits.values())), change)
        return self._contact_list_result(
            "contact_update",
            list(hits.values()),
            f"📇 Welchen Kontakt meinst du ({change.label})?",
            command_for=lambda c: (
                # Immer in ein Paar Anführungszeichen: Der Parser entfernt
                # genau eins, eigene am Rand bleiben so erhalten (F19 E7).
                f'kontakt #{c.id} {change.as_command_key()}="{change.value}"'
            ),
        )

    def execute_update_confirmed(self, data: dict[str, Any]) -> CommandResult:
        """Nach "ja": bestätigte Änderung schreiben (confirmation_handlers)."""
        assert self._store is not None
        return self._update_flow().confirm(data)

    def _update_flow(self) -> ContactUpdateFlow:
        assert self._store is not None
        return ContactUpdateFlow(self._store, self._default_user_id, self._carddav_sync)

    @staticmethod
    def _update_needs_input(text: str) -> CommandResult:
        return CommandResult(
            command="contact_update", success=False, text=text, kind="needs_input"
        )

    @staticmethod
    def _contact_list_result(
        command: str,
        contacts: list[Contact],
        header: str,
        command_for: Callable[[Contact], str] | None = None,
        command_name: str | None = None,
    ) -> CommandResult:
        """Nummerierte Kontaktliste ohne "#id" + list_type contact_pick (E3a).

        Die interne id steckt nur im Listeneintrag. ``command_for`` liefert für
        einen begonnenen Vorgang (z.B. Änderung) den Befehl, mit dem der Pick
        ihn fortsetzt (E3b) -- ohne zweiten Draft-Speicher. ``command_name``
        nennt das Kommando dazu (F17: contact_delete; ohne -> contact_update).
        """
        lines = [header]
        items: list[dict[str, Any]] = []
        for idx, c in enumerate(contacts, start=1):
            lines.append(f"  {idx}. {c.format_short()}")
            item: dict[str, Any] = {"id": c.id, "name": c.name}
            if command_for is not None:
                item["command"] = command_for(c)
                if command_name is not None:
                    item["command_name"] = command_name
            items.append(item)
        lines.append("Welchen nehmen? Nummer oder Name.")
        return CommandResult(
            command=command,
            success=True,
            text="\n".join(lines),
            list_items=items,
            list_type="contact_pick",
        )

    @staticmethod
    def _resolve_field_key(raw_key: str) -> str | None:
        """Löst Feld-Aliase auf. Bei Tippfehler: bester startswith-Match oder None."""
        lower = raw_key.lower().strip()
        if lower in _FIELD_ALIASES:
            return _FIELD_ALIASES[lower]
        for alias in _FIELD_ALIASES:
            if alias.startswith(lower) or lower.startswith(alias):
                return _FIELD_ALIASES[alias]
        return None

    def _find_contact_fuzzy(self, name: str, command: str) -> CommandResult:
        """Sucht Kontakt: exakt → 1 Treffer direkt, mehrere → Rückfrage."""
        assert self._store is not None  # caller filtered (always via _cmd_*)
        user_id = self._default_user_id
        exact = self._store.find_by_name(user_id, name)
        if exact:
            return CommandResult(
                command=command, success=True, text=exact.format_detail()
            )
        results = self._store.search(user_id, name, limit=5)
        if len(results) == 1:
            return CommandResult(
                command=command, success=True, text=results[0].format_detail()
            )
        if len(results) > 1:
            return self._contact_list_result(
                command,
                results,
                f"📇 {len(results)} Kontakte gefunden – welchen meinst du?",
            )
        return CommandResult(
            command=command, success=False, text=None, fallthrough=True
        )

    def _find_contact_for_query(self, name: str) -> Contact | None:
        """Sucht Kontakt für Feld-Abfragen: exakt → direkt, FTS → 1 Treffer."""
        assert self._store is not None  # caller filtered (always via _cmd_*)
        user_id = self._default_user_id
        exact = self._store.find_by_name(user_id, name)
        if exact:
            return exact
        results = self._store.search(user_id, name, limit=2)
        if len(results) == 1:
            return results[0]
        return None

    def _cmd_who(self, raw_text: str) -> CommandResult:
        assert self._store is not None  # caller filtered
        match = CONTACT_WHO_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_who", success=False, text=None, fallthrough=True
            )
        return self._find_contact_fuzzy(match.group(1).strip(), "contact_who")

    def _cmd_lookup(self, raw_text: str) -> CommandResult:
        assert self._store is not None  # caller filtered
        match = CONTACT_LOOKUP_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_lookup", success=False, text=None, fallthrough=True
            )
        name_str = match.group(1) or match.group(2) or match.group(4)
        id_str = match.group(3)
        if id_str:
            contact = self._store.get_by_id(int(id_str))
            if contact:
                return CommandResult(
                    command="contact_lookup", success=True, text=contact.format_detail()
                )
            return CommandResult(
                command="contact_lookup", success=False, text=None, fallthrough=True
            )
        if name_str:
            return self._find_contact_fuzzy(name_str.strip(), "contact_lookup")
        return CommandResult(
            command="contact_lookup", success=False, text=None, fallthrough=True
        )

    def _cmd_field_query(self, raw_text: str) -> CommandResult:
        """Beantwortet gezielte Feld-Abfragen wie 'wann hat Lisa Geburtstag?'."""
        assert self._store is not None  # caller filtered
        match = CONTACT_FIELD_QUERY_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_field_query",
                success=False,
                text=None,
                fallthrough=True,
            )

        groups = match.groups()
        # Gruppen: (0) wann hat X geburtstag, (1) wann ist Xs geburtstag,
        #          (2) geburtstag von X, (3) adresse, (4) telefon, (5) email
        name = None
        query_type = None
        for i, g in enumerate(groups):
            if g:
                name = g.strip()
                if i in (0, 1, 2):
                    query_type = "birthday"
                elif i == 3:
                    query_type = "address"
                elif i == 4:
                    query_type = "phones"
                elif i == 5:
                    query_type = "emails"
                break

        if not name or not query_type:
            return CommandResult(
                command="contact_field_query",
                success=False,
                text=None,
                fallthrough=True,
            )

        contact = self._find_contact_for_query(name)
        if not contact:
            return CommandResult(
                command="contact_field_query",
                success=False,
                text=f"Kontakt '{name}' nicht gefunden.",
            )

        return self._format_field_answer(contact, query_type)

    def _format_field_answer(self, contact: Contact, query_type: str) -> CommandResult:
        """Formatiert die Antwort für eine Feld-Abfrage."""
        name = contact.name

        if query_type == "birthday":
            if not contact.birthday:
                text = f"{name} hat keinen Geburtstag eingetragen."
            else:
                bday = contact.birthday
                if bday.startswith("0000-"):
                    text = f"{name} hat am {bday[5:]} Geburtstag."
                else:
                    text = f"{name} hat am {bday} Geburtstag."
                    # Tage bis zum nächsten Geburtstag berechnen
                    try:
                        today = date.today()
                        bday_date = date.fromisoformat(bday)
                        next_bday = bday_date.replace(year=today.year)
                        if next_bday < today:
                            next_bday = next_bday.replace(year=today.year + 1)
                        days_until = (next_bday - today).days
                        if days_until == 0:
                            text += " Das ist heute! 🎂"
                        elif days_until == 1:
                            text += " Das ist morgen!"
                        else:
                            text += f" – in {days_until} Tagen."
                    except (ValueError, TypeError):
                        pass

        elif query_type == "address":
            if not contact.address:
                text = f"Für {name} ist keine Adresse eingetragen."
            else:
                text = f"{name}: {contact.address}"

        elif query_type == "phones":
            phone_items = contact.get_phones_list()
            if not phone_items:
                text = f"Für {name} ist keine Telefonnummer eingetragen."
            elif len(phone_items) == 1:
                text = f"{name}: {phone_items[0].get('number', '')}"
            else:
                from elder_berry.tools.contact_store import _PHONE_TYPE_LABELS

                lines = [f"{name} hat {len(phone_items)} Nummern:"]
                for pi in phone_items:
                    label = _PHONE_TYPE_LABELS.get(
                        pi.get("type", ""),
                        pi.get("type", ""),
                    )
                    lines.append(f"  {label}: {pi.get('number', '')}")
                text = "\n".join(lines)

        elif query_type == "emails":
            email_items = contact.get_emails_list()
            if not email_items:
                text = f"Für {name} ist keine Email eingetragen."
            elif len(email_items) == 1:
                text = f"{name}: {email_items[0].get('email', '')}"
            else:
                from elder_berry.tools.contact_store import _EMAIL_TYPE_LABELS

                lines = [f"{name} hat {len(email_items)} Email-Adressen:"]
                for ei in email_items:
                    label = _EMAIL_TYPE_LABELS.get(
                        ei.get("type", ""),
                        ei.get("type", ""),
                    )
                    lines.append(f"  {label}: {ei.get('email', '')}")
                text = "\n".join(lines)

        elif query_type == "categories":
            cats = contact.get_categories_list()
            if not cats:
                text = f"{name} ist keiner Gruppe zugeordnet."
            else:
                text = f"{name} ist in: {', '.join(cats)}"

        elif query_type == "organization":
            if not contact.organization:
                text = f"Für {name} ist kein Arbeitgeber eingetragen."
            else:
                text = f"{name} arbeitet bei {contact.organization}"
                if contact.title:
                    text += f" (als {contact.title})"
                text += "."

        else:
            text = f"Feld '{query_type}' unbekannt."

        return CommandResult(
            command="contact_field_query",
            success=True,
            text=text,
        )

    def _cmd_group(self, raw_text: str) -> CommandResult:
        """Listet alle Kontakte einer Gruppe/Kategorie."""
        assert self._store is not None  # caller filtered
        match = CONTACT_GROUP_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_group",
                success=False,
                text="Format: kontakte gruppe <Name>",
            )
        group_name = match.group(1).strip()
        contacts = self._store.find_by_category(
            self._default_user_id,
            group_name,
        )
        if not contacts:
            return CommandResult(
                command="contact_group",
                success=True,
                text=f"Keine Kontakte in der Gruppe '{group_name}'.",
            )
        lines = [f"📇 Gruppe '{group_name}' ({len(contacts)} Kontakte):"]
        for c in contacts:
            parts = [c.name]
            if c.role:
                parts.append(f"– {c.role}")
            phone = c.phone
            if phone:
                parts.append(f"📞 {phone}")
            lines.append(f"  {' '.join(parts)}")
        return CommandResult(
            command="contact_group",
            success=True,
            text="\n".join(lines),
        )

    def _cmd_search(self, raw_text: str) -> CommandResult:
        assert self._store is not None  # caller filtered
        match = CONTACT_SEARCH_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="contact_search",
                success=False,
                text="Format: kontakte suche <Begriff>",
            )
        query = (match.group(1) or match.group(2) or "").strip()
        if not query:
            return CommandResult(
                command="contact_search",
                success=False,
                text="Format: kontakte suche <Begriff>",
            )
        results = self._store.search(self._default_user_id, query)
        if not results:
            return CommandResult(
                command="contact_search", success=True, text="Keine Kontakte gefunden."
            )
        return self._contact_list_result(
            "contact_search", results, f"📇 {len(results)} Treffer:"
        )

    def _cmd_list(self, _raw_text: str) -> CommandResult:
        assert self._store is not None  # caller filtered
        contacts = self._store.list_all(self._default_user_id, limit=200)
        if not contacts:
            return CommandResult(
                command="kontakte", success=True, text="Keine Kontakte gespeichert."
            )
        return self._contact_list_result(
            "kontakte", contacts, f"📇 {len(contacts)} Kontakte:"
        )

    def _cmd_delete(self, raw_text: str) -> CommandResult:
        """Kontakt löschen (F17 E2): nie direkt, immer erst eine Rückfrage.

        Exakter Name -> Frage. Volltexttreffer -> IMMER nummerierte Liste,
        deren Pick in die Frage führt. Kein Treffer -> needs_input.
        """
        assert self._store is not None  # caller filtered
        target = self._parse_delete_target(raw_text)
        if target is None:
            return self._delete_needs_input("Format: kontakt löschen <Name>")
        kind, value = target
        if kind == "all":
            return self._delete_needs_input("Ich lösche Kontakte nur einzeln.")
        user_id = self._default_user_id
        if kind == "id":
            contact = self._store.get_for_user(user_id, int(value))
            if contact is None:
                return self._delete_needs_input("Diesen Kontakt finde ich nicht.")
            return self._delete_flow().propose(contact)
        exact = self._store.find_by_name(user_id, value)
        if exact is not None:
            return self._delete_flow().propose(exact)
        hits = self._store.search(user_id, value, limit=5)
        if not hits:
            return self._delete_needs_input(f"Keinen Kontakt '{value}' gefunden.")
        return self._contact_list_result(
            "contact_delete",
            hits,
            "🗑️ Welchen Kontakt soll ich löschen?",
            command_for=lambda c: f"kontakt löschen #{c.id}",
            command_name="contact_delete",
        )

    @staticmethod
    def _parse_delete_target(raw_text: str) -> tuple[str, str] | None:
        """("all"|"id"|"name", Wert) aus einer Löschform oder None."""
        text = raw_text.strip()
        if CONTACT_DELETE_ALL_PATTERN.match(text):
            return ("all", "")
        for pattern in CONTACT_DELETE_PATTERNS[1:]:
            match = pattern.match(text)
            if match is None:
                continue
            groups = [g for g in match.groups() if g]
            if len(match.groups()) == 2 and match.group(1):
                return ("id", match.group(1))
            name = (groups[-1] if groups else "").strip().rstrip(".!?").strip()
            if not name:
                return None
            if name.casefold() in ("alle", "alle kontakte"):
                return ("all", "")
            return ("name", name)
        return None

    def execute_delete_confirmed(self, data: dict[str, Any]) -> CommandResult:
        """Nach "ja": bestätigte Löschung ausführen (confirmation_handlers)."""
        return self._delete_flow().confirm(data)

    def _delete_flow(self) -> ContactDeleteFlow:
        assert self._store is not None
        return ContactDeleteFlow(self._store, self._default_user_id, self._carddav_sync)

    def _cmd_restore(self, raw_text: str) -> CommandResult:
        """Gelöschten Kontakt zurückholen (F20): Liste oder Rückfrage."""
        return self._restore_flow().select(parse_restore_target(raw_text))

    def execute_restore_confirmed(self, data: dict[str, Any]) -> CommandResult:
        """Nach "ja": Wiederherstellen ausführen (confirmation_handlers)."""
        return self._restore_flow().confirm(data)

    def _restore_flow(self) -> ContactRestoreFlow:
        assert self._store is not None
        return ContactRestoreFlow(self._store, self._default_user_id, self._carddav_sync)

    @staticmethod
    def _delete_needs_input(text: str) -> CommandResult:
        return CommandResult(
            command="contact_delete", success=False, text=text, kind="needs_input"
        )

    def _cmd_sync(self, raw_text: str) -> CommandResult:
        assert self._store is not None  # caller filtered (execute)
        if not self._carddav_sync:
            return self.not_configured(
                "contact_sync",
                "CardDAV-Sync (Nextcloud)",
                setup_step=4,
            )
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy

        match = CONTACT_SYNC_PATTERN.match(raw_text.strip())
        direction = match.group(1).lower() if match and match.group(1) else None
        user_id = self._default_user_id
        prefix = ""
        if direction == "reset":
            # F17 E5 (B4): Reset löscht rein lokale Kontakte endgültig --
            # nie ohne Rückfrage, auch nicht vom LLM formuliert.
            return self._reset_question()

        try:
            if direction == "pull":
                result = self._carddav_sync.pull_into(self._store, user_id)
            else:
                # #1808 V2: keine eigene Push-Richtung mehr. "sync push"
                # schrieb ALLE vCards neu und legte in NC gelöschte Kontakte
                # als Kopie wieder an (#1806). Jetzt: normaler Sync.
                if direction == "push":
                    prefix = (
                        "ℹ️ 'push' gibt es nicht mehr, ich habe normal "
                        "synchronisiert.\n"
                    )
                result = self._carddav_sync.sync(self._store, user_id)
        except CardDAVSyncBusy:
            return self._sync_busy()
        except Exception as exc:
            logger.error("CardDAV Sync fehlgeschlagen: %s", exc)
            return CommandResult(
                command="contact_sync",
                success=False,
                text=f"Sync fehlgeschlagen: {exc}",
            )

        text = f"{prefix}📇 Kontakte-Sync: {result}."
        text += self._sync_details(result)
        if result.pending_deletions:
            return self._prune_question(text, result)
        return CommandResult(command="contact_sync", success=True, text=text)

    @staticmethod
    def _sync_details(result: SyncResult) -> str:
        """Lösch-Abgleich (F17 E4) und Fehler als Zusatzzeilen."""
        text = ""
        if result.deleted_names:
            text += "\nIn Nextcloud gelöscht, auch hier entfernt: " + ", ".join(
                result.deleted_names
            )
        if result.empty_listing:
            text += (
                "\n⚠️ Nextcloud hat ein leeres Adressbuch geliefert. Ich habe lokal "
                "nichts entfernt."
            )
        if result.errors:
            text += "\n⚠️ Fehler:\n" + "\n".join(f"  - {e}" for e in result.errors)
        return text

    @staticmethod
    def _prune_question(text: str, result: SyncResult) -> CommandResult:
        """Bremse gegriffen (E4): Rückfrage mit Anzahl und Namen."""
        names = [name for _, name in result.pending_deletions]
        shown = ", ".join(names[:_PRUNE_NAMES_SHOWN])
        if len(names) > _PRUNE_NAMES_SHOWN:
            shown += f" und {len(names) - _PRUNE_NAMES_SHOWN} weitere"
        question = (
            f"\n🗑️ In Nextcloud fehlen {len(names)} Kontakte: {shown}. "
            "Auch bei mir entfernen? (ja/nein)"
        )
        return CommandResult(
            command="contact_sync",
            success=True,
            text=text + question,
            without_confirmation_text=(
                f"{text}\nIn Nextcloud fehlen {len(names)} Kontakte. Das Entfernen "
                "braucht eine Bestätigung und wurde NICHT ausgeführt. Bitte "
                "'kontakte sync' einzeln schicken."
            ),
            pending_confirmation=True,
            pending_data={
                "action_type": "contact_sync_prune",
                "uids": [uid for uid, _ in result.pending_deletions],
            },
        )

    def _reset_question(self) -> CommandResult:
        """E5: Anzahl lokaler Kontakte und die rein lokalen, die verloren gehen."""
        assert self._store is not None
        contacts = self._store.list_all(self._default_user_id, limit=None)
        local_only = [c.name for c in contacts if not c.vcard_uid]
        lost = (
            f"Nur bei mir gespeichert und danach weg: {', '.join(local_only)} "
            "(ich lege vorher eine Sicherungskopie an)."
            if local_only
            else "Kontakte, die es nur bei mir gibt, sind keine dabei."
        )
        return CommandResult(
            command="contact_sync",
            success=True,
            text=(
                f"⚠️ Reset: Ich lösche alle {len(contacts)} Kontakte bei mir und lade "
                f"sie neu aus Nextcloud. {lost} Fortfahren? (ja/nein)"
            ),
            pending_confirmation=True,
            pending_data={"action_type": "contact_sync_reset"},
        )

    def execute_prune_confirmed(self, data: dict[str, Any]) -> CommandResult:
        """Nach "ja" zur Bremse: neuer Abgleich, nur bestätigte UIDs (E4)."""
        assert self._store is not None
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy, CardDAVSyncError

        if not self._carddav_sync:
            return self.not_configured("contact_sync", "CardDAV-Sync (Nextcloud)")
        uids = {str(u) for u in data.get("uids", [])}
        try:
            result = self._carddav_sync.prune_confirmed(
                self._store, self._default_user_id, uids
            )
        except CardDAVSyncBusy:
            return self._sync_busy(data)
        except CardDAVSyncError as exc:
            logger.warning("Lösch-Abgleich (bestätigt) fehlgeschlagen: %s", exc)
            return CommandResult(
                command="contact_sync",
                success=False,
                text=f"Abgleich fehlgeschlagen ({exc}). Ich habe nichts entfernt.",
            )
        if not result.deleted_names:
            text = "📇 Nichts entfernt: Die Kontakte fehlen inzwischen nicht mehr in Nextcloud."
            text += self._sync_details(result)
        else:
            text = f"📇 Kontakte-Sync: {result}." + self._sync_details(result)
        return CommandResult(command="contact_sync", success=True, text=text)

    def execute_reset_confirmed(self, data: dict[str, Any]) -> CommandResult:
        """Nach "ja" zum Reset (E5): reset_and_pull mit allen Abbrüchen."""
        assert self._store is not None
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy, CardDAVSyncError

        if not self._carddav_sync:
            return self.not_configured("contact_sync", "CardDAV-Sync (Nextcloud)")
        try:
            result = self._carddav_sync.reset_and_pull(self._store, self._default_user_id)
        except CardDAVSyncBusy:
            return self._sync_busy(data)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt-Reset abgebrochen: %s", exc)
            return CommandResult(command="contact_sync", success=False, text=f"⚠️ {exc}")
        text = f"📇 Kontakte-Sync: {result}."
        if result.errors:
            text += "\n⚠️ Fehler:\n" + "\n".join(f"  - {e}" for e in result.errors)
        return CommandResult(command="contact_sync", success=True, text=text)

    @staticmethod
    def _sync_busy(data: dict[str, Any] | None = None) -> CommandResult:
        """Sync belegt. Mit ``data``: Bestätigung bleibt offen."""
        if data is None:
            return CommandResult(
                command="contact_sync",
                success=False,
                text="📇 Kontakt-Sync läuft bereits, bitte kurz warten.",
                kind="needs_input",
            )
        return CommandResult(
            command="contact_sync",
            success=False,
            text="Der Kontakt-Sync läuft gerade, bitte gleich nochmal 'ja'.",
            kind="needs_input",
            pending_confirmation=True,
            pending_data=dict(data),
        )

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    _PHONE_PATTERN = re.compile(
        r"^[\+]?[\d\s\-/().]{6,}$",
    )

    @classmethod
    def _parse_contact_fields(cls, raw: str) -> dict[str, str]:
        """Parst komma-separierte Kontakt-Felder.

        Erkennt:
        - Explizite Zuweisungen: adresse=Wert, gruppe: Wert, rolle=Wert
        - Auto-Detection: Email (@), Telefon (Ziffern), Anrede
        - Erstes Feld ohne Zuweisung: Name
        - Rest ohne Zuweisung: Rolle, ggf. Notizen

        Zuweisungen (= oder :) werden über _FIELD_ALIASES aufgelöst und
        haben Vorrang vor Auto-Detection.
        """
        # Sonderfall: Adressen können Kommas enthalten. Wenn ein Teil
        # eine Zuweisung mit key= oder key: ist, kann der Wert bis zur
        # nächsten Zuweisung reichen. Daher: erst alle Zuweisungen
        # extrahieren, dann den Rest per Auto-Detection verarbeiten.
        _ASSIGN_RE = re.compile(
            r"(?:^|,)\s*"
            r"(?:–\s*)?"  # optionaler Dash-Prefix (LLM-Artefakt)
            r"(\w+)\s*[=:]\s*",
        )

        # Schritt 1: Zuweisungen finden und extrahieren
        assignments: dict[str, str] = {}
        remaining_parts: list[str] = []

        # Finde alle Zuweisung-Positionen
        matches = list(_ASSIGN_RE.finditer(raw))
        if matches:
            # Text vor der ersten Zuweisung → normal per Komma splitten
            prefix = raw[: matches[0].start()].strip().rstrip(",").strip()
            if prefix:
                remaining_parts = [p.strip() for p in prefix.split(",") if p.strip()]

            # Jede Zuweisung: Wert geht bis zur nächsten Zuweisung oder Ende
            for i, m in enumerate(matches):
                raw_key = m.group(1)
                val_start = m.end()
                val_end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
                val = raw[val_start:val_end].strip().rstrip(",").strip()
                field = cls._resolve_field_key(raw_key)
                if field and val:
                    if field == "emails":
                        assignments[field] = json.dumps(
                            [{"type": "home", "email": val}],
                        )
                    elif field == "phones":
                        assignments[field] = json.dumps(
                            [{"type": "cell", "number": val}],
                        )
                    else:
                        assignments[field] = val
        else:
            remaining_parts = [p.strip() for p in raw.split(",") if p.strip()]

        # Schritt 2: Nicht-zugewiesene Teile per Auto-Detection
        parts = remaining_parts
        if not parts and not assignments:
            return {}

        result: dict[str, str] = {
            "name": "",
            "emails": "[]",
            "role": "",
            "formality": "förmlich",
            "notes": "",
            "phones": "[]",
        }

        for part in parts:
            lower = part.lower()
            if not result["name"]:
                result["name"] = part
            elif "@" in part:
                result["emails"] = json.dumps(
                    [{"type": "home", "email": part}],
                )
            elif cls._PHONE_PATTERN.match(part):
                result["phones"] = json.dumps(
                    [{"type": "cell", "number": part}],
                )
            elif lower in _FORMALITY_FOERMLICH:
                result["formality"] = "förmlich"
            elif lower in _FORMALITY_LOCKER:
                result["formality"] = "locker"
            elif not result["role"]:
                result["role"] = part
            else:
                notes = result.get("notes", "")
                result["notes"] = (notes + " " + part).strip()

        # Schritt 3: Zuweisungen überschreiben Auto-Detection
        result.update(assignments)

        return result


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Manifest
# ---------------------------------------------------------------------------

HELP_SECTION_CONTACT = """Kontakte:
  kontakt: Name, Rolle, Email, Anrede -- Kontakt anlegen
  aendere Lisas Adresse auf <Strasse Nr, PLZ Ort> -- Kontakt aendern (mit Rueckfrage)
  neue Handynummer fuer <Name>: <Nummer> / <Name>s Geburtstag ist jetzt <Datum>
  <Name>s Rolle ist jetzt <Rolle> / <Name>s Anrede ist jetzt locker|foermlich
  wer ist <Name>? -- Kontakt abrufen
  kontakte / kontakte suche <Begriff>
  kontakt loeschen <Name> -- Kontakt loeschen (mit Rueckfrage, auch in Nextcloud)
  kontakt wiederherstellen <Name> -- geloeschten Kontakt zurueckholen (30 Tage, mit Rueckfrage)
  geloeschte kontakte -- Liste der zurueckholbaren Kontakte
  kontakte sync [pull] / kontakte sync reset (mit Rueckfrage)
  wann hat <Name> geburtstag? / was ist die adresse von <Name>?"""


def _factory(ctx: HandlerContext) -> CommandHandler | None:
    if ctx.contact_store is None:
        return None
    return ContactCommandHandler(
        contact_store=ctx.contact_store,
        default_user_id=ctx.default_user_id,
        carddav_sync=ctx.carddav_sync,
    )


PLUGIN = CommandPlugin(
    name="contact",
    priority=72,
    category="kontakte",
    help_section=HELP_SECTION_CONTACT,
    factory=_factory,
)
