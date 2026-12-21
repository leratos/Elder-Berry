"""Integrationstests für den Initiativ-Followup-Flow (Phase 89, Pfad C).

Deckt den End-to-End-Pfad ab:
- Saleria emittiert ``propose_action`` -> PendingInitiative wird abgelegt.
- Kurze Bestätigung ("ja bitte") -> Bridge-Intercept führt den
  vorgeschlagenen Command über den normalen Command-Pfad aus.
- Absage / Nicht-Bestätigung -> Vorschlag wird verworfen.

Der Store-Wortschatz selbst ist in ``test_pending_initiative.py`` getestet.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from elder_berry.comms.bridge import MatrixBridge
from elder_berry.comms.commands.base import CommandResult
from elder_berry.comms.message_channel import IncomingMessage, MessageChannel
from elder_berry.comms.pending_initiative import (
    PendingInitiative,
    PendingInitiativeStore,
)
from elder_berry.core.assistant import AssistantResult

USER = "@user:x"
ROOM = "!r:x"
PROPOSED = "termin: Urlaub 15.08"  # parst zu termin_create (Safe-Allowlist)


def run_async(coro):
    return asyncio.run(coro)


class MockChannel(MessageChannel):
    def __init__(self) -> None:
        self._sent_texts: list[tuple[str, str]] = []

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def send_text(self, room_id: str, text: str) -> None:
        self._sent_texts.append((room_id, text))

    async def send_audio(self, room_id: str, audio_path: Path) -> None:
        return None

    async def send_image(self, room_id: str, image_path: Path) -> None:
        return None

    async def send_file(self, room_id: str, file_path: Path) -> None:
        return None

    def on_message(self, callback) -> None:
        return None

    async def sync_loop(self) -> None:
        return None

    def is_connected(self) -> bool:
        return True


def _make_msg(body: str) -> IncomingMessage:
    return IncomingMessage(
        sender=USER,
        room_id=ROOM,
        body=body,
        timestamp=time.time(),
    )


def _propose_result() -> AssistantResult:
    return AssistantResult(
        response="Soll ich den Termin gleich eintragen?",
        action_executed="propose_action",
        action_success=True,
        action_params={
            "proposed_command": PROPOSED,
            "question": "Soll ich den Termin eintragen?",
        },
    )


def _assistant(result: AssistantResult) -> MagicMock:
    assistant = MagicMock()
    assistant.process.return_value = result
    return assistant


def _make_bridge(
    *,
    assistant: MagicMock | None = None,
    store: PendingInitiativeStore | None = None,
    remote_commands: MagicMock | None = None,
) -> tuple[MockChannel, MatrixBridge, PendingInitiativeStore]:
    ch = MockChannel()
    store = store or PendingInitiativeStore()
    bridge = MatrixBridge(
        channel=ch,
        assistant=assistant or _assistant(_propose_result()),
        allowed_senders=frozenset({USER}),
        remote_commands=remote_commands,
        pending_initiative_store=store,
    )
    bridge._start_time = 0.0
    return ch, bridge, store


# --- Vorschlag ablegen -----------------------------------------------------


def test_propose_action_stores_initiative_and_sends_question() -> None:
    async def _test() -> None:
        ch, bridge, store = _make_bridge()
        # Kein remote_commands -> Nachricht landet im LLM-Fallback.
        await bridge._handle_message(_make_msg("fasse die mail zusammen"))

        pending = store.get(USER)
        assert pending is not None
        assert pending.proposed_command == PROPOSED
        assert any("eintragen" in t.lower() for _, t in ch._sent_texts)

    run_async(_test())


def test_handle_propose_action_with_prefix_combines_text() -> None:
    # Enrichment-Pfad: der Command-Output (prefix) wird der Frage vorangestellt.
    async def _test() -> None:
        ch, bridge, store = _make_bridge()
        llm_result = _propose_result()
        await bridge._handler._handle_propose_action(
            _make_msg("egal"), llm_result, None, prefix="MAIL-HEADER"
        )
        sent = " ".join(t for _, t in ch._sent_texts)
        assert "MAIL-HEADER" in sent
        assert "eintragen" in sent.lower()
        assert store.get(USER) is not None

    run_async(_test())


def test_propose_action_in_enrichment_path_stores_and_prefixes() -> None:
    # Mail-/Web-/Doku-Zusammenfassung: _handle_llm_enrichment wertete Aktionen
    # bisher NICHT aus -- hier muss propose_action greifen (Trigger-Luecke).
    async def _test() -> None:
        ch, bridge, store = _make_bridge()  # assistant liefert propose_action
        cmd_result = CommandResult(
            command="mail_summary",
            success=True,
            text="Mail von Fewo-Direkt",
            history_text="Reservierungstext ...",
        )
        await bridge._handler._handle_mail_summary(_make_msg("fasse zusammen"), cmd_result)

        pending = store.get(USER)
        assert pending is not None
        assert pending.proposed_command == PROPOSED
        sent = " ".join(t for _, t in ch._sent_texts)
        assert "Mail von Fewo-Direkt" in sent  # Command-Output als Prefix
        assert "eintragen" in sent.lower()  # Saleria's Rueckfrage

    run_async(_test())


def test_handle_propose_action_prefix_only_when_no_response() -> None:
    # Leere LLM-Response, aber Prefix vorhanden -> nur der Prefix wird gesendet.
    async def _test() -> None:
        ch, bridge, store = _make_bridge()
        llm_result = AssistantResult(
            response="",
            action_executed="propose_action",
            action_success=True,
            action_params={"proposed_command": PROPOSED, "question": "Q"},
        )
        await bridge._handler._handle_propose_action(
            _make_msg("egal"), llm_result, None, prefix="NUR-PREFIX"
        )
        assert any("NUR-PREFIX" in t for _, t in ch._sent_texts)
        assert store.get(USER) is not None

    run_async(_test())


def test_confirm_without_remote_commands_reports_unavailable() -> None:
    # Bestaetigung, aber keine Commands verdrahtet -> klare Rueckmeldung,
    # kein stiller Fehlschlag.
    async def _test() -> None:
        store = PendingInitiativeStore()
        store.set(USER, PendingInitiative(proposed_command=PROPOSED, question="?"))
        ch, bridge, store = _make_bridge(store=store, remote_commands=None)

        await bridge._handle_message(_make_msg("ja bitte"))

        assert any("nicht ausfuehren" in t.lower() for _, t in ch._sent_texts)
        assert store.get(USER) is None

    run_async(_test())


def test_propose_action_without_command_stores_nothing() -> None:
    async def _test() -> None:
        ch, bridge, store = _make_bridge()
        llm_result = AssistantResult(
            response="Soll ich irgendwas tun?",
            action_executed="propose_action",
            action_success=True,
            action_params={},  # kein proposed_command
        )
        await bridge._handler._handle_propose_action(_make_msg("egal"), llm_result, None)
        assert store.get(USER) is None
        assert any("tun" in t.lower() for _, t in ch._sent_texts)

    run_async(_test())


# --- Bestätigung ausführen -------------------------------------------------


def test_propose_action_with_non_dict_params_does_not_crash() -> None:
    # Codex P2: bei LLM-Drift kann action_params kein dict sein -> kein Crash,
    # als ungueltiger Vorschlag behandeln (nichts ablegen).
    async def _test() -> None:
        ch, bridge, store = _make_bridge()
        llm_result = AssistantResult(
            response="Soll ich was tun?",
            action_executed="propose_action",
            action_success=True,
            action_params=["unerwartet", "liste"],  # type: ignore[arg-type]
        )
        await bridge._handler._handle_propose_action(_make_msg("egal"), llm_result, None)
        assert store.get(USER) is None
        assert any("tun" in t.lower() for _, t in ch._sent_texts)

    run_async(_test())


def test_confirm_executes_proposed_command_via_command_path() -> None:
    async def _test() -> None:
        store = PendingInitiativeStore()
        store.set(USER, PendingInitiative(proposed_command=PROPOSED, question="?"))
        remote = MagicMock()
        remote.parse_command.return_value = "termin_create"  # in Safe-Allowlist
        ch, bridge, store = _make_bridge(store=store, remote_commands=remote)
        bridge._handler.handle_remote_command = AsyncMock()

        await bridge._handle_message(_make_msg("ja bitte"))

        bridge._handler.handle_remote_command.assert_called_once()
        called_msg, called_cmd = bridge._handler.handle_remote_command.call_args.args
        assert called_cmd == "termin_create"
        assert called_msg.body == PROPOSED  # Command-Text, nicht "ja bitte"
        remote.parse_command.assert_called_once_with(PROPOSED)
        assert store.get(USER) is None  # nach Bestätigung geräumt
        # Rekursions-Guard wieder freigegeben (try/finally).
        assert USER not in bridge._handler._in_llm_command

    run_async(_test())


def test_confirm_with_unparseable_command_is_refused() -> None:
    # Kein direkter Command -> default-deny: ablehnen, NICHT an das LLM geben
    # (kein attacker-kontrollierter Text in den LLM-Pfad).
    async def _test() -> None:
        store = PendingInitiativeStore()
        store.set(USER, PendingInitiative(proposed_command=PROPOSED, question="?"))
        remote = MagicMock()
        remote.parse_command.return_value = None
        ch, bridge, store = _make_bridge(store=store, remote_commands=remote)
        bridge._handler.handle_assistant_message = AsyncMock()
        bridge._handler.handle_remote_command = AsyncMock()

        await bridge._handle_message(_make_msg("ja"))

        assert any("nicht automatisch" in t.lower() for _, t in ch._sent_texts)
        bridge._handler.handle_assistant_message.assert_not_called()
        bridge._handler.handle_remote_command.assert_not_called()
        assert store.get(USER) is None

    run_async(_test())


def test_confirm_destructive_command_is_refused() -> None:
    # Sicherheits-Gate (Codex P1): destruktiver Command (nicht in Allowlist)
    # darf nie auf ein kurzes "ja" laufen, auch wenn er sauber parst.
    async def _test() -> None:
        store = PendingInitiativeStore()
        store.set(
            USER,
            PendingInitiative(proposed_command="kontakt lösche Max", question="?"),
        )
        remote = MagicMock()
        remote.parse_command.return_value = "contact_delete"  # NICHT in Allowlist
        ch, bridge, store = _make_bridge(store=store, remote_commands=remote)
        bridge._handler.handle_remote_command = AsyncMock()

        await bridge._handle_message(_make_msg("ja bitte"))

        bridge._handler.handle_remote_command.assert_not_called()
        assert any("nicht automatisch" in t.lower() for _, t in ch._sent_texts)
        assert store.get(USER) is None

    run_async(_test())


# --- Absage / Nicht-Bestätigung -------------------------------------------


def test_cancel_clears_and_acknowledges() -> None:
    async def _test() -> None:
        store = PendingInitiativeStore()
        store.set(USER, PendingInitiative(proposed_command=PROPOSED, question="?"))
        remote = MagicMock()
        ch, bridge, store = _make_bridge(store=store, remote_commands=remote)
        bridge._handler.handle_remote_command = AsyncMock()

        await bridge._handle_message(_make_msg("nein"))

        assert store.get(USER) is None
        assert any("lasse ich" in t.lower() for _, t in ch._sent_texts)
        remote.parse_command.assert_not_called()
        bridge._handler.handle_remote_command.assert_not_called()

    run_async(_test())


def test_other_discards_initiative_and_processes_normally() -> None:
    async def _test() -> None:
        store = PendingInitiativeStore()
        store.set(USER, PendingInitiative(proposed_command=PROPOSED, question="?"))
        remote = MagicMock()
        remote.parse_command.return_value = None
        remote.suggest_command.return_value = None
        ch, bridge, store = _make_bridge(store=store, remote_commands=remote)
        bridge._handler.handle_assistant_message = AsyncMock()

        await bridge._handle_message(_make_msg("wie spaet ist es"))

        # Vorschlag verworfen ...
        assert store.get(USER) is None
        # ... und die Nachricht ganz normal weiterverarbeitet.
        remote.parse_command.assert_called_once_with("wie spaet ist es")
        bridge._handler.handle_assistant_message.assert_called_once()

    run_async(_test())


# --- Round-Trip ------------------------------------------------------------


def test_full_round_trip_propose_then_confirm() -> None:
    async def _test() -> None:
        store = PendingInitiativeStore()
        remote = MagicMock()
        # Nur der vorgeschlagene Kalender-Command parst zu einem Command;
        # die Turn-1-Nachricht nicht.
        remote.parse_command.side_effect = lambda text: (
            "termin_create" if "termin" in text else None
        )
        remote.suggest_command.return_value = None
        ch, bridge, store = _make_bridge(
            assistant=_assistant(_propose_result()),
            store=store,
            remote_commands=remote,
        )
        bridge._handler.handle_remote_command = AsyncMock()

        # Turn 1: Saleria schlägt vor -> Initiative abgelegt
        await bridge._handle_message(_make_msg("fasse die mail zusammen"))
        assert store.get(USER) is not None

        # Turn 2: kurze Bestätigung -> Command läuft
        await bridge._handle_message(_make_msg("ja bitte"))
        bridge._handler.handle_remote_command.assert_called_once()
        _, called_cmd = bridge._handler.handle_remote_command.call_args.args
        assert called_cmd == "termin_create"
        assert store.get(USER) is None

    run_async(_test())


# --- #1661: Volltext-Vorschlag der Mailsuche (CommandResult.proposed_command) -


def _mail(subject: str = "Ihr Paket von Amazon") -> MagicMock:
    from datetime import datetime

    m = MagicMock()
    m.msg_id = "7"
    m.subject = subject
    m.sender = "Hermes <noreply@hermes.de>"
    m.date = datetime(2026, 12, 1, 9, 0)
    return m


def _mail_bridge() -> tuple[
    MockChannel, MatrixBridge, PendingInitiativeStore, MagicMock, MagicMock
]:
    """Bridge mit ECHTEM Router + Mail-/Kalender-Handler (Clients gemockt).

    Absendersuche (sender=...) liefert 0 Treffer, die freie Suche 1 Treffer.
    """
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    email = MagicMock()
    email.search.side_effect = lambda query="", *a, sender=None, **kw: (
        [] if sender else [_mail()]
    )
    email.format_mails.return_value = "#7 Hermes: Ihr Paket von Amazon"
    email.format_mails_detailed.return_value = "Von: Hermes ..."
    cal = MagicMock()
    cal.get_events_range.return_value = []
    cal.format_events.return_value = "Keine Termine."
    rc = RemoteCommandHandler(ctx=HandlerContext(email_client=email, calendar=cal))
    ch, bridge, store = _make_bridge(remote_commands=rc, assistant=MagicMock())
    return ch, bridge, store, email, cal


def _texts(ch: MockChannel) -> list[str]:
    return [t for _, t in ch._sent_texts]


def test_mail_sender_zero_hits_stores_initiative_not_confirmation() -> None:
    async def _test() -> None:
        ch, bridge, store, email, _ = _mail_bridge()

        await bridge._handle_message(_make_msg("such mal die Mail von Amazon"))

        assert _texts(ch) == [
            "Keine Mail von 'Amazon' im Posteingang der letzten 90 Tage. "
            "Soll ich im ganzen Text suchen?"
        ]
        initiative = store.get(USER)
        assert initiative is not None
        assert initiative.proposed_command == "mail suche Amazon"
        assert bridge._pending.get(USER) is None  # keine blockierende Aktion

    run_async(_test())


def test_mail_fulltext_confirm_runs_free_search() -> None:
    async def _test() -> None:
        ch, bridge, store, email, _ = _mail_bridge()
        await bridge._handle_message(_make_msg("such mal die Mail von Amazon"))

        await bridge._handle_message(_make_msg("ja"))

        assert store.get(USER) is None
        last = email.search.call_args
        assert last.args == ("Amazon",)
        assert last.kwargs["sender"] is None and last.kwargs["content"] is None
        assert _texts(ch)[-1].startswith(
            "Suche 'Amazon' (Betreff/Absender/Text) – Posteingang, 90 Tage: 1 Treffer:"
        )

    run_async(_test())


def test_mail_proposal_other_message_routed_normally_without_block() -> None:
    """FL1: Rueckfrage ignorieren -> naechster Command laeuft normal."""

    async def _test() -> None:
        ch, bridge, store, email, cal = _mail_bridge()
        await bridge._handle_message(_make_msg("such mal die Mail von Amazon"))

        await bridge._handle_message(_make_msg("zeig meine termine"))

        assert store.get(USER) is None
        cal.get_events_range.assert_called_once()
        assert _texts(ch)[-1].startswith("Termine heute:")
        assert not any("offene Aktion" in t for t in _texts(ch))
        # Keine Volltextsuche ausgeloest
        assert email.search.call_count == 1

    run_async(_test())


def test_mail_proposal_cancel() -> None:
    async def _test() -> None:
        ch, bridge, store, email, _ = _mail_bridge()
        await bridge._handle_message(_make_msg("such mal die Mail von Amazon"))

        await bridge._handle_message(_make_msg("nein"))

        assert store.get(USER) is None
        assert _texts(ch)[-1] == "Ok, dann lasse ich das."
        assert email.search.call_count == 1

    run_async(_test())


def test_mail_proposal_expired_ja_is_normal_message() -> None:
    async def _test() -> None:
        ch, bridge, store, email, _ = _mail_bridge()
        bridge._handler.handle_assistant_message = AsyncMock()
        await bridge._handle_message(_make_msg("such mal die Mail von Amazon"))
        initiative = store.get(USER)
        assert initiative is not None
        initiative.created_at -= initiative.ttl + 1  # TTL abgelaufen

        await bridge._handle_message(_make_msg("ja"))

        assert store.get(USER) is None
        assert email.search.call_count == 1  # keine Volltextsuche
        bridge._handler.handle_assistant_message.assert_called_once()

    run_async(_test())


# --- #1689 E8: mehrdeutiges termin_create als Vorschlag ----------------------


def _termin_bridge(
    assistant: MagicMock | None = None,
) -> tuple[MockChannel, MatrixBridge, PendingInitiativeStore, MagicMock]:
    """Bridge mit ECHTEM Router + Kalender-Handler (Client gemockt)."""
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    cal = MagicMock()
    created = MagicMock()
    created.format_short.return_value = "ganztags mit Lisa"
    cal.create_event.return_value = created
    cal.get_events_range.return_value = []
    cal.format_events.return_value = "Keine Termine."
    rc = RemoteCommandHandler(ctx=HandlerContext(calendar=cal))
    ch, bridge, store = _make_bridge(
        remote_commands=rc, assistant=assistant or MagicMock()
    )
    return ch, bridge, store, cal


_AMBIGUOUS = "termin mit Lisa 05.12.2099"  # Zukunft: kein D4-Hinweis (#1735)


def test_e8_ambiguous_create_stores_proposal_not_event() -> None:
    async def _test() -> None:
        ch, bridge, store, cal = _termin_bridge()
        await bridge._handle_message(_make_msg(_AMBIGUOUS))

        cal.create_event.assert_not_called()
        assert _texts(ch)[-1].startswith("Soll ich 'mit Lisa' am Sa 05.12.")
        initiative = store.get(USER)
        assert initiative is not None
        assert initiative.proposed_command == "termin eintragen: mit Lisa 2099-12-05"

    run_async(_test())


def test_e8_ja_creates_exactly_once_without_new_proposal() -> None:
    async def _test() -> None:
        ch, bridge, store, cal = _termin_bridge()
        await bridge._handle_message(_make_msg(_AMBIGUOUS))

        await bridge._handle_message(_make_msg("ja"))

        cal.create_event.assert_called_once()
        assert cal.create_event.call_args.kwargs["summary"] == "mit Lisa"
        assert store.get(USER) is None  # kein neuer Vorschlag -> keine Schleife
        # #1758 F12: Datum steht in der Bestaetigung
        assert _texts(ch)[-1] == "Termin erstellt am Sa 05.12.2099: ganztags mit Lisa"

        # ein zweites "ja" legt nichts mehr an
        bridge._handler.handle_assistant_message = AsyncMock()
        await bridge._handle_message(_make_msg("ja"))
        cal.create_event.assert_called_once()

    run_async(_test())


def test_e8_other_message_discards_proposal() -> None:
    async def _test() -> None:
        ch, bridge, store, cal = _termin_bridge()
        await bridge._handle_message(_make_msg(_AMBIGUOUS))

        await bridge._handle_message(_make_msg("zeig meine termine"))

        assert store.get(USER) is None
        cal.create_event.assert_not_called()
        assert _texts(ch)[-1].startswith("Termine heute:")

    run_async(_test())


def test_e8_nein_cancels() -> None:
    async def _test() -> None:
        ch, bridge, store, cal = _termin_bridge()
        await bridge._handle_message(_make_msg(_AMBIGUOUS))

        await bridge._handle_message(_make_msg("nein"))

        assert store.get(USER) is None
        cal.create_event.assert_not_called()
        assert _texts(ch)[-1] == "Ok, dann lasse ich das."

    run_async(_test())


def test_e8_unambiguous_create_is_immediate() -> None:
    async def _test() -> None:
        ch, bridge, store, cal = _termin_bridge()
        await bridge._handle_message(_make_msg("termin: Zahnarzt 05.12.2099 14:00"))

        cal.create_event.assert_called_once()
        assert store.get(USER) is None

    run_async(_test())


def test_e8_llm_remote_command_creates_immediately() -> None:
    """LLM-Pfad ist nicht Teil von E8: remote_command legt sofort an."""

    async def _test() -> None:
        assistant = _assistant(
            AssistantResult(
                response="Ich trage es ein.",
                action_executed="remote_command",
                action_success=True,
                action_params={"command": _AMBIGUOUS},
            )
        )
        ch, bridge, store, cal = _termin_bridge(assistant=assistant)
        await bridge._handle_message(_make_msg("trag mir lisa am samstag ein"))

        cal.create_event.assert_called_once()
        assert store.get(USER) is None
        assert not any(t.startswith("Soll ich") for t in _texts(ch))

    run_async(_test())


# --- #1788 STOPP-3: contact_add über Initiative überschreibt nichts ---------


def test_confirmed_contact_add_for_existing_name_changes_nothing(
    tmp_path: Path,
) -> None:
    """propose_action "kontakt: Lisa, adresse=…" (z.B. aus einer Mail) + "ja":
    Lisa bleibt bytegleich. Echter Router, echter Kontakt-Handler, echte DB."""
    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler
    from elder_berry.tools.contact_store import ContactStore

    async def _test() -> None:
        contacts = ContactStore(db_path=tmp_path / "c.db")
        contacts.add(
            "",
            "Lisa",
            formality="locker",
            address="Alte Str. 1, 04109 Leipzig",
            phones='[{"type": "cell", "number": "0170 1"}]',
            emails='[{"type": "home", "email": "l@x.de"}]',
        )
        row_sql = "SELECT * FROM contacts WHERE name = 'Lisa'"
        before = contacts._conn.execute(row_sql).fetchone()

        rc = RemoteCommandHandler(ctx=HandlerContext(contact_store=contacts))
        store = PendingInitiativeStore()
        store.set(
            USER,
            PendingInitiative(
                proposed_command="kontakt: Lisa, adresse=Fremde Str. 9, 12345 X",
                question="Soll ich Lisa als Kontakt speichern?",
            ),
        )
        ch, bridge, store = _make_bridge(
            store=store, remote_commands=rc, assistant=MagicMock()
        )

        await bridge._handle_message(_make_msg("ja"))

        assert contacts._conn.execute(row_sql).fetchone() == before
        assert "gibt es schon" in _texts(ch)[-1]
        assert store.get(USER) is None

    run_async(_test())
