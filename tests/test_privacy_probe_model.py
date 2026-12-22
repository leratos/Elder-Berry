"""STOPP-5b (#1859): Privatmodus-Probe prüft das konfigurierte Chat-Modell.

B1: Erreichbarkeit allein reicht nicht. Auf dem Rootserver antwortet ein
Embedding-Ollama (nur ``nomic-embed-text``) mit 200 auf ``/api/tags``, das
Chat-Modell fehlt. B2: Ohne verdrahtete Probe wird nicht eingeschaltet.

Die Kette ist echt: OllamaClient -> LLMRouter -> start_saleria._local_llm_probe
-> RemoteCommandHandler/SystemCommandHandler. Nur ``httpx.get`` ist gemockt.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import httpx
import pytest

from elder_berry.comms.commands.base import HandlerContext
from elder_berry.comms.remote_commands import RemoteCommandHandler
from elder_berry.core.privacy_state import PrivacyState
from elder_berry.llm.ollama_client import OllamaClient
from elder_berry.llm.router import LLMRouter

HTTPX_GET = "elder_berry.llm.ollama_client.httpx.get"


def _tags(*names: str) -> MagicMock:
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"models": [{"name": n, "model": n} for n in names]}
    return resp


@pytest.fixture(scope="module")
def start_saleria() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "start_saleria.py"
    spec = importlib.util.spec_from_file_location("_start_saleria_probe_model", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_start_saleria_probe_model"] = mod
    try:
        spec.loader.exec_module(mod)
        yield mod
    finally:
        sys.modules.pop("_start_saleria_probe_model", None)


def _router(model: str = "phi4:14b") -> LLMRouter:
    return LLMRouter(primary=MagicMock(), fallback=OllamaClient(model=model))


def _handler(
    router: LLMRouter | None, mod: ModuleType
) -> tuple[RemoteCommandHandler, PrivacyState]:
    state = PrivacyState()
    rc = RemoteCommandHandler(
        ctx=HandlerContext(
            privacy_state=state,
            local_llm_probe=mod._local_llm_probe(router),
            local_llm_name=mod._local_llm_name(router),
        )
    )
    return rc, state


# ---------------------------------------------------------------------------
# OllamaClient.model_available
# ---------------------------------------------------------------------------


class TestModelAvailable:
    def test_only_embedding_model_is_not_available(self):
        """Live-Befund #1859: Server-Ollama listet nur nomic-embed-text."""
        with patch(HTTPX_GET, return_value=_tags("nomic-embed-text:latest")):
            assert OllamaClient(model="phi4:14b").model_available() is False

    def test_configured_model_listed(self):
        with patch(
            HTTPX_GET, return_value=_tags("nomic-embed-text:latest", "phi4:14b")
        ) as get:
            assert OllamaClient(model="phi4:14b").model_available() is True
        get.assert_called_once_with("http://localhost:11434/api/tags", timeout=3.0)

    @pytest.mark.parametrize(
        ("configured", "listed"),
        [
            ("llama3", "llama3:latest"),
            ("llama3:latest", "llama3"),
            ("llama3", "llama3"),
        ],
    )
    def test_latest_tag_is_equivalent(self, configured, listed):
        with patch(HTTPX_GET, return_value=_tags(listed)):
            assert OllamaClient(model=configured).model_available() is True

    def test_other_tag_does_not_match(self):
        with patch(HTTPX_GET, return_value=_tags("phi4:latest", "phi4:mini")):
            assert OllamaClient(model="phi4:14b").model_available() is False

    def test_empty_model_list(self):
        with patch(HTTPX_GET, return_value=_tags()):
            assert OllamaClient().model_available() is False

    def test_non_200(self):
        with patch(HTTPX_GET, return_value=MagicMock(status_code=503)):
            assert OllamaClient().model_available() is False

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectError("refused"),
            httpx.TimeoutException("timeout"),
            httpx.ReadError("reset"),
        ],
    )
    def test_network_errors(self, exc):
        with patch(HTTPX_GET, side_effect=exc):
            assert OllamaClient().model_available() is False

    def test_invalid_json(self):
        resp = MagicMock(status_code=200)
        resp.json.side_effect = ValueError("kein JSON")
        with patch(HTTPX_GET, return_value=resp):
            assert OllamaClient().model_available() is False

    def test_malformed_entries_are_ignored(self):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"models": ["phi4:14b", None, {"name": 3}]}
        with patch(HTTPX_GET, return_value=resp):
            assert OllamaClient().model_available() is False


