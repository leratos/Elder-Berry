"""Tests fuer core/log_redaction.py + Verdrahtung (#1513, #1518 Teil B).

Abgedeckt: Redaktionsregel (Query, Key-Value, Bearer, Wortgrenzen),
RedactingFormatter inkl. Traceback, ErrorCollector-Matrix-Alert,
user_friendly_error, log-Command und die zentrale Logging-Konfiguration
(HTTP-Client-Logger auf WARNING, auch bei Root=DEBUG; #1538: httpx2,
httpcore2, urllib3, urllib3_future).
"""

from __future__ import annotations

import copy
import logging
import logging.config
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from elder_berry.comms.commands.base import user_friendly_error
from elder_berry.comms.commands.log_commands import LogCommandHandler
from elder_berry.core.error_collector import ErrorCollectorHandler
from elder_berry.core.log_redaction import (
    REDACTED,
    LogRedactor,
    RedactingFormatter,
)

_PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

_FAKE_KEY = "AIzaTEST1234567890abcdef"
_MAPS_URL = (
    "https://maps.googleapis.com/maps/api/directions/json"
    f"?origin=X&destination=Y&key={_FAKE_KEY}&language=de"
)


def _status_error(url: str = _MAPS_URL, status: int = 400) -> httpx.HTTPStatusError:
    """Echte HTTPStatusError wie von ``resp.raise_for_status()``."""
    request = httpx.Request("GET", url)
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(
        f"Client error '{status} Bad Request' for url '{url}'",
        request=request,
        response=response,
    )


class _ListHandler(logging.Handler):
    """Sammelt formatierte Records fuer Assertions."""

    def __init__(self, formatter: logging.Formatter | None = None) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []
        if formatter is not None:
            self.setFormatter(formatter)

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


# ===========================================================================
# LogRedactor.redact
# ===========================================================================


class TestRedactRule:
    def test_query_key_masked_neighbours_kept(self) -> None:
        line = f"GET https://x/json?origin=X&key={_FAKE_KEY}&language=de"
        out = LogRedactor.redact(line)
        assert _FAKE_KEY not in out
        assert "key=***" in out
        assert "origin=X" in out
        assert "&language=de" in out

    @pytest.mark.parametrize(
        "name",
        [
            "key",
            "api_key",
            "apikey",
            "token",
            "access_token",
            "client_secret",
            "password",
        ],
    )
    def test_all_secret_names(self, name: str) -> None:
        out = LogRedactor.redact(f"a=1&{name}=geheim123&b=2")
        assert out == f"a=1&{name}={REDACTED}&b=2"

    def test_case_insensitive_name_kept_verbatim(self) -> None:
        assert LogRedactor.redact("API_KEY=geheim") == "API_KEY=***"
        assert LogRedactor.redact("Password: hunter2") == "Password: ***"

    @pytest.mark.parametrize(
        "text",
        [
            "keyboard=de-latin1",
            "monkey=banana",
            "hotkey=ctrl+s",
            "tokens_used=1234",
            "passwords_checked=3",
        ],
    )
    def test_word_boundary_not_masked(self, text: str) -> None:
        assert LogRedactor.redact(text) == text

    def test_plain_text_unchanged(self) -> None:
        text = "Route geplant: 2 Zwischenstopps, Modus driving (Leipzig, 12 km)"
        assert LogRedactor.redact(text) == text

    def test_empty_string(self) -> None:
        assert LogRedactor.redact("") == ""

    def test_json_and_repr_forms(self) -> None:
        out = LogRedactor.redact(
            '{"access_token": "abc.def", "user": "lera"} {\'client_secret\': \'xyz\'}'
        )
        assert "abc.def" not in out
        assert "xyz" not in out
        assert '"access_token": "***"' in out
        assert "'client_secret': '***'" in out
        assert '"user": "lera"' in out

    # --- Codex-Review PR #422 (P2): gequotete Werte vollstaendig maskieren ---

    def test_quoted_value_with_spaces_fully_masked(self) -> None:
        out = LogRedactor.redact('{"password": "correct horse battery staple"}')
        assert out == '{"password": "***"}'

    def test_quoted_value_with_ampersand_fully_masked(self) -> None:
        assert LogRedactor.redact('password="abc&def" user=x') == (
            'password="***" user=x'
        )

    def test_quoted_value_with_semicolon_and_single_quotes(self) -> None:
        out = LogRedactor.redact("{'client_secret': 'a; b, c', 'n': 1}")
        assert out == "{'client_secret': '***', 'n': 1}"

    def test_quoted_value_with_escaped_quote(self) -> None:
        out = LogRedactor.redact(r'{"token": "ab\"cd ef", "next": "ok"}')
        assert out == '{"token": "***", "next": "ok"}'

    def test_empty_quoted_value(self) -> None:
        assert LogRedactor.redact('password=""') == 'password="***"'

    def test_unclosed_quote_masks_rest_of_line_only(self) -> None:
        out = LogRedactor.redact('password="abc def ghi\nnaechste Zeile')
        assert out == 'password="***\nnaechste Zeile'

    def test_quoted_masking_idempotent(self) -> None:
        once = LogRedactor.redact('{"password": "a b"} token="x')
        assert LogRedactor.redact(once) == once

    def test_bearer_token(self) -> None:
        out = LogRedactor.redact("Authorization: Bearer eyJhbGciOi.payload.sig==")
        assert out == "Authorization: Bearer ***"

    def test_idempotent(self) -> None:
        once = LogRedactor.redact(f"key={_FAKE_KEY}")
        assert LogRedactor.redact(once) == once == "key=***"

    def test_http_status_error_text(self) -> None:
        out = LogRedactor.redact(str(_status_error()))
        assert _FAKE_KEY not in out
        # URL strukturiert pruefen statt Host-Substring (CodeQL
        # py/incomplete-url-substring-sanitization, vgl. test_message_handlers).
        url_match = re.search(r"https?://[^\s']+", out)
        assert url_match is not None
        parsed = urlparse(url_match.group(0))
        assert parsed.hostname == "maps.googleapis.com"
        query = parse_qs(parsed.query)
        assert query["key"] == ["***"]
        assert query["origin"] == ["X"]
        assert query["language"] == ["de"]


