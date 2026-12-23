"""BridgeMessageHandler-Mixin: Pick-Dispatch + Standort + Nearby (Phase 106).

Phase 106 (Modul-Entflechtung): aus ``message_handlers.py`` ausgelagert
(Phase-80-Block, zweiter Teil + Phase-97-Standort). ``self`` ist mit
``BridgeMessageHandler`` typisiert (Vererbung), damit Cross-Block-Zugriffe
auflösen.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from elder_berry.comms.commands.mail_commands import MAIL_ID_PATTERN
from elder_berry.comms.handlers._bridge_base import BridgeHandlerBase

if TYPE_CHECKING:
    from elder_berry.comms.message_channel import IncomingMessage

logger = logging.getLogger(__name__)

#: F17 (B6): Kommandos, die ein contact_pick-Eintrag fortsetzen darf.
_CONTACT_PICK_COMMANDS = frozenset(
    {"contact_update", "contact_delete", "contact_restore"}
)

LIST_INDEX_PATTERN = re.compile(
    r"^\s*(?:(?:treffer|nummer|nr\.?)\s*)?(\d{1,3})\s*$",
    re.IGNORECASE,
)
"""#1355 E3: ganze Nachricht = Listen-Index ("12", "Treffer 3", "nr. 2").
Bewusst eng (Lera-Entscheidung 1): keine Wortzahlen, keine Saetze, kein "#"."""

MAIL_UID_REF_PATTERN = re.compile(r"^\s*#(\d{1,10})\s*$")
"""#1355 E4: ganze Nachricht = "#N" -> Mail-UID-Referenz ueber ``mail_by_id``."""

LIST_TYPE_LABELS: dict[str, str] = {
    "search": "Suchergebnisse",
    "mail_inbox": "Mail-Liste",
    "note_search": "Notiz-Treffer",
    "route_contact_pick": "Kontakt-Auswahl für die Route",
    "route_poi_pick": "Zwischenstopp-Auswahl für die Route",
    "nearby_place_pick": "Orte in der Nähe",
    "contact_pick": "Kontakt-Auswahl",
}
"""Klartext-Namen der Listentypen fuer die Out-of-range-Meldung."""

_PICKS_WITHOUT_USER_TURN: frozenset[str] = frozenset({"note_search"})
"""Dispatcher, die den User-Turn NICHT selbst in die ChatHistory schreiben.
search/mail_inbox laufen ueber ``handle_remote_command`` (synthetischer
Command als User-Zeile), route/nearby schreiben ``msg.body`` selbst."""


