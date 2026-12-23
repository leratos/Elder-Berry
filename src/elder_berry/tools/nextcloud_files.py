"""NextcloudFilesClient – WebDAV-Client for Nextcloud file operations.

Supports upload, download, directory listing, search and share-link creation.
Uses httpx for HTTP and defusedxml (gehaertet gegen XXE/Entity-Expansion/DTD)
fuer das Parsen der WebDAV-XML-Antworten.

Credentials are read from SecretStore:
    nextcloud_url, nextcloud_user, nextcloud_app_password
"""

from __future__ import annotations

import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote

import httpx

# Phase 103 (S2): externe WebDAV-Antworten werden ueber den gehaerteten
# safe_fromstring (defusedxml, forbid_dtd=True) gelesen. stdlib-ET bleibt fuer
# die getypte Element-/ParseError-API importiert.
from defusedxml.common import DefusedXmlException

from elder_berry.core.http_defaults import with_user_agent
from elder_berry.tools.safe_xml import safe_fromstring

if TYPE_CHECKING:
    from elder_berry.core.secret_store import SecretStore

logger = logging.getLogger(__name__)


def _propfind_headers(depth: str) -> dict[str, str]:
    """WebDAV-PROPFIND-Header inklusive Elder-Berry-User-Agent (#1347).

    Vier PROPFIND-Stellen in dieser Datei bauen dasselbe Dict und
    unterscheiden sich nur im Depth. Hier gebuendelt, damit eine fuenfte
    den User-Agent nicht vergessen kann -- ohne ihn blockt
    ModSecurity-Regel 338800 den Request mit HTTP 403.
    """
    return with_user_agent({"Content-Type": "application/xml", "Depth": depth})


MAX_UPLOAD_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB

# WebDAV namespace
_DAV_NS = "DAV:"
_DAV = f"{{{_DAV_NS}}}"

_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<d:propfind xmlns:d="DAV:">'
    "<d:prop>"
    "<d:getlastmodified/>"
    "<d:getcontentlength/>"
    "<d:resourcetype/>"
    "<d:displayname/>"
    "</d:prop>"
    "</d:propfind>"
)


# ── Exceptions ──────────────────────────────────────────────────────────


class NextcloudError(Exception):
    """General Nextcloud operation error."""


class NextcloudConnectionError(NextcloudError):
    """Server unreachable or network error."""


class NextcloudAuthError(NextcloudError):
    """Authentication failed (401/403)."""


class NextcloudFileExistsError(NextcloudError):
    """Zieldatei existiert bereits (412), es wurde nichts überschrieben."""

    def __init__(self) -> None:
        super().__init__("Zieldatei existiert bereits")


# ── Pfade ───────────────────────────────────────────────────────────────

# In Windows-Dateinamen verboten, auf Nextcloud erlaubt. ":" würde auf NTFS
# sogar still in einen Alternate Data Stream schreiben.
_LOCAL_FORBIDDEN_CHARS = re.compile(r'[<>:"|?*]')


def _encode_path(remote_path: str) -> str:
    """Prüft einen lesbaren Remote-Pfad und kodiert ihn segmentweise.

    Erwartet immer den lesbaren Pfad, nie einen schon kodierten: "%" wird
    selbst kodiert. Leere Segmente ("a//b") entfallen.

    Raises:
        NextcloudError: Pfad enthält ".", "..", Backslash, Steuerzeichen
            oder nicht als UTF-8 darstellbare Zeichen.
    """
    encoded: list[str] = []
    for segment in remote_path.split("/"):
        if not segment:
            continue
        if (
            segment in (".", "..")
            or "\\" in segment
            or any(unicodedata.category(char) == "Cc" for char in segment)
        ):
            raise NextcloudError("Ungültiger Pfad")
        try:
            encoded.append(quote(segment, safe=""))
        except UnicodeEncodeError as exc:
            raise NextcloudError("Ungültiger Pfad") from exc
    return "/".join(encoded)


# ── DTOs ────────────────────────────────────────────────────────────────


