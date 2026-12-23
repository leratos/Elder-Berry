"""Sync von Rolle, Anrede und Notiz samt Meldung (F19, elder-berry#1936).

Fake-Nextcloud mit ETag (tests/fake_carddav.py) und echte Temp-SQLite. Kein
Nachweis gegen die Produktivinstanz.
"""

from __future__ import annotations

import pytest

vobject = pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.commands.contact_update_flow import ContactUpdateFlow  # noqa: E402
from elder_berry.tools.carddav_sync import CardDAVSyncClient, SyncResult  # noqa: E402
from elder_berry.tools.contact_change import ContactChange  # noqa: E402
from tests.fake_carddav import (  # noqa: E402
    BASE,
    USER,
    FakeCardDAV,
    archived,
    make_client,
    make_store,
    vc,
)

ADR = "ADR:;;Weg 1;Leipzig;;04109;"
PHOTO = "PHOTO;ENCODING=b;TYPE=JPEG:QUJD"


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path)
    yield s
    s.close()


@pytest.fixture
def client() -> CardDAVSyncClient:
    return make_client()


def _sync(nc, client, store) -> SyncResult:
    return nc.run(lambda: client.sync(store, USER))


def _card(nc, name="l.vcf"):
    return vobject.readOne(nc.cards[f"{BASE}{name}"])


def _prop(card, name: str) -> str | None:
    lines = card.contents.get(f"x-elderberry-{name}", [])
    return str(lines[0].value) if lines else None


def _lisa(store):
    return store.find_by_name(USER, "Lisa")


# ── E1 Migration ─────────────────────────────────────────────────────


@pytest.mark.parametrize("sep", [" ", "\\n"])
@pytest.mark.parametrize("local", [{}, {"role": "Freundin", "notes": "wichtige Person"}])
def test_marker_migrates_once(client, store, sep, local) -> None:
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", f"NOTE:[Rolle: Freundin]{sep}wichtige Person")})
    if local:
        store.add(USER, "Lisa", vcard_uid="l", **local)
    result = _sync(nc, client, store)
    assert result.pushed == 1 and len(nc.puts) == 1
    assert "If-Match" in nc.puts[0][1]
    assert _card(nc).note.value == "wichtige Person"
    assert _prop(_card(nc), "role") == "Freundin"
    assert (_lisa(store).role, _lisa(store).notes) == ("Freundin", "wichtige Person")
    assert str(_sync(nc, client, store)) == "alles aktuell (1 Kontakt)"
    assert len(nc.puts) == 1


def test_only_marker_removes_note(client, store) -> None:
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "NOTE:[Rolle: Freundin]")})
    _sync(nc, client, store)
    assert not hasattr(_card(nc), "note")
    assert _prop(_card(nc), "role") == "Freundin"


@pytest.mark.parametrize(
    ("note", "role"),
    [("Siehe Plan [Rolle: Trauzeuge] am 3.5.", None), ("Rolle: Chef\nGuter Typ", "Chef")],
)
def test_foreign_note_stays_identical(client, store, note, role) -> None:
    escaped = note.replace("\n", "\\n")
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", f"NOTE:{escaped}")})
    for _ in range(2):
        _sync(nc, client, store)
    store.update(_lisa(store).id, formality="locker")  # erzwingt einen PUT
    _sync(nc, client, store)
    assert _card(nc).note.value == note
    assert _lisa(store).notes == note
    assert _prop(_card(nc), "role") == role


def test_nc_role_taken_only_when_local_empty(client, store) -> None:
    nc = FakeCardDAV(
        {
            "l.vcf": vc("l", "Lisa", "X-ELDERBERRY-ROLE:aus NC"),
            "m.vcf": vc("m", "Max", "X-ELDERBERRY-ROLE:aus NC"),
        }
    )
    store.add(USER, "Lisa", vcard_uid="l")
    store.add(USER, "Max", vcard_uid="m", role="lokal")
    _sync(nc, client, store)
    assert _lisa(store).role == "aus NC"
    assert store.find_by_name(USER, "Max").role == "lokal"
    assert _prop(_card(nc, "m.vcf"), "role") == "lokal"


def test_special_characters_in_role_roundtrip(client, store) -> None:
    role = "Chefin, Büro; 2. OG\nVertretung"
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa")})
    store.add(USER, "Lisa", vcard_uid="l", role=role)
    _sync(nc, client, store)
    assert _sync(nc, client, store).pushed == 0
    fresh = nc.run(lambda: client.pull_contacts(USER))
    assert fresh[0]["role"] == role


# ── E2 Notiz gehört Nextcloud ────────────────────────────────────────