class PickDispatchMixin(BridgeHandlerBase):
    """Mail-Reroute, Nearby-Folge-Turn, Standort + Pick-Dispatcher (mail/route/..)."""

    async def _maybe_reroute_mail_to_list_pick(
        self,
        msg: IncomingMessage,
    ) -> bool:
        """Reroute "mail N" auf den N-ten Eintrag der aktiven mail_inbox-Liste.

        Hintergrund: ``MAIL_ID_PATTERN`` matcht "lies Mail 3" /  "Mail 3"
        direkt in der Bridge-Vorpruefung -- der LLM-list_pick-Pfad waere nie
        erreicht und "3" wuerde als IMAP-UID interpretiert. Diese Heuristik
        gibt einer aktiven Inbox-Liste Vorrang, solange N im Listen-Range
        liegt. Bei N > len(items) bleibt der echte UID-Lookup erhalten.

        Returns:
            True wenn rerouted (Caller soll early-returnen), sonst False.
        """
        # Caller filtert self._conversation_lists is not None.
        assert self._conversation_lists is not None

        match = MAIL_ID_PATTERN.match(msg.body.strip().lower())
        if not match:
            return False
        try:
            n = int(match.group(1))
        except (TypeError, ValueError):
            return False
        if n < 1:
            return False

        active = self._conversation_lists.get_active(msg.sender, "mail_inbox")
        if active is None:
            return False
        list_ref, items = active
        if n > len(items):
            # User meint vermutlich eine echte UID jenseits der aktuellen
            # Inbox-Liste -- regulaerer mail_by_id-Pfad uebernimmt.
            return False

        item = self._conversation_lists.get_item(msg.sender, list_ref, n)
        if item is None:
            return False

        logger.info(
            "mail_by_id rerouted zu list_pick (n=%d, msg_id=%s) -- "
            "aktive mail_inbox-Liste hat Vorrang vor UID-Lookup",
            n,
            item.get("msg_id"),
        )
        await self._dispatch_mail_pick(msg, item)
        return True

    async def _maybe_continue_nearby_draft(
        self, msg: IncomingMessage
    ) -> bool:
        """Phase 97: Folge-Turn der Umkreissuche (Early-Intercept).

        Liegt ein offener Nearby-Draft (Key = default_user_id im Handler),
        wird ``msg.body`` als Antwort auf die Rueckfrage gedeutet. Der Handler
        entscheidet selbst, ob die Antwort passt (sonst ``fallthrough`` ->
        normaler LLM-Flow, der Draft bleibt erhalten).

        Returns:
            True wenn die Antwort verarbeitet wurde (Caller returnt early).
        """
        if self._remote_commands is None:
            return False
        handler = self._remote_commands.get_handler("nearby_place")
        if handler is None:
            return False
        has_pending = getattr(handler, "has_pending_draft", None)
        continue_with = getattr(handler, "continue_with_answer", None)
        if not callable(has_pending) or not callable(continue_with):
            return False
        if not has_pending():
            return False

        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(None, continue_with, msg.body)
        except Exception as exc:  # noqa: BLE001
            logger.error("Nearby continue_with_answer crashed: %s", exc)
            return False

        if result.fallthrough:
            # Antwort passte nicht (z.B. unrelated) -> normaler LLM-Flow.
            return False
        if result.text:
            await self._channel.send_text(msg.room_id, result.text)
        # Folge-Liste (Pick) registrieren, damit "Treffer N" funktioniert.
        self._maybe_register_command_list(msg, result)
        if result.success and result.text:
            history = result.history_text or result.text
            self._chat_history.add(msg.sender, "user", msg.body)
            self._chat_history.add(msg.sender, "assistant", history)
        return True

    async def _maybe_dispatch_list_index(self, msg: IncomingMessage) -> bool:
        """#1355 E3/E4: deterministischer Listen-Pick vor dem LLM.

        - "#N" (ganze Nachricht) -> Mail-UID-Pfad (E4), unabhaengig von der
          juengsten Liste; die bestehende Kette in ``handle_remote_command``
          entscheidet Listen-Eintrag (N <= len Inbox) vs. echter UID-Lookup.
        - Index-Muster (E3) + aktive Liste -> juengste registrierte Liste
          (Lera-Entscheidung 3); ausserhalb des Bereichs deterministischer
          Text (Entscheidung 2), sonst ``_dispatch_pick``.

        Returns:
            True wenn verarbeitet (Caller returnt early), sonst False
            (normaler LLM-Flow).
        """
        body = msg.body or ""

        uid_match = MAIL_UID_REF_PATTERN.match(body)
        if uid_match:
            return await self._dispatch_mail_uid_ref(msg, uid_match.group(1))

        if await self._maybe_dispatch_pick_word(msg, body):
            return True

        index_match = LIST_INDEX_PATTERN.match(body)
        if index_match is None or self._conversation_lists is None:
            return False
        latest = self._conversation_lists.get_latest_active(msg.sender)
        if latest is None:
            # Zahl ohne aktive Liste ist keine Listenreferenz.
            return False

        _list_ref, list_type, items = latest
        index = int(index_match.group(1))
        logger.info(
            "List-Index-Intercept: list_type=%s, index=%d, Listenlaenge=%d",
            list_type,
            index,
            len(items),
        )

        if index < 1 or index > len(items):
            text = self._out_of_range_text(list_type, index, len(items))
            await self._channel.send_text(msg.room_id, text)
            self._chat_history.add(msg.sender, "user", body)
            self._chat_history.add(msg.sender, "assistant", text)
            return True

        if list_type in _PICKS_WITHOUT_USER_TURN:
            self._chat_history.add(msg.sender, "user", body)
        await self._dispatch_pick(msg, list_type, items[index - 1])
        return True

    async def _maybe_dispatch_pick_word(self, msg: IncomingMessage, body: str) -> bool:
        """STOPP-5 (#1837 S5-1): Auswahl per Typwort ("privat", "Arbeit", "Handy").

        Greift nur, wenn die jüngste Liste Einträge mit ``pick_words`` hat
        (Typ-Auswahl beim Kontakt ändern) -- deterministisch VOR dem LLM.
        Sonst landete "privat" beim LLM und schaltete den Privatmodus ein.
        F20 E3: ``pick_words`` können auch ganze Namen sein ("kontakt
        wiederherstellen"); verglichen wird immer die ganze Nachricht.
        """
        if self._conversation_lists is None:
            return False
        word = " ".join(body.split()).strip(".!?").lower()
        if not word:
            return False
        latest = self._conversation_lists.get_latest_active(msg.sender)
        if latest is None:
            return False
        _ref, list_type, items = latest
        hits = [
            item
            for item in items
            if isinstance(item, dict) and word in (item.get("pick_words") or [])
        ]
        if not hits:
            return False
        if len(hits) > 1:
            await self._channel.send_text(
                msg.room_id, f"Zu '{word}' passen mehrere Einträge -- bitte mit Nummer."
            )
            return True
        logger.info("Typwort-Pick: list_type=%s, Wort=%s", list_type, word)
        await self._dispatch_pick(msg, list_type, hits[0])
        return True

    async def _dispatch_mail_uid_ref(self, msg: IncomingMessage, uid: str) -> bool:
        """E4: "#N" als synthetisches "mail #N" an ``mail_by_id`` geben.

        Kein ``_in_llm_command``-Eintrag: der Reroute auf die aktive
        Inbox-Liste in ``handle_remote_command`` soll greifen (N <= len).
        """
        if self._remote_commands is None:
            return False

        from elder_berry.comms.message_channel import IncomingMessage as IM

        cmd_msg = IM(
            sender=msg.sender,
            room_id=msg.room_id,
            body=f"mail #{uid}",
            timestamp=msg.timestamp,
        )
        logger.info("List-Index-Intercept: #%s -> mail_by_id", uid)
        await self.handle_remote_command(cmd_msg, "mail_by_id")
        return True

    @staticmethod
    def _out_of_range_text(list_type: str, index: int, count: int) -> str:
        """Deterministische Meldung mit echter Anzahl und Listentyp."""
        label = LIST_TYPE_LABELS.get(list_type, f"Liste '{list_type}'")
        entries = "1 Eintrag" if count == 1 else f"{count} Einträge"
        return (
            f"Nummer {index} gibt es nicht – die aktuelle Liste "
            f"({label}) hat {entries}."
        )

    async def handle_location_message(
        self, msg: IncomingMessage
    ) -> None:
        """Phase 97 E5: Matrix-Standort-Share (m.location) verarbeiten.

        Liegt ein offener Nearby-Draft, fuellen die Koordinaten den
        Standort (``continue_with_location``) -- der Geocode-Call entfaellt.
        Ohne offenen Draft gibt es einen kurzen Hinweis (Lera-Entscheidung
        E5: kein TTL-Vormerken, Freitext+Geocoding bleibt der Normalweg).
        """
        location = msg.location
        if location is None:
            logger.warning("handle_location_message ohne location -- ignoriert")
            return

        no_search_hint = (
            "Ich habe deinen Standort bekommen -- gerade läuft aber keine "
            "Ortssuche. Frag mich z.B. 'Wo ist die nächste Apotheke?' und "
            "teil ihn dann nochmal."
        )

        handler = None
        if self._remote_commands is not None:
            handler = self._remote_commands.get_handler("nearby_place")
        has_pending = getattr(handler, "has_pending_draft", None)
        continue_with = getattr(handler, "continue_with_location", None)
        if not callable(has_pending) or not callable(continue_with):
            await self._channel.send_text(msg.room_id, no_search_hint)
            return
        if not has_pending():
            await self._channel.send_text(msg.room_id, no_search_hint)
            return

        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(
                None, continue_with, location.lat, location.lng
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Nearby continue_with_location crashed: %s", exc)
            await self._channel.send_text(
                msg.room_id,
                "Dein Standort kam an, aber die Ortssuche hat gerade ein "
                "Problem. Versuch es nochmal oder nenn mir den Ort als Text.",
            )
            return

        if result.fallthrough:
            # Draft zwischen has_pending() und Aufruf verschwunden (TTL).
            await self._channel.send_text(msg.room_id, no_search_hint)
            return
        if result.text:
            await self._channel.send_text(msg.room_id, result.text)
        # Folge-Liste (Pick) registrieren, damit "Treffer N" funktioniert.
        self._maybe_register_command_list(msg, result)
        if result.success and result.text:
            history = result.history_text or result.text
            self._chat_history.add(msg.sender, "user", "[Standort geteilt]")
            self._chat_history.add(msg.sender, "assistant", history)

    async def _dispatch_mail_pick(
        self,
        msg: IncomingMessage,
        item: dict[str, Any],
    ) -> None:
        """Mail-Show-Dispatch fuer einen aufgeloesten Mail-Inbox-Treffer.

        Baut ``mail #<msg_id>`` und delegiert an ``handle_remote_command``.
        Dort matcht ``MAIL_ID_PATTERN`` -> ``mail_by_id`` -> Mail-Body geht
        ueber ``_handle_mail_summary`` ans LLM (bestehende Pipeline aus
        Phase 28+).
        """
        msg_id = str(item.get("msg_id", "")).strip()
        if not msg_id:
            logger.warning("list_pick mail-Item ohne msg_id: %r", item)
            await self._channel.send_text(
                msg.room_id,
                "Die gewählte Mail hat keine ID -- ruf die Inbox nochmal ab.",
            )
            return
        if self._remote_commands is None:
            await self._channel.send_text(
                msg.room_id,
                f"Mail #{msg_id} kann gerade nicht abgerufen werden "
                "(Remote-Commands inaktiv).",
            )
            return

        from elder_berry.comms.message_channel import IncomingMessage as IM

        command_text = f"mail #{msg_id}"
        parsed = self._remote_commands.parse_command(command_text)
        if not parsed:
            logger.error(
                "list_pick: mail_by_id-Command konnte nicht geparst werden: %r",
                command_text,
            )
            await self._channel.send_text(
                msg.room_id,
                f"Mail #{msg_id} (konnte sie aber nicht zur Anzeige weiterreichen).",
            )
            return

        cmd_msg = IM(
            sender=msg.sender,
            room_id=msg.room_id,
            body=command_text,
            timestamp=msg.timestamp,
        )
        self._in_llm_command.add(msg.sender)
        try:
            await self.handle_remote_command(cmd_msg, parsed)
        finally:
            self._in_llm_command.discard(msg.sender)

    async def _dispatch_route_pick(
        self,
        msg: IncomingMessage,
        list_type: str,
        item: dict[str, Any],
    ) -> None:
        """Phase 92: Route-Disambig-Pick (Kontakt oder POI).

        Anders als search/mail/note: der Multi-Stop-Pfad ist mehrstufig.
        Wir reichen das Item direkt an den MultiStopRouteCommandHandler
        weiter; sein ``continue_with_pick`` liefert das naechste
        CommandResult (entweder neue Liste fuer den naechsten Pick oder
        die finale Route). Eine Folge-Liste registrieren wir hier wieder
        wie ein normales Command-Resultat, damit der user den naechsten
        Treffer per "Treffer N" auswaehlen kann.
        """
        if self._remote_commands is None:
            await self._channel.send_text(
                msg.room_id,
                "Multi-Stop-Routing ist gerade nicht verfuegbar.",
            )
            return
        handler = self._remote_commands.get_handler("multi_stop_route")
        if handler is None:
            await self._channel.send_text(
                msg.room_id,
                "Multi-Stop-Routenplanung ist nicht konfiguriert.",
            )
            return
        # Direktaufruf der Public-Methode -- die laeuft synchron mit
        # SQLite + httpx, daher in den Executor. Der Handler nutzt
        # intern seine eigene default_user_id als Session-Key (Codex-
        # Review-Finding 2026-05-20: Turn 1 schreibt unter
        # self._user_id, also muss Turn N auch dort lesen -- msg.sender
        # darf NICHT als Session-Key dienen, sonst bricht Disambig wenn
        # default_user_id != msg.sender).
        loop = asyncio.get_running_loop()
        try:
            continue_method = handler.continue_with_pick  # type: ignore[attr-defined]
            result = await loop.run_in_executor(
                None,
                continue_method,
                list_type,
                item,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Multi-Stop continue_with_pick crashed: %s", exc)
            await self._channel.send_text(
                msg.room_id,
                f"Fehler bei Routenplanung: {type(exc).__name__}",
            )
            return

        if result.text:
            await self._channel.send_text(msg.room_id, result.text)
        # Folge-Liste registrieren (z.B. naechste contact_pick oder
        # poi_pick), damit der naechste Pick wieder via list_pick laeuft.
        self._maybe_register_command_list(msg, result)
        if result.success and result.text:
            history = result.history_text or result.text
            self._chat_history.add(msg.sender, "user", msg.body)
            self._chat_history.add(msg.sender, "assistant", history)

    async def _dispatch_contact_pick(
        self, msg: IncomingMessage, item: dict[str, Any]
    ) -> None:
        """F16 E3b: Kontakt aus einer nummerierten Kontaktliste gewählt.

        Trägt der Eintrag einen ``command`` (begonnene Änderung, mehrdeutiger
        Name), setzt der Pick genau diesen Vorgang fort: Der Befehl läuft wie
        "#N -> mail #N" durch ``handle_remote_command`` und endet in der
        Vorher/Nachher-Bestätigung -- es wird nichts direkt geschrieben.
        Sonst zeigt der Pick das Kontaktdetail. Der Draft steckt im
        Listeneintrag, es gibt keinen zweiten Draft-Speicher.

        F17 (B6): Der Eintrag nennt sein Kommando (``command_name``). Erlaubt
        sind nur contact_update, contact_delete und contact_restore (F20),
        ohne Angabe contact_update. Alle enden in einer Rückfrage.
        """
        from elder_berry.comms.message_channel import IncomingMessage as IM

        try:
            contact_id = int(item.get("id", 0))
        except (TypeError, ValueError):
            contact_id = 0
        if contact_id <= 0:
            logger.warning("contact_pick-Item ohne gültige id: %r", item)
            await self._channel.send_text(msg.room_id, "Diesen Eintrag finde ich nicht mehr.")
            return
        command_text = str(item.get("command") or "")
        command = "contact_lookup"
        if command_text:
            command = str(item.get("command_name") or "contact_update")
            if command not in _CONTACT_PICK_COMMANDS:
                logger.warning("contact_pick mit unzulässigem Kommando: %r", item)
                await self._channel.send_text(
                    msg.room_id, "Diesen Eintrag kann ich nicht ausführen."
                )
                return
        else:
            command_text = f"kontakt #{contact_id}"
        cmd_msg = IM(
            sender=msg.sender,
            room_id=msg.room_id,
            body=command_text,
            timestamp=msg.timestamp,
        )
        logger.info("contact_pick -> %s (Kontakt-id %d)", command, contact_id)
        await self.handle_remote_command(cmd_msg, command)

    async def _dispatch_nearby_pick(
        self,
        msg: IncomingMessage,
        item: dict[str, Any],
    ) -> None:
        """Phase 97: Nearby-Pick -> Google-Maps-Place-Link (terminal).

        Anders als route_*_pick einstufig: das Item traegt name + place_id,
        der Link wird direkt gebaut (kein Folge-Command). Maps routet ab
        'Dein Standort', daher Place-Link statt Route (Konzept §5).
        """
        name = str(item.get("name", "")).strip()
        place_id = str(item.get("place_id", "")).strip()
        if not name or not place_id:
            logger.warning("nearby_place_pick-Item ohne name/place_id: %r", item)
            await self._channel.send_text(
                msg.room_id,
                "Der gewählte Ort hat keine gültige ID mehr. "
                "Mach nochmal eine Suche.",
            )
            return
        from elder_berry.tools.maps_link_builder import MapsLinkBuilder

        try:
            link = MapsLinkBuilder().build_place_link(name, place_id)
        except ValueError as exc:
            logger.warning("nearby build_place_link: %s", exc)
            await self._channel.send_text(
                msg.room_id,
                "Konnte keinen Karten-Link bauen.",
            )
            return
        text = f"{name}:\n-> {link}"
        await self._channel.send_text(msg.room_id, text)
        self._chat_history.add(msg.sender, "user", msg.body)
        self._chat_history.add(msg.sender, "assistant", text)

    async def _dispatch_note_pick(
        self,
        msg: IncomingMessage,
        item: dict[str, Any],
    ) -> None:
        """Notiz-Show-Dispatch fuer einen aufgeloesten note_search-Treffer.

        Anders als search/mail_inbox kein Round-Trip durch ein Folge-Command:
        Notizen sind klein und der volle Content liegt schon im Item, also
        formatieren wir direkt aus den Item-Feldern. Spart einen
        ``note_show``-Command, der sonst nur fuer den Pick existieren wuerde.
        """
        note_id = item.get("id")
        key = item.get("key")
        content = str(item.get("content", "")).strip()
        if not content:
            logger.warning("list_pick note-Item ohne content: %r", item)
            await self._channel.send_text(
                msg.room_id,
                "Die gewaehlte Notiz hat keinen Inhalt -- such nochmal.",
            )
            return

        if key:
            text = f"\U0001f511 Notiz #{note_id} -- {key}: {content}"
        else:
            text = f"\U0001f4dd Notiz #{note_id}: {content}"
        await self._channel.send_text(msg.room_id, text)
        # Damit das LLM beim naechsten Turn weiss, welche Notiz angezeigt wurde
        self._chat_history.add(msg.sender, "assistant", text)
