"""CalendarCommandHandler – Kalender-Commands (Termine).

Unterstützt CalDAV (Nextcloud) und Google Calendar als Backend.
Commands:
- termine / termine morgen / termine woche / termine monat / termine N → Termine abfragen
- termin: Titel Datum Uhrzeit → Termin erstellen
- termin suche <Begriff> → Termine durchsuchen
- termin löschen <ID|Index|alle|Titel> → Termin(e) löschen
"""

from __future__ import annotations

import calendar
import logging
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from elder_berry.comms.commands.base import (
    CommandHandler,
    CommandPlugin,
    RESULT_KIND_NEEDS_INPUT,
    RESULT_KIND_NOT_FOUND,
    CommandResult,
    HandlerContext,
    strip_filler_suffix,
    user_friendly_error,
)
from elder_berry.tools.birthdays import birthday_lines
from elder_berry.tools.date_resolution import (
    BERLIN,
    DateRange,
    day_range,
    extract_date_range,
    resolve_day,
)

if TYPE_CHECKING:
    from elder_berry.tools.contact_store import ContactStore
    from elder_berry.tools.google_calendar import (
        CalendarEvent,
        GoogleCalendarClient,
    )

logger = logging.getLogger(__name__)

# #1769 F15: Duplikate und Ueberschneidungen
#: Dauer, mit der create_event einen Termin mit Uhrzeit anlegt (CalDAV und
#: Google: duration_minutes=60).
_CREATE_DURATION = timedelta(minutes=60)
#: D4/#1775 (2): Zweite Loeschung mit gleichem Schluessel in diesem Fenster
#: fuehrt zur Rueckfrage statt zum Loeschen.
_DUPLICATE_DELETE_WINDOW = timedelta(seconds=120)
#: Obergrenze fuer die gemerkten Termine (event_id -> CalendarEvent).
_KNOWN_EVENTS_MAX = 500
#: Obergrenze der Konflikt-Abfrage (Google: max. 250 je Seite).
_CONFLICT_QUERY_MAX = 250
#: Hoechstens so viele Ueberschneidungen namentlich nennen.
_MAX_OVERLAP_NAMES = 3


def _norm_title(title: str) -> str:
    """Titel fuer den Duplikatvergleich: getrimmt, Leerraum, ohne Gross/klein."""
    return " ".join(title.split()).casefold()


def _local_naive(dt: datetime) -> datetime:
    """Zeitpunkt als naive Berliner Ortszeit (wie der Anlege-Pfad rechnet)."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(BERLIN).replace(tzinfo=None)


def _event_key(event: CalendarEvent) -> tuple[str, str]:
    """Duplikat-Schluessel: Titel normalisiert plus Start (bzw. Tag)."""
    start = _local_naive(event.start)
    if event.all_day:
        return (_norm_title(event.summary), start.date().isoformat())
    return (_norm_title(event.summary), start.isoformat(timespec="minutes"))


def _event_when(event: CalendarEvent, today: date) -> str:
    """'am Mo 07.12. um 14:00' bzw. 'am Mo 07.12. ganztägig'."""
    start = _local_naive(event.start)
    label = day_range(start.date(), today).label
    if event.all_day:
        return f"{label} ganztägig"
    return f"{label} um {start.strftime('%H:%M')}"


def _overlap_hint(overlaps: list[CalendarEvent]) -> str:
    """D1: 'Achtung: überschneidet sich mit 'X' 14:00-15:00.' (max. drei)."""
    if not overlaps:
        return ""
    names = [
        f"'{e.summary}' {_local_naive(e.start).strftime('%H:%M')}"
        f"-{_local_naive(e.end).strftime('%H:%M')}"
        for e in overlaps[:_MAX_OVERLAP_NAMES]
    ]
    text = "Achtung: überschneidet sich mit " + ", ".join(names)
    rest = len(overlaps) - _MAX_OVERLAP_NAMES
    if rest > 0:
        text += f" und {rest} weitere"
    return text + "."


# ------------------------------------------------------------------
# Patterns
# ------------------------------------------------------------------

TERMINE_PATTERN = re.compile(
    r"^termine?\s+(morgen|heute|(?:ü|ue)bermorgen|woche"
    r"|(?:diese|n(?:ä|ae)chste|kommende)\s+woche"
    # #1684 E5: Wochentag wie in der Terminsuche (D2)
    r"|(?:(?:am|n(?:ä|ae)chsten|kommenden)\s+)?"
    r"(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)"
    r"|monat|dieser\s+monat|diesen\s+monat|restlicher\s+monat"
    r"|(\d{1,2}))$",
    re.IGNORECASE,
)

# #1644 T-E6: Natuerlichsprachige Terminliste -- "zeig (mir) (meine)
# termine", "zeig mir termine der nächsten tage", "termine der nächsten
# woche", "zeig mir termine in den nächsten 3 tagen". Ohne Zeitangabe
# heute (wie "termine"), "nächste(n) tage" = 7 Tage, mit Zahl N Tage.
# "der/in der nächsten woche" ist seit #1689 E7 die Kalenderwoche Mo-So.
# Ohne diesen Eintrag griff CONTACT_LOOKUP ("zeig <name>") bzw. gar nichts.
TERMINE_LIST_NL_PATTERN = re.compile(
    r"^(?:(?:zeig(?:e)?|liste?|nenn(?:e)?)\s+(?:mir\s+)?(?:(?:meine|die|alle)\s+)?termine"
    # "zeig mir" ist ein Router-Fuellwort und wird vorher entfernt
    r"|(?:(?:meine|die|alle)\s+)?termine)"
    r"(?:\s+(?:der|in\s+der|in\s+den|f(?:ü|ue)r\s+die|f(?:ü|ue)r|in)?\s*"
    r"(?:n(?:ä|ae)chsten|kommenden)\s+(?:(\d{1,2})\s+)?(tagen?|woche))?"
    r"\s*\??$",
    re.IGNORECASE,
)

# Regex für Termin-Erstellung (flexibel):
# "termin: Zahnarzt 2026-03-20 14:00"
# "termin: Zahnarzt morgen 14:00" / "termin Zahnarzt heute 18:00"
# "termin: Zahnarzt am 30.03 14:00" / "termin: Zahnarzt 30.03.2026 14:00"
# "termin Zahnarzt am Freitag 10:00" / "... nächsten Freitag 10:00"
# "termin: Geburtstag Lisa 28.09 jährlich"  (Ganztags + Wiederholung)
# "termin: Urlaub 15.07" / "termin: Urlaub 24.12."  (Ganztags ohne Uhrzeit)
# Auch ohne Doppelpunkt: "termin Zahnarzt morgen 14:00"
# Auch mit "erstelle": "erstelle termin Zahnarzt morgen 14:00"
# #1689 E8: "termin eintragen: <Titel> <YYYY-MM-DD> [HH:MM]" ist die
# eindeutige Form (bestaetigter Vorschlag) und legt immer sofort an.
# #1735 D1: Datum wie die Terminsuche (resolve_day), "am"/"für" vor dem
# Datum gehoert nicht zum Titel. D5: Titel mit Such-/Loeschverb am Anfang
# ist kein Anlegen ("termin suche zahnarzt morgen" -> termin_search).
# "\s*" im Lookahead: sonst weicht das "\s*" der Praefixe bei doppeltem
# Leerzeichen per Backtracking aus und der Lookahead sieht nur Leerraum.
_CREATE_VERB_BLOCK = (
    r"(?!\s*(?:suche?|such|finde?|l(?:ö|oe)sch(?:e|en)?|entferne?n?|storniere?n?)\b)"
)
_CREATE_WEEKDAYS = "montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag"
TERMIN_CREATE_PATTERN = re.compile(
    r"^(?:bitte\s+)?"
    r"(?:termin\s+eintragen\s*:\s*"  # eindeutige Form (#1689 E8)
    r"|(?:erstelle?\s+(?:(?:einen?\s+)?termin\s*[:\s]?\s*)"  # "erstelle termin"
    r"|neuer?\s+termin[:\s]\s*"  # "neuer termin: ..."
    r"|termin[:\s]\s*)" + _CREATE_VERB_BLOCK + r")"  # oder "termin: ..."
    r"(?P<title>.+?)\s+"  # Titel (non-greedy)
    r"(?:(?:am|f(?:ü|ue)r)\s+)?"  # "am"/"für" gehoert zum Datum
    r"(?:(?P<rel>heute|morgen|(?:ü|ue)bermorgen)"
    r"|(?:(?P<wd_prefix>n(?:ä|ae)chsten|kommenden)\s+)?"
    r"(?P<wd>" + _CREATE_WEEKDAYS + r")"
    r"|(?P<ddmm>\d{1,2}\.\d{1,2}(?:\.(?:\d{4}|\d{2}))?)\.?"  # TT.MM[.JJ(JJ)][.]
    r"|(?P<iso>\d{4}-\d{2}-\d{2}))"  # YYYY-MM-DD
    # #1735 D2: Uhrzeit (optional) -- HH:MM [uhr], HH uhr, um HH[:MM] [uhr],
    # HH.MM uhr, um HH.MM. "HH.MM" allein ist keine Uhrzeit (Kollision TT.MM).
    r"(?:\s+(?:um\s+(?P<time_um>\d{1,2}(?:[:.]\d{2})?)(?:\s*uhr)?"
    r"|(?P<time>\d{1,2}:\d{2})(?:\s*uhr)?"
    r"|(?P<time_uhr>\d{1,2}(?:\.\d{2})?)\s*uhr))?"
    r"(?:\s+(?P<recurrence>jährlich|monatlich|wöchentlich|täglich"
    r"|yearly|monthly|weekly|daily)"
    r"(?:\s+wiederhol(?:en|end))?)?$",
    re.IGNORECASE,
)


def create_time_text(match: re.Match[str]) -> str | None:
    """#1735 D2: Rohtext der Uhrzeit aus einer TERMIN_CREATE_PATTERN-Fundstelle."""
    return match.group("time") or match.group("time_um") or match.group("time_uhr")


