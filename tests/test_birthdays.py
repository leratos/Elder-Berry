"""Tests fuer die gemeinsame Geburtstags-Logik (#1644 G-E2) und den
Geburtstagsblock der Terminliste (#1644 G-E1)."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.commands.calendar_commands import CalendarCommandHandler
from elder_berry.tools.birthdays import (
    birthday_lines,
    days_until_birthday,
    format_birthday_entry,
    next_birthday,
    when_text,
)
from elder_berry.tools.contact_store import ContactStore

USER = "@lera:matrix.org"


def _contact(birthday: str, name: str = "Mutter", categories: str = "") -> MagicMock:
    c = MagicMock()
    c.name = name
    c.birthday = birthday
    c.categories = categories
    c.get_categories_list.return_value = [categories] if categories else []
    return c


# ---------------------------------------------------------------------------
# Gemeinsame Logik
# ---------------------------------------------------------------------------


class TestSharedLogic:
    def test_age_and_category(self):
        c = _contact("1956-12-05", categories="Familie")
        assert (
            format_birthday_entry(c, date(2026, 12, 4)) == "Mutter (wird 70) [Familie]"
        )

    def test_unknown_year_has_no_age(self):
        assert (
            format_birthday_entry(_contact("0000-12-05"), date(2026, 12, 4)) == "Mutter"
        )

    def test_age_across_new_year_uses_next_birthday(self):
        """Fenster ueber den Jahreswechsel: Alter zum Geburtstag im Januar."""
        c = _contact("1990-01-02")
        assert format_birthday_entry(c, date(2026, 12, 30)) == "Mutter (wird 37)"
        assert days_until_birthday(c, date(2026, 12, 30)) == 3

    def test_feb_29_in_non_leap_year(self):
        c = _contact("2000-02-29")
        assert next_birthday(c, date(2027, 2, 1)) == date(2027, 3, 1)

    def test_feb_29_next_year_is_leap_year(self):
        """PR #426 Codex P2: nach dem 01.03. eines Nicht-Schaltjahres ist
        der naechste Geburtstag der 29.02. des Schaltjahres."""
        c = _contact("2000-02-29")
        assert next_birthday(c, date(2027, 12, 31)) == date(2028, 2, 29)
        assert days_until_birthday(c, date(2027, 12, 31)) == 60

    def test_feb_29_on_leap_year_and_after(self):
        c = _contact("2000-02-29")
        assert next_birthday(c, date(2028, 2, 29)) == date(2028, 2, 29)
        assert next_birthday(c, date(2028, 3, 1)) == date(2029, 3, 1)

    def test_invalid_birthday_returns_none(self):
        assert next_birthday(_contact("1990-13-40"), date(2026, 1, 1)) is None

    @pytest.mark.parametrize(
        ("days", "text"), [(0, "heute"), (1, "morgen"), (5, "in 5 Tagen")]
    )
    def test_when_text(self, days, text):
        assert when_text(days) == text

    def test_birthday_lines_reference_today(self):
        store = MagicMock()
        store.get_upcoming_birthdays.return_value = [_contact("1956-12-05")]
        lines = birthday_lines(
            store, USER, start=date(2026, 12, 5), days=1, today=date(2026, 12, 4)
        )
        store.get_upcoming_birthdays.assert_called_once_with(
            USER, days=1, today=date(2026, 12, 5)
        )
        assert lines == ["Mutter (wird 70) – morgen"]

    def test_birthday_lines_use_occurrence_in_range(self):
        """PR #429 Codex P2: Zeitraum im Folgejahr -> Alter/Abstand fuer
        dieses Vorkommen, Bezugspunkt fuer den Abstand bleibt heute."""
        store = MagicMock()
        store.get_upcoming_birthdays.return_value = [_contact("2000-12-24")]
        lines = birthday_lines(
            store, USER, start=date(2027, 12, 24), days=1, today=date(2026, 12, 4)
        )
        assert lines == ["Mutter (wird 27) – in 385 Tagen"]

    def test_format_entry_with_explicit_occurrence(self):
        c = _contact("2000-12-24")
        assert (
            format_birthday_entry(c, date(2026, 12, 4), date(2028, 12, 24))
            == "Mutter (wird 28)"
        )


# ---------------------------------------------------------------------------
# Terminliste mit echtem ContactStore
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = ContactStore(db_path=tmp_path / "contacts.db")
    yield s
    s.close()


@pytest.fixture
def calendar():
    cal = MagicMock()
    cal.get_today.return_value = []
    cal.get_tomorrow.return_value = []
    cal.get_events.return_value = []
    cal.format_events.return_value = "Keine Termine."
    return cal


def _bday_in(days: int, year: int = 1956) -> str:
    d = date.today() + timedelta(days=days)
    return f"{year}-{d.month:02d}-{d.day:02d}"


def _handler(calendar, store) -> CalendarCommandHandler:
    return CalendarCommandHandler(
        calendar=calendar, contact_store=store, default_user_id=USER
    )


class TestTermineBirthdayBlock:
    def test_week_list_with_events_and_birthday(self, calendar, store):
        store.add(USER, "Mutter", birthday=_bday_in(2))
        calendar.format_events.return_value = "14:00 Zahnarzt"
        result = _handler(calendar, store).execute("termine", "termine woche")
        text = result.text or ""
        assert text.startswith("Termine (nächste 7 Tage):\n14:00 Zahnarzt\n\n")
        assert "Geburtstage:\n  Mutter (wird " in text
        assert text.endswith("– in 2 Tagen")

    def test_only_birthday_no_events(self, calendar, store):
        store.add(USER, "Mutter", birthday=_bday_in(1, year=0))
        result = _handler(calendar, store).execute(
            "termine", "zeig mir termine der nächsten tage"
        )
        assert (result.text or "") == (
            "Termine (nächste 7 Tage):\nKeine Termine.\n\n"
            "Geburtstage:\n  Mutter – morgen"
        )

    def test_no_birthday_no_block(self, calendar, store):
        store.add(USER, "Mutter", birthday=_bday_in(20))
        result = _handler(calendar, store).execute("termine", "termine woche")
        assert "Geburtstage" not in (result.text or "")

    def test_today_list_excludes_birthday_in_two_days(self, calendar, store):
        store.add(USER, "Mutter", birthday=_bday_in(2))
        store.add(USER, "Lisa", birthday=_bday_in(0, year=0))
        result = _handler(calendar, store).execute("termine", "termine")
        text = result.text or ""
        assert text.startswith("Termine heute:")
        assert "Lisa – heute" in text
        assert "Mutter" not in text

    def test_tomorrow_list_only_tomorrow(self, calendar, store):
        store.add(USER, "Mutter", birthday=_bday_in(1, year=0))
        store.add(USER, "Lisa", birthday=_bday_in(0, year=0))
        result = _handler(calendar, store).execute("termine", "termine morgen")
        text = result.text or ""
        assert "Mutter – morgen" in text
        assert "Lisa" not in text

    def test_without_contact_store_unchanged(self, calendar):
        result = CalendarCommandHandler(calendar=calendar).execute(
            "termine", "termine woche"
        )
        assert result.text == "Termine (nächste 7 Tage):\nKeine Termine."

    def test_store_error_keeps_list(self, calendar):
        broken = MagicMock()
        broken.get_upcoming_birthdays.side_effect = RuntimeError("db weg")
        result = _handler(calendar, broken).execute("termine", "termine woche")
        assert result.success is True
        assert result.text == "Termine (nächste 7 Tage):\nKeine Termine."

    def test_factory_wires_contact_store(self, store):
        from elder_berry.comms.commands.base import HandlerContext
        from elder_berry.comms.commands.calendar_commands import _factory

        h = _factory(
            HandlerContext(
                calendar=MagicMock(), contact_store=store, default_user_id=USER
            )
        )
        assert isinstance(h, CalendarCommandHandler)
        assert h._contact_store is store
        assert h._default_user_id == USER