def test_note_changed_then_emptied_in_nc(client, store) -> None:
    """B1: früher überschrieb der Sync die in NC geänderte Notiz."""
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "NOTE:alt")})
    _sync(nc, client, store)
    nc.add("l.vcf", vc("l", "Lisa", "NOTE:alt\\, mag Tee"))
    assert str(_sync(nc, client, store)) == "1 aus Nextcloud aktualisiert"
    assert _lisa(store).notes == "alt, mag Tee"
    nc.add("l.vcf", vc("l", "Lisa", "NOTE:"))
    assert _sync(nc, client, store).updated == 1
    assert _lisa(store).notes == ""
    _sync(nc, client, store)
    assert _lisa(store).notes == "" and nc.puts == []


def test_note_edit_over_saleria_keeps_marker_role(client, store) -> None:
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "NOTE:[Rolle: Freundin]\\nalt")})
    contact = store.add(USER, "Lisa", vcard_uid="l")
    flow = ContactUpdateFlow(store, USER, client)
    asked = nc.run(lambda: flow.propose(contact, ContactChange("note", "neu")))
    assert "alt → neu" in asked.text and "Rolle" not in asked.text
    nc.run(lambda: flow.confirm(asked.pending_data))
    assert _card(nc).note.value == "neu"
    assert _prop(_card(nc), "role") == "Freundin"
    assert (_lisa(store).role, _lisa(store).notes) == ("Freundin", "neu")
    assert _sync(nc, client, store).pushed == 0


class TestFirstLink:
    """Rein lokaler Kontakt wird per Namen erstmals verknüpft."""

    @pytest.mark.parametrize("nc_note", [(), ("NOTE:",), ("NOTE:[Rolle: Alt]",)])
    def test_empty_nc_note_is_filled_once(self, client, store, nc_note, tmp_path) -> None:
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", *nc_note)})
        result = _sync(nc, client, store)
        assert (result.pushed, result.created) == (1, 0)
        assert _card(nc).note.value == "nur lokal"
        assert (_lisa(store).vcard_uid, _lisa(store).notes) == ("l", "nur lokal")
        assert _sync(nc, client, store).unchanged == 1
        assert len(nc.puts) == 1 and nc.files() == ["l.vcf"]
        assert archived(tmp_path) == []

    def test_failed_fill_does_not_lose_the_note(self, client, store) -> None:
        """PUT scheitert: nicht verknüpft, sonst leerte der nächste Pull die Notiz."""
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa")})
        real_get, nc.get = nc.get, lambda url, **kw: _without_etag(real_get(url, **kw))
        assert _sync(nc, client, store).skipped == 1
        assert (_lisa(store).vcard_uid, _lisa(store).notes) == ("", "nur lokal")
        nc.get = real_get
        assert _sync(nc, client, store).pushed == 1
        assert _card(nc).note.value == "nur lokal" and _lisa(store).vcard_uid == "l"

    def test_pull_only_keeps_note_until_sync(self, client, store) -> None:
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa")})
        nc.run(lambda: client.pull_into(store, USER))
        assert _lisa(store).notes == "nur lokal" and nc.puts == []
        _sync(nc, client, store)
        assert _card(nc).note.value == "nur lokal"

    def test_note_filled_in_nc_between_pull_and_push(self, client, store) -> None:
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa")})
        real_get, gets = nc.get, []

        def get(url, **kw):
            gets.append(url)
            if len(gets) == 2:  # erster GET = Pull, zweiter = Push
                nc.add("l.vcf", vc("l", "Lisa", "NOTE:vom Handy"))
            return real_get(url, **kw)

        nc.get = get
        assert _sync(nc, client, store).skipped == 1
        assert nc.puts == [] and _lisa(store).notes == "nur lokal"

    def test_both_filled_nc_wins_local_archived(self, client, store, tmp_path, caplog) -> None:
        store.add(USER, "Lisa", notes="nur lokal", role="Freundin")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "NOTE:aus NC")})
        with caplog.at_level("WARNING"):
            _sync(nc, client, store)
        assert "lokaler Stand gesichert" in caplog.text
        assert _card(nc).note.value == "aus NC" == _lisa(store).notes
        assert _lisa(store).role == "Freundin"
        (backup,) = archived(tmp_path)
        assert "NOTE:nur lokal" in backup.read_text(encoding="utf-8")

    def test_no_backup_possible_changes_nothing(self, client, store, tmp_path) -> None:
        (tmp_path / "deleted_contacts").write_text("kein Ordner")
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "NOTE:aus NC")})
        result = _sync(nc, client, store)
        assert result.errors and _lisa(store).notes == "nur lokal"
        assert _card(nc).note.value == "aus NC"
        # Codex PR #462: auch keine Neuanlage als Duplikat.
        assert nc.files() == ["l.vcf"] and nc.puts == []
        assert _lisa(store).vcard_uid == ""

    @pytest.mark.parametrize("second", ["NOTE:von B", "NOTE:"])
    def test_second_card_same_name_does_not_take_pending_link(self, client, store, second) -> None:
        """Codex PR #462: A wartet auf die Notiz, B darf nicht dazwischen."""
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"a.vcf": vc("a", "Lisa"), "b.vcf": vc("b", "Lisa", second)})
        result = _sync(nc, client, store)
        assert (result.pushed, result.created, result.skipped) == (1, 0, 1)
        assert _card(nc, "a.vcf").note.value == "nur lokal"
        assert nc.cards[f"{BASE}b.vcf"] == vc("b", "Lisa", second)
        assert (_lisa(store).vcard_uid, _lisa(store).notes) == ("a", "nur lokal")

    def test_failed_backup_blocks_second_card_too(self, client, store, tmp_path) -> None:
        (tmp_path / "deleted_contacts").write_text("kein Ordner")
        store.add(USER, "Lisa", notes="nur lokal")
        nc = FakeCardDAV({"a.vcf": vc("a", "Lisa", "NOTE:von A"), "b.vcf": vc("b", "Lisa")})
        result = _sync(nc, client, store)
        assert result.errors and nc.puts == []
        assert (_lisa(store).vcard_uid, _lisa(store).notes) == ("", "nur lokal")

    def test_same_note_links_without_backup(self, client, store, tmp_path) -> None:
        store.add(USER, "Lisa", notes="gleich")
        nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "NOTE:gleich")})
        assert str(_sync(nc, client, store)) == "alles aktuell (1 Kontakt)"
        assert _lisa(store).vcard_uid == "l"
        assert archived(tmp_path) == [] and nc.puts == []


