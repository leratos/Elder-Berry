"""Tests für ContactUpdateFlow (F16 E4/E5, #1790/#1822).

Fake-Nextcloud mit ETag je vCard und If-Match beim PUT. Geprüft wird:
Vorher-Wert aus NC (nicht SQLite), nichts geschrieben vor "ja", PUT mit
If-Match, 412/Netzfehler ohne lokale Änderung, Sync-Sperre hält die
Bestätigung offen, lokaler Kontakt danach aktuell, Notiz bleibt konsistent
mit dem Sync-Push (kein Zurückschreiben).
"""

from __future__ import annotations

import itertools
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

vobject = pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.comms.commands.contact_update_flow import ContactUpdateFlow  # noqa: E402
from elder_berry.tools.carddav_sync import CardDAVSyncClient, exclusive_sync  # noqa: E402
from elder_berry.tools.contact_change import ContactChange  # noqa: E402
from elder_berry.tools.contact_store import ContactStore  # noqa: E402

USER = "@u:m"
HOST = "https://cloud.example.com"
BASE = "/remote.php/dav/addressbooks/users/testuser/contacts/"


def _vc(uid: str, fn: str, *extra: str) -> str:
    head = ["BEGIN:VCARD", "VERSION:3.0"] + ([f"UID:{uid}"] if uid else [])
    return "\r\n".join([*head, f"FN:{fn}", f"N:;{fn};;;", *extra, "END:VCARD", ""])


class FakeNC:
    """PROPFIND/GET/PUT mit ETag; PUT prüft If-Match (412 bei Abweichung)."""

    _counter = itertools.count(1)

    def __init__(self, cards: dict[str, str]) -> None:
        self.cards = {f"{BASE}{k}": v for k, v in cards.items()}
        self.etags = {h: f'"e{next(self._counter)}"' for h in self.cards}
        self.puts: list[tuple[str, dict[str, str]]] = []
        self.put_error: Exception | None = None

    report_supported = True
    gets = 0

    def request(self, method, url, content=b"", **kw):
        hrefs = list(self.cards)
        if method == "REPORT":
            if not self.report_supported:
                return MagicMock(status_code=501, text="")
            import re as _re

            uid = _re.search(r'match-type="equals">([^<]*)<', content.decode()).group(1)
            hrefs = [
                h for h in self.cards if f"\r\nUID:{uid}\r\n" in self.cards[h]
            ]
        body = "".join(f"<d:response><d:href>{h}</d:href></d:response>" for h in hrefs)
        return MagicMock(status_code=207, text=f'<d:multistatus xmlns:d="DAV:">{body}</d:multistatus>')

    def get(self, url, **kw):
        self.gets += 1
        href = url[len(HOST):]
        if href not in self.cards:
            return MagicMock(status_code=404, text="", headers={})
        return MagicMock(status_code=200, text=self.cards[href], headers={"ETag": self.etags[href]})

    def put(self, url, content=b"", headers=None, **kw):
        if self.put_error:
            raise self.put_error
        href = url[len(HOST):]
        headers = dict(headers or {})
        self.puts.append((href, headers))
        if "If-Match" in headers and headers["If-Match"] != self.etags.get(href):
            return MagicMock(status_code=412)
        self.cards[href] = content.decode("utf-8")
        self.etags[href] = f'"e{next(self._counter)}"'
        return MagicMock(status_code=204)

    def edit_on_phone(self, filename: str, text: str) -> None:
        href = f"{BASE}{filename}"
        self.cards[href] = text
        self.etags[href] = f'"e{next(self._counter)}"'

    def run(self, fn):
        mod = "elder_berry.tools.carddav_sync.httpx"
        with patch(f"{mod}.request", self.request), patch(f"{mod}.get", self.get), patch(
            f"{mod}.put", self.put
        ):
            return fn()


@pytest.fixture
def client() -> CardDAVSyncClient:
    ss = MagicMock()
    m = {
        "nextcloud_url": HOST,
        "nextcloud_user": "testuser",
        "nextcloud_app_password": "x",
    }
    ss.get_or_none.side_effect = m.get
    return CardDAVSyncClient(secret_store=ss)


