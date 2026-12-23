"""Tower-LLM-Proxy – Chat-Fallback für den Rootserver (B3 a2, #1881 T1).

Zwei Endpunkte unter ``/llm``, geschützt durch dieselbe app-weite
``TowerTokenMiddleware`` wie alle Tower-Endpunkte (ohne Token 401):

* ``GET /llm/models`` – lokal vorhandene Modellnamen + konfiguriertes
  Chat-Modell.
* ``POST /llm/chat`` – Chat mit dem konfigurierten Modell. Weitergeleitet
  wird ausschließlich an Ollamas ``/api/chat`` auf 127.0.0.1:11434.

Bewusst NICHT durchgereicht: pull, delete, create, copy, push, embeddings,
generate (es gibt dafür keine Route -> 404). Felder per Whitelist, nur das
konfigurierte Modell (sonst 403), Body-Limit, 120 s Timeout, höchstens eine
gleichzeitige Generierung (sonst 429). Geloggt werden nur Modell, Dauer und
Tokenzahl – nie Token oder Prompt-Inhalte.

Konfiguration des Chat-Modells (Priorität): Env
``ELDER_BERRY_TOWER_LLM_MODEL`` -> SecretStore ``tower_llm_model`` ->
:data:`DEFAULT_LLM_MODEL`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from elder_berry.llm.ollama_client import (
    clean_model_name,
    listed_model_names,
    model_names_match,
)

logger = logging.getLogger(__name__)

DEFAULT_LLM_MODEL = "phi4:14b"
OLLAMA_LOCAL_URL = "http://127.0.0.1:11434"
MAX_BODY_BYTES = 512 * 1024
GENERATION_TIMEOUT = 120.0
TAGS_TIMEOUT = 3.0
MAX_NUM_CTX = 32768
#: #1889 F2: Ollama-Default (4096) kürzte den Saleria-Prompt (5840-7051 Tokens
#: gemessen) still auf 2050. 12288 = Prompt + Antwort mit Reserve (P0 #1890).
DEFAULT_NUM_CTX = 12288
MIN_NUM_CTX = 2048
#: Grobe Schätzung für die Kürzungswarnung: gemessen ~3,2 Zeichen/Token
#: (deutscher Saleria-Prompt); 3 ist bewusst konservativ.
CHARS_PER_TOKEN = 3
ANSWER_TOKEN_RESERVE = 512
ALLOWED_ROLES = frozenset({"system", "user", "assistant"})
ALLOWED_TOP_LEVEL = frozenset({"model", "messages", "options"})
MAX_MESSAGES = 64
INVALID_REQUEST_TEXT = (
    "Ungültige Anfrage: erlaubt sind model, messages (role/content) und "
    "options (temperature, num_ctx)."
)


class ChatRequestError(ValueError):
    """Ungültige Chat-Anfrage (Feld nicht erlaubt, falscher Typ …)."""


def load_llm_model() -> str:
    """Konfiguriertes Chat-Modell des Towers (Env -> SecretStore -> Default).

    Ungültige Namen (Zeichen/Länge) werden verworfen (WARNING ohne Wert).
    """
    raw_env = os.environ.get("ELDER_BERRY_TOWER_LLM_MODEL", "")
    env = clean_model_name(raw_env)
    if env:
        return env
    if raw_env.strip():
        logger.warning("ELDER_BERRY_TOWER_LLM_MODEL ungültig -- ignoriert")
    try:
        from elder_berry.core.secret_store import SecretStore

        stored_raw = SecretStore().get_or_none("tower_llm_model")
    except Exception as exc:  # noqa: BLE001 -- SecretStore optional
        logger.debug("SecretStore für tower_llm_model nicht verfügbar: %s", exc)
        stored_raw = None
    stored = clean_model_name(stored_raw)
    if stored:
        return stored
    if stored_raw:
        logger.warning("tower_llm_model im SecretStore ungültig -- ignoriert")
    return DEFAULT_LLM_MODEL


def _parse_num_ctx(raw: object) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        return None
    return value if MIN_NUM_CTX <= value <= MAX_NUM_CTX else None


def load_num_ctx() -> int:
    """Kontextlänge für Ollama (Env -> SecretStore -> Default), #1889 F2.

    Env ``ELDER_BERRY_TOWER_LLM_NUM_CTX`` -> SecretStore ``tower_llm_num_ctx``
    -> :data:`DEFAULT_NUM_CTX`. Gültig: 2048 bis 32768, sonst Default + WARNING.
    """
    raw_env = os.environ.get("ELDER_BERRY_TOWER_LLM_NUM_CTX", "")
    if raw_env.strip():
        value = _parse_num_ctx(raw_env)
        if value is not None:
            return value
        logger.warning(
            "ELDER_BERRY_TOWER_LLM_NUM_CTX ungültig -- Default %d", DEFAULT_NUM_CTX
        )
    try:
        from elder_berry.core.secret_store import SecretStore

        stored = SecretStore().get_or_none("tower_llm_num_ctx")
    except Exception as exc:  # noqa: BLE001 -- SecretStore optional
        logger.debug("SecretStore für tower_llm_num_ctx nicht verfügbar: %s", exc)
        stored = None
    if stored:
        value = _parse_num_ctx(stored)
        if value is not None:
            return value
        logger.warning("tower_llm_num_ctx ungültig -- Default %d", DEFAULT_NUM_CTX)
    return DEFAULT_NUM_CTX


def estimate_prompt_tokens(messages: list[dict[str, str]]) -> int:
    """Grobe Token-Schätzung (Zeichen/3 + kleiner Overhead je Nachricht)."""
    chars = sum(len(m["content"]) for m in messages)
    return chars // CHARS_PER_TOKEN + 4 * len(messages)


def validate_chat_request(payload: Any) -> dict[str, Any]:
    """Prüft die Anfrage gegen die Whitelist und baut den Ollama-Body.

    Raises:
        ChatRequestError: bei unbekannten Feldern oder falschen Typen.
    """
    if not isinstance(payload, dict):
        raise ChatRequestError("JSON-Objekt erwartet")
    unknown = set(payload) - ALLOWED_TOP_LEVEL
    if unknown:
        raise ChatRequestError(f"Nicht erlaubte Felder: {sorted(unknown)}")
    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ChatRequestError("'model' fehlt")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
        raise ChatRequestError("'messages' muss eine nicht-leere Liste sein")
    clean_messages: list[dict[str, str]] = []
    for msg in messages:
        if not isinstance(msg, dict) or set(msg) - {"role", "content"}:
            raise ChatRequestError("Nachricht nur mit 'role' und 'content'")
        role, content = msg.get("role"), msg.get("content")
        if role not in ALLOWED_ROLES or not isinstance(content, str):
            raise ChatRequestError("Ungültige Rolle oder Inhalt")
        clean_messages.append({"role": role, "content": content})
    body: dict[str, Any] = {
        "model": model.strip(),
        "messages": clean_messages,
        "stream": False,
    }
    options = payload.get("options")
    if options is not None:
        body["options"] = _validate_options(options)
    return body


def _validate_options(options: Any) -> dict[str, Any]:
    if not isinstance(options, dict) or set(options) - {"temperature", "num_ctx"}:
        raise ChatRequestError("Erlaubte Optionen: temperature, num_ctx")
    clean: dict[str, Any] = {}
    if "temperature" in options:
        temp = options["temperature"]
        if (
            isinstance(temp, bool)
            or not isinstance(temp, (int, float))
            or not 0 <= temp <= 2
        ):
            raise ChatRequestError("temperature muss zwischen 0 und 2 liegen")
        clean["temperature"] = float(temp)
    if "num_ctx" in options:
        ctx = options["num_ctx"]
        if (
            isinstance(ctx, bool)
            or not isinstance(ctx, int)
            or not 1 <= ctx <= MAX_NUM_CTX
        ):
            raise ChatRequestError(f"num_ctx muss zwischen 1 und {MAX_NUM_CTX} liegen")
        clean["num_ctx"] = ctx
    return clean


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def create_llm_router(
    *,
    model: str | None = None,
    ollama_url: str = OLLAMA_LOCAL_URL,
    generation_timeout: float = GENERATION_TIMEOUT,
    transport: httpx.AsyncBaseTransport | None = None,
    num_ctx: int | None = None,
) -> APIRouter:
    """Baut den ``/llm``-Router (DI für Tests: Modell, Ollama-URL, Timeout, Transport)."""
    router = APIRouter(prefix="/llm")
    resolved: dict[str, str] = {}
    resolved_ctx: dict[str, int] = {}

    def configured_num_ctx() -> int:
        if "ctx" not in resolved_ctx:
            resolved_ctx["ctx"] = _parse_num_ctx(num_ctx) or load_num_ctx()
        return resolved_ctx["ctx"]

    base = ollama_url.rstrip("/")
    busy = asyncio.Lock()

    def configured_model() -> str:
        # Lazy: Import von tower_server soll keinen SecretStore-Zugriff auslösen.
        if "model" not in resolved:
            resolved["model"] = clean_model_name(model) or load_llm_model()
        return resolved["model"]

    @router.get("/models")
    async def llm_models() -> JSONResponse:
        try:
            async with httpx.AsyncClient(
                timeout=TAGS_TIMEOUT, transport=transport
            ) as client:
                resp = await client.get(f"{base}/api/tags")
            resp.raise_for_status()
            names = listed_model_names(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "Tower-LLM: lokales Ollama nicht erreichbar (%s)", type(exc).__name__
            )
            return _error(503, "Lokales Ollama nicht erreichbar")
        return JSONResponse({"chat_model": configured_model(), "models": names})

    @router.post("/chat")
    async def llm_chat(request: Request) -> JSONResponse:
        declared = request.headers.get("content-length")
        if (
            declared is not None
            and declared.isdigit()
            and int(declared) > MAX_BODY_BYTES
        ):
            return _error(413, "Anfrage zu groß")
        # Codex PR #459: Limit auch ohne Content-Length (chunked) durchsetzen --
        # inkrementell lesen und abbrechen, statt erst alles zu puffern.
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                return _error(413, "Anfrage zu groß")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            body = validate_chat_request(json.loads(raw))
        except (ChatRequestError, ValueError):
            # Fester Text statt Exception-Inhalt (CodeQL py/stack-trace-exposure).
            return _error(422, INVALID_REQUEST_TEXT)
        configured = configured_model()
        if not model_names_match(body["model"], configured):
            return _error(403, "Modell nicht erlaubt")
        body["model"] = configured
        # #1889 F2: immer eine feste Kontextlänge (sonst Ollama-Default 4096 ->
        # stille Kürzung; wechselnde Werte -> Modell-Neuladen je Anfrage).
        options = body.setdefault("options", {})
        client_ctx = "num_ctx" in options
        ctx = options.setdefault("num_ctx", configured_num_ctx())
        # CodeQL py/log-injection (PR #460): den Client-Wert nie loggen, auch
        # wenn er als int validiert ist -- nur den eigenen Wert oder "Client".
        ctx_log = "Client" if client_ctx else str(configured_num_ctx())
        estimated = estimate_prompt_tokens(body["messages"])
        if estimated + ANSWER_TOKEN_RESERVE > ctx:
            logger.warning(
                "Tower-LLM: Prompt ~%d Tokens + %d Antwort > num_ctx %s -- "
                "Ollama kürzt den Prompt (tower_llm_num_ctx erhöhen)",
                estimated,
                ANSWER_TOKEN_RESERVE,
                ctx_log,
            )
        if busy.locked():
            return _error(429, "Tower-LLM ist mit einer anderen Anfrage beschäftigt")
        async with busy:
            started = time.monotonic()
            try:
                async with httpx.AsyncClient(
                    timeout=generation_timeout, transport=transport
                ) as client:
                    resp = await client.post(f"{base}/api/chat", json=body)
                resp.raise_for_status()
                data = resp.json()
                content = data["message"]["content"]
            except httpx.TimeoutException:
                logger.warning(
                    "Tower-LLM: Zeitüberschreitung nach %.0f s (%s)",
                    generation_timeout,
                    configured,
                )
                return _error(504, "Zeitüberschreitung bei der Generierung")
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "Tower-LLM: Ollama HTTP %d (%s)",
                    exc.response.status_code,
                    configured,
                )
                return _error(502, f"Ollama HTTP-Fehler {exc.response.status_code}")
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                logger.warning(
                    "Tower-LLM: Ollama-Fehler %s (%s)", type(exc).__name__, configured
                )
                return _error(502, "Ollama-Fehler")
            duration = time.monotonic() - started
        tokens = (
            data.get("eval_count") if isinstance(data.get("eval_count"), int) else None
        )
        prompt_tokens = data.get("prompt_eval_count")
        logger.info(
            "Tower-LLM: %s, %.1f s, %s Tokens, Prompt %s Tokens, num_ctx %s",
            configured,
            duration,
            tokens,
            prompt_tokens if isinstance(prompt_tokens, int) else "?",
            ctx_log,
        )
        return JSONResponse(
            {
                "model": configured,
                "content": content if isinstance(content, str) else str(content),
                "eval_count": tokens,
                "duration_s": round(duration, 2),
            }
        )

    return router
