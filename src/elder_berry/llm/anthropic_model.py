"""Zentrale Auflösung des Anthropic-Modellnamens (Journal elder-berry#1500/#1503).

Einzige Stelle im Produktivcode, an der Anthropic-Modell-IDs stehen.
``AnthropicClient``, ``ClaudeAgent`` und der Setup-Wizard-Verbindungstest
lösen ihr Modell hierüber auf. Hier liegen auch die effort- und
max_tokens-Werte pro Pfad (E3, Journal elder-berry#1503 Entscheidung 2).

Reihenfolge:
    1. explizites Argument (``model=...``)
    2. Umgebungsvariable ``ANTHROPIC_MODEL`` (auf dem Rootserver per
       systemd-Drop-in, lokal per ``.env``)
    3. ``DEFAULT_ANTHROPIC_MODEL``

Jede Kombination (Modell, Quelle) wird einmal pro Prozess auf INFO
geloggt: "Anthropic-Modell: <name> (Quelle: argument|env|default)".
"""

from __future__ import annotations

import logging
import os
import threading

logger = logging.getLogger(__name__)

#: Name der Umgebungsvariable für die Modellwahl.
ANTHROPIC_MODEL_ENV = "ANTHROPIC_MODEL"

#: Default, wenn weder Argument noch ``ANTHROPIC_MODEL`` gesetzt ist.
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"

#: Computer-Use bleibt fest auf diesem Modell (unabhängig von
#: ``ANTHROPIC_MODEL``): Die 5.x-Modelle akzeptieren den Tooltyp
#: ``computer_20251124`` nicht mehr. Migration auf
#: ``computer_toolset_20260801`` = E4 (Journal elder-berry#1505).
COMPUTER_USE_MODEL = "claude-sonnet-4-6"

SOURCE_ARGUMENT = "argument"
SOURCE_ENV = "env"
SOURCE_DEFAULT = "default"

# --- effort (output_config.effort) ------------------------------------------
# Wird modellunabhängig gesendet; auch Sonnet 4.6 akzeptiert es (M3/T4,
# Journal elder-berry#1506). Computer-Use sendet KEIN effort (bis E4).
#: generate (Chat, Rezept, DocumentClassifier, ...), describe_image, tool_call.
EFFORT_DEFAULT = "low"
#: ClaudeAgent (Projekt-Agent mit Whitelist-Aktionen).
EFFORT_CLAUDE_AGENT = "medium"

# --- max_tokens -------------------------------------------------------------
# Thinking-Tokens zählen mit (5.x-Modelle denken adaptiv). Abgerechnet wird
# nur der Verbrauch; Latenz steuert effort, nicht das Limit.
MAX_TOKENS_GENERATE = 8192
MAX_TOKENS_TOOL_CALL = 4096
MAX_TOKENS_DESCRIBE_IMAGE = 4096
MAX_TOKENS_CLAUDE_AGENT = 4096

_logged: set[tuple[str, str]] = set()
_lock = threading.Lock()


def resolve_anthropic_model_with_source(explicit: str | None = None) -> tuple[str, str]:
    """Löst den Modellnamen auf und liefert ``(modell, quelle)``.

    Args:
        explicit: Explizit übergebenes Modell; leere Strings zählen als
            nicht gesetzt.

    Returns:
        Tupel aus Modell-ID und Quelle (``argument``, ``env`` oder ``default``).
    """
    if explicit and explicit.strip():
        model, source = explicit.strip(), SOURCE_ARGUMENT
    else:
        env_value = os.environ.get(ANTHROPIC_MODEL_ENV, "").strip()
        if env_value:
            model, source = env_value, SOURCE_ENV
        else:
            model, source = DEFAULT_ANTHROPIC_MODEL, SOURCE_DEFAULT
    _log_once(model, source)
    return model, source


def resolve_anthropic_model(explicit: str | None = None) -> str:
    """Löst den Modellnamen auf (Argument > ``ANTHROPIC_MODEL`` > Default)."""
    return resolve_anthropic_model_with_source(explicit)[0]


def _log_once(model: str, source: str) -> None:
    """Loggt jede (Modell, Quelle)-Kombination genau einmal pro Prozess."""
    with _lock:
        first_log = (model, source) not in _logged
        _logged.add((model, source))
    if first_log:
        logger.info("Anthropic-Modell: %s (Quelle: %s)", model, source)


def reset_resolution_log() -> None:
    """Setzt das Einmal-Logging zurück (nur für Tests)."""
    with _lock:
        _logged.clear()