@pytest.fixture
def store(tmp_path: Path):
    s = ContactStore(db_path=tmp_path / "c.db")
    yield s
    s.close()


LISA_NC = _vc(
    "uuid-l",
    "Lisa",
    "TEL;TYPE=CELL:0170 1",
    "ADR;TYPE=HOME:;;Alte Str. 1;Leipzig;;04109;",
    "PHOTO;ENCODING=b;TYPE=JPEG:QUJD",
)


def _setup(client, store, nc_text=LISA_NC, **local):
    nc = FakeNC({"l.vcf": nc_text})
    c = store.add(USER, "Lisa", vcard_uid="uuid-l", **local)
    return nc, c, ContactUpdateFlow(store, USER, client)


ADDRESS = ContactChange("address", "Böhlener Straße 7 in 04571 Rötha", "home")


class TestPropose:
    def test_question_shows_nc_value_and_writes_nothing(self, client, store):
        nc, c, flow = _setup(client, store, address="lokal veraltet, 99999 Nirgends")
        r = nc.run(lambda: flow.propose(c, ADDRESS))
        assert r.pending_confirmation
        assert "Alte Str. 1, 04109 Leipzig → Böhlener Straße 7, 04571 Rötha" in r.text
        assert "Speichern? (ja/nein)" in r.text
        assert "veraltet" not in r.text
        assert nc.puts == []
        assert store.get_by_id(c.id).address == "lokal veraltet, 99999 Nirgends"
        assert r.pending_data["etag"] == nc.etags[f"{BASE}l.vcf"]

    def test_contact_gone_in_nc(self, client, store):
        nc, c, flow = _setup(client, store)
        nc.cards.clear()
        r = nc.run(lambda: flow.propose(c, ADDRESS))
        assert not r.pending_confirmation
        assert "nicht mehr" in r.text

    def test_lookup_error_is_honest(self, client, store):
        nc, c, flow = _setup(client, store)
        nc.get = MagicMock(side_effect=httpx.ConnectError("weg"))
        with patch.object(client, "_find_vcard_href", return_value=f"{BASE}l.vcf"):
            r = nc.run(lambda: flow.propose(c, ADDRESS))
        assert not r.pending_confirmation
        assert "nichts geändert" in r.text

    def test_ambiguity_is_question(self, client, store):
        nc, c, flow = _setup(
            client,
            store,
            nc_text=_vc("uuid-l", "Lisa", "TEL;TYPE=CELL:1", "TEL;TYPE=CELL:2"),
        )
        r = nc.run(lambda: flow.propose(c, ContactChange("phone", "0171", "cell")))
        # STOPP-5 S5-1: echte Auswahl statt Freitext
        assert r.list_type == "contact_pick" and not r.pending_confirmation
        assert [i["command"] for i in r.list_items] == [
            f'kontakt #{c.id} phone:cell@0="0171"',
            f'kontakt #{c.id} phone:cell@1="0171"',
        ]


