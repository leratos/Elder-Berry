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


def next_birthday(contact: Contact, today: date) -> date | None:
    """Naechstes Geburtstagsdatum ab ``today`` (heute eingeschlossen)."""
    if not contact.birthday:
        return None
    mm_dd = contact.birthday[-5:]
    try:
        upcoming = date.fromisoformat(f"{today.year}-{mm_dd}")
    except ValueError:
        # 29.02. ausserhalb eines Schaltjahres -> 01.03.
        if mm_dd != "02-29":
            return None
        upcoming = date(today.year, 3, 1)
    if upcoming < today:
        try:
            upcoming = upcoming.replace(year=today.year + 1)
        except ValueError:
            upcoming = date(today.year + 1, 3, 1)
    return upcoming


def days_until_birthday(contact: Contact, today: date) -> int:
    """Tage bis zum naechsten Geburtstag (0 = heute oder unbekannt)."""
    upcoming = next_birthday(contact, today)
    return (upcoming - today).days if upcoming else 0


def format_birthday_entry(contact: Contact, today: date) -> str:
    """Formatiert "Name (wird N) [Gruppe]", Alter zum naechsten Geburtstag.

    Ohne Geburtsjahr (``0000-MM-DD``) entfaellt die Altersangabe.
    """
    parts = [contact.name]
    year_text = contact.birthday[:4] if contact.birthday else ""
    # Ohne gueltiges Geburtsjahr (leer, "0000", kaputt) keine Altersangabe.
    if year_text.isdigit() and year_text != "0000":
        birth_year = int(year_text)
        upcoming = next_birthday(contact, today)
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
    """
    contacts = store.get_upcoming_birthdays(user_id, days=days, today=start)
    return [
        f"{format_birthday_entry(c, today)} – "
        f"{when_text(days_until_birthday(c, today))}"
        for c in contacts
    ]
