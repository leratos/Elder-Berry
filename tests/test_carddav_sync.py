"""Tests für CardDAVSyncClient – CardDAV-Sync für Nextcloud Contacts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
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
        assert "X-ELDERBERRY-ROLE:Vermieter" in vcard
        assert "[Rolle:" not in vcard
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

    def test_role_is_property_not_in_note(self, client):
        contact = _make_contact(role="Schwester", notes="Mag Katzen")
        vcard = client._contact_to_vcard(contact)
        assert "X-ELDERBERRY-ROLE:Schwester" in vcard
        assert "NOTE:Mag Katzen" in vcard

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
        assert data["notes"] == "Rolle: Vermieter\nHat Hund namens Rex"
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
        assert data["notes"] == "Rolle: Zahnarzt\nTermin Dienstag"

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
            # Neuanlage nur mit Store (UID wird lokal eingetragen, #1807 V1)
            result = client.push_contacts(contacts, contact_store=MagicMock())
        assert (result.created, result.pushed) == (2, 0)
        assert result.errors == []

    def test_push_server_error(self, client):
        contacts = [_make_contact()]
        mock_resp = MagicMock(status_code=500)
        with patch("elder_berry.tools.carddav_sync.httpx.put", return_value=mock_resp):
            result = client.push_contacts(contacts, contact_store=MagicMock())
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

        def fake_pull(user_id, uid_href_map=None, failed_hrefs=None, eb_fields=None):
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

        assert ok == "geschrieben"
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
        assert CardDAVSyncClient.adr_to_freetext(adr) == original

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
        assert str(SyncResult()) == "alles aktuell (0 Kontakte)"

    def test_str_with_changes(self):
        r = SyncResult(pushed=3, pulled=2, conflicts=1, errors=["err"])
        s = str(r)
        assert "3 in Nextcloud ergänzt" in s
        assert "2 neu aus Nextcloud" in s
        assert "1 Konflikte" in s
        assert "1 Fehler" in s


class TestListVcfHrefsFailClosed:
    """P1 (Codex PR #321): _list_card_hrefs darf Fehler NICHT als leeres
    Adressbuch signalisieren, und reset_and_pull darf bei Pull-Fehler nicht
    loeschen."""

    def test_raises_on_bad_status(self, client):
        bad = MagicMock(status_code=500)
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=bad
        ):
            with pytest.raises(CardDAVSyncError):
                client._list_card_hrefs()

    def test_raises_on_http_error(self, client):
        import httpx

        with patch(
            "elder_berry.tools.carddav_sync.httpx.request",
            side_effect=httpx.ConnectError("refused"),
        ):
            with pytest.raises(CardDAVSyncError):
                client._list_card_hrefs()

    def test_valid_empty_addressbook_returns_empty(self, client):
        empty = MagicMock(
            status_code=207,
            text='<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"/>',
        )
        with patch(
            "elder_berry.tools.carddav_sync.httpx.request", return_value=empty
        ):
            assert client._list_card_hrefs() == []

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
                client, "_list_card_hrefs", return_value=["/addressbook/x.vcf"]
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
                client, "_list_card_hrefs", return_value=["/addressbook/x.vcf"]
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
                client, "_list_card_hrefs", return_value=["/addressbook/x.vcf"]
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
            client._create_new_vcard(contact, contact_store=MagicMock())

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


# ══ STOPP-4 (#1799 mit #1806-#1809): keine Neuanlage, stabile Zuordnung, ══
# ══ NOTE bleibt, kein Leer-PUT, Sync-Sperre                              ══

_BASE = "/remote.php/dav/addressbooks/users/testuser/contacts/"
_HOST = "https://cloud.example.com"
USER_ID = "@user:matrix.org"


def _vc(uid: str, fn: str, *extra: str) -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0"]
    if uid:
        lines.append(f"UID:{uid}")
    lines += [f"FN:{fn}", f"N:;{fn};;;", *extra, "END:VCARD", ""]
    return "\r\n".join(lines)


class _FakeNC:
    """Nextcloud-Attrappe: PROPFIND/GET/PUT auf einem dict href -> vCard.

    Dateinamen sind absichtlich != UID (wie bei Fremd-Clients), damit der
    teure Scan in _find_vcard_href greift. PUT respektiert If-None-Match.
    """

    def __init__(self, cards: dict[str, str]) -> None:
        self.cards = {f"{_BASE}{k}": v for k, v in cards.items()}
        self.puts: list[tuple[str, dict[str, str]]] = []
        self.fail_get: dict[str, object] = {}  # href-Dateiname -> Status/Exception

    def request(self, method, url, **kw):
        self.propfinds = getattr(self, "propfinds", 0) + 1
        body = "".join(
            f"<d:response><d:href>{h}</d:href></d:response>" for h in self.cards
        )
        return MagicMock(
            status_code=207,
            text=f'<d:multistatus xmlns:d="DAV:">{body}</d:multistatus>',
        )

    def get(self, url, **kw):
        href = url[len(_HOST):]
        fail = self.fail_get.get(href.rsplit("/", 1)[-1])
        if isinstance(fail, Exception):
            raise fail
        if fail is not None:
            return MagicMock(status_code=fail, text="")
        if href in self.cards:
            # ETag = Inhalts-Hash: ändert sich mit jedem PUT (wie Nextcloud).
            etag = f'"{abs(hash(self.cards[href]))}"'
            return MagicMock(status_code=200, text=self.cards[href], headers={"ETag": etag})
        return MagicMock(status_code=404, text="", headers={})

    def put(self, url, content=b"", headers=None, **kw):
        href = url[len(_HOST):]
        headers = dict(headers or {})
        self.puts.append((href, headers))
        if headers.get("If-None-Match") == "*" and href in self.cards:
            return MagicMock(status_code=412)
        self.cards[href] = content.decode("utf-8")
        return MagicMock(status_code=201)

    def files(self) -> list[str]:
        return sorted(h.rsplit("/", 1)[-1] for h in self.cards)

    def card(self, filename: str) -> str:
        return self.cards[f"{_BASE}{filename}"]

    def patches(self):
        mod = "elder_berry.tools.carddav_sync.httpx"
        return (
            patch(f"{mod}.request", self.request),
            patch(f"{mod}.get", self.get),
            patch(f"{mod}.put", self.put),
        )


def _run(nc: _FakeNC, fn):
    p1, p2, p3 = nc.patches()
    with p1, p2, p3:
        return fn()


@pytest.fixture
def cstore(tmp_path: Path) -> ContactStore:
    s = ContactStore(db_path=tmp_path / "stopp4.db")
    yield s
    s.close()


class TestNoRecreate:
    """V1: Für Kontakte mit vcard_uid wird NIE neu angelegt."""

    def test_sync_does_not_resurrect_contact_deleted_in_nc(self, client, cstore):
        """#1806 S-B: Leiche mit Adresse (in Push-Auswahl), vCard in NC weg.

        F17 E4 (elder-berry#1906): neuer Vertrag -- der Kontakt wird lokal
        entfernt. Weiterhin KEINE Neuanlage in NC.
        """
        nc = _FakeNC({"a.vcf": _vc("uuid-a", "Anna")})
        cstore.add(USER_ID, "Anna", vcard_uid="uuid-a")
        cstore.add(
            USER_ID, "Nadine Zuhause", vcard_uid="4a4ff1ca", address="Weg 1, 04109 Leipzig"
        )

        result = _run(nc, lambda: client.sync(cstore, USER_ID))

        assert nc.files() == ["a.vcf"]  # keine elderberry-Kopie
        assert nc.puts == []
        assert result.pushed == 0
        assert result.deleted == 1
        assert result.deleted_names == ["Nadine Zuhause"]
        assert cstore.find_by_name(USER_ID, "Nadine Zuhause") is None

    def test_second_sync_keeps_uid_no_relink_to_copy(self, client, cstore):
        """Früher: Kopie angelegt, nächster Pull hängte lokal per Name um.

        F17 E4: lokal entfernt, auch nach dem zweiten Sync keine Kopie in NC.
        """
        nc = _FakeNC({"a.vcf": _vc("uuid-a", "Anna")})
        cstore.add(USER_ID, "Nadine", vcard_uid="gone", address="Weg 1, 04109 Leipzig")
        for _ in range(2):
            _run(nc, lambda: client.sync(cstore, USER_ID))
        assert nc.files() == ["a.vcf"]
        assert nc.puts == []
        assert cstore.find_by_name(USER_ID, "Nadine") is None

    def test_push_contacts_with_uid_never_creates(self, client, cstore):
        nc = _FakeNC({"a.vcf": _vc("uuid-a", "Anna")})
        leiche = cstore.add(USER_ID, "Weg", vcard_uid="gone", role="x")
        result = _run(
            nc, lambda: client.push_contacts([leiche], contact_store=cstore)
        )
        assert nc.puts == []
        assert result.skipped == 1

    def test_local_only_contact_is_created_with_if_none_match(self, client, cstore):
        nc = _FakeNC({})
        c = cstore.add(USER_ID, "Zuhause", address="Musterstr. 5, 12345 Berlin")

        result = _run(nc, lambda: client.sync(cstore, USER_ID))

        assert (result.created, result.pushed) == (1, 0)
        assert nc.files() == [f"elderberry-contact-{c.id}.vcf"]
        assert nc.puts[0][1]["If-None-Match"] == "*"
        assert cstore.get_by_id(c.id).vcard_uid == f"elderberry-contact-{c.id}"

    def test_create_without_store_is_refused(self, client):
        nc = _FakeNC({})
        result = _run(nc, lambda: client.push_contacts([_make_contact(id=7)]))
        assert nc.puts == []
        assert result.skipped == 1

    def test_create_does_not_overwrite_existing_file(self, client, cstore):
        """#1806 P0.9: PUT ohne If-None-Match hätte die Datei ersetzt."""
        c = cstore.add(USER_ID, "Neu")
        existing = _vc("elderberry-contact-x", "Andere Person")
        nc = _FakeNC({f"elderberry-contact-{c.id}.vcf": existing})

        result = _run(nc, lambda: client.push_contacts([c], contact_store=cstore))

        assert nc.card(f"elderberry-contact-{c.id}.vcf") == existing
        assert result.skipped == 1
        assert cstore.get_by_id(c.id).vcard_uid == ""


class TestLookupFailClosed:
    """N1 (nur Test): Lookup-Fehler -> übersprungen, keine Neuanlage."""

    @pytest.mark.parametrize(
        "failure", [503, 429, httpx.ReadTimeout("langsam")], ids=["503", "429", "timeout"]
    )
    def test_lookup_error_skips_contact_and_continues(self, client, cstore, failure):
        nc = _FakeNC(
            {
                "x1.vcf": _vc("uuid-other", "Other"),
                "x2.vcf": _vc("uuid-b", "Bert", "NOTE:[Rolle: Alt]"),
            }
        )
        nc.fail_get["x1.vcf"] = failure  # Scan nach uuid-a scheitert hier
        a = cstore.add(USER_ID, "Anna", vcard_uid="uuid-a", role="Freundin")
        b = cstore.add(USER_ID, "Bert", vcard_uid="uuid-b", role="Neu")

        result = _run(
            nc,
            lambda: client.push_contacts(
                [a, b], uid_href_map={"uuid-b": f"{_BASE}x2.vcf"}, contact_store=cstore
            ),
        )

        assert [h for h, _ in nc.puts] == [f"{_BASE}x2.vcf"]  # nur Bert
        assert result.skipped == 1
        assert result.pushed == 1
        assert not any("elderberry" in f for f in nc.files())


class TestStableMapping:
    """V3: Namens-Rückfallregel hängt eine bestehende UID nicht mehr um."""

    @pytest.mark.parametrize("order", [["A", "B"], ["B", "A"]])
    def test_second_vcard_same_name_is_not_taken(self, client, cstore, order, caplog):
        cstore.add(USER_ID, "Lisa", vcard_uid="A")
        nc = _FakeNC({f"{u}x.vcf": _vc(u, "Lisa") for u in order})

        with caplog.at_level("WARNING"):
            result = _run(nc, lambda: client.sync(cstore, USER_ID))

        assert cstore.find_by_name(USER_ID, "Lisa").vcard_uid == "A"
        assert result.skipped == 1
        assert "zweite vCard gleichen Namens" in caplog.text

    def test_relink_when_old_uid_gone_from_complete_listing(self, client, cstore):
        cstore.add(USER_ID, "Lisa", vcard_uid="OLD")
        nc = _FakeNC({"n.vcf": _vc("NEW", "Lisa")})
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa").vcard_uid == "NEW"

    def test_no_relink_when_listing_incomplete(self, client, cstore):
        cstore.add(USER_ID, "Lisa", vcard_uid="OLD")
        nc = _FakeNC({"n.vcf": _vc("NEW", "Lisa"), "o.vcf": _vc("OLD", "Lisa")})
        nc.fail_get["o.vcf"] = 500  # alte vCard nicht lesbar -> nicht "weg"
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa").vcard_uid == "OLD"

    def test_vcard_without_uid_maps_by_filename_and_creates_no_copy(
        self, client, cstore
    ):
        """#1806 P4: früher legte der erste Sync eine elderberry-Kopie an."""
        nc = _FakeNC({"ohne-uid.vcf": _vc("", "Ohne Uid", "ADR:;;Weg 1;Ort;;12345;")})
        for _ in range(2):
            _run(nc, lambda: client.sync(cstore, USER_ID))
        assert nc.files() == ["ohne-uid.vcf"]
        assert cstore.find_by_name(USER_ID, "Ohne Uid").vcard_uid == "href:ohne-uid"
        # F19 B5: "förmlich" wird nicht mehr ergänzt -> gar kein PUT.
        assert nc.puts == []

    def test_filename_identity_never_merges_with_real_uid(self, client, cstore):
        """Codex PR #455 P2: a.vcf ohne UID (Alice) vs. b.vcf mit UID:a (Bob)."""
        nc = _FakeNC(
            {
                "a.vcf": _vc("", "Alice", "ADR:;;Weg 1;Ort;;12345;"),
                "b.vcf": _vc("a", "Bob", "ADR:;;Bobweg 2;Ort;;12345;"),
            }
        )
        _run(nc, lambda: client.sync(cstore, USER_ID))
        alice = cstore.find_by_name(USER_ID, "Alice")
        bob = cstore.find_by_name(USER_ID, "Bob")
        assert (alice.vcard_uid, bob.vcard_uid) == ("href:a", "a")
        assert alice.id != bob.id
        cstore.update(alice.id, role="nur Alice")

        _run(nc, lambda: client.sync(cstore, USER_ID))

        assert "nur Alice" in nc.card("a.vcf")
        assert "nur Alice" not in nc.card("b.vcf")
        assert "Bobweg" in cstore.find_by_name(USER_ID, "Bob").address
        assert cstore.find_by_name(USER_ID, "Alice").role == "nur Alice"

    def test_find_href_for_filename_identity_uses_filename_only(self, client):
        nc = _FakeNC({"a.vcf": _vc("", "Alice"), "x.vcf": _vc("href:a", "Fake")})
        assert _run(nc, lambda: client._find_vcard_href("href:a")) == f"{_BASE}a.vcf"
        assert _run(nc, lambda: client._find_vcard_href("href:fehlt")) is None

    def test_pull_into_uses_same_rule(self, client, cstore):
        cstore.add(USER_ID, "Lisa", vcard_uid="A")
        nc = _FakeNC({"a.vcf": _vc("A", "Lisa"), "b.vcf": _vc("B", "Lisa")})
        result = _run(nc, lambda: client.pull_into(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa").vcard_uid == "A"
        assert result.skipped == 1
        assert nc.puts == []

    def test_reset_aborts_on_unreadable_vcard(self, client, cstore):
        cstore.add(USER_ID, "Lisa", vcard_uid="A")
        nc = _FakeNC({"a.vcf": _vc("A", "Lisa"), "b.vcf": _vc("B", "Bert")})
        nc.fail_get["b.vcf"] = 500
        with pytest.raises(CardDAVSyncError):
            _run(nc, lambda: client.reset_and_pull(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa") is not None


class TestNoteKept:
    """V4 (seit F19 E2 ohne Ausnahme): Fremder Notiztext wird nie überschrieben."""

    def _setup(self, cstore, nc_note: str | None, **local):
        extra = ["ADR:;;Weg 1;Leipzig;;04109;"]
        if nc_note is not None:
            extra.append(f"NOTE:{nc_note}")
        nc = _FakeNC({"m.vcf": _vc("uuid-m", "Max", *extra)})
        cstore.add(
            USER_ID, "Max", vcard_uid="uuid-m", address="Weg 1, 04109 Leipzig", **local
        )
        return nc

    def test_nc_note_survives_sync_for_contact_in_push_selection(self, client, cstore):
        """#1806 S-D: Kontakt mit Adresse + nachträgliche NC-Notiz."""
        nc = self._setup(cstore, "Allergie Penicillin")
        for _ in range(2):
            _run(nc, lambda: client.sync(cstore, USER_ID))
        assert "NOTE:Allergie Penicillin" in nc.card("m.vcf")

    def test_role_only_does_not_overwrite_foreign_note(self, client, cstore):
        nc = self._setup(cstore, "Allergie Penicillin", role="Freund")
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert "NOTE:Allergie Penicillin" in nc.card("m.vcf")

    def test_only_own_role_marker_removes_note(self, client, cstore):
        nc = self._setup(cstore, "[Rolle: Alt]", role="Neu")
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert "NOTE" not in nc.card("m.vcf")
        assert "X-ELDERBERRY-ROLE:Neu" in nc.card("m.vcf")

    def test_role_only_adds_no_note(self, client, cstore):
        nc = self._setup(cstore, None, role="Neu")
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert "NOTE" not in nc.card("m.vcf")
        assert "X-ELDERBERRY-ROLE:Neu" in nc.card("m.vcf")

    def test_nc_note_wins_over_local_notes(self, client, cstore):
        """F19 W-1: früher überschrieb die lokale Notiz die aus NC (B1)."""
        nc = self._setup(cstore, "aus NC", notes="lokal alt")
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert "NOTE:aus NC" in nc.card("m.vcf")
        assert nc.puts == []
        assert cstore.find_by_name(USER_ID, "Max").notes == "aus NC"


class TestNoEmptyPut:
    """N3: kein PUT ohne inhaltliche Änderung."""

    def _lisa(self, cstore, nc_extra: tuple[str, ...]):
        nc = _FakeNC(
            {
                "l.vcf": _vc(
                    "uuid-l",
                    "Lisa",
                    "TEL;TYPE=CELL:0170 1",
                    "PHOTO;ENCODING=b;TYPE=JPEG:QUJD",
                    *nc_extra,
                )
            }
        )
        cstore.add(
            USER_ID,
            "Lisa",
            vcard_uid="uuid-l",
            role="Freundin",
            notes="mag Katzen",
            formality="persönlich",
            phones='[{"type": "cell", "number": "0170 1"}]',
            address="Alte Str. 1, 04109 Leipzig",
        )
        return nc

    def test_unchanged_contact_is_not_put(self, client, cstore, caplog):
        nc = self._lisa(
            cstore,
            (
                "ADR:;;Alte Str. 1;Leipzig;;04109;",
                "NOTE:mag Katzen",
                "X-ELDERBERRY-ROLE:Freundin",
                "X-ELDERBERRY-FORMALITY:persönlich",
            ),
        )
        with caplog.at_level("INFO"):
            result = _run(nc, lambda: client.sync(cstore, USER_ID))
        assert nc.puts == []
        assert result.pushed == 0
        assert result.unchanged == 1
        assert "Kontakt-Sync fertig in" in caplog.text
        assert "1 unverändert" in caplog.text

    def test_changed_contact_is_put_once_then_unchanged(self, client, cstore):
        nc = self._lisa(cstore, ())  # NC kennt Rolle/Adresse/Anrede noch nicht
        first = _run(nc, lambda: client.sync(cstore, USER_ID))
        second = _run(nc, lambda: client.sync(cstore, USER_ID))
        assert len(nc.puts) == 1
        assert (first.pushed, second.pushed, second.unchanged) == (1, 0, 1)
        assert "PHOTO" in nc.card("l.vcf")

    def test_same_content_detects_region_change(self):
        a = _vc("u", "X", "ADR;TYPE=HOME:;;Weg 1;Leipzig;Sachsen;04109;DE")
        b = _vc("u", "X", "ADR;TYPE=HOME:;;Weg 1;Leipzig;;04109;DE")
        assert CardDAVSyncClient.same_content(a, a) is True
        assert CardDAVSyncClient.same_content(a, b) is False

    def test_same_content_ignores_property_order(self):
        a = _vc("u", "X", "TEL:1", "EMAIL:a@b.de")
        b = _vc("u", "X", "EMAIL:a@b.de", "TEL:1")
        assert CardDAVSyncClient.same_content(a, b) is True


class TestSyncLock:
    """N4: höchstens ein Sync gleichzeitig, sofortige Ablehnung, Freigabe."""

    def test_second_sync_is_refused_immediately(self, client, cstore):
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy, exclusive_sync

        with exclusive_sync("test"):
            with pytest.raises(CardDAVSyncBusy):
                client.sync(cstore, USER_ID)
            with pytest.raises(CardDAVSyncBusy):
                client.pull_into(cstore, USER_ID)
            with pytest.raises(CardDAVSyncBusy):
                client.reset_and_pull(cstore, USER_ID)

    def test_lock_released_after_exception(self, client, cstore):
        from elder_berry.tools.carddav_sync import exclusive_sync

        with patch.object(client, "pull_contacts", side_effect=RuntimeError("kaputt")):
            with pytest.raises(RuntimeError):
                client.sync(cstore, USER_ID)
        with exclusive_sync("danach"):
            pass  # wäre ohne Freigabe CardDAVSyncBusy

    def test_parallel_threads_only_one_runs(self, client, cstore):
        import threading

        from elder_berry.tools.carddav_sync import CardDAVSyncBusy

        entered = threading.Event()
        release = threading.Event()

        def slow_pull(*a, **kw):
            entered.set()
            release.wait(5)
            return []

        outcome: list[str] = []
        with patch.object(client, "pull_contacts", side_effect=slow_pull):
            t = threading.Thread(target=lambda: client.sync(cstore, USER_ID))
            t.start()
            assert entered.wait(5)
            try:
                client.sync(cstore, USER_ID)
                outcome.append("lief")
            except CardDAVSyncBusy:
                outcome.append("abgelehnt")
            release.set()
            t.join(5)
        assert outcome == ["abgelehnt"]


class TestStoppFourErrorPaths:
    """Fehlerzweige, die fachlich zählen (Codecov PR #455)."""

    def test_pull_get_exception_marks_listing_incomplete(self, client, cstore):
        cstore.add(USER_ID, "Lisa", vcard_uid="OLD")
        nc = _FakeNC({"n.vcf": _vc("NEW", "Lisa"), "o.vcf": _vc("OLD", "Lisa")})
        nc.fail_get["o.vcf"] = httpx.ConnectError("weg")
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa").vcard_uid == "OLD"

    def test_failed_update_put_is_not_counted_as_pushed(self, client, cstore):
        nc = _FakeNC({"m.vcf": _vc("uuid-m", "Max")})
        nc.put = lambda url, **kw: MagicMock(status_code=500)
        c = cstore.add(USER_ID, "Max", vcard_uid="uuid-m", role="Freund")
        result = _run(
            nc,
            lambda: client.push_contacts(
                [c], uid_href_map={"uuid-m": f"{_BASE}m.vcf"}, contact_store=cstore
            ),
        )
        assert (result.pushed, result.skipped, result.unchanged) == (0, 0, 0)
        assert result.errors == ["PUT Max: Fehler: PUT HTTP 500"]  # Copilot #455

    def test_same_content_unparsable_counts_as_changed(self):
        assert CardDAVSyncClient.same_content("kaputt", _vc("u", "X")) is False


class TestCopilotReview455:
    """Copilot-Review PR #455 (c033b58), je Befund ein Test."""

    def test_unparsable_vcard_counts_as_failed_read(self, client, cstore):
        """Parsefehler/ohne FN: Reset bricht ab, kein Umhängen."""
        cstore.add(USER_ID, "Lisa", vcard_uid="OLD")
        nc = _FakeNC({"n.vcf": _vc("NEW", "Lisa"), "o.vcf": "kein vcard"})
        result = _run(nc, lambda: client.sync(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa").vcard_uid == "OLD"
        assert "GET o.vcf: nicht lesbar" in result.errors
        with pytest.raises(CardDAVSyncError):
            _run(nc, lambda: client.reset_and_pull(cstore, USER_ID))
        assert cstore.find_by_name(USER_ID, "Lisa") is not None

    def test_duplicate_uid_is_neither_taken_nor_pushed(self, client, cstore):
        cstore.add(USER_ID, "Lisa", vcard_uid="D", notes="lokal")
        nc = _FakeNC({"a.vcf": _vc("D", "Lisa"), "b.vcf": _vc("D", "Bob")})
        result = _run(nc, lambda: client.sync(cstore, USER_ID))
        assert nc.puts == []
        assert cstore.find_by_name(USER_ID, "Bob") is None
        assert result.skipped == 3  # 2x Pull + 1x Push

    def test_sync_pull_takes_role_and_notes_from_nc(self, client, cstore):
        cstore.add(USER_ID, "Max", vcard_uid="m", role="Alt", notes="alt")
        nc = _FakeNC({"m.vcf": _vc("m", "Max", "NOTE:[Rolle: Neu]\\nneu aus NC")})
        _run(nc, lambda: client.pull_into(cstore, USER_ID))
        max_ = cstore.find_by_name(USER_ID, "Max")
        assert (max_.role, max_.notes) == ("Neu", "neu aus NC")
        assert nc.puts == []

    def test_no_new_vcard_while_listing_incomplete(self, client, cstore):
        """Lokaler Kontakt ohne UID + gleichnamige, gerade nicht lesbare vCard."""
        cstore.add(USER_ID, "Zuhause", address="Weg 1, 04109 Leipzig")
        nc = _FakeNC({"z.vcf": _vc("uuid-z", "Zuhause")})
        nc.fail_get["z.vcf"] = 503
        result = _run(nc, lambda: client.sync(cstore, USER_ID))
        assert nc.puts == []
        assert nc.files() == ["z.vcf"]
        assert result.skipped == 1

    def test_role_marker_removed_rest_of_note_kept(self, client, cstore):
        nc = _FakeNC(
            {
                "m.vcf": _vc(
                    "m", "Max", "ADR:;;Weg 1;Leipzig;;04109;",
                    "NOTE:[Rolle: Alt]\\nAllergie Penicillin",
                )
            }
        )
        cstore.add(
            USER_ID, "Max", vcard_uid="m", role="Neu", address="Weg 1, 04109 Leipzig"
        )
        _run(nc, lambda: client.sync(cstore, USER_ID))
        import vobject as _vo

        note = _vo.readOne(nc.card("m.vcf")).note.value
        assert note == "Allergie Penicillin"
        assert "X-ELDERBERRY-ROLE:Neu" in nc.card("m.vcf")

    def test_failed_reads_reported_by_pull_into(self, client, cstore):
        nc = _FakeNC({"a.vcf": _vc("a", "A"), "b.vcf": _vc("b", "B")})
        nc.fail_get["b.vcf"] = 503
        result = _run(nc, lambda: client.pull_into(cstore, USER_ID))
        assert result.errors == ["GET b.vcf: nicht lesbar"]

    def test_missing_uid_after_complete_listing_needs_no_scan(self, client, cstore):
        nc = _FakeNC({f"x{i}.vcf": _vc(f"u{i}", f"P{i}") for i in range(5)})
        cstore.add(USER_ID, "Leiche", vcard_uid="gone", address="Weg 1, 04109 Leipzig")
        _run(nc, lambda: client.sync(cstore, USER_ID))
        assert nc.propfinds == 1  # nur das Pull-Listing, kein Such-Scan


def test_reset_aborts_on_duplicate_uid_before_deleting(client, cstore):
    """Codex PR #455 (a14efeb): Reset löschte erst, übersprang dann beide."""
    cstore.add(USER_ID, "Lisa", vcard_uid="D")
    cstore.add(USER_ID, "Tom", vcard_uid="t")
    nc = _FakeNC({"a.vcf": _vc("D", "Lisa"), "b.vcf": _vc("D", "Bob")})
    with pytest.raises(CardDAVSyncError, match="mehrfach"):
        _run(nc, lambda: client.reset_and_pull(cstore, USER_ID))
    assert len(cstore.list_all(USER_ID, 10)) == 2


class TestSyncIfMatch:
    """F16 E6 (#1822): Sync-Update-PUT mit If-Match, 412 -> übersprungen."""

    def _run_push(self, client, cstore, put_status):
        c = cstore.add(USER_ID, "Max", vcard_uid="uuid-m", role="Freund")
        get = MagicMock(
            return_value=MagicMock(
                status_code=200, text=_vc("uuid-m", "Max"), headers={"ETag": '"e7"'}
            )
        )
        put = MagicMock(return_value=MagicMock(status_code=put_status))
        with (
            patch("elder_berry.tools.carddav_sync.httpx.get", get),
            patch("elder_berry.tools.carddav_sync.httpx.put", put),
        ):
            result = client.push_contacts(
                [c], uid_href_map={"uuid-m": f"{_BASE}m.vcf"}, contact_store=cstore
            )
        return result, put

    def test_put_sends_if_match_from_get(self, client, cstore):
        result, put = self._run_push(client, cstore, 204)
        assert put.call_args.kwargs["headers"]["If-Match"] == '"e7"'
        assert result.pushed == 1

    def test_412_is_skipped_not_error(self, client, cstore, caplog):
        with caplog.at_level("WARNING"):
            result, _ = self._run_push(client, cstore, 412)
        assert (result.pushed, result.skipped, result.errors) == (0, 1, [])
        assert "inzwischen in Nextcloud geändert" in caplog.text

    def test_no_etag_means_no_unprotected_write(self, client, cstore):
        """Copilot PR #456: ohne ETag kein PUT ohne Konfliktschutz."""
        c = cstore.add(USER_ID, "Max", vcard_uid="uuid-m", role="Freund")
        get = MagicMock(return_value=MagicMock(status_code=200, text=_vc("uuid-m", "Max"), headers={}))
        put = MagicMock(return_value=MagicMock(status_code=204))
        with (
            patch("elder_berry.tools.carddav_sync.httpx.get", get),
            patch("elder_berry.tools.carddav_sync.httpx.put", put),
        ):
            result = client.push_contacts(
                [c], uid_href_map={"uuid-m": f"{_BASE}m.vcf"}, contact_store=cstore
            )
        put.assert_not_called()
        assert result.skipped == 1
