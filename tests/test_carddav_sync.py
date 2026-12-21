"""Tests für CardDAVSyncClient – CardDAV-Sync für Nextcloud Contacts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# vobject ist optionale Dependency – Tests überspringen wenn nicht installiert
vobject = pytest.importorskip("vobject", reason="vobject nicht installiert")

# E402: Import bewusst NACH importorskip – carddav_sync importiert vobject; bei
# fehlendem Paket soll der Test sauber skippen statt beim Collect zu crashen.
from elder_berry.tools.carddav_sync import (  # noqa: E402
    CardDAVSyncClient,
    CardDAVSyncError,
    SyncResult,
)
from elder_berry.tools.contact_store import Contact, ContactStore  # noqa: E402


# ── Fixtures ───────────────────────────────────────────────────────────


def _make_secret_store(
    url: str = "https://cloud.example.com",
    user: str = "testuser",
    password: str = "secret",
) -> MagicMock:
    store = MagicMock()
    mapping = {
        "nextcloud_url": url,
        "nextcloud_user": user,
        "nextcloud_app_password": password,
    }
    store.get_or_none.side_effect = lambda key: mapping.get(key)
    return store


def _make_contact(
    id: int = 1,
    name: str = "Herr Müller",
    emails: str = '[{"type":"home","email":"mueller@example.com"}]',
    role: str = "Vermieter",
    formality: str = "förmlich",
    notes: str = "Hat Hund namens Rex",
    birthday: str = "1970-05-15",
    phones: str = "[]",
    user_id: str = "@user:matrix.org",
    vcard_uid: str = "",
    address: str = "",
    organization: str = "",
    title: str = "",
    categories: str = "",
    nickname: str = "",
    anniversary: str = "",
    url: str = "",
) -> Contact:
    now = datetime(2026, 3, 29, 12, 0, 0, tzinfo=timezone.utc)
    return Contact(
        id=id,
        user_id=user_id,
        name=name,
        emails=emails,
        phones=phones,
        role=role,
        formality=formality,
        notes=notes,
        birthday=birthday,
        address=address,
        organization=organization,
        title=title,
        categories=categories,
        nickname=nickname,
        anniversary=anniversary,
        url=url,
        vcard_uid=vcard_uid,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def client() -> CardDAVSyncClient:
    return CardDAVSyncClient(secret_store=_make_secret_store())


@pytest.fixture
def client_no_creds() -> CardDAVSyncClient:
    return CardDAVSyncClient(
        secret_store=_make_secret_store(url="", user="", password=""),
    )


# ── Credentials & Verfügbarkeit ────────────────────────────────────────


class TestAvailability:
    def test_is_available_success(self, client):
        mock_resp = MagicMock(status_code=207)
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=mock_resp
        ):
            assert client.is_available() is True

    def test_is_available_no_credentials(self, client_no_creds):
        assert client_no_creds.is_available() is False

    def test_is_available_server_unreachable(self, client):
        import httpx as _httpx

        with patch(
            "elder_berry.tools.carddav_sync.httpx.request",
            side_effect=_httpx.ConnectError("refused"),
        ):
            assert client.is_available() is False


# ── vCard-Konvertierung ────────────────────────────────────────────────


class TestContactToVCard:
    def test_full(self, client):
        contact = _make_contact()
        vcard = client._contact_to_vcard(contact)
        assert "BEGIN:VCARD" in vcard
        assert "FN:Herr Müller" in vcard
        assert "UID:elderberry-contact-1" in vcard
        assert "mueller@example.com" in vcard
        assert "BDAY:1970-05-15" in vcard
        assert "[Rolle: Vermieter]" in vcard
        assert "Hat Hund namens Rex" in vcard
        assert "X-ELDERBERRY-FORMALITY" in vcard.upper()
        assert "förmlich" in vcard

    def test_minimal(self, client):
        contact = _make_contact(
            emails="[]",
            role="",
            notes="",
            birthday="",
            formality="",
        )
        vcard = client._contact_to_vcard(contact)
        assert "FN:Herr Müller" in vcard
        assert "EMAIL" not in vcard
        assert "BDAY" not in vcard
        assert "NOTE" not in vcard

    def test_birthday_unknown_year(self, client):
        contact = _make_contact(birthday="0000-12-25")
        vcard = client._contact_to_vcard(contact)
        assert "BDAY:--12-25" in vcard

    def test_with_role_in_note(self, client):
        contact = _make_contact(role="Schwester", notes="Mag Katzen")
        vcard = client._contact_to_vcard(contact)
        assert "[Rolle: Schwester]" in vcard
        assert "Mag Katzen" in vcard

    def test_formality_extension(self, client):
        contact = _make_contact(formality="locker")
        vcard = client._contact_to_vcard(contact)
        upper = vcard.upper()
        assert "X-ELDERBERRY-FORMALITY" in upper
        assert "locker" in vcard

    def test_phone_in_vcard(self, client):
        phones = json.dumps([{"type": "cell", "number": "+49 170 1234567"}])
        contact = _make_contact(phones=phones)
        vcard = client._contact_to_vcard(contact)
        assert "TEL" in vcard
        assert "+49 170 1234567" in vcard

    def test_no_phone_no_tel(self, client):
        contact = _make_contact(phones="[]")
        vcard = client._contact_to_vcard(contact)
        assert "TEL" not in vcard


class TestVCardToDict:
    def _make_vcard(
        self,
        fn: str = "Herr Müller",
        email: str = "mueller@example.com",
        bday: str = "1970-05-15",
        note: str = "Rolle: Vermieter\nHat Hund namens Rex",
        formality: str = "förmlich",
        uid: str = "elderberry-contact-1",
        phone: str = "",
    ) -> str:
        """Baut einen gültigen vCard-String via vobject (korrektes Escaping)."""
        import vobject

        card = vobject.vCard()
        card.add("fn").value = fn
        card.add("uid").value = uid
        if email:
            card.add("email").value = email
        if phone:
            tel = card.add("tel")
            tel.value = phone
            tel.type_param = "CELL"
        if bday:
            card.add("bday").value = bday
        if note:
            card.add("note").value = note
        if formality:
            card.add("x-elderberry-formality").value = formality
        return card.serialize()

    def test_full(self, client):
        vcard = self._make_vcard()
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert data["name"] == "Herr Müller"
        emails = json.loads(data["emails"])
        assert emails[0]["email"] == "mueller@example.com"
        assert data["role"] == "Vermieter"
        assert data["notes"] == "Hat Hund namens Rex"
        assert data["formality"] == "förmlich"
        assert data["birthday"] == "1970-05-15"
        assert data["vcard_uid"] == "elderberry-contact-1"

    def test_minimal(self, client):
        vcard = self._make_vcard(
            email="",
            bday="",
            note="",
            formality="",
        )
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert data["name"] == "Herr Müller"
        assert json.loads(data["emails"]) == []
        assert data["birthday"] == ""
        assert data["formality"] == "förmlich"  # Default

    def test_partial_birthday(self, client):
        vcard = self._make_vcard(bday="--12-25")
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert data["birthday"] == "0000-12-25"

    def test_role_from_note(self, client):
        vcard = self._make_vcard(note="Rolle: Zahnarzt\nTermin Dienstag")
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert data["role"] == "Zahnarzt"
        assert data["notes"] == "Termin Dienstag"

    def test_formality_from_extension(self, client):
        vcard = self._make_vcard(formality="locker")
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert data["formality"] == "locker"

    def test_no_fn_returns_none(self, client):
        vcard = "BEGIN:VCARD\r\nVERSION:3.0\r\nEMAIL:test@x.com\r\nEND:VCARD"
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is None

    def test_external_vcard_default_formality(self, client):
        """vCard ohne X-ELDERBERRY-FORMALITY → Default förmlich."""
        vcard = self._make_vcard(formality="")
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert data["formality"] == "förmlich"

    def test_phone_from_vcard(self, client):
        vcard = self._make_vcard(phone="+49 170 1234567")
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        phones = json.loads(data["phones"])
        assert phones[0]["number"] == "+49 170 1234567"

    def test_no_phone_in_vcard(self, client):
        vcard = self._make_vcard(phone="")
        data = client._vcard_to_dict(vcard, "@user:matrix.org")
        assert data is not None
        assert json.loads(data["phones"]) == []


# ── Push ───────────────────────────────────────────────────────────────


class TestPush:
    def test_push_success(self, client):
        # Kontakte ohne vcard_uid → _create_new_vcard
        contacts = [
            _make_contact(id=1),
            _make_contact(id=2, name="Lisa"),
        ]
        mock_resp = MagicMock(status_code=201)
        with patch("elder_berry.tools.carddav_sync.httpx.put", return_value=mock_resp):
            result = client.push_contacts(contacts)
        assert result.pushed == 2
        assert result.errors == []

    def test_push_server_error(self, client):
        contacts = [_make_contact()]
        mock_resp = MagicMock(status_code=500)
        with patch("elder_berry.tools.carddav_sync.httpx.put", return_value=mock_resp):
            result = client.push_contacts(contacts)
        assert result.pushed == 0

    def test_push_empty_list(self, client):
        result = client.push_contacts([])
        assert result.pushed == 0
        assert result.pulled == 0
        assert result.errors == []

    def test_push_no_credentials(self, client_no_creds):
        contacts = [_make_contact()]
        result = client_no_creds.push_contacts(contacts)
        assert result.pushed == 0
        assert len(result.errors) == 1


# ── Pull ───────────────────────────────────────────────────────────────


_PROPFIND_RESPONSE = """<?xml version="1.0" encoding="UTF-8"?>
<d:multistatus xmlns:d="DAV:">
  <d:response>
    <d:href>/remote.php/dav/addressbooks/users/testuser/contacts/</d:href>
    <d:propstat>
      <d:prop><d:getetag>"abc"</d:getetag></d:prop>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/addressbooks/users/testuser/contacts/uid1.vcf</d:href>
    <d:propstat>
      <d:prop><d:getetag>"def"</d:getetag></d:prop>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/addressbooks/users/testuser/contacts/uid2.vcf</d:href>
    <d:propstat>
      <d:prop><d:getetag>"ghi"</d:getetag></d:prop>
    </d:propstat>
  </d:response>
