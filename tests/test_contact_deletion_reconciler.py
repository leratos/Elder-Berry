"""Tests für den Lösch-Abgleich beim Pull (F17 E4) und den Reset (E5).

elder-berry#1906. Echte SQLite, CardDAVSyncClient gegen eine Fake-Nextcloud
(tests/fake_carddav.py). Fake-Tests sind kein Nachweis gegen die
Produktivinstanz.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.commands.contact_commands import ContactCommandHandler  # noqa: E402
from elder_berry.tools.carddav_sync import CardDAVSyncError, SyncResult  # noqa: E402
from elder_berry.tools.contact_deletion_reconciler import (  # noqa: E402
    MAX_AUTO_DELETIONS,
    ContactDeletionReconciler,
    RemoteSnapshot,
)
from tests.fake_carddav import (  # noqa: E402
    USER,
    FakeCardDAV,
    archived,
    make_client,
    make_store,
    vc,
)


@pytest.fixture
def store(tmp_path: Path):
    s = make_store(tmp_path)
    yield s
    s.close()


@pytest.fixture
def client():
    return make_client()


def _nc_with(n: int) -> tuple[FakeCardDAV, list[str]]:
    """Adressbuch mit Anna plus n Personen P0..Pn-1."""
    cards = {"anna.vcf": vc("uuid-anna", "Anna")}
    names = [f"Person {i}" for i in range(n)]
    for i, name in enumerate(names):
        cards[f"p{i}.vcf"] = vc(f"uuid-p{i}", name)
    return FakeCardDAV(cards), names


def _synced(nc: FakeCardDAV, client, store) -> None:
    nc.run(lambda: client.sync(store, USER))


def _drop(nc: FakeCardDAV, count: int) -> None:
    for i in range(count):
        nc.remove(f"p{i}.vcf")


# ── Grundregel ────────────────────────────────────────────────────────


def test_one_candidate_removed_and_archived(client, store, tmp_path, caplog) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    _drop(nc, 1)
    with caplog.at_level("INFO"):
        result = nc.run(lambda: client.sync(store, USER))
    assert store.find_by_name(USER, "Person 0") is None
    assert result.deleted == 1 and result.deleted_names == ["Person 0"]
    assert len(archived(tmp_path)) == 1
    assert "1 gelöscht" in caplog.text  # Abschlusszeile im Log
    assert "uuid-p0" in caplog.text  # INFO-Zeile mit Name und UID


def test_exactly_five_removed(client, store, tmp_path) -> None:
    nc, _ = _nc_with(MAX_AUTO_DELETIONS)
    _synced(nc, client, store)
    _drop(nc, MAX_AUTO_DELETIONS)
    result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 5
    assert [c.name for c in store.list_all(USER, limit=None)] == ["Anna"]
    assert len(archived(tmp_path)) == 5


def test_six_not_removed_brake(client, store, tmp_path, caplog) -> None:
    nc, names = _nc_with(MAX_AUTO_DELETIONS + 1)
    _synced(nc, client, store)
    _drop(nc, MAX_AUTO_DELETIONS + 1)
    with caplog.at_level("WARNING"):
        result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert sorted(n for _, n in result.pending_deletions) == sorted(names)
    assert len(store.list_all(USER, limit=None)) == 7
    assert archived(tmp_path) == []
    assert "6 Kontakte fehlen" in caplog.text


def test_empty_listing_removes_nothing(client, store, tmp_path, caplog) -> None:
    nc, _ = _nc_with(2)
    _synced(nc, client, store)
    nc.cards.clear()
    with caplog.at_level("WARNING"):
        result = nc.run(lambda: client.sync(store, USER))
    assert result.empty_listing and result.deleted == 0
    assert result.pending_deletions == []
    assert len(store.list_all(USER)) == 3
    assert "leeres Adressbuch" in caplog.text


def test_one_get_error_removes_nothing(client, store) -> None:
    nc, _ = _nc_with(2)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    nc.fail_get.add("p1.vcf")
    result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert store.find_by_name(USER, "Person 0") is not None


def test_propfind_error_removes_nothing(client, store) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    nc.propfind_error = httpx.ConnectError("weg")
    with pytest.raises(CardDAVSyncError):
        nc.run(lambda: client.sync(store, USER))
    assert store.find_by_name(USER, "Person 0") is not None


def test_local_only_contact_is_never_candidate(client, store) -> None:
    nc, _ = _nc_with(0)
    store.add(USER, "Nur Lokal")
    nc.run(lambda: client.pull_into(store, USER))
    assert store.find_by_name(USER, "Nur Lokal") is not None


def test_same_name_new_uid_is_relinked_not_deleted(client, store, tmp_path) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    nc.add("neu.vcf", vc("uuid-neu", "Person 0"))
    result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert store.find_by_name(USER, "Person 0").vcard_uid == "uuid-neu"
    assert archived(tmp_path) == []


def test_duplicate_uid_in_nc_keeps_local_contact(client, store) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.add("kopie.vcf", vc("uuid-p0", "Person 0 Kopie"))
    result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert store.find_by_name(USER, "Person 0") is not None


def test_failed_relink_does_not_delete(client, store) -> None:
    """Name kommt in den gepullten Daten vor -> nie Kandidat (Umhängen gescheitert)."""
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    nc.add("neu.vcf", vc("uuid-neu", "Person 0"))
    with patch.object(store, "update", side_effect=RuntimeError("db gesperrt")):
        result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert store.find_by_name(USER, "Person 0").vcard_uid == "uuid-p0"


def test_pull_into_reconciles_too(client, store) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    result = nc.run(lambda: client.pull_into(store, USER))
    assert result.deleted_names == ["Person 0"]


def test_reset_does_not_reconcile_but_backs_up(client, store, tmp_path) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    result = nc.run(lambda: client.reset_and_pull(store, USER))
    assert result.deleted_names == []  # kein E4-Abgleich im Reset
    assert len(archived(tmp_path)) == 1  # Leiche vorher gesichert


def test_archive_failure_keeps_contact(client, store, tmp_path) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    (tmp_path / "deleted_contacts").write_text("kein Ordner")
    result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert store.find_by_name(USER, "Person 0") is not None
    assert any("Person 0" in e for e in result.errors)


def test_without_archive_nothing_is_removed(store) -> None:
    store.add(USER, "Weg", vcard_uid="uuid-weg")
    store.add(USER, "Da", vcard_uid="uuid-da")
    snapshot = RemoteSnapshot.of([{"vcard_uid": "uuid-da", "name": "Da"}], [])
    result = SyncResult()
    ContactDeletionReconciler(store, USER, None).apply(snapshot, result)
    assert store.find_by_name(USER, "Weg") is not None
    assert result.errors


def test_snapshot_ignores_other_users(store) -> None:
    store.add("@fremd:m", "Fremd", vcard_uid="uuid-x")
    snapshot = RemoteSnapshot.of([{"vcard_uid": "uuid-da", "name": "Da"}], [])
    assert ContactDeletionReconciler(store, USER, None).candidates(snapshot) == []


def test_contact_stays_gone_after_two_more_syncs(client, store) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    for _ in range(3):
        _synced(nc, client, store)
    assert store.find_by_name(USER, "Person 0") is None
    assert nc.files() == ["anna.vcf"]


# ── Bremse bestätigen ────────────────────────────────────────────────


def test_confirm_brake_uses_fresh_listing(client, store) -> None:
    nc, _ = _nc_with(7)
    _synced(nc, client, store)
    _drop(nc, 6)
    first = nc.run(lambda: client.sync(store, USER))
    confirmed = {uid for uid, _ in first.pending_deletions}
    # Inzwischen: Person 0 ist zurück, Person 6 fehlt neu (nicht bestätigt).
    nc.add("p0.vcf", vc("uuid-p0", "Person 0"))
    nc.remove("p6.vcf")
    result = nc.run(lambda: client.prune_confirmed(store, USER, confirmed))
    assert sorted(result.deleted_names) == [f"Person {i}" for i in range(1, 6)]
    assert store.find_by_name(USER, "Person 0") is not None
    assert store.find_by_name(USER, "Person 6") is not None


def test_command_brake_question_then_ja(client, store) -> None:
    nc, _ = _nc_with(12)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    _drop(nc, 12)
    r = nc.run(lambda: handler.execute("contact_sync", "kontakte sync"))
    assert r.pending_confirmation
    assert r.pending_data["action_type"] == "contact_sync_prune"
    assert "In Nextcloud fehlen 12 Kontakte:" in r.text
    assert "und 2 weitere" in r.text and "(ja/nein)" in r.text
    done = nc.run(lambda: handler.execute_prune_confirmed(r.pending_data))
    assert done.success and "12 gelöscht" in done.text
    assert [c.name for c in store.list_all(USER, limit=None)] == ["Anna"]


def test_command_sync_pull_also_asks(client, store) -> None:
    nc, _ = _nc_with(6)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    _drop(nc, 6)
    r = nc.run(lambda: handler.execute("contact_sync", "kontakte sync pull"))
    assert r.pending_confirmation and "fehlen 6 Kontakte" in r.text


def test_command_sync_reports_removed_and_empty(client, store) -> None:
    nc, _ = _nc_with(1)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    nc.remove("p0.vcf")
    r = nc.run(lambda: handler.execute("contact_sync", "kontakte sync"))
    assert "In Nextcloud gelöscht, auch hier entfernt: Person 0" in r.text
    nc.cards.clear()
    r = nc.run(lambda: handler.execute("contact_sync", "kontakte sync"))
    assert "leeres Adressbuch" in r.text and not r.pending_confirmation


def test_confirm_prune_nothing_left(client, store) -> None:
    nc, _ = _nc_with(1)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    r = nc.run(lambda: handler.execute_prune_confirmed({"uids": ["uuid-p0"]}))
    assert "Nichts entfernt" in r.text
    assert store.find_by_name(USER, "Person 0") is not None


# ── Reset (E5) ───────────────────────────────────────────────────────


def test_reset_asks_with_count_and_local_names(client, store) -> None:
    nc, _ = _nc_with(1)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    store.add(USER, "Nur Lokal")
    r = nc.run(lambda: handler.execute("contact_sync", "kontakte sync reset"))
    assert r.pending_confirmation and r.pending_data["action_type"] == "contact_sync_reset"
    assert "alle 3 Kontakte" in r.text and "Nur Lokal" in r.text
    assert nc.deletes == [] and store.find_by_name(USER, "Nur Lokal") is not None


def test_reset_nein_changes_nothing(client, store) -> None:
    """Ohne Bestätigung läuft reset_and_pull nie (nein = PendingAction weg)."""
    nc, _ = _nc_with(1)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    with patch.object(client, "reset_and_pull") as reset:
        nc.run(lambda: handler.execute("contact_sync", "kontakte sync reset"))
    reset.assert_not_called()
    assert len(store.list_all(USER)) == 2


def test_reset_confirmed_backs_up_local_only(client, store, tmp_path) -> None:
    nc, _ = _nc_with(1)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    store.add(USER, "Nur Lokal", role="Nachbarin")
    done = nc.run(lambda: handler.execute_reset_confirmed({}))
    assert done.success
    assert store.find_by_name(USER, "Nur Lokal") is None
    files = archived(tmp_path)
    assert len(files) == 1 and "Nachbarin" in files[0].read_text(encoding="utf-8")


def test_reset_empty_listing_aborts(client, store) -> None:
    nc, _ = _nc_with(1)
    handler = ContactCommandHandler(store, USER, client)
    _synced(nc, client, store)
    nc.cards.clear()
    done = nc.run(lambda: handler.execute_reset_confirmed({}))
    assert not done.success and "keine Kontakte" in done.text
    assert len(store.list_all(USER)) == 2


def test_reset_backup_failure_aborts(client, store, tmp_path) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    store.add(USER, "Nur Lokal")
    (tmp_path / "deleted_contacts").write_text("kein Ordner")
    with pytest.raises(CardDAVSyncError, match="Sicherungskopie|nicht geschrieben"):
        nc.run(lambda: client.reset_and_pull(store, USER))
    assert store.find_by_name(USER, "Nur Lokal") is not None


def test_without_credentials_no_reconcile_no_empty_warning(store) -> None:
    from unittest.mock import MagicMock

    from elder_berry.tools.carddav_sync import CardDAVSyncClient

    ss = MagicMock()
    ss.get_or_none.return_value = None
    store.add(USER, "Lisa", vcard_uid="uuid-l")
    result = CardDAVSyncClient(secret_store=ss).pull_into(store, USER)
    assert not result.empty_listing and result.deleted == 0
    assert store.find_by_name(USER, "Lisa") is not None


def test_uid_still_listed_protects_even_if_name_differs(client, store) -> None:
    """B7: NC-UIDs werden VOR _apply_pulled erfasst. In NC umbenannt und das
    lokale Nachziehen scheitert -> UID ist im Listing, Kontakt bleibt."""
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    nc.add("p0.vcf", vc("uuid-p0", "Person Null Neu"))
    with patch.object(store, "update", side_effect=RuntimeError("db gesperrt")):
        result = nc.run(lambda: client.sync(store, USER))
    assert result.deleted == 0
    assert store.find_by_name(USER, "Person 0") is not None


def test_candidates_empty_for_empty_or_incomplete_snapshot(store) -> None:
    store.add(USER, "Lisa", vcard_uid="uuid-l")
    reconciler = ContactDeletionReconciler(store, USER, None)
    assert reconciler.candidates(RemoteSnapshot.of([], [])) == []
    other = [{"vcard_uid": "uuid-x", "name": "X"}]
    assert reconciler.candidates(RemoteSnapshot.of(other, ["kaputt.vcf"])) == []
    assert [c.name for c in reconciler.candidates(RemoteSnapshot.of(other, []))] == ["Lisa"]


# ── F17 N1/N2 (elder-berry#1920) ─────────────────────────────────────

_BROKEN_PHONES = '[{"type": null, "number": "1"}]'


def test_broken_contact_does_not_block_sync(client, store, tmp_path) -> None:
    """N1: _contact_to_vcard wirft -> Kontakt bleibt, gesunder wird entfernt,
    der Sync (inkl. Push) läuft weiter."""
    nc, _ = _nc_with(2)
    _synced(nc, client, store)
    broken = store.find_by_name(USER, "Person 0")
    store.update(broken.id, phones=_BROKEN_PHONES)
    store.add(USER, "Neu Lokal")
    nc.remove("p0.vcf")
    nc.remove("p1.vcf")
    result = nc.run(lambda: client.sync(store, USER))
    assert store.find_by_name(USER, "Person 0") is not None
    assert store.find_by_name(USER, "Person 1") is None
    assert result.deleted_names == ["Person 1"]
    assert any("Person 0" in e and "nicht entfernt" in e for e in result.errors)
    assert store.find_by_name(USER, "Neu Lokal").vcard_uid  # Push lief
    assert len(archived(tmp_path)) == 1


def test_broken_local_contact_aborts_reset(client, store) -> None:
    nc, _ = _nc_with(1)
    _synced(nc, client, store)
    store.add(USER, "Kaputt", phones=_BROKEN_PHONES)
    with pytest.raises(CardDAVSyncError, match="nicht als vCard sicherbar"):
        nc.run(lambda: client.reset_and_pull(store, USER))
    assert len(store.list_all(USER)) == 3  # Anna, Person 0, Kaputt


def test_backup_of_filename_uid_restores_cleanly(client, store, tmp_path) -> None:
    """N2: vCard ohne UID (lokal href:b) -> Sicherung -> Import -> sync ->
    fetch_vcard findet den Kontakt."""
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna"), "b.vcf": vc("", "Bert")})
    _synced(nc, client, store)
    assert store.find_by_name(USER, "Bert").vcard_uid == "href:b"
    nc.remove("b.vcf")
    _synced(nc, client, store)
    assert store.find_by_name(USER, "Bert") is None
    backup = archived(tmp_path)[0].read_bytes().decode("utf-8")  # CRLF erhalten
    assert "href:" not in backup
    nc.add("import-xyz.vcf", backup)
    _synced(nc, client, store)
    bert = store.find_by_name(USER, "Bert")
    assert bert is not None and bert.vcard_uid.startswith("elderberry-restored-")
    fetched = nc.run(lambda: client.fetch_vcard(bert.vcard_uid))
    assert fetched is not None and fetched.href.endswith("import-xyz.vcf")
