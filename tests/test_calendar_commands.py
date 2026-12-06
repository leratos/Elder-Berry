"""Tests: CalendarCommandHandler – Termin CRUD, Pattern-Matching."""

from datetime import datetime, date, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.commands.calendar_commands import (
    TERMIN_CREATE_PATTERN,
    TERMIN_DELETE_PATTERN,
    TERMIN_SEARCH_PATTERN,
    TERMINE_PATTERN,
    CalendarCommandHandler,
    _parse_recurrence,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_event(summary="Zahnarzt", event_id="evt123"):
    evt = MagicMock()
    evt.summary = summary
    evt.event_id = event_id
    evt.format_short.return_value = f"{summary} (id={event_id})"
    return evt


@pytest.fixture
def calendar():
    cal = MagicMock()
    cal.get_today.return_value = [_make_event()]
    cal.get_tomorrow.return_value = [_make_event("Meeting", "evt456")]
    cal.get_events.return_value = [_make_event()]
    cal.format_events.return_value = "- Zahnarzt 14:00"
    cal.search_events.return_value = [_make_event()]
    cal.get_events_range.return_value = [_make_event()]
    return cal


@pytest.fixture
def handler(calendar):
    return CalendarCommandHandler(calendar=calendar)


@pytest.fixture
def handler_no_calendar():
    return CalendarCommandHandler(calendar=None)


# ---------------------------------------------------------------------------
# Pattern Tests
# ---------------------------------------------------------------------------


class TestTerminePattern:
    @pytest.mark.parametrize(
        "text,param",
        [
            ("termine morgen", "morgen"),
            ("termine woche", "woche"),
            ("termine 5", "5"),
            ("Termine Morgen", "Morgen"),
        ],
    )
    def test_valid(self, text, param):
        m = TERMINE_PATTERN.match(text.lower())
        assert m is not None

    def test_bare_termine_no_match(self):
        assert TERMINE_PATTERN.match("termine") is None


class TestTerminCreatePattern:
    @pytest.mark.parametrize(
        "text",
        [
            "termin: Zahnarzt morgen 14:00",
            "termin: Meeting 2026-03-30 10:00",
            "termin: Call 30.03 15:30",
            "termin: Test 30.03.2026 09:00",
            "erstelle termin Meeting morgen 14:00",
            "termin Zahnarzt übermorgen 10:00",
            "termin: Lunch morgen um 12:30 Uhr",
        ],
    )
    def test_valid(self, text):
        assert TERMIN_CREATE_PATTERN.match(text) is not None

    def test_no_time_is_all_day(self):
        """Ohne Uhrzeit = Ganztags-Event (kein Fehler mehr)."""
        m = TERMIN_CREATE_PATTERN.match("termin: Urlaub morgen")
        assert m is not None
        assert m.group("time") is None  # Keine Uhrzeit

    def test_all_day_with_date(self):
        m = TERMIN_CREATE_PATTERN.match("termin: Urlaub 15.07")
        assert m is not None
        assert m.group("title").strip() == "Urlaub"
        assert m.group("time") is None

    def test_recurrence_yearly(self):
        m = TERMIN_CREATE_PATTERN.match("termin: Geburtstag Lisa 28.09 jährlich")
        assert m is not None
        assert m.group("time") is None  # Keine Uhrzeit
        assert m.group("recurrence").lower() == "jährlich"

    def test_recurrence_daily_with_time(self):
        m = TERMIN_CREATE_PATTERN.match(
            "termin: Standup morgen 09:00 täglich wiederholen"
        )
        assert m is not None
        assert m.group("time") == "09:00"
        assert m.group("recurrence").lower() == "täglich"

    def test_recurrence_weekly(self):
        m = TERMIN_CREATE_PATTERN.match("termin: Jour fixe 01.04 10:00 wöchentlich")
        assert m is not None
        assert m.group("recurrence").lower() == "wöchentlich"

    def test_recurrence_english(self):
        m = TERMIN_CREATE_PATTERN.match("termin: Backup 01.04 yearly")
        assert m is not None
        assert m.group("recurrence").lower() == "yearly"


class TestTerminDeletePattern:
    @pytest.mark.parametrize(
        "text",
        [
            "termin löschen abc123",
            "lösche termin abc123",
            "lösche den termin abc123",
            "lösche alle termine",
            "entferne termin test",
        ],
    )
    def test_valid(self, text):
        assert TERMIN_DELETE_PATTERN.match(text) is not None


class TestTerminSearchPattern:
    @pytest.mark.parametrize(
        "text",
        [
            "termin suche Zahnarzt",
            "suche den termin Meeting",
            "termine suche Arzt",
        ],
    )
    def test_valid(self, text):
        assert TERMIN_SEARCH_PATTERN.search(text) is not None


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------


class TestCalendarInterface:
    def test_simple_commands(self, handler):
        cmds = handler.simple_commands
        assert "termine" in cmds
        assert "kalender" in cmds

    def test_patterns(self, handler):
        names = [p[1] for p in handler.patterns]
        assert "termin_create" in names
        assert "termin_delete" in names
        assert "termin_search" in names
        assert "termine" in names

    def test_keywords(self, handler):
        kw = handler.keywords
        assert "termine" in kw


# ---------------------------------------------------------------------------
# Termine (Query)
# ---------------------------------------------------------------------------


class TestTermineQuery:
    def test_termine_today(self, handler, calendar):
        result = handler.execute("termine", "termine")
        assert result.success is True
        assert "Termine heute" in result.text
        # #1684 E5: Kalendertag Europe/Berlin statt rollierend 24h
        calendar.get_events_range.assert_called_once()
        calendar.get_today.assert_not_called()

    def test_termine_morgen_via_pattern(self, handler, calendar):
        result = handler.execute("termine", "termine morgen")
        assert result.success is True
        calendar.get_events_range.assert_called_once()
        calendar.get_tomorrow.assert_not_called()

    def test_termine_woche(self, handler, calendar):
        result = handler.execute("termine", "termine woche")
        assert result.success is True
        calendar.get_events.assert_called_once_with(days=7)

    def test_termine_n_days(self, handler, calendar):
        result = handler.execute("termine", "termine 3")
        assert result.success is True
        calendar.get_events.assert_called_once_with(days=3)

    def test_termine_keyword_woche(self, handler, calendar):
        # #1684 E5: "nächste woche" = Kalenderwoche wie die Terminsuche
        result = handler.execute("termine_woche", "nächste woche")
        assert result.success is True
        calendar.get_events_range.assert_called_once()
        assert (result.text or "").startswith("Termine nächste Woche (")

    def test_termine_keyword_wochenplan_stays_rolling(self, handler, calendar):
        handler.execute("termine_woche", "wochenplan")
        calendar.get_events.assert_called_once_with(days=7)

    def test_termine_keyword_morgen(self, handler, calendar):
        result = handler.execute("termine_morgen", "morgen termine")
        assert result.success is True
        calendar.get_events_range.assert_called_once()

    def test_no_calendar(self, handler_no_calendar):
        result = handler_no_calendar.execute("termine", "termine")
        assert result.success is False
        assert "nicht konfiguriert" in result.text

    def test_calendar_exception(self, handler, calendar):
        calendar.get_events_range.side_effect = RuntimeError("API error")
        result = handler.execute("termine", "termine")
        assert result.success is False

    def test_stores_last_events(self, handler, calendar):
        events = [_make_event()]
        calendar.get_events_range.return_value = events
        handler.execute("termine", "termine")
        assert handler._last_events == events


# ---------------------------------------------------------------------------
# Termin Create
# ---------------------------------------------------------------------------


class TestTerminCreate:
    def test_create_morgen(self, handler, calendar):
        evt = _make_event("Zahnarzt", "new123")
        calendar.create_event.return_value = evt
        result = handler.execute("termin_create", "termin: Zahnarzt morgen 14:00")
        assert result.success is True
        assert "erstellt" in result.text.lower()
        calendar.create_event.assert_called_once()

    def test_create_no_calendar(self, handler_no_calendar):
        result = handler_no_calendar.execute(
            "termin_create", "termin: Test morgen 14:00"
        )
        assert result.success is False

    def test_create_invalid_format(self, handler):
        result = handler.execute("termin_create", "termin: Test")
        assert result.success is False

    def test_create_invalid_date(self, handler):
        # "gestern" wird vom Create-Pattern nicht erkannt → Format-Fehler
        result = handler.execute("termin_create", "termin: Test gestern 14:00")
        assert result.success is False

    def test_create_api_error(self, handler, calendar):
        calendar.create_event.side_effect = RuntimeError("API fail")
        result = handler.execute("termin_create", "termin: Test morgen 14:00")
        assert result.success is False


# ---------------------------------------------------------------------------
# Termin Search
# ---------------------------------------------------------------------------


class TestTerminSearch:
    def test_search_success(self, handler, calendar):
        result = handler.execute("termin_search", "termin suche Zahnarzt")
        assert result.success is True
        assert "Zahnarzt" in result.text
        calendar.search_events.assert_called_once()

    def test_search_no_results(self, handler, calendar):
        calendar.search_events.return_value = []
        result = handler.execute("termin_search", "termin suche XYZ")
        assert result.success is True
        assert "Keine" in result.text

    def test_search_no_calendar(self, handler_no_calendar):
        result = handler_no_calendar.execute("termin_search", "termin suche test")
        assert result.success is False

    def test_search_invalid_format(self, handler):
        result = handler.execute("termin_search", "suche")
        assert result.success is False


# ---------------------------------------------------------------------------
# Termin Delete
# ---------------------------------------------------------------------------


class TestTerminDelete:
    def test_delete_by_index(self, handler, calendar):
        events = [_make_event("A", "id1"), _make_event("B", "id2")]
        handler._last_events = events
        result = handler.execute("termin_delete", "lösche den 1. termin")
        assert result.success is True
        calendar.delete_event.assert_called_once_with("id1")

    def test_delete_alle_asks_confirmation(self, handler, calendar):
        events = [_make_event("A", "id1"), _make_event("B", "id2")]
        handler._last_events = events
        result = handler.execute("termin_delete", "lösche alle termine")
        assert result.success is True
        assert result.pending_confirmation is True
        assert result.pending_data["action_type"] == "bulk_delete_events"
        assert result.pending_data["event_ids"] == ["id1", "id2"]
        calendar.delete_event.assert_not_called()

    def test_delete_alle_confirmed(self, handler, calendar):
        """execute_delete_all_events löscht nach Bestätigung."""
        result = handler.execute_delete_all_events(["id1", "id2"])
        assert result.success is True
        assert calendar.delete_event.call_count == 2

    def test_delete_no_events(self, handler):
        handler._last_events = []
        result = handler.execute("termin_delete", "lösche alle termine")
        assert result.success is False

    def test_delete_by_title(self, handler, calendar):
        events = [_make_event("Zahnarzt", "id1")]
        handler._last_events = events
        result = handler.execute("termin_delete", "lösche termin Zahnarzt")
        assert result.success is True
        calendar.delete_event.assert_called_once_with("id1")

    def test_delete_invalid_index(self, handler):
        handler._last_events = [_make_event()]
        result = handler.execute("termin_delete", "lösche den 5. termin")
        assert result.success is False
        assert "ungültig" in result.text.lower()

    def test_delete_no_calendar(self, handler_no_calendar):
        result = handler_no_calendar.execute("termin_delete", "lösche termin x")
        assert result.success is False

    def test_delete_api_error(self, handler, calendar):
        events = [_make_event("A", "id1")]
        handler._last_events = events
        calendar.delete_event.side_effect = RuntimeError("fail")
        result = handler.execute("termin_delete", "lösche den 1. termin")
        assert result.success is False


# ---------------------------------------------------------------------------
# _parse_index
# ---------------------------------------------------------------------------


class TestParseIndex:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("1", 1),
            ("2.", 2),
            ("den 1.", 1),
            ("ersten", 1),
            ("zweiten", 2),
            ("dritten", 3),
            ("die erste", 1),
        ],
    )
    def test_valid(self, text, expected):
        assert CalendarCommandHandler._parse_index(text) == expected

    def test_invalid(self):
        assert CalendarCommandHandler._parse_index("abc") is None


