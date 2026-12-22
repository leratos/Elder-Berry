"""B3 (a2) #1881 T5: Selfcheck und Dashboard melden Embedding und Chat-Fallback getrennt.

Embedding = Server-Ollama (Memory/RAG, Rezepte); Chat-Fallback = Tower-LLM
über den LLMRouter (TowerLLMClient). Früher täuschte eine einzige Zeile
"Ollama erreichbar" einen funktionierenden Chat-Fallback vor.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from elder_berry.comms.commands.selfcheck_commands import SelfcheckCommandHandler
from elder_berry.core.audio_router import AudioRouter
from elder_berry.core.tower_agent import TowerAgentError
from elder_berry.llm.router import LLMRouter
from elder_berry.llm.tower_llm_client import TowerLLMClient
from elder_berry.web.settings_dashboard import SettingsDashboard

URLOPEN = "urllib.request.urlopen"


class _Agent:
    host = "127.0.0.1:12769"

    def __init__(self, state: str) -> None:
        self.state = state

    def llm_models(self) -> dict[str, Any]:
        if self.state == "off":
            raise TowerAgentError("Tower /llm/models nicht erreichbar: ConnectError")
        models = ["phi4:14b"] if self.state == "on" else ["llama3.1:8b"]
        return {"chat_model": "phi4:14b", "models": models}

    def llm_chat(self, model, messages, options=None) -> dict[str, Any]:
        raise AssertionError("Selfcheck darf nicht generieren")


class _Primary:
    name = "anthropic"
    model = "claude"

    def is_available(self) -> bool:
        return True

    def generate(self, prompt: str, system: str = "") -> str:
        return "ok"


def _router(state: str) -> LLMRouter:
    return LLMRouter(
        primary=_Primary(), fallback=TowerLLMClient(_Agent(state), model="phi4:14b")
    )


def _tags(*names: str) -> MagicMock:
    resp = MagicMock()
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    resp.read.return_value = json.dumps(
        {"models": [{"name": n} for n in names]}
    ).encode()
    return resp


def _lines(services: dict[str, Any]) -> tuple[list[str], int, int]:
    handler = SelfcheckCommandHandler(services=services)
    checks: list[str] = []
    w, e = handler._check_llm_backends(checks)
    return checks, w, e


# --- Selfcheck: zwei Zeilen ------------------------------------------------------


@pytest.mark.parametrize(
    "state,expected,warn",
    [
        (
            "on",
            "✅ Chat-Fallback (Tower-LLM): erreichbar, Modell phi4:14b vorhanden",
            0,
        ),
        ("off", "⚠️ Chat-Fallback (Tower-LLM): nicht erreichbar (Laptop aus?)", 1),
        (
            "missing",
            "⚠️ Chat-Fallback (Tower-LLM): erreichbar, Modell phi4:14b fehlt",
            1,
        ),
    ],
)
def test_two_separate_lines_per_tower_state(state, expected, warn):
    with patch(URLOPEN, return_value=_tags("nomic-embed-text:latest")):
        checks, w, e = _lines({"llm_router": _router(state)})
    assert checks == [
        "✅ Embedding (Server-Ollama): erreichbar, nomic-embed-text vorhanden",
        expected,
    ]
    assert (w, e) == (warn, 0)


def test_embedding_unreachable_is_error_chat_independent():
    with patch(URLOPEN, side_effect=OSError("refused")):
        checks, w, e = _lines({"llm_router": _router("on")})
    assert checks[0] == "❌ Embedding (Server-Ollama): nicht erreichbar"
    assert checks[1].startswith("✅ Chat-Fallback (Tower-LLM)")
    assert e == 1


def test_embedding_model_missing_is_warning():
    with patch(URLOPEN, return_value=_tags("phi4:14b")):
        checks, w, _ = _lines({})
    assert (
        checks[0] == "⚠️ Embedding (Server-Ollama): erreichbar, nomic-embed-text fehlt"
    )
    assert w == 1


def test_no_router_registered():
    with patch(URLOPEN, return_value=_tags("nomic-embed-text:latest")):
        checks, w, e = _lines({})
    assert checks[1] == "➖ Chat-Fallback: nicht konfiguriert"
    assert (w, e) == (0, 0)


def test_server_ollama_with_chat_model_no_longer_reported_as_chat_fallback():
    """Der Live-Befund #1859: Embedding-Ollama erreichbar heißt NICHT Chat-Fallback ok."""
    with patch(URLOPEN, return_value=_tags("nomic-embed-text:latest")):
        checks, _, _ = _lines({"llm_router": _router("off")})
    assert not any(line.startswith("✅ Ollama") for line in checks)
    assert "nicht erreichbar" in checks[1]


def test_full_selfcheck_contains_both_lines(tmp_path):
    from elder_berry.comms.commands.cmd_utils import CmdResult

    handler = SelfcheckCommandHandler(
        project_root=tmp_path, services={"llm_router": _router("off")}
    )
    with (
        patch(URLOPEN, return_value=_tags("nomic-embed-text:latest")),
        patch(
            "elder_berry.comms.commands.selfcheck_commands.run_cmd",
            return_value=CmdResult(success=True, output="main"),
        ),
    ):
        text = handler.execute("selfcheck", "selfcheck").text
    assert "Embedding (Server-Ollama)" in text
    assert "Chat-Fallback (Tower-LLM): nicht erreichbar (Laptop aus?)" in text


# --- Dashboard /api/llm/status -----------------------------------------------------


@pytest.mark.parametrize(
    "state,status,available",
    [
        ("on", "ok", True),
        ("off", "offline", False),
        ("missing", "model_missing", False),
    ],
)
def test_dashboard_reports_tower_fallback(state, status, available):
    dashboard = SettingsDashboard(
        audio_router=AudioRouter(local_available=False), llm_router=_router(state)
    )
    data = TestClient(dashboard.app).get("/api/llm/status").json()
    assert data["fallback"] == {
        "name": "phi4:14b",
        "backend": "tower",
        "status": status,
        "available": available,
    }