def _without_etag(resp):
    resp.headers = {}
    return resp


# ── E3 Push nur bei echter Abweichung ────────────────────────────────


def test_formality_there_and_back(client, store) -> None:
    """B3: locker -> förmlich kam ohne weitere Felder nicht an."""
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa")})
    _sync(nc, client, store)
    for value in ("locker", "förmlich"):
        store.update(_lisa(store).id, formality=value)
        assert str(_sync(nc, client, store)) == "1 in Nextcloud ergänzt"
        assert _prop(_card(nc), "formality") == value
    assert str(_sync(nc, client, store)) == "alles aktuell (1 Kontakt)"
    assert len(nc.puts) == 2


def test_dropped_properties_are_restored(client, store) -> None:
    plain = vc("l", "Lisa", PHOTO, ADR, "NOTE:Text", "X-FOO:bar")
    nc = FakeCardDAV({"l.vcf": plain})
    store.add(USER, "Lisa", vcard_uid="l", role="Freundin", formality="locker")
    _sync(nc, client, store)
    nc.add("l.vcf", plain)  # Handy hat die X-Eigenschaften verworfen
    assert _sync(nc, client, store).pushed == 1
    card = _card(nc)
    assert (_prop(card, "role"), _prop(card, "formality")) == ("Freundin", "locker")
    for name in ("x-elderberry-role", "x-elderberry-formality"):
        card.remove(card.contents[name][0])
    assert CardDAVSyncClient.same_content(plain, card.serialize())


def test_sync_pull_does_not_reset_formality_missing_in_nc(client, store) -> None:
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa"), "m.vcf": vc("m", "Max", "X-ELDERBERRY-FORMALITY:locker")})
    store.add(USER, "Lisa", vcard_uid="l", formality="locker")
    store.add(USER, "Max", vcard_uid="m")
    nc.run(lambda: client.pull_into(store, USER))
    assert _lisa(store).formality == "locker"
    assert store.find_by_name(USER, "Max").formality == "locker"


# ── E4/E5 Zähler und Meldung ─────────────────────────────────────────


def test_new_contact_with_address_then_all_current(client, store) -> None:
    """B5: früher "1 gepullt, 1 gepusht", danach immer "aktualisiert"."""
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", ADR, "TEL:0170 1", "NOTE:x")})
    assert str(_sync(nc, client, store)) == "1 neu aus Nextcloud"
    before = _lisa(store).updated_at
    assert str(_sync(nc, client, store)) == "alles aktuell (1 Kontakt)"
    assert _lisa(store).updated_at == before
    assert nc.puts == []


def test_mixed_counters_sum_up_to_contacts(client, store) -> None:
    cards = {f"{i}.vcf": vc(f"u{i}", f"P{i}", ADR) for i in range(6)}
    nc = FakeCardDAV(cards)
    _sync(nc, client, store)
    nc.add("neu.vcf", vc("neu", "Neu"))
    nc.add("0.vcf", vc("u0", "P0", ADR, "NOTE:geändert"))
    nc.remove("1.vcf")
    store.update(store.find_by_name(USER, "P2").id, role="Chef")
    store.add(USER, "Lokal")
    result = _sync(nc, client, store)
    assert str(result) == (
        "1 neu aus Nextcloud, 1 aus Nextcloud aktualisiert, 1 in Nextcloud ergänzt, "
        "1 neu in Nextcloud angelegt, 1 gelöscht, 3 unverändert"
    )
    total = result.pulled + result.updated + result.pushed + result.created + result.unchanged
    assert total == len(store.list_all(USER, limit=None)) == 7
    assert str(_sync(nc, client, store)) == "alles aktuell (7 Kontakte)"


