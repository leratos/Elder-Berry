"""Ende-zu-Ende-Tests F16 über die MatrixBridge (#1790 E3b/E5).

Echter Router, echter Kontakt-Handler, echte SQLite, ConversationListStore;
nur Channel und LLM sind Attrappen. Kontakte ohne vcard_uid -> lokaler Pfad
(der Nextcloud-Pfad ist in test_contact_update_flow.py abgedeckt).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.bridge import MatrixBridge
from elder_berry.comms.commands.base import HandlerContext
from elder_berry.comms.message_channel import IncomingMessage, MessageChannel
from elder_berry.comms.pending_initiative import PendingInitiative, PendingInitiativeStore
from elder_berry.comms.remote_commands import RemoteCommandHandler
from elder_berry.core.assistant import AssistantResult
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


def _msg(body: str) -> IncomingMessage:
    return IncomingMessage(sender=USER, room_id=ROOM, body=body, timestamp=time.time())


@pytest.fixture
def env(tmp_path: Path):
    store = ContactStore(db_path=tmp_path / "c.db")
    rc = RemoteCommandHandler(ctx=HandlerContext(contact_store=store, default_user_id=USER))
    ch = _Channel()
    assistant = MagicMock()
    initiative = PendingInitiativeStore()
    bridge = MatrixBridge(
        channel=ch,
        assistant=assistant,
        allowed_senders=frozenset({USER}),
        remote_commands=rc,
        conversation_lists=ConversationListStore(),
        pending_initiative_store=initiative,
    )
    bridge._start_time = 0.0
    yield store, ch, bridge, assistant, initiative
    store.close()


def _say(bridge: MatrixBridge, text: str) -> None:
    asyncio.run(bridge._handle_message(_msg(text)))


def test_typed_change_asks_then_ja_writes(env) -> None:
    store, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    _say(bridge, "ändere die Adresse von Zuhause auf Neu 2, 22222 B")
    assert "Speichern? (ja/nein)" in ch.sent[-1]
    assert store.get_by_id(c.id).address == "Alt 1, 11111 A"
    _say(bridge, "ja")
    assert "Gespeichert" in ch.sent[-1]
    assert store.get_by_id(c.id).address == "Neu 2, 22222 B"


def test_nein_changes_nothing(env) -> None:
    store, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    _say(bridge, "ändere die Adresse von Zuhause auf Neu 2, 22222 B")
    _say(bridge, "nein")
    assert store.get_by_id(c.id).address == "Alt 1, 11111 A"


def test_ambiguous_name_pick_number_continues_to_confirmation(env) -> None:
    store, ch, bridge, _, _ = env
    store.add(USER, "Lisa Meier", address="A 1, 11111 X")
    b = store.add(USER, "Lisa Schulz", address="B 1, 11111 X")
    _say(bridge, "ändere die Adresse von Lisa auf Neu 2, 22222 B")
    assert "Welchen nehmen? Nummer oder Name." in ch.sent[-1]
    _say(bridge, "2")
    assert "Lisa Schulz" in ch.sent[-1] and "Speichern? (ja/nein)" in ch.sent[-1]
    _say(bridge, "ja")
    assert store.get_by_id(b.id).address == "Neu 2, 22222 B"


def test_search_list_pick_shows_detail(env) -> None:
    store, ch, bridge, _, _ = env
    store.add(USER, "Lisa", role="Freundin")
    _say(bridge, "kontakte suche Lisa")
    assert "1. Lisa – Freundin" in ch.sent[-1]
    _say(bridge, "1")
    assert ch.sent[-1].startswith("📇 Lisa") and "Rolle: Freundin" in ch.sent[-1]


def test_initiative_cannot_trigger_contact_update(env) -> None:
    """contact_update steht NICHT in SAFE_PROPOSABLE_COMMANDS (Enrichment)."""
    store, ch, bridge, _, initiative = env
    c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    initiative.set(
        USER,
        PendingInitiative(
            proposed_command="ändere die Adresse von Zuhause auf Böse 6, 66666 X",
            question="?",
        ),
    )
    _say(bridge, "ja")
    assert "nicht automatisch" in ch.sent[-1]
    assert store.get_by_id(c.id).address == "Alt 1, 11111 A"
    assert bridge._pending.get(USER) is None


def test_llm_remote_command_only_proposes(env) -> None:
    store, ch, bridge, assistant, _ = env
    c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    assistant.process.return_value = AssistantResult(
        response="Ich ändere das.",
        action_executed="remote_command",
        action_success=True,
        action_params={"command": "kontakt Zuhause: adresse=Neu 2, 22222 B"},
    )
    _say(bridge, "trag bei zuhause die neue adresse ein")
    assert "Speichern? (ja/nein)" in ch.sent[-1]
    assert store.get_by_id(c.id).address == "Alt 1, 11111 A"


def test_busy_sync_keeps_confirmation_open_over_bridge(env) -> None:
    """#1822: Sync belegt -> Bestätigung bleibt offen, zweites "ja" speichert."""
    from elder_berry.tools.carddav_sync import exclusive_sync

    store, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    _say(bridge, "ändere die Adresse von Zuhause auf Neu 2, 22222 B")
    with exclusive_sync("anderer Sync"):
        _say(bridge, "ja")
    assert "läuft gerade" in ch.sent[-1]
    assert bridge._pending.get(USER) is not None
    assert store.get_by_id(c.id).address == "Alt 1, 11111 A"
    _say(bridge, "ja")
    assert store.get_by_id(c.id).address == "Neu 2, 22222 B"
    assert bridge._pending.get(USER) is None


def test_crash_on_confirm_clears_and_reports(env) -> None:
    from unittest.mock import patch

    store, ch, bridge, _, _ = env
    store.add(USER, "Zuhause", address="Alt 1, 11111 A")
    _say(bridge, "ändere die Adresse von Zuhause auf Neu 2, 22222 B")
    handler = bridge._remote_commands.get_handler("contact")
    with patch.object(handler, "execute_update_confirmed", side_effect=RuntimeError("kaputt")):
        _say(bridge, "ja")
    assert "fehlgeschlagen: RuntimeError" in ch.sent[-1]
    assert bridge._pending.get(USER) is None


def test_pick_with_broken_item_is_reported(env) -> None:
    store, ch, bridge, _, _ = env
    asyncio.run(bridge._handler._dispatch_contact_pick(_msg("1"), {"id": "x"}))
    assert "finde ich nicht mehr" in ch.sent[-1]


def test_rejected_conversational_match_reaches_llm(env) -> None:
    """Codex PR #456: Regex trifft, Parser lehnt ab -> Fallthrough ans LLM."""
    store, ch, bridge, assistant, _ = env
    assistant.process.return_value = AssistantResult(
        response="Schau gleich rein.", action_executed=None, action_success=False
    )
    _say(bridge, "Neue Mail von Chef ist da")
    assistant.process.assert_called_once()
    assert ch.sent[-1] == "Schau gleich rein."
