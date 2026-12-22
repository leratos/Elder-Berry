"""STOPP-5 (#1836/#1837/#1838): Privacy-Aussperrung und Typ-Auswahl.

Ende-zu-Ende über die MatrixBridge mit echtem Router, echtem Kontakt- und
System-Handler, echtem PrivacyState und einer abschaltbaren Ollama-Probe.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.bridge import MatrixBridge
from elder_berry.comms.chat_history import ChatHistory
from elder_berry.comms.commands.base import HandlerContext
from elder_berry.comms.commands.help_sections import HELP_SECTIONS
from elder_berry.comms.commands.system_commands import PRIVACY_OFF_PATTERN
from elder_berry.comms.message_channel import IncomingMessage, MessageChannel
from elder_berry.comms.message_handlers import PRIVACY_LLM_UNAVAILABLE_NOTICE
from elder_berry.comms.remote_commands import RemoteCommandHandler
from elder_berry.core.assistant import AssistantResult
from elder_berry.core.privacy_state import PrivacyState
from elder_berry.llm.router import LocalLLMUnavailable
from elder_berry.tools.contact_store import ContactStore
from elder_berry.tools.conversation_list_store import ConversationListStore

USER = "@user:x"
ROOM = "!r:x"


class _Channel(MessageChannel):
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def send_text(self, room_id: str, text: str) -> None:
        self.sent.append(text)

    async def send_audio(self, room_id: str, audio_path: Path) -> None:
        return None

    async def send_image(self, room_id: str, image_path: Path) -> None:
        return None

    async def send_file(self, room_id: str, file_path: Path) -> None:
        return None

    def on_message(self, callback) -> None:
        return None

    async def sync_loop(self) -> None:
        return None

    def is_connected(self) -> bool:
        return True


class _Env:
    def __init__(self, tmp_path: Path) -> None:
        self.store = ContactStore(db_path=tmp_path / "c.db")
        self.privacy = PrivacyState()
        self.ollama_up = False
        rc = RemoteCommandHandler(
            ctx=HandlerContext(
                contact_store=self.store,
                default_user_id=USER,
                privacy_state=self.privacy,
                local_llm_probe=lambda: self.ollama_up,
            )
        )
        self.ch = _Channel()
        self.assistant = MagicMock()
        self.assistant.process.return_value = AssistantResult(
            response="Chat-Antwort.", action_executed=None, action_success=False
        )
        self.bridge = MatrixBridge(
            channel=self.ch,
            assistant=self.assistant,
            allowed_senders=frozenset({USER}),
            remote_commands=rc,
            conversation_lists=ConversationListStore(),
        )
        self.bridge._start_time = 0.0

    def say(self, text: str) -> str:
        msg = IncomingMessage(sender=USER, room_id=ROOM, body=text, timestamp=time.time())
        asyncio.run(self.bridge._handle_message(msg))
        return self.ch.sent[-1]

    def llm_says(self, command: str) -> None:
        self.assistant.process.return_value = AssistantResult(
            response="Mach ich.",
            action_executed="remote_command",
            action_success=True,
            action_params={"command": command},
        )


@pytest.fixture
def env(tmp_path: Path):
    e = _Env(tmp_path)
    yield e
    e.store.close()


def _max(env: _Env):
    return env.store.add(
        USER,
        "Max",
        phones=json.dumps(
            [
                {"type": "cell", "number": "0170 1"},
                {"type": "home", "number": "0341 2"},
                {"type": "work", "number": "0341 3"},
            ]
        ),
    )


# ── S5-1: Typ-Rückfrage als echte Auswahl (Live-Verlauf 22.12.) ─────────────


@pytest.mark.parametrize(("answer", "index"), [("privat", 1), ("1", 0), ("Arbeit", 2)])
def test_type_question_answer_continues_edit_and_privacy_stays_off(env, answer, index):
    c = _max(env)
    text = env.say("neue Nummer für Max: 0171 999")
    assert "1. Handy: 0170 1" in text and "2. privat: 0341 2" in text
    text = env.say(answer)
    assert "Speichern? (ja/nein)" in text
    assert env.privacy.is_enabled is False
    env.assistant.process.assert_not_called()
    env.say("ja")
    assert env.store.get_by_id(c.id).get_phones_list()[index]["number"] == "0171 999"


def test_bare_privat_without_list_never_switches_on(env):
    """PA2: "privat" ohne Kontext -> Chat, kein Privatmodus."""
    env.say("privat")
    assert env.privacy.is_enabled is False


# ── S5-1b: fehlender Wert -> ganzen Satz verlangen ───────────────────────────


def test_moved_without_target_asks_for_full_sentence(env):
    env.store.add(USER, "Testperson Elder", address="Alt 1, 11111 A")
    text = env.say("Testperson Elder ist umgezogen.")
    assert "Wohin ist Testperson Elder umgezogen?" in text
    assert "'Testperson Elder ist umgezogen nach Musterweg 3, 04109 Leipzig'" in text
    env.say("privat")
    assert env.privacy.is_enabled is False


def test_moved_unknown_person_is_chat(env):
    env.say("Bernd ist umgezogen.")
    env.assistant.process.assert_called_once()


def test_unclear_value_asks_for_full_sentence(env):
    env.store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    text = env.say("Zuhause ist umgezogen nach irgendwohin")
    assert "PLZ" in text and "Sag bitte den ganzen Satz" in text
    assert "Zuhause ist umgezogen nach Musterweg 3" in text


# ── S5-2: Privatmodus AUS ohne LLM ───────────────────────────────────────────

_OFF_FORMS = [
    "privacy aus",
    "privacy off",
    "privat aus",
    "privat ab",
    "privatmodus aus",
    "privatmodus ab",
    "schalte privat ab",
    "schalte den privatmodus aus",
    "schalte privacy-modus ab",
    "privatmodus beenden",
    "beende den privatmodus",
    "Privat aus.",
]


@pytest.mark.parametrize("text", _OFF_FORMS)
def test_off_forms_work_without_llm(env, text):
    env.privacy.enable()
    env.assistant.process.side_effect = LocalLLMUnavailable("Ollama 404")
    reply = env.say(text)
    assert env.privacy.is_enabled is False
    assert "AUS" in reply
    env.assistant.process.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "die Privatadresse ab morgen",
        "privat ab morgen",
        "ändere die Privatadresse ab sofort",
        "ich bin privat aus dem Haus",
        "privat",
    ],
)
def test_off_pattern_counter_examples(text):
    assert PRIVACY_OFF_PATTERN.match(text) is None


# ── S5-3: Einschalten nur mit Bestätigung bzw. erreichbarem lokalem LLM ─────


def test_llm_privacy_on_only_asks_and_nein_keeps_off(env):
    env.ollama_up = True
    env.llm_says("privatmodus an")
    text = env.say("ich will privat sein")
    assert "Privatmodus einschalten?" in text
    assert env.privacy.is_enabled is False
    env.say("nein")
    assert env.privacy.is_enabled is False


def test_llm_privacy_on_ja_with_local_llm_switches_on(env):
    env.ollama_up = True
    env.llm_says("privatmodus an")
    env.say("bitte nur lokal")
    env.say("ja")
    assert env.privacy.is_enabled is True


def test_ja_without_local_llm_is_refused(env):
    env.llm_says("privatmodus")
    env.say("mach privat")
    text = env.say("ja")
    assert "nicht erreichbar" in text and "NICHT eingeschaltet" in text
    assert env.privacy.is_enabled is False


def test_typed_privacy_on_without_local_llm_is_refused(env):
    """PA1."""
    text = env.say("privacy an")
    assert "Lokales Sprachmodell" in text and "NICHT eingeschaltet" in text
    assert env.privacy.is_enabled is False


def test_typed_privacy_on_with_local_llm_is_direct(env):
    env.ollama_up = True
    env.say("privacy an")
    assert env.privacy.is_enabled is True


# Codex PR #457: JEDER LLM-Pfad fragt nur (action_sequence, Multi-Line, Retry)


def test_llm_action_sequence_privacy_on_never_switches_on(env):
    env.ollama_up = True
    env.assistant.process.return_value = AssistantResult(
        response="Mach ich.",
        action_executed="action_sequence",
        action_success=True,
        action_params={
            "steps": [
                {"action": "remote_command", "params": {"command": "privacy an"}},
                {"action": "remote_command", "params": {"command": "status"}},
            ]
        },
    )
    env.say("mach privat und zeig status")
    assert env.privacy.is_enabled is False
    env.say("ja")
    assert env.privacy.is_enabled is False


def test_llm_multi_line_privacy_on_only_asks(env):
    env.ollama_up = True
    env.llm_says("privacy an\nstatus")
    text = env.say("privat und status bitte")
    assert env.privacy.is_enabled is False
    assert "Privatmodus einschalten?" in text
    env.say("nein")
    assert env.privacy.is_enabled is False


def test_llm_retry_privacy_on_only_asks(env):
    env.ollama_up = True
    env.llm_says("schalte bitte irgendwie den geheimen kram ein xyz")
    env.assistant.generate_raw.return_value = "privacy an"
    text = env.say("ich will privat sein")
    assert env.privacy.is_enabled is False
    assert "Privatmodus einschalten?" in text


@pytest.mark.parametrize("start_on", [True, False])
def test_llm_privacy_status_with_filler_never_switches(env, start_on):
    if start_on:
        env.privacy.enable()
    env.llm_says("bitte privacy status")
    env.say("bin ich privat?")
    assert env.privacy.is_enabled is start_on
    assert env.bridge._pending.get(USER) is None


def test_local_llm_probe_does_not_touch_network_at_startup(monkeypatch):
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[1] / "scripts" / "start_saleria.py"
    spec = importlib.util.spec_from_file_location("_start_saleria_probe", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "_start_saleria_probe", mod)
    spec.loader.exec_module(mod)

    calls: list[str] = []

    class _Router:
        @property
        def fallback_model_available(self) -> bool:
            calls.append("probe")
            raise OSError("ReadError")

    probe = mod._local_llm_probe(_Router())
    assert calls == []  # Bau der Probe loest KEINE Netzwerkprobe aus
    assert probe is not None
    assert probe() is False  # unerwarteter Fehler -> nicht erreichbar
    assert calls == ["probe"]
    assert mod._local_llm_probe(None) is None
    assert mod._local_llm_probe(object()) is None


def test_privacy_not_proposable():
    from elder_berry.comms.pending_initiative import SAFE_PROPOSABLE_COMMANDS

    assert "privacy" not in SAFE_PROPOSABLE_COMMANDS
    assert "privacy_off" not in SAFE_PROPOSABLE_COMMANDS


# ── S5-4: ehrlicher Hinweis statt RuntimeError, kein Alarm ──────────────────


def test_question_in_privacy_mode_without_llm_gets_notice(env, caplog):
    env.privacy.enable()
    env.assistant.process.side_effect = LocalLLMUnavailable("Ollama 404")
    with caplog.at_level(logging.INFO):
        text = env.say("erzähl mir einen Witz")
    assert text == PRIVACY_LLM_UNAVAILABLE_NOTICE
    assert "RuntimeError" not in text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_summary_failure_in_privacy_mode_is_silent(caplog):
    def summarizer(_old, _evicted):
        raise LocalLLMUnavailable("Ollama 404")

    history = ChatHistory(max_messages=2, summarizer=summarizer)
    with caplog.at_level(logging.INFO):
        history._run_summary("u", "", [])
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_local_llm_unavailable_is_still_a_runtime_error():
    assert issubclass(LocalLLMUnavailable, RuntimeError)


# ── S5-5: Hilfe ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("section", ["basis", "system"])
def test_help_names_privacy_commands(section):
    assert "privacy an" in HELP_SECTIONS[section]
    assert "privacy aus" in HELP_SECTIONS[section]
