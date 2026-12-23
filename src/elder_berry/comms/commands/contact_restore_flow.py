"""ContactRestoreFlow -- gelöschten Kontakt zurückholen (F20, elder-berry#1945).

Ablauf wie :class:`ContactDeleteFlow`:

1. :meth:`select` / :meth:`propose` schreiben nichts: Liste der
   Sicherungskopien oder eine Rückfrage. ``pending_data`` trägt nur den key.
2. :meth:`confirm` (nach "ja") unter :func:`exclusive_sync`: Kopie neu laden
   -> lokal prüfen -> UID in Nextcloud prüfen -> PUT als Neuanlage -> Karte
   zurücklesen und lokal nachziehen.

Ein bestehender Kontakt wird nie überschrieben (X-1, #1952). Die Kopie bleibt
bis zum Ablauf liegen, auch nach dem Wiederherstellen.

Die Kopien tragen keine user_id (B8): Der Ordner gilt für den einen Nutzer
(default_user_id) dieser Installation.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from elder_berry.comms.commands.base import CommandResult
from elder_berry.comms.commands.contact_delete_flow import ContactDeleteFlow
from elder_berry.tools.deleted_contact_archive import (
    RETENTION_DAYS,
    DeletedContactArchive,
)

if TYPE_CHECKING:
    from elder_berry.comms.commands.contact_restore_patterns import RestoreTarget
    from elder_berry.tools.archived_contact import ArchivedContact
    from elder_berry.tools.carddav_sync import CardDAVSyncClient
    from elder_berry.tools.contact_store import Contact, ContactStore

logger = logging.getLogger(__name__)

COMMAND = "contact_restore"
ACTION_TYPE = "contact_restore"

#: So viele Kopien zeigt die Liste höchstens.
MAX_LISTED = 20

_KEPT = f"Ich hebe gelöschte Kontakte {RETENTION_DAYS} Tage auf."
_UNCHANGED = "Ich habe nichts geändert."
_BACKUP_KEPT = "Die Sicherung ist noch da."


def _fold(name: str) -> str:
    return " ".join(name.split()).casefold()


class ContactRestoreFlow:
    """Wählt eine Sicherungskopie aus und stellt sie nach "ja" wieder her."""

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
        self._archive = archive or DeletedContactArchive.for_store(contact_store)

    # ── Auswahl (E3) ──────────────────────────────────────────────────

    def select(self, target: RestoreTarget) -> CommandResult:
        """Liste oder Rückfrage; schreibt nichts."""
        if self._archive is None:
            return self._fail("Ich komme nicht an die Sicherungskopien.")
        if target.key:
            entry = self._archive.load(target.key)
            if entry is None:
                return self._fail(f"Diese Sicherung gibt es nicht mehr. {_KEPT}")
            return self.propose(entry)
        if target.name:
            return self._select_by_name(self._archive, target.name)
        entries = self._without_existing(self._archive.list_entries())
        if not entries:
            return CommandResult(
                command=COMMAND,
                success=True,
                text=f"Es gibt keine gelöschten Kontakte zum Zurückholen. {_KEPT}",
            )
        return self._list(entries, "bitte mit Namen fragen.")

    def _select_by_name(self, archive: DeletedContactArchive, name: str) -> CommandResult:
        wanted = _fold(name)
        for contact in self._contacts():
            if _fold(contact.name) == wanted:
                return self._exists(contact.name)
        entries = archive.list_entries()
        exact = [e for e in entries if _fold(e.name) == wanted]
        if len(exact) == 1:
            return self.propose(exact[0])
        hits = exact or [e for e in entries if wanted in _fold(e.name)]
        if not hits:
            return self._needs_input(f"Keine Sicherung zu '{name}' gefunden. {_KEPT}")
        missing = self._without_existing(hits)
        if not missing:
            existing = self._existing(hits[0])
            return self._exists(existing.name if existing else hits[0].name)
        return self._list(missing, "bitte genauer fragen.")

    def _list(self, entries: list[ArchivedContact], more_hint: str) -> CommandResult:
        shown = entries[:MAX_LISTED]
        lines = [f"🗂️ Gelöschte Kontakte ({RETENTION_DAYS} Tage):"]
        items: list[dict[str, Any]] = []
        for number, entry in enumerate(shown, start=1):
            photo = ", mit Foto" if entry.has_photo else ""
            lines.append(f"  {number}. {entry.name}, {self._when(entry)}{photo}")
            items.append(
                {
                    "id": entry.contact_id,
                    "name": entry.name,
                    "command": f"kontakt wiederherstellen @{entry.key}",
                    "command_name": COMMAND,
                    # Getippter Name wird VOR dem LLM aufgelöst; heißen
                    # mehrere gleich, fragt die Bridge nach der Nummer.
                    "pick_words": [entry.name.strip(".!?").lower()],
                }
            )
        if len(entries) > MAX_LISTED:
            lines.append(f"… und {len(entries) - MAX_LISTED} weitere, {more_hint}")
        lines.append("Welchen zurückholen? Nummer.")
        return CommandResult(
            command=COMMAND,
            success=True,
            text="\n".join(lines),
            list_items=items,
            list_type="contact_pick",
        )

    # ── Rückfrage (E4) ────────────────────────────────────────────────

    def propose(self, entry: ArchivedContact) -> CommandResult:
        """Rückfrage zu genau einer Kopie; schreibt nichts."""
        if (existing := self._existing(entry)) is not None:
            return self._exists(existing.name)
        if self._carddav is None:
            return self._needs_input(
                f"Nextcloud ist nicht verbunden, {entry.name} kann ich gerade nicht "
                f"zurückholen. {_BACKUP_KEPT}"
            )
        photo = "mit Foto" if entry.has_photo else "ohne Foto"
        return CommandResult(
            command=COMMAND,
            success=True,
            text=(
                f"🗂️ {ContactDeleteFlow.describe(entry)}, gelöscht am "
                f"{self._when(entry)}, {photo}. In Nextcloud und bei mir "
                "wiederherstellen? (ja/nein)"
            ),
            pending_confirmation=True,
            pending_data={"action_type": ACTION_TYPE, "key": entry.key, "name": entry.name},
        )

    # ── Ausführung nach "ja" ──────────────────────────────────────────

    def confirm(self, data: dict[str, Any]) -> CommandResult:
        """Bestätigtes Wiederherstellen ausführen.

        Returns:
            Ergebnis. ``pending_confirmation=True`` heißt: Bestätigung bleibt
            offen (Sync belegt), der Aufrufer darf sie NICHT verbrauchen.
        """
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy, exclusive_sync

        try:
            with exclusive_sync("kontakt wiederherstellen"):
                return self._restore(str(data.get("key", "")), str(data.get("name", "?")))
        except CardDAVSyncBusy:
            return CommandResult(
                command=COMMAND,
                success=False,
                text="Der Kontakt-Sync läuft gerade, bitte gleich nochmal 'ja'.",
                kind="needs_input",
                pending_confirmation=True,
                pending_data=dict(data),
            )

    def _restore(self, key: str, name: str) -> CommandResult:
        from elder_berry.tools.carddav_sync import CardDAVSyncError, CardDAVWriteUncertain

        entry = self._archive.load(key) if self._archive is not None else None
        if entry is None:
            return self._fail(f"Die Sicherung von {name} gibt es nicht mehr. {_UNCHANGED}")
        if (existing := self._existing(entry)) is not None:
            return self._exists(existing.name)
        if self._carddav is None:
            return self._fail(f"Nextcloud ist nicht verbunden. {_UNCHANGED} {_BACKUP_KEPT}")
        uid = entry.restore_uid
        try:
            in_nextcloud = self._carddav.fetch_vcard(uid)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt wiederherstellen %s: Prüfung gescheitert: %s", key, exc)
            return self._fail(
                f"Ich konnte in Nextcloud nicht nachsehen ({exc}). {_UNCHANGED} {_BACKUP_KEPT}"
            )
        if in_nextcloud is not None:
            return self._already_in_nextcloud(entry)
        try:
            href, status = self._carddav.create_vcard(entry.restore_text, uid)
        except CardDAVWriteUncertain as exc:
            logger.warning("Kontakt wiederherstellen %s: Ergebnis unklar: %s", key, exc)
            return self._reconcile_uncertain(entry)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt wiederherstellen %s: PUT gescheitert: %s", key, exc)
            return self._fail(
                f"Wiederherstellen hat nicht geklappt ({exc}). {_BACKUP_KEPT}"
            )
        if 200 <= status < 300:
            logger.info("Kontakt wiederherstellen %s: angelegt (HTTP %d)", key, status)
            return self._refresh(entry, href)
        logger.warning("Kontakt wiederherstellen %s: abgelehnt, HTTP %d", key, status)
        if status in (409, 412):
            return self._already_in_nextcloud(entry)
        if status == 403:
            return self._fail(
                "Nextcloud hat das Wiederherstellen abgelehnt (HTTP 403), vermutlich "
                f"die Firewall. {_BACKUP_KEPT}"
            )
        return self._fail(
            f"Nextcloud hat das Wiederherstellen abgelehnt (HTTP {status}). {_BACKUP_KEPT}"
        )

    def _reconcile_uncertain(self, entry: ArchivedContact) -> CommandResult:
        """PUT-Antwort verloren: nachsehen statt raten."""
        from elder_berry.tools.carddav_sync import CardDAVSyncError

        assert self._carddav is not None
        uid = entry.restore_uid
        href = self._carddav.restored_href(uid)
        try:
            card = self._carddav.get_vcard(href)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt wiederherstellen %s: Abgleich unmöglich: %s", entry.key, exc)
        else:
            if card is None:
                return self._fail(f"Wiederherstellen hat nicht geklappt. {_BACKUP_KEPT}")
            if self._carddav.uid_of(card.text) == uid:
                return self._refresh(entry, href)
        return self._fail(
            f"{entry.name}: Ob das Wiederherstellen geklappt hat, ist unklar, bitte in "
            f"Nextcloud prüfen. {_BACKUP_KEPT}"
        )

    def _refresh(self, entry: ArchivedContact, href: str) -> CommandResult:
        """Gespeicherte Karte zurücklesen (B5) und lokal nachziehen."""
        assert self._carddav is not None
        try:
            card = self._carddav.get_vcard(href)
            if card is None:
                raise LookupError("Karte nach dem Speichern nicht gefunden")
            result = self._carddav.refresh_local(
                self._store, self._user_id, href, card.text
            )
            if result.errors or not (result.pulled or result.updated):
                raise LookupError("lokal nicht übernommen")
        except Exception as exc:  # noqa: BLE001 -- NC ist geschrieben, Rest ehrlich melden
            logger.warning(
                "Kontakt wiederherstellen %s: lokales Nachziehen gescheitert: %s",
                entry.key,
                exc,
            )
            return CommandResult(
                command=COMMAND,
                success=True,
                text=(
                    f"🗂️ {entry.name} ist wieder in Nextcloud, bei mir holt es der "
                    "nächste Sync."
                ),
            )
        return CommandResult(
            command=COMMAND,
            success=True,
            text=f"🗂️ {entry.name} ist wieder da (Nextcloud und lokal).",
        )

    # ── Hilfen ────────────────────────────────────────────────────────

    def _contacts(self) -> list[Contact]:
        return self._store.list_all(self._user_id, limit=None)

    def _existing(self, entry: ArchivedContact) -> Contact | None:
        """Lokaler Kontakt mit gleicher UID oder gleichem Namen."""
        for contact in self._contacts():
            if contact.vcard_uid == entry.restore_uid or _fold(contact.name) == _fold(
                entry.name
            ):
                return contact
        return None

    def _without_existing(self, entries: list[ArchivedContact]) -> list[ArchivedContact]:
        contacts = self._contacts()
        uids = {c.vcard_uid for c in contacts if c.vcard_uid}
        names = {_fold(c.name) for c in contacts}
        return [
            e for e in entries if e.restore_uid not in uids and _fold(e.name) not in names
        ]

    @staticmethod
    def _when(entry: ArchivedContact) -> str:
        return entry.deleted_at.astimezone().strftime("%d.%m. %H:%M")

    @classmethod
    def _exists(cls, name: str) -> CommandResult:
        return cls._needs_input(f"📇 {name} gibt es schon, ich habe nichts geändert.")

    @classmethod
    def _already_in_nextcloud(cls, entry: ArchivedContact) -> CommandResult:
        return cls._needs_input(
            f"📇 {entry.name} ist schon in Nextcloud, ich habe nichts geändert. Mit "
            "'kontakte sync' hole ich den Kontakt."
        )

    @staticmethod
    def _fail(text: str) -> CommandResult:
        return CommandResult(command=COMMAND, success=False, text=text)

    @staticmethod
    def _needs_input(text: str) -> CommandResult:
        return CommandResult(command=COMMAND, success=False, text=text, kind="needs_input")