# ---------------------------------------------------------------------------
# LLMRouter.fallback_model_available
# ---------------------------------------------------------------------------


class TestRouterFallbackModelAvailable:
    def test_uses_model_check(self):
        router = _router()
        with patch(HTTPX_GET, return_value=_tags("nomic-embed-text:latest")):
            assert router.fallback_available is True  # nur Erreichbarkeit
            assert router.fallback_model_available is False

    def test_backend_without_model_check_uses_is_available(self):
        fallback = MagicMock(spec=["is_available", "generate"])
        fallback.is_available.return_value = True
        router = LLMRouter(primary=MagicMock(), fallback=fallback)
        assert router.fallback_model_available is True


# ---------------------------------------------------------------------------
# Privatmodus Ende-zu-Ende (B1 + B2)
# ---------------------------------------------------------------------------


class TestPrivacyEnableWithModelProbe:
    def test_tags_only_embedding_refuses_with_model_name(self, start_saleria):
        """PA1 nach #1859: Server-Ollama ohne Chat-Modell -> Absage mit Namen."""
        rc, state = _handler(_router(), start_saleria)
        with patch(HTTPX_GET, return_value=_tags("nomic-embed-text:latest")):
            result = rc.execute("privacy", "privacy an")
        assert state.is_enabled is False
        assert result.success is False
        assert "'phi4:14b'" in result.text
        assert "NICHT eingeschaltet" in result.text

    def test_model_present_switches_on(self, start_saleria):
        rc, state = _handler(_router(), start_saleria)
        with patch(
            HTTPX_GET, return_value=_tags("nomic-embed-text:latest", "phi4:14b")
        ):
            result = rc.execute("privacy", "privacy an")
        assert state.is_enabled is True
        assert result.success is True

    def test_model_without_tag_matches_latest(self, start_saleria):
        rc, state = _handler(_router(model="llama3.1"), start_saleria)
        with patch(HTTPX_GET, return_value=_tags("llama3.1:latest")):
            rc.execute("privacy", "privacy an")
        assert state.is_enabled is True

    @pytest.mark.parametrize(
        "exc", [httpx.TimeoutException("timeout"), httpx.ConnectError("refused")]
    )
    def test_timeout_or_error_refuses(self, start_saleria, exc):
        rc, state = _handler(_router(), start_saleria)
        with patch(HTTPX_GET, side_effect=exc):
            result = rc.execute("privacy", "privacy an")
        assert state.is_enabled is False
        assert "'phi4:14b'" in result.text

    def test_confirmation_path_uses_model_probe(self, start_saleria):
        """Einschalten über die Bestätigung ("ja") prüft ebenfalls das Modell."""
        rc, state = _handler(_router(), start_saleria)
        system = next(h for h in rc._handlers if hasattr(h, "confirm_privacy_enable"))
        with patch(HTTPX_GET, return_value=_tags("nomic-embed-text:latest")):
            result = system.confirm_privacy_enable()
        assert state.is_enabled is False
        assert "'phi4:14b'" in result.text

    def test_without_probe_refuses(self, start_saleria):
        """B2: Ohne Router keine Probe -> fail-closed, kein Netzwerkzugriff."""
        rc, state = _handler(None, start_saleria)
        with patch(HTTPX_GET) as get:
            result = rc.execute("privacy", "privacy an")
        get.assert_not_called()
        assert state.is_enabled is False
        assert result.success is False
        assert "NICHT eingeschaltet" in result.text

    def test_disable_always_works_without_probe(self, start_saleria):
        rc, state = _handler(None, start_saleria)
        state.enable()
        result = rc.execute("privacy", "privacy aus")
        assert state.is_enabled is False
        assert result.success is True


def test_local_llm_name(start_saleria):
    assert start_saleria._local_llm_name(_router("phi4:14b")) == "phi4:14b"
    assert start_saleria._local_llm_name(None) is None
    assert start_saleria._local_llm_name(object()) is None
