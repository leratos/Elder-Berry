"""ContactUpdateFlow -- Kontakt ändern mit Vorher/Nachher-Bestätigung (F16).

Ablauf (#1790 E4/E5, Nachtrag #1822):
1. :meth:`propose`: vCard aus Nextcloud laden (GET + ETag) -- der Vorher-Wert
   kommt aus NC, nicht aus SQLite. Genau die Ziel-Eigenschaft patchen
   (:class:`VCardPatcher`). Ergebnis: ``PendingConfirmation`` mit
   Vorher/Nachher, href, ETag und fertiger vCard. Es wird NICHTS geschrieben.
2. :meth:`confirm` (nach "ja"): unter :func:`exclusive_sync` PUT mit
   ``If-Match`` = gemerktes ETag. 412 -> nichts gespeichert, ehrlich melden.
   Erfolg -> lokalen Kontakt aus genau dieser vCard über ``_apply_pulled``
   nachziehen. Erfolgstext erst danach.
   Sync belegt -> Bestätigung bleibt offen ("bitte gleich nochmal").

Kontakte ohne vcard_uid (rein lokal) werden nur lokal geändert, mit Hinweis.
Kein Pfad schreibt ohne Bestätigung -- egal ob getippt, vom LLM oder per
Listen-Pick ausgelöst. contact_update steht NICHT in SAFE_PROPOSABLE_COMMANDS.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from elder_berry.comms.commands.base import CommandResult
from elder_berry.tools.contact_change import (
    FORMALITY_FOERMLICH,
    FORMALITY_LOCKER,
    LOCAL_FIELDS,
    ContactChange,
    PatchPlan,
)
from elder_berry.tools.vcard_patcher import VCardPatcher, VCardPatchQuestion

if TYPE_CHECKING:
    from elder_berry.tools.carddav_sync import CardDAVSyncClient
    from elder_berry.tools.contact_store import Contact, ContactStore

logger = logging.getLogger(__name__)

COMMAND = "contact_update"
ACTION_TYPE = "contact_update"


class ContactUpdateFlow:
    """Plant und führt genau eine bestätigte Kontaktänderung aus."""

    def __init__(
        self,
        contact_store: ContactStore,
        user_id: str,
        carddav_sync: CardDAVSyncClient | None,
    ) -> None:
        self._store = contact_store
        self._user_id = user_id
        self._carddav = carddav_sync

    # ── Schritt 1: Vorschlag ──────────────────────────────────────────

    def propose(self, contact: Contact, change: ContactChange) -> CommandResult:
        """Vorher/Nachher-Frage erzeugen; schreibt nichts."""
        try:
            # Rolle/Anrede sind Elder-Berry-Felder: immer lokal, auch bei
            # Nextcloud-Kontakten -- der Sync überträgt sie danach.
            if contact.vcard_uid and change.field not in LOCAL_FIELDS:
                return self._propose_nextcloud(contact, change)
            return self._propose_local(contact, change)
        except VCardPatchQuestion as q:
            return self._needs_input(str(q))

    def _propose_nextcloud(self, contact: Contact, change: ContactChange) -> CommandResult:
        from elder_berry.tools.carddav_sync import CardDAVSyncError

        if self._carddav is None:
            return self._needs_input(
                f"{contact.name} liegt in Nextcloud, aber Nextcloud ist nicht "
                "verbunden. Ich habe nichts geändert."
            )
        try:
            fetched = self._carddav.fetch_vcard(contact.vcard_uid)
        except CardDAVSyncError as exc:
            logger.warning("Kontakt ändern %s: vCard laden fehlgeschlagen: %s", contact.name, exc)
            return CommandResult(
                command=COMMAND,
                success=False,
                text=f"Nextcloud gerade nicht erreichbar ({exc}). Ich habe nichts geändert.",
            )
        if fetched is None:
            return self._needs_input(
                f"{contact.name} gibt es in Nextcloud nicht mehr. Ich habe nichts geändert."
            )
        plan = VCardPatcher.plan(fetched.text, change, role=contact.role)
        if plan.unchanged:
            return self._needs_input(
                f"{contact.name} – {plan.label} ist schon {plan.after}."
            )
        return self._question(
            contact,
            plan,
            {
                "mode": "nextcloud",
                "href": fetched.href,
                "etag": fetched.etag,
                "new_vcard": plan.new_vcard,
                "take_notes": change.field == "note",
            },
        )

    def _propose_local(self, contact: Contact, change: ContactChange) -> CommandResult:
        plan, updates = self._local_plan(contact, change)
        if plan.unchanged:
            return self._needs_input(
                f"{contact.name} – {plan.label} ist schon {plan.after}."
            )
        synced = bool(contact.vcard_uid)
        return self._question(
            contact, plan, {"mode": "local", "updates": updates, "synced": synced}
        )

    def _question(
        self, contact: Contact, plan: PatchPlan, extra: dict[str, Any]
    ) -> CommandResult:
        if "\n" in plan.before or "\n" in plan.after:
            body = (
                f"📇 {contact.name} – {plan.label}\nVorher:\n{plan.before}\n"
                f"Nachher:\n{plan.after}"
            )
        else:
            body = f"📇 {contact.name} – {plan.label}: {plan.before} → {plan.after}"
        if extra["mode"] == "local" and extra.get("synced"):
            body += "\n(Wird lokal gespeichert und beim nächsten Sync nach Nextcloud übertragen.)"
        elif extra["mode"] == "local":
            body += "\n(Nur lokal gespeichert, dieser Kontakt ist nicht in Nextcloud.)"
        return CommandResult(
            command=COMMAND,
            success=True,
            text=f"{body}\nSpeichern? (ja/nein)",
            pending_confirmation=True,
            pending_data={
                "action_type": ACTION_TYPE,
                "contact_id": contact.id,
                "name": contact.name,
                "label": plan.label,
                "before": plan.before,
                "after": plan.after,
                **extra,
            },
        )

    # ── Schritt 2: Ausführung nach "ja" ────────────────────────────────

    def confirm(self, data: dict[str, Any]) -> CommandResult:
        """Bestätigte Änderung schreiben.

        Returns:
            Ergebnis. ``pending_confirmation=True`` heißt: Bestätigung bleibt
            offen (Sync belegt), der Aufrufer darf sie NICHT verbrauchen.
        """
        if data.get("mode") == "local":
            return self._confirm_local(data)
        return self._confirm_nextcloud(data)

    def _confirm_nextcloud(self, data: dict[str, Any]) -> CommandResult:
        from elder_berry.tools.carddav_sync import (
            CardDAVSyncBusy,
            CardDAVSyncError,
            exclusive_sync,
        )

        name = str(data.get("name", "?"))
        if self._carddav is None:
            return CommandResult(
                command=COMMAND, success=False, text="Nextcloud ist nicht verbunden."
            )
        refresh_failed = False
        try:
            with exclusive_sync("kontakt ändern"):
                status = self._carddav.put_vcard_if_match(
                    str(data["href"]), str(data["new_vcard"]), str(data["etag"])
                )
                if status in (200, 201, 204):
                    refreshed = self._carddav.refresh_local(
                        self._store,
                        self._user_id,
                        str(data["href"]),
                        str(data["new_vcard"]),
                        take_notes=bool(data.get("take_notes")),
                    )
                    refresh_failed = bool(refreshed.errors)
        except CardDAVSyncBusy:
            return CommandResult(
                command=COMMAND,
                success=False,
                text="Der Kontakt-Sync läuft gerade, bitte gleich nochmal 'ja'.",
                kind="needs_input",
                pending_confirmation=True,
                pending_data=dict(data),
            )
        except CardDAVSyncError as exc:
            logger.warning("Kontakt ändern %s: PUT fehlgeschlagen: %s", name, exc)
            return CommandResult(
                command=COMMAND,
                success=False,
                text=f"Speichern hat nicht geklappt ({exc}). Ich habe nichts geändert.",
            )
        if status == 412:
            logger.warning("Kontakt ändern %s: 412, inzwischen in NC geändert", name)
            return CommandResult(
                command=COMMAND,
                success=False,
                text=(
                    f"{name} wurde inzwischen in Nextcloud geändert. Ich habe "
                    "nichts gespeichert, bitte noch einmal."
                ),
                kind="needs_input",
            )
        if status not in (200, 201, 204):
            return CommandResult(
                command=COMMAND,
                success=False,
                text=(
                    f"Nextcloud hat das Speichern abgelehnt (HTTP {status}). "
                    "Ich habe nichts geändert."
                ),
            )
        logger.info("Kontakt ändern %s: %s gespeichert", name, data.get("label"))
        text = f"📇 Gespeichert: {name} – {data.get('label')}: {data.get('after')}"
        if refresh_failed:
            text += (
                "\n⚠️ In Nextcloud gespeichert, lokal noch nicht nachgezogen "
                "(beim nächsten Sync)."
            )
        return CommandResult(command=COMMAND, success=True, text=text)

    def _confirm_local(self, data: dict[str, Any]) -> CommandResult:
        contact = self._store.update(int(data["contact_id"]), **dict(data["updates"]))
        if contact is None:
            return CommandResult(
                command=COMMAND,
                success=False,
                text=f"{data.get('name')} gibt es nicht mehr. Nichts geändert.",
            )
        where = "" if data.get("synced") else " (nur lokal)"
        return CommandResult(
            command=COMMAND,
            success=True,
            text=(
                f"📇 Gespeichert{where}: {contact.name} – {data.get('label')}: "
                f"{data.get('after')}"
            ),
        )

    # ── rein lokaler Kontakt ───────────────────────────────────────────

    @classmethod
    def _local_plan(
        cls, contact: Contact, change: ContactChange
    ) -> tuple[PatchPlan, dict[str, str]]:
        """Vorher/Nachher und SQLite-Updates für einen Kontakt ohne vcard_uid."""
        label = change.label
        if change.field == "address":
            street, code, city = VCardPatcher.normalize_address(change.value)
            after = f"{street}, {code} {city}"
            return (
                PatchPlan(label, contact.address or "(keine)", after),
                {"address": after},
            )
        if change.field == "birthday":
            value = VCardPatcher.normalize_birthday(change.value)
            stored = value.replace("--", "0000-", 1) if value.startswith("--") else value
            return (
                PatchPlan(label, contact.birthday or "(keine)", stored),
                {"birthday": stored},
            )
        if change.field == "note":
            after = change.value.strip()
            return PatchPlan(label, contact.notes or "(keine)", after), {"notes": after}
        if change.field == "role":
            after = change.value.strip()
            return PatchPlan(label, contact.role or "(keine)", after), {"role": after}
        if change.field == "formality":
            after = cls.normalize_formality(change.value)
            return (
                PatchPlan(label, contact.formality or "(keine)", after),
                {"formality": after},
            )
        if change.field == "phone":
            value = VCardPatcher.normalize_phone(change.value)
            items = contact.get_phones_list()
            before, new_items = cls._local_multi(items, "number", change, value)
            return (
                PatchPlan(label, before, value if not change.add else f"{before} + {value}"),
                {"phones": json.dumps(new_items)},
            )
        value = VCardPatcher.normalize_email(change.value)
        items = contact.get_emails_list()
        before, new_items = cls._local_multi(items, "email", change, value)
        return (
            PatchPlan(label, before, value if not change.add else f"{before} + {value}"),
            {"emails": json.dumps(new_items)},
        )

    @staticmethod
    def normalize_formality(value: str) -> str:
        """Anrede auf "förmlich" bzw. "locker" abbilden; sonst Rückfrage."""
        word = value.strip().lower()
        if word in FORMALITY_FOERMLICH:
            return "förmlich"
        if word in FORMALITY_LOCKER:
            return "locker"
        raise VCardPatchQuestion(
            "Anrede bitte als 'förmlich' (Sie) oder 'locker' (Du) angeben."
        )

    @staticmethod
    def _local_multi(
        items: list[dict[str, str]], key: str, change: ContactChange, value: str
    ) -> tuple[str, list[dict[str, str]]]:
        kind_types = {"cell": {"cell", "mobile"}, "home": {"home"}, "work": {"work"}}
        default_type = change.kind or ("cell" if key == "number" else "home")
        current = ", ".join(i.get(key, "") for i in items) or "(keine)"
        if change.add:
            return current, [*items, {"type": default_type, key: value}]
        if change.kind:
            idx = [n for n, i in enumerate(items) if i.get("type", "") in kind_types[change.kind]]
        else:
            idx = list(range(len(items)))
        if len(idx) > 1:
            raise VCardPatchQuestion(
                f"Es gibt {len(idx)} Einträge. Welchen soll ich ändern? Bitte mit "
                "Typ, z.B. 'neue Handynummer für …'."
            )
        if idx:
            new_items = [dict(i) for i in items]
            before = new_items[idx[0]].get(key, "") or "(keine)"
            new_items[idx[0]][key] = value
            return before, new_items
        return "(keine)", [*items, {"type": default_type, key: value}]

    @staticmethod
    def _needs_input(text: str) -> CommandResult:
        return CommandResult(command=COMMAND, success=False, text=text, kind="needs_input")
