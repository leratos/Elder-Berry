"""ParsedUpdate -- Ergebnis des Kontakt-Änderungsparsers (F16, #1790)."""

from __future__ import annotations

from dataclasses import dataclass

from elder_berry.tools.contact_change import ContactChange


@dataclass(frozen=True)
class ParsedUpdate:
    """Ergebnis des Parsers: wer, was -- oder ein Problem für die Rückfrage."""

    contact_id: int | None = None
    names: tuple[str, ...] = ()
    """Namens-Kandidaten in Suchreihenfolge (Genitiv: erst ohne, dann mit s)."""
    change: ContactChange | None = None
    problem: str = ""
    """Nicht leer = freundliche Rückfrage/Absage statt Änderung."""
    ask_full_sentence: bool = False
    """Wert fehlt ganz ("X ist umgezogen."): nur nachfragen, wenn es den
    Kontakt gibt -- sonst ist es ein Gesprächssatz (STOPP-5 S5-1b)."""
