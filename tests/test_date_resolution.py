"""Tests: tools.date_resolution -- gemeinsame Datumslogik (#1676 F3, #1677 D7)."""

from datetime import date, datetime, timedelta, timezone

import pytest

from elder_berry.tools.date_resolution import (
    BERLIN,
    extract_date_range,
    resolve_day,
)

WED = date(2026, 12, 2)  # Mittwoch
FRI = date(2026, 12, 4)  # Freitag


def _now(d: date, hour: int = 10) -> datetime:
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=BERLIN)


# ---------------------------------------------------------------------------
# resolve_day
# ---------------------------------------------------------------------------


class TestResolveDay:
    @pytest.mark.parametrize(
        ("rel", "expected"),
        [
            ("heute", FRI),
            ("morgen", FRI + timedelta(days=1)),
            ("übermorgen", FRI + timedelta(days=2)),
            ("Uebermorgen", FRI + timedelta(days=2)),
        ],
    )
    def test_relative_days(self, rel, expected):
        assert resolve_day(today=FRI, rel_day=rel) == expected

    def test_weekday_includes_today(self):
        """D2: "am Freitag" an einem Freitag = heute."""
        assert resolve_day(today=FRI, weekday="freitag") == FRI

    def test_weekday_from_wednesday(self):
        assert resolve_day(today=WED, weekday="Freitag") == FRI

    def test_weekday_earlier_in_week_is_next_week(self):
        assert resolve_day(today=FRI, weekday="montag") == date(2026, 12, 7)

    def test_naechsten_weekday_excludes_today(self):
        """D2: "nächsten Freitag" an einem Freitag = in 7 Tagen."""
        assert resolve_day(today=FRI, weekday="freitag", include_today=False) == date(
            2026, 12, 11
        )

    def test_ddmm_without_year_next_occurrence(self):
        """#1677 D7: "02.01." am 30.12. = 02.01. des Folgejahres."""
        assert resolve_day(today=date(2026, 12, 30), date_str="02.01.") == date(
            2027, 1, 2
        )

    def test_ddmm_without_year_today_included(self):
        assert resolve_day(today=FRI, date_str="04.12.") == FRI

    def test_ddmm_with_year_in_past_as_given(self):
        """#1677 D7: TT.MM.JJJJ genau wie angegeben, auch in der Vergangenheit."""
        assert resolve_day(today=FRI, date_str="01.12.2026") == date(2026, 12, 1)

    def test_ddmm_two_digit_year(self):
        assert resolve_day(today=FRI, date_str="12.05.27") == date(2027, 5, 12)

    def test_invalid_date_raises(self):
        with pytest.raises(ValueError):
            resolve_day(today=FRI, date_str="31.02.")

    def test_nothing_given_raises(self):
        with pytest.raises(ValueError):
            resolve_day(today=FRI)


# ---------------------------------------------------------------------------
# extract_date_range
# ---------------------------------------------------------------------------


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=BERLIN)
    nxt = d + timedelta(days=1)
    return start, datetime(nxt.year, nxt.month, nxt.day, tzinfo=BERLIN)


class TestExtractDateRange:
    @pytest.mark.parametrize(
        ("query", "today", "day", "label"),
        [
            ("am Freitag", WED, FRI, "am Fr 04.12."),
            ("am Freitag", FRI, FRI, "am Fr 04.12."),
            ("Freitag", WED, FRI, "am Fr 04.12."),
            ("naechsten Freitag", FRI, date(2026, 12, 11), "am Fr 11.12."),
            ("morgen", FRI, date(2026, 12, 5), "morgen (Sa 05.12.)"),
            ("heute", FRI, FRI, "heute (Fr 04.12.)"),
            ("übermorgen", FRI, date(2026, 12, 6), "am So 06.12."),
            ("uebermorgen", FRI, date(2026, 12, 6), "am So 06.12."),
            ("am 24.12.", FRI, date(2026, 12, 24), "am Do 24.12."),
            ("am 24.12", FRI, date(2026, 12, 24), "am Do 24.12."),
            ("am 02.01.", date(2026, 12, 30), date(2027, 1, 2), "am Sa 02.01.2027"),
            ("am 01.12.2026", FRI, date(2026, 12, 1), "am Di 01.12."),
        ],
    )
    def test_single_days(self, query, today, day, label):
        rest, rng = extract_date_range(query, _now(today))
        assert rest == ""
        assert rng is not None
        assert (rng.start, rng.end) == _day_bounds(day)
        assert rng.label == label

    def test_day_is_berlin_midnight_to_midnight(self):
        """D3: ein Tag = 00:00 bis 24:00 Europe/Berlin (UTC+1 im Dezember)."""
        _, rng = extract_date_range("morgen", _now(FRI))
        assert rng is not None
        assert rng.start.astimezone(timezone.utc) == datetime(
            2026, 12, 4, 23, 0, tzinfo=timezone.utc
        )
        assert rng.end - rng.start == timedelta(hours=24)

    def test_today_is_berlin_date_not_utc(self):
        """00:30 Berlin am Samstag ist in UTC noch Freitag; "heute" = Samstag."""
        now_utc = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)
        _, rng = extract_date_range("heute", now_utc)
        assert rng is not None
        assert rng.first_day == date(2026, 12, 5)

    def test_diese_woche_monday_to_sunday(self):
        _, rng = extract_date_range("diese woche", _now(WED))
        assert rng is not None
        assert rng.first_day == date(2026, 11, 30)
        assert rng.end_day == date(2026, 12, 7)
        assert rng.label == "diese Woche (30.11.-06.12.)"

    @pytest.mark.parametrize(
        "query", ["nächste woche", "naechste woche", "in der nächsten Woche"]
    )
    def test_naechste_woche(self, query):
        rest, rng = extract_date_range(query, _now(WED))
        assert rest == ""
        assert rng is not None
        assert rng.first_day == date(2026, 12, 7)
        assert rng.end_day == date(2026, 12, 14)

    @pytest.mark.parametrize(
        ("today", "saturday"),
        [
            (WED, date(2026, 12, 5)),
            (date(2026, 12, 5), date(2026, 12, 5)),  # Samstag: laufendes WE
            (date(2026, 12, 6), date(2026, 12, 5)),  # Sonntag: laufendes WE
            (date(2026, 12, 7), date(2026, 12, 12)),  # Montag: naechstes WE
        ],
    )
    def test_wochenende(self, today, saturday):
        rest, rng = extract_date_range("am wochenende", _now(today))
        assert rest == ""
        assert rng is not None
        assert rng.first_day == saturday
        assert rng.end_day == saturday + timedelta(days=2)

    def test_text_and_date(self):
        rest, rng = extract_date_range("Lisa am Freitag", _now(WED))
        assert rest == "Lisa"
        assert rng is not None and rng.first_day == FRI

    def test_date_before_text(self):
        rest, rng = extract_date_range("am Freitag mit Lisa", _now(WED))
        assert rest == "mit Lisa"
        assert rng is not None and rng.first_day == FRI

    @pytest.mark.parametrize(
        "query",
        [
            "mutter",
            "Zahnarzt",
            "Freitagsrunde",
            "Version 1.5",
            "Morgenkreis",
            "am 31.02.",
        ],
    )
    def test_no_date(self, query):
        assert extract_date_range(query, _now(WED)) == (query, None)
