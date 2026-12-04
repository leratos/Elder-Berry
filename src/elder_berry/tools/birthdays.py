"""Gemeinsame Geburtstags-Logik fuer Morgen-Briefing und Terminliste (#1644 G-E2).

Quelle ist der ``ContactStore`` (per CardDAV aus den Nextcloud-Kontakten
synchronisiert), nicht ein CalDAV-Kalender. Siehe
``caldav_calendar.EXCLUDED_CALENDAR_IDS`` zum Doppelungsschutz.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from elder_berry.tools.contact_store import Contact, ContactStore


def _birthday_in_year(mm_dd: str, year: int) -> date | None:
    """Geburtstag ``MM-DD`` im Jahr ``year``; 29.02. in Nicht-Schaltjahren -> 01.03."""
    try:
        return date.fromisoformat(f"{year}-{mm_dd}")
    except ValueError:
        return date(year, 3, 1) if mm_dd == "02-29" else None


def next_birthday(contact: Contact, today: date) -> date | None:
    """Naechstes Geburtstagsdatum ab ``today`` (heute eingeschlossen).

    Das Folgejahr wird aus dem ORIGINAL-Monat/Tag neu gebildet, nicht aus
    dem schon verschobenen Datum: ein 29.02. ist im Schaltjahr wieder der
    29.02., nicht der 01.03. des Vorjahres (PR #426, Codex P2).
    """
    if not contact.birthday:
        return None
    mm_dd = contact.birthday[-5:]
    upcoming = _birthday_in_year(mm_dd, today.year)
    if upcoming is not None and upcoming < today:
        upcoming = _birthday_in_year(mm_dd, today.year + 1)
    return upcoming


def days_until_birthday(contact: Contact, today: date) -> int:
    """Tage bis zum naechsten Geburtstag (0 = heute oder unbekannt)."""
    upcoming = next_birthday(contact, today)
    return (upcoming - today).days if upcoming else 0


def format_birthday_entry(
    contact: Contact, today: date, occurrence: date | None = None
) -> str:
    """Formatiert "Name (wird N) [Gruppe]", Alter zum naechsten Geburtstag.

    ``occurrence`` waehlt ein bestimmtes Geburtstagsdatum (z.B. das im
    abgefragten Zeitraum, PR #429); ohne es gilt der naechste ab ``today``.
    Ohne Geburtsjahr (``0000-MM-DD``) entfaellt die Altersangabe.
    """
    parts = [contact.name]
    year_text = contact.birthday[:4] if contact.birthday else ""
    # Ohne gueltiges Geburtsjahr (leer, "0000", kaputt) keine Altersangabe.
    if year_text.isdigit() and year_text != "0000":
        birth_year = int(year_text)
        upcoming = occurrence or next_birthday(contact, today)
        year = upcoming.year if upcoming else today.year
        parts.append(f"(wird {year - birth_year})")
    if contact.categories:
        cats = contact.get_categories_list()
        if cats:
            parts.append(f"[{cats[0]}]")
    return " ".join(parts)


def when_text(days: int) -> str:
    """Relativer Zeitpunkt: heute / morgen / in N Tagen."""
    if days <= 0:
        return "heute"
    if days == 1:
        return "morgen"
    return f"in {days} Tagen"


def birthday_lines(
    store: ContactStore,
    user_id: str,
    start: date,
    days: int,
    today: date,
) -> list[str]:
    """Zeilen "Name (wird N) – morgen" fuer Geburtstage in [start, start+days).

    ``today`` ist der Bezugspunkt fuer heute/morgen/in N Tagen (bei der
    Liste "Termine morgen" ist ``start`` = morgen, ``today`` = heute).
    Alter und Abstand beziehen sich auf das Vorkommen im Zeitraum (erstes
    ab ``start``), nicht auf den naechsten Geburtstag ab heute (PR #429).
    """
    contacts = store.get_upcoming_birthdays(user_id, days=days, today=start)
    lines = []
    for c in contacts:
        occurrence = next_birthday(c, start)
        days_left = (occurrence - today).days if occurrence else 0
        lines.append(
            f"{format_birthday_entry(c, today, occurrence)} – {when_text(days_left)}"
        )
    return lines
