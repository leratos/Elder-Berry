"""Anthropic-Client – Claude als primäres LLM-Backend (Modell: siehe anthropic_model)."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv

from .anthropic_model import (
    EFFORT_DEFAULT,
    MAX_TOKENS_DESCRIBE_IMAGE,
    MAX_TOKENS_GENERATE,
    MAX_TOKENS_TOOL_CALL,
    build_output_config,
    resolve_anthropic_model,
)
from .base import LLMClient

load_dotenv()

logger = logging.getLogger(__name__)

# Beta-Header und Tool-Version für Computer-Use. Gilt nur für das gepinnte
# COMPUTER_USE_MODEL (anthropic_model.py); 5.x-Modelle brauchen
# computer_toolset_20260801 (E4, Journal elder-berry#1505).
COMPUTER_USE_BETA = "computer-use-2025-11-24"
COMPUTER_USE_TOOL_VERSION = "computer_20251124"

# Lazy-Import: anthropic wird erst bei erster Nutzung benötigt
try:
    import anthropic as _anthropic

    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _anthropic = None  # type: ignore[assignment]
    _ANTHROPIC_AVAILABLE = False


@dataclass(frozen=True)
class ComputerUseAction:
    """Strukturierte Aktion aus der Computer-Use-API-Antwort."""

    action: str
    coordinate: tuple[int, int] | None = None
    text: str | None = None
    scroll_direction: str | None = None
    scroll_amount: int | None = None
    tool_use_id: str = ""


class AnthropicClient(LLMClient):
    """
    LLM-Client für die Anthropic API (Claude).

    Primäres Backend des LLMRouter – höchste Antwortqualität für
    Charakter-Konsistenz, JSON-Aktionsparsen und RAG-Kontext-Verarbeitung.

    Unterstützt auch Computer Use (Vision + Tool) über die Beta-API.

    Modell: explizites ``model``-Argument > ANTHROPIC_MODEL > Default
    (zentrale Auflösung in ``anthropic_model.py``).

    Benötigt: ANTHROPIC_API_KEY (Umgebungsvariable oder .env)
              anthropic-Paket: pip install anthropic (oder pip install -e .[remote])
    """

    name = "anthropic"

    def __init__(self, model: str | None = None) -> None:
        self.model = resolve_anthropic_model(model)
        self._api_key: str | None = os.environ.get("ANTHROPIC_API_KEY")
        self._client = None

    def _get_client(self):
        """Gibt den Anthropic-SDK-Client zurück (Lazy-Init)."""
        if not _ANTHROPIC_AVAILABLE:
            raise RuntimeError(
                "anthropic-Paket nicht installiert. "
                "Installiere es mit: pip install anthropic"
            )
        if self._client is None:
            self._client = _anthropic.Anthropic(api_key=self._api_key)
        return self._client

    def _check_available(self) -> None:
        """Prüft ob API-Key und Paket verfügbar sind."""
        if not self._api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY nicht gesetzt. "
                "Setze ihn in .env oder als Umgebungsvariable."
            )
        if not _ANTHROPIC_AVAILABLE:
            raise RuntimeError(
                "anthropic-Paket nicht installiert. "
                "Installiere es mit: pip install anthropic"
            )

    def is_available(self) -> bool:
        """Verfügbar wenn ANTHROPIC_API_KEY gesetzt ist."""
        return bool(self._api_key)

    def generate(self, prompt: str, system: str = "") -> str:
        """
        Sendet einen Prompt an Claude und gibt die Antwort zurück.

        Args:
            prompt: Der Benutzer-Prompt.
            system: Optionaler System-Prompt.

        Returns:
            Antwort-Text von Claude.

        Raises:
            RuntimeError: Wenn API-Key fehlt, Paket fehlt oder API-Fehler auftritt.
        """
        self._check_available()

        kwargs: dict = {
            "model": self.model,
            "max_tokens": MAX_TOKENS_GENERATE,
            "messages": [{"role": "user", "content": prompt}],
        }
        output_config = build_output_config(self.model, EFFORT_DEFAULT)
        if output_config:
            kwargs["output_config"] = output_config
        if system:
            kwargs["system"] = system

        try:
            msg = self._get_client().messages.create(**kwargs)
        except _anthropic.APIStatusError as e:
            raise RuntimeError(
                f"Anthropic API-Fehler: {e.status_code} – {e.message}"
            ) from e
        except _anthropic.APIConnectionError as e:
            raise RuntimeError(f"Anthropic nicht erreichbar: {e}") from e
        except _anthropic.RateLimitError as e:
            raise RuntimeError(f"Anthropic Rate-Limit erreicht: {e}") from e
        return self._extract_text(msg, "generate")

    def tool_call(
        self,
        prompt: str,
        tool: dict,
        system: str = "",
        max_tokens: int = MAX_TOKENS_TOOL_CALL,
    ) -> dict:
        """Liefert ein schemagetreues JSON-Objekt zum ``input_schema`` des Tools.

        Phase 92: vom RouteIntentParser (und NearbyIntentParser) genutzt,
        um Freitext in ein strukturiertes Schema zu zwingen. Bewusst
        generisch -- jeder Caller, der eine schema-getreue Antwort braucht,
        uebergibt eine Tool-Definition und bekommt das geparste Dict.

        E3 (Journal elder-berry#1503 Entscheidung 1, #1506): Intern
        Structured Outputs (``output_config.format`` = json_schema mit
        ``tool["input_schema"]``) statt erzwungenem ``tool_choice`` -- die
        5.x-Modelle lehnen ``tool_choice`` type=tool mit 400 ab. Es wird
        KEIN ``tools``/``tool_choice`` mehr gesendet. Die ``description``
        des Tools (Extraktionshinweise) haengt an den System-Prompt, damit
        sie dem Modell weiterhin vorliegt.

        Args:
            prompt: User-Prompt.
            tool: Tool-Definition (Dict mit ``name``, ``description``,
                ``input_schema``). Das Schema muss die Structured-Output-
                Regeln erfuellen (u.a. ``additionalProperties: false`` auf
                allen Objekt-Ebenen).
            system: Optionaler System-Prompt.
            max_tokens: Cap inkl. Thinking-Tokens (Default
                ``MAX_TOKENS_TOOL_CALL``).

        Returns:
            Das aus den Text-Bloecken geparste JSON-Objekt.

        Raises:
            RuntimeError: Bei API-Fehlern, fehlendem Text, ungueltigem JSON
                oder wenn das JSON kein Objekt ist.
        """
        self._check_available()

        description = str(tool.get("description") or "").strip()
        system_parts = [part for part in (system.strip(), description) if part]

        kwargs: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": build_output_config(
                self.model,
                EFFORT_DEFAULT,
                {"type": "json_schema", "schema": tool["input_schema"]},
            ),
        }
        if system_parts:
            kwargs["system"] = "\n\n".join(system_parts)

        try:
            msg = self._get_client().messages.create(**kwargs)
        except _anthropic.APIStatusError as e:
            raise RuntimeError(
                f"Anthropic API-Fehler: {e.status_code} – {e.message}"
            ) from e
        except _anthropic.APIConnectionError as e:
            raise RuntimeError(f"Anthropic nicht erreichbar: {e}") from e
        except _anthropic.RateLimitError as e:
            raise RuntimeError(f"Anthropic Rate-Limit erreicht: {e}") from e

        text = self._extract_text(msg, "tool_call")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"Anthropic-Antwort fuer '{tool['name']}' ist kein gueltiges JSON "
                f"(stop_reason={getattr(msg, 'stop_reason', None)})"
            ) from e
        if not isinstance(data, dict):
            raise RuntimeError(
                f"Anthropic-Antwort fuer '{tool['name']}' ist kein JSON-Objekt"
            )
        return data

    def describe_image(
        self,
        image_base64: str,
        prompt: str = "Beschreibe was du auf diesem Bild siehst.",
        system: str = "",
        media_type: str = "image/jpeg",
    ) -> str:
        """Analysiert ein Bild per Claude Vision API.

        Nutzt die Standard Messages API (kein Beta nötig).

        Args:
            image_base64: Base64-kodiertes Bild.
            prompt: Frage/Anweisung zum Bild.
            system: Optionaler System-Prompt.
            media_type: MIME-Type (default: image/jpeg).

        Returns:
            Textuelle Beschreibung des Bildes.

        Raises:
            RuntimeError: Bei API-Fehlern.
        """
        self._check_available()

        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": image_base64,
                        },
                    },
                    {
                        "type": "text",
                        "text": prompt,
                    },
                ],
            }
        ]

        kwargs: dict = {
            "model": self.model,
            "max_tokens": MAX_TOKENS_DESCRIBE_IMAGE,
            "messages": messages,
        }
        output_config = build_output_config(self.model, EFFORT_DEFAULT)
        if output_config:
            kwargs["output_config"] = output_config
        if system:
            kwargs["system"] = system

        try:
            msg = self._get_client().messages.create(**kwargs)
        except _anthropic.APIStatusError as e:
            raise RuntimeError(
                f"Anthropic API-Fehler: {e.status_code} – {e.message}"
            ) from e
        except _anthropic.APIConnectionError as e:
            raise RuntimeError(f"Anthropic nicht erreichbar: {e}") from e
        except _anthropic.RateLimitError as e:
            raise RuntimeError(f"Anthropic Rate-Limit erreicht: {e}") from e
        return self._extract_text(msg, "describe_image")

    @staticmethod
    def _extract_text(msg: Any, path: str) -> str:
        """Verkettet alle ``text``-Blöcke der Antwort.

        Thinking-Blöcke (5.x-Modelle) und andere Blocktypen werden
        übersprungen. Bei ``stop_reason == "max_tokens"`` wird gewarnt
        (ohne Prompt-Inhalt).

        Raises:
            RuntimeError: Wenn die Antwort keinen Text enthält. Der
                LLMRouter fällt dann auf das nächste Backend zurück.
        """
        stop_reason = getattr(msg, "stop_reason", None)
        if stop_reason == "max_tokens":
            logger.warning("Anthropic %s: Antwort bei max_tokens abgeschnitten", path)
        text = "".join(
            getattr(block, "text", "")
            for block in getattr(msg, "content", None) or []
            if getattr(block, "type", None) == "text"
        )
        if not text:
            raise RuntimeError(
                f"Anthropic-Antwort ohne Text-Block ({path}, stop_reason={stop_reason})"
            )
        return text

    def computer_use(
        self,
        screenshot_base64: str,
        instruction: str,
        display_width: int,
        display_height: int,
        system: str = "",
    ) -> ComputerUseAction:
        """
        Sendet einen Screenshot + Anweisung an Claude und erhält eine
        strukturierte Computer-Use-Aktion zurück.

        Nutzt die Beta-API mit computer_20251124 Tool-Definition.

        Args:
            screenshot_base64: Base64-kodierter Screenshot (PNG).
            instruction: Was der User auf dem Bildschirm tun möchte.
            display_width: Breite des Screenshots in Pixeln.
            display_height: Höhe des Screenshots in Pixeln.
            system: Optionaler System-Prompt.

        Returns:
            ComputerUseAction mit action, coordinate, text etc.

        Raises:
            RuntimeError: Bei API-Fehlern oder unerwartetem Antwortformat.
        """
        self._check_available()

        tools = [
            {
                "type": COMPUTER_USE_TOOL_VERSION,
                "name": "computer",
                "display_width_px": display_width,
                "display_height_px": display_height,
            }
        ]

        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": screenshot_base64,
                        },
                    },
                    {
                        "type": "text",
                        "text": instruction,
                    },
                ],
            }
        ]

        kwargs: dict = {
            "model": self.model,
            "max_tokens": 1024,
            "tools": tools,
            "messages": messages,
            "betas": [COMPUTER_USE_BETA],
        }
        if system:
            kwargs["system"] = system

        try:
            response = self._get_client().beta.messages.create(**kwargs)
        except _anthropic.APIStatusError as e:
            raise RuntimeError(
                f"Anthropic API-Fehler: {e.status_code} – {e.message}"
            ) from e
        except _anthropic.APIConnectionError as e:
            raise RuntimeError(f"Anthropic nicht erreichbar: {e}") from e
        except _anthropic.RateLimitError as e:
            raise RuntimeError(f"Anthropic Rate-Limit erreicht: {e}") from e

        return self._parse_computer_use_response(response)

    @staticmethod
    def _parse_computer_use_response(response) -> ComputerUseAction:
        """Extrahiert die Computer-Use-Aktion aus der API-Antwort."""
        for block in response.content:
            if block.type == "tool_use" and block.name == "computer":
                inp = block.input
                coord = inp.get("coordinate")
                return ComputerUseAction(
                    action=inp["action"],
                    coordinate=tuple(coord) if coord else None,
                    text=inp.get("text"),
                    scroll_direction=inp.get("scroll_direction"),
                    scroll_amount=inp.get("scroll_amount"),
                    tool_use_id=block.id,
                )

        # Kein Tool-Use-Block → Claude hat nur Text geantwortet
        text_parts = []
        for block in response.content:
            if hasattr(block, "text"):
                text_parts.append(block.text)
        text_response = " ".join(text_parts) if text_parts else "Keine Aktion erkannt."
        raise RuntimeError(
            f"Computer Use: Keine Aktion in der Antwort. Claude sagt: {text_response}"
        )