def normalize_create_time(raw: str) -> str:
    """#1735 D2: "14", "9:30", "14.30" -> "HH:MM".

    Raises:
        ValueError: Stunde nicht 0-23 oder Minute nicht 0-59 ("25 uhr").
    """
    hour_text, _, minute_text = raw.replace(".", ":").partition(":")
    hour = int(hour_text)
    minute = int(minute_text) if minute_text else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Ungueltige Uhrzeit: {raw}")
    return f"{hour:02d}:{minute:02d}"


_CREATE_TIME_FORMS = (
    "Uhrzeit-Formate: 14:00, 14 uhr, um 14, um 9:30, 14.30 uhr (Stunde 0-23)"
)
_CREATE_DATE_FORMS = (
    "Datum-Formate: heute, morgen, übermorgen, (am) Freitag, nächsten Freitag, "
    "(am) 30.03(.), 30.03.2026, 2026-03-30"
)


def resolve_create_day(match: re.Match[str], today: date) -> date:
    """#1735 D1: Datum einer TERMIN_CREATE_PATTERN-Fundstelle aufloesen.

    Gleiche Regeln wie die Terminsuche (``resolve_day``): Wochentag und
    TT.MM ohne Jahr = naechstes Vorkommen einschliesslich heute,
    "nächsten/kommenden <Wochentag>" ohne heute, mit Jahr wie angegeben.

    Raises:
        ValueError: ungueltiges Datum (z.B. 31.02.).
    """
    if match.group("iso"):
        return date.fromisoformat(match.group("iso"))
    if match.group("rel"):
        return resolve_day(today=today, rel_day=match.group("rel"))
    if match.group("wd"):
        return resolve_day(
            today=today,
            weekday=match.group("wd"),
            include_today=not match.group("wd_prefix"),
        )
    return resolve_day(today=today, date_str=match.group("ddmm"))


#: #1689 E8: Praefix der eindeutigen Anlege-Form (siehe TERMIN_CREATE_PATTERN).
_TERMIN_EXPLICIT_PREFIX = re.compile(
    r"^(?:bitte\s+)?termin\s+eintragen\s*:", re.IGNORECASE
)

#: #1689 E8: Beginnt der Titel hiermit, war vermutlich Suchen gemeint.
_CREATE_AMBIGUOUS_TITLE_PREPOSITIONS = frozenset(
    {"mit", "bei", "beim", "zu", "zum", "zur", "von", "ueber", "über"}
)


def _title_starts_with_preposition(title: str) -> bool:
    words = title.split()
    return bool(words) and words[0].lower() in _CREATE_AMBIGUOUS_TITLE_PREPOSITIONS


def termin_create_explicit_command(
    title: str, day: date, time_str: str | None, recurrence_str: str | None
) -> str:
    """Eindeutige Anlege-Form fuer den bestaetigten Vorschlag (#1689 E8).

    Mit ISO-Datum, damit ein "ja" nach Mitternacht nicht "morgen" neu
    aufloest, und mit dem Praefix "termin eintragen:", der nie erneut
    einen Vorschlag ausloest (keine Endlosschleife).
    """
    parts = [f"termin eintragen: {title}", day.isoformat()]
    if time_str:
        parts.append(time_str)
    if recurrence_str:
        parts.append(recurrence_str)
    return " ".join(parts)


# Regex für Termin löschen:
# "termin löschen abc123", "lösche termin abc123", "lösche den termin abc123"
# "termin löschen alle", "lösche alle termine"
# "lösch den 2. termin", "entferne termin 1"
#
# 2026-05-11 (Smoketest-Fix): zweite/dritte Alternative MUSS jetzt einen
# expliziten ``termin``-Marker enthalten, sonst matchte "lösch alle" mit
# text="alle" und endete fälschlich im Termin-Delete-Pfad. Beide ``termin``-
# Marker waren vorher optional in derselben Alternative -- jetzt aufgesplittet
# in zwei Sub-Alternativen, jede mit Pflicht-``termin`` an einer der zwei
# Positionen.
TERMIN_DELETE_PATTERN = re.compile(
    r"(?:bitte\s+)?"
    # Alt A: "termin löschen <text>"
    r"(?:termin[e]?\s+(?:löschen|lösche|entferne[n]?|lösch|storniere[n]?)\s+(.+)"
    # Alt B: "lösche [den/die/alle] termin[e] [<text>]"
    r"|(?:lösche?|entferne?|storniere?)\s+(?:den\s+|die\s+|alle\s+)?termin[e]?(?:\s+(.+))?$"
    # Alt C: "lösche [den/die/alle] <text> termin[e]"
    r"|(?:lösche?|entferne?|storniere?)\s+(?:den\s+|die\s+|alle\s+)?(.+?)\s+termin[e]?$"
    r")",
    re.IGNORECASE,
)

