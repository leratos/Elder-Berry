"""B3 (a2) #1881 T2: TowerLLMClient + TowerAgent.llm_models/llm_chat.

Kette: TowerLLMClient -> echter TowerAgent (sync) -> MockTransport, der an
einen TestClient mit echter TowerTokenMiddleware + llm_proxy weiterreicht ->
Fake-Ollama (MockTransport). Gemeinsamer Vertragstest mit OllamaClient.
"""

from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from elder_berry.core.tower_agent import TowerAgent, TowerAgentError
from elder_berry.llm.ollama_client import OllamaClient
from elder_berry.llm.tower_llm_client import TowerLLMClient
from tower.llm_proxy import create_llm_router
from tower.tower_server import TowerTokenMiddleware, _tower_token_limiter

TOKEN = "tok-xyz"


class _FakeOllama:
    def __init__(self, models=("phi4:14b", "nomic-embed-text:latest")) -> None:
        self.models = list(models)
        self.chat_bodies: list[dict] = []
        self.up = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("ollama aus")
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": m} for m in self.models]}
            )
        body = json.loads(request.content)
        self.chat_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": "Antwort."},
                "eval_count": 3,
            },
        )


class _Tower:
    """Fake-TowerServer: echter Proxy-Router hinter echter Token-Middleware."""

    def __init__(
        self, tower_model: str = "phi4:14b", ollama: _FakeOllama | None = None
    ) -> None:
        self.ollama = ollama or _FakeOllama()
        app = FastAPI()
        app.add_middleware(TowerTokenMiddleware)
        app.state.tower_token = TOKEN
        app.include_router(
            create_llm_router(
                model=tower_model,
                transport=httpx.MockTransport(self.ollama.handler),
                num_ctx=12288,
            )
        )
        self.client = TestClient(app)
        self.online = True

    def transport(self) -> httpx.MockTransport:
        def forward(request: httpx.Request) -> httpx.Response:
            if not self.online:
                raise httpx.ConnectError("tunnel weg")
            resp = self.client.request(
                request.method,
                request.url.path,
                headers=dict(request.headers),
                content=request.content,
            )
            return httpx.Response(
                resp.status_code, content=resp.content, headers=resp.headers
            )

        return httpx.MockTransport(forward)

    def agent(self, token: str | None = TOKEN) -> TowerAgent:
        return TowerAgent(
            "127.0.0.1:12769", tower_token=token, sync_transport=self.transport()
        )


@pytest.fixture(autouse=True)
def _reset_limiter():
    asyncio.run(_tower_token_limiter.reset("testclient"))
    yield
    asyncio.run(_tower_token_limiter.reset("testclient"))


# --- Probe (B1-Semantik) -----------------------------------------------------


def test_probe_ok_when_model_present():
    tower = _Tower()
    client = TowerLLMClient(tower.agent(), model="phi4:14b")
    assert client.probe_status() == "ok"
    assert client.is_available() is True and client.model_available() is True


def test_probe_model_missing_on_tower():
    tower = _Tower(ollama=_FakeOllama(models=("nomic-embed-text:latest",)))
    client = TowerLLMClient(tower.agent(), model="phi4:14b")
    assert client.probe_status() == "model_missing"
    assert client.is_available() is False


def test_probe_model_mismatch_between_server_and_tower():
    tower = _Tower(
        tower_model="llama3.1:8b",
        ollama=_FakeOllama(models=("llama3.1:8b", "phi4:14b")),
    )
    assert (
        TowerLLMClient(tower.agent(), model="phi4:14b").probe_status()
        == "model_missing"
    )


def test_probe_latest_equivalence():
    tower = _Tower(tower_model="llama3", ollama=_FakeOllama(models=("llama3:latest",)))
    assert TowerLLMClient(tower.agent(), model="llama3:latest").probe_status() == "ok"


def test_probe_offline_when_tunnel_down():
    tower = _Tower()
    tower.online = False
    client = TowerLLMClient(tower.agent(), model="phi4:14b")
    assert client.probe_status() == "offline"
    assert client.is_available() is False


def test_probe_offline_when_tower_ollama_down():
    tower = _Tower()
    tower.ollama.up = False
    assert TowerLLMClient(tower.agent()).probe_status() == "offline"


def test_probe_offline_with_wrong_token():
    tower = _Tower()
    assert TowerLLMClient(tower.agent(token="falsch")).probe_status() == "offline"


# --- generate ----------------------------------------------------------------


def test_generate_returns_content_and_logs_origin(caplog):
    caplog.set_level(logging.INFO)
    tower = _Tower()
    text = TowerLLMClient(tower.agent()).generate(
        "Wie spät ist es?", system="Du bist Saleria."
    )
    assert text == "Antwort."
    assert "LLM-Fallback: Backend tower, Modell phi4:14b" in caplog.text
    assert "Wie spät ist es?" not in caplog.text


def test_generate_offline_raises_runtime_error():
    tower = _Tower()
    tower.online = False
    with pytest.raises(RuntimeError, match="Tower-LLM"):
        TowerLLMClient(tower.agent()).generate("x")


def test_generate_foreign_model_raises():
    tower = _Tower(tower_model="llama3.1:8b")
    with pytest.raises(RuntimeError):
        TowerLLMClient(tower.agent(), model="phi4:14b").generate("x")


# --- Vertragstest: gleiches Format wie OllamaClient --------------------------


@pytest.mark.parametrize("system", ["Du bist Saleria.", ""])
def test_contract_same_messages_and_result_as_ollama_client(system):
    tower = _Tower()
    tower_text = TowerLLMClient(tower.agent()).generate("Hallo", system=system)

    ollama = OllamaClient(model="phi4:14b")
    resp = MagicMock()
    resp.json.return_value = {"message": {"content": "Antwort."}}
    with patch("elder_berry.llm.ollama_client.httpx.post", return_value=resp) as post:
        ollama_text = ollama.generate("Hallo", system=system)
    ollama_body = post.call_args.kwargs["json"]

    assert tower_text == ollama_text == "Antwort."
    tower_body = tower.ollama.chat_bodies[-1]
    assert tower_body["messages"] == ollama_body["messages"]
    assert tower_body["model"] == ollama_body["model"]
    assert tower_body["stream"] is ollama_body["stream"] is False


# --- TowerAgent sync methods -------------------------------------------------


def test_agent_llm_chat_http_error_carries_status():
    tower = _Tower(tower_model="llama3.1:8b")
    with pytest.raises(TowerAgentError) as err:
        tower.agent().llm_chat("phi4:14b", [{"role": "user", "content": "x"}])
    assert err.value.status_code == 403


def test_agent_llm_models_unreachable_has_no_status():
    tower = _Tower()
    tower.online = False
    with pytest.raises(TowerAgentError) as err:
        tower.agent().llm_models()
    assert err.value.status_code is None


def test_agent_llm_models_sends_token_header():
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-Saleria-Tower-Token"))
        return httpx.Response(200, json={"chat_model": "phi4:14b", "models": []})

    agent = TowerAgent(
        "h:1", tower_token=TOKEN, sync_transport=httpx.MockTransport(handler)
    )
    agent.llm_models()
    assert seen == [TOKEN]
