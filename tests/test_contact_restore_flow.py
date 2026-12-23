"""Tests für ContactRestoreFlow und create_vcard (F20 E3-E6, elder-berry#1945).

Fake-Nextcloud (tests/fake_carddav.py) mit 409 bei vorhandener UID und
Ablehnung ohne UID. Kein Nachweis gegen die Produktivinstanz.
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.commands.contact_commands import ContactCommandHandler  # noqa: E402
from elder_berry.comms.commands.contact_restore_flow import ContactRestoreFlow  # noqa: E402
from elder_berry.tools.carddav_sync import CardDAVSyncClient, exclusive_sync  # noqa: E402
from elder_berry.tools.deleted_contact_archive import DeletedContactArchive  # noqa: E402
from tests.fake_carddav import (  # noqa: E402
    BASE,
    HOST,
    USER,
    FakeCardDAV,
    archived,
    make_client,
    make_store,
    vc,
)

PHOTO = "PHOTO;ENCODING=b;TYPE=JPEG:QUJD"
LISA = vc(
    "uuid-l", "Lisa", "TEL;TYPE=CELL:0170 1", "ADR;TYPE=HOME:;;Alte Str. 1;Leipzig;;04109;",
    "NOTE:wichtige Person", "X-ELDERBERRY-ROLE:Freundin", "X-ELDERBERRY-FORMALITY:locker", PHOTO,
)  # fmt: skip


class Env:
    """Handler mit echter SQLite, Archiv und Fake-Nextcloud."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        #: Eigene id je Kopie: Die Windows-Uhr liefert sonst gleiche Dateinamen.
        self._backup_ids = itertools.count(100)
        self.store = make_store(tmp_path)
        self.nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna")})
        self.client = make_client()
        self.handler = ContactCommandHandler(self.store, USER, self.client)

    def say(self, command: str, text: str):
        return self.nc.run(lambda: self.handler.execute(command, text))

    def ask(self, text: str = "kontakt wiederherstellen Lisa"):
        return self.say("contact_restore", text)

    def yes(self, question):
        assert question.pending_confirmation, question.text
        data = dict(question.pending_data)
        return self.nc.run(lambda: self.handler.execute_restore_confirmed(data))

    def sync(self):
        return self.nc.run(lambda: self.client.sync(self.store, USER))

    def delete(self, name: str):
        question = self.say("contact_delete", f"kontakt löschen {name}")
        data = dict(question.pending_data)
        return self.nc.run(lambda: self.handler.execute_delete_confirmed(data))

    def backup(self, text: str, days_ago: float = 0) -> str:
        when = datetime.now(timezone.utc) - timedelta(days=days_ago)
        folder = self.tmp_path / "deleted_contacts"
        return DeletedContactArchive(folder, clock=lambda: when).save(next(self._backup_ids), text).stem

    def local(self, name: str = "Lisa"):
        return self.store.find_by_name(USER, name)


@pytest.fixture
def env(tmp_path: Path):
    e = Env(tmp_path)
    yield e
    e.store.close()


# ── Rundläufe ─────────────────────────────────────────────────────────


def test_roundtrip_after_delete_via_saleria(env) -> None:
    env.nc.add("lisa.vcf", LISA)
    env.sync()
    before = env.local()
    deleted = env.delete("Lisa")
    assert deleted.text == (
        "🗑️ Lisa gelöscht (Nextcloud und lokal).\n"
        "Zurückholen geht 30 Tage lang mit 'kontakt wiederherstellen Lisa'."
    )
    question = env.ask()
    assert question.text.startswith("🗂️ Lisa – Freundin, 0170 1, Leipzig, gelöscht am ")
    assert question.text.endswith(
        ", mit Foto. In Nextcloud und bei mir wiederherstellen? (ja/nein)"
    )
    assert set(question.pending_data) == {"action_type", "key", "name"}
    assert env.nc.puts == []
    done = env.yes(question)
    assert done.success and done.text == "🗂️ Lisa ist wieder da (Nextcloud und lokal)."
    [(href, headers)] = env.nc.puts
    assert headers["If-None-Match"] == "*" and "If-Match" not in headers
    assert env.nc.cards[href] == LISA
    after = env.local()
    for field in ("role", "formality", "notes", "phones", "address", "vcard_uid"):
        assert getattr(after, field) == getattr(before, field), field
    assert "alles aktuell" in str(env.sync())
    assert len(env.nc.puts) == 1
    assert len(archived(env.tmp_path)) == 1  # Kopie bleibt liegen


