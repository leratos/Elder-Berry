"""#1769 F15 / #1775: Termin-Duplikate und Ueberschneidungen.

Anlegen: Duplikat -> Rueckfrage (D1), im LLM-/Multi-Line-Pfad nicht anlegen
(D2, deferred_skip_text), Ueberschneidung -> Hinweis, Pruef-Fehler -> trotzdem
anlegen (D3). Loeschen: zweite Kopie mit gleichem Schluessel innerhalb von
120 s nur nach PendingConfirmation (D4, #1775 (1)/(1b)/(2)).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.commands.calendar_commands import CalendarCommandHandler
from elder_berry.tools.date_resolution import BERLIN
from elder_berry.tools.google_calendar import CalendarEvent

_SUN_16 = datetime(2026, 12, 6, 16, 0, tzinfo=BERLIN)  # Sonntag 16:00
_MON = date(2026, 12, 7)


def _at(
    day: date, hh: int, mm: int = 0, minutes: int = 60
) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=BERLIN)
    return start, start + timedelta(minutes=minutes)


class FakeCalendar:
    """Kalender, der wie CalDAV nach Zeitraum filtert und echt loescht."""

    def __init__(self) -> None:
        self.events: list[CalendarEvent] = []
        self.created: list[CalendarEvent] = []
        self.deleted: list[str] = []
        self.fail_range = False

    def add(
        self, summary: str, day: date, hh: int = 0, mm: int = 0, *, all_day=False
    ) -> CalendarEvent:
        if all_day:
            start = datetime(day.year, day.month, day.day)
            end = start + timedelta(days=1)
        else:
            start, end = _at(day, hh, mm)
        event = CalendarEvent(
            summary=summary,
            start=start,
            end=end,
            all_day=all_day,
            event_id=str(uuid.uuid4()),
        )
        self.events.append(event)
        return event

    def get_events_range(self, start, end, max_results=20):
        if self.fail_range:
            raise RuntimeError("CalDAV nicht erreichbar")

        def aware(dt: datetime) -> datetime:
            return dt if dt.tzinfo else dt.replace(tzinfo=BERLIN)

        hits = [e for e in self.events if aware(e.start) < end and aware(e.end) > start]
        return sorted(hits, key=lambda e: aware(e.start))[:max_results]

    def create_event(self, summary, start, all_day=False, recurrence=None, **_kw):
        if all_day:
            ev_start = datetime(start.year, start.month, start.day)
            ev_end = ev_start + timedelta(days=1)
        else:
            ev_start = start.replace(tzinfo=BERLIN)
            ev_end = ev_start + timedelta(minutes=60)
        event = CalendarEvent(
            summary=summary,
            start=ev_start,
            end=ev_end,
            all_day=all_day,
            event_id=str(uuid.uuid4()),
        )
        self.events.append(event)
        self.created.append(event)
        return event

    def delete_event(self, event_id: str) -> bool:
        self.deleted.append(event_id)
        self.events = [e for e in self.events if e.event_id != event_id]
        return True

    def search_events(self, query, days=30, max_results=20):
        return [e for e in self.events if query.lower() in e.summary.lower()]

    def format_events(self, events) -> str:
        return "\n".join(e.format_short() for e in events) or "Keine Termine."


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _handler(
    now: datetime = _SUN_16,
) -> tuple[FakeCalendar, CalendarCommandHandler, Clock]:
    cal = FakeCalendar()
    clock = Clock(now)
    return cal, CalendarCommandHandler(calendar=cal, clock=clock), clock


# ---------------------------------------------------------------------------
# D1: Anlegen (deterministischer Pfad)
# ---------------------------------------------------------------------------


def test_duplicate_create_is_proposal_and_ja_creates_once():
    cal, handler, _ = _handler()
    cal.add("Testtermin", _MON, 14)

    result = handler.execute("termin_create", "termin Testtermin morgen 14 uhr")

    assert result.action_deferred is True
    assert result.text == (
        "'Testtermin' am Mo 07.12. um 14:00 gibt es schon. Trotzdem nochmal eintragen?"
    )
    assert cal.created == []
    # "ja" -> eindeutige Form, prueft nicht erneut (keine Schleife)
    second = handler.execute("termin_create", result.proposed_command)
    assert second.action_deferred is False
    assert len(cal.created) == 1
    assert second.text.startswith("Termin erstellt am Mo 07.12.:")


@pytest.mark.parametrize("existing", ["Testtermin ", "TESTTERMIN", " testtermin"])
def test_duplicate_title_ignores_case_and_whitespace(existing):
    cal, handler, _ = _handler()
    cal.add(existing, _MON, 14)
    result = handler.execute("termin_create", "termin testtermin morgen 14 uhr")
    assert result.action_deferred is True
    assert "gibt es schon" in result.text
    assert cal.created == []


def test_same_title_other_time_is_not_duplicate_but_overlap():
    cal, handler, _ = _handler()
    cal.add("Testtermin", _MON, 14)
    result = handler.execute("termin_create", "termin Testtermin morgen 14:30")
    assert result.action_deferred is False
    assert len(cal.created) == 1
    assert result.text.endswith(
        "Achtung: überschneidet sich mit 'Testtermin' 14:00-15:00."
    )


def test_overlap_with_other_title_creates_with_hint():
    cal, handler, _ = _handler()
    cal.add("Testtermin", _MON, 14)
    result = handler.execute("termin_create", "termin Kaffee morgen 14:30")
    assert result.success is True and result.action_deferred is False
    assert len(cal.created) == 1
    assert result.text.endswith(
        "\nAchtung: überschneidet sich mit 'Testtermin' 14:00-15:00."
    )


def test_many_overlaps_are_shortened():
    cal, handler, _ = _handler()
    for name in ("A", "B", "C", "D", "E"):
        cal.add(name, _MON, 14, 15)
    result = handler.execute("termin_create", "termin Kaffee morgen 14:30")
    assert result.text.endswith(
        "Achtung: überschneidet sich mit 'A' 14:15-15:15, 'B' 14:15-15:15, "
        "'C' 14:15-15:15 und 2 weitere."
    )


def test_no_hint_for_all_day_birthday_or_adjacent_event():
    cal, handler, _ = _handler()
    cal.add("Geburtstag Lisa", _MON, all_day=True)
    cal.add("Frühstück", _MON, 13)  # 13-14 Uhr, beruehrt nur
    cal.add("Abend", _MON, 18)
    result = handler.execute("termin_create", "termin Kaffee morgen 14:00")
    assert result.action_deferred is False
    assert "Achtung" not in result.text


def test_all_day_duplicate_on_same_day():
    cal, handler, _ = _handler()
    cal.add("Urlaub", date(2026, 12, 24), all_day=True)
    result = handler.execute("termin_create", "termin Urlaub 24.12.")
    assert result.action_deferred is True
    assert result.text == (
        "'Urlaub' am Do 24.12. ganztägig gibt es schon. Trotzdem nochmal eintragen?"
    )


def test_duplicate_and_past_in_one_proposal():
    cal, handler, _ = _handler()
    cal.add("Testtermin", date(2026, 12, 6), 9)
    result = handler.execute("termin_create", "termin Testtermin heute um 9")
    assert result.text == (
        "'Testtermin' am So 06.12. um 09:00 (liegt in der Vergangenheit) "
        "gibt es schon. Trotzdem nochmal eintragen?"
    )


def test_e8_proposal_carries_overlap_hint_in_one_text():
    cal, handler, _ = _handler()
    cal.add("Testtermin", _MON, 14)
    result = handler.execute("termin_create", "termin mit Lisa morgen 14:30")
    assert result.action_deferred is True
    assert result.deferred_skip_text is None  # kein Duplikat
    assert result.text == (
        "Soll ich 'mit Lisa' am Mo 07.12. um 14:30 eintragen? "
        "Achtung: überschneidet sich mit 'Testtermin' 14:00-15:00."
    )


def test_check_failure_still_creates_with_warning_only(caplog):
    cal, handler, _ = _handler()
    cal.fail_range = True
    with caplog.at_level(logging.DEBUG):
        result = handler.execute("termin_create", "termin Kaffee morgen 14:30")
    assert result.success is True
    assert len(cal.created) == 1
    assert "Achtung" not in result.text
    levels = {r.levelname for r in caplog.records}
    assert "WARNING" in levels
    assert "ERROR" not in levels


# ---------------------------------------------------------------------------
# D2: LLM-/Sequenz-/Ketten-Pfad ueber complete_deferred
# ---------------------------------------------------------------------------


def _remote(cal: FakeCalendar):
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    return RemoteCommandHandler(ctx=HandlerContext(calendar=cal))


_FUTURE = date(2099, 12, 7)


def test_llm_path_does_not_create_duplicate():
    cal = FakeCalendar()
    cal.add("Testtermin", _FUTURE, 14)
    rc = _remote(cal)
    text = "termin Testtermin 07.12.2099 14:00"
    first = rc.execute("termin_create", text)
    assert first.action_deferred is True
    final = rc.complete_deferred("termin_create", first)
    assert final.success is True
    assert final.text == (
        "'Testtermin' am Mo 07.12.2099 um 14:00 gibt es schon, nicht erneut eingetragen."
    )
    assert cal.created == []


def test_llm_path_creates_overlap_with_hint():
    cal = FakeCalendar()
    cal.add("Testtermin", _FUTURE, 14)
    rc = _remote(cal)
    result = rc.execute("termin_create", "termin Kaffee 07.12.2099 14:30")
    final = rc.complete_deferred("termin_create", result)
    assert len(cal.created) == 1
    assert "überschneidet sich mit 'Testtermin' 14:00-15:00" in final.text


def test_llm_path_e8_proposal_still_created():
    """Gegenprobe #1689: ohne Duplikat legt complete_deferred weiter an."""
    cal = FakeCalendar()
    rc = _remote(cal)
    result = rc.execute("termin_create", "termin mit Lisa 07.12.2099 14:30")
    final = rc.complete_deferred("termin_create", result)
    assert final.success is True
    assert len(cal.created) == 1


