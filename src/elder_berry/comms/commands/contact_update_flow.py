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
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from elder_berry.comms.commands.base import CommandResult
from elder_berry.tools.contact_change import (
    FIELD_KINDS,
    FORMALITY_FOERMLICH,
    FORMALITY_LOCKER,
    LOCAL_FIELDS,
    ContactChange,
)
from elder_berry.tools.patch_plan import PatchPlan
from elder_berry.tools.vcard_patcher import (
    VCardPatchChoice,
    VCardPatcher,
    VCardPatchQuestion,
    VCardValueQuestion,
)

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
        except VCardPatchChoice as choice:
            return self._choice_list(contact, change, choice)
        except VCardValueQuestion as q:
            return self._needs_input(f"{q} {self._full_sentence_hint(contact, change)}")
        except VCardPatchQuestion as q:
            return self._needs_input(str(q))

    @staticmethod
    def _full_sentence_hint(contact: Contact, change: ContactChange) -> str:
        """STOPP-5 S5-1b (#1838): Werte-Rückfragen sind zustandslos -- also
        ausdrücklich den GANZEN Satz verlangen, mit Name und Feld."""
        name = contact.name
        examples = {
            "address": f"{name} ist umgezogen nach Musterweg 3, 04109 Leipzig",
            "phone": f"neue Handynummer für {name}: 0170 1234567",
            "email": f"neue E-Mail für {name}: name@example.com",
            "birthday": f"ändere den Geburtstag von {name} auf 14.03.1990",
            "formality": f"ändere die Anrede von {name} auf locker",
        }
        example = examples.get(change.field, f"ändere die Notiz von {name} auf …")
        return f"Sag bitte den ganzen Satz, z.B. '{example}'."

    @staticmethod
    def _choice_list(
        contact: Contact, change: ContactChange, choice: VCardPatchChoice
    ) -> CommandResult:
        """Typ-Rückfrage als echte Auswahl (STOPP-5 #1837 S5-1).

        Nummerierte Liste (list_type contact_pick). Jeder Eintrag trägt den
        fertigen Befehl mit genau adressiertem Eintrag (``target``) -- der
        Pick per Nummer oder Typwort ("privat", "Arbeit", "Handy") führt in
        die Vorher/Nachher-Bestätigung. Kein Freitext, der auf eine Antwort
        hofft: früher landete "privat" beim LLM und schaltete den
        Privatmodus ein (#1836).
        """
        lines = [f"📇 {contact.name} – {choice}"]
        items: list[dict[str, Any]] = []
        words: list[str] = []
        for number, (index, shown, pick_words) in enumerate(choice.options, start=1):
            lines.append(f"  {number}. {shown}")
            command_key = replace(change, target=index).as_command_key()
            items.append(
                {
                    "id": contact.id,
                    "name": shown,
                    "command": f'kontakt #{contact.id} {command_key}="{change.value}"',
                    "pick_words": list(pick_words),
                }
            )
            if pick_words:
                words.append(pick_words[0])
        hint = f" oder Typ ({'/'.join(words)})" if words else ""
        lines.append(f"Nummer{hint}?")
        return CommandResult(
            command=COMMAND,
            success=True,
            text="\n".join(lines),
            list_items=items,
            list_type="contact_pick",
        )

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
            contact,
            plan,
            {
                "mode": "local",
                "updates": updates,
                "synced": synced,
                # Die Änderung selbst, damit "ja" sie auf den AKTUELLEN Stand
                # anwendet statt eine alte Listen-Momentaufnahme zu schreiben.
                "change": {
                    "field": change.field,
                    "value": change.value,
                    "kind": change.kind,
                    "add": change.add,
                    "target": change.target,
                },
            },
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
            CardDAVWriteUncertain,
            exclusive_sync,
        )

        name = str(data.get("name", "?"))
        if self._carddav is None:
            return CommandResult(
                command=COMMAND, success=False, text="Nextcloud ist nicht verbunden."
            )
        status = 0
        try:
            with exclusive_sync("kontakt ändern"):
                try:
                    status = self._carddav.put_vcard_if_match(
                        str(data["href"]), str(data["new_vcard"]), str(data["etag"])
                    )
                except CardDAVWriteUncertain as exc:
                    return self._reconcile_uncertain(data, exc)
                if status in (200, 201, 204):
                    return self._saved(data)
        except CardDAVSyncBusy:
            return self._busy(data)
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
                    f"📇 {name} wurde inzwischen in Nextcloud geändert. Ich habe "
                    "nichts gespeichert, bitte noch einmal."
                ),
                kind="needs_input",
            )
        return CommandResult(
            command=COMMAND,
            success=False,
            text=(
                f"Nextcloud hat das Speichern abgelehnt (HTTP {status}). "
                "Ich habe nichts geändert."
            ),
        )

    def _saved(self, data: dict[str, Any]) -> CommandResult:
        """PUT angenommen: lokal nachziehen, erst dann Erfolg melden.

        Läuft noch unter der Sync-Sperre des Aufrufers.
        """
        assert self._carddav is not None
        name = str(data.get("name", "?"))
        refreshed = self._carddav.refresh_local(
            self._store,
            self._user_id,
            str(data["href"]),
            str(data["new_vcard"]),
        )
        logger.info("Kontakt ändern %s: %s gespeichert", name, data.get("label"))
        text = f"📇 Gespeichert: {name} – {data.get('label')}: {data.get('after')}"
        if refreshed.errors:
            text += (
                "\n⚠️ In Nextcloud gespeichert, lokal noch nicht nachgezogen "
                "(beim nächsten Sync)."
            )
        return CommandResult(command=COMMAND, success=True, text=text)

    def _reconcile_uncertain(self, data: dict[str, Any], exc: Exception) -> CommandResult:
        """PUT-Antwort verloren: aktuellen Stand holen statt zu raten.

        Codex PR #456 P2: weder "gespeichert" noch "nichts geändert"
        behaupten, solange es nicht feststeht.
        """
        from elder_berry.tools.carddav_sync import CardDAVSyncClient, CardDAVSyncError

        assert self._carddav is not None
        name = str(data.get("name", "?"))
        logger.warning("Kontakt ändern %s: Ergebnis unklar (%s), gleiche ab", name, exc)
        try:
            current = self._carddav.get_vcard(str(data["href"]))
        except CardDAVSyncError as check_exc:
            logger.warning("Kontakt ändern %s: Abgleich unmöglich: %s", name, check_exc)
        else:
            if current is not None and CardDAVSyncClient.same_content(
                current.text, str(data["new_vcard"])
            ):
                return self._saved(data)
        return CommandResult(
            command=COMMAND,
            success=False,
            text=(
                f"{name}: Ob gespeichert wurde, ist unklar (Antwort von Nextcloud "
                "fehlt). Bitte in Nextcloud prüfen -- lokal habe ich nichts geändert."
            ),
        )

    @staticmethod
    def _busy(data: dict[str, Any]) -> CommandResult:
        return CommandResult(
            command=COMMAND,
            success=False,
            text="Der Kontakt-Sync läuft gerade, bitte gleich nochmal 'ja'.",
            kind="needs_input",
            pending_confirmation=True,
            pending_data=dict(data),
        )

    def _confirm_local(self, data: dict[str, Any]) -> CommandResult:
        """Lokal speichern -- vorher unter der Sync-Sperre neu prüfen.

        Codex PR #456 P2: Hat der Kontakt seit der Frage eine vcard_uid
        bekommen (z.B. Briefing-Auto-Sync), gehören Adresse/Telefon/E-Mail/
        Geburtstag/Notiz jetzt Nextcloud; eine nur lokale Änderung würde der
        nächste Pull zurücksetzen. Dann neu fragen statt still zu speichern.
        """
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy, exclusive_sync

        updates = dict(data["updates"])
        try:
            with exclusive_sync("kontakt ändern (lokal)"):
                current = self._store.get_by_id(int(data["contact_id"]))
                if current is None:
                    return CommandResult(
                        command=COMMAND,
                        success=False,
                        text=f"{data.get('name')} gibt es nicht mehr. Nichts geändert.",
                    )
                nc_owned = set(updates) - set(LOCAL_FIELDS)
                if nc_owned and current.vcard_uid and not data.get("synced"):
                    return CommandResult(
                        command=COMMAND,
                        success=False,
                        text=(
                            f"{current.name} ist inzwischen mit Nextcloud verbunden. "
                            "Ich habe nichts geändert -- bitte die Änderung noch "
                            "einmal schicken, dann frage ich mit dem Stand aus "
                            "Nextcloud."
                        ),
                        kind="needs_input",
                    )
                # Codex PR #456 P2: Änderung auf den aktuellen Stand neu
                # anwenden. Hat sich der Vorher-Wert seit der Frage geändert
                # (z.B. zweite offene Änderung an der Telefonliste), nicht
                # überschreiben, sondern neu fragen.
                raw = data.get("change")
                if isinstance(raw, dict):
                    change = ContactChange(
                        field=raw["field"],
                        value=str(raw["value"]),
                        kind=str(raw.get("kind", "")),
                        add=bool(raw.get("add", False)),
                        target=int(raw.get("target", -1)),
                    )
                    try:
                        plan, updates = self._local_plan(current, change)
                    except VCardPatchQuestion as q:
                        return self._needs_input(str(q))
                    if plan.before != data.get("before"):
                        return self._needs_input(
                            f"{current.name} – {plan.label} wurde inzwischen "
                            f"geändert ({data.get('before')} → {plan.before}). "
                            "Ich habe nichts gespeichert, bitte noch einmal."
                        )
                contact = self._store.update(current.id, **updates)
        except CardDAVSyncBusy:
            return self._busy(data)
        assert contact is not None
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
        label = cls._with_local_kind(contact, change).label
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
    def _with_local_kind(contact: Contact, change: ContactChange) -> ContactChange:
        """Typ des gewählten Eintrags fürs Label (wie VCardPatcher, F19 E7)."""
        if change.field not in ("phone", "email") or change.kind or change.target < 0:
            return change
        items = (
            contact.get_phones_list()
            if change.field == "phone"
            else contact.get_emails_list()
        )
        if change.target >= len(items):
            return change  # _local_multi meldet den fehlenden Eintrag
        kind = items[change.target].get("type", "")
        kind = "cell" if kind == "mobile" else kind
        return replace(change, kind=kind) if kind in FIELD_KINDS[change.field] else change

    @staticmethod
    def normalize_formality(value: str) -> str:
        """Anrede auf "förmlich" bzw. "locker" abbilden; sonst Rückfrage."""
        word = value.strip().lower()
        if word in FORMALITY_FOERMLICH:
            return "förmlich"
        if word in FORMALITY_LOCKER:
            return "locker"
        raise VCardValueQuestion(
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
        if change.target >= 0:
            if change.target >= len(items):
                raise VCardPatchQuestion(
                    "Diesen Eintrag gibt es inzwischen nicht mehr. Bitte noch einmal."
                )
            idx = [change.target]
        elif change.kind:
            idx = [n for n, i in enumerate(items) if i.get("type", "") in kind_types[change.kind]]
        else:
            idx = list(range(len(items)))
        if len(idx) > 1:
            labels = {"cell": "Handy", "mobile": "Handy", "home": "privat", "work": "Arbeit"}
            words: dict[str, tuple[str, ...]] = {
                "cell": ("handy", "mobil"),
                "mobile": ("handy", "mobil"),
                "home": ("privat", "festnetz"),
                "work": ("arbeit", "dienstlich"),
            }
            options: list[tuple[int, str, tuple[str, ...]]] = [
                (
                    n,
                    f"{labels.get(items[n].get('type', ''), 'ohne Typ')}: {items[n].get(key, '')}",
                    words.get(items[n].get("type", ""), ()),
                )
                for n in idx
            ]
            raise VCardPatchChoice(f"Es gibt {len(idx)} Einträge. Welchen?", options)
        if idx:
            new_items = [dict(i) for i in items]
            before = new_items[idx[0]].get(key, "") or "(keine)"
            new_items[idx[0]][key] = value
            return before, new_items
        return "(keine)", [*items, {"type": default_type, key: value}]

    @staticmethod
    def _needs_input(text: str) -> CommandResult:
        return CommandResult(command=COMMAND, success=False, text=text, kind="needs_input")