class TestConfirm:
    def _proposed(self, client, store, change=ADDRESS, **local):
        nc, c, flow = _setup(client, store, **local)
        r = nc.run(lambda: flow.propose(c, change))
        return nc, c, flow, r.pending_data

    def test_ja_puts_with_if_match_and_refreshes_local(self, client, store):
        nc, c, flow, data = self._proposed(client, store)
        etag = data["etag"]
        r = nc.run(lambda: flow.confirm(data))
        assert r.success and r.text.startswith("📇 Gespeichert: Lisa")
        assert nc.puts[0][1]["If-Match"] == etag
        assert store.get_by_id(c.id).address == "Böhlener Straße 7, 04571 Rötha"
        assert "PHOTO" in nc.cards[f"{BASE}l.vcf"]

    def test_412_writes_nothing(self, client, store):
        nc, c, flow, data = self._proposed(client, store)
        nc.edit_on_phone("l.vcf", LISA_NC.replace("0170 1", "0170 HANDY"))
        r = nc.run(lambda: flow.confirm(data))
        assert not r.success
        assert "inzwischen in Nextcloud geändert" in r.text
        assert "0170 HANDY" in nc.cards[f"{BASE}l.vcf"]
        assert store.get_by_id(c.id).address == ""

    def test_network_error_changes_nothing_locally(self, client, store):
        nc, c, flow, data = self._proposed(client, store)
        nc.put_error = httpx.ConnectError("weg")
        r = nc.run(lambda: flow.confirm(data))
        assert not r.success and "nichts geändert" in r.text
        assert store.get_by_id(c.id).address == ""

    def test_busy_sync_keeps_confirmation_open(self, client, store):
        nc, c, flow, data = self._proposed(client, store)
        with exclusive_sync("anderer Sync"):
            r = nc.run(lambda: flow.confirm(data))
        assert r.pending_confirmation and r.pending_data == data
        assert "läuft gerade" in r.text
        assert nc.puts == []
        r2 = nc.run(lambda: flow.confirm(data))
        assert r2.success

    def test_note_edit_stays_consistent_with_sync_push(self, client, store):
        """Lokale Notiz und NOTE in NC stimmen danach überein -> kein Rückschreiben."""
        nc, c, flow, data = self._proposed(
            client, store, change=ContactChange("note", "mag Hunde"), role="Freundin"
        )
        assert data["after"] == "mag Hunde"
        nc.run(lambda: flow.confirm(data))
        local = store.get_by_id(c.id)
        assert (local.notes, local.role) == ("mag Hunde", "Freundin")
        # Erster Sync ergänzt nur die Rolle (X-ELDERBERRY-ROLE), der zweite
        # schreibt nichts mehr; die NOTE bleibt exakt.
        nc.run(lambda: client.sync(store, USER))
        second = nc.run(lambda: client.sync(store, USER))
        assert second.pushed == 0
        note = vobject.readOne(nc.cards[f"{BASE}l.vcf"]).note.value
        assert note == "mag Hunde"

    def test_note_edit_keeps_local_formality(self, client, store):
        nc, c, flow, data = self._proposed(
            client, store, change=ContactChange("note", "x"), formality="locker"
        )
        nc.run(lambda: flow.confirm(data))
        assert store.get_by_id(c.id).formality == "locker"


class TestLocalOnly:
    def test_local_contact_question_then_local_update(self, client, store):
        c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
        flow = ContactUpdateFlow(store, USER, client)
        r = flow.propose(c, ContactChange("address", "Neu 2, 22222 B"))
        assert r.pending_confirmation and "nur lokal" in r.text.lower()
        assert store.get_by_id(c.id).address == "Alt 1, 11111 A"
        r2 = flow.confirm(r.pending_data)
        assert "nur lokal" in r2.text
        assert store.get_by_id(c.id).address == "Neu 2, 22222 B"

    def test_local_phone_by_type(self, client, store):
        import json

        c = store.add(
            USER,
            "Max",
            phones=json.dumps([{"type": "cell", "number": "1"}, {"type": "home", "number": "2"}]),
        )
        flow = ContactUpdateFlow(store, USER, None)
        r = flow.propose(c, ContactChange("phone", "0171 9", "cell"))
        flow.confirm(r.pending_data)
        phones = store.get_by_id(c.id).get_phones_list()
        assert phones == [{"type": "cell", "number": "0171 9"}, {"type": "home", "number": "2"}]

    def test_nc_contact_without_carddav_refuses(self, store):
        c = store.add(USER, "Lisa", vcard_uid="uuid-l")
        r = ContactUpdateFlow(store, USER, None).propose(c, ADDRESS)
        assert not r.pending_confirmation and "nicht verbunden" in r.text


def test_href_uid_contact_is_found_by_filename(client, store):
    """#1822: Kontakte mit vcard_uid "href:<Datei>" über den Dateinamen."""
    nc = FakeNC({"ohne-uid.vcf": _vc("", "Ohne", "ADR:;;Weg 1;Ort;;12345;")})
    c = store.add(USER, "Ohne", vcard_uid="href:ohne-uid")
    flow = ContactUpdateFlow(store, USER, client)
    r = nc.run(lambda: flow.propose(c, ContactChange("address", "Neu 3, 33333 C")))
    assert r.pending_data["href"] == f"{BASE}ohne-uid.vcf"
    nc.run(lambda: flow.confirm(r.pending_data))
    assert store.get_by_id(c.id).address == "Neu 3, 33333 C"
    assert store.get_by_id(c.id).vcard_uid == "href:ohne-uid"