# ---------------------------------------------------------------------------
# D4: Loeschen von Duplikaten
# ---------------------------------------------------------------------------


def _two_copies(handler: CalendarCommandHandler, cal: FakeCalendar):
    a = cal.add("Testtermin", _MON, 14)
    b = cal.add("Testtermin", _MON, 14)
    handler._last_events = [a, b]
    handler._remember([a, b])
    return a, b


def test_second_copy_delete_asks_and_confirmation_deletes():
    cal, handler, _ = _handler()
    a, b = _two_copies(handler, cal)

    first = handler.execute("termin_delete", f"lösche termin {a.event_id}")
    second = handler.execute("termin_delete", f"lösche termin {b.event_id}")

    assert first.success is True and first.text == "Termin gelöscht: Testtermin"
    assert cal.deleted == [a.event_id]
    assert second.pending_confirmation is True
    assert second.text == (
        "'Testtermin' am Mo 07.12. um 14:00 gab es doppelt, eine Kopie habe ich "
        "gelöscht. Soll ich die zweite auch löschen?"
    )
    assert second.pending_data == {
        "action_type": "delete_event_duplicate",
        "event_id": b.event_id,
        "summary": "Testtermin",
    }
    confirmed = handler.execute_delete_event_confirmed(b.event_id, "Testtermin")
    assert confirmed.success is True
    assert cal.deleted == [a.event_id, b.event_id]