</d:multistatus>"""

_VCARD_1 = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Herr Müller\r\nUID:uid1\r\n"
    "EMAIL:mueller@example.com\r\nEND:VCARD"
)
_VCARD_2 = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Lisa\r\nUID:uid2\r\n"
    "EMAIL:lisa@example.com\r\nEND:VCARD"
)


class TestPull:
    def test_pull_success(self, client):
        propfind_resp = MagicMock(status_code=207, text=_PROPFIND_RESPONSE)
        get_resp_1 = MagicMock(status_code=200, text=_VCARD_1)
        get_resp_2 = MagicMock(status_code=200, text=_VCARD_2)

        with (
            patch(
                "elder_berry.tools.carddav_sync.httpx.request",
                return_value=propfind_resp,
            ),
            patch(
                "elder_berry.tools.carddav_sync.httpx.get",
                side_effect=[get_resp_1, get_resp_2],
            ),
        ):
            contacts = client.pull_contacts("@user:matrix.org")

        assert len(contacts) == 2
        names = {c["name"] for c in contacts}
        assert "Herr Müller" in names
        assert "Lisa" in names

    def test_pull_empty_addressbook(self, client):
        empty_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<d:multistatus xmlns:d="DAV:">'
            "<d:response>"
            "<d:href>/remote.php/dav/addressbooks/users/testuser/contacts/</d:href>"
            "</d:response>"
            "</d:multistatus>"
        )
        propfind_resp = MagicMock(status_code=207, text=empty_xml)
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=propfind_resp
        ):
            contacts = client.pull_contacts("@user:matrix.org")
        assert contacts == []

    def test_pull_skip_invalid_vcard(self, client):
        propfind_resp = MagicMock(status_code=207, text=_PROPFIND_RESPONSE)
        invalid_vcard = "BEGIN:VCARD\r\nVERSION:3.0\r\nEMAIL:x@x.com\r\nEND:VCARD"
        get_resp_1 = MagicMock(status_code=200, text=invalid_vcard)
        get_resp_2 = MagicMock(status_code=200, text=_VCARD_2)

        with (
            patch(
                "elder_berry.tools.carddav_sync.httpx.request",
                return_value=propfind_resp,
            ),
            patch(
                "elder_berry.tools.carddav_sync.httpx.get",
                side_effect=[get_resp_1, get_resp_2],
            ),
        ):
            contacts = client.pull_contacts("@user:matrix.org")

        assert len(contacts) == 1
        assert contacts[0]["name"] == "Lisa"


# ── Sync ───────────────────────────────────────────────────────────────


class TestSync:
    def test_sync_pulls_new_remote(self, client, tmp_path: Path):
        """NC-Kontakt fehlt lokal → Pull (Add lokal)."""
        store = ContactStore(db_path=tmp_path / "c.db")
        remote_data = [
            {
                "name": "Lisa",
                "emails": "[]",
                "phones": "[]",
                "role": "",
                "formality": "förmlich",
                "notes": "",
                "birthday": "",
                "address": "",
                "organization": "",
                "title": "",
                "categories": "",
                "nickname": "",
                "anniversary": "",
                "url": "",
                "vcard_uid": "uid-lisa",
            },
        ]
        with (
            patch.object(client, "pull_contacts", return_value=remote_data),
            patch.object(client, "push_contacts", return_value=SyncResult()),
        ):
            result = client.sync(store, "@user:matrix.org")
        assert result.pulled == 1
        assert store.find_by_name("@user:matrix.org", "Lisa") is not None
        store.close()

    def test_sync_updates_existing(self, client, tmp_path: Path):
        """NC-Kontakt existiert lokal → Update NC-Felder."""
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add("@user:matrix.org", "Lisa", vcard_uid="uid-lisa", role="Schwester")
        remote_data = [
            {
                "name": "Lisa",
                "emails": '[{"type":"home","email":"lisa@x.de"}]',
                "phones": "[]",
                "role": "",
                "formality": "förmlich",
                "notes": "",
                "birthday": "1990-06-15",
                "address": "Musterstr. 1",
                "organization": "",
                "title": "",
                "categories": "Familie",
                "nickname": "",
                "anniversary": "",
                "url": "",
                "vcard_uid": "uid-lisa",
            },
        ]
        with (
            patch.object(client, "pull_contacts", return_value=remote_data),
            patch.object(client, "push_contacts", return_value=SyncResult()),
        ):
            result = client.sync(store, "@user:matrix.org")
        assert result.updated == 1
        lisa = store.find_by_name("@user:matrix.org", "Lisa")
        # NC-Felder überschrieben
        assert lisa.email == "lisa@x.de"
        assert lisa.birthday == "1990-06-15"
        assert lisa.categories == "Familie"
        # EB-Felder beibehalten
        assert lisa.role == "Schwester"
        store.close()

    def test_sync_pushes_eb_fields(self, client, tmp_path: Path):
        """Lokaler Kontakt mit EB-Feldern → Push EB-Felder."""
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add(
            "@user:matrix.org",
            "Lisa",
            vcard_uid="uid-lisa",
            role="Schwester",
            formality="locker",
        )
        remote_data = [
            {
                "name": "Lisa",
                "emails": "[]",
                "phones": "[]",
                "role": "",
                "formality": "förmlich",
                "notes": "",
                "birthday": "",
                "address": "",
                "organization": "",
                "title": "",
                "categories": "",
                "nickname": "",
                "anniversary": "",
                "url": "",
                "vcard_uid": "uid-lisa",
            },
        ]
        with (
            patch.object(client, "pull_contacts", return_value=remote_data),
            patch.object(
                client, "push_contacts", return_value=SyncResult(pushed=1)
            ) as mock_push,
        ):
            result = client.sync(store, "@user:matrix.org")
        assert result.pushed == 1
        mock_push.assert_called_once()
        pushed = mock_push.call_args[0][0]
        assert len(pushed) == 1
        assert pushed[0].role == "Schwester"
        store.close()

    def test_sync_pull_preserves_local_address(self, client, tmp_path: Path):
        """Pull überschreibt lokale Adresse nicht mit leerem NC-Wert."""
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add(
            "@user:matrix.org",
            "Lisa",
            vcard_uid="uid-lisa",
            address="Musterstr. 1, 04299 Leipzig",
        )
        remote_data = [
            {
                "name": "Lisa",
                "emails": "[]",
                "phones": "[]",
                "role": "",
                "formality": "förmlich",
                "notes": "",
                "birthday": "",
                "address": "",
                "organization": "",
                "title": "",
                "categories": "",
                "nickname": "",
                "anniversary": "",
                "url": "",
                "vcard_uid": "uid-lisa",
            },
        ]
        with (
            patch.object(client, "pull_contacts", return_value=remote_data),
            patch.object(client, "push_contacts", return_value=SyncResult()),
        ):
            client.sync(store, "@user:matrix.org")
        lisa = store.find_by_name("@user:matrix.org", "Lisa")
        assert lisa.address == "Musterstr. 1, 04299 Leipzig"
        store.close()

    def test_sync_pull_overwrites_with_nonempty_nc_value(self, client, tmp_path: Path):
        """Pull überschreibt lokalen Wert wenn NC einen nicht-leeren hat."""
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add("@user:matrix.org", "Lisa", vcard_uid="uid-lisa", address="Alt")
        remote_data = [
            {
                "name": "Lisa",
                "emails": "[]",
                "phones": "[]",
                "role": "",
                "formality": "förmlich",
                "notes": "",
                "birthday": "",
                "address": "Neustr. 5, 10115 Berlin",
                "organization": "",
                "title": "",
                "categories": "",
                "nickname": "",
                "anniversary": "",
                "url": "",
                "vcard_uid": "uid-lisa",
            },
        ]
        with (
            patch.object(client, "pull_contacts", return_value=remote_data),
            patch.object(client, "push_contacts", return_value=SyncResult()),
        ):
            client.sync(store, "@user:matrix.org")
        lisa = store.find_by_name("@user:matrix.org", "Lisa")
        assert lisa.address == "Neustr. 5, 10115 Berlin"
        store.close()

    def test_sync_pushes_contact_with_address(self, client, tmp_path: Path):
        """Kontakt mit lokaler Adresse wird gepusht."""
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add(
            "@user:matrix.org",
            "Lisa",
            vcard_uid="uid-lisa",
            address="Musterstr. 1, 04299 Leipzig",
        )
        remote_data = [
            {
                "name": "Lisa",
                "emails": "[]",
                "phones": "[]",
                "role": "",
                "formality": "förmlich",
                "notes": "",
                "birthday": "",
                "address": "",
                "organization": "",
                "title": "",
                "categories": "",
                "nickname": "",
                "anniversary": "",
                "url": "",
                "vcard_uid": "uid-lisa",
            },
        ]
        with (
            patch.object(client, "pull_contacts", return_value=remote_data),
            patch.object(
                client, "push_contacts", return_value=SyncResult(pushed=1)
            ) as mock_push,
        ):
            client.sync(store, "@user:matrix.org")
        mock_push.assert_called_once()
        pushed = mock_push.call_args[0][0]
        assert len(pushed) == 1
        assert pushed[0].address == "Musterstr. 1, 04299 Leipzig"
        store.close()

    def test_sync_passes_uid_href_map_to_push(self, client, tmp_path: Path):
        """sync() baut uid→href Map beim Pull auf und reicht sie an Push."""
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add("@user:matrix.org", "Lisa", vcard_uid="uid-lisa", role="Schwester")

        def fake_pull(user_id, uid_href_map=None):
            """Simuliert Pull und befüllt die Map."""
            if uid_href_map is not None:
                uid_href_map["uid-lisa"] = "/dav/contacts/ABCD.vcf"
            return [
                {
                    "name": "Lisa",
                    "emails": "[]",
                    "phones": "[]",
                    "role": "",
                    "formality": "förmlich",
                    "notes": "",
                    "birthday": "",
                    "address": "",
                    "organization": "",
                    "title": "",
                    "categories": "",
                    "nickname": "",
                    "anniversary": "",
                    "url": "",
                    "vcard_uid": "uid-lisa",
                },
            ]

        with (
            patch.object(client, "pull_contacts", side_effect=fake_pull),
            patch.object(
                client, "push_contacts", return_value=SyncResult(pushed=1)
            ) as mock_push,
        ):
            client.sync(store, "@user:matrix.org")

        # Prüfe dass uid_href_map an push_contacts übergeben wurde
        _, kwargs = mock_push.call_args
        uid_map = kwargs.get("uid_href_map", {})
        assert "uid-lisa" in uid_map
        assert uid_map["uid-lisa"] == "/dav/contacts/ABCD.vcf"
        store.close()

    def test_sync_pushes_local_only_contact(self, client, tmp_path: Path):
        """Rein lokaler Kontakt (ohne vcard_uid) wird nach NC gepusht."""
        store = ContactStore(db_path=tmp_path / "c.db")
        # Kontakt ohne vcard_uid (rein lokal erstellt)
        store.add(
            "@user:matrix.org",
            "Zuhause",
            address="Schumannstr 4, 14772 Brandenburg",
            categories="home",
        )

        with (
            patch.object(client, "pull_contacts", return_value=[]),
            patch.object(
                client, "push_contacts", return_value=SyncResult(pushed=1)
            ) as mock_push,
        ):
            result = client.sync(store, "@user:matrix.org")

        mock_push.assert_called_once()
        pushed = mock_push.call_args[0][0]
        assert len(pushed) == 1
        assert pushed[0].name == "Zuhause"
        assert pushed[0].vcard_uid == ""
        assert result.pushed == 1
        store.close()

    def test_create_new_vcard_sets_uid_locally(self, client, tmp_path: Path):
        """_create_new_vcard setzt vcard_uid im lokalen ContactStore."""
        store = ContactStore(db_path=tmp_path / "c.db")
        contact = store.add(
            "@user:matrix.org", "Zuhause", address="Musterstr. 5, 12345 Berlin"
        )
        assert contact.vcard_uid == ""

        mock_resp = MagicMock()
        mock_resp.status_code = 201

        with patch("elder_berry.tools.carddav_sync.httpx.put", return_value=mock_resp):
            ok = client._create_new_vcard(contact, contact_store=store)

        assert ok is True
        # Lokaler Kontakt hat jetzt eine vcard_uid
        updated = store.get_by_id(contact.id)
        assert updated.vcard_uid == f"elderberry-contact-{contact.id}"
        store.close()


# ── Inject Local Fields ────────────────────────────────────────────────


class TestInjectLocalFields:
    def test_inject_address_into_vcard(self, client):
        """Lokale Adresse wird als ADR in vCard geschrieben."""
        from datetime import datetime, timezone

        now = datetime.now(tz=timezone.utc)
        contact = Contact(
            id=1,
            user_id="@u:m",
            name="Lisa",
            emails="[]",
            phones="[]",
            role="",
            formality="",
            notes="",
            birthday="",
            address="Musterstr. 1, 04299 Leipzig",
            organization="",
            title="",
            categories="",
            nickname="",
            anniversary="",
            url="",
            vcard_uid="",
            created_at=now,
            updated_at=now,
        )
        vcard = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Lisa\r\nUID:test-123\r\nEND:VCARD\r\n"
        result = client._inject_local_fields(vcard, contact)
        assert "ADR" in result
        assert "Musterstr. 1" in result
        assert "04299" in result
        assert "Leipzig" in result

    def test_inject_address_replaces_existing(self, client):
        """Bestehende ADR wird durch lokale ersetzt."""
        from datetime import datetime, timezone

        now = datetime.now(tz=timezone.utc)
        contact = Contact(
            id=1,
            user_id="@u:m",
            name="Lisa",
            emails="[]",
            phones="[]",
            role="",
            formality="",
            notes="",
            birthday="",
            address="Neustr. 5, 10115 Berlin",
            organization="",
            title="",
            categories="",
            nickname="",
            anniversary="",
            url="",
            vcard_uid="",
            created_at=now,
            updated_at=now,
        )
        vcard = (
            "BEGIN:VCARD\r\n"
            "VERSION:3.0\r\n"
            "FN:Lisa\r\n"
            "UID:test-123\r\n"
            "ADR:;;Altstr. 99;;;;;\r\n"
            "END:VCARD\r\n"
        )
        result = client._inject_local_fields(vcard, contact)
        assert "Altstr. 99" not in result
        assert "Neustr. 5" in result
        assert "Berlin" in result


# ── ADR-Erhalt beim Push (#1781 STOPP-2) ───────────────────────────────


_NC_VCARD_TWO_ADR = "\r\n".join(
    [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "UID:abc-123",
        "FN:Lisa",
        "N:;Lisa;;;",
        "TEL;TYPE=CELL:0170 1",
        "TEL;TYPE=HOME:0341 2",
        "EMAIL;TYPE=HOME:l@x.de",
        "ADR;TYPE=HOME:;;Alte Str. 1;Leipzig;Sachsen;04109;Deutschland",
        "ADR;TYPE=WORK:;;Firmenweg 5;Halle;;06108;",
        "PHOTO;ENCODING=b;TYPE=JPEG:QUJD",
        "CATEGORIES:Freunde",
        "X-FOO:bar",
        "END:VCARD",
        "",
    ]
)


def _adr_lines(vcard_str: str) -> list[tuple[str, list[str]]]:
    """(Wert als Text, TYPE-Parameter) je ADR, in Dateireihenfolge."""
    card = vobject.readOne(vcard_str)
    return [
        (str(a.value), [t.upper() for t in a.params.get("TYPE", [])])
        for a in card.contents.get("adr", [])
    ]


class TestPushPreservesAdr:
    def test_unchanged_address_leaves_all_adr_untouched(self, client):
        """Pull-Freitext unverändert → beide ADR samt TYPE, Region, Land bleiben."""
        pulled = CardDAVSyncClient._vcard_to_dict(_NC_VCARD_TWO_ADR, "@u:m")
        assert pulled["address"] == "Alte Str. 1, 04109 Leipzig, Sachsen, Deutschland"
        contact = _make_contact(
            name="Lisa", address=pulled["address"], vcard_uid="abc-123"
        )

        result = client._inject_local_fields(_NC_VCARD_TWO_ADR, contact)

        assert _adr_lines(result) == _adr_lines(_NC_VCARD_TWO_ADR)

    def test_changed_address_replaces_only_first_adr_keeping_type(self, client):
        contact = _make_contact(
            name="Lisa",
            address="Böhlener Straße 7, 04571 Rötha",
            vcard_uid="abc-123",
        )

        result = client._inject_local_fields(_NC_VCARD_TWO_ADR, contact)

        card = vobject.readOne(result)
        adrs = card.contents["adr"]
        assert len(adrs) == 2
        first, second = adrs
        assert first.value.street == "Böhlener Straße 7"
        assert first.value.code == "04571"
        assert first.value.city == "Rötha"
        assert [t.upper() for t in first.params["TYPE"]] == ["HOME"]
        assert _adr_lines(result)[1] == _adr_lines(_NC_VCARD_TWO_ADR)[1]
        assert [t.upper() for t in second.params["TYPE"]] == ["WORK"]

    def test_changed_address_keeps_other_properties(self, client):
        contact = _make_contact(
            name="Lisa",
            address="Böhlener Straße 7, 04571 Rötha",
            vcard_uid="abc-123",
            emails="[]",
            role="",
            notes="",
            formality="",
        )

        result = client._inject_local_fields(_NC_VCARD_TWO_ADR, contact)

        card = vobject.readOne(result)
        assert [t.value for t in card.contents["tel"]] == ["0170 1", "0341 2"]
        assert card.email.value == "l@x.de"
        assert card.photo.value == b"ABC"
        assert card.categories.value == ["Freunde"]
        assert card.contents["x-foo"][0].value == "bar"
        assert card.uid.value == "abc-123"

    def test_pull_after_push_yields_same_freetext(self, client):
        """Push→Pull ist für die erste ADR stabil (kein Drift über Syncs)."""
        pulled = CardDAVSyncClient._vcard_to_dict(_NC_VCARD_TWO_ADR, "@u:m")
        contact = _make_contact(
            name="Lisa", address=pulled["address"], vcard_uid="abc-123"
        )
        pushed = client._inject_local_fields(_NC_VCARD_TWO_ADR, contact)

        again = CardDAVSyncClient._vcard_to_dict(pushed, "@u:m")

        assert again["address"] == pulled["address"]

    def test_whitespace_around_local_address_is_not_a_change(self, client):
        contact = _make_contact(
            name="Lisa",
            address="  Alte Str. 1, 04109 Leipzig, Sachsen, Deutschland ",
            vcard_uid="abc-123",
        )

        result = client._inject_local_fields(_NC_VCARD_TWO_ADR, contact)

        assert _adr_lines(result) == _adr_lines(_NC_VCARD_TWO_ADR)

    def test_no_local_address_leaves_adr_untouched(self, client):
        contact = _make_contact(name="Lisa", address="", vcard_uid="abc-123")

        result = client._inject_local_fields(_NC_VCARD_TWO_ADR, contact)

        assert _adr_lines(result) == _adr_lines(_NC_VCARD_TWO_ADR)


# ── Address Parsing (Push) ──────────────────────────────────────────────


class TestParseAddressToVcard:
    def test_street_plz_city(self):
        adr = CardDAVSyncClient._parse_address_to_vcard(
            "Untere Eichstädtstraße 1g, 04299 Leipzig"
        )
        assert adr.street == "Untere Eichstädtstraße 1g"
        assert adr.code == "04299"
        assert adr.city == "Leipzig"
        assert adr.country == ""

    def test_street_plz_city_country(self):
        adr = CardDAVSyncClient._parse_address_to_vcard(
            "Musterstr. 1, 10115 Berlin, Deutschland"
        )
        assert adr.street == "Musterstr. 1"
        assert adr.code == "10115"
        assert adr.city == "Berlin"
        assert adr.country == "Deutschland"

    def test_street_plz_city_region_country(self):
        """Pull-Format mit Region: vierter Teil ist das Land (#1781 STOPP-2)."""
        adr = CardDAVSyncClient._parse_address_to_vcard(
            "Alte Str. 1, 04109 Leipzig, Sachsen, Deutschland"
        )
        assert adr.street == "Alte Str. 1"
        assert adr.code == "04109"
        assert adr.city == "Leipzig"
        assert adr.region == "Sachsen"
        assert adr.country == "Deutschland"

    def test_freetext_roundtrip_with_region(self):
        original = "Alte Str. 1, 04109 Leipzig, Sachsen, Deutschland"
        adr = CardDAVSyncClient._parse_address_to_vcard(original)
        assert CardDAVSyncClient._adr_to_freetext(adr) == original

    def test_street_city_without_plz(self):
        adr = CardDAVSyncClient._parse_address_to_vcard("Main Street 5, New York")
        assert adr.street == "Main Street 5"
        assert adr.code == ""
        assert adr.city == "New York"

    def test_street_only(self):
        adr = CardDAVSyncClient._parse_address_to_vcard("Musterstraße 42")
        assert adr.street == "Musterstraße 42"
        assert adr.code == ""
        assert adr.city == ""

    def test_five_digit_plz(self):
        adr = CardDAVSyncClient._parse_address_to_vcard("Hauptstr. 10, 80331 München")
        assert adr.code == "80331"
        assert adr.city == "München"

    def test_four_digit_plz(self):
        """Schweizer/AT PLZ mit 4 Stellen."""
        adr = CardDAVSyncClient._parse_address_to_vcard("Bahnhofstrasse 1, 8001 Zürich")
        assert adr.code == "8001"
        assert adr.city == "Zürich"

    def test_roundtrip_preserves_data(self):
        """Push → Pull roundtrip: Adresse bleibt identisch."""
        original = "Untere Eichstädtstraße 1g, 04299 Leipzig"
        adr = CardDAVSyncClient._parse_address_to_vcard(original)
        # Simuliere Pull-Logik
        parts = []
        if adr.street:
            parts.append(adr.street)
        code_city = []
        if adr.code:
            code_city.append(adr.code)
        if adr.city:
            code_city.append(adr.city)
        if code_city:
            parts.append(" ".join(code_city))
        result = ", ".join(parts)
        assert result == original


# ── SyncResult ─────────────────────────────────────────────────────────


class TestSyncResult:
    def test_str_no_changes(self):
        assert str(SyncResult()) == "keine Änderungen"

    def test_str_with_changes(self):
        r = SyncResult(pushed=3, pulled=2, conflicts=1, errors=["err"])
        s = str(r)
        assert "3 gepusht" in s
        assert "2 gepullt" in s
        assert "1 Konflikte" in s
        assert "1 Fehler" in s


class TestListVcfHrefsFailClosed:
    """P1 (Codex PR #321): _list_vcf_hrefs darf Fehler NICHT als leeres
    Adressbuch signalisieren, und reset_and_pull darf bei Pull-Fehler nicht
    loeschen."""

    def test_raises_on_bad_status(self, client):
        bad = MagicMock(status_code=500)
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=bad
        ):
            with pytest.raises(CardDAVSyncError):
                client._list_vcf_hrefs()

    def test_raises_on_http_error(self, client):
        import httpx

        with patch(
            "elder_berry.tools.carddav_sync.httpx.request",
            side_effect=httpx.ConnectError("refused"),
        ):
            with pytest.raises(CardDAVSyncError):
                client._list_vcf_hrefs()

    def test_valid_empty_addressbook_returns_empty(self, client):
        empty = MagicMock(
            status_code=207,
            text='<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"/>',
        )
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=empty
        ):
            assert client._list_vcf_hrefs() == []

    def test_reset_and_pull_does_not_delete_on_propfind_failure(
        self, client, tmp_path: Path
    ):
        store = ContactStore(db_path=tmp_path / "c.db")
        store.add("@user:matrix.org", "Bestand", role="Vermieter")
        bad = MagicMock(status_code=500)
        try:
            with patch(
                "elder_berry.tools.carddav_sync.httpx.request", return_value=bad
            ):
                with pytest.raises(CardDAVSyncError):
                    client.reset_and_pull(store, "@user:matrix.org")
            # Kein Datenverlust: lokaler Kontakt ist NICHT geloescht worden.
            assert store.find_by_name("@user:matrix.org", "Bestand") is not None
        finally:
            store.close()