class TestRoleAndFormality:
    """Nachpflege Lera 2026-12-22: Rolle/Anrede lokal, mit Rückfrage."""

    def test_role_of_nc_contact_changes_locally_without_http(self, client, store):
        nc, c, flow = _setup(client, store, role="Freundin")
        r = nc.run(lambda: flow.propose(c, ContactChange("role", "Schwester")))
        assert r.pending_confirmation
        assert "Freundin → Schwester" in r.text
        assert "beim nächsten Sync" in r.text
        assert nc.puts == []
        done = flow.confirm(r.pending_data)
        assert done.text.startswith("📇 Gespeichert: Lisa – Rolle: Schwester")
        assert store.get_by_id(c.id).role == "Schwester"

    def test_role_reaches_nc_on_next_sync(self, client, store):
        nc, c, flow = _setup(client, store, role="Freundin")
        r = flow.propose(c, ContactChange("role", "Schwester"))
        flow.confirm(r.pending_data)
        nc.run(lambda: client.sync(store, USER))
        card = vobject.readOne(nc.cards[f"{BASE}l.vcf"])
        assert card.contents["x-elderberry-role"][0].value == "Schwester"
        assert not hasattr(card, "note")  # unsichtbar, kein Marker in NOTE

    @pytest.mark.parametrize(("word", "stored"), [("du", "locker"), ("Sie", "förmlich")])
    def test_formality_synonyms(self, store, word, stored):
        c = store.add(USER, "Max", formality="förmlich" if stored == "locker" else "locker")
        flow = ContactUpdateFlow(store, USER, None)
        r = flow.propose(c, ContactChange("formality", word))
        flow.confirm(r.pending_data)
        assert store.get_by_id(c.id).formality == stored

    def test_unknown_formality_asks(self, store):
        c = store.add(USER, "Max")
        r = ContactUpdateFlow(store, USER, None).propose(c, ContactChange("formality", "lässig"))
        assert r.kind == "needs_input" and "förmlich" in r.text


