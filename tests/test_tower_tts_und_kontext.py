"""#1889: Tower-TTS-Stimme (F1), num_ctx über den Proxy (F2), TTS-Ausfall im
Privatmodus ohne Alarm (F3)."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import tower.tower_server as ts
from elder_berry.comms.commands.selfcheck_commands import SelfcheckCommandHandler
from elder_berry.core.assistant import Assistant
from elder_berry.core.privacy_state import PrivacyState
from elder_berry.core.tower_agent import TowerAgentError
from elder_berry.core.tts_router import (
    PrivacyTTSUnavailable,
    TTSRouter,
    TTSUnavailableError,
)
from tower.llm_proxy import DEFAULT_NUM_CTX, create_llm_router, load_num_ctx

TOKEN = "tok"
HDR = {"X-Saleria-Tower-Token": TOKEN}


# =============================================================================
# F1: Tower-TTS nutzt die Saleria-Stimme aus dem Repo
# =============================================================================


def test_load_saleria_voices_from_repo_uses_emotion_keys_and_neutral_default():
    voice_map, default = ts.load_saleria_voices()
    assert default is not None and default.name == "saleria-neutral.wav"
    assert default.exists()
    assert "neutral" in voice_map and "cheerful" in voice_map
    assert not any(key.startswith("saleria-") for key in voice_map)


def test_load_saleria_voices_without_wavs(tmp_path):
    assert ts.load_saleria_voices(voices_dir=tmp_path) == ({}, None)


class _FakeCoqui:
    def __init__(self, voice_map=None, default_speaker_wav=None, **kw) -> None:
        self.voice_map = voice_map
        self.default_speaker_wav = default_speaker_wav

    def load(self) -> None:
        return None


def test_agent_init_tts_with_voices(monkeypatch):
    monkeypatch.setattr("elder_berry.tts.coqui_engine.CoquiTTSEngine", _FakeCoqui)
    engines = ts._Engines()
    engines.init_tts()
    assert engines.tts_voice_configured is True
    assert engines.tts.default_speaker_wav.name == "saleria-neutral.wav"
    assert "cheerful" in engines.tts.voice_map


def test_agent_init_tts_without_voices_warns_once(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr("elder_berry.tts.coqui_engine.CoquiTTSEngine", _FakeCoqui)
    caplog.set_level(logging.WARNING)
    engines = ts._Engines()
    engines.init_tts(voices_dir=tmp_path)
    assert engines.tts_voice_configured is False
    warnings = [
        r for r in caplog.records if "keine Stimme konfiguriert" in r.getMessage()
    ]
    assert len(warnings) == 1


def test_status_reports_voice_configured(monkeypatch):
    monkeypatch.setattr(ts.engines, "tts", MagicMock())
    monkeypatch.setattr(ts.engines, "tts_voice_configured", False)
    data = asyncio.run(ts.status())
    assert data["tts_available"] is True
    assert data["tts_voice_configured"] is False


def _tower_svc() -> MagicMock:
    svc = MagicMock()
    svc.host = "127.0.0.1:12769"
    svc._auth_headers.return_value = HDR
    return svc


@pytest.mark.parametrize(
    "status,expect_line",
    [
        ({"tts_available": True, "tts_voice_configured": False}, True),
        ({"tts_available": True, "tts_voice_configured": True}, False),
        ({"tts_available": False, "tts_voice_configured": False}, False),
        ({"tts_available": True}, False),  # älterer Tower ohne Feld
    ],
)
def test_selfcheck_tower_tts_voice_line(status, expect_line):
    resp = MagicMock(status_code=200)
    resp.json.return_value = status
    handler = SelfcheckCommandHandler(services={"tower_agent": _tower_svc()})
    with patch(
        "elder_berry.comms.commands.selfcheck_commands.httpx.get", return_value=resp
    ):
        checks: list[str] = []
        warnings, _ = handler._check_services(checks)
    has_line = "⚠️ Tower-TTS: keine Stimme konfiguriert" in checks
    assert has_line is expect_line
    if expect_line:
        assert warnings >= 1


# =============================================================================
# F2: num_ctx erreicht Ollama über den Proxy
# =============================================================================


class _Ollama:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        return httpx.Response(
            200,
            json={
                "message": {"content": "ok"},
                "eval_count": 3,
                "prompt_eval_count": 42,
            },
        )


def _client(ollama: _Ollama, **kw) -> TestClient:
    app = FastAPI()
    app.add_middleware(ts.TowerTokenMiddleware)
    app.state.tower_token = TOKEN
    app.include_router(
        create_llm_router(
            model="phi4:14b", transport=httpx.MockTransport(ollama.handler), **kw
        )
    )
    return TestClient(app)


def _chat(content: str = "hallo") -> dict[str, Any]:
    return {
        "model": "phi4:14b",
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": content},
        ],
    }


@pytest.fixture(autouse=True)
def _reset_limiter():
    asyncio.run(ts._tower_token_limiter.reset("testclient"))
    yield


def test_num_ctx_default_reaches_ollama_when_client_sends_none():
    ollama = _Ollama()
    with _client(ollama, num_ctx=12288) as c:
        assert c.post("/llm/chat", headers=HDR, json=_chat()).status_code == 200
    assert ollama.bodies[-1]["options"] == {"num_ctx": 12288}


def test_num_ctx_from_env(monkeypatch):
    monkeypatch.setenv("ELDER_BERRY_TOWER_LLM_NUM_CTX", "16384")
    ollama = _Ollama()
    with _client(ollama) as c:
        c.post("/llm/chat", headers=HDR, json=_chat())
    assert ollama.bodies[-1]["options"]["num_ctx"] == 16384


@pytest.mark.parametrize("raw", ["abc", "1024", "65536", "-5"])
def test_invalid_num_ctx_env_falls_back_to_default(monkeypatch, raw):
    monkeypatch.setenv("ELDER_BERRY_TOWER_LLM_NUM_CTX", raw)
    assert load_num_ctx() == DEFAULT_NUM_CTX == 12288


def test_client_num_ctx_is_kept():
    ollama = _Ollama()
    body = {**_chat(), "options": {"num_ctx": 8192, "temperature": 0.3}}
    with _client(ollama, num_ctx=12288) as c:
        c.post("/llm/chat", headers=HDR, json=body)
    assert ollama.bodies[-1]["options"] == {"num_ctx": 8192, "temperature": 0.3}


def test_client_num_ctx_value_not_logged(caplog):
    """CodeQL py/log-injection (PR #460): der Client-Wert erscheint nicht im Log."""
    caplog.set_level(logging.INFO)
    secret = "x" * 30000  # zu lang für 2049 -> auch die WARNING-Zeile prüfen
    body = {**_chat(secret), "options": {"num_ctx": 2049}}
    with _client(_Ollama(), num_ctx=12288) as c:
        assert c.post("/llm/chat", headers=HDR, json=body).status_code == 200
    assert "2049" not in caplog.text
    assert "num_ctx Client" in caplog.text
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("num_ctx Client" in w and "kürzt" in w for w in warnings)


def test_prompt_too_long_warns_without_content(caplog):
    caplog.set_level(logging.INFO)
    secret = "GEHEIM" + "x" * 30000  # ~10.000 Tokens > 4096
    ollama = _Ollama()
    with _client(ollama, num_ctx=4096) as c:
        assert c.post("/llm/chat", headers=HDR, json=_chat(secret)).status_code == 200
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("num_ctx 4096" in w and "kürzt" in w for w in warnings)
    assert "GEHEIM" not in caplog.text


def test_short_prompt_no_warning_and_info_has_prompt_tokens(caplog):
    caplog.set_level(logging.INFO)
    ollama = _Ollama()
    with _client(ollama, num_ctx=12288) as c:
        c.post("/llm/chat", headers=HDR, json=_chat())
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "Prompt 42 Tokens, num_ctx 12288" in caplog.text


def test_real_saleria_prompt_fits_default_num_ctx():
    """P0 #1890: Der echte Saleria-Prompt (~5800 Tokens) passt in den Default."""
    from tower.llm_proxy import ANSWER_TOKEN_RESERVE, estimate_prompt_tokens

    from elder_berry.character.saleria import SaleriaEngine
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    db = MagicMock()
    db.list_all.return_value = []
    assistant = Assistant(
        llm=MagicMock(),
        actions_db=db,
        controller=MagicMock(),
        character=SaleriaEngine(),
        remote_commands=RemoteCommandHandler(ctx=HandlerContext()),
    )
    prompt = assistant._build_system_prompt()
    estimated = estimate_prompt_tokens([{"role": "system", "content": prompt}])
    assert estimated > 4096  # der alte Ollama-Default war zu klein
    assert estimated + ANSWER_TOKEN_RESERVE < DEFAULT_NUM_CTX


# =============================================================================
# F3: TTS-Ausfall im Privatmodus -> Text ohne Alarm, kein ElevenLabs
# =============================================================================


def _router(privacy_on: bool) -> tuple[TTSRouter, AsyncMock, MagicMock]:
    elevenlabs = MagicMock()
    elevenlabs.synthesize = AsyncMock(return_value=b"mp3")
    tower = MagicMock()
    tower.tts = AsyncMock(side_effect=TowerAgentError("Tower TTS fehlgeschlagen: 500"))
    router = TTSRouter(
        elevenlabs=elevenlabs,
        tower=tower,
        privacy_state=PrivacyState(enabled=privacy_on),
    )
    return router, elevenlabs.synthesize, tower


def test_privacy_tts_failure_raises_privacy_error_without_elevenlabs(tmp_path):
    router, el_synth, tower = _router(privacy_on=True)
    with pytest.raises(PrivacyTTSUnavailable):
        router.generate_audio("Hallo", tmp_path / "a.wav", emotion="neutral")
    el_synth.assert_not_called()
    tower.tts.assert_awaited_once()


def test_privacy_error_is_tts_unavailable_subclass():
    assert issubclass(PrivacyTTSUnavailable, TTSUnavailableError)


def test_non_privacy_still_uses_elevenlabs(tmp_path):
    router, el_synth, _ = _router(privacy_on=False)
    path = router.generate_audio("Hallo", tmp_path / "a.wav")
    el_synth.assert_awaited_once()
    assert path.read_bytes() == b"mp3"


def _assistant_with_tts(tts) -> Assistant:
    db = MagicMock()
    db.list_all.return_value = []
    return Assistant(llm=MagicMock(), actions_db=db, controller=MagicMock(), tts=tts)


def test_assistant_privacy_tts_failure_warning_not_error(tmp_path, caplog):
    router, el_synth, _ = _router(privacy_on=True)
    caplog.set_level(logging.WARNING)
    result = _assistant_with_tts(router)._tts_to_file(
        "Hallo", tmp_path / "a.wav", "neutral"
    )
    assert result is None
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("Privatmodus" in r.getMessage() for r in caplog.records)
    el_synth.assert_not_called()


def test_assistant_other_tts_failure_still_error(tmp_path, caplog):
    tts = MagicMock()
    tts.generate_audio.side_effect = TTSUnavailableError("ElevenLabs + Tower down")
    caplog.set_level(logging.WARNING)
    assert (
        _assistant_with_tts(tts)._tts_to_file("Hallo", tmp_path / "a.wav", None) is None
    )
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_assistant_process_privacy_tts_failure_still_returns_text(tmp_path, caplog):
    router, _, _ = _router(privacy_on=True)
    llm = MagicMock()
    llm.generate.return_value = "Hallo, ich bin Saleria."
    db = MagicMock()
    db.list_all.return_value = []
    assistant = Assistant(llm=llm, actions_db=db, controller=MagicMock(), tts=router)
    caplog.set_level(logging.WARNING)
    result = assistant.process("wer bist du?", audio_output=tmp_path / "out.wav")
    assert "Saleria" in result.response
    assert result.audio_path is None
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_repo_voice_files_exist():
    voices = (
        Path(ts.__file__).resolve().parents[1]
        / "src"
        / "elder_berry"
        / "tts"
        / "voices"
    )
    assert (voices / "saleria-neutral.wav").exists()