class TestFindVcardHrefFailClosed:
    """Phase 104 (S3): der Fallback-Loop darf transiente Fetch-Fehler nicht
    still als 'nicht gefunden' werten (sonst Duplikat beim Push)."""

    def test_transient_fetch_error_raises(self, client):
        import httpx

        with (
            patch.object(
                client, "_list_vcf_hrefs", return_value=["/addressbook/x.vcf"]
            ),
            patch(
                "elder_berry.tools.carddav_sync.httpx.get",
                side_effect=httpx.ConnectError("refused"),
            ),
        ):
            with pytest.raises(CardDAVSyncError):
                client._find_vcard_href("ein-uid")

    def test_404_treated_as_not_found(self, client):
        resp = MagicMock(status_code=404)
        with (
            patch.object(
                client, "_list_vcf_hrefs", return_value=["/addressbook/x.vcf"]
            ),
            patch("elder_berry.tools.carddav_sync.httpx.get", return_value=resp),
        ):
            assert client._find_vcard_href("ein-uid") is None

    @pytest.mark.parametrize("status", [500, 502, 503, 429, 401, 403])
    def test_transient_status_raises(self, client, status):
        # httpx.get wirft bei diesen Stati NICHT von selbst -> der Handler muss
        # fail-closen, sonst Duplikat (Codex PR #322 P1).
        resp = MagicMock(status_code=status)
        with (
            patch.object(
                client, "_list_vcf_hrefs", return_value=["/addressbook/x.vcf"]
            ),
            patch("elder_berry.tools.carddav_sync.httpx.get", return_value=resp),
        ):
            with pytest.raises(CardDAVSyncError):
                client._find_vcard_href("ein-uid")