# ---------------------------------------------------------------------------
# Unknown Command
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# _parse_recurrence
# ---------------------------------------------------------------------------


class TestParseRecurrence:
    @pytest.mark.parametrize(
        "text,expected_freq",
        [
            ("jährlich", "YEARLY"),
            ("yearly", "YEARLY"),
            ("monatlich", "MONTHLY"),
            ("monthly", "MONTHLY"),
            ("wöchentlich", "WEEKLY"),
            ("weekly", "WEEKLY"),
            ("täglich", "DAILY"),
            ("daily", "DAILY"),
        ],
    )
    def test_valid(self, text, expected_freq):
        result = _parse_recurrence(text)
        assert result == [f"RRULE:FREQ={expected_freq}"]

    def test_none_input(self):
        assert _parse_recurrence(None) is None

    def test_empty_string(self):
        assert _parse_recurrence("") is None

    def test_unknown(self):
        assert _parse_recurrence("stündlich") is None


# ---------------------------------------------------------------------------
# Termin Create – All-Day + Recurrence
# ---------------------------------------------------------------------------


class TestTerminCreateAllDay:
    def test_create_all_day(self, handler, calendar):
        evt = _make_event("Urlaub", "new_ad")
        calendar.create_event.return_value = evt
        # #1689 E8: ganztaegig ohne eindeutige Form ist ein Vorschlag, daher
        # hier die eindeutige Form (Anlege-Logik selbst unveraendert).
        result = handler.execute("termin_create", "termin eintragen: Urlaub 2027-07-15")
        assert result.success is True
        assert result.action_deferred is False
        calendar.create_event.assert_called_once()
        call_kwargs = calendar.create_event.call_args.kwargs
        assert call_kwargs["all_day"] is True
        assert call_kwargs["recurrence"] is None

    def test_create_with_recurrence_yearly(self, handler, calendar):
        evt = _make_event("Geburtstag Lisa", "new_rec")
        calendar.create_event.return_value = evt
        result = handler.execute(
            "termin_create",
            "termin eintragen: Geburtstag Lisa 2027-09-28 jährlich",  # #1689 E8
        )
        assert result.success is True
        call_kwargs = calendar.create_event.call_args.kwargs
        assert call_kwargs["all_day"] is True
        assert call_kwargs["recurrence"] == ["RRULE:FREQ=YEARLY"]
        assert "wiederholt" in result.text

    def test_create_with_time_and_recurrence(self, handler, calendar):
        evt = _make_event("Standup", "new_daily")
        calendar.create_event.return_value = evt
        result = handler.execute(
            "termin_create",
            "termin: Standup morgen 09:00 täglich wiederholen",
        )
        assert result.success is True
        call_kwargs = calendar.create_event.call_args.kwargs
        assert call_kwargs["all_day"] is False
        assert call_kwargs["recurrence"] == ["RRULE:FREQ=DAILY"]

    def test_create_with_time_no_recurrence(self, handler, calendar):
        """Bestehender Fall: Uhrzeit ohne Wiederholung bleibt wie bisher."""
        evt = _make_event("Zahnarzt", "evt_std")
        calendar.create_event.return_value = evt
        result = handler.execute("termin_create", "termin: Zahnarzt morgen 14:00")
        assert result.success is True
        call_kwargs = calendar.create_event.call_args.kwargs
        assert call_kwargs["all_day"] is False
        assert call_kwargs["recurrence"] is None


