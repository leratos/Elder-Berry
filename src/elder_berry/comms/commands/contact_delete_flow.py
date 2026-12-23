"""ContactDeleteFlow -- Kontakt löschen mit Rückfrage (F17 E2, elder-berry#1906).

Ablauf, aufgebaut wie :class:`ContactUpdateFlow`:

1. :meth:`propose` schreibt nichts. Kontakte mit vcard_uid: vCard aus
   Nextcloud laden (href, ETag, Text) und eine Frage mit Merkmalen zum
   Wiedererkennen stellen. Nextcloud nicht verbunden, nicht erreichbar oder
   UID mehrdeutig: Absage. Ein rein lokales Löschen wird dann NICHT
   angeboten, der nächste Sync holt den Kontakt sonst zurück (B1).
2. :meth:`confirm` (nach "ja") unter :func:`exclusive_sync`:
   Sicherungskopie (E3) -> DELETE mit If-Match -> erst dann lokal löschen,
   über user_id UND vcard_uid. Scheitert die Sicherung, wird nichts
   gelöscht. Sync belegt -> Bestätigung bleibt offen.

contact_delete steht NICHT in SAFE_PROPOSABLE_COMMANDS. Kein Pfad löscht
ohne diese Bestätigung -- egal ob getippt, vom LLM oder per Listen-Pick.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, Protocol

from elder_berry.comms.commands.base import CommandResult
from elder_berry.tools.deleted_contact_archive import (
    RETENTION_DAYS,
    DeletedContactArchive,
    DeletedContactArchiveError,
)

if TYPE_CHECKING:
    from elder_berry.tools.carddav_sync import CardDAVSyncClient
    from elder_berry.tools.contact_store import Contact, ContactStore

logger = logging.getLogger(__name__)

COMMAND = "contact_delete"
ACTION_TYPE = "contact_delete"

MODE_NEXTCLOUD = "nextcloud"
MODE_NC_GONE = "nc_gone"
MODE_LOCAL = "local"

_CITY_RE = re.compile(r"\b\d{4,5}\s+([^,]+)")

_NOTHING = "Ich habe nichts gelöscht."


class DescribableContact(Protocol):
    """Merkmale für :meth:`ContactDeleteFlow.describe` (Kontakt oder Kopie)."""

    @property
    def name(self) -> str:
        """Anzeigename."""
    @property
    def role(self) -> str:
        """Rolle, leer wenn keine."""
    @property
    def phone(self) -> str:
        """Erste Telefonnummer, leer wenn keine."""
    @property
    def address(self) -> str:
        """Freitext-Adresse mit PLZ und Ort."""


def restore_hint(name: str) -> str:
    """Zweite Zeile jeder Erfolgsmeldung (F20 E6)."""
    return (
        f"\nZurückholen geht {RETENTION_DAYS} Tage lang mit "
        f"'kontakt wiederherstellen {name}'."
    )


class ContactDeleteFlow:
    """Plant und führt genau eine bestätigte Kontaktlöschung aus."""

    def __init__(
        self,
        contact_store: ContactStore,
        user_id: str,
        carddav_sync: CardDAVSyncClient | None,
        archive: DeletedContactArchive | None = None,
    ) -> None:
        self._store = contact_store
        self._user_id = user_id
        self._carddav = carddav_sync
        if archive is None:
            from elder_berry.tools.carddav_sync import CardDAVSyncClient

            archive = DeletedContactArchive.for_store(
                contact_store, CardDAVSyncClient.contact_to_vcard
            )
        self._archive = archive

    # ── Schritt 1: Rückfrage ──────────────────────────────────────────

    def propose(self, contact: Contact) -> CommandResult:
        """Rückfrage erzeugen; schreibt nichts."""
        label = self.describe(contact)
        if not contact.vcard_uid:
            return self._question(
                contact, f"🗑️ {label} gibt es nur bei mir. Löschen? (ja/nein)",
                {"mode": MODE_LOCAL},
            )
        from elder_berry.tools.carddav_sync import CardDAVSyncError

        if self._carddav is None:
            return self._needs_input(
                f"{contact.name} liegt in Nextcloud, aber Nextcloud ist nicht "
                f"verbunden. {_NOTHING}"
            )
        try:
            fetched = self._carddav.fetch_vcard(contact.vcard_uid)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt löschen %s: vCard laden fehlgeschlagen: %s", contact.name, exc)
            return CommandResult(
                command=COMMAND,
                success=False,
                text=f"Nextcloud gerade nicht erreichbar ({exc}). {_NOTHING}",
            )
        if fetched is None:
            return self._question(
                contact,
                f"🗑️ In Nextcloud gibt es {contact.name} nicht mehr. Auch bei mir "
                "löschen? (ja/nein)",
                {"mode": MODE_NC_GONE},
            )
        return self._question(
            contact,
            f"🗑️ {label}. In Nextcloud und bei mir löschen? (ja/nein)",
            {
                "mode": MODE_NEXTCLOUD,
                "href": fetched.href,
                "etag": fetched.etag,
                "vcard": fetched.text,
            },
        )

    @staticmethod
    def describe(contact: DescribableContact) -> str:
        """Name plus Merkmale zum Wiedererkennen (Rolle, Telefon, Ort)."""
        features: list[str] = []
        if contact.role:
            features.append(contact.role)
        if contact.phone:
            features.append(contact.phone)
        city = _CITY_RE.search(contact.address or "")
        if city:
            features.append(city.group(1).strip())
        return f"{contact.name} – {', '.join(features)}" if features else contact.name

    def _question(
        self, contact: Contact, text: str, extra: dict[str, Any]
    ) -> CommandResult:
        return CommandResult(
            command=COMMAND,
            success=True,
            text=text,
            pending_confirmation=True,
            pending_data={
                "action_type": ACTION_TYPE,
                "contact_id": contact.id,
                "name": contact.name,
                "vcard_uid": contact.vcard_uid,
                **extra,
            },
        )

    # ── Schritt 2: Ausführung nach "ja" ────────────────────────────────

    def confirm(self, data: dict[str, Any]) -> CommandResult:
        """Bestätigte Löschung ausführen.

        Returns:
            Ergebnis. ``pending_confirmation=True`` heißt: Bestätigung bleibt
            offen (Sync belegt), der Aufrufer darf sie NICHT verbrauchen.
        """
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy, exclusive_sync

        try:
            with exclusive_sync("kontakt löschen"):
                mode = data.get("mode")
                if mode == MODE_LOCAL:
                    return self._confirm_local(data)
                if mode == MODE_NC_GONE:
                    return self._confirm_nc_gone(data)
                return self._confirm_nextcloud(data)
        except CardDAVSyncBusy:
            return CommandResult(
                command=COMMAND,
                success=False,
                text="Der Kontakt-Sync läuft gerade, bitte gleich nochmal 'ja'.",
                kind="needs_input",
                pending_confirmation=True,
                pending_data=dict(data),
            )

    def _confirm_local(self, data: dict[str, Any]) -> CommandResult:
        name = str(data.get("name", "?"))
        current = self._store.get_for_user(self._user_id, int(data["contact_id"]))
        if current is None:
            return self._fail(f"{name} gibt es nicht mehr. {_NOTHING}")
        if current.vcard_uid:
            # Seit der Frage mit Nextcloud verbunden (z.B. Briefing-Sync).
            return self._needs_input(
                f"{current.name} ist inzwischen mit Nextcloud verbunden. "
                f"{_NOTHING} Bitte noch einmal löschen, dann frage ich neu."
            )
        if (failed := self._backup(current.id, contact=current)) is not None:
            return failed
        if not self._store.delete_local_only(self._user_id, current.id):
            return self._needs_input(
                f"{current.name} hat sich inzwischen geändert. {_NOTHING} "
                "Bitte noch einmal."
            )
        logger.info("Kontakt löschen %s: nur lokal gelöscht", current.name)
        return CommandResult(
            command=COMMAND,
            success=True,
            text=f"🗑️ {current.name} gelöscht (nur bei mir)." + restore_hint(current.name),
        )

    def _confirm_nc_gone(self, data: dict[str, Any]) -> CommandResult:
        from elder_berry.tools.carddav_sync import CardDAVSyncError

        name = str(data.get("name", "?"))
        uid = str(data.get("vcard_uid", ""))
        current = self._store.get_for_user(self._user_id, int(data["contact_id"]))
        if current is None:
            return self._fail(f"{name} gibt es nicht mehr. {_NOTHING}")
        if current.vcard_uid != uid:
            return self._needs_input(
                f"{current.name} wurde inzwischen neu zugeordnet. {_NOTHING} "
                "Bitte noch einmal."
            )
        if self._carddav is None:
            return self._fail(f"Nextcloud ist nicht verbunden. {_NOTHING}")
        try:
            back = self._carddav.fetch_vcard(uid)
        except CardDAVSyncError as exc:
            return self._fail(f"Nextcloud gerade nicht erreichbar ({exc}). {_NOTHING}")
        if back is not None:
            return self._needs_input(
                f"{name} ist inzwischen wieder in Nextcloud. {_NOTHING} Bitte noch einmal."
            )
        if (failed := self._backup(current.id, contact=current)) is not None:
            return failed
        return self._delete_local(name, uid, "🗑️ {name} bei mir gelöscht (in Nextcloud war der Kontakt schon weg).")

    def _confirm_nextcloud(self, data: dict[str, Any]) -> CommandResult:
        from elder_berry.tools.carddav_sync import CardDAVSyncError, CardDAVWriteUncertain

        name = str(data.get("name", "?"))
        uid = str(data.get("vcard_uid", ""))
        if self._carddav is None:
            return self._fail(f"Nextcloud ist nicht verbunden. {_NOTHING}")
        if (failed := self._backup(int(data["contact_id"]), text=str(data["vcard"]))) is not None:
            return failed
        href = str(data["href"])
        try:
            status = self._carddav.delete_vcard_if_match(href, str(data["etag"]))
        except CardDAVWriteUncertain as exc:
            return self._reconcile_uncertain(name, uid, href, exc)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt löschen %s: DELETE fehlgeschlagen: %s", name, exc)
            return self._fail(f"Löschen hat nicht geklappt ({exc}). {_NOTHING}")
        if 200 <= status < 300:
            logger.info("Kontakt löschen %s: in Nextcloud gelöscht (HTTP %d)", name, status)
            return self._delete_local(name, uid, "🗑️ {name} gelöscht (Nextcloud und lokal).")
        if status in (404, 410):
            logger.info("Kontakt löschen %s: in Nextcloud schon weg (HTTP %d)", name, status)
            return self._delete_local(
                name, uid, "🗑️ {name} war in Nextcloud schon weg, bei mir gelöscht."
            )
        if status == 412:
            logger.warning("Kontakt löschen %s: 412, inzwischen in NC geändert", name)
            return self._needs_input(
                f"🗑️ {name} wurde inzwischen in Nextcloud geändert. {_NOTHING} "
                "Bitte noch einmal."
            )
        logger.warning("Kontakt löschen %s: DELETE abgelehnt, HTTP %d", name, status)
        return self._fail(f"Nextcloud hat das Löschen abgelehnt (HTTP {status}). {_NOTHING}")

    def _reconcile_uncertain(
        self, name: str, uid: str, href: str, exc: Exception
    ) -> CommandResult:
        """DELETE-Antwort verloren: nachsehen statt raten."""
        from elder_berry.tools.carddav_sync import CardDAVSyncError

        assert self._carddav is not None
        logger.warning("Kontakt löschen %s: Ergebnis unklar (%s), gleiche ab", name, exc)
        try:
            current = self._carddav.get_vcard(href)
        except CardDAVSyncError as check_exc:
            logger.warning("Kontakt löschen %s: Abgleich unmöglich: %s", name, check_exc)
        else:
            if current is None:
                return self._delete_local(name, uid, "🗑️ {name} gelöscht (Nextcloud und lokal).")
        return self._fail(
            f"{name}: Ob in Nextcloud gelöscht wurde, ist unklar (Antwort fehlt). "
            "Bitte in Nextcloud prüfen -- bei mir habe ich nichts gelöscht."
        )

    def _delete_local(self, name: str, uid: str, success_text: str) -> CommandResult:
        """Lokal löschen, nachdem Nextcloud erledigt ist -- ehrlich melden."""
        try:
            deleted = self._store.delete_by_vcard_uid(self._user_id, uid)
        except Exception as exc:  # noqa: BLE001 -- sqlite-Fehler ehrlich melden
            logger.error("Kontakt löschen %s: lokal gescheitert: %s", name, exc)
            deleted = False
        if not deleted:
            return CommandResult(
                command=COMMAND,
                success=True,
                text=(
                    f"🗑️ {name} ist in Nextcloud gelöscht, bei mir konnte ich den Kontakt "
                    "nicht entfernen. Der nächste Sync räumt das auf."
                ),
            )
        return CommandResult(
            command=COMMAND,
            success=True,
            text=success_text.format(name=name) + restore_hint(name),
        )

    def _backup(
        self, contact_id: int, *, text: str | None = None, contact: Contact | None = None
    ) -> CommandResult | None:
        """Sicherungskopie schreiben; bei Fehler das Absage-Ergebnis."""
        if self._archive is None:
            return self._fail(f"Keine Sicherungskopie möglich. {_NOTHING}")
        try:
            if text is not None:
                self._archive.save(contact_id, text)
            else:
                assert contact is not None
                self._archive.save_contact(contact)
        except DeletedContactArchiveError as exc:
            logger.error("Kontakt löschen id %d: %s", contact_id, exc)
            return self._fail(f"Sicherungskopie ging nicht ({exc}). {_NOTHING}")
        return None

    @staticmethod
    def _fail(text: str) -> CommandResult:
        return CommandResult(command=COMMAND, success=False, text=text)

    @staticmethod
    def _needs_input(text: str) -> CommandResult:
        return CommandResult(command=COMMAND, success=False, text=text, kind="needs_input")
