"""TowerLLMClient – Chat-Fallback über den Laptop-Tower (B3 a2, #1881 T2).

Der Rootserver hat kein Chat-Modell (das Server-Ollama ist ein reiner
Embedding-Dienst). Läuft der Tower, liefert dessen lokales Ollama über den
Token-geschützten TowerServer-Endpunkt ``/llm/chat`` die Antwort.

Zugang ausschließlich über den vorhandenen TowerAgent (Host, Token). ``llm``
importiert ``core`` nicht (Import-Richtung ``core -> llm``) – der Agent kommt
als strukturelles :class:`TowerLLMAccess` per Konstruktor.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Literal, Protocol

from .base import LLMClient
from .ollama_client import DEFAULT_MODEL, model_names_match

logger = logging.getLogger(__name__)

ProbeStatus = Literal["ok", "offline", "model_missing"]


class TowerLLMAccess(Protocol):
    """Strukturelles Subset von ``core.tower_agent.TowerAgent``."""

    @property
    def host(self) -> str:
        """Tower-Host:Port."""

    def llm_models(self) -> dict[str, Any]:
        """``GET /llm/models`` (wirft bei Verbindungs-/HTTP-Fehlern)."""

    def llm_chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``POST /llm/chat`` (wirft bei Verbindungs-/HTTP-Fehlern)."""


class TowerLLMClient(LLMClient):
    """LLM-Backend „lokales Modell auf dem Tower“.

    Args:
        tower_agent: Zugang zum TowerServer (TowerAgent).
        model: Erwartetes Chat-Modell; muss dem Tower-Modell entsprechen
            (Server-Einstellung ``llm_fallback_model``).
    """

    name = "tower"

    def __init__(self, tower_agent: TowerLLMAccess, model: str = DEFAULT_MODEL) -> None:
        self._agent = tower_agent
        self.model = model

    def probe_status(self) -> ProbeStatus:
        """``ok`` nur, wenn der Tower antwortet, sein Chat-Modell dem
        erwarteten entspricht UND lokal vorhanden ist (B1-Semantik)."""
        try:
            data = self._agent.llm_models()
        except Exception as exc:  # noqa: BLE001 -- jeder Fehler: Tower nicht nutzbar
            logger.debug("Tower-LLM-Probe: nicht erreichbar (%s)", type(exc).__name__)
            return "offline"
        chat_model = data.get("chat_model")
        models = data.get("models")
        if not isinstance(chat_model, str) or not isinstance(models, list):
            return "offline"
        if not model_names_match(chat_model, self.model):
            logger.info(
                "Tower-LLM: Tower bietet %s an, erwartet %s", chat_model, self.model
            )
            return "model_missing"
        if not any(
            isinstance(m, str) and model_names_match(m, self.model) for m in models
        ):
            return "model_missing"
        return "ok"

    def is_available(self) -> bool:
        return self.probe_status() == "ok"

    def model_available(self) -> bool:
        """B1-Probe (``LLMRouter.fallback_model_available``)."""
        return self.probe_status() == "ok"

    def generate(self, prompt: str, system: str = "") -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        started = time.monotonic()
        try:
            data = self._agent.llm_chat(self.model, messages)
        except Exception as exc:  # noqa: BLE001 -- Backend-Grenze, Router entscheidet
            raise RuntimeError(f"Tower-LLM fehlgeschlagen: {exc}") from exc
        content = data.get("content")
        if not isinstance(content, str):
            raise RuntimeError("Tower-LLM: ungültige Antwort (kein 'content')")
        tokens = data.get("eval_count")
        # T6: Herkunft der Antwort für die Live-Abnahme belegbar (nie Inhalte).
        logger.info(
            "LLM-Fallback: Backend tower, Modell %s, %.1f s, %s Tokens",
            self.model,
            time.monotonic() - started,
            tokens if isinstance(tokens, int) else "?",
        )
        return content