# #1756 D1c: Ein Loesch-Ziel ohne Titel-Treffer gilt nur dann als Event-ID,
# wenn es wie eine aussieht: ein Token ohne Leerraum, mind. 8 Zeichen, mit
# mind. einer Ziffer, nur ID-Zeichen. Enger als der fruehere Fallback
# "len > 3" (der schickte jedes unbekannte Wort ans Backend; CalDAV meldet
# eine unbekannte UID idempotent als geloescht), aber weiter als reines
# UUID-Muster: Google-Event-IDs (base32hex) und UIDs fremder CalDAV-Clients
# ("...@google.com", Outlook-Hex) sind keine UUIDs.
_EVENT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._-]{7,}")


def _looks_like_event_id(token: str) -> bool:
    """True, wenn ``token`` als Event-ID an das Backend gehen darf (#1756)."""
    return bool(_EVENT_ID_RE.fullmatch(token)) and any(c.isdigit() for c in token)


# Regex für Termin-Suche: "termin suche Zahnarzt", "suche den termin Zahnarzt"
# #1644 T-E1: Plural "termine" und Fuellwoerter (mal/mir/bitte, den/die/
# meine) -- "suche termine mit mutter", "such mal den termin mit mutter".
TERMIN_SEARCH_PATTERN = re.compile(
    r"(?:termine?\s+(?:suche?|finde?|such)\s+(.+)"
    r"|(?:suche?|finde?)\s+(?:(?:mal|mir|bitte)\s+)*"
    r"(?:(?:den|die|meine?n?)\s+)?termine?\s+(.+)"
    # #1684 E6: "termine mit Lisa (morgen)" ohne Suchverb. Nur am Anfang
    # und nur mit Praeposition, damit "termine morgen" Liste bleibt.
    r"|^termine?\s+((?:mit|von|bei|beim|zu|zum|zur|(?:ü|ue)ber)\s+.+))",
    re.IGNORECASE,
)

#: #1644 T-E2: Fuehrende Praepositionen/Fuellwoerter der Termin-Query
#: ("mit mutter" -> "mutter"). Datumsangaben ("am Freitag", "morgen")
#: loest seit #1676 F3 ``extract_date_range`` als Zeitraum heraus.
_TERMIN_QUERY_LEADING_WORDS = frozenset(
    {
        "mit", "von", "bei", "beim", "zu", "zum", "zur",
        "fuer", "für", "ueber", "über", "im",
        "mal", "bitte", "den", "die", "meine",
    }
)  # fmt: skip


_TRAILING_SENTENCE_PUNCT = re.compile(r"(?:[?!]+|(?<=[^\d\s.])\.)\s*$")


def strip_sentence_punct(query: str) -> str:
    """Satzzeichen am Ende entfernen ("morgen?" -> "morgen", PR #429).

    Ein Punkt nach einer Ziffer bleibt (Datum "am 24.12.").
    """
    previous = None
    query = query.strip()
    while previous != query:
        previous = query
        query = _TRAILING_SENTENCE_PUNCT.sub("", query).rstrip()
    return query


def clean_termin_query(query: str) -> str:
    """Entfernt fuehrende Praepositionen/Fuellwoerter aus der Termin-Query."""
    words = query.split()
    while words and words[0].lower() in _TERMIN_QUERY_LEADING_WORDS:
        words.pop(0)
    return " ".join(words)


# ------------------------------------------------------------------
# Helper
# ------------------------------------------------------------------


def _parse_recurrence(text: str) -> list[str] | None:
    """Übersetzt Wiederholungstext in RRULE-Strings für die Google Calendar API."""
    if not text:
        return None
    mapping = {
        "jährlich": "RRULE:FREQ=YEARLY",
        "yearly": "RRULE:FREQ=YEARLY",
        "monatlich": "RRULE:FREQ=MONTHLY",
        "monthly": "RRULE:FREQ=MONTHLY",
        "wöchentlich": "RRULE:FREQ=WEEKLY",
        "weekly": "RRULE:FREQ=WEEKLY",
        "täglich": "RRULE:FREQ=DAILY",
        "daily": "RRULE:FREQ=DAILY",
    }
    rrule = mapping.get(text.lower().strip())
    return [rrule] if rrule else None


# ------------------------------------------------------------------
# Handler
# ------------------------------------------------------------------


