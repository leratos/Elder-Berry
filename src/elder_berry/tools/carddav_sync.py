"""CardDAVSyncClient – CardDAV-Sync für Nextcloud Contacts.

Synchronisiert Kontakte zwischen dem lokalen ContactStore (SQLite) und
Nextcloud CardDAV. Nextcloud ist die Datenquelle für alle vCard-Felder samt
Notiz (F19, elder-berry#1936), Elder-Berry ist die Quelle für Rolle und Anrede.
Beide liegen in Nextcloud unsichtbar als X-ELDERBERRY-ROLE/-FORMALITY
(:class:`EbVCardFields`); in NOTE schreibt der Sync keinen Rollen-Marker mehr.

Sync-Richtungen:
    kontakte sync       → Pull (NC→lokal) + Push (lokal→NC, nur Rolle/Anrede/Adresse)
    kontakte sync pull  → Nur NC→lokal

    Eine eigene Push-Richtung gibt es nicht mehr (#1808 V2): "sync push"
    schrieb ALLE vCards neu und erweckte in NC gelöschte Kontakte als Kopie
    wieder (#1806). Für Kontakte mit vcard_uid wird nie neu angelegt.
    kontakte sync reset → Alle lokal löschen + frischer Pull (nur nach
                          Rückfrage, F17 E5)

Lösch-Abgleich (F17 E4, elder-berry#1906): In Nextcloud gelöschte Kontakte
werden bei Sync und Pull auch lokal entfernt -- gebremst und mit
Sicherungskopie (:class:`ContactDeletionReconciler`).

Credentials aus SecretStore (identisch mit Files + CalDAV):
    nextcloud_url, nextcloud_user, nextcloud_app_password
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, cast

import httpx

# Phase 103 (S2): externe CardDAV-Antworten werden ueber den gehaerteten
# safe_fromstring (defusedxml, forbid_dtd=True) gelesen -- XXE / Entity-
# Expansion / DTD geblockt. stdlib-ET bleibt fuer die getypte Element-/
# ParseError-API importiert.
from defusedxml.common import DefusedXmlException

from elder_berry.core.http_defaults import with_user_agent
from elder_berry.tools.archived_contact import RESTORED_UID_PREFIX, stable_id
from elder_berry.tools.contact_deletion_reconciler import (
    ContactDeletionReconciler,
    RemoteSnapshot,
)
from elder_berry.tools.deleted_contact_archive import (
    DeletedContactArchive,
    DeletedContactArchiveError,
)
from elder_berry.tools.eb_vcard_fields import (
    DEFAULT_FORMALITY,
    FORMALITY_PROPERTY,
    ROLE_PROPERTY,
    EbVCardFields,
)
from elder_berry.tools.fetched_vcard import FILENAME_UID_PREFIX, FetchedVCard
from elder_berry.tools.safe_xml import safe_fromstring

if TYPE_CHECKING:
    import vobject

    from elder_berry.core.secret_store import SecretStore
    from elder_berry.tools.contact_store import Contact, ContactStore

logger = logging.getLogger(__name__)

# DAV XML namespace
_DAV_NS = "DAV:"
_DAV = f"{{{_DAV_NS}}}"

#: CardDAV addressbook-query: genau eine UID, exakt (i;octet), serverseitig.
#: Ein Request statt eines GET je Karte (Codex PR #456, Command-Timeout).
_UID_QUERY_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<C:addressbook-query xmlns:D="DAV:" '
    'xmlns:C="urn:ietf:params:xml:ns:carddav">'
    "<D:prop><D:getetag/></D:prop>"
    '<C:filter><C:prop-filter name="UID">'
    '<C:text-match collation="i;octet" match-type="equals">{uid}</C:text-match>'
    "</C:prop-filter></C:filter>"
    "</C:addressbook-query>"
)

_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<d:propfind xmlns:d="DAV:">'
    "<d:prop>"
    "<d:getetag/>"
    "<d:getcontenttype/>"
    "</d:prop>"
    "</d:propfind>"
)

#: Elder-Berry-eigene Felder: lokal führend, werden aktiv nach NC gepusht.
#: ``notes`` gehört seit F19 (#1936, W-1) Nextcloud.
_EB_FIELDS = {"role", "formality"}

#: Präfix der Ersatz-UID für vCards ohne UID (Dateiname). Eigener Namensraum,
#: damit sie nie mit einer echten UID gleichen Wortlauts verschmilzt.
_FILENAME_UID_PREFIX = FILENAME_UID_PREFIX

#: Ergebnis-Texte je Kontakt im Push-Log (N6) bzw. für die Zählung.
_OUTCOME_WRITTEN = "geschrieben"
_OUTCOME_UNCHANGED = "unverändert"
_OUTCOME_SKIPPED = "übersprungen"

#: N4 (#1799): höchstens EIN Sync gleichzeitig, prozessweit (Command,
#: Briefing-Auto-Sync, LLM). Modulweit, weil Briefing und Command eigene
#: Client-Instanzen haben können.
_SYNC_LOCK = threading.Lock()


# ── Exceptions ─────────────────────────────────────────────────────────


class CardDAVSyncError(Exception):
    """Harter CardDAV-Sync-Fehler, der einen mutierenden Pfad abbrechen muss.

    Phase 103 (S2/P1): wird geworfen, wenn die Server-Antwort nicht sicher
    verarbeitet werden kann (Netz-/HTTP-Fehler oder nicht parsbares/abgewehrtes
    XML). Eine solche Antwort darf NICHT als "leeres Adressbuch" interpretiert
    werden -- sonst loescht/dupliziert ein Sync/Reset Kontakte.
    """


class CardDAVSyncBusy(CardDAVSyncError):
    """Ein anderer Kontakt-Sync läuft bereits (N4, #1799).

    Kein Fehler im Sinne eines Alarms: Aufrufer melden "läuft bereits"
    (needs_input/Info) statt eines ERROR-Logs.
    """


@contextmanager
def exclusive_sync(what: str) -> Iterator[None]:
    """Prozessweite Sync-Sperre (N4): nicht warten, sondern sofort ablehnen.

    Wird auch bei Exceptions freigegeben.

    Raises:
        CardDAVSyncBusy: wenn bereits ein Sync läuft.
    """
    if not _SYNC_LOCK.acquire(blocking=False):
        logger.info("Kontakt-Sync (%s) abgelehnt: ein Sync läuft bereits", what)
        raise CardDAVSyncBusy("Kontakt-Sync läuft bereits")
    try:
        yield
    finally:
        _SYNC_LOCK.release()


class CardDAVWriteUncertain(CardDAVSyncError):
    """PUT evtl. angekommen, Antwort aber verloren (Timeout/Abbruch).

    Aufrufer dürfen weder "gespeichert" noch "nichts geändert" behaupten,
    sondern gleichen den aktuellen Stand ab.
    """


# ── DTOs ───────────────────────────────────────────────────────────────


@dataclass
class SyncResult:
    """Ergebnis einer Sync-Operation."""

    pushed: int = 0
    """Bestehende Karten in Nextcloud ergänzt (ohne Neuanlagen)."""
    created: int = 0
    """Rein lokale Kontakte neu in Nextcloud angelegt."""
    pulled: int = 0
    """Neu aus Nextcloud."""
    updated: int = 0
    """Lokal inhaltlich geändert (Stand aus Nextcloud)."""
    deleted: int = 0
    conflicts: int = 0
    skipped: int = 0
    """Ausgelassene Kontakte (Push: Lookup-Fehler / in NC nicht mehr
    vorhanden; Pull: gleichnamige zweite vCard nicht übernommen)."""
    unchanged: int = 0
    """Verknüpfte Kontakte, für die keiner der anderen Zähler gilt (F19 E5).
    Im Ergebnis von :meth:`CardDAVSyncClient.push_contacts`: kein PUT nötig."""
    errors: list[str] = field(default_factory=list)
    deleted_names: list[str] = field(default_factory=list)
    """F17 E4: Namen der beim Abgleich lokal entfernten Kontakte."""
    pending_deletions: list[tuple[str, str]] = field(default_factory=list)
    """F17 E4: Bremse gegriffen -- (vcard_uid, Name) der fehlenden Kontakte,
    lokal NICHT entfernt, Rückfrage nötig."""
    empty_listing: bool = False
    """F17 E4: Nextcloud lieferte ein leeres Adressbuch, nichts entfernt."""

    touched_ids: set[int] = field(default_factory=set, repr=False)
    """Lokale ids, die schon in einem anderen Zähler stecken (nicht
    zusätzlich "unverändert")."""

    def __str__(self) -> str:
        """Meldungstext (F19 E5): nur, was größer als null ist."""
        counted = (
            (self.pulled, "neu aus Nextcloud"),
            (self.updated, "aus Nextcloud aktualisiert"),
            (self.pushed, "in Nextcloud ergänzt"),
            (self.created, "neu in Nextcloud angelegt"),
            (self.deleted, "gelöscht"),
            (self.conflicts, "Konflikte"),
            (self.skipped, "übersprungen"),
            (len(self.errors), "Fehler"),
        )
        parts = [f"{n} {what}" for n, what in counted if n]
        if not parts and not self.pending_deletions and not self.empty_listing:
            noun = "Kontakt" if self.unchanged == 1 else "Kontakte"
            return f"alles aktuell ({self.unchanged} {noun})"
        if self.unchanged:
            parts.append(f"{self.unchanged} unverändert")
        return ", ".join(parts) if parts else "keine Änderungen"


@dataclass
class _PullOutcome:
    """Was der Pull für den anschließenden Push wissen muss."""

    dup_uids: set[str] = field(default_factory=set)
    fill_notes: dict[int, str] = field(default_factory=dict)
    """Kontakt-id → vcard_uid: Erstverknüpfung mit leerer NOTE. Die lokale
    Notiz ist noch zu übertragen, erst dann wird verknüpft (F19 E2)."""
    failed_ids: set[int] = field(default_factory=set)
    """Kontakte, deren Übernahme scheiterte: in diesem Lauf weder einer
    weiteren Karte zuordnen noch pushen (sonst Duplikat, Codex PR #462)."""


# ── Client ─────────────────────────────────────────────────────────────


class CardDAVSyncClient:
    """CardDAV-Sync-Client für Nextcloud Contacts."""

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
    def _carddav_base(self) -> str:
        """CardDAV base URL for the default addressbook."""
        url = (self._url or "").rstrip("/")
        return f"{url}/remote.php/dav/addressbooks/users/{self._user}/contacts/"

    @property
    def _auth(self) -> tuple[str, str]:
        return (self._user or "", self._password or "")

    def is_available(self) -> bool:
        """Prüft ob Credentials vorhanden und Server erreichbar."""
        if not self._has_credentials:
            return False
        try:
            resp = httpx.request(
                "PROPFIND",
                self._carddav_base,
                auth=self._auth,
                headers=with_user_agent(
                    {"Content-Type": "application/xml", "Depth": "0"}
                ),
                content=_PROPFIND_BODY,
                timeout=10.0,
            )
            return resp.status_code in (200, 207)
        except (httpx.ConnectError, httpx.TimeoutException):
            return False
        except Exception as exc:
            logger.warning("CardDAV availability check failed: %s", exc)
            return False

    # ── Push ───────────────────────────────────────────────────────────

    def push_contacts(
        self,
        contacts: list[Contact],
        uid_href_map: dict[str, str] | None = None,
        contact_store: ContactStore | None = None,
        listing_complete: bool = False,
        fill_note_ids: Collection[int] = (),
    ) -> SyncResult:
        """Lokale Kontakte → Nextcloud.

        Für Kontakte MIT vcard_uid: bestehende vCard laden, Rolle/Anrede/
        Adresse einfügen, zurückschreiben (kein Duplikat!).
        Für Kontakte OHNE vcard_uid: neue vCard mit elderberry-UID anlegen
        und vcard_uid lokal nachtragen.

        Args:
            contacts: Liste der zu pushenden Kontakte.
            uid_href_map: Optionale UID→href-Map vom Pull (vermeidet
                erneuten PROPFIND + Fallback-Scan).
            contact_store: Optionaler ContactStore zum Nachtragen der
                vcard_uid nach erfolgreichem Push neuer Kontakte.
            listing_complete: ``uid_href_map`` stammt aus einem vollständig
                gelesenen Listing. Dann heißt "UID nicht in der Map" sicher
                "in NC nicht vorhanden" -- kein teurer Such-Scan je Kontakt.
            fill_note_ids: ids, deren lokale Notiz einmalig in die leere NOTE
                geschrieben wird (Erstverknüpfung, F19 E2). Erst danach wird
                die vcard_uid lokal eingetragen: Sonst würde nach einem
                gescheiterten PUT der nächste Pull die Notiz leeren.
        """
        result = SyncResult()
        if not contacts:
            return result
        if not self._has_credentials:
            result.errors.append("Keine Nextcloud-Credentials konfiguriert")
            return result

        for contact in contacts:
            error_recorded = False
            try:
                if contact.vcard_uid:
                    outcome = self._update_existing_vcard(
                        contact,
                        uid_href_map=uid_href_map,
                        listing_complete=listing_complete,
                        fill_note=contact.id in fill_note_ids,
                    )
                    if (
                        contact.id in fill_note_ids
                        and outcome == _OUTCOME_WRITTEN
                        and contact_store is not None
                    ):
                        contact_store.update(contact.id, vcard_uid=contact.vcard_uid)
                else:
                    outcome = self._create_new_vcard(
                        contact,
                        contact_store=contact_store,
                    )
            except CardDAVSyncError as exc:
                # #1806 S-A: Lookup-/HTTP-Fehler sind fail-closed -> diesen
                # Kontakt auslassen, die anderen weiter pushen (N1).
                outcome = f"{_OUTCOME_SKIPPED} (Lookup-Fehler: {exc})"
            except Exception as exc:
                result.errors.append(f"PUT {contact.name}: {exc}")
                outcome = f"Fehler: {exc}"
                error_recorded = True
            logger.info("Push %s: %s", contact.name, outcome)
            if outcome != _OUTCOME_UNCHANGED:
                result.touched_ids.add(contact.id)
            if outcome == _OUTCOME_WRITTEN:
                if contact.vcard_uid:
                    result.pushed += 1
                else:
                    result.created += 1
            elif outcome == _OUTCOME_UNCHANGED:
                result.unchanged += 1
            elif outcome.startswith(_OUTCOME_SKIPPED):
                result.skipped += 1
            elif not error_recorded:
                # HTTP-Fehler bei GET/PUT ("Fehler: …") genau einmal zählen.
                result.errors.append(f"PUT {contact.name}: {outcome}")

        return result

    def _create_new_vcard(
        self,
        contact: Contact,
        contact_store: ContactStore | None = None,
    ) -> str:
        """Erstellt eine neue vCard auf Nextcloud (nur für Kontakte OHNE UID).

        #1806/#1807 V1: Neuanlage nur, wenn die neue UID lokal eingetragen
        werden kann (``contact_store``) -- sonst entstünde eine Kopie, die
        der nächste Pull per Name an den lokalen Kontakt hängt. ``If-None-Match:
        *`` verhindert, dass eine bestehende Datei gleichen Namens
        überschrieben wird (#1806 P0.9).

        Returns:
            Ergebnis-Text für das Push-Log (``_OUTCOME_*``).
        """
        if contact.vcard_uid:
            # Vertragsverletzung des Aufrufers: niemals für Kontakte mit UID.
            return f"{_OUTCOME_SKIPPED} (hat bereits eine UID, keine Neuanlage)"
        if contact_store is None:
            return f"{_OUTCOME_SKIPPED} (Neuanlage ohne ContactStore nicht erlaubt)"
        uid = f"elderberry-contact-{contact.id}"
        vcard_str = self._contact_to_vcard(contact, uid=uid)
        url = f"{self._carddav_base}{uid}.vcf"
        resp = httpx.put(
            url,
            auth=self._auth,
            headers=with_user_agent(
                {"Content-Type": "text/vcard; charset=utf-8", "If-None-Match": "*"}
            ),
            content=vcard_str.encode("utf-8"),
            timeout=15.0,
        )
        if resp.status_code in (201, 204):
            # vcard_uid lokal nachtragen → beim nächsten Sync kein Duplikat
            contact_store.update(contact.id, vcard_uid=uid)
            logger.info("Neuer NC-Kontakt: %s (UID: %s)", contact.name, uid)
            return _OUTCOME_WRITTEN
        if resp.status_code == 412:
            return f"{_OUTCOME_SKIPPED} ({uid}.vcf existiert schon in Nextcloud)"
        logger.warning("PUT new vCard %s: HTTP %d", contact.name, resp.status_code)
        return f"Fehler: PUT neu HTTP {resp.status_code}"

    def _update_existing_vcard(
        self,
        contact: Contact,
        uid_href_map: dict[str, str] | None = None,
        listing_complete: bool = False,
        fill_note: bool = False,
    ) -> str:
        """Lädt bestehende vCard, fügt EB-Felder ein, schreibt nur bei Änderung.

        #1806/#1807 V1: Fehlt die vCard in Nextcloud (valide Suche ohne
        Treffer), wird sie NIE neu angelegt -- sie wurde dort gelöscht.
        Lookup-Fehler wirft ``_find_vcard_href`` als CardDAVSyncError.
        N3: kein PUT, wenn sich die vCard inhaltlich nicht ändert.

        Returns:
            Ergebnis-Text für das Push-Log (``_OUTCOME_*``).
        """
        # Finde die richtige vcf-URL anhand der UID (Cache first)
        href = None
        if uid_href_map and contact.vcard_uid in uid_href_map:
            href = uid_href_map[contact.vcard_uid]
        elif uid_href_map is not None and listing_complete:
            href = None  # vollständiges Listing ohne Treffer: sicher nicht da
        else:
            href = self._find_vcard_href(contact.vcard_uid)
        if not href:
            logger.warning(
                "Push %s: vCard (UID %s) in Nextcloud nicht mehr vorhanden, "
                "übersprungen (keine Neuanlage)",
                contact.name,
                contact.vcard_uid,
            )
            return f"{_OUTCOME_SKIPPED} (in Nextcloud nicht mehr vorhanden)"

        url = self._href_to_url(href)

        # vCard laden
        resp = httpx.get(
            url,
            auth=self._auth,
            headers=with_user_agent(),
            timeout=15.0,
        )
        if resp.status_code != 200:
            logger.warning("GET vCard %s: HTTP %d", href, resp.status_code)
            return f"Fehler: GET HTTP {resp.status_code}"

        # Lokal gesetzte Felder in bestehende vCard einfügen
        etag = self._etag_of(resp)
        if fill_note and EbVCardFields.of_text(resp.text).note.strip():
            # Zwischen Pull und Push in Nextcloud gefüllt: Notiz gehört NC.
            # Unverknüpft lassen, der nächste Sync sichert und übernimmt.
            return f"{_OUTCOME_SKIPPED} (Notiz inzwischen in Nextcloud ergänzt)"
        updated_vcard = self._inject_local_fields(resp.text, contact, fill_note)
        if self.same_content(resp.text, updated_vcard):
            return _OUTCOME_UNCHANGED

        # Zurückschreiben -- F16 E6 (#1822): mit If-Match, damit eine
        # Änderung am Handy zwischen GET und PUT nicht verloren geht.
        if not etag:
            logger.warning(
                "Push %s: Nextcloud liefert kein ETag -- ohne Konfliktschutz "
                "schreibe ich nicht, übersprungen",
                contact.name,
            )
            return f"{_OUTCOME_SKIPPED} (kein ETag, kein Konfliktschutz)"
        headers = {"Content-Type": "text/vcard; charset=utf-8", "If-Match": etag}
        resp = httpx.put(
            url,
            auth=self._auth,
            headers=with_user_agent(headers),
            content=updated_vcard.encode("utf-8"),
            timeout=15.0,
        )
        if resp.status_code in (200, 201, 204):
            return _OUTCOME_WRITTEN
        if resp.status_code == 412:
            logger.warning(
                "Push %s: vCard inzwischen in Nextcloud geändert (412), "
                "übersprungen -- der nächste Sync zieht zuerst",
                contact.name,
            )
            return f"{_OUTCOME_SKIPPED} (inzwischen in Nextcloud geändert)"
        logger.warning("PUT updated vCard %s: HTTP %d", href, resp.status_code)
        return f"Fehler: PUT HTTP {resp.status_code}"

    @staticmethod
    def same_content(before: str, after: str) -> bool:
        """Semantischer vCard-Vergleich (N3): Eigenschaften, Parameter, Werte.

        Reihenfolge der Eigenschaften und Zeilenumbrüche spielen keine Rolle
        (vobject serialisiert neu). Nicht parsebar -> "geändert" (lieber ein
        PUT zu viel als eine verschluckte Änderung).
        """
        import vobject

        def signature(text: str) -> list[tuple[str, str, str]]:
            card = vobject.readOne(text)
            sig = []
            for child in card.getChildren():
                params = sorted(
                    (k.upper(), ",".join(sorted(str(v).upper() for v in vals)))
                    for k, vals in child.params.items()
                )
                value = child.value
                # ADR/N sind Objekte: alle Felder vergleichen, nicht nur repr.
                shown = (
                    repr(sorted(vars(value).items()))
                    if hasattr(value, "__dict__")
                    else repr(value)
                )
                sig.append((child.name.upper(), repr(params), shown))
            return sorted(sig)

        try:
            return signature(before) == signature(after)
        except Exception:
            return False

    def _inject_local_fields(
        self, vcard_str: str, contact: Contact, fill_note: bool = False
    ) -> str:
        """Fügt lokal gesetzte Felder in bestehende NC-vCard ein.

        Schreibt:
        - X-ELDERBERRY-ROLE und X-ELDERBERRY-FORMALITY (EbVCardFields)
        - NOTE nur in zwei Fällen: den eigenen alten Rollen-Marker entfernen
          (Migration) und mit ``fill_note`` eine LEERE Notiz einmalig füllen.
          Fremder Notiztext wird nie geändert (V4, #1807; F19 E2).
        - ADR (nur wenn lokal gesetzt UND abweichend von der ersten NC-ADR;
          dann nur diese ersetzen, siehe ``_apply_local_address``)
        """
        import vobject

        try:
            card = vobject.readOne(vcard_str)
        except Exception:
            return vcard_str

        EbVCardFields.write(card, contact.role, contact.formality)
        if fill_note and contact.notes and not EbVCardFields.of(card).note.strip():
            if hasattr(card, "note"):
                card.note.value = contact.notes
            else:
                card.add("note").value = contact.notes

        if contact.address:
            self._apply_local_address(card, contact.address)

        return cast(str, card.serialize())

    @classmethod
    def _apply_local_address(cls, card: Any, address: str) -> None:
        """Schreibt die lokale Adresse in die erste ADR der NC-vCard.

        #1781 STOPP-2: Früher wurden bei jedem Push ALLE ADR entfernt und
        eine einzige ADR ohne TYPE neu geschrieben (zweite Adresse, TYPE und
        Land gingen verloren, Region rutschte ins Land-Feld). Jetzt:

        - Keine ADR in NC: neue ADR anlegen.
        - Lokaler Freitext gleich dem aus der ersten ADR abgeleiteten
          (``adr_to_freetext``, wie beim Pull): ADR unangetastet lassen.
        - Sonst nur den Wert der ersten ADR ersetzen; ihre Parameter (TYPE
          usw.) und alle weiteren ADR bleiben erhalten.

        Die erste ADR ist die, aus der der Pull den Freitext bildet.
        """
        adr_lines = card.contents.get("adr", [])
        if not adr_lines:
            card.add("adr").value = cls._parse_address_to_vcard(address)
            return
        primary = adr_lines[0]
        if cls.adr_to_freetext(primary.value) == address.strip():
            return
        primary.value = cls._parse_address_to_vcard(address)

    # ── Pull ───────────────────────────────────────────────────────────

    def pull_contacts(
        self,
        user_id: str,
        uid_href_map: dict[str, str] | None = None,
        failed_hrefs: list[str] | None = None,
        eb_fields: dict[str, EbVCardFields] | None = None,
    ) -> list[dict[str, Any]]:
        """Nextcloud → lokale Contact-Daten (PROPFIND + GET + Parse).

        Eine vCard OHNE UID bekommt als Ersatz-UID ``href:<Dateiname ohne
        .vcf>``. So bleibt die Zuordnung stabil und der Push legt keine Kopie
        an (#1806 P4, #1807). Das Präfix trennt diese Identitäten von echten
        UIDs: Ohne es würde ``a.vcf`` (ohne UID) mit einer anderen vCard
        ``UID:a`` verschmelzen (Codex PR #455 P2).

        Args:
            user_id: Matrix-User-ID für den ContactStore.
            uid_href_map: Optionales Dict, wird mit vcard_uid→href befüllt
                (Seiteneffekt, vermeidet doppelten PROPFIND beim sync).
            failed_hrefs: Optionale Liste, wird mit den hrefs befüllt, deren
                GET scheiterte, dazu Listing-Einträge, die weder Sammlung
                noch erkennbare vCard sind (#1930). Leer = Listing vollständig
                gelesen.
            eb_fields: Optionales Dict, wird mit vcard_uid→EbVCardFields
                befüllt (was wirklich in der Karte steht, für die
                Push-Auswahl F19 E3).

        Returns:
            Liste von Dicts mit allen Contact-Feldern (kein Contact-Objekt,
            da die caller add_or_update_by_vcard_uid() verwenden).
        """
        if not self._has_credentials:
            return []

        # #1930: Einträge, die weder Sammlung noch erkennbare Karte sind,
        # machen das Listing unvollständig (fail-closed für Abgleich/Reset).
        hrefs = self._list_card_hrefs(unknown=failed_hrefs)
        contacts = []
        for href in hrefs:
            try:
                url = self._href_to_url(href)
                resp = httpx.get(
                    url,
                    auth=self._auth,
                    headers=with_user_agent(),
                    timeout=15.0,
                )
                if resp.status_code != 200:
                    logger.warning("CardDAV GET %s: HTTP %d", href, resp.status_code)
                    if failed_hrefs is not None:
                        failed_hrefs.append(href)
                    continue
                data = self._dict_from_vcard(href, resp.text, user_id)
                if data is None:
                    # Parsefehler oder ohne FN: nicht übernehmbar -> zählt wie
                    # ein Lesefehler (Listing unvollständig, Reset bricht ab).
                    logger.warning("CardDAV %s: vCard nicht lesbar", href)
                    if failed_hrefs is not None:
                        failed_hrefs.append(href)
                else:
                    # UID→href Zuordnung merken für Push-Phase
                    if uid_href_map is not None:
                        uid_href_map[data["vcard_uid"]] = href
                    if eb_fields is not None:
                        eb_fields[data["vcard_uid"]] = EbVCardFields.of_text(resp.text)
                    contacts.append(data)
            except Exception as exc:
                logger.warning("CardDAV GET %s fehlgeschlagen: %s", href, exc)
                if failed_hrefs is not None:
                    failed_hrefs.append(href)

        return contacts

    def _dict_from_vcard(
        self, href: str, text: str, user_id: str
    ) -> dict[str, Any] | None:
        """``_vcard_to_dict`` plus Ersatz-UID ``href:<Datei>`` ohne UID."""
        data = self._vcard_to_dict(text, user_id)
        if data is not None and not data.get("vcard_uid"):
            data["vcard_uid"] = _FILENAME_UID_PREFIX + self._href_filename(href)
            logger.info(
                "vCard ohne UID (%s): Zuordnung über Dateiname %s",
                data.get("name", "?"),
                data["vcard_uid"],
            )
        return data

    @staticmethod
    def _etag_of(resp: Any) -> str | None:
        """ETag-Header einer Antwort oder None (auch bei Test-Attrappen)."""
        etag = getattr(resp, "headers", {}).get("ETag")
        return etag if isinstance(etag, str) and etag else None

    # ── Einzel-vCard (F16 "Kontakte bearbeiten") ──────────────────────

    def fetch_vcard(self, vcard_uid: str) -> FetchedVCard | None:
        """Lädt die vCard zu ``vcard_uid`` samt ETag (für If-Match).

        ``href:<Datei>``-UIDs werden über den Dateinamen gefunden.

        Returns:
            ``None``, wenn die vCard in Nextcloud nicht (mehr) existiert.

        Raises:
            CardDAVSyncError: Netz-/HTTP-Fehler oder kein ETag.
        """
        href = self._unique_href(vcard_uid)
        if not href:
            return None
        try:
            resp = httpx.get(
                self._href_to_url(href),
                auth=self._auth,
                headers=with_user_agent(),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            raise CardDAVSyncError(f"vCard laden fehlgeschlagen: {exc}") from exc
        if resp.status_code in (404, 410):
            return None
        if resp.status_code != 200:
            raise CardDAVSyncError(f"vCard laden: HTTP {resp.status_code}")
        etag = self._etag_of(resp)
        if not etag:
            raise CardDAVSyncError("Nextcloud liefert kein ETag für die vCard")
        if vcard_uid.startswith(_FILENAME_UID_PREFIX):
            if (found_uid := self.uid_of(resp.text)) is not None:
                raise CardDAVSyncError(
                    f"Die Datei trägt inzwischen die UID {found_uid!r} -- bitte "
                    "erst 'kontakte sync', dann noch einmal"
                )
        else:
            found = self.uid_of(resp.text)
            if found != vcard_uid:
                # Nie eine fremde vCard zur Bearbeitung anbieten.
                raise CardDAVSyncError(
                    f"vCard unter {self._href_filename(href)} hat UID {found!r}, "
                    f"erwartet {vcard_uid!r}"
                )
        return FetchedVCard(href=href, etag=etag, text=resp.text)

    def _unique_href(self, vcard_uid: str) -> str | None:
        """href der EINZIGEN vCard mit genau dieser UID (für Bearbeitungen).

        Anders als :meth:`_find_vcard_href` (erster Treffer) wird das ganze
        Adressbuch gelesen: Tragen zwei vCards dieselbe UID, ist die Person
        nicht eindeutig -> CardDAVSyncError, keine Bearbeitung (Codex PR
        #456; der Sync überspringt solche UIDs ebenso). ``href:``-UIDs sind
        über den Dateinamen eindeutig.

        Raises:
            CardDAVSyncError: Netz-/HTTP-Fehler oder UID mehrfach vorhanden.
        """
        if vcard_uid.startswith(_FILENAME_UID_PREFIX):
            return self._find_vcard_href(vcard_uid)
        queried = self._query_uid_hrefs(vcard_uid)
        if queried is not None:
            if len(queried) > 1:
                raise CardDAVSyncError(
                    f"UID kommt in Nextcloud {len(queried)}-mal vor -- Person nicht eindeutig"
                )
            # fetch_vcard prüft danach die geparste UID der geladenen Karte.
            return queried[0] if queried else None
        # Server kann addressbook-query nicht: langsamer, aber korrekter Scan.
        logger.warning("CardDAV addressbook-query nicht verfügbar -- lese das Adressbuch")
        matches: list[str] = []
        for href in self._list_card_hrefs():
            try:
                resp = httpx.get(
                    self._href_to_url(href),
                    auth=self._auth,
                    headers=with_user_agent(),
                    timeout=10.0,
                )
            except httpx.HTTPError as exc:
                raise CardDAVSyncError(f"vCard-Fetch {href} fehlgeschlagen: {exc}") from exc
            if resp.status_code in (404, 410):
                continue
            if resp.status_code != 200:
                raise CardDAVSyncError(f"vCard-Fetch {href} lieferte HTTP {resp.status_code}")
            if self.uid_of(resp.text) == vcard_uid:
                matches.append(href)
        if len(matches) > 1:
            raise CardDAVSyncError(
                f"UID kommt in Nextcloud {len(matches)}-mal vor -- Person nicht eindeutig"
            )
        return matches[0] if matches else None

    def _query_uid_hrefs(self, vcard_uid: str) -> list[str] | None:
        """hrefs aller vCards mit genau dieser UID per REPORT, sonst None.

        ``None`` = der Server unterstützt die Abfrage nicht (Nicht-207) --
        der Aufrufer fällt dann auf den Scan zurück. Netzfehler und nicht
        parsebare Antworten sind CardDAVSyncError (fail-closed).
        """
        from xml.sax.saxutils import escape

        try:
            resp = httpx.request(
                "REPORT",
                self._carddav_base,
                auth=self._auth,
                headers=with_user_agent(
                    {"Content-Type": "application/xml; charset=utf-8", "Depth": "1"}
                ),
                content=_UID_QUERY_BODY.format(uid=escape(vcard_uid)).encode("utf-8"),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            raise CardDAVSyncError(f"CardDAV-UID-Abfrage fehlgeschlagen: {exc}") from exc
        if resp.status_code != 207:
            return None
        try:
            root = safe_fromstring(resp.text)
        except (ET.ParseError, DefusedXmlException) as exc:
            raise CardDAVSyncError(f"CardDAV-Antwort nicht sicher parsebar: {exc}") from exc
        hrefs: list[str] = []
        for response in root.findall(f"{_DAV}response"):
            href_el = response.find(f"{_DAV}href")
            # #1930: Nextcloud-Import legt Karten ohne ".vcf" an. Das
            # addressbook-query liefert nur Karten -- jede Adresse, die keine
            # Sammlung ist ("/" am Ende), zählt.
            if href_el is not None and href_el.text and not href_el.text.endswith("/"):
                hrefs.append(href_el.text)
        return hrefs

    def get_vcard(self, href: str) -> FetchedVCard | None:
        """Lädt die vCard unter ``href`` (für den Abgleich nach unklarem PUT).

        Raises:
            CardDAVSyncError: Netz-/HTTP-Fehler.
        """
        try:
            resp = httpx.get(
                self._href_to_url(href),
                auth=self._auth,
                headers=with_user_agent(),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            raise CardDAVSyncError(f"vCard laden fehlgeschlagen: {exc}") from exc
        if resp.status_code in (404, 410):
            return None
        if resp.status_code != 200:
            raise CardDAVSyncError(f"vCard laden: HTTP {resp.status_code}")
        return FetchedVCard(href=href, etag=self._etag_of(resp) or "", text=resp.text)

    @staticmethod
    def uid_of(text: str) -> str | None:
        """UID-Eigenschaft einer vCard (exakt, geparst) oder None."""
        import vobject

        try:
            card = vobject.readOne(text)
        except Exception:
            return None
        return str(card.uid.value) if hasattr(card, "uid") else None

    def put_vcard_if_match(self, href: str, text: str, etag: str) -> int:
        """Schreibt ``text`` nach ``href`` NUR, wenn das ETag noch passt.

        Returns:
            HTTP-Status (2xx ok, 412 = inzwischen geändert).

        Raises:
            CardDAVSyncError: Verbindung kam nicht zustande (nicht gespeichert).
            CardDAVWriteUncertain: Antwort fehlt -- Ergebnis unklar.
        """
        try:
            resp = httpx.put(
                self._href_to_url(href),
                auth=self._auth,
                headers=with_user_agent(
                    {"Content-Type": "text/vcard; charset=utf-8", "If-Match": etag}
                ),
                content=text.encode("utf-8"),
                timeout=15.0,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol) as exc:
            # Verbindung kam nicht zustande -> Anfrage sicher nicht angekommen.
            raise CardDAVSyncError(f"vCard speichern fehlgeschlagen: {exc}") from exc
        except httpx.HTTPError as exc:
            # Anfrage evtl. angekommen, Antwort verloren (Codex PR #456 P2).
            raise CardDAVWriteUncertain(
                f"Antwort auf das Speichern fehlt: {exc}"
            ) from exc
        return int(resp.status_code)

    def restored_href(self, vcard_uid: str) -> str:
        """Feste Adresse einer wiederhergestellten Karte (F20 E5).

        Die UID kommt nie direkt in die Adresse, sie kann "/" oder ".."
        enthalten. Der feste Name macht einen zweiten Versuch ungefährlich.
        """
        return f"{self._carddav_base}{RESTORED_UID_PREFIX}{stable_id(vcard_uid)}.vcf"

    def create_vcard(self, text: str, uid: str) -> tuple[str, int]:
        """Legt ``text`` zeichengleich als neue Karte an, überschreibt nie (F20 E5).

        Returns:
            Adresse und HTTP-Status (2xx ok, 409 = UID schon im Adressbuch,
            412 = Adresse schon belegt).

        Raises:
            CardDAVSyncError: Verbindung kam nicht zustande (nicht gespeichert).
            CardDAVWriteUncertain: Antwort fehlt -- Ergebnis unklar.
        """
        href = self.restored_href(uid)
        try:
            resp = httpx.put(
                self._href_to_url(href),
                auth=self._auth,
                headers=with_user_agent(
                    {"Content-Type": "text/vcard; charset=utf-8", "If-None-Match": "*"}
                ),
                content=text.encode("utf-8"),
                timeout=15.0,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol) as exc:
            raise CardDAVSyncError(f"vCard anlegen fehlgeschlagen: {exc}") from exc
        except httpx.HTTPError as exc:
            raise CardDAVWriteUncertain(f"Antwort auf das Anlegen fehlt: {exc}") from exc
        return href, int(resp.status_code)

    def delete_vcard_if_match(self, href: str, etag: str) -> int:
        """Löscht die vCard unter ``href`` NUR, wenn das ETag noch passt.

        F17 E2. Ein DELETE auf das Adressbuch ist live noch nie gelaufen
        (WAF könnte mit 403 antworten, dann ist nichts gelöscht).

        Returns:
            HTTP-Status (2xx gelöscht, 404/410 schon weg, 412 geändert).

        Raises:
            CardDAVSyncError: Verbindung kam nicht zustande (nicht gelöscht).
            CardDAVWriteUncertain: Antwort fehlt -- Ergebnis unklar.
        """
        try:
            resp = httpx.delete(
                self._href_to_url(href),
                auth=self._auth,
                headers=with_user_agent({"If-Match": etag}),
                timeout=15.0,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol) as exc:
            raise CardDAVSyncError(f"vCard löschen fehlgeschlagen: {exc}") from exc
        except httpx.HTTPError as exc:
            raise CardDAVWriteUncertain(f"Antwort auf das Löschen fehlt: {exc}") from exc
        return int(resp.status_code)

    def refresh_local(
        self,
        contact_store: ContactStore,
        user_id: str,
        href: str,
        text: str,
    ) -> SyncResult:
        """Lokalen Kontakt aus genau dieser vCard nachziehen (#1822 E4).

        Gleiche Zuordnungsregeln wie der Pull (:meth:`_apply_pulled`), kein
        eigener Zuordnungscode. Die Notiz kommt wie beim Pull aus NOTE. Rolle
        und Anrede sind lokal führend: Eine zwischenzeitlich bestätigte Rolle
        wird nicht zurückgedreht (Codex PR #456).
        """
        result = SyncResult()
        data = self._dict_from_vcard(href, text, user_id)
        if data is None:
            result.errors.append("Gespeicherte vCard nicht lesbar")
            return result
        self._apply_pulled(contact_store, user_id, [data], False, result)
        return result

    @staticmethod
    def _href_filename(href: str) -> str:
        """Letzter Pfadteil ohne ein abschließendes ``.vcf`` (#1930: nur am Ende)."""
        return href.rsplit("/", 1)[-1].removesuffix(".vcf")

    def reset_and_pull(
        self,
        contact_store: ContactStore,
        user_id: str,
    ) -> SyncResult:
        """Löscht alle lokalen Kontakte und zieht frischen Stand von NC.

        Für Clean-Slate-Migration nach Schema-Änderung. Läuft unter der
        prozessweiten Sync-Sperre (N4). Nur nach Rückfrage aufrufen (F17
        E5). Kontakte, die der Pull nicht zurückbringt (rein lokal oder in
        NC nicht mehr vorhanden), werden vorher gesichert (E3).

        Raises:
            CardDAVSyncBusy: wenn bereits ein Sync läuft.
        """
        with exclusive_sync("reset"):
            return self._reset_and_pull(contact_store, user_id)

    def _reset_and_pull(
        self,
        contact_store: ContactStore,
        user_id: str,
    ) -> SyncResult:
        result = SyncResult()
        # Phase 103 (P1): ZUERST pullen, DANN loeschen. pull_contacts ->
        # _list_card_hrefs wirft CardDAVSyncError bei unsicherer/fehlerhafter
        # Server-Antwort -- in dem Fall darf NICHT geloescht werden (sonst
        # Datenverlust durch einen faelschlich "leeren" Pull).
        failed_hrefs: list[str] = []
        remote_data = self.pull_contacts(user_id, failed_hrefs=failed_hrefs)
        if failed_hrefs:
            # Fail-closed auch bei einzelnen GET-Fehlern: sonst fehlten genau
            # diese Kontakte nach dem Loeschen.
            raise CardDAVSyncError(
                f"Reset abgebrochen: {len(failed_hrefs)} vCards nicht lesbar, "
                "lokal nichts gelöscht"
            )
        dup_uids = self._duplicate_uids(remote_data)
        if dup_uids:
            # Doppelte UIDs würden in _apply_pulled übersprungen -- nach dem
            # Löschen wären diese Kontakte dann weg (Codex PR #455).
            raise CardDAVSyncError(
                f"Reset abgebrochen: {len(dup_uids)} UIDs mehrfach in "
                "Nextcloud, lokal nichts gelöscht"
            )
        if not remote_data:
            # F17 E5 (B3): ein leeres, aber valides Listing ist kein Grund,
            # alles zu löschen.
            raise CardDAVSyncError(
                "Reset abgebrochen: Nextcloud liefert keine Kontakte, lokal "
                "nichts gelöscht"
            )
        self._archive_lost_on_reset(contact_store, user_id, remote_data)
        self._keep_local_eb_fields(contact_store, user_id, remote_data)

        deleted = contact_store.delete_all(user_id)
        result.deleted = deleted
        logger.info("Reset: %d lokale Kontakte gelöscht", deleted)

        self._apply_pulled(contact_store, user_id, remote_data, True, result)
        return result

    @staticmethod
    def _keep_local_eb_fields(
        contact_store: ContactStore, user_id: str, remote_data: list[dict[str, Any]]
    ) -> None:
        """F19 E6: lokale Rolle und Anrede über den Reset retten.

        Trägt sie VOR dem Löschen je vcard_uid in die gepullten Daten ein --
        so entsteht kein Moment, in dem sie weder lokal noch dort stehen. Was
        NC nicht oder anders hat, überträgt der nächste Sync.
        """
        local = {
            c.vcard_uid: c
            for c in contact_store.list_all(user_id, limit=None)
            if c.vcard_uid
        }
        for data in remote_data:
            contact = local.get(data.get("vcard_uid", ""))
            if contact is None:
                continue
            if contact.role:
                data["role"] = contact.role
            if contact.formality:
                data["formality"] = contact.formality

    @staticmethod
    def _archive_lost_on_reset(
        contact_store: ContactStore, user_id: str, remote_data: list[dict[str, Any]]
    ) -> None:
        """F17 E3/E5: sichern, was der Reset-Pull nicht zurückbringt.

        Raises:
            CardDAVSyncError: Sicherung unmöglich -> Reset abbrechen.
        """
        remote_uids = {d["vcard_uid"] for d in remote_data if d.get("vcard_uid")}
        lost = [
            c
            for c in contact_store.list_all(user_id, limit=None)
            if not c.vcard_uid or c.vcard_uid not in remote_uids
        ]
        if not lost:
            return
        archive = DeletedContactArchive.for_store(
            contact_store, CardDAVSyncClient.contact_to_vcard
        )
        if archive is None:
            raise CardDAVSyncError(
                "Reset abgebrochen: keine Sicherungskopie möglich, lokal nichts gelöscht"
            )
        try:
            for contact in lost:
                archive.save_contact(contact)
        except DeletedContactArchiveError as exc:
            raise CardDAVSyncError(
                f"Reset abgebrochen: {exc}, lokal nichts gelöscht"
            ) from exc
        logger.info("Reset: %d Kontakte vorher gesichert", len(lost))

    def _reconcile(
        self,
        contact_store: ContactStore,
        user_id: str,
        snapshot: RemoteSnapshot,
        result: SyncResult,
        confirmed_uids: set[str] | None = None,
    ) -> None:
        """F17 E4: Lösch-Abgleich, Sicherungskopien vorher aufräumen."""
        if not self._has_credentials:
            # pull_contacts liefert ohne Zugangsdaten [] -- das ist kein
            # leeres Adressbuch.
            return
        archive = DeletedContactArchive.for_store(contact_store, self.contact_to_vcard)
        if archive is not None:
            archive.cleanup()
        ContactDeletionReconciler(contact_store, user_id, archive).apply(
            snapshot, result, confirmed_uids=confirmed_uids
        )

    def prune_confirmed(
        self, contact_store: ContactStore, user_id: str, confirmed_uids: set[str]
    ) -> SyncResult:
        """Nach "ja" zur Bremse: NEUER Abgleich mit frischem Listing (E4).

        Entfernt nur Kandidaten, die in ``confirmed_uids`` stehen. Wer
        inzwischen wieder in Nextcloud ist, bleibt.

        Raises:
            CardDAVSyncBusy: wenn bereits ein Sync läuft.
        """
        with exclusive_sync("lösch-abgleich"):
            result = SyncResult()
            failed_hrefs: list[str] = []
            remote_data = self.pull_contacts(user_id, failed_hrefs=failed_hrefs)
            snapshot = RemoteSnapshot.of(remote_data, failed_hrefs)
            self._report_failed_reads(failed_hrefs, result)
            pulled = self._apply_pulled(
                contact_store, user_id, remote_data, snapshot.complete, result
            )
            self._reconcile(contact_store, user_id, snapshot, result, confirmed_uids)
            self._count_unchanged(contact_store, user_id, snapshot, pulled.dup_uids, result)
            logger.info("Lösch-Abgleich (bestätigt): %s", result)
            return result

    def pull_into(self, contact_store: ContactStore, user_id: str) -> SyncResult:
        """Nur NC → lokal ("kontakte sync pull"), unter der Sync-Sperre (N4).

        Gleiche Zuordnungsregeln wie der Pull in :meth:`sync` (V3). Anders
        als im Sync übernimmt der reine Pull auch nichtleere Rolle und Anrede
        aus NC (bisheriges Verhalten von "sync pull"). Fehlt die Anrede in
        der Karte, bleibt die lokale.

        Raises:
            CardDAVSyncBusy: wenn bereits ein Sync läuft.
        """
        with exclusive_sync("pull"):
            result = SyncResult()
            failed_hrefs: list[str] = []
            eb_fields: dict[str, EbVCardFields] = {}
            remote_data = self.pull_contacts(
                user_id, failed_hrefs=failed_hrefs, eb_fields=eb_fields
            )
            for data in remote_data:
                fields = eb_fields.get(data.get("vcard_uid", ""))
                if fields is not None and not fields.formality_property:
                    data.pop("formality", None)  # Voreinstellung, kein NC-Wert
            snapshot = RemoteSnapshot.of(remote_data, failed_hrefs)  # vor B7
            self._report_failed_reads(failed_hrefs, result)
            pulled = self._apply_pulled(
                contact_store,
                user_id,
                remote_data,
                not failed_hrefs,
                result,
                take_eb_fields=True,
            )
            self._reconcile(contact_store, user_id, snapshot, result)
            self._count_unchanged(contact_store, user_id, snapshot, pulled.dup_uids, result)
            return result

    # ── Sync (bidirektional) ───────────────────────────────────────────

    def sync(self, contact_store: ContactStore, user_id: str) -> SyncResult:
        """Bidirektionaler Sync: Pull NC→lokal, Push Rolle/Anrede→NC.

        Sync-Strategie:
        - NC ist Quelle der Wahrheit für vCard-Felder
          einschließlich Notiz, auch wenn sie dort geleert wurde (F19 E2)
        - EB ist Quelle der Wahrheit für role und formality. Nur wenn lokal
          keine Rolle gesetzt ist, wird die aus NC übernommen.
        - Pull: schreibt lokal nur bei echter Abweichung (F19 E4)
        - Push: nur Karten, deren gelesener Stand abweicht (F19 E3)

        Läuft unter der prozessweiten Sync-Sperre (N4).

        Raises:
            CardDAVSyncBusy: wenn bereits ein Sync läuft.
        """
        with exclusive_sync("sync"):
            started = time.monotonic()
            result = self._sync(contact_store, user_id)
            logger.info(
                "Kontakt-Sync fertig in %.1f s: %d neu aus Nextcloud, "
                "%d aus Nextcloud aktualisiert, %d in Nextcloud ergänzt, "
                "%d neu in Nextcloud angelegt, %d gelöscht, %d übersprungen, "
                "%d Fehler, %d unverändert",
                time.monotonic() - started,
                result.pulled,
                result.updated,
                result.pushed,
                result.created,
                result.deleted,
                result.skipped,
                len(result.errors),
                result.unchanged,
            )
            return result

    def _sync(self, contact_store: ContactStore, user_id: str) -> SyncResult:
        result = SyncResult()

        # UID→href Map: wird beim Pull befüllt, beim Push wiederverwendet
        # → vermeidet doppelten PROPFIND und Fallback-Scan
        uid_href_map: dict[str, str] = {}

        # Phase 1: Pull (NC → lokal)
        failed_hrefs: list[str] = []
        eb_fields: dict[str, EbVCardFields] = {}
        remote_data = self.pull_contacts(
            user_id,
            uid_href_map=uid_href_map,
            failed_hrefs=failed_hrefs,
            eb_fields=eb_fields,
        )
        listing_complete = not failed_hrefs
        # F17 E4 (B7): NC-UIDs VOR _apply_pulled erfassen -- es entfernt
        # vcard_uid aus remote_data.
        snapshot = RemoteSnapshot.of(remote_data, failed_hrefs)
        remote_addresses = {
            d["vcard_uid"]: str(d.get("address", ""))
            for d in remote_data
            if d.get("vcard_uid")
        }
        self._report_failed_reads(failed_hrefs, result)
        pulled = self._apply_pulled(
            contact_store, user_id, remote_data, listing_complete, result
        )
        dup_uids = pulled.dup_uids
        for uid in dup_uids:
            uid_href_map.pop(uid, None)
            eb_fields.pop(uid, None)

        # Phase 1b: Lösch-Abgleich (F17 E4), vor dem Push.
        self._reconcile(contact_store, user_id, snapshot, result)

        # Phase 2: Push lokal gesetzte Felder (lokal → NC)
        to_push = []
        for c in contact_store.list_all(user_id, limit=None):
            if c.id in pulled.failed_ids:
                continue  # steht schon als Fehler im Ergebnis
            if c.id in pulled.fill_notes:
                # Erstverknüpfung: die UID steht lokal erst nach dem PUT.
                to_push.append(replace(c, vcard_uid=pulled.fill_notes[c.id]))
            elif not c.vcard_uid:
                # Rein lokale Kontakte → neu auf NC anlegen
                if c.name:
                    to_push.append(c)
            elif self._needs_push(
                c, eb_fields.get(c.vcard_uid), remote_addresses.get(c.vcard_uid, "")
            ):
                to_push.append(c)
        held_back = [
            c
            for c in to_push
            # Doppelte UID in NC: Ziel-vCard nicht eindeutig -> nicht pushen.
            if c.vcard_uid in dup_uids
            # Listing unvollständig: Ein rein lokaler Kontakt könnte zu einer
            # gerade nicht lesbaren vCard gehören -> keine Neuanlage
            # (sonst dauerhaftes Duplikat, Copilot #455).
            or (not c.vcard_uid and not listing_complete)
        ]
        for c in held_back:
            logger.warning(
                "Push %s: übersprungen (%s)",
                c.name,
                "doppelte UID in Nextcloud"
                if c.vcard_uid
                else "Listing unvollständig, keine Neuanlage",
            )
        result.skipped += len(held_back)
        result.touched_ids.update(c.id for c in held_back)
        to_push = [c for c in to_push if c not in held_back]
        if to_push:
            push_result = self.push_contacts(
                to_push,
                uid_href_map=uid_href_map,
                contact_store=contact_store,
                listing_complete=listing_complete,
                fill_note_ids=set(pulled.fill_notes),
            )
            result.pushed = push_result.pushed
            result.created = push_result.created
            result.touched_ids |= push_result.touched_ids
            result.skipped += push_result.skipped
            result.errors.extend(push_result.errors)

        self._count_unchanged(contact_store, user_id, snapshot, dup_uids, result)
        return result

    @staticmethod
    def _needs_push(
        contact: Contact, remote: EbVCardFields | None, remote_address: str
    ) -> bool:
        """Weicht der beim Pull gelesene Stand der Karte ab? (F19 E3)

        Ohne gelesenen Stand (Karte nicht lesbar, doppelt oder in NC weg)
        gilt die frühere Auswahl; der Push lädt die Karte dann selbst und
        meldet sie bei Bedarf als übersprungen.
        """
        if remote is None:
            return bool(
                contact.role
                or contact.notes
                or contact.formality != DEFAULT_FORMALITY
                or contact.address
            )
        address = contact.address.strip()
        return remote.needs_update(contact.role, contact.formality) or bool(
            address and address != remote_address
        )

    @staticmethod
    def _count_unchanged(
        contact_store: ContactStore,
        user_id: str,
        snapshot: RemoteSnapshot,
        dup_uids: set[str],
        result: SyncResult,
    ) -> None:
        """Verknüpfte, gelesene Kontakte zählen, die nirgends sonst zählen (E5)."""
        result.unchanged = sum(
            1
            for c in contact_store.list_all(user_id, limit=None)
            if c.vcard_uid in snapshot.uids
            and c.vcard_uid not in dup_uids
            and c.id not in result.touched_ids
        )

    def _apply_pulled(
        self,
        contact_store: ContactStore,
        user_id: str,
        remote_data: list[dict[str, Any]],
        listing_complete: bool,
        result: SyncResult,
        take_eb_fields: bool = False,
    ) -> _PullOutcome:
        """Gepullte vCards lokal zuordnen und schreiben (Sync, Pull, Reset).

        Zuordnung zuerst per UID, dann per Name -- der Namenstreffer hängt
        eine bestehende lokale UID aber nur nach :meth:`_may_relink` um (V3).
        vCards, deren UID im Listing mehrfach vorkommt, werden nicht
        übernommen (welche ist die richtige?).

        Args:
            listing_complete: Alle vCards des Listings wurden gelesen. Nur
                dann gilt eine dort fehlende alte UID als "in NC weg".
            take_eb_fields: Nichtleere role/formality aus NC auch bei
                bestehenden Kontakten übernehmen (nur "sync pull"). Sonst nur
                die Rolle, und nur wenn lokal keine gesetzt ist.

        Returns:
            Mehrfach vorkommende UIDs und offene Notiz-Übertragungen.
        """
        dup_uids = self._duplicate_uids(remote_data)
        outcome = _PullOutcome(dup_uids=dup_uids)
        remote_uids = {d["vcard_uid"] for d in remote_data if d.get("vcard_uid")}
        for data in remote_data:
            vcard_uid = data.pop("vcard_uid", "")
            if vcard_uid in dup_uids:
                logger.warning(
                    "Pull %s: UID %s kommt in Nextcloud mehrfach vor, nicht übernommen",
                    data.get("name", "?"),
                    vcard_uid,
                )
                result.skipped += 1
                continue
            existing = None
            try:
                name = data.get("name", "")
                # Prüfe ob lokal vorhanden (per UID oder Name)
                if vcard_uid:
                    existing = contact_store.find_by_vcard_uid(
                        user_id,
                        vcard_uid,
                    )
                if not existing and name:
                    existing = contact_store.find_by_name(user_id, name)
                    if existing and (
                        existing.id in outcome.fill_notes
                        or existing.id in outcome.failed_ids
                    ):
                        # Schon einer früheren Karte zugeordnet, lokal steht
                        # deren UID nur noch nicht (Codex PR #462).
                        logger.warning(
                            "Pull %s: vCard %s nicht übernommen (zweite vCard "
                            "gleichen Namens, Verknüpfung noch offen)",
                            existing.name,
                            vcard_uid,
                        )
                        result.skipped += 1
                        continue
                    if existing and not self._may_relink(
                        existing, vcard_uid, remote_uids, listing_complete
                    ):
                        result.skipped += 1
                        if existing.vcard_uid not in remote_uids:
                            result.touched_ids.add(existing.id)
                        continue

                if existing:
                    if self._update_from_remote(
                        contact_store, existing, vcard_uid, data, take_eb_fields, outcome
                    ):
                        result.updated += 1
                        result.touched_ids.add(existing.id)
                else:
                    added = contact_store.add_or_update_by_vcard_uid(
                        user_id,
                        vcard_uid=vcard_uid,
                        **data,
                    )
                    result.pulled += 1
                    result.touched_ids.add(added.id)
            except Exception as exc:
                result.errors.append(
                    f"Pull {data.get('name', '?')}: {exc}",
                )
                if existing is not None:
                    result.touched_ids.add(existing.id)
                    outcome.failed_ids.add(existing.id)
        return outcome

    def _update_from_remote(
        self,
        contact_store: ContactStore,
        existing: Contact,
        vcard_uid: str,
        data: dict[str, Any],
        take_eb_fields: bool,
        outcome: _PullOutcome,
    ) -> bool:
        """Bestehenden Kontakt aus der Karte nachziehen, nur bei Abweichung (E4).

        Leere NC-Werte überschreiben lokale nicht (z.B. Adresse nur lokal
        gesetzt). Ausnahme ist die Notiz: Sie gehört Nextcloud, auch leer (E2).

        Returns:
            True, wenn sich lokal inhaltlich etwas geändert hat (eine reine
            Verknüpfung über die vcard_uid zählt nicht).

        Raises:
            DeletedContactArchiveError: Abweichende lokale Notiz nicht
                sicherbar -- dann bleibt der Kontakt unverändert.
        """
        updates: dict[str, str] = {}
        for key, value in data.items():
            if key == "notes" or not value:
                continue
            if key in _EB_FIELDS and not take_eb_fields:
                if key != "role" or existing.role:
                    continue
            if value != getattr(existing, key, None):
                updates[key] = value

        clear_notes = False
        link = existing.vcard_uid != vcard_uid
        remote_note = str(data.get("notes", existing.notes))
        if remote_note.strip() != existing.notes.strip():
            if existing.vcard_uid or not existing.notes.strip():
                clear_notes = not remote_note
            elif not remote_note:
                # Erstverknüpfung, NOTE leer: Notiz erst nach NC schreiben,
                # verknüpft wird nach dem PUT (push_contacts).
                outcome.fill_notes[existing.id] = vcard_uid
                link = False
            else:
                self._archive_replaced_note(contact_store, existing)
            if remote_note:
                updates["notes"] = remote_note

        changed = bool(updates) or clear_notes
        if link:
            updates["vcard_uid"] = vcard_uid
        if updates or clear_notes:
            contact_store.update(existing.id, clear_notes=clear_notes, **updates)
        return changed

    def _archive_replaced_note(
        self, contact_store: ContactStore, contact: Contact
    ) -> None:
        """Erstverknüpfung, beide Notizen verschieden: lokalen Stand sichern."""
        archive = DeletedContactArchive.for_store(contact_store, self.contact_to_vcard)
        if archive is None:
            raise DeletedContactArchiveError("keine Sicherungskopie möglich")
        path = archive.save_contact(contact)
        logger.warning(
            "Pull %s: Notiz lokal und in Nextcloud verschieden -- Nextcloud gilt, "
            "lokaler Stand gesichert (%s)",
            contact.name,
            path.name,
        )

    @staticmethod
    def _duplicate_uids(remote_data: list[dict[str, Any]]) -> set[str]:
        """UIDs, die im Listing mehr als einmal vorkommen."""
        seen: set[str] = set()
        dups: set[str] = set()
        for d in remote_data:
            uid = d.get("vcard_uid")
            if uid:
                (dups if uid in seen else seen).add(uid)
        return dups

    @staticmethod
    def _report_failed_reads(failed_hrefs: list[str], result: SyncResult) -> None:
        """Nicht lesbare vCards als Fehler ins Ergebnis (Copilot #455)."""
        for href in failed_hrefs:
            result.errors.append(f"GET {href.rsplit('/', 1)[-1]}: nicht lesbar")

    @staticmethod
    def _may_relink(
        existing: Contact,
        vcard_uid: str,
        remote_uids: set[str],
        listing_complete: bool,
    ) -> bool:
        """V3 (#1806 S-C, #1807): Darf ein Namenstreffer die UID umhängen?

        - Lokaler Kontakt ohne UID (rein lokal): ja, erste Zuordnung.
        - Seine alte UID fehlt im VOLLSTÄNDIGEN Listing: ja, die alte vCard
          ist in NC weg (z.B. dort neu angelegt).
        - Sonst nein: zweite vCard gleichen Namens bzw. Listing unvollständig.
          Früher gewann hier die zuletzt gelistete vCard (Hin- und Herspringen).
        """
        old_uid = existing.vcard_uid
        if not old_uid or old_uid == vcard_uid:
            return True
        if listing_complete and old_uid not in remote_uids:
            logger.info(
                "Pull %s: alte UID %s nicht mehr in Nextcloud, neu zugeordnet zu %s",
                existing.name,
                old_uid,
                vcard_uid,
            )
            return True
        reason = (
            "zweite vCard gleichen Namens"
            if old_uid in remote_uids
            else "Listing unvollständig"
        )
        logger.warning(
            "Pull %s: vCard %s nicht übernommen (%s; lokal bleibt UID %s)",
            existing.name,
            vcard_uid,
            reason,
            old_uid,
        )
        return False

    # ── vCard-Konvertierung ────────────────────────────────────────────

    @staticmethod
    def contact_to_vcard(contact: Contact, uid: str = "") -> str:
        """Öffentliche Sicht auf :meth:`_contact_to_vcard` (F17 E3-Archiv)."""
        return CardDAVSyncClient._contact_to_vcard(contact, uid=uid)

    @staticmethod
    def _contact_to_vcard(contact: Contact, uid: str = "") -> str:
        """Konvertiert Contact → vCard 3.0 String (für neue Kontakte)."""
        import vobject

        card = vobject.vCard()
        card.add("fn").value = contact.name
        card.add("uid").value = uid or f"elderberry-contact-{contact.id}"
        card.add("rev").value = contact.updated_at.strftime("%Y%m%dT%H%M%SZ")

        # Mehrere Emails
        for ei in contact.get_emails_list():
            em = card.add("email")
            em.value = ei.get("email", "")
            em.type_param = ei.get("type", "INTERNET").upper()

        # Mehrere Telefonnummern
        for pi in contact.get_phones_list():
            tel = card.add("tel")
            tel.value = pi.get("number", "")
            tel.type_param = pi.get("type", "CELL").upper()

        if contact.birthday:
            bday = card.add("bday")
            if contact.birthday.startswith("0000-"):
                bday.value = "--" + contact.birthday[5:]
            else:
                bday.value = contact.birthday

        if contact.address:
            adr = card.add("adr")
            adr.value = CardDAVSyncClient._parse_address_to_vcard(
                contact.address,
            )

        if contact.organization:
            card.add("org").value = [contact.organization]

        if contact.title:
            card.add("title").value = contact.title

        if contact.categories:
            cats = [c.strip() for c in contact.categories.split(",")]
            card.add("categories").value = cats

        if contact.nickname:
            card.add("nickname").value = contact.nickname

        if contact.anniversary:
            card.add("anniversary").value = contact.anniversary

        if contact.url:
            card.add("url").value = contact.url

        if contact.notes:
            card.add("note").value = contact.notes

        # EB-spezifische Felder, in Nextcloud unsichtbar (F19 E1)
        if role := EbVCardFields.normalize(contact.role):
            EbVCardFields.set_property(card, ROLE_PROPERTY, role)
        if contact.formality:
            EbVCardFields.set_property(card, FORMALITY_PROPERTY, contact.formality)

        return cast(str, card.serialize())

    @staticmethod
    def _parse_address_to_vcard(address: str) -> "vobject.vcard.Address":
        """Parst Freitext-Adresse in strukturierte vCard-ADR-Felder.

        Erkennt deutsche Formate:
        - "Straße Nr, PLZ Ort"
        - "Straße Nr, PLZ Ort, Land"
        - "Straße Nr, PLZ Ort, Region, Land" (Pull-Format mit Region)
        - Fallback: alles in street

        Grenze: Bei drei Teilen ist der dritte immer das Land. Ein Pull-
        Freitext "Straße, PLZ Ort, Region" (Region ohne Land) ist davon nicht
        unterscheidbar; das betrifft nur geänderte Adressen, unveränderte
        lässt ``_apply_local_address`` unangetastet.
        """
        import vobject

        # Trenne an Kommas: Straße, PLZ+Ort, [Region,] Land
        parts = [p.strip() for p in address.split(",")]

        street = parts[0] if parts else address
        code = ""
        city = ""
        country = ""

        if len(parts) >= 2:
            # Zweiter Teil: "04299 Leipzig" oder "Leipzig"
            plz_ort = parts[1].strip()
            plz_match = re.match(r"^(\d{4,5})\s+(.+)$", plz_ort)
            if plz_match:
                code = plz_match.group(1)
                city = plz_match.group(2)
            else:
                city = plz_ort

        region = ""
        if len(parts) >= 4:
            # Pull-Freitext "Straße, PLZ Ort, Region, Land" (adr_to_freetext)
            region = parts[2].strip()
            country = parts[3].strip()
        elif len(parts) == 3:
            country = parts[2].strip()

        return vobject.vcard.Address(
            street=street,
            city=city,
            region=region,
            code=code,
            country=country,
        )

    @staticmethod
    def adr_to_freetext(adr: Any) -> str:
        """Formt einen ADR-Wert in den lokalen Freitext um (Pull-Format).

        Format: "Straße, PLZ Ort, Region, Land" ohne leere Teile. Dieselbe
        Funktion dient beim Push dem Vergleich, ob sich die lokale Adresse
        gegenüber Nextcloud überhaupt geändert hat.
        """
        parts = []
        if hasattr(adr, "street") and adr.street:
            parts.append(adr.street)
        code_city = []
        if hasattr(adr, "code") and adr.code:
            code_city.append(adr.code)
        if hasattr(adr, "city") and adr.city:
            code_city.append(adr.city)
        if code_city:
            parts.append(" ".join(code_city))
        if hasattr(adr, "region") and adr.region:
            parts.append(adr.region)
        if hasattr(adr, "country") and adr.country:
            parts.append(adr.country)
        return ", ".join(p for p in parts if p)

    @staticmethod
    def _vcard_to_dict(vcard_str: str, user_id: str) -> dict[str, Any] | None:
        """Parst vCard-String → Dict mit allen Contact-Feldern."""
        import vobject

        try:
            card = vobject.readOne(vcard_str)
        except Exception as exc:
            logger.warning("vCard parse error: %s", exc)
            return None

        fn = str(getattr(card, "fn", None) and card.fn.value or "")
        if not fn:
            return None

        # UID
        vcard_uid = ""
        if hasattr(card, "uid"):
            vcard_uid = str(card.uid.value)

        # Mehrere Emails → JSON
        emails = []
        for em in card.contents.get("email", []):
            email_type = "home"
            if hasattr(em, "params") and "TYPE" in em.params:
                email_type = em.params["TYPE"][0].lower()
            emails.append({"type": email_type, "email": str(em.value)})

        # Mehrere Telefonnummern → JSON
        phones = []
        for tel in card.contents.get("tel", []):
            phone_type = "cell"
            if hasattr(tel, "params") and "TYPE" in tel.params:
                # TYPE kann mehrere Werte haben (z.B. CELL,VOICE)
                types = [t.lower() for t in tel.params["TYPE"]]
                # Bevorzuge spezifische Typen
                for preferred in ("cell", "mobile", "home", "work"):
                    if preferred in types:
                        phone_type = preferred
                        break
                else:
                    phone_type = types[0] if types else "cell"
            phones.append({"type": phone_type, "number": str(tel.value)})

        # Birthday
        birthday = ""
        if hasattr(card, "bday"):
            bday_val = str(card.bday.value).strip()
            if bday_val.startswith("--"):
                birthday = "0000-" + bday_val[2:]
            elif len(bday_val) == 8 and bday_val.isdigit():
                # Kompaktes Format: 19940928 → 1994-09-28
                birthday = f"{bday_val[:4]}-{bday_val[4:6]}-{bday_val[6:8]}"
            else:
                birthday = bday_val[:10]

        # Address (erste ADR → Freitext)
        address = ""
        if hasattr(card, "adr"):
            address = CardDAVSyncClient.adr_to_freetext(card.adr.value)

        # Organization
        organization = ""
        if hasattr(card, "org"):
            org_val = card.org.value
            if isinstance(org_val, list):
                organization = " / ".join(str(o) for o in org_val if o)
            else:
                organization = str(org_val)

        # Title
        title = ""
        if hasattr(card, "title"):
            title = str(card.title.value)

        # Categories
        categories = ""
        if hasattr(card, "categories"):
            cat_val = card.categories.value
            if isinstance(cat_val, list):
                categories = ", ".join(str(c) for c in cat_val)
            else:
                categories = str(cat_val)

        # Nickname
        nickname = ""
        if hasattr(card, "nickname"):
            nickname = str(card.nickname.value)

        # Anniversary
        anniversary = ""
        for child in card.getChildren():
            if child.name.upper() in ("ANNIVERSARY", "X-ANNIVERSARY"):
                ann_val = str(child.value).strip()
                if len(ann_val) == 8 and ann_val.isdigit():
                    anniversary = f"{ann_val[:4]}-{ann_val[4:6]}-{ann_val[6:8]}"
                else:
                    anniversary = ann_val[:10]
                break

        # URL
        url = ""
        if hasattr(card, "url"):
            url = str(card.url.value)

        # Rolle, Anrede und Notiz (Lesereihenfolge: EbVCardFields)
        eb = EbVCardFields.of(card)

        return {
            "name": fn,
            "emails": json.dumps(emails) if emails else "[]",
            "phones": json.dumps(phones) if phones else "[]",
            "role": eb.role,
            "formality": eb.formality_property or DEFAULT_FORMALITY,
            "notes": eb.note.strip(),
            "birthday": birthday,
            "address": address,
            "organization": organization,
            "title": title,
            "categories": categories,
            "nickname": nickname,
            "anniversary": anniversary,
            "url": url,
            "vcard_uid": vcard_uid,
        }

    # ── Hilfsmethoden ──────────────────────────────────────────────────

    def _list_card_hrefs(self, unknown: list[str] | None = None) -> list[str]:
        """PROPFIND auf CardDAV-URL → Adressen (hrefs) aller vCards.

        Karte ist jeder Eintrag, der keine Sammlung ist ("/" am Ende) und auf
        ``.vcf`` endet ODER dessen getcontenttype mit ``text/vcard`` beginnt.
        #1930: Der Import von Nextcloud 35 legt Karten unter einer reinen
        UUID ohne ``.vcf`` an -- früher übersah Saleria sie, und der
        Lösch-Abgleich (F17) entfernte solche Kontakte lokal.

        Ein Eintrag, der weder Sammlung noch erkennbare Karte ist, wird mit
        WARNING in ``unknown`` gesammelt. Aufrufer werten das Listing dann als
        unvollständig (Lösch-Abgleich entfernt nichts, Reset bricht ab).

        Eine LEERE Liste bedeutet ausschliesslich "Adressbuch hat keine
        Karten" (valide, leere Multistatus-Antwort). Jeder echte
        Fehler -- Netz/HTTP, nicht parsbares oder vom Haertungs-Parser
        abgewehrtes XML -- wird als :class:`CardDAVSyncError` geworfen, NICHT
        als leere Liste signalisiert. Sonst wuerde ein mutierender Sync/Reset
        die Antwort faelschlich als "keine Remote-Kontakte" werten und
        Kontakte loeschen/duplizieren (Codex PR #321, P1).

        Raises:
            CardDAVSyncError: bei HTTP-/Netzfehler oder unsicher/nicht
                parsbarer Server-Antwort.
        """
        try:
            resp = httpx.request(
                "PROPFIND",
                self._carddav_base,
                auth=self._auth,
                headers=with_user_agent(
                    {"Content-Type": "application/xml", "Depth": "1"}
                ),
                content=_PROPFIND_BODY,
                timeout=10.0,
            )
        except httpx.HTTPError as exc:
            raise CardDAVSyncError(
                f"CardDAV PROPFIND fehlgeschlagen: {exc}"
            ) from exc

        if resp.status_code not in (200, 207):
            raise CardDAVSyncError(
                f"CardDAV PROPFIND lieferte HTTP {resp.status_code}"
            )

        try:
            root = safe_fromstring(resp.text)
        except (ET.ParseError, DefusedXmlException) as exc:
            # DefusedXmlException = gehaertete Abwehr (EntitiesForbidden/
            # DTDForbidden); ParseError = kaputtes XML. Beides darf NICHT als
            # leeres Adressbuch durchgehen -> abbrechen.
            raise CardDAVSyncError(
                f"CardDAV-Antwort nicht sicher parsebar: {exc}"
            ) from exc

        hrefs = []
        for response in root.findall(f"{_DAV}response"):
            href_el = response.find(f"{_DAV}href")
            if href_el is None or not href_el.text:
                continue
            href = href_el.text
            if href.endswith("/"):
                continue  # Sammlung (das Adressbuch selbst)
            if href.endswith(".vcf") or self._is_vcard_type(response):
                hrefs.append(href)
                continue
            logger.warning(
                "CardDAV-Listing: Eintrag %s ist weder Sammlung noch vCard -- "
                "Listing gilt als unvollständig",
                href.rsplit("/", 1)[-1],
            )
            if unknown is not None:
                unknown.append(href)
        return hrefs

    @staticmethod
    def _is_vcard_type(response: ET.Element) -> bool:
        """getcontenttype des PROPFIND-Eintrags beginnt mit ``text/vcard``."""
        for ctype in response.iter(f"{_DAV}getcontenttype"):
            if (ctype.text or "").strip().lower().startswith("text/vcard"):
                return True
        return False

    def _find_vcard_href(self, vcard_uid: str) -> str | None:
        """Sucht die Adresse (href) der vCard anhand ihrer UID.

        Lädt alle hrefs und vergleicht mit der bekannten UID.
        Optimierung: UID ist oft der Dateiname.

        Ersatz-UIDs ``href:<Dateiname>`` (vCard ohne UID) werden NUR über den
        Dateinamen gesucht -- der Inhalt hat ja keine UID.
        """
        hrefs = self._list_card_hrefs()
        if vcard_uid.startswith(_FILENAME_UID_PREFIX):
            wanted = vcard_uid[len(_FILENAME_UID_PREFIX):]
            for href in hrefs:
                if self._href_filename(href) == wanted:
                    return href
            return None

        # Schneller Versuch: UID als Dateiname
        # Nextcloud nutzt oft {UID}.vcf, der Import (NC 35) die reine UUID.
        for href in hrefs:
            if self._href_filename(href) == vcard_uid:
                return href

        # Langsamer Fallback: Jede vCard laden und UID vergleichen
        for href in hrefs:
            try:
                url = self._href_to_url(href)
                resp = httpx.get(
                    url,
                    auth=self._auth,
                    headers=with_user_agent(),
                    timeout=10.0,
                )
            except httpx.HTTPError as exc:
                # Phase 104 (S3): ein transienter Fetch-Fehler ist NICHT von
                # "href existiert nicht mehr" unterscheidbar. Still ueberspringen
                # wuerde am Ende None liefern -> _update_existing_vcard legt
                # faelschlich eine neue vCard an (Duplikat). Daher abbrechen.
                raise CardDAVSyncError(
                    f"vCard-Fetch fuer {href} fehlgeschlagen: {exc}"
                ) from exc
            # Phase 104 (Codex PR #322 P1): httpx.get wirft NICHT bei 5xx/429/
            # Auth -- nur echtes "weg" (404/410) zaehlt als "nicht in diesem
            # href". Andere Nicht-200 (5xx/429/401/403/Proxy) sind transiente
            # Fehler und duerfen NICHT als "nicht gefunden" durchgehen (sonst
            # Duplikat) -> fail-closed.
            if resp.status_code in (404, 410):
                continue
            if resp.status_code != 200:
                raise CardDAVSyncError(
                    f"vCard-Fetch {href} lieferte HTTP {resp.status_code}"
                )
            # Exakter Vergleich der geparsten UID -- ein Teilstring-Test fand
            # für "abc" auch "abc-long" (Codex PR #456 P1).
            if self.uid_of(resp.text) == vcard_uid:
                return href

        return None

    def _href_to_url(self, href: str) -> str:
        """Konvertiert einen relativen href in eine absolute URL."""
        url = (self._url or "").rstrip("/")
        if href.startswith("http"):
            return href
        return f"{url}{href}"