# ---------------------------------------------------------------------------
# Unknown Command
# ---------------------------------------------------------------------------


class TestUnknownCommand:
    def test_unknown(self, handler):
        result = handler.execute("unknown", "unknown")
        assert result.success is False


# ---------------------------------------------------------------------------
# #1644 R-E3: Ergebnisstatus statt Fehleralarm
# ---------------------------------------------------------------------------


def test_termin_search_missing_query_is_needs_input(handler):
    result = handler.execute("termin_search", "suche termin")
    assert result.success is False
    assert result.kind == "needs_input"


def test_termin_search_no_hits_is_not_found(handler, calendar):
    calendar.search_events.return_value = []
    result = handler.execute("termin_search", "termin suche XYZ")
    assert result.kind == "not_found"


# ---------------------------------------------------------------------------
# #1644 T: Terminsuche (Plural, Query-Bereinigung, Hinweis) und Terminliste
# ---------------------------------------------------------------------------

from elder_berry.comms.commands.calendar_commands import (  # noqa: E402
    TERMINE_LIST_NL_PATTERN,
    clean_termin_query,
)


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("suche termine mit mutter", "mutter"),
        ("suche termin mit mutter", "mutter"),
        ("suche termin mutter", "mutter"),
        ("such mal den termin mit mutter", "mutter"),
        ("suche meine termine bei dem Zahnarzt", "dem Zahnarzt"),
        ("finde termin mit Lisa", "Lisa"),
        ("suche termin für die Steuer", "Steuer"),
        # "suche termin am Freitag" ist seit #1676 ein Zeitraum, siehe unten
    ],
)
def test_termin_search_query_cleanup(handler, calendar, text, query):
    assert TERMIN_SEARCH_PATTERN.search(text) is not None
    handler.execute("termin_search", text)
    calendar.search_events.assert_called_once_with(query, days=90)


def test_clean_termin_query_only_leading_words():
    assert clean_termin_query("mit mutter mit hund") == "mutter mit hund"
    assert clean_termin_query("mit") == ""


def test_termin_search_only_fillers_is_needs_input(handler, calendar):
    result = handler.execute("termin_search", "suche termin mit")
    calendar.search_events.assert_not_called()
    assert result.success is False
    assert result.kind == "needs_input"


def test_termin_search_not_found_hint(handler, calendar):
    calendar.search_events.return_value = []
    result = handler.execute("termin_search", "suche termin buergeramt")
    assert result.kind == "not_found"
    assert result.text == (
        "Keine Termine gefunden für 'buergeramt'. "
        "Im Internet suchen? Sag 'google buergeramt'."
    )


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("zeig mir termine der nächsten tage", 7),
        ("zeig mir termine in den nächsten tage", 7),
        ("zeig mir termine in den nächsten 3 tagen", 3),
        # "termine der nächsten woche" ist seit #1689 E7 die Kalenderwoche,
        # siehe test_e7_week_phrasings_are_calendar_week
        ("zeige meine termine für die nächsten 5 tage", 5),
    ],
)
def test_termine_nl_list_days(handler, calendar, text, days):
    assert TERMINE_LIST_NL_PATTERN.match(text)
    result = handler.execute("termine", text)
    calendar.get_events.assert_called_once_with(days=days)
    assert (result.text or "").startswith(f"Termine (nächste {days} Tage):")


@pytest.mark.parametrize(
    ("text", "days"),
    [
        # PR #426 Codex P2: Suffix-Fuellwoerter duerfen den Zeitraum nicht
        # kippen (execute() strippt nur Prefix-Fuellwoerter).
        ("termine der nächsten 3 tage bitte", 3),
        ("zeig mir termine der nächsten tage mal", 7),
        ("termine der nächsten tage bitte?", 7),
        ("termine woche bitte", 7),
    ],
)
def test_termine_list_ignores_trailing_fillers(handler, calendar, text, days):
    handler.execute("termine", text)
    calendar.get_events.assert_called_once_with(days=days)


def test_termine_list_trailing_filler_end_to_end():
    """Ueber RemoteCommandHandler: Routing + execute mit 'bitte' am Ende."""
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    cal = MagicMock()
    cal.get_events.return_value = []
    cal.format_events.return_value = "Keine Termine."
    rc = RemoteCommandHandler(ctx=HandlerContext(calendar=cal))
    text = "zeig mir termine der nächsten 3 tage bitte"
    assert rc.parse_command(text) == "termine"
    rc.execute("termine", text)
    cal.get_events.assert_called_once_with(days=3)


@pytest.mark.parametrize("text", ["zeig meine termine", "zeig mir die termine"])
def test_termine_nl_list_without_range_is_today(handler, calendar, text):
    result = handler.execute("termine", text)
    calendar.get_events_range.assert_called_once()
    assert (result.text or "").startswith("Termine heute:")


# ---------------------------------------------------------------------------
# #1676 F3: Datumsangaben in der Terminsuche als Zeitraum (E3/E4)
# ---------------------------------------------------------------------------

from elder_berry.tools.date_resolution import BERLIN  # noqa: E402

_WED = datetime(2026, 12, 2, 10, 0, tzinfo=BERLIN)  # Mittwoch
_FRI = datetime(2026, 12, 4, 10, 0, tzinfo=BERLIN)  # Freitag


def _berlin_day(y: int, m: int, d: int, days: int = 1) -> dict:
    start = datetime(y, m, d, tzinfo=BERLIN)
    end_d = date(y, m, d) + timedelta(days=days)
    return {
        "start": start,
        "end": datetime(end_d.year, end_d.month, end_d.day, tzinfo=BERLIN),
    }


def _dated_handler(calendar, now, **kwargs):
    calendar.get_events_range.return_value = [_make_event()]
    return CalendarCommandHandler(calendar=calendar, clock=lambda: now, **kwargs)


@pytest.mark.parametrize(
    ("text", "now", "bounds", "header"),
    [
        # D2: "am Freitag" an einem Mittwoch und an einem Freitag (= heute)
        (
            "suche termin am Freitag",
            _WED,
            _berlin_day(2026, 12, 4),
            "Termine am Fr 04.12.:",
        ),
        (
            "suche termin am Freitag",
            _FRI,
            _berlin_day(2026, 12, 4),
            "Termine am Fr 04.12.:",
        ),
        (
            "suche termine morgen",
            _FRI,
            _berlin_day(2026, 12, 5),
            "Termine morgen (Sa 05.12.):",
        ),
        (
            "suche termine für morgen",
            _FRI,
            _berlin_day(2026, 12, 5),
            "Termine morgen (Sa 05.12.):",
        ),
        (
            "suche termin übermorgen",
            _FRI,
            _berlin_day(2026, 12, 6),
            "Termine am So 06.12.:",
        ),
        (
            "suche termin uebermorgen",
            _FRI,
            _berlin_day(2026, 12, 6),
            "Termine am So 06.12.:",
        ),
        (
            "suche termin am 24.12.",
            _FRI,
            _berlin_day(2026, 12, 24),
            "Termine am Do 24.12.:",
        ),
        (
            "suche termine nächste woche",
            _WED,
            _berlin_day(2026, 12, 7, days=7),
            "Termine nächste Woche (07.12.-13.12.):",
        ),
        (
            "suche termine am wochenende",
            _WED,
            _berlin_day(2026, 12, 5, days=2),
            "Termine am Wochenende (Sa 05.12.-So 06.12.):",
        ),
        # #1677 D7: Jahreswechsel -- TT.MM. ohne Jahr = naechstes Vorkommen
        (
            "suche termin am 02.01.",
            datetime(2026, 12, 30, 10, 0, tzinfo=BERLIN),
            _berlin_day(2027, 1, 2),
            "Termine am Sa 02.01.2027:",
        ),
        # #1677 D7: mit Jahr wie angegeben, auch in der Vergangenheit
        (
            "suche termin am 01.12.2026",
            _FRI,
            _berlin_day(2026, 12, 1),
            "Termine am Di 01.12.:",
        ),
    ],
)
def test_termin_search_date_only_lists_range(calendar, text, now, bounds, header):
    """D4: nur Datum -> Liste fuer den Zeitraum (D3-Grenzen), keine Textsuche."""
    handler = _dated_handler(calendar, now)
    result = handler.execute("termin_search", text)
    calendar.get_events_range.assert_called_once_with(**bounds)
    calendar.search_events.assert_not_called()
    assert result.success is True
    assert result.kind != "not_found"
    assert (result.text or "") == f"{header}\n- Zahnarzt 14:00"


