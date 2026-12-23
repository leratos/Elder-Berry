"""Nextcloud-CardDAV-Attrappe für die F17-Tests (elder-berry#1906).

PROPFIND/REPORT/GET/PUT/DELETE auf einem dict href -> vCard, mit ETag je
vCard. PUT und DELETE prüfen If-Match (412 bei Abweichung). Fehler lassen
sich je Methode einspielen. Kein Testmodul (wird nicht gesammelt).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import MagicMock, patch

from elder_berry.tools.carddav_sync import CardDAVSyncClient
from elder_berry.tools.contact_store import ContactStore

HOST = "https://cloud.example.com"
BASE = "/remote.php/dav/addressbooks/users/testuser/contacts/"
USER = "@u:m"

T = TypeVar("T")


def vc(uid: str, fn: str, *extra: str) -> str:
    head = ["BEGIN:VCARD", "VERSION:3.0"] + ([f"UID:{uid}"] if uid else [])
    return "\r\n".join([*head, f"FN:{fn}", f"N:;{fn};;;", *extra, "END:VCARD", ""])


class FakeCardDAV:
    """Adressbuch-Attrappe mit ETag und If-Match für PUT und DELETE."""

    _counter = itertools.count(1)

    def __init__(self, cards: dict[str, str]) -> None:
        self.cards: dict[str, str] = {}
        self.etags: dict[str, str] = {}
        for name, text in cards.items():
            self.add(name, text)
        self.deletes: list[tuple[str, dict[str, str]]] = []
        self.puts: list[tuple[str, dict[str, str]]] = []
        self.delete_status: int | None = None
        self.delete_error: Exception | None = None
        self.delete_applies_before_error = False
        #: F20: PUT-Antwort oder -Fehler einspielen (vor/nach dem Schreiben).
        self.put_status: int | None = None
        self.put_error: Exception | None = None
        self.put_applies_before_error = False
        #: F20 (B5): sabre/dav kann die Karte beim Speichern verändern.
        self.on_store: Callable[[str], str] | None = None
        self.get_error: Exception | None = None
        self.propfind_error: Exception | None = None
        self.fail_get: set[str] = set()
        #: #1930: zusätzliche Listing-Einträge (Name, getcontenttype oder None),
        #: die keine Karten im Adressbuch sind.
        self.extra_entries: list[tuple[str, str | None]] = []
        #: #1930: getcontenttype weglassen (Server ohne diese Eigenschaft).
        self.send_content_type = True

    # ── Teststeuerung ────────────────────────────────────────────────

    def add(self, name: str, text: str) -> None:
        href = f"{BASE}{name}"
        self.cards[href] = text
        self.etags[href] = f'"e{next(self._counter)}"'

    def remove(self, name: str) -> None:
        href = f"{BASE}{name}"
        self.cards.pop(href, None)
        self.etags.pop(href, None)

    def files(self) -> list[str]:
        return sorted(h.rsplit("/", 1)[-1] for h in self.cards)

    # ── httpx-Attrappen ──────────────────────────────────────────────

    def request(self, method: str, url: str, content: bytes = b"", **kw: Any) -> Any:
        if self.propfind_error is not None:
            raise self.propfind_error
        if method == "REPORT":
            match = re.search(r'match-type="equals">([^<]*)<', content.decode())
            uid = match.group(1) if match else ""
            hrefs = [h for h in self.cards if f"\r\nUID:{uid}\r\n" in self.cards[h]]
            body = "".join(f"<d:response><d:href>{h}</d:href></d:response>" for h in hrefs)
        else:
            # Wie Nextcloud: das Adressbuch selbst, dann jede Karte mit Typ.
            ctype = "text/vcard; charset=utf-8" if self.send_content_type else None
            entries = [(BASE, "httpd/unix-directory")]
            entries += [(h, ctype) for h in self.cards]
            entries += [(f"{BASE}{n}", t) for n, t in self.extra_entries]
            body = "".join(self._propfind_entry(h, t) for h, t in entries)
        return MagicMock(
            status_code=207, text=f'<d:multistatus xmlns:d="DAV:">{body}</d:multistatus>'
        )

    @staticmethod
    def _propfind_entry(href: str, ctype: str | None) -> str:
        prop = f"<d:getcontenttype>{ctype}</d:getcontenttype>" if ctype else ""
        return (
            f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>"
            f"{prop}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
            "</d:response>"
        )

    def get(self, url: str, **kw: Any) -> Any:
        if self.get_error is not None:
            raise self.get_error
        href = url[len(HOST):]
        if href.rsplit("/", 1)[-1] in self.fail_get:
            return MagicMock(status_code=500, text="", headers={})
        if href not in self.cards:
            return MagicMock(status_code=404, text="", headers={})
        return MagicMock(
            status_code=200, text=self.cards[href], headers={"ETag": self.etags[href]}
        )

    def put(self, url: str, content: bytes = b"", headers: Any = None, **kw: Any) -> Any:
        href = url[len(HOST):]
        hdrs = dict(headers or {})
        self.puts.append((href, hdrs))
        if hdrs.get("If-None-Match") == "*" and href in self.cards:
            return MagicMock(status_code=412)
        if "If-Match" in hdrs and hdrs["If-Match"] != self.etags.get(href):
            return MagicMock(status_code=412)
        if self.put_error is not None and not self.put_applies_before_error:
            raise self.put_error
        if self.put_status is not None:
            return MagicMock(status_code=self.put_status)
        text = content.decode("utf-8")
        created = href not in self.cards
        if created:
            # Wie CardDavBackend::createCard (NC 35): ohne UID abgelehnt,
            # vorhandene UID -> 409.
            uid = CardDAVSyncClient.uid_of(text)
            if not uid:
                return MagicMock(status_code=415)
            if any(CardDAVSyncClient.uid_of(c) == uid for c in self.cards.values()):
                return MagicMock(status_code=409)
        self.cards[href] = self.on_store(text) if self.on_store else text
        self.etags[href] = f'"e{next(self._counter)}"'
        if self.put_error is not None:
            raise self.put_error
        return MagicMock(status_code=201 if created else 204)

    def delete(self, url: str, headers: Any = None, **kw: Any) -> Any:
        href = url[len(HOST):]
        hdrs = dict(headers or {})
        self.deletes.append((href, hdrs))
        if self.delete_error is not None:
            if self.delete_applies_before_error:
                self.cards.pop(href, None)
            raise self.delete_error
        if self.delete_status is not None:
            return MagicMock(status_code=self.delete_status)
        if href not in self.cards:
            return MagicMock(status_code=404)
        if "If-Match" in hdrs and hdrs["If-Match"] != self.etags[href]:
            return MagicMock(status_code=412)
        self.cards.pop(href)
        self.etags.pop(href)
        return MagicMock(status_code=204)

    def run(self, fn: Callable[[], T]) -> T:
        mod = "elder_berry.tools.carddav_sync.httpx"
        with patch(f"{mod}.request", self.request), patch(f"{mod}.get", self.get), patch(
            f"{mod}.put", self.put
        ), patch(f"{mod}.delete", self.delete):
            return fn()


def make_client() -> CardDAVSyncClient:
    ss = MagicMock()
    values = {
        "nextcloud_url": HOST,
        "nextcloud_user": "testuser",
        "nextcloud_app_password": "x",
    }
    ss.get_or_none.side_effect = values.get
    return CardDAVSyncClient(secret_store=ss)


def make_store(tmp_path: Path) -> ContactStore:
    return ContactStore(db_path=tmp_path / "contacts.db")


def archived(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "deleted_contacts"
    return sorted(folder.glob("*.vcf")) if folder.is_dir() else []