# ===========================================================================
# RedactingFormatter
# ===========================================================================


class TestRedactingFormatter:
    def _logger(self, handler: logging.Handler) -> logging.Logger:
        log = logging.getLogger("test.log_redaction.formatter")
        log.handlers = [handler]
        log.setLevel(logging.DEBUG)
        log.propagate = False
        return log

    def test_message_args_masked(self) -> None:
        handler = _ListHandler(RedactingFormatter("%(levelname)s %(message)s"))
        log = self._logger(handler)
        log.warning("Request: %s", _MAPS_URL)
        assert len(handler.lines) == 1
        assert _FAKE_KEY not in handler.lines[0]
        assert "key=***" in handler.lines[0]
        assert "origin=X" in handler.lines[0]

    def test_traceback_masked(self) -> None:
        handler = _ListHandler(RedactingFormatter("%(message)s"))
        log = self._logger(handler)
        try:
            raise _status_error()
        except httpx.HTTPStatusError:
            log.exception("Route-API Fehler")
        out = handler.lines[0]
        assert "Traceback" in out
        assert "HTTPStatusError" in out
        assert _FAKE_KEY not in out
        assert "key=***" in out

    def test_plain_record_unchanged(self) -> None:
        handler = _ListHandler(RedactingFormatter("%(message)s"))
        log = self._logger(handler)
        log.info("Saleria gestartet")
        assert handler.lines == ["Saleria gestartet"]


# ===========================================================================
# Matrix-Alert-Pfad (ErrorCollectorHandler)
# ===========================================================================


class TestErrorCollectorAlertRedacted:
    def test_alert_text_masked(self) -> None:
        callback = MagicMock()
        collector = ErrorCollectorHandler(alert_callback=callback)
        log = logging.getLogger("test.log_redaction.alert")
        log.addHandler(collector)
        log.setLevel(logging.ERROR)
        log.propagate = False
        try:
            exc = _status_error()
            log.error("Route-API Fehler: %s", exc)
        finally:
            log.removeHandler(collector)
        callback.assert_called_once()
        sent = callback.call_args[0][0]
        assert _FAKE_KEY not in sent
        assert "key=***" in sent
        assert "Route-API Fehler" in sent

    def test_alert_without_secret_unchanged(self) -> None:
        callback = MagicMock()
        collector = ErrorCollectorHandler(alert_callback=callback)
        log = logging.getLogger("test.log_redaction.alert_plain")
        log.addHandler(collector)
        log.setLevel(logging.ERROR)
        log.propagate = False
        try:
            log.error("Kalender nicht erreichbar")
        finally:
            log.removeHandler(collector)
        assert callback.call_args[0][0].endswith("Kalender nicht erreichbar")


# ===========================================================================
# Nutzertext + log-Command (Matrix-Ausgaben ausserhalb von Logging)
# ===========================================================================


class TestUserVisiblePaths:
    def test_user_friendly_error_masks_url_key(self) -> None:
        # Kurze URL, damit der Key innerhalb des 117-Zeichen-Fallbacks liegt.
        url = f"https://maps.googleapis.com/x?key={_FAKE_KEY}"
        text = user_friendly_error(_status_error(url), "Routenberechnung")
        assert _FAKE_KEY not in text
        assert "key=***" in text

    def test_log_command_masks_legacy_lines(self, tmp_path: Path) -> None:
        (tmp_path / "elder_berry.log").write_text(
            "2026-12-01 14:00:00 [INFO] httpx: HTTP Request: GET "
            f'{_MAPS_URL} "HTTP/1.1 200 OK"\n'
            "2026-12-01 14:00:01 [INFO] saleria: ok\n",
            encoding="utf-8",
        )
        handler = LogCommandHandler(log_dir=tmp_path)
        result = handler.execute("log", "log 5")
        assert result.success
        assert _FAKE_KEY not in result.text
        assert "key=***" in result.text
        assert "saleria: ok" in result.text


# ===========================================================================
# Zentrale Logging-Konfiguration (scripts/start_saleria.py)
# ===========================================================================


