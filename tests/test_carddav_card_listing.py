"""Tests: CardDAV-Karten ohne ".vcf" in der Adresse (elder-berry#1930).

Nextcloud 35 legt beim Import über die Kontakte-App Karten unter einer
reinen UUID an. Früher filterte Saleria auf ".vcf", übersah diese Karten,
und der Lösch-Abgleich (F17) entfernte solche Kontakte lokal. Fake-Nextcloud
(tests/fake_carddav.py) mit getcontenttype; kein Nachweis gegen die
Produktivinstanz.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.commands.contact_commands import ContactCommandHandler  # noqa: E402
from elder_berry.tools.carddav_sync import CardDAVSyncClient, CardDAVSyncError  # noqa: E402
from tests.fake_carddav import (  # noqa: E402
    BASE,
    USER,
    FakeCardDAV,
    make_client,
    make_store,
    vc,
)

UUID = "3f2a9c1e-7b4d-4e8a-9c0f-1d2e3f4a5b6c"


@pytest.fixture
def store(tmp_path: Path):
    s = make_store(tmp_path)
    yield s
    s.close()


@pytest.fixture
def client() -> CardDAVSyncClient:
    return make_client()


def _sync(nc: FakeCardDAV, client, store):
    return nc.run(lambda: client.sync(store, USER))


# ── Listing ──────────────────────────────────────────────────────────


def test_card_without_extension_is_pulled(client, store) -> None:
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna"), UUID: vc("uuid-p", "Testperson Probe")})
    result = _sync(nc, client, store)
    assert result.pulled == 2 and result.errors == []
    assert store.find_by_name(USER, "Testperson Probe").vcard_uid == "uuid-p"


def test_second_sync_is_unchanged(client, store) -> None:
    nc = FakeCardDAV({UUID: vc("uuid-p", "Testperson Probe")})
    _sync(nc, client, store)
    result = _sync(nc, client, store)
    assert result.pulled == 0 and result.deleted == 0 and result.errors == []
    assert nc.puts == []


def test_collection_itself_is_not_read_as_card(client, store) -> None:
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna")})
    hrefs = nc.run(lambda: client._list_card_hrefs())
    assert hrefs == [f"{BASE}anna.vcf"]


def test_vcf_name_counts_even_without_content_type(client, store) -> None:
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna")})
    nc.send_content_type = False
    unknown: list[str] = []
    assert nc.run(lambda: client._list_card_hrefs(unknown=unknown)) == [f"{BASE}anna.vcf"]
    assert unknown == []


def test_content_type_is_case_insensitive(client) -> None:
    nc = FakeCardDAV({})
    nc.extra_entries.append((UUID, "TEXT/VCARD"))
    assert nc.run(lambda: client._list_card_hrefs()) == [f"{BASE}{UUID}"]


def test_card_without_uid_and_extension_maps_by_name(client, store) -> None:
    nc = FakeCardDAV({UUID: vc("", "Ohne UID")})
    _sync(nc, client, store)
    assert store.find_by_name(USER, "Ohne UID").vcard_uid == f"href:{UUID}"
    result = _sync(nc, client, store)
    assert result.deleted == 0 and nc.files() == [UUID]  # keine Kopie angelegt


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        (f"{BASE}abc.vcf", "abc"),
        (f"{BASE}{UUID}", UUID),
        (f"{BASE}a.vcf-kopie.vcf", "a.vcf-kopie"),
        (f"{BASE}a.vcfx", "a.vcfx"),
    ],
)
def test_href_filename_strips_only_trailing_extension(href, expected) -> None:
    assert CardDAVSyncClient._href_filename(href) == expected


# ── Kein falsches lokales Löschen mehr ───────────────────────────────


def test_reimported_contact_under_new_address_stays(client, store) -> None:
    """Gleiche UID, neue Adresse ohne Endung: bleibt lokal, Rolle/Notiz/Anrede
    erhalten, 0 gelöscht (vorher: lokal entfernt)."""
    # Die Notiz gehört seit F19 Nextcloud und steht deshalb in der Karte.
    card = vc("uuid-p", "Probe", "NOTE:nur ein Test")
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna"), "probe.vcf": card})
    _sync(nc, client, store)
    probe = store.find_by_name(USER, "Probe")
    store.update(probe.id, role="Testerin", formality="locker")
    nc.remove("probe.vcf")
    nc.add(UUID, card)
    result = _sync(nc, client, store)
    assert result.deleted == 0
    kept = store.find_by_name(USER, "Probe")
    assert kept is not None and kept.id == probe.id
    assert (kept.role, kept.notes, kept.formality) == ("Testerin", "nur ein Test", "locker")
    fetched = nc.run(lambda: client.fetch_vcard("uuid-p"))
    assert fetched is not None and fetched.href == f"{BASE}{UUID}"


def test_unknown_entry_blocks_reconcile(client, store) -> None:
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna"), "probe.vcf": vc("uuid-p", "Probe")})
    _sync(nc, client, store)
    nc.remove("probe.vcf")
    nc.extra_entries.append(("rätsel", None))
    result = _sync(nc, client, store)
    assert result.deleted == 0 and result.errors
    assert store.find_by_name(USER, "Probe") is not None


def test_unknown_entry_aborts_reset(client, store) -> None:
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna")})
    _sync(nc, client, store)
    store.add(USER, "Nur Lokal")
    nc.extra_entries.append(("rätsel", "application/octet-stream"))
    with pytest.raises(CardDAVSyncError, match="Reset abgebrochen"):
        nc.run(lambda: client.reset_and_pull(store, USER))
    assert store.find_by_name(USER, "Nur Lokal") is not None


# ── Ändern und Löschen über Saleria ──────────────────────────────────


def test_update_and_delete_card_without_extension(client, store) -> None:
    nc = FakeCardDAV({"anna.vcf": vc("uuid-a", "Anna"), UUID: vc("uuid-p", "Probe")})
    handler = ContactCommandHandler(store, USER, client)
    _sync(nc, client, store)

    r = nc.run(lambda: handler.execute("contact_update", "ändere die Adresse von Probe auf Weg 1, 12345 Ort"))
    assert r.pending_confirmation and r.pending_data["href"] == f"{BASE}{UUID}"
    done = nc.run(lambda: handler.execute_update_confirmed(r.pending_data))
    assert done.success
    assert "Weg 1" in nc.cards[f"{BASE}{UUID}"]

    r = nc.run(lambda: handler.execute("contact_delete", "kontakt löschen Probe"))
    assert "In Nextcloud und bei mir löschen?" in r.text
    done = nc.run(lambda: handler.execute_delete_confirmed(r.pending_data))
    assert done.text == (
        "🗑️ Probe gelöscht (Nextcloud und lokal).\n"
        "Zurückholen geht 30 Tage lang mit 'kontakt wiederherstellen Probe'."
    )
    assert nc.files() == ["anna.vcf"] and store.find_by_name(USER, "Probe") is None
    assert nc.deletes[0][0] == f"{BASE}{UUID}"
