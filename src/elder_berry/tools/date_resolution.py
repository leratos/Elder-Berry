"""Gemeinsame Aufloesung deutscher Datumsangaben (#1676 F3, P1-Entscheidung #1678).

Quelle ist die Tageslogik der einmaligen Erinnerungen
(``ReminderMixin._resolve_one_off_target``), hierher gezogen, damit
Erinnerungen und Terminsuche dieselbe Semantik teilen:

* ``heute`` / ``morgen`` / ``übermorgen``: relativ zu ``today``.
* Wochentag: naechstes Vorkommen EINSCHLIESSLICH heute ("am Freitag" an
  einem Freitag = heute). Mit ``include_today=False`` ("nächsten Freitag")
  heute ausgeschlossen, also +7 Tage.
* ``TT.MM.`` ohne Jahr: naechstes Vorkommen einschliesslich heute
  ("02.01." am 30.12. = 02.01. des Folgejahres, #1677 D7).
* ``TT.MM.JJ`` / ``TT.MM.JJJJ`` mit Jahr: genau wie angegeben, auch in der
  Vergangenheit.

Darueber liegt ``extract_date_range`` fuer die Terminsuche: Es loest eine
Datumsangabe aus einer Query heraus und liefert einen Zeitraum in
Europe/Berlin (Tag 00:00-24:00, Woche Mo-So, Wochenende Sa-So; #1676 D3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

from elder_berry.tools.recurrence import _WEEKDAY_MAP, DEFAULT_TIMEZONE

#: Zeitzone fuer Kalender-Zeitraeume. Bewusst fest und nicht die System-TZ:
#: der Rootserver laeuft ggf. in UTC (#1678 P3).
BERLIN = ZoneInfo(DEFAULT_TIMEZONE)

_WEEKDAY_SHORT = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


def resolve_day(
    *,
    today: date,
    weekday: str | None = None,
    date_str: str | None = None,
    rel_day: str | None = None,
    include_today: bool = True,
) -> date:
    """Loest genau eine Tagesangabe relativ zu ``today`` auf.

    Genau einer von ``weekday`` / ``date_str`` / ``rel_day`` muss gesetzt
    sein. ``rel_day``: heute, morgen, übermorgen, uebermorgen.
    ``include_today`` gilt nur fuer Wochentage (siehe Modul-Docstring).

    Raises:
        ValueError: Keine Angabe, unbekannter Wochentag/Tag oder ungueltiges
            Datum (z.B. 31.02.).
    """
    if rel_day:
        normalized = rel_day.lower()
        if normalized == "heute":
            return today
        if normalized == "morgen":
            return today + timedelta(days=1)
        if normalized in ("übermorgen", "uebermorgen"):
            return today + timedelta(days=2)
        raise ValueError(f"Unbekannte Tagesangabe: {rel_day}")

    if weekday:
        target_iso = _WEEKDAY_MAP[weekday.lower()]
        days_ahead = (target_iso - today.isoweekday()) % 7
        if days_ahead == 0 and not include_today:
            days_ahead = 7
        return today + timedelta(days=days_ahead)

    if date_str:
        parts = date_str.split(".")
        day = int(parts[0])
        month = int(parts[1])
        if len(parts) >= 3 and parts[2]:
            year_part = int(parts[2])
            year = year_part + 2000 if year_part < 100 else year_part
            return date(year, month, day)
        this_year = date(today.year, month, day)
        return this_year if this_year >= today else date(today.year + 1, month, day)

    raise ValueError("Kein Zieldatum angegeben")


# ------------------------------------------------------------------
# Zeitraeume fuer die Terminsuche
# ------------------------------------------------------------------


@dataclass(frozen=True)
class DateRange:
    """Halboffener Zeitraum [start, end) in Europe/Berlin.

    ``label`` ist fuer Antworttexte gedacht ("am Fr 05.12.",
    "nächste Woche (07.12.-13.12.)").
    """

    start: datetime
    end: datetime
    label: str

    @property
    def first_day(self) -> date:
        return self.start.date()

    @property
    def end_day(self) -> date:
        """Erster Tag NACH dem Zeitraum."""
        return self.end.date()


def _midnight(d: date, tz: tzinfo) -> datetime:
    return datetime.combine(d, time(0, 0), tzinfo=tz)


def _fmt_day(d: date, today: date) -> str:
    text = f"{_WEEKDAY_SHORT[d.weekday()]} {d.strftime('%d.%m.')}"
    return text + str(d.year) if d.year != today.year else text


def day_range(
    d: date, today: date, tz: tzinfo = BERLIN, name: str | None = None
) -> DateRange:
    """Ein Kalendertag 00:00 bis 24:00 in ``tz``.

    Label "am Fr 05.12." bzw. mit ``name`` "morgen (Sa 05.12.)".
    """
    day_text = _fmt_day(d, today)
    return DateRange(
        start=_midnight(d, tz),
        end=_midnight(d + timedelta(days=1), tz),
        label=f"{name} ({day_text})" if name else f"am {day_text}",
    )


def week_range(today: date, weeks_ahead: int, tz: tzinfo = BERLIN) -> DateRange:
    """Kalenderwoche Montag bis Sonntag (0 = diese, 1 = nächste Woche)."""
    monday = today - timedelta(days=today.weekday()) + timedelta(weeks=weeks_ahead)
    sunday = monday + timedelta(days=6)
    name = "diese Woche" if weeks_ahead == 0 else "nächste Woche"
    return DateRange(
        start=_midnight(monday, tz),
        end=_midnight(monday + timedelta(days=7), tz),
        label=f"{name} ({monday.strftime('%d.%m.')}-{sunday.strftime('%d.%m.')})",
    )


def weekend_range(today: date, tz: tzinfo = BERLIN) -> DateRange:
    """Samstag und Sonntag; naechstes Wochenende einschliesslich heute.

    Analog zu D2: am Samstag oder Sonntag ist das laufende Wochenende
    gemeint (am Sonntag also inklusive des vergangenen Samstags).
    """
    saturday = resolve_day(today=today, weekday="samstag")
    if today.isoweekday() == 7:  # Sonntag: laufendes Wochenende
        saturday = today - timedelta(days=1)
    return DateRange(
        start=_midnight(saturday, tz),
        end=_midnight(saturday + timedelta(days=2), tz),
        label=(
            f"am Wochenende ({_fmt_day(saturday, today)}"
            f"-{_fmt_day(saturday + timedelta(days=1), today)})"
        ),
    )


_WEEKDAY_NAMES = "|".join(_WEEKDAY_MAP)

#: Eine Datumsangabe irgendwo in der Query (#1676 D1). Gruppen:
#: rel (heute/morgen/übermorgen), wd_prefix + wd, ddmm, week, weekend.
_DATE_EXPR = re.compile(
    r"(?<!\w)(?:"
    r"(?:(?:am|f(?:ü|ue)r|von)\s+)?(?P<rel>heute|morgen|(?:ü|ue)bermorgen)"
    r"|(?:(?P<wd_prefix>am|n(?:ä|ae)chsten|kommenden)\s+)?(?P<wd>"
    + _WEEKDAY_NAMES
    + r")"
    r"|(?:am\s+)?(?P<ddmm>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})?)"
    # "am 24.12" ohne Schlusspunkt nur mit "am" (sonst traefe "Version 1.5")
    r"|am\s+(?P<ddmm_am>\d{1,2}\.\d{1,2})"
    r"|(?:(?:f(?:ü|ue)r\s+die|in\s+der)\s+)?"
    r"(?P<week>diese|n(?:ä|ae)chste|kommende)n?\s+woche"
    r"|(?:am\s+|übers\s+|uebers\s+)?(?P<weekend>wochenende)"
    r")(?!\w)",
    re.IGNORECASE,
)


def extract_date_range(
    query: str,
    now: datetime,
) -> tuple[str, DateRange | None]:
    """Loest die erste Datumsangabe aus ``query`` heraus (#1676 E1).

    Returns:
        (Resttext ohne Datumsangabe, Zeitraum) oder (query, None), wenn
        keine Datumsangabe erkannt wurde. ``now`` muss timezone-aware sein;
        massgeblich ist das Datum in Europe/Berlin.

    Ein ungueltiges Datum (31.02.) gilt als keine Datumsangabe und bleibt
    Suchtext.
    """
    match = _DATE_EXPR.search(query)
    if match is None:
        return query, None

    today = now.astimezone(BERLIN).date()
    try:
        if match.group("rel"):
            rel = match.group("rel").lower()
            d = resolve_day(today=today, rel_day=rel)
            rng = day_range(d, today, name=rel if rel in ("heute", "morgen") else None)
        elif match.group("wd"):
            prefix = (match.group("wd_prefix") or "").lower()
            d = resolve_day(
                today=today,
                weekday=match.group("wd"),
                include_today=prefix not in ("nächsten", "naechsten", "kommenden"),
            )
            rng = day_range(d, today)
        elif ddmm := (match.group("ddmm") or match.group("ddmm_am")):
            rng = day_range(resolve_day(today=today, date_str=ddmm), today)
        elif match.group("week"):
            weeks_ahead = 0 if match.group("week").lower() == "diese" else 1
            rng = week_range(today, weeks_ahead)
        else:
            rng = weekend_range(today)
    except ValueError:
        return query, None

    rest = (query[: match.start()] + " " + query[match.end() :]).split()
    return " ".join(rest), rng