#: Logger, die Request-URLs auf INFO (bzw. DEBUG) schreiben -- Inventur #1538.
_HTTP_CLIENT_LOGGERS = (
    "httpx",
    "httpcore",
    "httpx2",
    "httpcore2",
    "urllib3",
    "urllib3_future",
)


@pytest.fixture
def restore_http_loggers() -> Iterator[None]:
    """dictConfig setzt Logger-Level global -- danach zuruecksetzen."""
    names = _HTTP_CLIENT_LOGGERS
    saved = {n: logging.getLogger(n).level for n in names}
    root = logging.getLogger()
    root_level = root.level
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)
    root.setLevel(root_level)


class TestLoggingConfig:
    def test_formatters_are_redacting(self) -> None:
        from start_saleria import LOGGING_CONFIG

        cls = "elder_berry.core.log_redaction.RedactingFormatter"
        for name, fmt in LOGGING_CONFIG["formatters"].items():
            assert fmt.get("class") == cls, name

    def test_http_loggers_warning(self) -> None:
        from start_saleria import LOGGING_CONFIG

        for name in _HTTP_CLIENT_LOGGERS:
            assert LOGGING_CONFIG["loggers"][name]["level"] == "WARNING", name

    @pytest.mark.parametrize("root_level", [logging.INFO, logging.DEBUG])
    def test_httpx_info_not_emitted(
        self, restore_http_loggers: None, root_level: int
    ) -> None:
        """Nur die Logger-Sektion anwenden (keine Datei-Handler, kein
        ErrorCollector am Root) -- dann INFO von httpx pruefen. DEBUG
        simuliert ``--debug`` (setzt nur den Root)."""
        from start_saleria import LOGGING_CONFIG

        loggers = copy.deepcopy(LOGGING_CONFIG["loggers"])
        loggers.pop("elder_berry.security", None)
        logging.config.dictConfig(
            {"version": 1, "disable_existing_loggers": False, "loggers": loggers}
        )
        logging.getLogger().setLevel(root_level)

        capture = _ListHandler()
        root = logging.getLogger()
        root.addHandler(capture)
        try:
            logging.getLogger("httpx").info("HTTP Request: GET %s", _MAPS_URL)
            logging.getLogger("httpcore").info("connect_tcp.started")
            logging.getLogger("httpx").warning("httpx-Warnung bleibt sichtbar")
        finally:
            root.removeHandler(capture)
        assert capture.lines == ["httpx-Warnung bleibt sichtbar"]

    @pytest.mark.parametrize("root_level", [logging.INFO, logging.DEBUG])
    def test_httpx2_and_urllib3_info_not_emitted(
        self, restore_http_loggers: None, root_level: int
    ) -> None:
        """#1538: Anthropic-SDK 2.x loggt ueber httpx2; urllib3/urllib3_future
        loggen Redirects auf INFO und Requests auf DEBUG. Gepruefte Namen wie
        in den installierten Paketen (Kind-Logger erben das Level)."""
        from start_saleria import LOGGING_CONFIG

        loggers = copy.deepcopy(LOGGING_CONFIG["loggers"])
        loggers.pop("elder_berry.security", None)
        logging.config.dictConfig(
            {"version": 1, "disable_existing_loggers": False, "loggers": loggers}
        )
        logging.getLogger().setLevel(root_level)

        capture = _ListHandler()
        root = logging.getLogger()
        root.addHandler(capture)
        try:
            logging.getLogger("httpx2").info(
                'HTTP Request: POST %s "HTTP/1.1 200 OK"',
                "https://api.anthropic.com/v1/messages",
            )
            logging.getLogger("httpcore2.connection").debug("connect_tcp.started")
            logging.getLogger("urllib3.poolmanager").info(
                "Redirecting %s -> %s", _MAPS_URL, _MAPS_URL
            )
            logging.getLogger("urllib3.connectionpool").debug(
                '%s://%s:%s "%s %s %s"', "https", "x", 443, "GET", _MAPS_URL, "1.1"
            )
            logging.getLogger("urllib3_future.poolmanager").info(
                "Redirecting %s -> %s", _MAPS_URL, _MAPS_URL
            )
            logging.getLogger("httpx2").warning("httpx2-Warnung bleibt sichtbar")
        finally:
            root.removeHandler(capture)
        assert capture.lines == ["httpx2-Warnung bleibt sichtbar"]

    def test_formatter_class_loadable_via_dictconfig(self) -> None:
        """Der Klassenpfad in LOGGING_CONFIG muss per dictConfig aufloesbar sein."""
        from start_saleria import LOGGING_CONFIG

        handler_cfg = {
            "class": "logging.NullHandler",
            "formatter": "standard",
        }
        cfg = {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": copy.deepcopy(LOGGING_CONFIG["formatters"]),
            "handlers": {"probe": handler_cfg},
            "loggers": {"test.log_redaction.probe": {"handlers": ["probe"]}},
        }
        logging.config.dictConfig(cfg)
        probe = logging.getLogger("test.log_redaction.probe")
        try:
            assert isinstance(probe.handlers[0].formatter, RedactingFormatter)
        finally:
            probe.handlers.clear()