def test_copies_known_from_create_without_search():
    """Live-Fall: beide Kopien angelegt (zweite per 'ja'), Loeschen per ID."""
    cal, handler, _ = _handler()
    first = handler.execute("termin_create", "termin Testtermin morgen 14 uhr")
    dup = handler.execute("termin_create", "termin Testtermin morgen 14 uhr")
    handler.execute("termin_create", dup.proposed_command)
    a, b = cal.created
    handler._last_events = []
    assert first.action_deferred is False

    handler.execute("termin_delete", f"lösche termin {a.event_id}")
    second = handler.execute("termin_delete", f"lösche termin {b.event_id}")
    assert second.pending_confirmation is True
    assert cal.deleted == [a.event_id]


def test_index_delete_of_second_copy_asks():
    cal, handler, _ = _handler()
    _two_copies(handler, cal)
    handler.execute("termin_delete", "lösche den 1. termin")
    second = handler.execute("termin_delete", "lösche den 1. termin")
    assert second.pending_confirmation is True
    assert len(cal.deleted) == 1


def test_different_events_in_a_row_no_question():
    cal, handler, _ = _handler()
    a = cal.add("Testtermin", _MON, 14)
    b = cal.add("Testtermin", _MON, 16)  # anderer Start -> anderer Schluessel
    c = cal.add("Kaffee", _MON, 14)
    handler._last_events = [a, b, c]
    for event in (a, b, c):
        result = handler.execute("termin_delete", f"lösche termin {event.event_id}")
        assert result.success is True and not result.pending_confirmation
    assert cal.deleted == [a.event_id, b.event_id, c.event_id]