def test_roundtrip_after_delete_in_nextcloud_has_no_photo(env) -> None:
    env.nc.add("lisa.vcf", LISA)
    env.sync()
    env.nc.remove("lisa.vcf")
    env.sync()
    assert env.local() is None
    question = env.ask()
    assert ", ohne Foto. In Nextcloud" in question.text
    done = env.yes(question)
    assert done.success
    lisa = env.local()
    assert (lisa.role, lisa.formality, lisa.notes) == ("Freundin", "locker", "wichtige Person")
    assert "alles aktuell" in str(env.sync()) and len(env.nc.puts) == 1


def test_roundtrip_local_only_contact(env) -> None:
    env.store.add(USER, "Lisa", role="Nachbarin")
    done = env.delete("Lisa")
    assert "Zurückholen geht 30 Tage" in done.text
    done = env.yes(env.ask())
    assert done.success
    assert env.local().role == "Nachbarin" and len(env.nc.cards) == 2


def test_card_without_uid(env) -> None:
    env.nc.add("lisa.vcf", vc("", "Lisa", PHOTO))
    env.sync()
    env.delete("Lisa")
    done = env.yes(env.ask())
    assert done.success
    [(href, _)] = env.nc.puts
    assert "\r\nUID:elderberry-restored-" in env.nc.cards[href]
    assert env.local().vcard_uid.startswith("elderberry-restored-")
    env.sync()
    assert len(env.nc.puts) == 1


def test_card_changed_by_server_is_what_counts_locally(env) -> None:
    env.backup(LISA)
    env.nc.on_store = lambda t: t.replace("wichtige Person", "vom Server")
    done = env.yes(env.ask())
    assert done.success
    assert env.local().notes == "vom Server"


@pytest.mark.parametrize("uid", ["a/b", "../../x", "mit Leer zeichen", "Müller", "a?b#c%2e"])
def test_uid_never_reaches_the_address(env, uid: str) -> None:
    env.backup(vc(uid, "Lisa"))
    done = env.yes(env.ask())
    assert done.success
    [(href, _)] = env.nc.puts
    assert href.startswith(f"{BASE}elderberry-restored-") and href.endswith(".vcf")
    assert "/" not in href[len(BASE):] and ".." not in href
    assert env.local().vcard_uid == uid


# ── Nie überschreiben ─────────────────────────────────────────────────


def test_existing_name_changes_nothing(env) -> None:
    env.backup(LISA)
    env.store.add(USER, "LISA")
    r = env.ask()
    assert r.text == "📇 LISA gibt es schon, ich habe nichts geändert."
    assert not r.pending_confirmation


def test_existing_uid_under_new_name_changes_nothing(env) -> None:
    env.backup(LISA)
    env.store.add(USER, "Lisa Neu", vcard_uid="uuid-l")
    assert "Lisa Neu gibt es schon" in env.ask().text


@pytest.mark.parametrize("fields", [{"name": "Lisa"}, {"name": "Neu", "vcard_uid": "uuid-l"}])
def test_local_contact_appears_before_ja(env, fields) -> None:
    env.backup(LISA)
    question = env.ask()
    env.store.add(USER, **fields)
    done = env.yes(question)
    assert "gibt es schon" in done.text
    assert env.nc.puts == []


@pytest.mark.parametrize("before_question", [True, False])
def test_uid_already_in_nextcloud(env, before_question: bool) -> None:
    env.backup(LISA)
    if before_question:
        env.nc.add("andere.vcf", LISA)
    question = env.ask()
    if not before_question:
        env.nc.add("andere.vcf", LISA)
    done = env.yes(question)
    assert done.text == (
        "📇 Lisa ist schon in Nextcloud, ich habe nichts geändert. Mit 'kontakte sync' "
        "hole ich den Kontakt."
    )
    assert env.nc.puts == [] and env.local() is None


# ── Ablehnung und Fehler ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, "abgelehnt (HTTP 403), vermutlich die Firewall. Die Sicherung ist noch da."),
        (409, "ist schon in Nextcloud, ich habe nichts geändert"),
        (412, "ist schon in Nextcloud, ich habe nichts geändert"),
        (500, "abgelehnt (HTTP 500). Die Sicherung ist noch da."),
    ],
)
def test_rejected_put(env, status: int, expected: str) -> None:
    env.backup(LISA)
    env.nc.put_status = status
    done = env.yes(env.ask())
    assert not done.success and expected in done.text
    assert env.local() is None and len(archived(env.tmp_path)) == 1