class TestCodexReview456:
    """Codex PR #456 (a5b655b): UID exakt, Besitzwechsel, unklarer PUT."""

    def test_uid_prefix_never_selects_other_contact(self, client, store):
        """UID "abc" darf nicht die vCard mit "abc-long" treffen (Scan)."""
        nc = FakeNC(
            {
                "a.vcf": _vc("abc-long", "Fremd", "ADR:;;Fremdweg 1;X;;11111;"),
                "b.vcf": _vc("abc", "Lisa", "ADR:;;Alte Str. 1;Leipzig;;04109;"),
            }
        )
        c = store.add(USER, "Lisa", vcard_uid="abc")
        change = ContactChange("address", "Neu 2, 22222 B")
        r = nc.run(lambda: ContactUpdateFlow(store, USER, client).propose(c, change))
        assert r.pending_data["href"] == f"{BASE}b.vcf"
        assert "Alte Str. 1" in r.text and "Fremdweg" not in r.text

    def test_fetch_refuses_card_with_other_uid(self, client, store):
        nc = FakeNC({"a.vcf": _vc("fremd", "Fremd")})
        c = store.add(USER, "Lisa", vcard_uid="abc")
        with patch.object(client, "_unique_href", return_value=f"{BASE}a.vcf"):
            r = nc.run(lambda: ContactUpdateFlow(store, USER, client).propose(c, ADDRESS))
        assert not r.pending_confirmation and "nichts geändert" in r.text

    def test_local_contact_got_nc_uid_before_ja_asks_again(self, client, store):
        c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
        flow = ContactUpdateFlow(store, USER, client)
        r = flow.propose(c, ContactChange("address", "Neu 2, 22222 B"))
        store.update(c.id, vcard_uid="elderberry-contact-1")  # Briefing-Sync dazwischen
        done = flow.confirm(r.pending_data)
        assert not done.success and "inzwischen mit Nextcloud verbunden" in done.text
        assert store.get_by_id(c.id).address == "Alt 1, 11111 A"

    def _uncertain(self, client, store, accepted: bool):
        nc, c, flow = _setup(client, store)
        r = nc.run(lambda: flow.propose(c, ADDRESS))
        original_put = nc.put

        def lost_answer(url, content=b"", headers=None, **kw):
            if accepted:
                original_put(url, content=content, headers=headers)
            raise httpx.ReadTimeout("Antwort weg")

        nc.put = lost_answer
        return nc, c, nc.run(lambda: flow.confirm(r.pending_data))

    def test_uncertain_put_that_was_accepted_counts_as_saved(self, client, store):
        nc, c, done = self._uncertain(client, store, accepted=True)
        assert done.success and done.text.startswith("📇 Gespeichert")
        assert store.get_by_id(c.id).address == "Böhlener Straße 7, 04571 Rötha"

    def test_uncertain_put_not_accepted_says_so(self, client, store):
        nc, c, done = self._uncertain(client, store, accepted=False)
        # Ungleicher Stand kann auch eine fremde Änderung sein -> "unklar".
        assert not done.success and "unklar" in done.text
        assert store.get_by_id(c.id).address == ""

    def test_uncertain_put_and_no_check_possible_is_honest(self, client, store):
        nc, c, flow = _setup(client, store)
        r = nc.run(lambda: flow.propose(c, ADDRESS))
        nc.put = MagicMock(side_effect=httpx.ReadTimeout("weg"))
        nc.get = MagicMock(side_effect=httpx.ConnectError("auch weg"))
        done = nc.run(lambda: flow.confirm(r.pending_data))
        assert "unklar" in done.text and "nichts geändert" not in done.text.split("--")[0]


class TestSmallPaths:
    def test_same_value_needs_no_confirmation(self, client, store):
        nc, c, flow = _setup(client, store)
        r = nc.run(lambda: flow.propose(c, ContactChange("phone", "0170 1", "cell")))
        assert not r.pending_confirmation and "ist schon" in r.text

    def test_local_birthday_without_year_and_email(self, store):
        c = store.add(USER, "Max")
        flow = ContactUpdateFlow(store, USER, None)
        flow.confirm(flow.propose(c, ContactChange("birthday", "14.03.")).pending_data)
        flow.confirm(flow.propose(c, ContactChange("email", "m@x.de", "work")).pending_data)
        max_ = store.get_by_id(c.id)
        assert max_.birthday == "0000-03-14"
        assert max_.get_emails_list() == [{"type": "work", "email": "m@x.de"}]

    def test_local_two_entries_without_type_ask(self, store):
        import json

        c = store.add(
            USER,
            "Max",
            phones=json.dumps([{"type": "cell", "number": "1"}, {"type": "home", "number": "2"}]),
        )
        flow = ContactUpdateFlow(store, USER, None)
        r = flow.propose(c, ContactChange("phone", "0171"))
        assert r.list_type == "contact_pick"
        assert [i["pick_words"][0] for i in r.list_items] == ["handy", "privat"]
        # Pick "privat" -> genau der Festnetz-Eintrag (target=1)
        from elder_berry.comms.commands.contact_update_parser import ContactUpdateParser

        picked = ContactUpdateParser.parse_formal(r.list_items[1]["command"]).change
        done = flow.confirm(flow.propose(c, picked).pending_data)
        assert done.success
        assert store.get_by_id(c.id).get_phones_list()[1]["number"] == "0171"


