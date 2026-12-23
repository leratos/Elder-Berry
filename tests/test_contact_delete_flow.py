"""Tests für ContactDeleteFlow (F17 E2, elder-berry#1906).

Fake-Nextcloud mit ETag und DELETE/If-Match (tests/fake_carddav.py). Geprüft:
vor "ja" kein DELETE; If-Match gesendet; 2xx, 404, 412, 403, 500,
ConnectError; Timeout mit Kontakt weg bzw. noch da; belegter Sync hält die
Bestätigung offen; nur lokaler Kontakt; inzwischen vergebene UID; NC nicht
verbunden; Sicherung scheitert -> kein DELETE; fremde user_id.
Fake-Tests sind kein Nachweis gegen die Produktivinstanz.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.commands.contact_commands import ContactCommandHandler  # noqa: E402
from elder_berry.comms.commands.contact_delete_flow import ContactDeleteFlow  # noqa: E402
from elder_berry.tools.carddav_sync import exclusive_sync  # noqa: E402
from tests.fake_carddav import (  # noqa: E402
    BASE,
    USER,
    FakeCardDAV,
    archived,
    make_client,
    make_store,
    vc,
)

LISA = vc(
    "uuid-l",
    "Lisa",
    "TEL;TYPE=CELL:0170 1",
    "ADR;TYPE=HOME:;;Alte Str. 1;Leipzig;;04109;",
    "PHOTO;ENCODING=b;TYPE=JPEG:QUJD",
)


@pytest.fixture
def store(tmp_path: Path):
    s = make_store(tmp_path)
    yield s
    s.close()


@pytest.fixture
def client():
    return make_client()


@pytest.fixture
def nc() -> FakeCardDAV:
    return FakeCardDAV({"lisa.vcf": LISA, "anna.vcf": vc("uuid-a", "Anna")})


@pytest.fixture
def lisa(nc, client, store):
    nc.run(lambda: client.sync(store, USER))
    contact = store.find_by_name(USER, "Lisa")
    store.update(contact.id, role="Freundin")
    return store.get_by_id(contact.id)


def _flow(store, client) -> ContactDeleteFlow:
    return ContactDeleteFlow(store, USER, client)


def _ask(nc, store, client, contact):
    return nc.run(lambda: _flow(store, client).propose(contact))


def _confirm(nc, store, client, data):
    return nc.run(lambda: _flow(store, client).confirm(data))


# ── Rückfrage ─────────────────────────────────────────────────────────


def test_question_has_features_and_no_delete_before_ja(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    assert r.pending_confirmation
    assert r.text == "🗑️ Lisa – Freundin, 0170 1, Leipzig. In Nextcloud und bei mir löschen? (ja/nein)"
    assert r.pending_data["action_type"] == "contact_delete"
    assert nc.deletes == []
    assert store.find_by_name(USER, "Lisa") is not None


def test_vcard_gone_in_nc_asks_local_only(nc, store, client, lisa) -> None:
    nc.remove("lisa.vcf")
    r = _ask(nc, store, client, lisa)
    assert "In Nextcloud gibt es Lisa nicht mehr. Auch bei mir löschen?" in r.text
    done = _confirm(nc, store, client, r.pending_data)
    assert done.success and store.find_by_name(USER, "Lisa") is None
    assert nc.deletes == []


def test_nc_gone_but_back_before_ja_deletes_nothing(nc, store, client, lisa) -> None:
    nc.remove("lisa.vcf")
    r = _ask(nc, store, client, lisa)
    nc.add("lisa.vcf", LISA)
    done = _confirm(nc, store, client, r.pending_data)
    assert "wieder in Nextcloud" in done.text
    assert store.find_by_name(USER, "Lisa") is not None


def test_nc_not_connected_refuses(store, lisa) -> None:
    r = ContactDeleteFlow(store, USER, None).propose(lisa)
    assert not r.pending_confirmation and "nicht verbunden" in r.text


def test_nc_unreachable_refuses(nc, store, client, lisa) -> None:
    nc.get_error = httpx.ConnectError("weg")
    r = _ask(nc, store, client, lisa)
    assert not r.pending_confirmation and "nicht erreichbar" in r.text


def test_ambiguous_uid_refuses(nc, store, client, lisa) -> None:
    nc.add("kopie.vcf", LISA)
    r = _ask(nc, store, client, lisa)
    assert not r.pending_confirmation and "nicht eindeutig" in r.text


def test_local_only_contact(nc, store, client, tmp_path) -> None:
    c = store.add(USER, "Nur Lokal", role="Nachbarin")
    r = _ask(nc, store, client, c)
    assert r.text == "🗑️ Nur Lokal – Nachbarin gibt es nur bei mir. Löschen? (ja/nein)"
    done = _confirm(nc, store, client, r.pending_data)
    assert done.success and "nur bei mir" in done.text
    assert store.get_by_id(c.id) is None
    assert nc.deletes == [] and len(archived(tmp_path)) == 1


def test_local_contact_got_uid_meanwhile(nc, store, client) -> None:
    c = store.add(USER, "Nur Lokal")
    r = _ask(nc, store, client, c)
    store.update(c.id, vcard_uid="elderberry-contact-1")
    done = _confirm(nc, store, client, r.pending_data)
    assert done.kind == "needs_input" and "inzwischen mit Nextcloud" in done.text
    assert store.get_by_id(c.id) is not None


# ── Ausführung ───────────────────────────────────────────────────────


def test_ja_deletes_with_if_match_then_local(nc, store, client, lisa, tmp_path) -> None:
    r = _ask(nc, store, client, lisa)
    done = _confirm(nc, store, client, r.pending_data)
    assert done.text == (
        "🗑️ Lisa gelöscht (Nextcloud und lokal).\n"
        "Zurückholen geht 30 Tage lang mit 'kontakt wiederherstellen Lisa'."
    )
    href, headers = nc.deletes[0]
    assert href == f"{BASE}lisa.vcf"
    assert headers["If-Match"] == r.pending_data["etag"]
    assert "User-Agent" in headers
    assert nc.files() == ["anna.vcf"]
    assert store.find_by_name(USER, "Lisa") is None
    files = archived(tmp_path)
    assert len(files) == 1 and "PHOTO" in files[0].read_text(encoding="utf-8")


def test_stays_gone_after_two_more_syncs(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    _confirm(nc, store, client, r.pending_data)
    for _ in range(2):
        nc.run(lambda: client.sync(store, USER))
    assert store.find_by_name(USER, "Lisa") is None
    assert nc.files() == ["anna.vcf"]


def test_412_changed_meanwhile_deletes_nothing(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    nc.add("lisa.vcf", LISA.replace("0170 1", "0170 2"))  # neues ETag
    done = _confirm(nc, store, client, r.pending_data)
    assert done.text.startswith("🗑️ ")
    assert "inzwischen in Nextcloud geändert" in done.text and done.kind == "needs_input"
    assert "lisa.vcf" in nc.files() and store.find_by_name(USER, "Lisa") is not None


@pytest.mark.parametrize("status", [404, 410])
def test_already_gone_deletes_local(nc, store, client, lisa, status) -> None:
    r = _ask(nc, store, client, lisa)
    nc.delete_status = status
    done = _confirm(nc, store, client, r.pending_data)
    assert done.success and "schon weg" in done.text
    assert store.find_by_name(USER, "Lisa") is None


@pytest.mark.parametrize("status", [403, 500])
def test_other_status_deletes_nothing(nc, store, client, lisa, status) -> None:
    r = _ask(nc, store, client, lisa)
    nc.delete_status = status
    done = _confirm(nc, store, client, r.pending_data)
    assert not done.success and f"HTTP {status}" in done.text
    assert store.find_by_name(USER, "Lisa") is not None


def test_connect_error_deletes_nothing(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    nc.delete_error = httpx.ConnectError("kein Netz")
    done = _confirm(nc, store, client, r.pending_data)
    assert not done.success and "nichts gelöscht" in done.text
    assert store.find_by_name(USER, "Lisa") is not None


def test_timeout_but_gone_deletes_local(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    nc.delete_error = httpx.ReadTimeout("Antwort weg")
    nc.delete_applies_before_error = True
    done = _confirm(nc, store, client, r.pending_data)
    assert done.success and store.find_by_name(USER, "Lisa") is None


def test_timeout_and_still_there_is_unclear(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    nc.delete_error = httpx.ReadTimeout("Antwort weg")
    done = _confirm(nc, store, client, r.pending_data)
    assert not done.success and "unklar" in done.text
    assert store.find_by_name(USER, "Lisa") is not None


def test_timeout_and_check_fails_is_unclear(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    nc.delete_error = httpx.ReadTimeout("Antwort weg")
    nc.get_error = httpx.ConnectError("auch weg")
    done = _confirm(nc, store, client, r.pending_data)
    assert "unklar" in done.text and store.find_by_name(USER, "Lisa") is not None


def test_busy_sync_keeps_confirmation_open(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    with exclusive_sync("anderer Sync"):
        busy = _confirm(nc, store, client, r.pending_data)
    assert busy.pending_confirmation and "läuft gerade" in busy.text
    assert nc.deletes == []
    done = _confirm(nc, store, client, busy.pending_data)
    assert done.success and store.find_by_name(USER, "Lisa") is None


def test_backup_failure_means_no_delete(nc, store, client, lisa, tmp_path) -> None:
    r = _ask(nc, store, client, lisa)
    (tmp_path / "deleted_contacts").write_text("kein Ordner")
    done = _confirm(nc, store, client, r.pending_data)
    assert not done.success and "Sicherungskopie" in done.text
    assert nc.deletes == [] and "lisa.vcf" in nc.files()


def test_local_delete_failure_is_reported_honestly(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    with patch.object(store, "delete_by_vcard_uid", side_effect=RuntimeError("gesperrt")):
        done = _confirm(nc, store, client, r.pending_data)
    assert "in Nextcloud gelöscht" in done.text and "nächste Sync" in done.text
    nc.run(lambda: client.sync(store, USER))  # E4 räumt auf
    assert store.find_by_name(USER, "Lisa") is None


def test_nc_disconnected_at_confirm_deletes_nothing(nc, store, client, lisa) -> None:
    r = _ask(nc, store, client, lisa)
    done = ContactDeleteFlow(store, USER, None).confirm(r.pending_data)
    assert not done.success and store.find_by_name(USER, "Lisa") is not None


# ── Handler: Namensauflösung ─────────────────────────────────────────


def test_other_users_contact_is_not_found(store, client) -> None:
    other = store.add("@fremd:m", "Lisa")
    handler = ContactCommandHandler(store, USER, client)
    r = handler.execute("contact_delete", f"kontakt löschen #{other.id}")
    assert r.kind == "needs_input" and "finde ich nicht" in r.text
    r = handler.execute("contact_delete", "kontakt löschen Lisa")
    assert r.kind == "needs_input" and not r.pending_confirmation


def test_fulltext_hit_always_lists(store, client) -> None:
    store.add(USER, "Lisa Weber", role="Schwester")
    handler = ContactCommandHandler(store, USER, client)
    r = handler.execute("contact_delete", "kontakt löschen Lisa")
    assert r.list_type == "contact_pick" and not r.pending_confirmation
    item = r.list_items[0]
    assert item["command"] == f"kontakt löschen #{item['id']}"
    assert item["command_name"] == "contact_delete"


def test_no_hit_is_needs_input_not_fallthrough(store, client) -> None:
    handler = ContactCommandHandler(store, USER, client)
    r = handler.execute("contact_delete", "kontakt löschen Bernd")
    assert r.kind == "needs_input" and not r.fallthrough


def test_bulk_delete_is_refused(store, client) -> None:
    store.add(USER, "Lisa")
    handler = ContactCommandHandler(store, USER, client)
    for text in ("lösche alle kontakte", "kontakte löschen alle", "kontakt löschen alle"):
        r = handler.execute("contact_delete", text)
        assert r.text == "Ich lösche Kontakte nur einzeln.", text
    assert store.find_by_name(USER, "Lisa") is not None


def test_broken_local_contact_is_refused_not_crashing(nc, store, client) -> None:
    """N1: Umwandlungsfehler -> Absage, nichts gelöscht."""
    c = store.add(USER, "Kaputt", phones='[{"type": null, "number": "1"}]')
    r = _ask(nc, store, client, c)
    done = _confirm(nc, store, client, r.pending_data)
    assert not done.success and "Sicherungskopie" in done.text
    assert store.get_by_id(c.id) is not None