def test_termin_search_text_and_date(calendar):
    """D5: Textfilter innerhalb des Zeitraums, Kopf nennt Begriff und Zeitraum."""
    handler = _dated_handler(calendar, _WED)
    result = handler.execute("termin_search", "suche termin mit Lisa am Freitag")
    calendar.search_events.assert_called_once_with("Lisa", **_berlin_day(2026, 12, 4))
    calendar.get_events_range.assert_not_called()
    assert (result.text or "") == "Termine mit 'Lisa' am Fr 04.12.:\n- Zahnarzt 14:00"


def test_termin_search_without_date_unchanged(calendar):
    """D6: ohne Datum wie bisher (jetzt bis +90 Tage)."""
    handler = _dated_handler(calendar, _WED)
    handler.execute("termin_search", "suche termin mutter")
    calendar.search_events.assert_called_once_with("mutter", days=90)
    calendar.get_events_range.assert_not_called()


def test_termin_search_date_only_no_hits(calendar):
    """D8 ohne Text: kein google-Hinweis."""
    handler = _dated_handler(calendar, _FRI)
    calendar.get_events_range.return_value = []
    result = handler.execute("termin_search", "suche termine morgen")
    assert result.kind == "not_found"
    assert result.success is True
    assert result.text == "Keine Termine morgen (Sa 05.12.) gefunden."


def test_termin_search_text_and_date_no_hits(calendar):
    """D8 mit Text: zusaetzlich der google-Hinweis."""
    handler = _dated_handler(calendar, _WED)
    calendar.search_events.return_value = []
    result = handler.execute("termin_search", "suche termin mit Lisa am Freitag")
    assert result.kind == "not_found"
    assert result.text == (
        "Keine Termine mit 'Lisa' am Fr 04.12. gefunden. "
        "Im Internet suchen? Sag 'google Lisa'."
    )


@pytest.mark.parametrize(
    ("text", "bounds"),
    [
        ("suche termine morgen?", _berlin_day(2026, 12, 5)),
        ("suche termine morgen ?!", _berlin_day(2026, 12, 5)),
        ("suche termine morgen.", _berlin_day(2026, 12, 5)),
        ("suche termin am 24.12.?", _berlin_day(2026, 12, 24)),
    ],
)
def test_termin_search_date_trailing_punctuation(calendar, text, bounds):
    """PR #429 Codex P2: Satzzeichen am Ende sind kein Suchtext."""
    handler = _dated_handler(calendar, _FRI)
    handler.execute("termin_search", text)
    calendar.get_events_range.assert_called_once_with(**bounds)
    calendar.search_events.assert_not_called()


def test_termin_search_text_date_trailing_question_mark(calendar):
    handler = _dated_handler(calendar, _FRI)
    handler.execute("termin_search", "termine mit Lisa morgen?")
    calendar.search_events.assert_called_once_with("Lisa", **_berlin_day(2026, 12, 5))


def test_termin_search_text_trailing_question_mark(calendar):
    handler = _dated_handler(calendar, _FRI)
    handler.execute("termin_search", "suche termin mutter?")
    calendar.search_events.assert_called_once_with("mutter", days=90)


def test_termin_search_date_error_is_reported(calendar):
    handler = _dated_handler(calendar, _FRI)
    calendar.get_events_range.side_effect = RuntimeError("caldav weg")
    result = handler.execute("termin_search", "suche termine morgen")
    assert result.success is False


class TestTerminSearchDateBirthdays:
    """D4: Geburtstagsblock bei nur-Datum, Quelle wie die Terminliste."""

    @staticmethod
    def _store(birthday: str):
        from elder_berry.tools.contact_store import ContactStore

        store = MagicMock(spec=ContactStore)
        contact = MagicMock()
        contact.name = "Mutter"
        contact.birthday = birthday
        contact.categories = ""
        store.get_upcoming_birthdays.return_value = [contact]
        return store

    def test_birthday_in_range_date_only(self, calendar):
        store = self._store("1956-12-05")
        handler = _dated_handler(
            calendar, _FRI, contact_store=store, default_user_id="@u:m"
        )
        result = handler.execute("termin_search", "suche termine morgen")
        store.get_upcoming_birthdays.assert_called_once_with(
            "@u:m", days=1, today=date(2026, 12, 5)
        )
        assert (result.text or "").endswith(
            "\n\nGeburtstage:\n  Mutter (wird 70) – morgen"
        )

    def test_only_birthday_no_events_is_list(self, calendar):
        store = self._store("1956-12-05")
        handler = _dated_handler(
            calendar, _FRI, contact_store=store, default_user_id="@u:m"
        )
        calendar.get_events_range.return_value = []
        calendar.format_events.return_value = "Keine Termine."
        result = handler.execute("termin_search", "suche termine morgen")
        assert result.kind != "not_found"
        assert (result.text or "") == (
            "Termine morgen (Sa 05.12.):\nKeine Termine.\n\n"
            "Geburtstage:\n  Mutter (wird 70) – morgen"
        )

    def test_week_birthday_window_starts_today(self, calendar):
        """'diese Woche' am Mittwoch: Geburtstage ab heute, nicht ab Montag."""
        store = self._store("1956-12-05")
        handler = _dated_handler(
            calendar, _WED, contact_store=store, default_user_id="@u:m"
        )
        handler.execute("termin_search", "suche termine diese woche")
        store.get_upcoming_birthdays.assert_called_once_with(
            "@u:m", days=5, today=date(2026, 12, 2)
        )

    def test_past_day_no_birthday_lookup(self, calendar):
        store = self._store("1956-12-01")
        handler = _dated_handler(
            calendar, _FRI, contact_store=store, default_user_id="@u:m"
        )
        handler.execute("termin_search", "suche termin am 01.12.2026")
        store.get_upcoming_birthdays.assert_not_called()

    def test_birthday_age_for_selected_occurrence(self, calendar):
        """PR #429 Codex P2: Geburtstag im uebernaechsten Jahr -> Alter und
        Abstand fuer dieses Vorkommen, nicht fuer das naechste ab heute."""
        store = self._store("2000-12-24")
        handler = _dated_handler(
            calendar, _FRI, contact_store=store, default_user_id="@u:m"
        )
        result = handler.execute("termin_search", "suche termine am 24.12.2027")
        assert (result.text or "").endswith(
            "\n\nGeburtstage:\n  Mutter (wird 27) – in 385 Tagen"
        )

    def test_text_search_has_no_birthday_block(self, calendar):
        store = self._store("1956-12-04")
        handler = _dated_handler(
            calendar, _WED, contact_store=store, default_user_id="@u:m"
        )
        result = handler.execute("termin_search", "suche termin mit Lisa am Freitag")
        store.get_upcoming_birthdays.assert_not_called()
        assert "Geburtstage" not in (result.text or "")


# ---------------------------------------------------------------------------
# #1684 E5: Terminliste mit denselben Tagesgrenzen wie die Suche (Europe/Berlin)
# ---------------------------------------------------------------------------