@dataclass
class NextcloudFile:
    """Represents a file or directory on Nextcloud."""

    name: str
    path: str
    is_dir: bool
    size: int
    modified: str


# ── Client ──────────────────────────────────────────────────────────────


class NextcloudFilesClient:
    """WebDAV client for Nextcloud file operations."""

    def __init__(self, secret_store: SecretStore) -> None:
        self._url = secret_store.get_or_none("nextcloud_url")
        self._user = secret_store.get_or_none("nextcloud_user")
        self._password = secret_store.get_or_none("nextcloud_app_password")

    @property
    def _has_credentials(self) -> bool:
        return bool(self._url and self._user and self._password)

    @property
    def has_credentials(self) -> bool:
        """Oeffentliche, lesende Sicht auf ``_has_credentials``.

        Der Startup-Aufbau unterscheidet damit "Zugangsdaten unvollstaendig"
        von "Startpruefung fehlgeschlagen" (#1422), ohne die
        Schluesselliste zu duplizieren.
        """
        return self._has_credentials

    @property
    def _webdav_base(self) -> str:
        """WebDAV base URL for the user's file root."""
        url = (self._url or "").rstrip("/")
        return f"{url}/remote.php/dav/files/{self._user}/"

    @property
    def _auth(self) -> tuple[str, str]:
        return (self._user or "", self._password or "")

    def is_available(self) -> bool:
        """Check if credentials are present and the server is reachable."""
        if not self._has_credentials:
            return False
        try:
            resp = httpx.request(
                "PROPFIND",
                self._webdav_base,
                auth=self._auth,
                headers=_propfind_headers("0"),
                content=_PROPFIND_BODY,
                timeout=10.0,
            )
            return resp.status_code in (200, 207)
        except (httpx.ConnectError, httpx.TimeoutException):
            return False
        except Exception as exc:
            logger.warning("Nextcloud availability check failed: %s", exc)
            return False

    def _webdav_url(self, remote_path: str) -> str:
        """Baut die WebDAV-Adresse; einziger Weg vom Pfad zur URL (F22).

        Raises:
            NextcloudError: Ungültiger Pfad (siehe ``_encode_path``).
        """
        return f"{self._webdav_base}{_encode_path(remote_path)}"

    def _ensure_directories(self, remote_path: str) -> None:
        """Create intermediate directories via MKCOL if needed."""
        # Erst den ganzen Pfad prüfen, damit kein halber Ordnerbaum entsteht.
        _encode_path(remote_path)
        parts = [part for part in remote_path.split("/") if part]
        # Only create parent directories, not the file itself
        if len(parts) <= 1:
            return
        for i in range(1, len(parts)):
            dir_path = "/".join(parts[:i])
            url = self._webdav_url(dir_path) + "/"
            try:
                resp = httpx.request(
                    "MKCOL",
                    url,
                    auth=self._auth,
                    headers=with_user_agent(),
                    timeout=10.0,
                )
                # 201=created, 405=already exists – both fine
                if resp.status_code not in (201, 405):
                    logger.debug("MKCOL %s → %d", dir_path, resp.status_code)
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                raise NextcloudConnectionError(
                    f"Server nicht erreichbar: {exc}"
                ) from exc

    def _check_auth_error(self, resp: httpx.Response) -> None:
        """Raise NextcloudAuthError for 401/403 responses."""
        if resp.status_code in (401, 403):
            raise NextcloudAuthError(
                f"Authentifizierung fehlgeschlagen (HTTP {resp.status_code})"
            )

    def mkdir(self, remote_path: str) -> bool:
        """Erstellt ein Verzeichnis via WebDAV MKCOL.

        Args:
            remote_path: Pfad relativ zum User-Root (z.B. "Manuale/Elektronik").

        Returns:
            True wenn neu erstellt (201), False wenn bereits vorhanden (405).

        Raises:
            NextcloudConnectionError: Server nicht erreichbar.
            NextcloudAuthError: Authentifizierung fehlgeschlagen.
            NextcloudError: Anderer Fehler (z.B. 409 Conflict wenn Parent fehlt).
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        url = self._webdav_url(remote_path.strip("/")) + "/"
        try:
            resp = httpx.request(
                "MKCOL",
                url,
                auth=self._auth,
                headers=with_user_agent(),
                timeout=10.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code == 201:
            logger.info("Verzeichnis erstellt: %s", remote_path)
            return True
        if resp.status_code == 405:
            logger.debug("Verzeichnis bereits vorhanden: %s", remote_path)
            return False
        raise NextcloudError(
            f"MKCOL fehlgeschlagen für '{remote_path}': HTTP {resp.status_code}"
        )

    def delete(self, remote_path: str) -> None:
        """Löscht eine Datei oder ein Verzeichnis (inkl. Inhalt) via WebDAV DELETE.

        Args:
            remote_path: Pfad relativ zum User-Root.

        Raises:
            NextcloudConnectionError: Server nicht erreichbar.
            NextcloudAuthError: Authentifizierung fehlgeschlagen.
            NextcloudError: Anderer Fehler.
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        url = self._webdav_url(remote_path.strip("/"))
        try:
            resp = httpx.request(
                "DELETE",
                url,
                auth=self._auth,
                headers=with_user_agent(),
                timeout=15.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code == 404:
            # Bereits weg — kein Fehler, idempotent
            logger.debug("DELETE: Nicht gefunden (bereits gelöscht?): %s", remote_path)
            return
        if resp.status_code not in (200, 204):
            raise NextcloudError(
                f"DELETE fehlgeschlagen für '{remote_path}': HTTP {resp.status_code}"
            )
        logger.info("Gelöscht: %s", remote_path)

    def move(self, source_path: str, dest_path: str) -> str:
        """Verschiebt/benennt eine Datei auf Nextcloud via WebDAV MOVE.

        Args:
            source_path: Quell-Pfad relativ zum User-Root.
            dest_path: Ziel-Pfad relativ zum User-Root.

        Returns:
            Ziel-Pfad nach dem Verschieben.

        Raises:
            NextcloudConnectionError: Server nicht erreichbar.
            NextcloudAuthError: Authentifizierung fehlgeschlagen.
            NextcloudFileExistsError: Ziel existiert bereits (412).
            NextcloudError: Verschieben fehlgeschlagen (404 etc.).
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        source_url = self._webdav_url(source_path)
        dest_url = self._webdav_url(dest_path)

        # Ziel-Ordner sicherstellen
        self._ensure_directories(dest_path)

        try:
            resp = httpx.request(
                "MOVE",
                source_url,
                auth=self._auth,
                headers=with_user_agent({"Destination": dest_url, "Overwrite": "F"}),
                timeout=15.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code == 404:
            raise NextcloudError("Quelldatei nicht gefunden")
        if resp.status_code == 412:
            raise NextcloudFileExistsError
        if resp.status_code not in (201, 204):
            raise NextcloudError(f"MOVE fehlgeschlagen: HTTP {resp.status_code}")

        logger.info("Verschoben: %s → %s", source_path, dest_path)
        return dest_path

    def upload(
        self,
        local_path: Path,
        remote_path: str = "/",
        *,
        overwrite: bool = True,
    ) -> str:
        """Upload a local file to Nextcloud via WebDAV PUT.

        Args:
            local_path: Path to the local file.
            remote_path: Remote path relative to user root.
                If it ends with '/' or is '/', the filename is appended.
            overwrite: False lehnt ab, wenn die Zieldatei schon existiert
                (``If-None-Match: *``, die Prüfung macht der Server).

        Returns:
            The remote path where the file was stored.

        Raises:
            FileNotFoundError: Local file does not exist.
            NextcloudFileExistsError: Ziel existiert und overwrite=False.
            NextcloudError: Upload failed.
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        local_path = Path(local_path)
        if not local_path.exists():
            raise FileNotFoundError(f"Datei nicht gefunden: {local_path}")
        if not local_path.is_file():
            raise NextcloudError(f"Kein reguläres File: {local_path}")

        size = local_path.stat().st_size
        if size > MAX_UPLOAD_SIZE_BYTES:
            raise NextcloudError(
                f"Datei zu groß ({size / 1024 / 1024:.1f} MB, "
                f"max {MAX_UPLOAD_SIZE_BYTES / 1024 / 1024:.0f} MB)"
            )

        # If remote_path is a directory, append filename
        if remote_path.endswith("/") or remote_path == "/":
            remote_path = remote_path.rstrip("/") + "/" + local_path.name
        remote_path = remote_path.lstrip("/")

        self._ensure_directories(remote_path)

        url = self._webdav_url(remote_path)
        headers = with_user_agent(None if overwrite else {"If-None-Match": "*"})
        try:
            with open(local_path, "rb") as fh:
                resp = httpx.put(
                    url,
                    auth=self._auth,
                    headers=headers,
                    content=fh.read(),
                    timeout=30.0,
                )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code == 412 and not overwrite:
            raise NextcloudFileExistsError
        if resp.status_code not in (200, 201, 204):
            raise NextcloudError(f"Upload fehlgeschlagen: HTTP {resp.status_code}")

        logger.info("Upload OK: %s → %s", local_path.name, remote_path)
        return remote_path

    def download(self, remote_path: str, local_dir: Path | None = None) -> Path:
        """Download a file from Nextcloud via WebDAV GET.

        Args:
            remote_path: Remote path relative to user root.
            local_dir: Local directory to save to (default ~/Downloads).

        Returns:
            Path to the downloaded local file. In Windows-Dateinamen
            verbotene Zeichen sind im lokalen Namen durch "_" ersetzt; ist
            dieser Name belegt, bekommt er eine Nummer.

        Raises:
            NextcloudError: Download failed or file not found.
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        url = self._webdav_url(remote_path)

        if local_dir is None:
            local_dir = Path.home() / "Downloads"
        local_dir.mkdir(parents=True, exist_ok=True)

        try:
            resp = httpx.get(
                url,
                auth=self._auth,
                headers=with_user_agent(),
                timeout=30.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code == 404:
            raise NextcloudError(f"Datei nicht gefunden: {remote_path}")
        if resp.status_code not in (200,):
            raise NextcloudError(f"Download fehlgeschlagen: HTTP {resp.status_code}")

        remote_name = remote_path.rstrip("/").split("/")[-1]
        filename = _LOCAL_FORBIDDEN_CHARS.sub("_", remote_name)
        local_path = local_dir / filename
        if filename != remote_name:
            # "a:1.pdf" und "a|1.pdf" ergeben lokal denselben Namen.
            number = 2
            while local_path.exists():
                local_path = local_dir / (
                    f"{Path(filename).stem} ({number}){Path(filename).suffix}"
                )
                number += 1
        local_path.write_bytes(resp.content)

        logger.info("Download OK: %s → %s", remote_path, local_path)
        return local_path

    def _parse_propfind(self, xml_text: str) -> list[NextcloudFile]:
        """Parse a PROPFIND XML response into NextcloudFile objects.

        Phase 103 (S2): gehaertet via safe_fromstring. Boesartiges XML
        (Entity-Expansion / externe Entity / DTD) wird abgewehrt und als
        ``NextcloudError`` gemeldet -- fail-closed, statt zu expandieren oder
        eine rohe defusedxml-Exception nach oben zu reichen.
        """
        try:
            root = safe_fromstring(xml_text)
        except (ET.ParseError, DefusedXmlException) as exc:
            raise NextcloudError(f"XML-Parsing fehlgeschlagen: {exc}") from exc
        results: list[NextcloudFile] = []

        for response in root.findall(f"{_DAV}response"):
            href_el = response.find(f"{_DAV}href")
            if href_el is None or href_el.text is None:
                continue

            propstat = response.find(f"{_DAV}propstat")
            if propstat is None:
                continue
            prop = propstat.find(f"{_DAV}prop")
            if prop is None:
                continue

            # Resource type
            restype = prop.find(f"{_DAV}resourcetype")
            is_dir = (
                restype is not None and restype.find(f"{_DAV}collection") is not None
            )

            # Display name (href ist URL-encoded, displayname nicht)
            displayname_el = prop.find(f"{_DAV}displayname")
            name = (
                displayname_el.text
                if displayname_el is not None and displayname_el.text
                else unquote(href_el.text.rstrip("/").split("/")[-1])
            )

            # Size
            size_el = prop.find(f"{_DAV}getcontentlength")
            size = int(size_el.text) if size_el is not None and size_el.text else 0

            # Modified
            mod_el = prop.find(f"{_DAV}getlastmodified")
            modified = mod_el.text if mod_el is not None and mod_el.text else ""

            # Path: extract relative path from href (URL-decode!)
            href = unquote(href_el.text)
            # href looks like /remote.php/dav/files/user/some/path
            dav_prefix = f"/remote.php/dav/files/{self._user}/"
            if dav_prefix in href:
                rel_path = href.split(dav_prefix, 1)[1]
            else:
                rel_path = href.rstrip("/").split("/")[-1]

            results.append(
                NextcloudFile(
                    name=name,
                    path=rel_path.rstrip("/"),
                    is_dir=is_dir,
                    size=size,
                    modified=modified,
                )
            )

        return results

    def list_dir(self, remote_path: str = "/") -> list[NextcloudFile]:
        """List directory contents via PROPFIND Depth:1.

        Args:
            remote_path: Remote path relative to user root.

        Returns:
            List of NextcloudFile objects (excluding the queried dir itself).
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        url = self._webdav_url(remote_path)
        if not url.endswith("/"):
            url += "/"

        try:
            resp = httpx.request(
                "PROPFIND",
                url,
                auth=self._auth,
                headers=_propfind_headers("1"),
                content=_PROPFIND_BODY,
                timeout=10.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code not in (200, 207):
            raise NextcloudError(f"Listing fehlgeschlagen: HTTP {resp.status_code}")

        entries = self._parse_propfind(resp.text)
        # First entry is the queried directory itself — skip it
        if entries:
            entries = entries[1:]
        return entries

    def search(self, query: str) -> list[NextcloudFile]:
        """Search for files by name (case-insensitive contains).

        Uses PROPFIND Depth:infinity on root and filters client-side.

        Args:
            query: Search term (matched against filename).

        Returns:
            List of matching NextcloudFile objects.
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        url = self._webdav_base
        try:
            resp = httpx.request(
                "PROPFIND",
                url,
                auth=self._auth,
                headers=_propfind_headers("infinity"),
                content=_PROPFIND_BODY,
                timeout=30.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(f"Server nicht erreichbar: {exc}") from exc

        self._check_auth_error(resp)
        if resp.status_code not in (200, 207):
            raise NextcloudError(f"Suche fehlgeschlagen: HTTP {resp.status_code}")

        all_entries = self._parse_propfind(resp.text)
        # Skip the root entry and filter by query
        if all_entries:
            all_entries = all_entries[1:]

        # Normalize separators so "pv angebot" matches "PV-Angebot.pdf"
        _SEP = re.compile(r"[\s\-_\.]+")
        tokens = _SEP.split(query.lower().strip())
        tokens = [t for t in tokens if t]
        return [
            e
            for e in all_entries
            if all(t in _SEP.sub(" ", e.name.lower()) for t in tokens)
        ]

    def share_link(self, remote_path: str) -> str:
        """Erstellt einen internen NC-Link (erfordert Login, kein öffentlicher Zugang).

        Verwendet die Nextcloud File-ID aus WebDAV PROPFIND um einen
        direkten Link zur NC-WebUI zu generieren (/f/<id>).

        Args:
            remote_path: Remote path relative to user root.

        Returns:
            Interner NC-Link (z.B. https://cloud.example.com/f/12345).

        Raises:
            NextcloudError: Datei nicht gefunden oder nicht erreichbar.
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        file_id = self._get_file_id(remote_path)
        base_url = (self._url or "").rstrip("/")
        link = f"{base_url}/f/{file_id}"
        logger.info("NC-Link erstellt: %s → %s", remote_path, link)
        return link

    def _get_file_id(self, remote_path: str) -> str:
        """Holt die Nextcloud File-ID via WebDAV PROPFIND.

        NC liefert die fileid im OC-Namespace als Property.
        """
        url = self._webdav_url(remote_path)
        propfind_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
            "<d:prop>"
            "<oc:fileid/>"
            "</d:prop>"
            "</d:propfind>"
        )

        try:
            resp = httpx.request(
                "PROPFIND",
                url,
                auth=self._auth,
                headers=_propfind_headers("0"),
                content=propfind_body,
                timeout=10.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(
                f"Server nicht erreichbar: {exc}",
            ) from exc

        self._check_auth_error(resp)
        if resp.status_code == 404:
            raise NextcloudError(f"Datei nicht gefunden: {remote_path}")
        if resp.status_code not in (200, 207):
            raise NextcloudError(
                f"PROPFIND fehlgeschlagen: HTTP {resp.status_code}",
            )

        # Parse fileid aus XML
        try:
            root = safe_fromstring(resp.text)
            oc_ns = "http://owncloud.org/ns"
            fileid_el = root.find(f".//{{{oc_ns}}}fileid")
            if fileid_el is not None and fileid_el.text:
                return fileid_el.text
        except (ET.ParseError, DefusedXmlException) as exc:
            # DefusedXmlException = gehaertete Abwehr boesartiger Server-XML
            # (EntitiesForbidden/DTDForbidden) -> saubere NextcloudError.
            raise NextcloudError(f"XML-Parsing fehlgeschlagen: {exc}") from exc

        raise NextcloudError(
            f"File-ID nicht gefunden für: {remote_path}",
        )

    def search_content(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Volltextsuche in Dateiinhalten via Nextcloud Unified Search API.

        Nutzt das Full text search - Files Plugin (serverseitig).
        Durchsucht PDF-Text, Office-Dokumente, Textdateien etc.

        Args:
            query: Suchbegriff (wird im Dateiinhalt gesucht).
            limit: Maximale Anzahl Ergebnisse.

        Returns:
            Liste von Dicts mit: name, path, excerpt (Textauszug mit Match).

        Raises:
            NextcloudError: Suche fehlgeschlagen.
        """
        if not self._has_credentials:
            raise NextcloudError("Nextcloud-Credentials nicht konfiguriert")

        base_url = (self._url or "").rstrip("/")
        # Unified Search API (NC 20+)
        url = f"{base_url}/ocs/v2.php/search/providers/fulltextsearch/search"

        try:
            resp = httpx.get(
                url,
                auth=self._auth,
                headers=with_user_agent({"OCS-APIRequest": "true"}),
                params={"term": query, "limit": limit},
                timeout=30.0,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise NextcloudConnectionError(
                f"Server nicht erreichbar: {exc}",
            ) from exc

        self._check_auth_error(resp)

        if resp.status_code not in (200,):
            raise NextcloudError(
                f"Inhaltssuche fehlgeschlagen: HTTP {resp.status_code}",
            )

        # OCS JSON response parsen
        results: list[dict[str, Any]] = []
        try:
            data = resp.json()
            entries = data.get("ocs", {}).get("data", {}).get("entries", [])
            for entry in entries[:limit]:
                title = entry.get("title", "")
                subline = entry.get("subline", "")
                # resourceUrl enthält den NC-Dateipfad
                resource_url = entry.get("resourceUrl", "")
                results.append(
                    {
                        "name": title,
                        "path": subline or resource_url,
                        "excerpt": entry.get("excerpt", subline),
                    }
                )
        except (ValueError, KeyError, AttributeError) as exc:
            logger.warning("Inhaltssuche: Antwort-Parsing fehlgeschlagen: %s", exc)

        return results
