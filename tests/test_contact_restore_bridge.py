"""Ende-zu-Ende "kontakt wiederherstellen" über die MatrixBridge (F20, #1945)."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.pending_initiative import PendingInitiative  # noqa: E402
from elder_berry.core.assistant import AssistantResult  # noqa: E402
from elder_berry.tools.deleted_contact_archive import DeletedContactArchive  # noqa: E402
from tests.fake_carddav import vc  # noqa: E402
from tests.test_contact_delete_bridge import USER, _say, env  # noqa: E402, F401

#: Eigene id je Kopie: Die Windows-Uhr liefert sonst gleiche Dateinamen.
_BACKUP_IDS = itertools.count(100)


def _backup(store, text: str, days_ago: int = 0) -> None:
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    folder = store.db_path.parent / "deleted_contacts"
    DeletedContactArchive(folder, clock=lambda: when).save(next(_BACKUP_IDS), text)


def _pick(assistant, index: int) -> None:
    assistant.process.return_value = AssistantResult(
        response="",
        action_executed="list_pick",
        action_success=True,
        action_params={"list_type": "contact_pick", "index": index},
    )


def test_delete_then_restore(env) -> None:  # noqa: F811
    store, nc, ch, bridge, _, _ = env
    for text in ("kontakte sync", "kontakt löschen Lisa", "ja"):
        _say(nc, bridge, text)
    assert "'kontakt wiederherstellen Lisa'" in ch.sent[-1]
    _say(nc, bridge, "kontakt wiederherstellen Lisa")
    assert "wiederherstellen? (ja/nein)" in ch.sent[-1] and nc.puts == []
    _say(nc, bridge, "ja")
    assert ch.sent[-1] == "🗂️ Lisa ist wieder da (Nextcloud und lokal)."
    assert store.find_by_name(USER, "Lisa") is not None
    assert bridge._pending.get(USER) is None


def test_nein_writes_nothing(env) -> None:  # noqa: F811
    store, nc, ch, bridge, _, _ = env
    _backup(store, vc("u-t", "Testperson"))
    _say(nc, bridge, "stelle den kontakt Testperson wieder her")
    assert "(ja/nein)" in ch.sent[-1]
    _say(nc, bridge, "nein")
    assert nc.puts == [] and store.find_by_name(USER, "Testperson") is None


def test_list_pick_by_number(env) -> None:  # noqa: F811
    store, nc, ch, bridge, _, _ = env
    _backup(store, vc("u-t", "Testperson Probe", "PHOTO;ENCODING=b:QUJD"), days_ago=2)
    _backup(store, vc("u-t", "Testperson Probe"))
    _say(nc, bridge, "gelöschte kontakte")
    _say(nc, bridge, "2")
    assert "mit Foto. In Nextcloud" in ch.sent[-1]
    _say(nc, bridge, "ja")
    assert "PHOTO" in next(t for t in nc.cards.values() if "u-t" in t)


def test_full_name_with_several_copies_asks_for_number(env) -> None:  # noqa: F811
    store, nc, ch, bridge, assistant, _ = env
    for days in (0, 2):
        _backup(store, vc("u-t", "Testperson Probe"), days_ago=days)
    _say(nc, bridge, "gelöschte kontakte")
    _say(nc, bridge, "Testperson Probe")
    assert "bitte mit Nummer" in ch.sent[-1] and bridge._pending.get(USER) is None
    assistant.process.assert_not_called()


def test_unique_full_name_is_picked_without_llm(env) -> None:  # noqa: F811
    store, nc, ch, bridge, assistant, _ = env
    _backup(store, vc("u-t", "Testperson Probe"))
    _backup(store, vc("u-b", "Bert Beispiel"))
    _say(nc, bridge, "gelöschte kontakte")
    _say(nc, bridge, "Bert Beispiel")
    assert "🗂️ Bert Beispiel, gelöscht am" in ch.sent[-1]
    assistant.process.assert_not_called()


@pytest.mark.parametrize(
    ("text", "asks_number"),
    [("nimm die Testperson", True), ("die ohne Foto", False)],
)
def test_llm_pick_never_takes_first_of_same_name(env, text, asks_number) -> None:  # noqa: F811
    store, nc, ch, bridge, assistant, _ = env
    for days in (0, 2):
        _backup(store, vc("u-t", "Testperson Probe"), days_ago=days)
    _say(nc, bridge, "gelöschte kontakte")
    _pick(assistant, 1)
    _say(nc, bridge, text)
    assert ("bitte mit Nummer" in ch.sent[-1]) is asks_number
    assert (bridge._pending.get(USER) is None) is asks_number
    assert nc.puts == []


def test_initiative_cannot_trigger_restore(env) -> None:  # noqa: F811
    store, nc, _, bridge, _, initiative = env
    _backup(store, vc("u-t", "Testperson"))
    initiative.set(
        USER,
        PendingInitiative(proposed_command="kontakt wiederherstellen Testperson", question="?"),
    )
    _say(nc, bridge, "ja")
    assert nc.puts == [] and bridge._pending.get(USER) is None
