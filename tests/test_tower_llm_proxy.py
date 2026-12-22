"""B3 (a2) #1881 T1: Tower-LLM-Proxy (/llm/models, /llm/chat).

App = FastAPI + echte TowerTokenMiddleware + create_llm_router; das lokale
Ollama ist ein httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tower.llm_proxy import MAX_BODY_BYTES, create_llm_router, validate_chat_request
from tower.tower_server import TowerTokenMiddleware, _tower_token_limiter

TOKEN = "tok-geheim-123"
HDR = {"X-Saleria-Tower-Token": TOKEN}
SECRET_PROMPT = "GEHEIMER-PROMPT-INHALT"


class _FakeOllama:
    def __init__(self, models=("phi4:14b", "nomic-embed-text:latest")) -> None:
        self.models = list(models)
        self.calls: list[tuple[str, dict | None]] = []
        self.chat_exc: Exception | None = None
        self.gate: threading.Event | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.url.path, body))
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": m, "model": m} for m in self.models]}
            )
        if request.url.path == "/api/chat":
            if self.chat_exc is not None:
                raise self.chat_exc
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "Es ist 12 Uhr."},
                    "eval_count": 7,
                },
            )
        return httpx.Response(404)


def _app(fake: _FakeOllama, **kw) -> FastAPI:
    app = FastAPI()
    app.add_middleware(TowerTokenMiddleware)
    app.state.tower_token = TOKEN
    app.include_router(
        create_llm_router(
            model="phi4:14b",
            transport=httpx.MockTransport(fake.handler),
            **{"num_ctx": 12288, **kw},
        )
    )
    return app


@pytest.fixture(autouse=True)
def _reset_limiter():
    asyncio.run(_tower_token_limiter.reset("testclient"))
    yield
    asyncio.run(_tower_token_limiter.reset("testclient"))


@pytest.fixture()
def fake() -> _FakeOllama:
    return _FakeOllama()


@pytest.fixture()
def client(fake):
    with TestClient(_app(fake)) as c:
        yield c


def _chat(model="phi4:14b", content=SECRET_PROMPT, **extra):
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": content},
        ],
    }
    body.update(extra)
    return body


# --- Auth -------------------------------------------------------------------


@pytest.mark.parametrize("path,method", [("/llm/models", "get"), ("/llm/chat", "post")])
@pytest.mark.parametrize("headers", [{}, {"X-Saleria-Tower-Token": "falsch"}])
def test_without_or_wrong_token_401(client, fake, path, method, headers):
    resp = getattr(client, method)(
        path, headers=headers, **({"json": _chat()} if method == "post" else {})
    )
    assert resp.status_code == 401
    assert fake.calls == []


@pytest.mark.parametrize(
    "path",
    [
        "/llm/pull",
        "/llm/delete",
        "/llm/create",
        "/llm/copy",
        "/llm/push",
        "/llm/embeddings",
        "/llm/generate",
        "/api/pull",
        "/api/tags",
    ],
)
def test_admin_paths_do_not_exist(client, fake, path):
    assert client.post(path, headers=HDR, json={}).status_code in (404, 405)
    assert client.get(path, headers=HDR).status_code in (404, 405)
    assert all(p in ("/api/tags", "/api/chat") for p, _ in fake.calls)


def test_admin_path_without_token_never_200(client):
    assert client.post("/llm/pull", json={}).status_code == 401


# --- /llm/models ------------------------------------------------------------


def test_models_lists_names_and_chat_model(client):
    resp = client.get("/llm/models", headers=HDR)
    assert resp.status_code == 200
    assert resp.json() == {
        "chat_model": "phi4:14b",
        "models": ["phi4:14b", "nomic-embed-text:latest"],
    }


def test_models_ollama_down_503():
    def down(request):
        raise httpx.ConnectError("refused")

    app = FastAPI()
    app.add_middleware(TowerTokenMiddleware)
    app.state.tower_token = TOKEN
    app.include_router(
        create_llm_router(
            num_ctx=12288, model="phi4:14b", transport=httpx.MockTransport(down)
        )
    )
    with TestClient(app) as c:
        assert c.get("/llm/models", headers=HDR).status_code == 503


# --- /llm/chat --------------------------------------------------------------


def test_chat_happy_path_forwards_only_to_api_chat(client, fake):
    resp = client.post(
        "/llm/chat",
        headers=HDR,
        json=_chat(options={"temperature": 0.2, "num_ctx": 8192}),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert (
        data["content"] == "Es ist 12 Uhr."
        and data["model"] == "phi4:14b"
        and data["eval_count"] == 7
    )
    path, body = fake.calls[-1]
    assert path == "/api/chat"
    assert body["stream"] is False and body["model"] == "phi4:14b"
    assert body["options"] == {"temperature": 0.2, "num_ctx": 8192}
    assert set(body) == {"model", "messages", "stream", "options"}


def test_chat_model_without_tag_matches_latest(fake):
    app2 = FastAPI()
    app2.add_middleware(TowerTokenMiddleware)
    app2.state.tower_token = TOKEN
    app2.include_router(
        create_llm_router(
            num_ctx=12288, model="llama3", transport=httpx.MockTransport(fake.handler)
        )
    )
    with TestClient(app2) as c:
        assert (
            c.post(
                "/llm/chat", headers=HDR, json=_chat(model="llama3:latest")
            ).status_code
            == 200
        )
    assert fake.calls[-1][1]["model"] == "llama3"


@pytest.mark.parametrize("model", ["llama3.1:8b", "phi4:latest", "nomic-embed-text"])
def test_foreign_model_403(client, fake, model):
    assert (
        client.post("/llm/chat", headers=HDR, json=_chat(model=model)).status_code
        == 403
    )
    assert fake.calls == []


@pytest.mark.parametrize(
    "payload",
    [
        _chat(stream=True),
        _chat(images=["abc"]),
        _chat(keep_alive=0),
        _chat(options={"seed": 1}),
        _chat(options={"num_ctx": 10**6}),
        _chat(options={"temperature": 5}),
        {"model": "phi4:14b", "messages": []},
        {"model": "phi4:14b", "messages": [{"role": "tool", "content": "x"}]},
        {
            "model": "phi4:14b",
            "messages": [{"role": "user", "content": "x", "images": ["a"]}],
        },
        {"model": "phi4:14b", "prompt": "x"},
    ],
)
def test_non_whitelisted_fields_422(client, fake, payload):
    assert client.post("/llm/chat", headers=HDR, json=payload).status_code == 422
    assert fake.calls == []


def test_invalid_json_422(client):
    resp = client.post(
        "/llm/chat",
        headers={**HDR, "content-type": "application/json"},
        content=b"{kaputt",
    )
    assert resp.status_code == 422


def test_body_limit_413(client, fake):
    big = _chat(content="x" * (MAX_BODY_BYTES + 10))
    assert client.post("/llm/chat", headers=HDR, json=big).status_code == 413
    assert fake.calls == []


def test_timeout_504(fake):
    fake.chat_exc = httpx.ReadTimeout("zu langsam")
    with TestClient(_app(fake)) as c:
        assert c.post("/llm/chat", headers=HDR, json=_chat()).status_code == 504


def test_ollama_error_502(fake):
    fake.chat_exc = httpx.ConnectError("weg")
    with TestClient(_app(fake)) as c:
        assert c.post("/llm/chat", headers=HDR, json=_chat()).status_code == 502


def test_second_concurrent_request_429():
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            started.set()
            await release.wait()
        return httpx.Response(200, json={"message": {"content": "ok"}})

    app = FastAPI()
    app.add_middleware(TowerTokenMiddleware)
    app.state.tower_token = TOKEN
    app.include_router(
        create_llm_router(
            num_ctx=12288, model="phi4:14b", transport=httpx.MockTransport(slow)
        )
    )

    async def run() -> tuple[int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            first = asyncio.create_task(c.post("/llm/chat", headers=HDR, json=_chat()))
            await asyncio.wait_for(started.wait(), 5)
            second = await c.post("/llm/chat", headers=HDR, json=_chat())
            release.set()
            return (await first).status_code, second.status_code

    first_status, second_status = asyncio.run(run())
    assert first_status == 200
    assert second_status == 429


def test_logs_never_contain_token_or_prompt(client, caplog):
    caplog.set_level(logging.DEBUG)
    client.post("/llm/chat", headers=HDR, json=_chat())
    client.post("/llm/chat", headers={"X-Saleria-Tower-Token": "falsch"}, json=_chat())
    client.post("/llm/chat", headers=HDR, json=_chat(model="fremd"))
    text = caplog.text
    assert SECRET_PROMPT not in text
    assert TOKEN not in text
    assert "phi4:14b" in text  # Modell/Dauer/Tokens werden geloggt


def test_validate_chat_request_strips_to_whitelist():
    body = validate_chat_request(_chat())
    assert body == {
        "model": "phi4:14b",
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": SECRET_PROMPT},
        ],
        "stream": False,
    }


# --- Codex PR #459 / CodeQL ---------------------------------------------------


def test_chunked_body_over_limit_413_without_content_length(client, fake):
    """Codex P2: Limit gilt auch ohne Content-Length (chunked Upload)."""
    piece = b"x" * (64 * 1024)

    def gen():
        for _ in range((MAX_BODY_BYTES // len(piece)) + 2):
            yield piece

    resp = client.post("/llm/chat", headers=HDR, content=gen())
    assert resp.status_code == 413
    assert fake.calls == []


def test_chunked_small_body_still_works(client):
    payload = json.dumps(_chat()).encode()

    def gen():
        yield payload[:10]
        yield payload[10:]

    resp = client.post(
        "/llm/chat", headers={**HDR, "content-type": "application/json"}, content=gen()
    )
    assert resp.status_code == 200


def test_422_text_does_not_echo_request_content(client):
    """CodeQL py/stack-trace-exposure: fester Text statt Exception-Inhalt."""
    resp = client.post("/llm/chat", headers=HDR, json=_chat(geheimes_feld_xyz=1))
    assert resp.status_code == 422
    assert "geheimes_feld_xyz" not in resp.text


@pytest.mark.parametrize("value", ["phi4:14b;rm -rf", "x" * 101, "  ", "a b"])
def test_invalid_configured_model_falls_back_to_default(monkeypatch, value):
    from tower import llm_proxy

    monkeypatch.setenv("ELDER_BERRY_TOWER_LLM_MODEL", value)
    monkeypatch.setattr(
        "elder_berry.core.secret_store.SecretStore.get_or_none",
        lambda self, key: None,
    )
    assert llm_proxy.load_llm_model() == llm_proxy.DEFAULT_LLM_MODEL


def test_valid_configured_model_from_env(monkeypatch):
    from tower import llm_proxy

    monkeypatch.setenv("ELDER_BERRY_TOWER_LLM_MODEL", " llama3.1:8b ")
    assert llm_proxy.load_llm_model() == "llama3.1:8b"


def test_chunked_body_read_stops_early_at_limit(fake):
    """Codex P2: Der Server liest NICHT den ganzen Upload, bevor er 413 sendet."""
    app = _app(fake)
    chunk = b"x" * (64 * 1024)
    total_chunks = 200  # ~12.5 MB angeboten
    received = 0
    sent: list[dict] = []

    async def receive():
        nonlocal received
        received += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": received < total_chunks,
        }

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/llm/chat",
        "raw_path": b"/llm/chat",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"x-saleria-tower-token", TOKEN.encode()),
            (b"transfer-encoding", b"chunked"),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("t", 80),
    }
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    assert status == 413
    assert received <= MAX_BODY_BYTES // len(chunk) + 2  # ~9 statt 200