class _RangeCalendar:
    """Fake-Kalender, der get_events_range wirklich nach Zeitraum filtert."""

    def __init__(self, starts):
        self.events = []
        for s in starts:
            evt = _make_event(s.strftime("%d.%m. %H:%M"))
            evt.start = s
            self.events.append(evt)
        self.calls = []

    def get_events_range(self, start, end, max_results=20):
        self.calls.append((start, end))
        return [e for e in self.events if start <= e.start < end]

    def search_events(self, query, days=30, max_results=10, start=None, end=None):
        self.calls.append((start, end))
        return self.get_events_range(start, end)

    def format_events(self, events):
        return "\n".join(e.summary for e in events) or "Keine Termine."


@pytest.mark.parametrize(
    ("now", "night_event"),
    [
        # Winterzeit (UTC+1): 00:30 Berlin = 23:30 UTC des Vortags
        (
            datetime(2026, 12, 4, 10, 0, tzinfo=BERLIN),
            datetime(2026, 12, 5, 0, 30, tzinfo=BERLIN),
        ),
        # Sommerzeit (UTC+2): 00:30 Berlin = 22:30 UTC des Vortags
        (
            datetime(2026, 7, 3, 10, 0, tzinfo=BERLIN),
            datetime(2026, 7, 4, 0, 30, tzinfo=BERLIN),
        ),
    ],
    ids=["winterzeit", "sommerzeit"],
)
def test_termine_night_event_is_tomorrow_not_today(now, night_event):
    """E5: Termin 00:30 Berlin am Folgetag steht unter "morgen", nicht "heute"."""
    cal = _RangeCalendar([night_event])
    handler = CalendarCommandHandler(calendar=cal, clock=lambda: now)
    today_text = handler.execute("termine", "termine").text or ""
    tomorrow_text = handler.execute("termine", "termine morgen").text or ""
    label = night_event.strftime("%d.%m. %H:%M")
    assert label not in today_text
    assert today_text == "Termine heute:\nKeine Termine."
    assert tomorrow_text == f"Termine morgen:\n{label}"


def test_termine_morgen_same_window_as_search():
    """DL5: "termine morgen" und "suche termine morgen" -> identische Grenzen."""
    cal = _RangeCalendar([])
    handler = CalendarCommandHandler(calendar=cal, clock=lambda: _FRI)
    handler.execute("termine", "termine morgen")
    handler.execute("termin_search", "suche termine morgen")
    assert (
        cal.calls[0]
        == cal.calls[1]
        == (
            datetime(2026, 12, 5, tzinfo=BERLIN),
            datetime(2026, 12, 6, tzinfo=BERLIN),
        )
    )


@pytest.mark.parametrize(
    ("text", "first_day", "days", "header"),
    [
        ("termine", date(2026, 12, 2), 1, "Termine heute:"),
        ("termine heute", date(2026, 12, 2), 1, "Termine heute:"),
        ("termine morgen", date(2026, 12, 3), 1, "Termine morgen:"),
        ("termine übermorgen", date(2026, 12, 4), 1, "Termine am Fr 04.12.:"),
        ("termine freitag", date(2026, 12, 4), 1, "Termine am Fr 04.12.:"),
        ("termine am mittwoch", date(2026, 12, 2), 1, "Termine am Mi 02.12.:"),
        ("termine nächsten mittwoch", date(2026, 12, 9), 1, "Termine am Mi 09.12.:"),
        (
            "termine diese woche",
            date(2026, 11, 30),
            7,
            "Termine diese Woche (30.11.-06.12.):",
        ),
        (
            "termine nächste woche",
            date(2026, 12, 7),
            7,
            "Termine nächste Woche (07.12.-13.12.):",
        ),
        (
            "termine naechste woche",
            date(2026, 12, 7),
            7,
            "Termine nächste Woche (07.12.-13.12.):",
        ),
    ],
)
def test_termine_calendar_windows(calendar, text, first_day, days, header):
    handler = _dated_handler(calendar, _WED)
    result = handler.execute("termine", text)
    calendar.get_events_range.assert_called_once_with(
        **_berlin_day(first_day.year, first_day.month, first_day.day, days=days)
    )
    calendar.get_events.assert_not_called()
    assert (result.text or "").startswith(header + "\n")


@pytest.mark.parametrize(
    ("text", "days"),
    [("termine woche", 7), ("termine 3", 3), ("zeig mir termine der nächsten tage", 7)],
)
def test_termine_rolling_windows_stay_rolling(calendar, text, days):
    """E5: rollierende Fenster bleiben jetzt + N Tage."""
    handler = _dated_handler(calendar, _WED)
    handler.execute("termine", text)
    calendar.get_events.assert_called_once_with(days=days)
    calendar.get_events_range.assert_not_called()


def test_termine_monat_uses_berlin_date():
    """31.12. 23:30 UTC ist in Berlin schon der 01.01. -> 31 Tage Januar."""
    cal = MagicMock()
    cal.get_events.return_value = []
    cal.format_events.return_value = "Keine Termine."
    now = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)
    handler = CalendarCommandHandler(calendar=cal, clock=lambda: now)
    result = handler.execute("termine", "termine monat")
    cal.get_events.assert_called_once_with(days=31)
    assert (result.text or "").startswith("Termine (restlicher Monat, 31 Tage):")


def test_termine_week_birthdays_from_today():
    from elder_berry.tools.contact_store import ContactStore

    store = MagicMock(spec=ContactStore)
    store.get_upcoming_birthdays.return_value = []
    cal = MagicMock()
    cal.get_events_range.return_value = []
    cal.format_events.return_value = "Keine Termine."
    handler = CalendarCommandHandler(
        calendar=cal, contact_store=store, default_user_id="@u:m", clock=lambda: _WED
    )
    handler.execute("termine", "termine diese woche")
    store.get_upcoming_birthdays.assert_called_once_with(
        "@u:m", days=5, today=date(2026, 12, 2)
    )


# ---------------------------------------------------------------------------
# #1684 E6: "termine mit X [Datum]" ohne Suchverb als Terminsuche
# ---------------------------------------------------------------------------


def test_termine_mit_x_and_date_searches_in_range(calendar):
    handler = _dated_handler(calendar, _FRI)
    result = handler.execute("termin_search", "termine mit Lisa morgen")
    calendar.search_events.assert_called_once_with("Lisa", **_berlin_day(2026, 12, 5))
    assert (result.text or "").startswith("Termine mit 'Lisa' morgen (Sa 05.12.):")


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("termine mit Lisa", "Lisa"),
        ("termin mit Lisa", "Lisa"),
        ("termine beim Zahnarzt", "Zahnarzt"),
        ("termine über Steuer", "Steuer"),
    ],
)
def test_termine_mit_x_without_date_searches_90_days(calendar, text, query):
    handler = _dated_handler(calendar, _FRI)
    handler.execute("termin_search", text)
    calendar.search_events.assert_called_once_with(query, days=90)


@pytest.mark.parametrize(
    "text",
    [
        "termine morgen",
        "termine heute",
        "termine der nächsten tage",
        "termine nächste woche",
        "zeig meine termine",
    ],
)
def test_e6_counter_examples_do_not_match_search(text):
    assert TERMIN_SEARCH_PATTERN.search(text) is None


# ---------------------------------------------------------------------------
# #1689 E7: "Woche" mit diese/naechste einheitlich als Kalenderwoche Mo-So
# ---------------------------------------------------------------------------

_NEXT_WEEK = _berlin_day(2026, 12, 7, days=7)  # von Mittwoch 02.12. aus


