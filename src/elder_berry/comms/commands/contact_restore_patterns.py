"""Muster für "kontakt wiederherstellen" (F20 E2, elder-berry#1945).

"stelle Lisa wieder her" ohne das Wort Kontakt bekommt bewusst KEIN Muster.
``NOT_RESTORE_*`` schließen dieselben Formen bei contact_lookup und
contact_add aus, damit je Form genau ein Kandidat im Router bleibt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from elder_berry.comms.commands.base import strip_filler_suffix

_VERB = r"(?:wieder\s?herstellen|zur(?:ü|ue)ck\s?holen)"
_END = r"\s*[.!?]*\s*$"
_DELETED = r"gel(?:ö|oe)schten?\s+kontakte?"
_DELETED_PREFIX = r"(?:zeige?\s+)?(?:mir\s+)?(?:(?:die|meine|alle)\s+)?"

# Ohne Namen -> Liste
CONTACT_RESTORE_LIST_PATTERN = re.compile(
    rf"^(?:kontakte?\s+{_VERB}|{_DELETED_PREFIX}{_DELETED}){_END}", re.IGNORECASE
)

# Mit Namen
CONTACT_RESTORE_VERB_FIRST_PATTERN = re.compile(
    rf"^kontakte?:?\s+{_VERB}:?\s+([^\s.!?].*?){_END}", re.IGNORECASE
)
CONTACT_RESTORE_VERB_LAST_PATTERN = re.compile(
    # Kein "=" / ":" im Namen: "kontakt Lisa: notiz=… wiederherstellen" ist
    # eine Änderung (contact_update).
    rf"^kontakt:?\s+(?!\s*{_VERB})([^=:\n]+?),?\s+{_VERB}{_END}",
    re.IGNORECASE,
)
CONTACT_RESTORE_STELLE_PATTERN = re.compile(
    rf"^stelle?\s+(?:(?:den|meinen)\s+)?kontakt\s+(.+?)\s+wieder\s?her{_END}", re.IGNORECASE
)
CONTACT_RESTORE_HOLE_PATTERN = re.compile(
    rf"^hole?\s+(?:(?:den|meinen)\s+)?kontakt\s+(.+?)\s+(?:wieder\s+)?zur(?:ü|ue)ck{_END}",
    re.IGNORECASE,
)

_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    CONTACT_RESTORE_VERB_FIRST_PATTERN,
    CONTACT_RESTORE_VERB_LAST_PATTERN,
    CONTACT_RESTORE_STELLE_PATTERN,
    CONTACT_RESTORE_HOLE_PATTERN,
)

CONTACT_RESTORE_PATTERNS: tuple[re.Pattern[str], ...] = (
    CONTACT_RESTORE_LIST_PATTERN,
    *_NAME_PATTERNS,
)

#: Negativer Lookahead hinter "kontakt" (contact_lookup, contact_add).
NOT_RESTORE_AFTER_KONTAKT = (
    rf"(?!:?\s*{_VERB}\b)(?![^\n=:]*\b{_VERB}{_END})"
)
#: Negativer Lookahead hinter "zeig" (contact_lookup).
NOT_DELETED_LIST = rf"(?!\s*{_DELETED_PREFIX}{_DELETED}{_END})"


@dataclass(frozen=True)
class RestoreTarget:
    """Was wiederhergestellt werden soll; beides leer = Liste zeigen."""

    name: str = ""
    key: str = ""
    """Aus "@<key>" (Listenauswahl). Ungeprüft, das Archiv prüft ihn."""


def parse_restore_target(raw_text: str) -> RestoreTarget:
    """Name, key oder nichts (Liste) aus einer der Formen oben.

    Trifft keine Form (reiner Keyword-Treffer), wird die Liste gezeigt: Sie
    liest nur.
    """
    text = strip_filler_suffix(raw_text)
    if CONTACT_RESTORE_LIST_PATTERN.match(text):
        return RestoreTarget()
    for pattern in _NAME_PATTERNS:
        if match := pattern.match(text):
            value = match.group(1).strip().strip(",").strip()
            if value.startswith("@"):
                return RestoreTarget(key=value[1:])
            return RestoreTarget(name=value)
    return RestoreTarget()