class CalendarCommandHandler(CommandHandler):
    """Handler für Kalender-Commands (Termine)."""

    def __init__(
        self,
        calendar: GoogleCalendarClient | None = None,
        contact_store: ContactStore | None = None,
        default_user_id: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._calendar = calendar
        # #1676 E4: injizierbare Uhr (timezone-aware) fuer die Terminsuche
        self._clock = clock or (lambda: datetime.now(BERLIN))
        # #1644 G-E1: Geburtstage in der Terminliste (Quelle wie Briefing)
        self._contact_store = contact_store
        self._default_user_id = default_user_id
        self._last_events: list[CalendarEvent] = []
        # #1769 D4: zuletzt gesehene Termine (Liste, Suche, Anlegen,
        # Tagesabfrage) fuer den Duplikat-Schluessel beim Loeschen per ID,
        # und die Schluessel der zuletzt geloeschten Termine.
        self._known_events: dict[str, CalendarEvent] = {}
        self._recent_deletions: dict[tuple[str, str], datetime] = {}

    # -- CommandHandler interface ------------------------------------

    @property
    def simple_commands(self) -> set[str]:
        return {"termine", "kalender"}

    @property
    def patterns(self) -> list[tuple[re.Pattern[str], str, bool, bool]]:
        # NOTE: TERMIN_CREATE_PATTERN must come BEFORE TERMINE_PATTERN
        # (order matters for matching priority)
        return [
            (TERMIN_CREATE_PATTERN, "termin_create", False, False),
            (TERMIN_DELETE_PATTERN, "termin_delete", False, False),
            (TERMIN_SEARCH_PATTERN, "termin_search", False, True),
            (TERMINE_PATTERN, "termine", False, False),
            (TERMINE_LIST_NL_PATTERN, "termine", False, False),
        ]

    @property
    def command_descriptions(self) -> list[str]:
        return [
            "termine: Termine heute anzeigen",
            "termine morgen: Termine morgen",
            "termine übermorgen / termine freitag: Termine an diesem Tag",
            "termine diese woche / nächste woche: Termine Montag bis Sonntag",
            "termine woche: Termine der nächsten 7 Tage",
            "termine monat: Termine bis Monatsende",
            "termin suche <begriff>: Termine durchsuchen (auch 'suche termine mit <name>')",
            "termine mit <name> [datum]: Termine mit <name> suchen, optional im Zeitraum",
            "zeig mir termine der nächsten tage: Termine der nächsten 7 Tage",
            "termin: <Titel> <Datum> <Uhrzeit>: Termin erstellen (morgen, übermorgen, DD.MM, YYYY-MM-DD)",
            "lösche termin <Titel/ID>: Termin löschen",
            "lösche den 2. termin / lösche alle termine: Aus letztem Ergebnis",
        ]

    @property
    def keywords(self) -> dict[str, list[str]]:
        return {
            "termine_monat": [
                "diesen monat",
                "dieser monat",
                "restlicher monat",
                "monat termine",
                "monatsübersicht",
                "monatsplan",
                "was steht diesen monat an",
                "termine im monat",
            ],
            "termine_woche": [
                "nächste woche",
                "diese woche",
                "woche termine",
                "wochenplan",
                "wochenübersicht",
            ],
            "termine_morgen": [
                "morgen termine",
                "habe ich morgen",
                "bin ich morgen frei",
                "was hab ich morgen vor",
            ],
            "termine": [
                "was steht an",
                "welche termine",
                "nächster termin",
                "termine heute",
                "habe ich termine",
                "zeitplan",
                "terminplan",
                "agenda",
                "was hab ich vor",
                "hab ich heute was",
                "bin ich heute frei",
            ],
            "termin_create": [
                "neuer termin",
                "termin erstellen",
                "termin anlegen",
                "termin hinzufügen",
                "kalender eintrag",
            ],
            "termin_search": [
                "termin suche",
                "termin finden",
                "suche termin",
                "suche den termin",
            ],
        }

    def execute(self, command: str, raw_text: str) -> CommandResult:
        """Führt einen erkannten Calendar-Command aus."""
        if command in ("termine", "kalender"):
            return self._cmd_termine(raw_text, variant="termine")
        if command == "termine_monat":
            return self._cmd_termine(raw_text, variant="termine_monat")
        if command == "termine_woche":
            return self._cmd_termine(raw_text, variant="termine_woche")
        if command == "termine_morgen":
            return self._cmd_termine(raw_text, variant="termine_morgen")
        if command == "termin_create":
            return self._cmd_termin_create(raw_text)
        if command == "termin_search":
            return self._cmd_termin_search(raw_text)
        if command == "termin_delete":
            return self._cmd_termin_delete(raw_text)

        return CommandResult(
            command=command,
            success=False,
            text=f"Unbekannter Calendar-Command: {command}",
        )

    # -- Command implementations ------------------------------------

    def _cmd_termine(self, raw_text: str, variant: str = "termine") -> CommandResult:
        """Termine abfragen (heute, morgen, woche, N Tage)."""
        if not self._calendar:
            return self.not_configured("termine", "Kalender", setup_step=4)

        # Lesender Command: auch Suffix-Fuellwoerter ignorieren, sonst faellt
        # "termine der nächsten 3 tage bitte" auf heute zurueck (PR #426,
        # Codex P2). execute() strippt bewusst nur Prefix-Fuellwoerter.
        normalized = strip_filler_suffix(raw_text.strip().lower())
        now = self._clock()
        today = now.astimezone(BERLIN).date()

        try:
            label, window = self._termine_window(normalized, variant, now, today)
            if isinstance(window, DateRange):
                # #1684 E5: Kalendertage/-wochen wie die Terminsuche (D3)
                events = self._calendar.get_events_range(
                    start=window.start, end=window.end
                )
                birthdays = self._birthdays_in_range(window, today)
            else:
                # Rollierend ab jetzt ("nächste N Tage", Monat): jetzt + N*24h
                events = self._calendar.get_events(days=window)
                # #1644 G-E1: Geburtstagsfenster = Zeitraum der Liste
                birthdays = self._birthday_block(0, window, today=today)

            # Letzte Events speichern (für "lösche alle/den 2.")
            self._last_events = events
            self._remember(events)

            text = f"{label}:\n{self._calendar.format_events(events)}"
            if birthdays:
                text += f"\n\n{birthdays}"
            return CommandResult(command="termine", success=True, text=text)

        except Exception as e:
            logger.error("Kalender-Abfrage fehlgeschlagen: %s", e)
            return CommandResult(
                command="termine",
                success=False,
                text=user_friendly_error(e, "Kalender"),
            )

    def _birthday_block(self, offset: int, days: int, today: date | None = None) -> str:
        """#1644 G-E1: Block "Geburtstage:" fuer den Zeitraum der Liste.

        Quelle wie im Morgen-Briefing (ContactStore, G3(1) aus #1639). Leer,
        wenn kein Store verdrahtet ist, keine Geburtstage anstehen oder der
        Store-Zugriff scheitert (die Terminliste selbst bleibt dann intakt).
        ``today`` ist optional (Terminsuche: Datum in Europe/Berlin).
        """
        if self._contact_store is None or not self._default_user_id:
            return ""
        if today is None:
            today = date.today()
        try:
            lines = birthday_lines(
                self._contact_store,
                self._default_user_id,
                start=today + timedelta(days=offset),
                days=days,
                today=today,
            )
        except Exception as e:
            logger.warning("Geburtstage fuer Terminliste nicht lesbar: %s", e)
            return ""
        if not lines:
            return ""
        return "Geburtstage:\n" + "\n".join(f"  {line}" for line in lines)

    def _termine_window(
        self, normalized: str, variant: str, now: datetime, today: date
    ) -> tuple[str, DateRange | int]:
        """#1684 E5: Label und Fenster der Terminliste.

        Kalendertage und -wochen (heute, morgen, übermorgen, Wochentag,
        diese/nächste Woche) als ``DateRange`` in Europe/Berlin, also
        dieselben Grenzen wie die Terminsuche. Rollierende Fenster ("woche"
        = nächste 7 Tage, "nächste N Tage", Monat) als Anzahl Tage ab jetzt.
        """
        match = TERMINE_PATTERN.match(normalized)

        def _day_or_week(expr: str) -> tuple[str, DateRange | int]:
            _, rng = extract_date_range(expr, now)
            if rng is None:  # vom Pattern ausgeschlossen, nur Absicherung
                return "Termine heute", day_range(today, today)
            if expr in ("heute", "morgen"):
                return f"Termine {expr}", rng
            return f"Termine {rng.label}", rng

        # Keyword-Variante hat Vorrang (z.B. "nächste woche" → termine_woche)
        if variant == "termine_monat":
            days = self._days_remaining_in_month(today)
            return f"Termine (restlicher Monat, {days} Tage)", days
        if variant == "termine_woche":
            # "was hab ich nächste woche" -> Kalenderwoche wie die Suche;
            # "wochenplan" o.ä. ohne diese/nächste bleibt nächste 7 Tage.
            _, rng = extract_date_range(normalized, now)
            if rng is not None and rng.label.startswith(
                ("diese Woche", "nächste Woche")
            ):
                return f"Termine {rng.label}", rng
            return "Termine (nächste 7 Tage)", 7
        if variant == "termine_morgen":
            return _day_or_week("morgen")
        if match:
            param = match.group(1).lower()
            if param == "woche":
                return "Termine (nächste 7 Tage)", 7
            if param in ("monat", "dieser monat", "diesen monat", "restlicher monat"):
                days = self._days_remaining_in_month(today)
                return f"Termine (restlicher Monat, {days} Tage)", days
            if match.group(2):
                days = int(match.group(2))
                return f"Termine (nächste {days} Tage)", days
            return _day_or_week(param)
        nl_match = TERMINE_LIST_NL_PATTERN.match(normalized)
        if nl_match and nl_match.group(2):
            if nl_match.group(2).lower() == "woche" and not nl_match.group(1):
                # #1689 E7: "der/in der nächsten woche" = Kalenderwoche Mo-So
                # wie "termine nächste woche" (aendert #1644 T-E6 bewusst).
                _, rng = extract_date_range(normalized, now)
                if rng is not None:
                    return f"Termine {rng.label}", rng
            # #1644 T-E6: "zeig mir termine der nächsten (3) tage"
            days = int(nl_match.group(1) or 7)
            return f"Termine (nächste {days} Tage)", days
        return _day_or_week("heute")

    def _birthdays_in_range(self, date_range: DateRange, today: date) -> str:
        """Geburtstagsblock fuer einen Kalender-Zeitraum, erst ab heute.

        Vergangene Tage zaehlen nicht ("diese Woche" ab Montag, "am
        01.12.2026"): "wird N - in 360 Tagen" waere irrefuehrend (#1680 A3).
        """
        bday_start = max(date_range.first_day, today)
        if bday_start >= date_range.end_day:
            return ""
        return self._birthday_block(
            (bday_start - today).days,
            (date_range.end_day - bday_start).days,
            today=today,
        )

    @staticmethod
    def _days_remaining_in_month(today: date | None = None) -> int:
        """Berechnet die verbleibenden Tage bis Monatsende (inkl. heute)."""
        if today is None:
            today = date.today()
        last_day = calendar.monthrange(today.year, today.month)[1]
        return last_day - today.day + 1  # +1: heute mitzählen

    def _termin_create_proposal(
        self,
        title: str,
        day: date,
        time_str: str | None,
        recurrence_str: str | None,
        in_past: bool = False,
        duplicate: bool = False,
        overlap_hint: str = "",
    ) -> CommandResult:
        """#1689 E8: Rueckfrage statt sofortigem Anlegen (PendingInitiative).

        "ja" fuehrt die eindeutige Form aus, jede andere Nachricht verwirft
        den Vorschlag (Bridge, #1661/#1669). LLM- und Sequenz-Pfade legen
        sofort an (``action_deferred``, siehe CommandResult). ``in_past``
        ergaenzt den Hinweis aus #1735 D4.
        """
        today = self._clock().astimezone(BERLIN).date()
        when = f"um {time_str}" if time_str else "ganztägig"
        recurrence = f" ({recurrence_str})" if recurrence_str else ""
        label = day_range(day, today).label
        past = " (liegt in der Vergangenheit)" if in_past else ""
        skip_text: str | None = None
        if duplicate:
            # #1769 D1: Duplikat -> Rueckfrage; D2: in LLM-/Multi-Line-/
            # Sequenz-/Ketten-Pfaden NICHT anlegen (deferred_skip_text).
            text = (
                f"'{title}' {label} {when}{recurrence}{past} gibt es schon. "
                "Trotzdem nochmal eintragen?"
            )
            skip_text = (
                f"'{title}' {label} {when} gibt es schon, nicht erneut eingetragen."
            )
        else:
            text = f"Soll ich '{title}' {label} {when}{recurrence}{past} eintragen?"
        if overlap_hint:
            text += f" {overlap_hint}"
        return CommandResult(
            command="termin_create",
            success=True,
            text=text,
            proposed_command=termin_create_explicit_command(
                title, day, time_str, recurrence_str
            ),
            action_deferred=True,
            deferred_skip_text=skip_text,
        )

    def _remember(self, events: list[CalendarEvent]) -> None:
        """#1769 D4: Termine mit ID fuer den Duplikat-Schluessel merken."""
        for event in events:
            if not event.event_id:
                continue
            self._known_events.pop(event.event_id, None)
            self._known_events[event.event_id] = event
        while len(self._known_events) > _KNOWN_EVENTS_MAX:
            self._known_events.pop(next(iter(self._known_events)))

    def _forget(self, event_id: str) -> None:
        """Geloeschten Termin aus Cache und Merkliste entfernen (#1756 D3)."""
        self._last_events = [e for e in self._last_events if e.event_id != event_id]
        self._known_events.pop(event_id, None)

    def _day_conflicts(
        self,
        title: str,
        day: date,
        start: datetime,
        all_day: bool,
        today: date,
    ) -> tuple[CalendarEvent | None, list[CalendarEvent]]:
        """#1769 D1: Duplikat und Ueberschneidungen am Tag des neuen Termins.

        Duplikat: gleicher Titel (normalisiert), gleiche Art, gleicher Start
        bzw. Tag. Ueberschneidung: vorhandener Termin MIT Uhrzeit, der das
        Intervall des neuen Termins (Standarddauer) ueberlappt; Ganztags-
        termine zaehlen auf beiden Seiten nicht. D3: Jeder Fehler der
        Pruefung -> WARNING, angelegt wird trotzdem.
        """
        assert self._calendar is not None  # caller filtered
        try:
            # PR #440 Review: Abfrage = Kandidaten-Intervall, nicht der ganze
            # Tag. Mit Uhrzeit [Start, Start + Dauer) -- reicht ueber
            # Mitternacht und enthaelt Duplikat (gleicher Start) und alle
            # Ueberschneidungen; fremde Termine des Tages koennen das Limit
            # nicht ausschoepfen. Ganztaegig: der Tag (nur Duplikate).
            if all_day:
                rng = day_range(day, today)
                q_start, q_end = rng.start, rng.end
            else:
                q_start = start.replace(tzinfo=BERLIN)
                q_end = q_start + _CREATE_DURATION
            existing = list(
                self._calendar.get_events_range(
                    q_start, q_end, max_results=_CONFLICT_QUERY_MAX
                )
            )
            self._remember(existing)
            norm = _norm_title(title)
            new_end = start + _CREATE_DURATION
            duplicate: CalendarEvent | None = None
            overlaps: list[CalendarEvent] = []
            for event in existing:
                if (
                    duplicate is None
                    and _norm_title(event.summary) == norm
                    and bool(event.all_day) == all_day
                ):
                    ev_start = _local_naive(event.start)
                    same = ev_start.date() == day if all_day else ev_start == start
                    if same:
                        duplicate = event
                        continue
                if all_day or event.all_day:
                    continue
                if (
                    _local_naive(event.start) < new_end
                    and _local_naive(event.end) > start
                ):
                    overlaps.append(event)
            return duplicate, overlaps
        except Exception as e:  # noqa: BLE001 -- D3: Hilfe, kein Blocker
            logger.warning("Duplikatpruefung fehlgeschlagen, lege trotzdem an: %s", e)
            return None, []

    def _cmd_termin_create(self, raw_text: str) -> CommandResult:
        """Neuen Termin erstellen."""
        if not self._calendar:
            return self.not_configured("termin_create", "Kalender", setup_step=4)

        match = TERMIN_CREATE_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="termin_create",
                success=False,
                text="Format: termin: Titel morgen 14:00\n"
                "Oder Ganztags: termin: Titel 30.03\n"
                + _CREATE_DATE_FORMS
                + "\n"
                + _CREATE_TIME_FORMS,
                kind="needs_input",  # #1735 D3: Fehleingabe, kein Alarm
            )

        title = match.group("title").strip()
        raw_time = create_time_text(match)  # None wenn keine Uhrzeit
        recurrence_str = match.group("recurrence")  # None ohne Wiederholung

        # #1735 D1: gemeinsame Tageslogik, Berliner Datum der Handler-Uhr
        today = self._clock().astimezone(BERLIN).date()
        try:
            day = resolve_create_day(match, today)
        except ValueError:
            date_text = (
                match.group("iso")
                or match.group("rel")
                or match.group("ddmm")
                or " ".join(filter(None, (match.group("wd_prefix"), match.group("wd"))))
            )
            return CommandResult(
                command="termin_create",
                success=False,
                text=f"Ungültiges Datum: '{date_text}'.\n" + _CREATE_DATE_FORMS,
                kind="needs_input",
            )
        date_parsed = datetime(day.year, day.month, day.day)

        # #1735 D2: Uhrzeit auf HH:MM normalisiert ("14 uhr" -> "14:00")
        time_str: str | None = None
        start = date_parsed
        all_day = raw_time is None
        if raw_time is not None:
            try:
                time_str = normalize_create_time(raw_time)
            except ValueError:
                return CommandResult(
                    command="termin_create",
                    success=False,
                    text=f"Ungültige Uhrzeit: '{raw_time}'.\n" + _CREATE_TIME_FORMS,
                    kind="needs_input",
                )
            hour, minute = time_str.split(":")
            start = date_parsed.replace(hour=int(hour), minute=int(minute))

        # #1735 D4: Zeitpunkt vor jetzt (Berlin) bzw. ganztaegig vor heute
        now_local = self._clock().astimezone(BERLIN).replace(tzinfo=None)
        in_past = day < today if all_day else start < now_local

        # #1689 E8: Mehrdeutiges Anlegen (ganztaegig oder Titel mit
        # Praeposition, z.B. "termin mit Lisa morgen") nur als Vorschlag,
        # ebenso ein Zeitpunkt in der Vergangenheit (#1735 D4). Die
        # eindeutige Form "termin eintragen:" legt immer an (keine Schleife).
        explicit = bool(_TERMIN_EXPLICIT_PREFIX.match(raw_text.strip()))

        # #1769 D1: Duplikat -> Rueckfrage, Ueberschneidung -> Hinweis. Die
        # eindeutige Form prueft NICHT erneut auf Duplikate (keine Schleife).
        found, overlaps = self._day_conflicts(title, day, start, all_day, today)
        duplicate = None if explicit else found
        hint = _overlap_hint(overlaps)

        if not explicit and (
            duplicate is not None
            or all_day
            or in_past
            or _title_starts_with_preposition(title)
        ):
            return self._termin_create_proposal(
                title,
                day,
                time_str,
                recurrence_str,
                in_past=in_past,
                duplicate=duplicate is not None,
                overlap_hint=hint,
            )

        recurrence = _parse_recurrence(recurrence_str) if recurrence_str else None

        try:
            event = self._calendar.create_event(
                summary=title,
                start=start,
                all_day=all_day,
                recurrence=recurrence,
            )
            # #1758 F12: Datum sichtbar machen ("nächsten Sonntag" -> welcher
            # Tag?), Label wie im Vorschlag aus date_resolution.
            label = day_range(day, today).label
            text = f"Termin erstellt {label}: {event.format_short()}"
            if recurrence:
                text += f" (wiederholt: {recurrence_str})"
            if hint:
                text += f"\n{hint}"
            self._remember([event])
            return CommandResult(
                command="termin_create",
                success=True,
                text=text,
            )
        except Exception as e:
            logger.error("Termin erstellen fehlgeschlagen: %s", e)
            return CommandResult(
                command="termin_create",
                success=False,
                text=user_friendly_error(e, "Termin erstellen"),
            )

    def _cmd_termin_search(self, raw_text: str) -> CommandResult:
        """Termine per Volltextsuche finden."""
        if not self._calendar:
            return self.not_configured("termin_search", "Kalender", setup_step=4)

        match = TERMIN_SEARCH_PATTERN.search(raw_text.strip())
        if not match:
            return CommandResult(
                command="termin_search",
                success=False,
                text="Suchbegriff fehlt. Beispiel: termin suche Zahnarzt",
                kind="needs_input",
            )

        # Drei alternative Gruppen im Pattern (#1684 E6: "termine mit X");
        # #1644 T-E2: "mit mutter" -> "mutter"
        raw_query = match.group(1) or match.group(2) or match.group(3) or ""
        query = clean_termin_query(strip_sentence_punct(raw_query))
        # #1676 E1: Datumsangabe als Zeitraum heraus, Rest bleibt Textfilter
        rest, date_range = extract_date_range(query, self._clock())
        if date_range is not None:
            return self._termin_search_in_range(clean_termin_query(rest), date_range)
        if not query:
            return CommandResult(
                command="termin_search",
                success=False,
                text="Suchbegriff fehlt. Beispiel: termin suche Zahnarzt",
                kind="needs_input",
            )
        try:
            events = self._calendar.search_events(query, days=90)
            if not events:
                # #1644 T-E5: Websuche bleibt per "google" erreichbar
                return CommandResult(
                    command="termin_search",
                    success=True,
                    text=(
                        f"Keine Termine gefunden für '{query}'. "
                        f"Im Internet suchen? Sag 'google {query}'."
                    ),
                    kind="not_found",
                )

            self._last_events = events
            self._remember(events)

            text = f"Suche '{query}' ({len(events)} Treffer):\n"
            text += self._calendar.format_events(events)
            return CommandResult(command="termin_search", success=True, text=text)

        except Exception as e:
            logger.error("Termin-Suche fehlgeschlagen: %s", e)
            return CommandResult(
                command="termin_search",
                success=False,
                text=user_friendly_error(e, "Termin-Suche"),
            )

    def _termin_search_in_range(
        self, query: str, date_range: DateRange
    ) -> CommandResult:
        """#1676 E3: Terminsuche mit Zeitraum (D4/D5/D8).

        Ohne Resttext (D4): Liste fuer den Zeitraum wie die Terminliste,
        inklusive Geburtstagsblock. Mit Resttext (D5): Textfilter (Wort-UND)
        innerhalb des Zeitraums. Der Zeitraum folgt D3 (Europe/Berlin), nicht
        dem rollierenden/UTC-Fenster der Terminliste (#1678 P3).
        """
        assert self._calendar is not None  # vom Aufrufer geprueft
        span = date_range.label
        try:
            if query:
                events = self._calendar.search_events(
                    query, start=date_range.start, end=date_range.end
                )
            else:
                events = self._calendar.get_events_range(
                    start=date_range.start, end=date_range.end
                )
        except Exception as e:
            logger.error("Termin-Suche fehlgeschlagen: %s", e)
            return CommandResult(
                command="termin_search",
                success=False,
                text=user_friendly_error(e, "Termin-Suche"),
            )

        self._last_events = events
        self._remember(events)
        if query:
            if not events:
                # D8: Websuche bleibt per "google" erreichbar (#1644 T-E5)
                return CommandResult(
                    command="termin_search",
                    success=True,
                    text=(
                        f"Keine Termine mit '{query}' {span} gefunden. "
                        f"Im Internet suchen? Sag 'google {query}'."
                    ),
                    kind="not_found",
                )
            text = f"Termine mit '{query}' {span}:\n"
            text += self._calendar.format_events(events)
            return CommandResult(command="termin_search", success=True, text=text)

        # D4: nur Datum -> Liste plus Geburtstage im Zeitraum (ab heute)
        today = self._clock().astimezone(BERLIN).date()
        birthdays = self._birthdays_in_range(date_range, today)
        if not events and not birthdays:
            return CommandResult(
                command="termin_search",
                success=True,
                text=f"Keine Termine {span} gefunden.",
                kind="not_found",
            )
        # Wie die Terminliste: nur Geburtstage -> "Keine Termine." plus Block
        text = f"Termine {span}:\n{self._calendar.format_events(events)}"
        if birthdays:
            text += f"\n\n{birthdays}"
        return CommandResult(command="termin_search", success=True, text=text)

    def _cmd_termin_delete(self, raw_text: str) -> CommandResult:
        """Termin(e) löschen per Event-ID, Index oder 'alle'."""
        if not self._calendar:
            return self.not_configured("termin_delete", "Kalender", setup_step=4)

        normalized = raw_text.strip().lower()

        # "alle" erkennen bevor Regex parst (Regex konsumiert "alle" als Optionalgruppe)
        if re.search(r"alle\s+termin", normalized) or normalized.endswith("alle"):
            return self._delete_all_events()

        match = TERMIN_DELETE_PATTERN.match(raw_text.strip())
        if not match:
            return CommandResult(
                command="termin_delete",
                success=False,
                text="Format: termin löschen <ID> oder lösche den 2. termin",
                kind=RESULT_KIND_NEEDS_INPUT,
            )

        target = (
            (match.group(1) or match.group(2) or match.group(3) or "")
            .strip()
            .rstrip(".")
        )

        # Füllwörter entfernen (bitte, mal, doch, morgen ohne Datum-Kontext)
        filler = {
            "bitte",
            "mal",
            "doch",
            "jetzt",
            "sofort",
            "gleich",
            "morgen",
            "heute",
            "den",
            "die",
            "das",
            "termin",
            "termine",
        }
        clean_words = [w for w in target.lower().split() if w not in filler]
        clean_target = " ".join(clean_words).strip()

        # Wenn nach Füllwort-Bereinigung nichts übrig: "lösch den termin (bitte)"
        # → bei genau 1 Event: diesen löschen
        if not clean_target and self._last_events:
            if len(self._last_events) == 1:
                return self._delete_event_by_index(1)
            return CommandResult(
                command="termin_delete",
                success=False,
                text=f"Welchen? Es gibt {len(self._last_events)} Termine.\n"
                "Sag z.B. 'lösche den 1. termin' oder 'lösche alle termine'.",
                kind=RESULT_KIND_NEEDS_INPUT,
            )

        # Index-basiert: "1", "2.", "den 1.", "den ersten"
        index = self._parse_index(target)
        if index is not None:
            return self._delete_event_by_index(index)

        # #1756 D1: (a) exakte Event-ID aus dem letzten Ergebnis. Die ID
        # wird ohne Fuellwort-Bereinigung verglichen; "#" aus der Anzeige
        # "[#<id>]" ist erlaubt.
        id_target = target.lstrip("#")
        cached = next(
            (e for e in self._last_events if e.event_id and e.event_id == id_target),
            None,
        )
        if cached is not None:
            return self._delete_single(cached)

        # (b) Titel-Suche in den letzten Events (inkl. "Mehrere Treffer")
        if self._last_events:
            by_title = self._delete_event_by_title(target)
            if by_title.success or by_title.kind != RESULT_KIND_NOT_FOUND:
                return by_title

        # (c) kein Titel-Treffer, Ziel sieht aus wie eine Event-ID. Kennt
        # der Handler den Termin (Anlegen/Tagesabfrage), gilt die Duplikat-
        # Sperre auch hier (#1769 D4).
        if _looks_like_event_id(id_target):
            known = self._known_events.get(id_target)
            if known is not None:
                return self._delete_single(known)
            return self._delete_event_by_id(id_target)

        # (d) nichts gefunden -- erwartbar, kein Alarm (#1756 D2)
        if self._last_events:
            text = f"Kein Termin mit '{target}' in den letzten Ergebnissen gefunden."
        else:
            text = (
                f"Kein Termin mit '{target}' gefunden. "
                "Frag erst nach Terminen, z.B. 'termin suche <Titel>'."
            )
        return CommandResult(
            command="termin_delete",
            success=False,
            text=text,
            kind=RESULT_KIND_NOT_FOUND,
        )

    def _delete_all_events(self) -> CommandResult:
        """Zeigt Bestätigungsdialog vor dem Löschen aller Events."""
        if not self._last_events:
            return CommandResult(
                command="termin_delete",
                success=False,
                text="Keine Termine zum Löschen. Frag erst nach Terminen.",
                kind=RESULT_KIND_NOT_FOUND,
            )

        count = len(self._last_events)
        event_ids = [e.event_id for e in self._last_events if e.event_id]
        return CommandResult(
            command="termin_delete",
            success=True,
            text=f"🗑️ {count} Termin{'e' if count != 1 else ''} löschen? "
            "Bestätige mit 'ja'.",
            pending_confirmation=True,
            pending_data={
                "action_type": "bulk_delete_events",
                "event_ids": event_ids,
                "count": count,
            },
        )

    def execute_delete_all_events(self, event_ids: list[str]) -> CommandResult:
        """Führt das Löschen nach Bestätigung aus (von ConfirmationHandler aufgerufen)."""
        if not self._calendar:
            return self.not_configured("termin_delete", "Kalender", setup_step=4)
        deleted = 0
        errors = []
        for eid in event_ids:
            try:
                self._calendar.delete_event(eid)
                deleted += 1
            except Exception as e:
                errors.append(f"{eid}: {e}")

        self._last_events = []

        if errors:
            return CommandResult(
                command="termin_delete",
                success=False,
                text=f"❌ {deleted} gelöscht, {len(errors)} Fehler:\n"
                + "\n".join(errors),
            )

        return CommandResult(
            command="termin_delete",
            success=True,
            text=f"✅ {deleted} Termin{'e' if deleted != 1 else ''} gelöscht.",
        )

    def _delete_event_by_index(self, index: int) -> CommandResult:
        """Löscht einen Termin per Index (1-basiert) aus dem letzten Ergebnis."""
        # Caller (_cmd_termin_delete) filtert "if not self._calendar: return".
        assert self._calendar is not None
        if not self._last_events:
            return CommandResult(
                command="termin_delete",
                success=False,
                text="Keine Termine zum Löschen. Frag erst nach Terminen.",
                kind=RESULT_KIND_NOT_FOUND,
            )

        if index < 1 or index > len(self._last_events):
            return CommandResult(
                command="termin_delete",
                success=False,
                text=f"Index {index} ungültig. Es gibt {len(self._last_events)} Termine.",
                kind=RESULT_KIND_NEEDS_INPUT,
            )

        event = self._last_events[index - 1]
        if not event.event_id:
            return CommandResult(
                command="termin_delete",
                success=False,
                text=f"Termin '{event.summary}' hat keine ID.",
            )

        return self._delete_single(event)

    def _delete_single(self, event: CalendarEvent) -> CommandResult:
        """Loescht genau einen bekannten Termin, mit Duplikat-Sperre.

        #1769 D4 / #1775 (2): Wurde ein Termin mit gleichem Schluessel
        (Titel normalisiert, Start bzw. Tag) in den letzten 120 s schon
        geloescht, wird NICHT geloescht, sondern per PendingConfirmation
        nachgefragt. Ohne Backend-Abfrage: gilt auch bei drei Kopien.
        Unabhaengig vom Pfad (direkt, LLM, Multi-Line, Sequenz, Kette).
        """
        assert self._calendar is not None  # caller filtered
        now = self._clock()
        self._recent_deletions = {
            k: t
            for k, t in self._recent_deletions.items()
            if now - t <= _DUPLICATE_DELETE_WINDOW
        }
        key = _event_key(event)
        if key in self._recent_deletions:
            today = now.astimezone(BERLIN).date()
            return CommandResult(
                command="termin_delete",
                success=True,
                text=f"'{event.summary}' {_event_when(event, today)} gab es doppelt, "
                "eine Kopie habe ich gelöscht. Soll ich die zweite auch löschen?",
                pending_confirmation=True,
                pending_data={
                    "action_type": "delete_event_duplicate",
                    "event_id": event.event_id,
                    "summary": event.summary,
                },
            )
        try:
            self._calendar.delete_event(event.event_id)
        except Exception as e:
            return CommandResult(
                command="termin_delete",
                success=False,
                text=user_friendly_error(e, "Termin löschen"),
            )
        self._recent_deletions[key] = now
        self._forget(event.event_id)
        return CommandResult(
            command="termin_delete",
            success=True,
            text=f"Termin gelöscht: {event.summary}",
        )

    def execute_delete_event_confirmed(
        self, event_id: str, summary: str = ""
    ) -> CommandResult:
        """#1769 D4: Bestaetigte Loeschung der zweiten Kopie (ConfirmationActions).

        Laeuft bewusst NICHT durch die Duplikat-Sperre -- nur diese
        Bestaetigung hebt sie auf, es gibt keine tippbare Umgehungsform.
        """
        if not self._calendar:
            return self.not_configured("termin_delete", "Kalender", setup_step=4)
        known = self._known_events.get(event_id)
        try:
            self._calendar.delete_event(event_id)
        except Exception as e:
            return CommandResult(
                command="termin_delete",
                success=False,
                text=user_friendly_error(e, "Termin löschen"),
            )
        if known is not None:
            self._recent_deletions[_event_key(known)] = self._clock()
        self._forget(event_id)
        return CommandResult(
            command="termin_delete",
            success=True,
            text=f"Termin gelöscht: {summary or event_id}",
        )

    def _delete_event_by_id(self, event_id: str) -> CommandResult:
        """Löscht einen unbekannten Termin direkt per Event-ID (Google/CalDAV-UID)."""
        assert self._calendar is not None  # caller filtered
        try:
            self._calendar.delete_event(event_id)
            self._forget(event_id)
            return CommandResult(
                command="termin_delete",
                success=True,
                text=f"Termin gelöscht (ID: {event_id}).",
            )
        except Exception as e:
            return CommandResult(
                command="termin_delete",
                success=False,
                text=user_friendly_error(e, "Termin löschen"),
            )

    def _delete_event_by_title(self, title: str) -> CommandResult:
        """Löscht einen Termin per Titel-Suche in den letzten Ergebnissen."""
        assert self._calendar is not None  # caller filtered
        if not self._last_events:
            return CommandResult(
                command="termin_delete",
                success=False,
                text="Keine Termine zum Löschen. Frag erst nach Terminen.",
                kind=RESULT_KIND_NOT_FOUND,
            )

        lower = title.lower()
        matches = [
            e for e in self._last_events if lower in e.summary.lower() and e.event_id
        ]

        if not matches:
            return CommandResult(
                command="termin_delete",
                success=False,
                text=f"Kein Termin mit '{title}' in den letzten Ergebnissen gefunden.",
                kind=RESULT_KIND_NOT_FOUND,
            )

        if len(matches) > 1:
            names = "\n".join(f"  - {e.summary}" for e in matches)
            return CommandResult(
                command="termin_delete",
                success=False,
                text=f"Mehrere Treffer für '{title}':\n{names}\n"
                "Bitte genauer angeben oder Index nutzen (z.B. lösche den 1. termin).",
                kind=RESULT_KIND_NEEDS_INPUT,
            )

        return self._delete_single(matches[0])

    @staticmethod
    def _parse_index(text: str) -> int | None:
        """Parst einen Index aus Text ('1', '2.', 'den 1.', 'ersten', 'zweiten')."""
        clean = re.sub(r"^(?:den|die|das)\s+", "", text.lower()).strip().rstrip(".")

        # Zahl direkt
        if clean.isdigit():
            return int(clean)

        # Ordinalzahlen
        ordinals = {
            "ersten": 1,
            "erste": 1,
            "1": 1,
            "zweiten": 2,
            "zweite": 2,
            "2": 2,
            "dritten": 3,
            "dritte": 3,
            "3": 3,
            "vierten": 4,
            "vierte": 4,
            "fünften": 5,
            "fünfte": 5,
        }
        return ordinals.get(clean)


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Manifest
# ---------------------------------------------------------------------------