@pytest.mark.parametrize(
    ("command", "text"),
    [
        ("termine", "termine nächste woche"),
        ("termine", "termine der nächsten woche"),
        ("termine", "termine in der nächsten woche"),
        ("termine", "zeig mir termine der nächsten woche"),
        ("termine", "termine der kommenden woche"),
        ("termine", "termine der nächsten woche bitte?"),
        ("termine_woche", "was hab ich nächste woche"),
    ],
)
def test_e7_week_phrasings_are_calendar_week(calendar, command, text):
    """DL8: alle Formulierungen -> dieselbe Kalenderwoche (aendert #1644 T-E6)."""
    handler = _dated_handler(calendar, _WED)
    result = handler.execute(command, text)
    calendar.get_events_range.assert_called_once_with(**_NEXT_WEEK)
    calendar.get_events.assert_not_called()
    assert (result.text or "").startswith("Termine nächste Woche (07.12.-13.12.):")


def test_e7_diese_woche_calendar_week(calendar):
    handler = _dated_handler(calendar, _WED)
    handler.execute("termine", "termine diese woche")
    calendar.get_events_range.assert_called_once_with(
        **_berlin_day(2026, 11, 30, days=7)
    )


@pytest.mark.parametrize(
    ("command", "text", "days"),
    [
        ("termine", "termine woche", 7),
        ("termine_woche", "wochenplan", 7),
        ("termine", "termine der nächsten tage", 7),
        ("termine", "zeig mir termine in den nächsten 3 tagen", 3),
    ],
)
def test_e7_rolling_windows_remain(calendar, command, text, days):
    handler = _dated_handler(calendar, _WED)
    handler.execute(command, text)
    calendar.get_events.assert_called_once_with(days=days)
    calendar.get_events_range.assert_not_called()


# ---------------------------------------------------------------------------
# #1689 E8: Mehrdeutiges termin_create als Vorschlag statt sofort
# ---------------------------------------------------------------------------

from elder_berry.comms.commands.calendar_commands import (  # noqa: E402
    TERMIN_CREATE_PATTERN as _CREATE,
)


@pytest.mark.parametrize(
    ("text", "question", "proposed"),
    [
        # (a) ganztaegig
        (
            "termin: Urlaub 15.07.2027",
            "Soll ich 'Urlaub' am Do 15.07.2027 ganztägig eintragen?",
            "termin eintragen: Urlaub 2027-07-15",
        ),
        # (b) Praeposition, auch mit Uhrzeit
        (
            "termin mit Lisa 05.12.2026 14:00",
            "Soll ich 'mit Lisa' am Sa 05.12. um 14:00 eintragen?",
            "termin eintragen: mit Lisa 2026-12-05 14:00",
        ),
        (
            "termin zum Zahnarzt 05.12.2026",
            "Soll ich 'zum Zahnarzt' am Sa 05.12. ganztägig eintragen?",
            "termin eintragen: zum Zahnarzt 2026-12-05",
        ),
        # mit Wiederholung
        (
            "termin: Geburtstag Lisa 28.09.2027 jährlich",
            "Soll ich 'Geburtstag Lisa' am Di 28.09.2027 ganztägig (jährlich) eintragen?",
            "termin eintragen: Geburtstag Lisa 2027-09-28 jährlich",
        ),
    ],
)
def test_e8_ambiguous_create_is_proposal(calendar, text, question, proposed):
    handler = _dated_handler(calendar, _FRI)
    result = handler.execute("termin_create", text)
    calendar.create_event.assert_not_called()
    assert result.success is True
    assert result.action_deferred is True
    assert result.text == question
    assert result.proposed_command == proposed
    # eindeutige Form parst wieder als Anlegen
    assert _CREATE.match(proposed)


def test_e8_unambiguous_create_is_immediate(calendar):
    calendar.create_event.return_value = _make_event("Zahnarzt", "z1")
    handler = _dated_handler(calendar, _FRI)
    result = handler.execute("termin_create", "termin: Zahnarzt 05.12.2026 14:00")
    calendar.create_event.assert_called_once()
    assert result.action_deferred is False
    assert result.proposed_command is None


def test_e8_explicit_form_creates_without_new_proposal(calendar):
    """Die eindeutige Form loest nie erneut einen Vorschlag aus (keine Schleife)."""
    calendar.create_event.return_value = _make_event("mit Lisa", "l1")
    handler = _dated_handler(calendar, _FRI)
    result = handler.execute("termin_create", "termin eintragen: mit Lisa 2026-12-05")
    assert result.action_deferred is False
    assert result.proposed_command is None
    kwargs = calendar.create_event.call_args.kwargs
    assert kwargs["summary"] == "mit Lisa"
    assert kwargs["all_day"] is True
    assert kwargs["start"] == datetime(2026, 12, 5)


def test_e8_complete_deferred_creates_once():
    """LLM-/Sequenz-Pfade: complete_deferred legt genau einmal an."""
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    cal = MagicMock()
    cal.create_event.return_value = _make_event("mit Lisa", "l1")
    rc = RemoteCommandHandler(ctx=HandlerContext(calendar=cal))
    text = "termin mit Lisa 05.12.2026"
    assert rc.parse_command(text) == "termin_create"
    deferred = rc.execute("termin_create", text)
    assert deferred.action_deferred is True
    cal.create_event.assert_not_called()

    final = rc.complete_deferred("termin_create", deferred)
    cal.create_event.assert_called_once()
    assert final.success is True
    assert final.action_deferred is False


def test_e8_complete_deferred_passes_through_normal_results():
    from elder_berry.comms.commands.base import CommandResult
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    rc = RemoteCommandHandler()
    normal = CommandResult(command="x", success=True, text="t")
    assert rc.complete_deferred("x", normal) is normal


# ---------------------------------------------------------------------------
# #1735 F9/F10: termin_create mit gemeinsamer Tageslogik und Handler-Uhr
# ---------------------------------------------------------------------------

_SUN_16 = datetime(2026, 12, 6, 16, 0, tzinfo=BERLIN)  # Sonntag 16:00
_WED_08 = datetime(2026, 12, 2, 8, 0, tzinfo=BERLIN)  # Mittwoch 08:00
_FRI_08 = datetime(2026, 12, 4, 8, 0, tzinfo=BERLIN)  # Freitag 08:00


def _create_handler(now):
    cal = MagicMock()
    cal.create_event.return_value = _make_event("Zahnarzt", "c1")
    return cal, CalendarCommandHandler(calendar=cal, clock=lambda: now)


@pytest.mark.parametrize(
    ("now", "text", "start"),
    [
        # D2 aus #1676: Wochentag = naechstes Vorkommen einschliesslich heute
        (_WED_08, "termin Zahnarzt am Freitag 10:00", datetime(2026, 12, 4, 10, 0)),
        (_FRI_08, "termin Zahnarzt am Freitag 10:00", datetime(2026, 12, 4, 10, 0)),
        (_FRI_08, "termin Zahnarzt freitag 10:00", datetime(2026, 12, 4, 10, 0)),
        # "nächsten/kommenden" ohne heute
        (_FRI_08, "termin Zahnarzt nächsten Freitag 10:00", datetime(2026, 12, 11, 10)),
        (
            _FRI_08,
            "termin Zahnarzt kommenden Freitag 10:00",
            datetime(2026, 12, 11, 10),
        ),
        (_SUN_16, "termin Zahnarzt heute 18:00", datetime(2026, 12, 6, 18, 0)),
        (_SUN_16, "termin Zahnarzt morgen 14:00", datetime(2026, 12, 7, 14, 0)),
        (_SUN_16, "termin Zahnarzt übermorgen 14:00", datetime(2026, 12, 8, 14, 0)),
        (_SUN_16, "termin Zahnarzt am 24.12 10:00", datetime(2026, 12, 24, 10, 0)),
        (_SUN_16, "termin Zahnarzt 24.12. 10:00", datetime(2026, 12, 24, 10, 0)),
        (_SUN_16, "termin Zahnarzt für morgen 14:00", datetime(2026, 12, 7, 14, 0)),
        # #1677 D7: TT.MM ohne Jahr, Tag vorbei -> naechstes Jahr
        (_SUN_16, "termin Zahnarzt 01.12 10:00", datetime(2027, 12, 1, 10, 0)),
        (_SUN_16, "termin Zahnarzt 2027-01-05 10:00", datetime(2027, 1, 5, 10, 0)),
        (_SUN_16, "termin Zahnarzt 05.01.27 10:00", datetime(2027, 1, 5, 10, 0)),
    ],
)
def test_1735_create_day_resolution(now, text, start):
    cal, handler = _create_handler(now)
    result = handler.execute("termin_create", text)
    assert result.action_deferred is False, result.text
    cal.create_event.assert_called_once()
    kwargs = cal.create_event.call_args.kwargs
    assert kwargs["start"] == start
    assert kwargs["summary"] == "Zahnarzt"  # "am"/"für" nicht im Titel