def test_lock_expires_after_window():
    cal, handler, clock = _handler()
    a, b = _two_copies(handler, cal)
    handler.execute("termin_delete", f"lösche termin {a.event_id}")
    clock.now += timedelta(seconds=121)
    second = handler.execute("termin_delete", f"lösche termin {b.event_id}")
    assert second.success is True and not second.pending_confirmation
    assert cal.deleted == [a.event_id, b.event_id]


def test_three_copies_second_delete_asks():
    """#1775 (2): vereinfachte Regel ohne Backend-Abfrage."""
    cal, handler, _ = _handler()
    a, b = _two_copies(handler, cal)
    c = cal.add("Testtermin", _MON, 14)
    handler._remember([c])
    handler.execute("termin_delete", f"lösche termin {a.event_id}")
    assert handler.execute(
        "termin_delete", f"lösche termin {b.event_id}"
    ).pending_confirmation
    assert handler.execute(
        "termin_delete", f"lösche termin {c.event_id}"
    ).pending_confirmation
    assert cal.deleted == [a.event_id]


def test_delete_all_with_confirmation_unchanged():
    cal, handler, _ = _handler()
    a, b = _two_copies(handler, cal)
    ask = handler.execute("termin_delete", "lösche alle termine")
    assert ask.pending_confirmation is True
    assert ask.pending_data["action_type"] == "bulk_delete_events"
    done = handler.execute_delete_all_events(ask.pending_data["event_ids"])
    assert done.success is True
    assert cal.deleted == [a.event_id, b.event_id]


def test_title_delete_with_two_copies_still_asks_which():
    cal, handler, _ = _handler()
    _two_copies(handler, cal)
    result = handler.execute("termin_delete", "lösche termin testtermin")
    assert result.text.startswith("Mehrere Treffer")
    assert cal.deleted == []


# ---------------------------------------------------------------------------
# Bridge: LLM-Multi-Line (#1775 (1b)) und Bestaetigung
# ---------------------------------------------------------------------------


def _llm_result(command_text: str) -> MagicMock:
    result = MagicMock()
    result.response = "Mach ich"
    result.action_executed = "remote_command"
    result.action_success = True
    result.audio_path = None
    result.plugin_candidate = None
    result.action_params = {"command": command_text}
    return result


def _bridge(cal: FakeCalendar, command_text: str):
    from tests.test_pending_initiative_flow import _make_bridge

    rc = _remote(cal)
    assistant = MagicMock()
    assistant.process.return_value = _llm_result(command_text)
    ch, bridge, _store = _make_bridge(remote_commands=rc, assistant=assistant)
    return ch, bridge, rc


def _msg(body: str):
    from tests.test_pending_initiative_flow import _make_msg

    return _make_msg(body)


