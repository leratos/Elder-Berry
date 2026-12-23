"""ConfirmationHandler-Mixin: Nextcloud-Setup + Bulk-Delete (Phase 50).

Phase 106 (Modul-Entflechtung): aus ``confirmation_handlers.py`` ausgelagert.
Reiner Methoden-Umzug; Dependencies über ``self._p``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from elder_berry.comms.handlers._confirmation_base import ConfirmationMixinBase

if TYPE_CHECKING:
    from elder_berry.comms.message_channel import IncomingMessage
    from elder_berry.comms.pending_confirmation import PendingAction

logger = logging.getLogger(__name__)

#: F17 E5: Reset/Abgleich nach "ja" darf so lange laufen wie contact_sync
#: (message_handlers._LONG_RUNNING_COMMANDS: 300 s).
CONTACT_SYNC_TIMEOUT = 300.0


class ConfirmationActionsMixin(ConfirmationMixinBase):
    """Führt bestätigtes Nextcloud-Setup und Bulk-Löschungen aus."""

    async def _execute_nextcloud_setup(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """Führt das bestätigte Nextcloud-Setup aus (löschen + Ordner anlegen)."""
        if not self._p._nc_files:
            await self._p._channel.send_text(
                msg.room_id,
                "Nextcloud nicht konfiguriert.",
            )
            self._p._pending.clear(msg.sender)
            return

        to_delete: list[str] = action.data.get("to_delete", [])
        to_create: list[str] = action.data.get("to_create", [])

        await self._p._channel.send_text(
            msg.room_id,
            "Nextcloud-Setup wird ausgeführt …",
        )

        try:
            from elder_berry.tools.nextcloud_files import NextcloudError

            loop = asyncio.get_running_loop()
            deleted: list[str] = []
            created: list[str] = []
            errors: list[str] = []

            for name in to_delete:
                try:
                    await asyncio.wait_for(
                        loop.run_in_executor(
                            None,
                            self._p._nc_files.delete,
                            name,
                        ),
                        timeout=15.0,
                    )
                    deleted.append(name)
                except NextcloudError as e:
                    errors.append(f"Löschen '{name}': {e}")
                except asyncio.TimeoutError:
                    errors.append(f"Löschen '{name}': Timeout")

            for path in to_create:
                try:
                    is_new = await asyncio.wait_for(
                        loop.run_in_executor(
                            None,
                            self._p._nc_files.mkdir,
                            path,
                        ),
                        timeout=10.0,
                    )
                    if is_new:
                        created.append(path)
                except NextcloudError as e:
                    errors.append(f"mkdir '{path}': {e}")
                except asyncio.TimeoutError:
                    errors.append(f"mkdir '{path}': Timeout")

            lines = ["✅ Nextcloud-Setup abgeschlossen.\n"]
            if deleted:
                lines.append(f"Gelöscht: {', '.join(deleted)}")
            if created:
                lines.append(f"Erstellt: {len(created)} Ordner")
            if errors:
                lines.append(f"\n⚠️ Fehler ({len(errors)}):")
                for err in errors:
                    lines.append(f"  • {err}")

            self._p._pending.clear(msg.sender)
            await self._p._channel.send_text(msg.room_id, "\n".join(lines))

            self._p._chat_history.add(msg.sender, "user", "ja")
            self._p._chat_history.add(
                msg.sender,
                "assistant",
                f"Nextcloud-Setup: {len(deleted)} gelöscht, "
                f"{len(created)} Ordner erstellt",
            )

        except Exception as e:
            logger.error("Nextcloud-Setup fehlgeschlagen: %s", e)
            await self._p._channel.send_text(
                msg.room_id,
                f"❌ Nextcloud-Setup fehlgeschlagen: {type(e).__name__}",
            )
            self._p._pending.clear(msg.sender)

    async def _execute_bulk_delete(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """Führt eine bestätigte Löschung aus (Termine/Todos/Erinnerungen).

        Neben den Bulk-Löschungen auch ``delete_event_duplicate`` (#1769 D4):
        die zweite Kopie eines Termins nach der Duplikat-Rückfrage.
        """
        self._p._pending.clear(msg.sender)
        self._p._chat_history.add(msg.sender, "user", "ja")

        rc = self._p._remote_commands
        if not rc:
            await self._p._channel.send_text(msg.room_id, "❌ Interner Fehler.")
            return

        try:
            loop = asyncio.get_running_loop()

            if action.action_type == "bulk_delete_events":
                handler = getattr(rc, "_calendar", None)
                if not handler:
                    await self._p._channel.send_text(
                        msg.room_id,
                        "❌ Kalender nicht verfügbar.",
                    )
                    return
                event_ids = action.data.get("event_ids", [])
                result = await loop.run_in_executor(
                    None,
                    handler.execute_delete_all_events,
                    event_ids,
                )

            elif action.action_type == "delete_event_duplicate":
                handler = getattr(rc, "_calendar", None)
                if not handler:
                    await self._p._channel.send_text(
                        msg.room_id,
                        "❌ Kalender nicht verfügbar.",
                    )
                    return
                result = await loop.run_in_executor(
                    None,
                    handler.execute_delete_event_confirmed,
                    str(action.data.get("event_id", "")),
                    str(action.data.get("summary", "")),
                )

            elif action.action_type == "bulk_delete_todos":
                handler = getattr(rc, "_todos", None)
                if not handler:
                    await self._p._channel.send_text(
                        msg.room_id,
                        "❌ Aufgabenliste nicht verfügbar.",
                    )
                    return
                result = await loop.run_in_executor(
                    None,
                    handler.execute_cleanup,
                )

            elif action.action_type == "bulk_delete_reminders":
                handler = getattr(rc, "_weather", None)
                if not handler:
                    await self._p._channel.send_text(
                        msg.room_id,
                        "❌ Erinnerungen nicht verfügbar.",
                    )
                    return
                result = await loop.run_in_executor(
                    None,
                    handler.execute_delete_all_reminders,
                )
            else:
                await self._p._channel.send_text(
                    msg.room_id,
                    f"❌ Unbekannter Bulk-Delete-Typ: {action.action_type}",
                )
                return

            await self._p._channel.send_text(msg.room_id, result.text)
            self._p._chat_history.add(msg.sender, "assistant", result.text)

        except Exception as e:
            logger.error("Bulk-Delete fehlgeschlagen: %s", e)
            await self._p._channel.send_text(
                msg.room_id,
                f"❌ Löschen fehlgeschlagen: {type(e).__name__}",
            )

    async def _execute_contact_update(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """F16 (#1790 E5): bestätigte Kontaktänderung schreiben."""
        await self._execute_contact_action(
            msg,
            action,
            method="execute_update_confirmed",
            failure="Kontakt ändern fehlgeschlagen",
            outcome_hint="Ob gespeichert wurde, zeigt der nächste Sync.",
        )

    async def _execute_contact_delete(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """F17 E2: bestätigte Kontaktlöschung (Nextcloud und lokal)."""
        await self._execute_contact_action(
            msg,
            action,
            method="execute_delete_confirmed",
            failure="Kontakt löschen fehlgeschlagen",
            outcome_hint="Ob gelöscht wurde, zeigt der nächste Sync.",
        )

    async def _execute_contact_restore(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """F20 E4: gelöschten Kontakt wiederherstellen (Nextcloud und lokal)."""
        await self._execute_contact_action(
            msg,
            action,
            method="execute_restore_confirmed",
            failure="Kontakt wiederherstellen fehlgeschlagen",
            outcome_hint="Ob der Kontakt wieder da ist, zeigt der nächste Sync.",
        )

    async def _execute_contact_sync_prune(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """F17 E4: Bremse bestätigt -- neuer Abgleich mit frischem Listing."""
        await self._execute_contact_action(
            msg,
            action,
            method="execute_prune_confirmed",
            failure="Kontakt-Abgleich fehlgeschlagen",
            outcome_hint="Was entfernt wurde, zeigt der nächste Sync.",
            timeout=CONTACT_SYNC_TIMEOUT,
            long_running=True,
        )

    async def _execute_contact_sync_reset(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """F17 E5: Reset bestätigt -- reset_and_pull (kann lange dauern)."""
        await self._execute_contact_action(
            msg,
            action,
            method="execute_reset_confirmed",
            failure="Kontakt-Reset fehlgeschlagen",
            outcome_hint="Das Ergebnis zeigt der nächste Sync.",
            timeout=CONTACT_SYNC_TIMEOUT,
            long_running=True,
        )

    async def _execute_contact_action(
        self,
        msg: IncomingMessage,
        action: PendingAction,
        *,
        method: str,
        failure: str,
        outcome_hint: str,
        timeout: float = 60.0,
        long_running: bool = False,
    ) -> None:
        """Gemeinsamer Ablauf bestätigter Kontaktaktionen (F16/F17).

        Ist der Kontakt-Sync gerade belegt (#1822), bleibt die Bestätigung
        offen -- der Handler liefert dann erneut ``pending_confirmation``.
        """
        rc = self._p._remote_commands
        # Öffentliche Schnittstelle des Orchestrators (Codex PR #456 P1).
        handler = rc.get_handler("contact") if rc else None
        confirm = getattr(handler, method, None)
        if confirm is None:
            self._p._pending.clear(msg.sender)
            await self._p._channel.send_text(msg.room_id, "❌ Kontaktbuch nicht verfügbar.")
            return
        self._p._chat_history.add(msg.sender, "user", msg.body)
        try:
            loop = asyncio.get_running_loop()
            result = await asyncio.wait_for(
                loop.run_in_executor(None, confirm, dict(action.data)),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            if not long_running:
                self._p._pending.clear(msg.sender)
                logger.error("%s: Timeout nach %.0fs", failure, timeout)
                await self._p._channel.send_text(
                    msg.room_id, f"❌ {failure}: TimeoutError. {outcome_hint}"
                )
                return
            # wait_for bricht nur das WARTEN ab; der Thread läuft weiter (N5).
            self._p._pending.clear(msg.sender)
            logger.warning("%s: nach %.0fs noch nicht fertig", failure, timeout)
            await self._p._channel.send_text(
                msg.room_id,
                "Der Kontakt-Sync läuft noch im Hintergrund weiter. "
                f"Ein neuer Sync ist erst danach möglich. {outcome_hint}",
            )
            return
        except Exception as e:
            self._p._pending.clear(msg.sender)
            logger.error("%s: %s", failure, e)
            await self._p._channel.send_text(
                msg.room_id,
                f"❌ {failure}: {type(e).__name__}. {outcome_hint}",
            )
            return
        if not result.pending_confirmation:
            self._p._pending.clear(msg.sender)
        text = result.text or ""
        await self._p._channel.send_text(msg.room_id, text)
        self._p._chat_history.add(msg.sender, "assistant", text)

    async def _execute_privacy_enable(
        self,
        msg: IncomingMessage,
        action: PendingAction,
    ) -> None:
        """STOPP-5 (#1837 S5-3): Privatmodus erst nach "ja" -- mit Probe."""
        self._p._pending.clear(msg.sender)
        rc = self._p._remote_commands
        handler = rc.get_handler("system") if rc else None
        confirm = getattr(handler, "confirm_privacy_enable", None)
        if confirm is None:
            await self._p._channel.send_text(
                msg.room_id, "Privacy-Modus ist in dieser Konfiguration nicht verfügbar."
            )
            return
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, confirm)
        text = result.text or ""
        self._p._chat_history.add(msg.sender, "user", msg.body)
        self._p._chat_history.add(msg.sender, "assistant", text)
        await self._p._channel.send_text(msg.room_id, text)