HELP_SECTION_CALENDAR = """Kalender:
  termine / termine morgen / termine woche / termine monat
  termine uebermorgen / termine freitag / termine naechste woche (Mo-So)
  termin suche <Begriff> -- Termin suchen (naechste 90 Tage)
  suche termine mit <Name> -- ebenso, jedes Wort muss vorkommen
  termine mit <Name> (morgen) -- ebenso, auch ohne 'suche'
  suche termin (mit <Name>) am Freitag / morgen / am 24.12. / naechste woche
    / am wochenende -- Suche bzw. Liste fuer diesen Zeitraum
  zeig mir termine der naechsten (N) tage -- Terminliste
  termin: Titel morgen 14:00 -- Termin erstellen (ohne Uhrzeit oder mit
    'mit/beim/zum ...' am Anfang oder in der Vergangenheit: erst Rueckfrage)
    Datum: heute, morgen, (am) Freitag, naechsten Freitag, (am) 24.12.
    Uhrzeit: 14:00, 14 uhr, um 14, um 9:30, 14.30 uhr
  termin eintragen: Titel 2026-12-24 (14:00) -- sofort, ohne Rueckfrage
  loesche termin <Titel/ID> / loesche alle termine"""


def _factory(ctx: HandlerContext) -> CommandHandler | None:
    return CalendarCommandHandler(
        calendar=ctx.calendar,
        contact_store=ctx.contact_store,
        default_user_id=ctx.default_user_id,
    )


PLUGIN = CommandPlugin(
    name="calendar",
    priority=25,
    category="kalender",
    help_section=HELP_SECTION_CALENDAR,
    factory=_factory,
)