# ── WAF-User-Agent (#1347) ─────────────────────────────────────────────
#
# Sieben Modul-Level-httpx-Aufrufe, keine Client-Konstruktion. Die Inventur
# in #1343 suchte nur nach httpx.Client( und uebersah die Datei -- der
# gesamte CardDAV-Kontaktabgleich war seit dem Ruleset-Update blockiert.


class TestWAFUserAgent:
    def test_propfind_sendet_ua_und_behaelt_content_type_und_depth(self, client):
        from elder_berry.core.http_defaults import USER_AGENT

        resp = MagicMock()
        resp.status_code = 207
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=resp
        ) as mock_request:
            client.is_available()

        headers = mock_request.call_args.kwargs["headers"]
        assert headers["User-Agent"] == USER_AGENT
        assert headers["Content-Type"] == "application/xml"
        assert headers["Depth"] == "0"

    def test_vcard_put_sendet_ua_und_behaelt_vcard_content_type(self, client):
        """Ein ueberschriebener Content-Type zerlegt die vCard-Schreiboperation."""
        from elder_berry.core.http_defaults import USER_AGENT

        resp = MagicMock()
        resp.status_code = 201
        contact = _make_contact()
        with patch(
            "elder_berry.tools.carddav_sync.httpx.put", return_value=resp
        ) as mock_put:
            client._create_new_vcard(contact)

        headers = mock_put.call_args.kwargs["headers"]
        assert headers["User-Agent"] == USER_AGENT
        assert headers["Content-Type"] == "text/vcard; charset=utf-8"

    def test_vcard_get_sendet_ua(self, client):
        """Stelle ohne vorbestehende Header -- der UA kommt trotzdem mit."""
        from elder_berry.core.http_defaults import USER_AGENT

        resp = MagicMock()
        resp.status_code = 404
        with patch(
            "elder_berry.tools.carddav_sync.httpx.get", return_value=resp
        ) as mock_get:
            client._href_to_url("/x.vcf")
            with patch.object(client, "_find_vcard_href", return_value="/x.vcf"):
                client._update_existing_vcard(_make_contact(vcard_uid="uid-1"))

        assert mock_get.call_args.kwargs["headers"]["User-Agent"] == USER_AGENT

    def test_kein_httpx_aufruf_ohne_header(self):
        """Struktur-Guard: ein achter Aufruf ohne UA faellt hier auf."""
        import ast
        import inspect
        import sys

        mod = sys.modules[CardDAVSyncClient.__module__]

        verbs = {
            "get",
            "post",
            "put",
            "patch",
            "delete",
            "head",
            "options",
            "request",
            "stream",
        }
        tree = ast.parse(inspect.getsource(mod))
        ohne_header = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in verbs
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "httpx"
            and not any(kw.arg == "headers" for kw in node.keywords)
        ]

        assert ohne_header == [], f"httpx-Aufrufe ohne UA in Zeile {ohne_header}"
