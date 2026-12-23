"""ContactDeletionReconciler – Lösch-Abgleich beim Pull (F17 E4).

In Nextcloud gelöschte Kontakte werden beim nächsten Sync auch lokal
entfernt -- mit Schutz gegen Massenlöschung (elder-berry#1906 E4).

Ein lokaler Kontakt ist Löschkandidat, wenn ALLES gilt:

- Er hat eine vcard_uid, und diese fehlt im Listing. Die NC-UIDs werden VOR
  ``_apply_pulled`` eingesammelt (:meth:`RemoteSnapshot.of`), weil dieses
  ``vcard_uid`` aus den Daten entfernt (B7).
- Das Listing ist vollständig (keine fehlgeschlagenen GETs) und enthält
  mindestens eine vCard (B3: ein leeres, aber valides Listing würde sonst
  alles löschen).
- Sein Name kommt in den gepullten Daten nicht vor (ohne Groß-/Klein-
  schreibung). Das schützt Kontakte, deren Umhängen gescheitert ist.

Rein lokale Kontakte ohne vcard_uid sind nie Kandidaten.

Bremse: Mehr als :data:`MAX_AUTO_DELETIONS` Kandidaten -> nichts entfernen,
nur melden (``SyncResult.pending_deletions``). Erst eine Bestätigung mit
frischem Listing entfernt -- und nur Kandidaten aus der bestätigten Menge.
Vor jedem Entfernen eine Sicherungskopie (E3); scheitert sie, bleibt der
Kontakt.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from elder_berry.tools.deleted_contact_archive import DeletedContactArchiveError

if TYPE_CHECKING:
    from elder_berry.tools.contact_store import Contact, ContactStore
    from elder_berry.tools.deleted_contact_archive import DeletedContactArchive

logger = logging.getLogger(__name__)

#: V-2 (elder-berry#1909): Bremse ab MEHR als 5 fehlenden Kontakten.
MAX_AUTO_DELETIONS = 5


class DeletionResult(Protocol):
    """Was der Abgleich fortschreibt (erfüllt von ``SyncResult``).

    Protocol statt Import von carddav_sync: kein Importzyklus (CodeQL
    py/unsafe-cyclic-import, PR #461).
    """

    deleted: int
    deleted_names: list[str]
    pending_deletions: list[tuple[str, str]]
    empty_listing: bool
    errors: list[str]


@dataclass(frozen=True)
class RemoteSnapshot:
    """Was das Nextcloud-Listing enthielt -- vor ``_apply_pulled`` erfasst."""

    uids: frozenset[str]
    names: frozenset[str]
    complete: bool
    count: int

    @classmethod
    def of(
        cls, remote_data: list[dict[str, Any]], failed_hrefs: Collection[str]
    ) -> RemoteSnapshot:
        return cls(
            uids=frozenset(str(d["vcard_uid"]) for d in remote_data if d.get("vcard_uid")),
            names=frozenset(
                str(d["name"]).strip().casefold() for d in remote_data if d.get("name")
            ),
            complete=not failed_hrefs,
            count=len(remote_data),
        )


class ContactDeletionReconciler:
    """Entfernt lokal, was in Nextcloud fehlt -- gebremst und gesichert."""

    def __init__(
        self,
        contact_store: ContactStore,
        user_id: str,
        archive: DeletedContactArchive | None,
    ) -> None:
        self._store = contact_store
        self._user_id = user_id
        self._archive = archive

    def candidates(self, snapshot: RemoteSnapshot) -> list[Contact]:
        """Lokale Kontakte, die nach den Regeln oben in NC gelöscht sind."""
        if not snapshot.complete or snapshot.count == 0:
            return []
        return [
            c
            for c in self._store.list_all(self._user_id, limit=None)
            if c.vcard_uid
            and c.vcard_uid not in snapshot.uids
            and c.name.strip().casefold() not in snapshot.names
        ]

    def apply(
        self,
        snapshot: RemoteSnapshot,
        result: DeletionResult,
        confirmed_uids: Collection[str] | None = None,
    ) -> None:
        """Abgleich ausführen und ``result`` fortschreiben.

        Args:
            confirmed_uids: Bestätigte UID-Menge (nach der Bremse). Dann
                ohne Bremse, aber nur Kandidaten aus dieser Menge.
        """
        if not snapshot.complete:
            return
        if snapshot.count == 0:
            if any(c.vcard_uid for c in self._store.list_all(self._user_id, limit=None)):
                logger.warning(
                    "Lösch-Abgleich: Nextcloud liefert ein leeres Adressbuch -- "
                    "lokal nichts entfernt"
                )
                result.empty_listing = True
            return
        found = self.candidates(snapshot)
        if confirmed_uids is not None:
            confirmed = set(confirmed_uids)
            found = [c for c in found if c.vcard_uid in confirmed]
        elif len(found) > MAX_AUTO_DELETIONS:
            logger.warning(
                "Lösch-Abgleich: %d Kontakte fehlen in Nextcloud (Grenze %d) -- "
                "lokal nichts entfernt, Rückfrage nötig",
                len(found),
                MAX_AUTO_DELETIONS,
            )
            result.pending_deletions = [(c.vcard_uid, c.name) for c in found]
            return
        for contact in found:
            self._remove(contact, result)

    def _remove(self, contact: Contact, result: DeletionResult) -> None:
        if self._archive is None:
            result.errors.append(
                f"Entfernen {contact.name}: keine Sicherungskopie möglich, nicht entfernt"
            )
            return
        try:
            self._archive.save_contact(contact)
        except DeletedContactArchiveError as exc:
            logger.warning("Lösch-Abgleich %s: %s -- nicht entfernt", contact.name, exc)
            result.errors.append(f"Entfernen {contact.name}: {exc}, nicht entfernt")
            return
        if self._store.delete_by_vcard_uid(self._user_id, contact.vcard_uid):
            logger.info(
                "Lösch-Abgleich: %s (UID %s) fehlt in Nextcloud, lokal entfernt",
                contact.name,
                contact.vcard_uid,
            )
            result.deleted += 1
            result.deleted_names.append(contact.name)