class TestLocalSnapshotRevalidation:
    """Codex PR #456 P2 (114b24b): keine alten Listen-Momentaufnahmen."""

    def _max(self, store):
        import json

        return store.add(
            USER,
            "Max",
            phones=json.dumps([{"type": "cell", "number": "1"}, {"type": "home", "number": "2"}]),
        )

    def test_two_open_edits_of_different_types_both_survive(self, store):
        c = self._max(store)
        flow = ContactUpdateFlow(store, USER, None)
        cell = flow.propose(c, ContactChange("phone", "0171 111", "cell")).pending_data
        home = flow.propose(c, ContactChange("phone", "0341 222", "home")).pending_data
        assert flow.confirm(cell).success
        assert flow.confirm(home).success
        assert store.get_by_id(c.id).get_phones_list() == [
            {"type": "cell", "number": "0171 111"},
            {"type": "home", "number": "0341 222"},
        ]

    def test_stale_edit_of_same_entry_is_not_saved(self, store):
        c = self._max(store)
        flow = ContactUpdateFlow(store, USER, None)
        first = flow.propose(c, ContactChange("phone", "0171 111", "cell")).pending_data
        second = flow.propose(c, ContactChange("phone", "0171 999", "cell")).pending_data
        flow.confirm(first)
        r = flow.confirm(second)
        assert not r.success and "inzwischen" in r.text
        assert store.get_by_id(c.id).get_phones_list()[0]["number"] == "0171 111"


class TestCodexReview456Round5:
    """Codex PR #456 (f9fd0b5): Rolle, doppelte UID, Datum."""

    def test_note_confirm_keeps_newer_local_role(self, client, store):
        nc, c, flow = _setup(client, store, role="Freundin")
        note = nc.run(lambda: flow.propose(c, ContactChange("note", "mag Hunde"))).pending_data
        role = flow.propose(store.get_by_id(c.id), ContactChange("role", "Schwester")).pending_data
        flow.confirm(role)
        nc.run(lambda: flow.confirm(note))
        local = store.get_by_id(c.id)
        assert (local.role, local.notes) == ("Schwester", "mag Hunde")
        nc.run(lambda: client.sync(store, USER))
        card = vobject.readOne(nc.cards[f"{BASE}l.vcf"])
        assert card.note.value == "mag Hunde"
        assert card.contents["x-elderberry-role"][0].value == "Schwester"

    def test_duplicate_uid_is_not_editable(self, client, store):
        nc = FakeNC({"a.vcf": _vc("dup", "Lisa"), "b.vcf": _vc("dup", "Fremd")})
        c = store.add(USER, "Lisa", vcard_uid="dup")
        r = nc.run(
            lambda: ContactUpdateFlow(store, USER, client).propose(
                c, ContactChange("address", "Neu 2, 22222 B")
            )
        )
        assert not r.pending_confirmation and "nicht eindeutig" in r.text
        assert nc.puts == []


def test_href_identity_file_now_has_uid_is_refused(client, store):
    """Copilot PR #456: UID-lose Datei wurde durch eine vCard mit UID ersetzt."""
    nc = FakeNC({"ohne-uid.vcf": _vc("fremd-uid", "Fremd")})
    c = store.add(USER, "Ohne", vcard_uid="href:ohne-uid")
    r = nc.run(
        lambda: ContactUpdateFlow(store, USER, client).propose(
            c, ContactChange("address", "Neu 3, 33333 C")
        )
    )
    assert not r.pending_confirmation and "kontakte sync" in r.text



class TestUidQuery:
    """Codex PR #456: Eindeutigkeit per addressbook-query statt GET je Karte."""

    def _many(self, n: int) -> FakeNC:
        cards = {f"x{i}.vcf": _vc(f"uuid-{i}", f"P{i}") for i in range(n)}
        cards["l.vcf"] = LISA_NC
        return FakeNC(cards)

    def test_one_query_no_scan(self, client, store):
        nc = self._many(300)
        c = store.add(USER, "Lisa", vcard_uid="uuid-l")
        r = nc.run(lambda: ContactUpdateFlow(store, USER, client).propose(c, ADDRESS))
        assert r.pending_confirmation
        assert nc.gets == 1  # nur die Ziel-vCard

    def test_fallback_scan_without_report(self, client, store):
        nc = self._many(3)
        nc.report_supported = False
        c = store.add(USER, "Lisa", vcard_uid="uuid-l")
        r = nc.run(lambda: ContactUpdateFlow(store, USER, client).propose(c, ADDRESS))
        assert r.pending_confirmation
        assert nc.gets == 5  # Scan (4) + Ziel-vCard (1)

    def test_query_reports_duplicates(self, client, store):
        nc = FakeNC({"a.vcf": _vc("dup", "Lisa"), "b.vcf": _vc("dup", "Fremd")})
        c = store.add(USER, "Lisa", vcard_uid="dup")
        r = nc.run(lambda: ContactUpdateFlow(store, USER, client).propose(c, ADDRESS))
        assert "nicht eindeutig" in r.text and nc.gets == 0