def test_1735_midnight_uses_berlin_date():
    """00:30 Berlin = 23:30 UTC am Vortag: "morgen" ist der Berliner Folgetag."""
    now_utc = datetime(2026, 12, 5, 23, 30, tzinfo=timezone.utc)
    cal, handler = _create_handler(now_utc)
    handler.execute("termin_create", "termin Zahnarzt morgen 14:00")
    assert cal.create_event.call_args.kwargs["start"] == datetime(2026, 12, 7, 14, 0)


@pytest.mark.parametrize(
    ("text", "proposed"),
    [
        # Ganztaegig = Vorschlag (#1689 E8), Datum schon aufgeloest
        ("termin Urlaub 01.12", "termin eintragen: Urlaub 2027-12-01"),
        ("termin Urlaub 24.12.", "termin eintragen: Urlaub 2026-12-24"),
        ("termin Urlaub am Montag", "termin eintragen: Urlaub 2026-12-07"),
    ],
)
def test_1735_all_day_proposal_has_resolved_date(text, proposed):
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", text)
    assert result.action_deferred is True
    assert result.proposed_command == proposed
    cal.create_event.assert_not_called()


def test_1735_invalid_date_does_not_create():
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", "termin Zahnarzt 31.02. 10:00")
    assert result.success is False
    assert "31.02" in (result.text or "")
    cal.create_event.assert_not_called()


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("termin suche zahnarzt morgen", "termin_search"),
        ("termin such zahnarzt morgen", "termin_search"),
        ("termin finde zahnarzt morgen", "termin_search"),
        ("termin löschen zahnarzt morgen", "termin_delete"),
        ("termin lösche zahnarzt morgen 14:00", "termin_delete"),
        ("termin entferne zahnarzt morgen", "termin_delete"),
        ("termin storniere zahnarzt morgen", "termin_delete"),
        ("termin Zahnarzt morgen 14:00", "termin_create"),
        ("termin Suchtraining morgen 14:00", "termin_create"),
    ],
)
def test_1735_search_and_delete_verbs_win(text, command):
    """D5: Such-/Loeschverb am Titelanfang ist kein Anlegen."""
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    assert RemoteCommandHandler().parse_command(text) == command


@pytest.mark.parametrize(
    "text",
    [
        "termin  löschen zahnarzt heute 18 uhr",
        "termin 	suche zahnarzt morgen 14:00",
        "termin:  lösche zahnarzt morgen",
        "neuer termin   storniere zahnarzt morgen",
        "erstelle termin  finde zahnarzt morgen",
    ],
)
def test_1735_verb_guard_survives_extra_whitespace(text):
    """PR #435 Review: mehrfacher Leerraum darf den Verb-Ausschluss nicht umgehen."""
    assert TERMIN_CREATE_PATTERN.match(text) is None


def test_1735_explicit_form_keeps_verb_title():
    """B3: die eindeutige Form darf auch mit 'Suche' beginnen."""
    m = TERMIN_CREATE_PATTERN.match("termin eintragen: Suche Wohnung 2027-01-05 10:00")
    assert m is not None
    assert m.group("title") == "Suche Wohnung"


@pytest.mark.parametrize(
    ("text", "start"),
    [
        ("termin Zahnarzt morgen 14 uhr", datetime(2026, 12, 7, 14, 0)),
        ("termin Zahnarzt morgen 14 Uhr", datetime(2026, 12, 7, 14, 0)),
        ("termin Zahnarzt morgen um 14", datetime(2026, 12, 7, 14, 0)),
        ("termin Zahnarzt morgen um 14 uhr", datetime(2026, 12, 7, 14, 0)),
        ("termin Zahnarzt morgen um 9:30", datetime(2026, 12, 7, 9, 30)),
        ("termin Zahnarzt morgen 14.30 uhr", datetime(2026, 12, 7, 14, 30)),
        ("termin Zahnarzt morgen um 14.30", datetime(2026, 12, 7, 14, 30)),
        ("termin Zahnarzt morgen 9:05", datetime(2026, 12, 7, 9, 5)),
        ("termin Zahnarzt am 24.12. um 9", datetime(2026, 12, 24, 9, 0)),
        ("termin Zahnarzt morgen 0 uhr", datetime(2026, 12, 7, 0, 0)),
    ],
)
def test_1735_natural_times_create_immediately(text, start):
    """#1735 D2/F9: natuerliche Uhrzeiten, sofort angelegt."""
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", text)
    assert result.action_deferred is False, result.text
    assert cal.create_event.call_args.kwargs["start"] == start
    assert cal.create_event.call_args.kwargs["all_day"] is False
    assert cal.create_event.call_args.kwargs["summary"] == "Zahnarzt"


def test_1735_time_in_proposal_is_normalized():
    _, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", "termin mit Lisa morgen um 9")
    assert result.action_deferred is True
    assert result.text == "Soll ich 'mit Lisa' am Mo 07.12. um 09:00 eintragen?"
    assert result.proposed_command == "termin eintragen: mit Lisa 2026-12-07 09:00"


def test_1735_dotted_time_without_uhr_is_no_time():
    """D2: "14.30" ohne uhr/um ist keine Uhrzeit (Kollision mit TT.MM)."""
    m = TERMIN_CREATE_PATTERN.match("termin Zahnarzt morgen 14.30")
    assert m is None or m.group("title") != "Zahnarzt"


@pytest.mark.parametrize(
    "text",
    [
        "termin Zahnarzt morgen 25 uhr",
        "termin Zahnarzt morgen um 24",
        "termin Zahnarzt morgen 14:60",
        "termin Zahnarzt 31.02. 10:00",
        "termin Zahnarzt 2026-02-30 10:00",
    ],
)
def test_1735_invalid_input_is_needs_input_without_error_log(text, caplog):
    """D3: Rueckfrage mit kind=needs_input, kein ERROR-Log/Alarm."""
    import logging

    cal, handler = _create_handler(_SUN_16)
    with caplog.at_level(logging.WARNING):
        result = handler.execute("termin_create", text)
    assert result.success is False
    assert result.kind == "needs_input"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    cal.create_event.assert_not_called()


def test_1735_format_help_is_needs_input():
    _, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", "termin: Test")
    assert result.success is False
    assert result.kind == "needs_input"
    assert "14 uhr" in (result.text or "")


# #1735 D4: Vergangenheit -> Vorschlag mit Hinweis, eindeutige Form legt an


def test_1735_today_future_time_is_immediate():
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", "termin Zahnarzt heute 18:00")
    assert result.action_deferred is False
    cal.create_event.assert_called_once()