def test_create_vcard_conflicts_come_from_the_server(env) -> None:
    env.nc.add("lisa.vcf", LISA)
    create = env.client.create_vcard
    assert env.nc.run(lambda: create(LISA, "uuid-l"))[1] == 409
    other = vc("u-2", "B")
    assert env.nc.run(lambda: create(other, "u-2")) == (env.client.restored_href("u-2"), 201)
    assert env.nc.run(lambda: create(other, "u-2"))[1] == 412
    assert env.client.restored_href("u-2").startswith(HOST + BASE)


def test_connection_error_is_not_uncertain(env) -> None:
    env.backup(LISA)
    env.nc.put_error = httpx.ConnectError("weg")
    done = env.yes(env.ask())
    assert "hat nicht geklappt" in done.text and "noch da" in done.text


def test_lookup_error_writes_nothing(env) -> None:
    env.backup(LISA)
    question = env.ask()
    env.nc.propfind_error = httpx.ConnectError("weg")
    done = env.yes(question)
    assert "nicht nachsehen" in done.text and env.nc.puts == []


def test_lost_answer_but_written(env) -> None:
    env.backup(LISA)
    env.nc.put_error = httpx.ReadTimeout("weg")
    env.nc.put_applies_before_error = True
    done = env.yes(env.ask())
    assert done.text == "🗂️ Lisa ist wieder da (Nextcloud und lokal)."


def test_lost_answer_not_written(env) -> None:
    env.backup(LISA)
    env.nc.put_error = httpx.ReadTimeout("weg")
    done = env.yes(env.ask())
    assert not done.success and "hat nicht geklappt" in done.text


@pytest.mark.parametrize("card", [LISA, vc("", "Lisa")])
def test_unclear_answer_then_second_ja_makes_no_copy(env, card: str) -> None:
    env.backup(card)
    question = env.ask()
    env.nc.put_error = httpx.ReadTimeout("weg")
    env.nc.put_applies_before_error = True
    env.nc.get_error = httpx.ConnectError("weg")
    # Die Prüfung vor dem PUT braucht hier kein GET (UID unbekannt).
    done = env.yes(question)
    assert "unklar, bitte in Nextcloud prüfen" in done.text
    assert env.local() is None and len(env.nc.cards) == 2
    env.nc.put_error = env.nc.get_error = None
    done = env.yes(question)
    assert "ist schon in Nextcloud" in done.text
    assert len(env.nc.cards) == 2


@pytest.mark.parametrize("how", ["get", "store"])
def test_local_refresh_fails_is_reported(env, how: str) -> None:
    env.backup(LISA)
    question = env.ask()
    if how == "get":
        env.nc.get_error = httpx.ConnectError("weg")
        done = env.yes(question)
    else:
        with patch.object(env.store, "add_or_update_by_vcard_uid", side_effect=OSError("voll")):
            done = env.yes(question)
    assert done.text == "🗂️ Lisa ist wieder in Nextcloud, bei mir holt es der nächste Sync."
    env.nc.get_error = None
    env.sync()
    assert env.local().role == "Freundin"


def test_backup_gone_before_ja(env) -> None:
    env.backup(LISA, days_ago=29.9999)
    question = env.ask()
    later = datetime.now(timezone.utc) + timedelta(days=1)
    folder = env.tmp_path / "deleted_contacts"
    flow = ContactRestoreFlow(
        env.store, USER, env.client, DeletedContactArchive(folder, clock=lambda: later)
    )
    done = env.nc.run(lambda: flow.confirm(question.pending_data))
    assert not done.success and "gibt es nicht mehr" in done.text and env.nc.puts == []


def test_busy_sync_keeps_question_open(env) -> None:
    env.backup(LISA)
    question = env.ask()
    with exclusive_sync("test"):
        busy = env.yes(question)
    assert busy.pending_confirmation and busy.pending_data == question.pending_data
    assert env.nc.puts == []
    done = env.yes(busy)
    assert done.success