def test_updated_and_supplemented_is_not_also_unchanged(client, store) -> None:
    """RD4: Handy ändert die Notiz und verwirft die Rolle -> beide Zähler."""
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa", "X-ELDERBERRY-ROLE:Freundin", "NOTE:a")})
    _sync(nc, client, store)
    nc.add("l.vcf", vc("l", "Lisa", "NOTE:b"))
    assert str(_sync(nc, client, store)) == (
        "1 aus Nextcloud aktualisiert, 1 in Nextcloud ergänzt"
    )


def test_skipped_and_failed_are_not_unchanged(client, store) -> None:
    nc = FakeCardDAV({f"{n}.vcf": vc(n, n.upper()) for n in "abc"})
    _sync(nc, client, store)
    nc.add("dup.vcf", vc("a", "Doppelt"))
    nc.fail_get.add("b.vcf")
    result = _sync(nc, client, store)
    assert result.unchanged == 1  # nur C
    assert result.skipped and result.errors


@pytest.mark.parametrize(
    ("result", "text"),
    [
        (SyncResult(pulled=1), "1 neu aus Nextcloud"),
        (SyncResult(updated=2), "2 aus Nextcloud aktualisiert"),
        (SyncResult(pushed=1), "1 in Nextcloud ergänzt"),
        (SyncResult(created=1), "1 neu in Nextcloud angelegt"),
        (SyncResult(unchanged=51), "alles aktuell (51 Kontakte)"),
        (SyncResult(unchanged=3, errors=["x"]), "1 Fehler, 3 unverändert"),
        (SyncResult(unchanged=3, pending_deletions=[("u", "N")]), "3 unverändert"),
        (SyncResult(empty_listing=True), "keine Änderungen"),
    ],
)
def test_message_per_counter(result, text) -> None:
    assert str(result) == text


def test_pull_uses_same_wording(client, store) -> None:
    nc = FakeCardDAV({"l.vcf": vc("l", "Lisa")})
    assert str(nc.run(lambda: client.pull_into(store, USER))) == "1 neu aus Nextcloud"
    assert str(nc.run(lambda: client.pull_into(store, USER))) == "alles aktuell (1 Kontakt)"


# ── E6 Reset ─────────────────────────────────────────────────────────


def test_reset_keeps_role_and_formality(client, store) -> None:
    nc = FakeCardDAV(
        {
            "l.vcf": vc("l", "Lisa", "NOTE:aus NC"),
            "m.vcf": vc("m", "Max", "X-ELDERBERRY-ROLE:Chef", "X-ELDERBERRY-FORMALITY:locker"),
        }
    )
    _sync(nc, client, store)
    store.update(_lisa(store).id, role="Freundin", formality="locker", notes="lokal")
    store.update(store.find_by_name(USER, "Max").id, formality="förmlich")
    result = nc.run(lambda: client.reset_and_pull(store, USER))
    assert (result.deleted, result.pulled) == (2, 2)
    lisa, max_ = _lisa(store), store.find_by_name(USER, "Max")
    assert (lisa.role, lisa.formality, lisa.notes) == ("Freundin", "locker", "aus NC")
    assert (max_.role, max_.formality) == ("Chef", "förmlich")
    assert _sync(nc, client, store).pushed == 2
    assert _prop(_card(nc), "role") == "Freundin"


# ── Sicherungskopie (F17) ────────────────────────────────────────────


def test_backup_reimport_new_and_old_format(client, store) -> None:
    contact = store.add(USER, "Lisa", role="Freundin", formality="locker", notes="mag Tee")
    text = client.contact_to_vcard(contact, uid="l")
    old = vc("m", "Max", "NOTE:[Rolle: Freundin]\\nmag Tee", "X-ELDERBERRY-FORMALITY:locker")
    for card in (text, old):
        data = client._vcard_to_dict(card, USER)
        assert (data["role"], data["formality"], data["notes"]) == ("Freundin", "locker", "mag Tee")


def test_store_clears_only_notes_explicitly(store) -> None:
    c = store.add(USER, "Lisa", notes="x", role="r")
    assert store.update(c.id, notes="", role="").notes == "x"
    cleared = store.update(c.id, clear_notes=True, role="")
    assert (cleared.notes, cleared.role) == ("", "r")