@pytest.mark.parametrize(
    ("text", "question", "proposed"),
    [
        (
            "termin Zahnarzt heute 08:00",
            "Soll ich 'Zahnarzt' am So 06.12. um 08:00 "
            "(liegt in der Vergangenheit) eintragen?",
            "termin eintragen: Zahnarzt 2026-12-06 08:00",
        ),
        (
            "termin Zahnarzt 01.12.2026 10:00",
            "Soll ich 'Zahnarzt' am Di 01.12. um 10:00 "
            "(liegt in der Vergangenheit) eintragen?",
            "termin eintragen: Zahnarzt 2026-12-01 10:00",
        ),
        (
            "termin Urlaub 01.12.2026",
            "Soll ich 'Urlaub' am Di 01.12. ganztägig "
            "(liegt in der Vergangenheit) eintragen?",
            "termin eintragen: Urlaub 2026-12-01",
        ),
        (
            "termin mit Lisa heute um 9",
            "Soll ich 'mit Lisa' am So 06.12. um 09:00 "
            "(liegt in der Vergangenheit) eintragen?",
            "termin eintragen: mit Lisa 2026-12-06 09:00",
        ),
    ],
)
def test_1735_past_is_proposal_with_hint(text, question, proposed):
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", text)
    assert result.action_deferred is True
    assert result.text == question
    assert result.proposed_command == proposed
    cal.create_event.assert_not_called()


def test_1735_all_day_today_is_not_past():
    _, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", "termin Urlaub heute")
    assert result.text == "Soll ich 'Urlaub' am So 06.12. ganztägig eintragen?"


def test_1735_explicit_past_form_creates_without_new_proposal():
    """Bestaetigter Vorschlag ("ja"): legt an, kein erneuter Vorschlag."""
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute(
        "termin_create", "termin eintragen: Zahnarzt 2026-12-06 08:00"
    )
    assert result.action_deferred is False
    assert cal.create_event.call_args.kwargs["start"] == datetime(2026, 12, 6, 8, 0)


def test_1735_past_proposal_then_ja_creates_once():
    """Vorschlag -> proposed_command ausfuehren -> genau eine Anlage."""
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    cal = MagicMock()
    cal.create_event.return_value = _make_event("Zahnarzt", "p1")
    rc = RemoteCommandHandler(ctx=HandlerContext(calendar=cal))
    text = "termin Zahnarzt 01.12.2026 10:00"
    first = rc.execute("termin_create", text)
    assert first.action_deferred is True
    proposed = first.proposed_command
    assert proposed and rc.parse_command(proposed) == "termin_create"
    second = rc.execute("termin_create", proposed)
    assert second.action_deferred is False
    cal.create_event.assert_called_once()


# ---------------------------------------------------------------------------
# #1756 F11: termin_delete per Event-ID trotz gefuelltem _last_events
# ---------------------------------------------------------------------------

_ID_A = "5ab846d8-dc2d-4336-8ba3-ea5ac848f111"
_ID_B = "05326c66-2297-4397-ae7b-5f36cbc3713e"


def _delete_handler(*events):
    cal = MagicMock()
    handler = CalendarCommandHandler(calendar=cal)
    handler._last_events = list(events)
    return cal, handler


def test_1756_delete_by_cached_id():
    """D1a: exakte ID aus _last_events wird geloescht, nicht als Titel gesucht."""
    cal, handler = _delete_handler(_make_event("Testtermin", _ID_A))
    result = handler.execute("termin_delete", f"lösche termin {_ID_A}")
    assert result.success is True, result.text
    cal.delete_event.assert_called_once_with(_ID_A)
    assert result.text == "Termin gelöscht: Testtermin"
    assert handler._last_events == []  # D3


def test_1756_delete_by_cached_id_with_hash_prefix():
    """Die Anzeige "[#<id>]" darf mit "#" uebernommen werden."""
    cal, handler = _delete_handler(_make_event("Testtermin", _ID_A))
    result = handler.execute("termin_delete", f"termin löschen #{_ID_A}")
    assert result.success is True, result.text
    cal.delete_event.assert_called_once_with(_ID_A)


def test_1756_delete_by_uncached_id():
    """D1c: ID nicht im Cache, kein Titel-Treffer -> direkt ans Backend."""
    cal, handler = _delete_handler(_make_event("Testtermin", _ID_A))
    result = handler.execute("termin_delete", f"lösche termin {_ID_B}")
    assert result.success is True, result.text
    cal.delete_event.assert_called_once_with(_ID_B)
    assert [e.event_id for e in handler._last_events] == [_ID_A]


def test_1756_two_ids_in_sequence_like_llm_multiline():
    """Live-Fall #1756: Suche fand A, das LLM loescht A und B nacheinander."""
    cal, handler = _delete_handler(_make_event("Testtermin", _ID_A))
    first = handler.execute("termin_delete", f"lösche termin {_ID_A}")
    second = handler.execute("termin_delete", f"lösche termin {_ID_B}")
    assert first.success is True and second.success is True
    assert [c.args[0] for c in cal.delete_event.call_args_list] == [_ID_A, _ID_B]


def test_1756_title_delete_unchanged():
    cal, handler = _delete_handler(
        _make_event("Zahnarzt", "evt1"), _make_event("Meeting", "evt2")
    )
    result = handler.execute("termin_delete", "lösche termin zahnarzt")
    assert result.success is True
    cal.delete_event.assert_called_once_with("evt1")


def test_1756_title_multiple_matches_is_question():
    cal, handler = _delete_handler(
        _make_event("Testtermin", _ID_A), _make_event("Testtermin", _ID_B)
    )
    result = handler.execute("termin_delete", "lösche termin testtermin")
    assert result.success is False
    assert result.text.startswith("Mehrere Treffer für 'testtermin'")
    assert result.kind == "needs_input"
    cal.delete_event.assert_not_called()


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize("target", ["gibtsnicht", "Steuerberater", "abc1"])
def test_1756_unknown_target_is_not_found_without_backend_call(cached, target, caplog):
    """D2: unbekannter Titel bzw. kein ID-Muster -> not_found, kein ERROR-Log."""
    events = [_make_event("Zahnarzt", "evt1")] if cached else []
    cal, handler = _delete_handler(*events)
    with caplog.at_level("DEBUG"):
        result = handler.execute("termin_delete", f"lösche termin {target}")
    assert result.success is False
    assert result.kind == "not_found"
    assert f"Kein Termin mit '{target}'" in result.text
    cal.delete_event.assert_not_called()
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_1756_backend_error_stays_error():
    """D2: echte Backend-Fehler beim Loeschen bleiben kind=error."""
    cal, handler = _delete_handler(_make_event("Testtermin", _ID_A))
    cal.delete_event.side_effect = RuntimeError("Server 500")
    result = handler.execute("termin_delete", f"lösche termin {_ID_A}")
    assert result.success is False
    assert result.kind == "error"
    assert [e.event_id for e in handler._last_events] == [_ID_A]


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (_ID_A, True),
        ("3fq7l2m1k8o0abcdef12345678", True),  # Google base32hex
        ("040000008200E00074C5B7101A82E008", True),  # Outlook-UID
        ("abc123@google.com", True),
        ("gibtsnicht", False),  # keine Ziffer
        ("abc1", False),  # zu kurz
        ("zahn arzt 2026", False),  # Leerraum
        ("", False),
    ],
)
def test_1756_looks_like_event_id(token, expected):
    from elder_berry.comms.commands.calendar_commands import _looks_like_event_id

    assert _looks_like_event_id(token) is expected


# ---------------------------------------------------------------------------
# #1758 F12: Bestaetigung von termin_create nennt das Datum
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("termin Testtermin am nächsten Sonntag um 9", "am So 13.12."),
        ("termin Testtermin morgen 14 uhr", "am Mo 07.12."),
        ("termin Testtermin heute 18:00", "am So 06.12."),
        ("termin Testtermin 05.01.2027 10:00", "am Di 05.01.2027"),
    ],
)
def test_1758_create_confirmation_names_date(text, label):
    cal, handler = _create_handler(_SUN_16)
    result = handler.execute("termin_create", text)
    assert result.action_deferred is False, result.text
    assert result.text == f"Termin erstellt {label}: Zahnarzt (id=c1)"
