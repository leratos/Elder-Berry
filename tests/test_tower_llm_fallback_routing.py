"""B3 (a2) #1881 T3/T4: Router mit TowerLLMClient als Fallback.

- Privatmodus mit Tower an -> Antwort vom Tower; Tower aus -> B1-Absage.
- api_preferred + Anthropic-Fehler -> Tower; beides aus -> T4-Meldung.
- init_llm verdrahtet TowerLLMClient (mit tower_host) bzw. OllamaClient.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.commands.base import HandlerContext
from elder_berry.comms.message_channel import IncomingMessage
from elder_berry.comms.message_handlers import LLM_BACKENDS_UNAVAILABLE_NOTICE
from elder_berry.comms.remote_commands import RemoteCommandHandler
from elder_berry.core.privacy_state import PrivacyState
from elder_berry.core.tower_agent import TowerAgentError
from elder_berry.llm.ollama_client import OllamaClient
from elder_berry.llm.router import (
    LLMBackendsUnavailable,
    LLMRouter,
    LocalLLMUnavailable,
)
from elder_berry.llm.tower_llm_client import TowerLLMClient


class _FakeTowerAgent:
    """Erfüllt TowerLLMAccess; Zustand an/aus/Modell fehlt umschaltbar."""

    host = "127.0.0.1:12769"

    def __init__(
        self, online: bool = True, models: tuple[str, ...] = ("phi4:14b",)
    ) -> None:
        self.online = online
        self.models = list(models)
        self.chats: list[list[dict[str, str]]] = []

    def llm_models(self) -> dict[str, Any]:
        if not self.online:
            raise TowerAgentError("Tower /llm/models nicht erreichbar: ConnectError")
        return {"chat_model": "phi4:14b", "models": self.models}

    def llm_chat(self, model, messages, options=None) -> dict[str, Any]:
        if not self.online:
            raise TowerAgentError("Tower /llm/chat nicht erreichbar: ConnectError")
        self.chats.append(messages)
        return {"content": "Antwort vom Tower.", "model": model, "eval_count": 5}


class _Anthropic:
    name = "anthropic"
    model = "claude"

    def __init__(self, fails: bool) -> None:
        self.fails = fails

    def is_available(self) -> bool:
        return True

    def generate(self, prompt: str, system: str = "") -> str:
        if self.fails:
            raise RuntimeError("Anthropic 529 overloaded")
        return "Antwort von Claude."


def _router(
    agent: _FakeTowerAgent, anthropic_fails: bool, privacy: PrivacyState | None = None
):
    return LLMRouter(
        primary=_Anthropic(anthropic_fails),
        fallback=TowerLLMClient(agent, model="phi4:14b"),
        privacy_state=privacy,
    )


@pytest.fixture(scope="module")
def start_saleria() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "start_saleria.py"
    spec = importlib.util.spec_from_file_location("_start_saleria_tower_llm", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_start_saleria_tower_llm"] = mod
    try:
        spec.loader.exec_module(mod)
        yield mod
    finally:
        sys.modules.pop("_start_saleria_tower_llm", None)


# --- Privatmodus ---------------------------------------------------------------


def _privacy_handler(
    router: LLMRouter, privacy: PrivacyState, mod: ModuleType
) -> RemoteCommandHandler:
    return RemoteCommandHandler(
        ctx=HandlerContext(
            privacy_state=privacy,
            local_llm_probe=mod._local_llm_probe(router),
            local_llm_name=mod._local_llm_name(router),
        )
    )


def test_privacy_with_tower_on_answers_from_tower(start_saleria, caplog):
    caplog.set_level(logging.INFO)
    agent = _FakeTowerAgent(online=True)
    privacy = PrivacyState()
    router = _router(agent, anthropic_fails=False, privacy=privacy)
    rc = _privacy_handler(router, privacy, start_saleria)

    result = rc.execute("privacy", "privacy an")
    assert privacy.is_enabled is True, result.text
    assert router.generate("wie spät ist es?", system="sys") == "Antwort vom Tower."
    assert agent.chats  # Anthropic wurde im Privatmodus NICHT gefragt
    assert "LLM-Fallback: Backend tower, Modell phi4:14b" in caplog.text


def test_privacy_with_tower_off_is_refused_with_model_name(start_saleria):
    agent = _FakeTowerAgent(online=False)
    privacy = PrivacyState()
    router = _router(agent, anthropic_fails=False, privacy=privacy)
    result = _privacy_handler(router, privacy, start_saleria).execute(
        "privacy", "privacy an"
    )
    assert privacy.is_enabled is False
    assert "'phi4:14b'" in result.text and "NICHT eingeschaltet" in result.text


def test_privacy_on_tower_drops_raises_local_llm_unavailable():
    agent = _FakeTowerAgent(online=True)
    privacy = PrivacyState(enabled=True)
    router = _router(agent, anthropic_fails=False, privacy=privacy)
    agent.online = False
    with pytest.raises(LocalLLMUnavailable):
        router.generate("x")


def test_privacy_tower_model_missing_is_refused(start_saleria):
    agent = _FakeTowerAgent(online=True, models=("llama3.1:8b",))
    privacy = PrivacyState()
    router = _router(agent, anthropic_fails=False, privacy=privacy)
    _privacy_handler(router, privacy, start_saleria).execute("privacy", "privacy an")
    assert privacy.is_enabled is False


# --- Cloud-Ausfall (api_preferred) ----------------------------------------------


def test_api_preferred_anthropic_ok_does_not_touch_tower():
    agent = _FakeTowerAgent(online=True)
    assert _router(agent, anthropic_fails=False).generate("x") == "Antwort von Claude."
    assert agent.chats == []


def test_api_preferred_anthropic_fails_uses_tower():
    agent = _FakeTowerAgent(online=True)
    router = _router(agent, anthropic_fails=True)
    assert router.generate("x") == "Antwort vom Tower."
    assert router.degraded is True


def test_api_preferred_both_down_raises_backends_unavailable():
    agent = _FakeTowerAgent(online=False)
    with pytest.raises(LLMBackendsUnavailable):
        _router(agent, anthropic_fails=True).generate("x")


def test_backends_unavailable_is_runtime_error_but_not_local():
    assert issubclass(LLMBackendsUnavailable, RuntimeError)
    assert not issubclass(LLMBackendsUnavailable, LocalLLMUnavailable)


def test_bridge_sends_honest_notice_without_error_log(tmp_path, caplog):
    from elder_berry.comms.bridge import MatrixBridge

    class _Ch:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def send_text(self, room_id: str, text: str) -> None:
            self.sent.append(text)

        def __getattr__(self, name):
            async def _noop(*a, **k):
                return None

            return _noop

    ch = _Ch()
    assistant = MagicMock()
    assistant.process.side_effect = LLMBackendsUnavailable("Anthropic 529; Tower aus")
    bridge = MatrixBridge(
        channel=ch,
        assistant=assistant,
        allowed_senders=frozenset({"@u:x"}),
        remote_commands=None,
    )
    bridge._start_time = 0.0
    caplog.set_level(logging.WARNING)
    msg = IncomingMessage(
        sender="@u:x", room_id="!r:x", body="erzähl mir was", timestamp=time.time()
    )
    asyncio.run(bridge._handle_message(msg))
    assert ch.sent[-1] == LLM_BACKENDS_UNAVAILABLE_NOTICE
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any(r.levelno == logging.WARNING for r in caplog.records)


# --- Dashboard-/Selfcheck-Werte am Router ----------------------------------------


@pytest.mark.parametrize(
    "online,models,expected",
    [
        (True, ("phi4:14b",), "ok"),
        (False, (), "offline"),
        (True, ("llama3.1:8b",), "model_missing"),
    ],
)
def test_router_fallback_status(online, models, expected):
    router = _router(
        _FakeTowerAgent(online=online, models=models), anthropic_fails=False
    )
    assert router.fallback_status == expected
    assert router.fallback_backend == "tower"
    assert router.fallback_name == "phi4:14b"


# --- init_llm-Verdrahtung (T3) ---------------------------------------------------


class _Store:
    def __init__(self, data: dict[str, str]) -> None:
        self._data = data

    def get_or_none(self, key: str):
        return self._data.get(key)


def test_init_llm_with_tower_host_uses_tower_client(start_saleria, monkeypatch):
    monkeypatch.delenv("ELDER_BERRY_LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(LLMRouter, "active_backend", property(lambda self: "anthropic"))
    store = _Store({"tower_host": "127.0.0.1:12769", "tower_auth_token": "t"})
    router = start_saleria.init_llm(secret_store=store)
    assert isinstance(router._fallback, TowerLLMClient)
    assert router.fallback_name == "phi4:14b"
    assert router._fallback._agent.host == "127.0.0.1:12769"


def test_init_llm_model_from_store_and_env(start_saleria, monkeypatch):
    monkeypatch.setattr(LLMRouter, "active_backend", property(lambda self: "anthropic"))
    store = _Store(
        {"tower_host": "127.0.0.1:12769", "llm_fallback_model": "llama3.1:8b"}
    )
    monkeypatch.delenv("ELDER_BERRY_LLM_FALLBACK_MODEL", raising=False)
    assert start_saleria.init_llm(secret_store=store).fallback_name == "llama3.1:8b"
    monkeypatch.setenv("ELDER_BERRY_LLM_FALLBACK_MODEL", "qwen2.5:7b")
    assert start_saleria.init_llm(secret_store=store).fallback_name == "qwen2.5:7b"


def test_init_llm_without_tower_keeps_local_ollama(start_saleria, monkeypatch):
    monkeypatch.delenv("ELDER_BERRY_LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(LLMRouter, "active_backend", property(lambda self: "anthropic"))
    router = start_saleria.init_llm(secret_store=_Store({}))
    assert isinstance(router._fallback, OllamaClient)
    assert router._fallback.base_url == "http://localhost:11434"


def test_embedding_client_still_targets_server_ollama():
    """T3: Memory/RAG und Rezepte bleiben auf dem Server-Ollama."""
    from elder_berry.memory.embedding import OllamaEmbeddingClient

    client = OllamaEmbeddingClient()
    assert client.base_url == "http://localhost:11434"
    assert client.model == "nomic-embed-text"


# --- Codex PR #459 (P1): Start trotz ausgeschaltetem Tower -----------------------


def test_init_llm_starts_with_tower_offline_in_local_only(start_saleria, monkeypatch):
    """Kein sys.exit, wenn nur der Tower fehlt -- sonst Aussperren (local_only)."""
    monkeypatch.delenv("ELDER_BERRY_LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(LLMRouter, "active_backend", property(lambda self: "none"))
    store = _Store({"tower_host": "127.0.0.1:12769", "llm_mode": "local_only"})
    router = start_saleria.init_llm(secret_store=store)
    assert router.mode == "local_only"
    assert router.fallback_backend == "tower"


def test_init_llm_without_any_backend_and_without_tower_still_exits(
    start_saleria, monkeypatch
):
    monkeypatch.setattr(LLMRouter, "active_backend", property(lambda self: "none"))
    with pytest.raises(SystemExit):
        start_saleria.init_llm(secret_store=_Store({}))


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("phi4:14b", "phi4:14b"),
        (" llama3.1:8b ", "llama3.1:8b"),
        ("hf.co/org/model:q4_K_M", "hf.co/org/model:q4_K_M"),
        ("phi4;rm", None),
        ("a b", None),
        ("x" * 101, None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
def test_clean_model_name(raw, expected):
    from elder_berry.llm.ollama_client import clean_model_name

    assert clean_model_name(raw) == expected


def test_invalid_store_model_falls_back_to_default(start_saleria, monkeypatch):
    monkeypatch.delenv("ELDER_BERRY_LLM_FALLBACK_MODEL", raising=False)
    assert (
        start_saleria._llm_fallback_model(_Store({"llm_fallback_model": "bad name!"}))
        == "phi4:14b"
    )
