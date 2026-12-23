"""Ende-zu-Ende-Tests F17 "Kontakte löschen" über die MatrixBridge.

elder-berry#1906. Echter Router, echter Kontakt-Handler, echte SQLite,
ConversationListStore, Fake-Nextcloud; nur Channel und LLM sind Attrappen.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.bridge import MatrixBridge  # noqa: E402
from elder_berry.comms.commands.base import HandlerContext  # noqa: E402
from elder_berry.comms.message_channel import IncomingMessage  # noqa: E402
from elder_berry.comms.pending_initiative import (  # noqa: E402
    PendingInitiative,
    PendingInitiativeStore,
)
from elder_berry.comms.remote_commands import RemoteCommandHandler  # noqa: E402
from elder_berry.core.assistant import AssistantResult  # noqa: E402
from elder_berry.tools.conversation_list_store import ConversationListStore  # noqa: E402
from tests.fake_carddav import FakeCardDAV, make_client, make_store, vc  # noqa: E402
from tests.test_contact_update_bridge import _Channel  # noqa: E402

USER = "@user:x"
ROOM = "!r:x"


def _msg(body: str) -> IncomingMessage:
    return IncomingMessage(sender=USER, room_id=ROOM, body=body, timestamp=time.time())


@pytest.fixture
def env(tmp_path: Path):
    store = make_store(tmp_path)
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna"), "lisa.vcf": vc("uuid-l", "Lisa")})
    client = make_client()
    rc = RemoteCommandHandler(
        ctx=HandlerContext(contact_store=store, default_user_id=USER, carddav_sync=client)
    )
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
    yield store, nc, ch, bridge, assistant, initiative
    store.close()


def _say(nc: FakeCardDAV, bridge: MatrixBridge, text: str) -> None:
    nc.run(lambda: asyncio.run(bridge._handle_message(_msg(text))))


def test_nextcloud_contact_ja_deletes_both(env) -> None:
    store, nc, ch, bridge, _, _ = env
    _say(nc, bridge, "kontakte sync")
    _say(nc, bridge, "lösche den kontakt Lisa")
    assert "In Nextcloud und bei mir löschen? (ja/nein)" in ch.sent[-1]
    assert nc.deletes == []
    _say(nc, bridge, "ja")
    assert ch.sent[-1] == (
        "🗑️ Lisa gelöscht (Nextcloud und lokal).\n"
        "Zurückholen geht 30 Tage lang mit 'kontakt wiederherstellen Lisa'."
    )
    assert nc.files() == ["anna.vcf"] and store.find_by_name(USER, "Lisa") is None
    assert bridge._pending.get(USER) is None


def test_nein_deletes_nothing(env) -> None:
    store, nc, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause")
    _say(nc, bridge, "kontakt löschen Zuhause")
    _say(nc, bridge, "nein")
    assert store.get_by_id(c.id) is not None and nc.deletes == []


def test_local_only_ja_deletes(env) -> None:
    store, nc, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause")
    _say(nc, bridge, "kontakt Zuhause löschen")
    assert "gibt es nur bei mir" in ch.sent[-1]
    _say(nc, bridge, "ja")
    assert store.get_by_id(c.id) is None


def test_ambiguous_name_list_pick_question_ja(env) -> None:
    store, nc, ch, bridge, _, _ = env
    a = store.add(USER, "Max Meier")
    b = store.add(USER, "Max Schulz")
    _say(nc, bridge, "kontakt löschen Max")
    assert "Welchen nehmen? Nummer oder Name." in ch.sent[-1]
    _say(nc, bridge, "2")
    assert "Max Schulz" in ch.sent[-1] and "Löschen? (ja/nein)" in ch.sent[-1]
    _say(nc, bridge, "ja")
    assert store.get_by_id(b.id) is None and store.get_by_id(a.id) is not None


def test_llm_remote_command_only_asks(env) -> None:
    store, nc, ch, bridge, assistant, _ = env
    c = store.add(USER, "Zuhause")
    assistant.process.return_value = AssistantResult(
        response="Ich lösche das.",
        action_executed="remote_command",
        action_success=True,
        action_params={"command": "kontakt löschen Zuhause"},
    )
    _say(nc, bridge, "weg mit zuhause")
    assert "Löschen? (ja/nein)" in ch.sent[-1]
    assert store.get_by_id(c.id) is not None


def test_llm_reset_only_asks(env) -> None:
    store, nc, ch, bridge, assistant, _ = env
    store.add(USER, "Nur Lokal")
    assistant.process.return_value = AssistantResult(
        response="Mache ich.",
        action_executed="remote_command",
        action_success=True,
        action_params={"command": "kontakte sync reset"},
    )
    _say(nc, bridge, "fang bitte noch mal ganz frisch an")
    assert "Fortfahren? (ja/nein)" in ch.sent[-1] and "Nur Lokal" in ch.sent[-1]
    assert store.find_by_name(USER, "Nur Lokal") is not None


def test_initiative_cannot_trigger_contact_delete(env) -> None:
    store, nc, ch, bridge, _, initiative = env
    c = store.add(USER, "Zuhause")
    initiative.set(
        USER, PendingInitiative(proposed_command="kontakt löschen Zuhause", question="?")
    )
    _say(nc, bridge, "ja")
    assert "nicht automatisch" in ch.sent[-1]
    assert store.get_by_id(c.id) is not None and bridge._pending.get(USER) is None


def test_pick_with_foreign_command_name_is_refused(env) -> None:
    store, nc, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause")
    item = {"id": c.id, "command": "kontakte sync reset", "command_name": "contact_sync"}
    asyncio.run(bridge._handler._dispatch_contact_pick(_msg("1"), item))
    assert "nicht ausführen" in ch.sent[-1]


def test_reset_over_bridge_nein_then_ja(env, tmp_path) -> None:
    store, nc, ch, bridge, _, _ = env
    _say(nc, bridge, "kontakte sync")
    store.add(USER, "Nur Lokal")
    _say(nc, bridge, "kontakte sync reset")
    _say(nc, bridge, "nein")
    assert store.find_by_name(USER, "Nur Lokal") is not None
    _say(nc, bridge, "kontakte sync reset")
    _say(nc, bridge, "ja")
    assert "Kontakte-Sync: 2 neu aus Nextcloud" in ch.sent[-1]
    assert store.find_by_name(USER, "Nur Lokal") is None
    assert len(list((tmp_path / "deleted_contacts").glob("*.vcf"))) == 1


def test_brake_over_bridge_ja(env) -> None:
    store, nc, ch, bridge, _, _ = env
    for i in range(6):
        nc.add(f"p{i}.vcf", vc(f"uuid-p{i}", f"Person {i}"))
    _say(nc, bridge, "kontakte sync")
    for i in range(6):
        nc.remove(f"p{i}.vcf")
    _say(nc, bridge, "kontakte sync")
    assert "In Nextcloud fehlen 6 Kontakte" in ch.sent[-1]
    assert len(store.list_all(USER)) == 8
    _say(nc, bridge, "ja")
    assert "6 gelöscht" in ch.sent[-1]
    assert sorted(c.name for c in store.list_all(USER)) == ["Anna", "Lisa"]


# ── F17 N3 (elder-berry#1920): Action-Sequence ──────────────────────


def test_sequence_step_with_question_is_failure(env) -> None:
    store, nc, ch, bridge, _, _ = env
    c = store.add(USER, "Zuhause")
    out = nc.run(
        lambda: asyncio.run(
            bridge._handler._execute_sub_command(0, "kontakt löschen Zuhause", _msg("x"))
        )
    )
    assert out.status == "failure" and "Bestaetigung" in out.reason
    assert store.get_by_id(c.id) is not None and bridge._pending.get(USER) is None


def test_sequence_brake_counts_sync_as_done(env) -> None:
    store, nc, ch, bridge, _, _ = env
    for i in range(6):
        nc.add(f"p{i}.vcf", vc(f"uuid-p{i}", f"Person {i}"))
    _say(nc, bridge, "kontakte sync")
    for i in range(6):
        nc.remove(f"p{i}.vcf")
    out = nc.run(
        lambda: asyncio.run(bridge._handler._execute_sub_command(0, "kontakte sync", _msg("x")))
    )
    assert out.status == "success"
    assert "wurde NICHT ausgeführt" in out.summary and "(ja/nein)" not in out.summary
    assert len(store.list_all(USER)) == 8