def test_literal_role_prefix_in_note_is_stored_and_not_reverted(client, store):
    """Codex PR #456: "Rolle: X" als Notiztext ist kein Rollen-Marker."""
    nc, c, flow = _setup(
        client, store, nc_text=LISA_NC.replace("PHOTO", "NOTE:alt\r\nPHOTO"), notes="alt"
    )
    data = nc.run(lambda: flow.propose(c, ContactChange("note", "Rolle: Ansprechpartner"))).pending_data
    nc.run(lambda: flow.confirm(data))
    assert store.get_by_id(c.id).notes == "Rolle: Ansprechpartner"
    nc.run(lambda: client.sync(store, USER))
    assert "Rolle: Ansprechpartner" in vobject.readOne(nc.cards[f"{BASE}l.vcf"]).note.value


class TestF19SmallFixes:
    """F19 E7 (elder-berry#1936)."""

    @pytest.mark.parametrize(
        "value", ['"Tee" und "Kaffee"', "'Tee' und 'Kaffee'", "„Tee“ und „Kaffee“", "WLAN=Gast!", '"']
    )
    def test_quotes_survive_list_pick(self, client, store, value):
        from elder_berry.comms.commands.contact_commands import ContactCommandHandler
        from elder_berry.comms.commands.contact_update_parser import ContactUpdateParser

        store.add(USER, "Anna Meier")
        store.add(USER, "Anna Schulz")
        handler = ContactCommandHandler(store, USER, client)
        listed = handler.execute("contact_update", f'kontakt Anna: notiz="{value}"')
        assert listed.list_type == "contact_pick"
        for item in listed.list_items:
            picked = ContactUpdateParser.parse_formal(item["command"])
            assert picked.change == ContactChange("note", value)

    def test_label_names_type_after_choice(self, client, store):
        from elder_berry.comms.commands.contact_commands import ContactCommandHandler

        text = LISA_NC.replace("PHOTO", "ADR;TYPE=WORK:;;Firmenweg 5;Halle;;06108;\r\nPHOTO")
        nc, c, _ = _setup(client, store, nc_text=text)
        handler = ContactCommandHandler(store, USER, client)
        listed = nc.run(
            lambda: handler.execute("contact_update", "ändere Lisas Adresse auf Neu 1, 04109 Leipzig")
        )
        asked = nc.run(
            lambda: handler.execute("contact_update", listed.list_items[0]["command"])
        )
        assert "Lisa – Privatadresse: Alte Str. 1" in asked.text
        done = nc.run(lambda: handler.execute_update_confirmed(asked.pending_data))
        assert done.text.startswith("📇 Gespeichert: Lisa – Privatadresse:")

    def test_label_names_type_for_local_contact(self, store):
        c = store.add(
            USER,
            "Max",
            phones='[{"type": "mobile", "number": "1111"}, {"type": "home", "number": "2222"}]',
        )
        flow = ContactUpdateFlow(store, USER, None)
        assert "Handynummer" in flow.propose(c, ContactChange("phone", "3333", target=0)).text
        assert "Festnetznummer" in flow.propose(c, ContactChange("phone", "3333", target=1)).text

    def test_conflict_message_has_icon(self, client, store):
        nc, c, flow = _setup(client, store)
        data = nc.run(lambda: flow.propose(c, ADDRESS)).pending_data
        nc.edit_on_phone("l.vcf", LISA_NC)
        assert nc.run(lambda: flow.confirm(data)).text.startswith("📇 Lisa wurde inzwischen")
