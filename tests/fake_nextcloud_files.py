"""Nextcloud-Attrappe für Dateien (F22): wertet Adressen wie ein Server aus.

Die Anfragen laufen durch ``httpx.Request``. Abgeschnittene Namen ("#", "?"),
aufgelöste ".."-Segmente und Kopfzeilen, die kein ASCII sind, verhalten sich
damit wie im echten Betrieb und nicht wie bei einem reinen Mock.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

import httpx
import pytest

from elder_berry.tools.nextcloud_files import NextcloudFilesClient

PREFIX = "/remote.php/dav/files/saleria/"


class FakeNextcloud:
    """Dateien und Ordner im Speicher, Schlüssel ist der lesbare Pfad."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = set()
        self.requests: list[httpx.Request] = []

    @property
    def methods(self) -> list[str]:
        return [request.method for request in self.requests]

    @staticmethod
    def _path(raw: str) -> str:
        path = unquote(raw)
        assert path.startswith(PREFIX), f"außerhalb des Dateibereichs: {path}"
        return path[len(PREFIX) :].rstrip("/")

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        kwargs.pop("auth", None)
        kwargs.pop("timeout", None)
        request = httpx.Request(method, url, **kwargs)
        self.requests.append(request)
        path = self._path(request.url.raw_path.decode("ascii").split("?")[0])
        status, body = self._handle(request, path)
        return httpx.Response(status, content=body, request=request)

    def _handle(self, request: httpx.Request, path: str) -> tuple[int, bytes]:
        method = request.method
        if method == "MKCOL":
            if path in self.dirs:
                return 405, b""
            self.dirs.add(path)
            return 201, b""
        if method == "PUT":
            exists = path in self.files
            if exists and request.headers.get("If-None-Match") == "*":
                return 412, b""
            self.files[path] = request.read()
            return (204 if exists else 201), b""
        if method == "PROPFIND":
            return 207, self._listing(path)
        if path not in self.files:
            return 404, b""
        if method == "GET":
            return 200, self.files[path]
        if method == "DELETE":
            del self.files[path]
            return 204, b""
        assert method == "MOVE"
        dest = self._path(urlsplit(request.headers["Destination"]).path)
        if dest in self.files:
            return 412, b""
        self.files[dest] = self.files.pop(path)
        return 201, b""

    def _listing(self, folder: str) -> bytes:
        base = f"{folder}/" if folder else ""
        entries = [(folder, True)] + [
            (path, False)
            for path in self.files
            if path.startswith(base) and "/" not in path[len(base) :]
        ]
        rows = "".join(
            f"<d:response><d:href>{escape(quote(PREFIX + path))}</d:href>"
            f"<d:propstat><d:prop>"
            f"<d:displayname>{escape(path.rsplit('/', 1)[-1])}</d:displayname>"
            f"<d:resourcetype>{'<d:collection/>' if is_dir else ''}</d:resourcetype>"
            f"</d:prop></d:propstat></d:response>"
            for path, is_dir in entries
        )
        return f'<d:multistatus xmlns:d="DAV:">{rows}</d:multistatus>'.encode()


def install(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeNextcloud, Any]:
    """Hängt die Attrappe an httpx und liefert sie samt echtem Client."""
    fake = FakeNextcloud()
    module = "elder_berry.tools.nextcloud_files.httpx"
    monkeypatch.setattr(f"{module}.request", fake.request)
    monkeypatch.setattr(f"{module}.put", lambda u, **k: fake.request("PUT", u, **k))
    monkeypatch.setattr(f"{module}.get", lambda u, **k: fake.request("GET", u, **k))
    store = MagicMock()
    store.get_or_none.side_effect = {
        "nextcloud_url": "https://cloud.example.com",
        "nextcloud_user": "saleria",
        "nextcloud_app_password": "app-pw",
    }.get
    return fake, NextcloudFilesClient(secret_store=store)
