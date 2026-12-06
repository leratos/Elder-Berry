"""Secret-Redaktion fuer Log-Ausgaben (#1513, #1518 Teil B).

Zweite Verteidigungslinie hinter dem zentralen WARNING-Level fuer
``httpx``/``httpcore`` (scripts/start_saleria.py). Die Legacy-APIs von
Google (Directions, Geocoding) verlangen den API-Key als Query-Parameter.
``httpx.HTTPStatusError`` enthaelt die volle URL und landet auf
WARNING/ERROR -- also trotz Level-Anhebung im Log und ueber den
``ErrorCollectorHandler`` ggf. in Matrix.

``LogRedactor.redact`` maskiert in einem fertigen Text die Werte von
Query- und Key-Value-Paaren mit sensiblen Namen sowie ``Bearer <token>``.
``RedactingFormatter`` wendet das auf die FERTIG formatierte Ausgabe an,
also inklusive Traceback (``exc_text``) und ``stack_info``.

Bewusst nicht abgedeckt: URL-kodierte Paare (``key%3D...``) und Secrets
unter anderen Parameternamen (``sig=``, ``signature=``). Eine Erweiterung
gehoert in ``SECRET_PARAM_NAMES``.
"""

from __future__ import annotations

import logging
import re

REDACTED = "***"

SECRET_PARAM_NAMES: tuple[str, ...] = (
    "key",
    "api_key",
    "apikey",
    "token",
    "access_token",
    "client_secret",
    "password",
)
"""Parameternamen, deren Wert maskiert wird (case-insensitiv, ganzes Wort)."""

# Name als ganzes Wort: kein Buchstabe/Ziffer/Unterstrich davor
# ("monkey=" bleibt), direkt gefolgt von optionalem Quote und ``=``/``:``
# ("keyboard=" bleibt). Laengere Namen zuerst, damit "api_key" nicht als
# "key" mit Praefix gelesen wird (der Lookbehind verhindert das ohnehin,
# die Reihenfolge haelt die Alternation eindeutig).
_NAMES_ALTERNATION = "|".join(
    re.escape(name) for name in sorted(SECRET_PARAM_NAMES, key=len, reverse=True)
)

SECRET_PAIR_PATTERN = re.compile(
    rf"(?<![A-Za-z0-9_])(?P<name>{_NAMES_ALTERNATION})"
    r"(?P<sep>[\"']?\s*[=:]\s*)"
    r"(?:"
    # Gequotet und geschlossen: bis zum passenden Quote, Escapes erlaubt,
    # Leerzeichen/&/; gehoeren zum Wert ("correct horse battery staple").
    r"(?P<quote>[\"'])(?:\\.|(?!(?P=quote))[^\\\r\n])*(?P=quote)"
    # Gequotet, aber auf der Zeile nicht geschlossen (z.B. gekuerzter Text):
    # Rest der Zeile maskieren -- lieber zu viel als ein halbes Secret.
    r"|(?P<open>[\"'])[^\r\n]*"
    # Ungequotet: Query-/Header-Form, endet an Trennzeichen.
    r"|[^\s&\"',;)}\]>]+"
    r")",
    re.IGNORECASE,
)
"""Key-Value-Paar mit sensiblem Namen: Query (``&key=X``), Header-artig
(``api_key: X``), JSON/Repr (``"token": "X"``, auch mit Leerzeichen im Wert)."""


def _mask_pair(match: re.Match[str]) -> str:
    """Ersetzt den Wert eines Treffers von ``SECRET_PAIR_PATTERN`` durch ``***``;
    Quotes bleiben stehen, damit JSON/Repr lesbar bleibt."""
    quote = match.group("quote") or match.group("open") or ""
    closing = match.group("quote") or ""
    return f"{match.group('name')}{match.group('sep')}{quote}{REDACTED}{closing}"


BEARER_PATTERN = re.compile(
    r"(?P<prefix>\bBearer\s+)(?P<value>[A-Za-z0-9\-._~+/]+=*)",
    re.IGNORECASE,
)
"""``Bearer <token>`` (z.B. aus einem geloggten Authorization-Header)."""


class LogRedactor:
    """Maskiert Secret-Werte in fertig formatiertem Text.

    Zustandslos (``redact`` ist statisch), damit Formatter,
    ``ErrorCollectorHandler`` und Nutzertext-Pfade dieselbe Regel nutzen.
    """

    @staticmethod
    def redact(text: str) -> str:
        """Liefert ``text`` mit maskierten Secret-Werten.

        Idempotent: ``key=***`` bleibt ``key=***``. Text ohne Treffer kommt
        inhaltlich unveraendert zurueck.
        """
        if not text:
            return text
        redacted = SECRET_PAIR_PATTERN.sub(_mask_pair, text)
        return BEARER_PATTERN.sub(lambda m: f"{m.group('prefix')}{REDACTED}", redacted)


class RedactingFormatter(logging.Formatter):
    """``logging.Formatter``, der die fertige Ausgabe durch ``LogRedactor`` schickt.

    Greift nach ``Formatter.format`` -- damit sind Message, ``exc_text``
    (Traceback inkl. Exception-Text mit URL) und ``stack_info`` abgedeckt.
    Einbindung per dictConfig: ``{"class": "elder_berry.core.log_redaction.
    RedactingFormatter", "format": ..., "datefmt": ...}``.
    """

    def format(self, record: logging.LogRecord) -> str:
        return LogRedactor.redact(super().format(record))