def test_nextcloud_not_connected(env) -> None:
    env.backup(LISA)
    r = ContactCommandHandler(env.store, USER, None).execute(
        "contact_restore", "kontakt wiederherstellen Lisa"
    )
    assert not r.pending_confirmation and "nicht verbunden" in r.text


# ── Liste (E3) ────────────────────────────────────────────────────────


def test_list_text_order_and_hidden_existing(env) -> None:
    env.backup(vc("u-b", "Bert Beispiel"), days_ago=3)
    env.backup(LISA, days_ago=2)
    env.backup(LISA.replace(PHOTO + "\r\n", ""), days_ago=1)
    env.backup(vc("u-n", "anna"), days_ago=1)
    env.backup(vc("u-u", "Alter Name"), days_ago=1)
    env.store.add(USER, "Anna")
    env.store.add(USER, "Neuer Name", vcard_uid="u-u")
    r = env.ask("gelöschte kontakte")
    lines = r.text.splitlines()
    assert lines[0] == "🗂️ Gelöschte Kontakte (30 Tage):"
    assert lines[1].startswith("  1. Lisa, ") and "mit Foto" not in lines[1]
    assert lines[2].startswith("  2. Lisa, ") and lines[2].endswith(", mit Foto")
    assert lines[3].startswith("  3. Bert Beispiel, ")
    assert lines[4:] == ["Welchen zurückholen? Nummer."]
    assert r.list_type == "contact_pick"
    assert {i["command_name"] for i in r.list_items} == {"contact_restore"}


def test_list_shows_local_time(env) -> None:
    key = env.backup(LISA)
    when = datetime.strptime(key.split("-")[0], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    shown = when.astimezone().strftime("%d.%m. %H:%M")
    assert f"Lisa, {shown}, mit Foto" in env.ask("gelöschte kontakte").text
    assert f"gelöscht am {shown}, mit Foto" in env.ask().text


def test_list_is_limited_to_20(env) -> None:
    for i in range(23):
        env.backup(vc(f"u-{i}", f"Person {i}"), days_ago=i)
    r = env.ask("kontakte wiederherstellen")
    assert len(r.list_items) == 20 and "Person 19," in r.text and "Person 20," not in r.text
    assert "… und 3 weitere, bitte mit Namen fragen." in r.text


@pytest.mark.parametrize("make_folder", [True, False])
def test_empty_list(env, make_folder: bool) -> None:
    if make_folder:
        (env.tmp_path / "deleted_contacts").mkdir()
    r = env.ask("gelöschte kontakte")
    assert "keine gelöschten Kontakte" in r.text and "30 Tage" in r.text and not r.list_items


def test_name_with_several_copies_or_partial_hit_lists(env) -> None:
    env.backup(vc("u-1", "Max Meier"), days_ago=2)
    only_partial = env.ask("kontakt wiederherstellen max")
    assert not only_partial.pending_confirmation and len(only_partial.list_items) == 1
    env.backup(vc("u-1", "Max Meier"), days_ago=1)
    env.backup(vc("u-2", "Max Meiering"))
    exact = env.ask("kontakt wiederherstellen max meier")
    assert [i["name"] for i in exact.list_items] == ["Max Meier", "Max Meier"]


def test_exact_name_wins_over_partial(env) -> None:
    env.backup(vc("u-1", "Max"))
    env.backup(vc("u-2", "Max Meier"))
    assert "🗂️ Max, gelöscht" in env.ask("kontakt wiederherstellen Max").text


def test_nothing_found(env) -> None:
    r = env.ask("kontakt wiederherstellen Egon")
    assert r.text == (
        "Keine Sicherung zu 'Egon' gefunden. Ich hebe gelöschte Kontakte 30 Tage auf."
    )


@pytest.mark.parametrize("key", ["../../etc/passwd", "C:\\x", "20261223T140800000000Z-5", ""])
def test_bad_or_missing_key(env, key: str) -> None:
    r = env.ask(f"kontakt wiederherstellen @{key}")
    assert not r.pending_confirmation and env.nc.puts == []


def test_delete_hint_only_on_success(env) -> None:
    env.nc.add("lisa.vcf", LISA)
    env.sync()
    env.nc.delete_status = 403
    done = env.delete("Lisa")
    assert "Zurückholen" not in done.text


def test_uid_of_is_exact() -> None:
    assert CardDAVSyncClient.uid_of(LISA) == "uuid-l"