def _texts(ch) -> list[str]:
    return [t for _room, t in ch._sent_texts]


def test_multiline_one_confirmation_registered_and_ja_deletes():
    from tests.test_pending_initiative_flow import USER

    cal = FakeCalendar()
    a = cal.add("Testtermin", _FUTURE, 14)
    b = cal.add("Testtermin", _FUTURE, 14)
    ch, bridge, rc = _bridge(
        cal, f"lösche termin {a.event_id}\nlösche termin {b.event_id}"
    )
    rc._calendar._remember([a, b])

    async def _test() -> None:
        await bridge._handle_message(_msg("beide"))
        body = _texts(ch)[-1]
        assert body.startswith("✅ 1 ausgefuehrt")
        assert body.endswith("Soll ich die zweite auch löschen?")
        pending = bridge._pending.get(USER)
        assert pending is not None
        assert pending.action_type == "delete_event_duplicate"
        assert cal.deleted == [a.event_id]

        await bridge._handle_message(_msg("ja"))
        assert cal.deleted == [a.event_id, b.event_id]
        assert bridge._pending.get(USER) is None

    asyncio.run(_test())


def test_multiline_two_confirmations_registers_none():
    from tests.test_pending_initiative_flow import USER

    cal = FakeCalendar()
    a = cal.add("Testtermin", _FUTURE, 14)
    b = cal.add("Testtermin", _FUTURE, 14)
    c = cal.add("Kaffee", _FUTURE, 16)
    d = cal.add("Kaffee", _FUTURE, 16)
    ch, bridge, rc = _bridge(
        cal, f"lösche termin {b.event_id}\nlösche termin {d.event_id}"
    )
    rc._calendar._remember([a, b, c, d])
    # erste Kopien wurden gerade geloescht
    rc._calendar.execute("termin_delete", f"lösche termin {a.event_id}")
    rc._calendar.execute("termin_delete", f"lösche termin {c.event_id}")

    async def _test() -> None:
        await bridge._handle_message(_msg("beide"))
        body = _texts(ch)[-1]
        assert body.count("Soll ich die zweite auch löschen?") == 2
        assert bridge._pending.get(USER) is None
        assert cal.deleted == [a.event_id, c.event_id]

    asyncio.run(_test())


def test_multiline_duplicate_create_skipped():
    cal = FakeCalendar()
    cal.add("Testtermin", _FUTURE, 14)
    ch, bridge, _rc = _bridge(
        cal,
        "termin Testtermin 07.12.2099 14:00\ntermin Kaffee 07.12.2099 18:00",
    )

    async def _test() -> None:
        await bridge._handle_message(_msg("trag beide ein"))
        body = _texts(ch)[-1]
        assert "gibt es schon, nicht erneut eingetragen." in body
        assert [e.summary for e in cal.created] == ["Kaffee"]

    asyncio.run(_test())


# ---------------------------------------------------------------------------
# PR #440 Review: Abfrage ueber das Kandidaten-Intervall
# ---------------------------------------------------------------------------


def test_overlap_across_midnight():
    """23:30 + 60 min reicht in den Folgetag: 00:00-Termin wird erkannt."""
    cal, handler, _ = _handler()
    cal.add("Mitternachtsparty", date(2026, 12, 8), 0)
    result = handler.execute("termin_create", "termin Kaffee morgen 23:30")
    assert result.action_deferred is False
    assert result.text.endswith(
        "Achtung: überschneidet sich mit 'Mitternachtsparty' 00:00-01:00."
    )


def test_duplicate_found_on_crowded_day():
    """Mehr als 50 fruehere Termine duerfen die Duplikatpruefung nicht kappen."""
    cal, handler, _ = _handler()
    for i in range(60):
        cal.add(f"Frueh {i}", _MON, 6, i % 60)
    cal.add("Testtermin", _MON, 20)
    result = handler.execute("termin_create", "termin Testtermin morgen 20 uhr")
    assert result.action_deferred is True
    assert "gibt es schon" in result.text
    assert cal.created == []
