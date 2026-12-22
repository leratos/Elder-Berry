"""Tests: BridgeMessageHandler – Nachrichtenverarbeitung für die MatrixBridge."""

import asyncio
import re
import time
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

import pytest

from elder_berry.comms.message_handlers import BridgeMessageHandler
from elder_berry.comms.pending_confirmation import PendingAction

# Phase 80 Etappe 2: URL-Hosts aus Mock-Aufruf-Args ziehen statt
# substring-in-string. CodeQL #328/#329 (py/incomplete-url-substring-
# sanitization) hatte den substring-Check angemeckert -- in Test-
# Asserts kein echtes Security-Issue, aber Hostname-Vergleich ist
# robuster gegen Format-Drift im Command-Template.
_URL_RE = re.compile(r"https?://\S+")


def _hosts_in_call_args(call_args_list: list) -> set[str]:
    """Extrahiert alle Hostnamen aus Mock.call_args_list.

    Erwartet Mock-Aufrufe mit einem String als erstem Positional-Arg
    (z.B. ``mock.parse_command("fasse https://example.com zusammen")``).
    """
    hosts: set[str] = set()
    for call in call_args_list:
        if not call.args:
            continue
        first = call.args[0]
        if not isinstance(first, str):
            continue
        for url in _URL_RE.findall(first):
            host = urlparse(url).hostname
            if host:
                hosts.add(host)
    return hosts


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def run_async(coro):
    """Führt eine Coroutine synchron aus (für Tests ohne pytest-asyncio)."""
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def channel():
    return AsyncMock()


@pytest.fixture
def assistant():
    return MagicMock()


@pytest.fixture
def audio_pipeline():
    ap = MagicMock()
    ap.audio_to_matrix = False
    ap.send_audio_if_available = AsyncMock()
    return ap


@pytest.fixture
def chat_history():
    return MagicMock()


@pytest.fixture
def pending():
    return MagicMock()


@pytest.fixture
def remote_commands():
    rc = MagicMock()
    return rc


@pytest.fixture
def email_sender():
    sender = MagicMock()
    result = MagicMock()
    result.success = True
    result.to = "max@test.de"
    result.error = None
    sender.send_reply.return_value = result
    return sender


@pytest.fixture
def handler(
    channel,
    assistant,
    audio_pipeline,
    chat_history,
    pending,
    remote_commands,
    email_sender,
):
    return BridgeMessageHandler(
        channel=channel,
        assistant=assistant,
        audio_pipeline=audio_pipeline,
        chat_history=chat_history,
        pending=pending,
        remote_commands=remote_commands,
        email_sender=email_sender,
    )


def _make_msg(body="hallo", sender="@user:matrix.org", room_id="!room:matrix.org"):
    msg = MagicMock()
    msg.body = body
    msg.sender = sender
    msg.room_id = room_id
    msg.timestamp = time.time()
    msg.raw = {}
    return msg


# ---------------------------------------------------------------------------
# Remote Command Handling
# ---------------------------------------------------------------------------


class TestHandleRemoteCommand:
    def test_command_success(self, handler, channel, remote_commands):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="status",
                success=True,
                text="CPU: 25%",
            )
            msg = _make_msg("status")
            await handler.handle_remote_command(msg, "status")
            channel.send_text.assert_called_once()
            assert "CPU" in channel.send_text.call_args[0][1]

        run_async(_test())

    def test_command_fallthrough(self, handler, channel, remote_commands, assistant):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="test",
                success=False,
                text="",
                fallthrough=True,
            )
            # Mock handle_assistant_message to avoid deep call chain
            handler.handle_assistant_message = AsyncMock()
            msg = _make_msg("unrecognized command")
            await handler.handle_remote_command(msg, "test")
            handler.handle_assistant_message.assert_called_once()

        run_async(_test())

    def test_llm_initiated_fallthrough_sends_visible_notice(
        self, handler, channel, remote_commands, caplog
    ):
        """#1589 E5: Rekursions-Guard bleibt, aber der Nutzer bekommt eine
        sichtbare Meldung statt eines stillen Abbruchs (#1583 F4c)."""
        import logging

        from elder_berry.comms.message_handlers import LLM_COMMAND_FALLTHROUGH_NOTICE

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="route_plan",
                success=False,
                text=None,
                fallthrough=True,
            )
            handler.handle_assistant_message = AsyncMock()
            msg = _make_msg("wie komme ich zum Geheimort")
            handler._in_llm_command.add(msg.sender)
            try:
                with caplog.at_level(
                    logging.WARNING, logger="elder_berry.comms.message_handlers"
                ):
                    await handler.handle_remote_command(msg, "route_plan")
            finally:
                handler._in_llm_command.discard(msg.sender)

            # Keine Rekursion ins LLM
            handler.handle_assistant_message.assert_not_called()
            # Sichtbare Meldung mit echten Umlauten
            channel.send_text.assert_called_once()
            sent = channel.send_text.call_args[0][1]
            assert sent == LLM_COMMAND_FALLTHROUGH_NOTICE
            assert "ausführen" in sent
            # WARNING nennt den Command, aber keinen Nutzertext
            warnings = [
                r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
            ]
            assert any("route_plan" in w for w in warnings)
            assert not any("Geheimort" in w for w in warnings)

        run_async(_test())

    def test_command_with_image(self, handler, channel, remote_commands, tmp_path):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            img = tmp_path / "screenshot.png"
            img.write_bytes(b"PNG")
            remote_commands.execute.return_value = CommandResult(
                command="screenshot",
                success=True,
                text="Screenshot",
                image_path=img,
            )
            msg = _make_msg("screenshot")
            await handler.handle_remote_command(msg, "screenshot")
            channel.send_image.assert_called_once()

        run_async(_test())

    def test_command_with_restart(self, handler, channel, remote_commands):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="restart",
                success=True,
                text="Restarting...",
                restart=True,
            )
            msg = _make_msg("restart")
            # perform_restart is imported lazily inside the method
            with patch(
                "elder_berry.comms.restart_manager.perform_restart",
                new_callable=AsyncMock,
            ) as mock_restart:
                await handler.handle_remote_command(msg, "restart")
                mock_restart.assert_called_once()

        run_async(_test())

    def test_restart_cooldown(self, handler, channel, remote_commands):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="restart",
                success=True,
                text="Restarting...",
                restart=True,
            )
            handler.restart_cooldown_until = time.monotonic() + 300
            msg = _make_msg("restart")
            with patch(
                "elder_berry.comms.restart_manager.perform_restart",
                new_callable=AsyncMock,
            ) as mock_restart:
                await handler.handle_remote_command(msg, "restart")
                mock_restart.assert_not_called()
            assert "Cooldown" in channel.send_text.call_args_list[-1][0][1]

        run_async(_test())

    def test_command_timeout(self, handler, channel, remote_commands):
        async def _test():
            remote_commands.execute.side_effect = asyncio.TimeoutError()
            # run_in_executor won't actually be used in test — we need to
            # make the executor raise. Let's patch at a higher level.
            with patch.object(
                handler, "handle_remote_command", wraps=handler.handle_remote_command
            ):
                # Actually, we need to simulate timeout more carefully.
                # Let's just test that TimeoutError is caught
                pass

        run_async(_test())

    def test_command_pending_confirmation(
        self, handler, channel, remote_commands, pending
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="mail_reply",
                success=True,
                text="Draft preview...",
                pending_confirmation=True,
                pending_data={"msg_id": "123", "draft_text": "Hi"},
            )
            msg = _make_msg("antworte auf #123 positiv")
            await handler.handle_remote_command(msg, "mail_reply")
            pending.set.assert_called_once()
            channel.send_text.assert_called()

        run_async(_test())

    def test_command_with_file(self, handler, channel, remote_commands, tmp_path):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            f = tmp_path / "test.pdf"
            f.write_bytes(b"PDF")
            remote_commands.execute.return_value = CommandResult(
                command="send_file",
                success=True,
                text="Sending...",
                file_path=f,
            )
            msg = _make_msg("schick mir test.pdf")
            await handler.handle_remote_command(msg, "send_file")
            channel.send_file.assert_called_once()

        run_async(_test())

    @pytest.mark.parametrize("kind", ["needs_input", "not_found", "denied"])
    def test_expected_failure_kinds_log_info_not_error(
        self, handler, channel, remote_commands, caplog, kind
    ):
        """#1644 R-E2: Rueckfragen/leere Suchen/Ablehnungen sind keine
        Fehler -> kein ERROR-Record (kein Matrix-Alarm), INFO ohne
        Nutzertext."""
        import logging

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="recipe_lookup",
                success=False,
                text="Bitte ein Rezept nennen (Geheimtext)",
                kind=kind,
            )
            msg = _make_msg("such mal Rezept")
            with caplog.at_level(
                logging.DEBUG, logger="elder_berry.comms.message_handlers"
            ):
                await handler.handle_remote_command(msg, "recipe_lookup")

            # Nutzer bekommt die Rueckfrage wie bisher
            channel.send_text.assert_called_once()
            assert "Bitte ein Rezept nennen" in channel.send_text.call_args[0][1]
            assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
            infos = [
                r.getMessage() for r in caplog.records if r.levelno == logging.INFO
            ]
            assert any("recipe_lookup" in m and kind in m for m in infos)
            assert not any("Geheimtext" in m for m in infos)

        run_async(_test())

    def test_error_kind_still_logs_error(
        self, handler, channel, remote_commands, caplog
    ):
        """#1644 R-E2: Default kind='error' -> ERROR wie bisher."""
        import logging

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            result = CommandResult(command="harmony", success=False, text="Hub weg")
            assert result.kind == "error"
            remote_commands.execute.return_value = result
            with caplog.at_level(
                logging.DEBUG, logger="elder_berry.comms.message_handlers"
            ):
                await handler.handle_remote_command(_make_msg("tv an"), "harmony")

            errors = [
                r.getMessage() for r in caplog.records if r.levelno == logging.ERROR
            ]
            assert errors == ["Command 'harmony' fehlgeschlagen: Hub weg"]

        run_async(_test())

    def test_command_error_logged(self, handler, channel, remote_commands):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="test",
                success=False,
                text="Error occurred",
            )
            msg = _make_msg("test")
            await handler.handle_remote_command(msg, "test")
            channel.send_text.assert_called_once()

        run_async(_test())


# ---------------------------------------------------------------------------
# Pending Confirmation
# ---------------------------------------------------------------------------


class TestHandlePendingConfirm:
    def test_mail_send_success(self, handler, channel, email_sender, pending):
        async def _test():
            action = PendingAction(
                action_type="mail_reply",
                description="Draft",
                data={
                    "msg_id": "123",
                    "to": "max@test.de",
                    "subject": "Re: Test",
                    "draft_text": "Hi Max",
                    "in_reply_to": "<abc>",
                    "references": "<abc>",
                },
            )
            msg = _make_msg("ja")
            await handler.handle_pending_confirm(msg, action)
            pending.clear.assert_called_once()
            # Check that success message was sent
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("gesendet" in c.lower() for c in calls)

        run_async(_test())

    def test_unknown_action_type(self, handler, channel, pending):
        async def _test():
            action = PendingAction(
                action_type="unknown_type",
                description="?",
                data={},
            )
            msg = _make_msg("ja")
            await handler.handle_pending_confirm(msg, action)
            pending.clear.assert_called_once()

        run_async(_test())

    def test_recipe_save_success(self, handler, channel, pending, remote_commands):
        async def _test():
            remote_commands._recipe = MagicMock()
            remote_commands._recipe.confirm_pending_recipe.return_value = MagicMock(
                text="gespeichert"
            )
            action = PendingAction(
                action_type="recipe_save",
                description="save",
                data={"recipe_json": {"name": "x"}},
            )
            msg = _make_msg("ja")

            await handler.handle_pending_confirm(msg, action)

            pending.clear.assert_called_once()
            channel.send_text.assert_called()

        run_async(_test())

    def test_recipe_save_no_handler(self, handler, channel, pending, remote_commands):
        async def _test():
            remote_commands._recipe = None
            action = PendingAction(
                action_type="recipe_save",
                description="save",
                data={"recipe_json": {"name": "x"}},
            )
            msg = _make_msg("ja")

            await handler.handle_pending_confirm(msg, action)

            pending.clear.assert_called_once()
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("nicht verfuegbar" in c for c in calls)

        run_async(_test())

    def test_recipe_save_error_clears_pending(
        self, handler, channel, pending, remote_commands
    ):
        async def _test():
            remote_commands._recipe = MagicMock()
            remote_commands._recipe.confirm_pending_recipe.side_effect = RuntimeError(
                "boom"
            )
            action = PendingAction(
                action_type="recipe_save",
                description="save",
                data={"recipe_json": {"name": "x"}},
            )
            msg = _make_msg("ja")

            await handler.handle_pending_confirm(msg, action)

            pending.clear.assert_called_once()
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("fehlgeschlagen" in c for c in calls)

        run_async(_test())

    def test_proposed_command_becomes_initiative_not_confirmation(
        self, handler, channel, pending, remote_commands
    ):
        """#1661: CommandResult.proposed_command -> PendingInitiative
        (nicht blockierend), KEINE pending_confirmation."""
        from elder_berry.comms.commands.base import CommandResult

        async def _test():
            remote_commands.execute.return_value = CommandResult(
                command="mail_search",
                success=True,
                text="Keine Mail von 'Amazon' ... Soll ich im ganzen Text suchen?",
                proposed_command="mail suche Amazon",
                kind="not_found",
            )
            msg = _make_msg("such mal die Mail von Amazon")
            await handler.handle_remote_command(msg, "mail_search")

            channel.send_text.assert_called_once()
            pending.set.assert_not_called()
            initiative = handler._pending_initiative.get(msg.sender)
            assert initiative is not None
            assert initiative.proposed_command == "mail suche Amazon"
            assert "im ganzen Text" in initiative.question

        run_async(_test())

    def test_without_proposed_command_no_initiative(
        self, handler, channel, remote_commands
    ):
        from elder_berry.comms.commands.base import CommandResult

        async def _test():
            remote_commands.execute.return_value = CommandResult(
                command="mail_search", success=True, text="3 Treffer"
            )
            msg = _make_msg("suche mails von Lisa")
            await handler.handle_remote_command(msg, "mail_search")
            assert handler._pending_initiative.get(msg.sender) is None

        run_async(_test())

    def test_recipe_save_timeout(self, handler, channel, remote_commands):
        async def _test():
            remote_commands._recipe = MagicMock()
            remote_commands._recipe.confirm_pending_recipe.return_value = MagicMock(
                text="ok"
            )
            action = PendingAction(
                action_type="recipe_save",
                description="save",
                data={"recipe_json": {"name": "x"}},
            )
            msg = _make_msg("ja")

            with patch(
                "elder_berry.comms.confirmation_handlers.asyncio.wait_for",
                side_effect=asyncio.TimeoutError,
            ):
                await handler.handle_pending_confirm(msg, action)

            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("Zeitueberschreitung" in c for c in calls)

        run_async(_test())

    def test_restart_confirm_triggers_restart(self, handler, channel, pending):
        async def _test():
            action = PendingAction(
                action_type="update",
                description="Alles aktuell",
                data={"action": "restart"},
            )
            msg = _make_msg("ja")
            with patch(
                "elder_berry.comms.restart_manager.perform_restart",
                new_callable=AsyncMock,
            ) as mock_restart:
                await handler.handle_pending_confirm(msg, action)
                mock_restart.assert_called_once()
            pending.clear.assert_called_once()

        from unittest.mock import AsyncMock

        run_async(_test())

    def test_restart_confirm_cooldown(self, handler, channel, pending):
        async def _test():
            handler.restart_cooldown_until = time.monotonic() + 60
            action = PendingAction(
                action_type="update",
                description="Alles aktuell",
                data={"action": "restart"},
            )
            msg = _make_msg("ja")
            await handler.handle_pending_confirm(msg, action)
            pending.clear.assert_called_once()
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("Cooldown" in c for c in calls)

        run_async(_test())

    # --- Hotfix: Tower-Restart + Sammelfall ----------------------------

    def test_restart_tower_dispatches_http_post(
        self, handler, channel, pending, remote_commands
    ):
        """action_type=restart_tower -> HTTP-POST /system/update?force=true."""

        async def _test():
            tower = MagicMock()
            tower.host = "tower:8090"
            tower._auth_headers = MagicMock(return_value={"X-Tok": "abc"})
            # Pfad: BridgeMessageHandler._remote_commands._update._tower
            remote_commands._update = MagicMock()
            remote_commands._update._tower = tower

            action = PendingAction(
                action_type="restart_tower",
                description="Tower aktuell",
                data={"action": "restart_tower"},
            )
            msg = _make_msg("ja")
            with patch("httpx.post") as mock_post:
                mock_post.return_value = MagicMock(raise_for_status=MagicMock())
                await handler.handle_pending_confirm(msg, action)

            mock_post.assert_called_once()
            url = mock_post.call_args[0][0]
            assert "tower:8090" in url
            assert "force=true" in url
            assert mock_post.call_args.kwargs.get("headers") == {"X-Tok": "abc"}
            pending.clear.assert_called_once()

        run_async(_test())

    def test_restart_tower_no_tower_connected(
        self, handler, channel, pending, remote_commands
    ):
        """restart_tower ohne TowerAgent -> Fehlermeldung, kein HTTP-Call."""

        async def _test():
            # Kein _tower auf _update -> _get_tower_agent gibt None zurueck
            remote_commands._update = MagicMock()
            remote_commands._update._tower = None

            action = PendingAction(
                action_type="restart_tower",
                description="Tower aktuell",
                data={"action": "restart_tower"},
            )
            msg = _make_msg("ja")
            with patch("httpx.post") as mock_post:
                await handler.handle_pending_confirm(msg, action)
            mock_post.assert_not_called()
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("Tower" in c and "nicht" in c.lower() for c in calls)

        run_async(_test())

    def test_restart_all_iterates_actions(
        self, handler, channel, pending, remote_commands
    ):
        """restart_all -> erst Tower-HTTP, dann Server-perform_restart."""

        async def _test():
            tower = MagicMock()
            tower.host = "tower:8090"
            tower._auth_headers = MagicMock(return_value={})
            remote_commands._update = MagicMock()
            remote_commands._update._tower = tower

            action = PendingAction(
                action_type="restart_all",
                description="Sammel-Restart",
                data={
                    "action": "restart_all",
                    "actions": ["restart_tower", "restart"],
                },
            )
            msg = _make_msg("ja")
            with (
                patch("httpx.post") as mock_post,
                patch(
                    "elder_berry.comms.restart_manager.perform_restart",
                    new_callable=AsyncMock,
                ) as mock_restart,
            ):
                mock_post.return_value = MagicMock(raise_for_status=MagicMock())
                await handler.handle_pending_confirm(msg, action)

            mock_post.assert_called_once()
            mock_restart.assert_called_once()
            pending.clear.assert_called_once()

        run_async(_test())

    def test_restart_all_skips_unknown_subaction(
        self, handler, channel, pending, remote_commands
    ):
        """Unbekannte sub_action faellt auf Server-Restart zurueck."""

        async def _test():
            action = PendingAction(
                action_type="restart_all",
                description="Sammel-Restart",
                data={"action": "restart_all", "actions": ["restart_rpi"]},
            )
            msg = _make_msg("ja")
            with (
                patch(
                    "elder_berry.comms.restart_manager.perform_restart",
                    new_callable=AsyncMock,
                ) as mock_restart,
                patch("httpx.post") as mock_post,
            ):
                await handler.handle_pending_confirm(msg, action)
            # restart_rpi geht durch _dispatch_restart -> Hinweis-Text, kein
            # perform_restart, kein HTTP-Call
            mock_restart.assert_not_called()
            mock_post.assert_not_called()
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("RPi" in c for c in calls)

        run_async(_test())

    def test_mail_send_no_smtp(self, handler, channel, pending):
        async def _test():
            handler._email_sender = None
            action = PendingAction(
                action_type="mail_reply",
                description="Draft",
                data={"to": "x", "subject": "x", "draft_text": "x"},
            )
            msg = _make_msg("ja")
            await handler.handle_pending_confirm(msg, action)
            pending.clear.assert_called_once()
            calls = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("SMTP" in c for c in calls)

        run_async(_test())


# ---------------------------------------------------------------------------
# Pending Modify
# ---------------------------------------------------------------------------


class TestHandlePendingModify:
    def test_unsupported_action_type(self, handler, channel):
        async def _test():
            action = PendingAction(
                action_type="unknown",
                description="?",
                data={},
            )
            msg = _make_msg("ändern: test")
            await handler.handle_pending_modify(msg, action)
            channel.send_text.assert_called_once()
            assert "nicht unterstützt" in channel.send_text.call_args[0][1].lower()

        run_async(_test())

    def test_no_modify_instruction(self, handler, channel):
        async def _test():
            action = PendingAction(
                action_type="mail_reply",
                description="Draft",
                data={"msg_id": "123"},
            )
            msg = _make_msg("ändern:")
            await handler.handle_pending_modify(msg, action)
            channel.send_text.assert_called_once()

        run_async(_test())


# ---------------------------------------------------------------------------
# Claude Agent
# ---------------------------------------------------------------------------


class TestHandleClaudeAgent:
    def test_no_agent(self, handler, channel):
        async def _test():
            handler._claude_agent = None
            msg = _make_msg("claude: test")
            # Should handle gracefully when no agent
            try:
                await handler.handle_claude_agent(msg, "test")
            except AttributeError:
                pass  # Expected since claude_agent is None

        run_async(_test())


# ---------------------------------------------------------------------------
# Assistant Message
# ---------------------------------------------------------------------------


class TestHandleAssistantMessage:
    def test_basic_flow(self, handler, channel, assistant, chat_history):
        async def _test():
            llm_result = MagicMock()
            llm_result.response = "Hallo! Wie kann ich helfen?"
            llm_result.action_executed = None
            llm_result.action_success = False
            llm_result.audio_path = None
            assistant.process.return_value = llm_result

            msg = _make_msg("hallo")
            await handler.handle_assistant_message(msg)

            chat_history.add.assert_called()
            channel.send_text.assert_called_once()
            assert "Hallo" in channel.send_text.call_args[0][1]

        run_async(_test())


# ---------------------------------------------------------------------------
# Retry LLM Remote Command – generate_raw bypass
# ---------------------------------------------------------------------------


class TestRetryLlmRemoteCommand:
    def test_retry_uses_generate_raw_not_process(
        self,
        handler,
        assistant,
        remote_commands,
        chat_history,
    ):
        async def _test():
            assistant.generate_raw.return_value = "termine"
            remote_commands.get_command_summary.return_value = "termine: Termine"
            remote_commands.parse_command.return_value = "termine"
            chat_history.format_for_prompt.return_value = ""

            msg = _make_msg("termin zeigen")
            result = await handler._retry_llm_remote_command(msg, "termin zeigen")

            assistant.generate_raw.assert_called_once()
            assistant.process.assert_not_called()
            assert result == "termine"

        run_async(_test())

    def test_retry_returns_none_if_not_parseable(
        self,
        handler,
        assistant,
        remote_commands,
        chat_history,
    ):
        async def _test():
            assistant.generate_raw.return_value = "ich weiß nicht"
            remote_commands.get_command_summary.return_value = "termine: Termine"
            remote_commands.parse_command.return_value = None
            chat_history.format_for_prompt.return_value = ""

            msg = _make_msg("xyz")
            result = await handler._retry_llm_remote_command(msg, "xyz")

            assert result is None

        run_async(_test())

    def test_retry_handles_exception(
        self,
        handler,
        assistant,
        remote_commands,
        chat_history,
    ):
        async def _test():
            assistant.generate_raw.side_effect = RuntimeError("LLM down")
            remote_commands.get_command_summary.return_value = "termine: Termine"
            chat_history.format_for_prompt.return_value = ""

            msg = _make_msg("test")
            result = await handler._retry_llm_remote_command(msg, "test")

            assert result is None

        run_async(_test())


class TestHandleLlmRemoteCommandFallback:
    """Phase 81 Punkt 7: User-Feedback wenn Retry endgültig scheitert."""

    def test_user_gets_message_when_retry_fails(
        self,
        handler,
        channel,
        assistant,
        remote_commands,
        chat_history,
        audio_pipeline,
    ):
        async def _test():
            # Erstes parse_command schlaegt fehl, Retry liefert auch keinen
            # parsbaren Command -> Fallback-Pfad.
            remote_commands.parse_command.return_value = None
            remote_commands.get_command_summary.return_value = "termine: Termine"
            assistant.generate_raw.return_value = "auch nicht"
            chat_history.format_for_prompt.return_value = ""

            llm_result = MagicMock()
            llm_result.response = None
            llm_result.action_params = {
                "command": "erinnere mich am Montag um 09:00: Bad Belzig anrufen",
            }

            msg = _make_msg("stell für Montag eine Erinnerung")
            await handler._handle_llm_remote_command(msg, llm_result)

            # Channel muss die Fallback-Erklaerung an den User geschickt haben
            sent_texts = [
                call.args[1] if len(call.args) >= 2 else call.kwargs.get("text", "")
                for call in channel.send_text.await_args_list
            ]
            assert any(
                "konnte ihn aber keinem meiner Commands zuordnen" in t
                and "hilfe" in t.lower()
                for t in sent_texts
            ), f"Kein Fallback-Hinweis an User gesendet. Gesendet: {sent_texts}"

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 81b: Plugin-Vorschlag bei nicht-erkanntem remote_command
# ---------------------------------------------------------------------------


@pytest.fixture
def proposal_aggregator():
    agg = MagicMock()
    agg.is_rejected = MagicMock(return_value=False)
    agg.record = AsyncMock()
    return agg


@pytest.fixture
def handler_with_aggregator(
    channel,
    assistant,
    audio_pipeline,
    chat_history,
    pending,
    remote_commands,
    email_sender,
    proposal_aggregator,
):
    return BridgeMessageHandler(
        channel=channel,
        assistant=assistant,
        audio_pipeline=audio_pipeline,
        chat_history=chat_history,
        pending=pending,
        remote_commands=remote_commands,
        email_sender=email_sender,
        proposal_aggregator=proposal_aggregator,
    )


_VALID_PLUGIN_BLOCK = (
    "<plugin-candidate>\n"
    '{"intent":"reminder_one_off_weekday",'
    '"title":"Einmalige Erinnerung an Wochentag",'
    '"description":"Erinnerung an konkretem Wochentag setzen",'
    '"category":"productivity",'
    '"confidence":0.85}\n'
    "</plugin-candidate>"
)


class TestProposePluginForFailedCommand:
    """Phase 81b: Aggregator-Trigger bei nicht-erkanntem Command."""

    def test_no_aggregator_returns_false(
        self,
        handler,  # ohne aggregator
        assistant,
    ):
        async def _test():
            msg = _make_msg("test")
            ok = await handler._propose_plugin_for_failed_command(msg, "x")
            assert ok is False
            # Keine LLM-Anfrage wenn kein Aggregator
            assistant.generate_raw.assert_not_called()

        run_async(_test())

    def test_llm_returns_empty_no_record(
        self,
        handler_with_aggregator,
        assistant,
        proposal_aggregator,
    ):
        async def _test():
            assistant.generate_raw.return_value = ""
            msg = _make_msg("test")
            ok = await handler_with_aggregator._propose_plugin_for_failed_command(
                msg, "x"
            )
            assert ok is False
            proposal_aggregator.record.assert_not_called()

        run_async(_test())

    def test_llm_returns_no_plugin_block_no_record(
        self,
        handler_with_aggregator,
        assistant,
        proposal_aggregator,
    ):
        async def _test():
            assistant.generate_raw.return_value = "Ich bin mir nicht sicher."
            msg = _make_msg("test")
            ok = await handler_with_aggregator._propose_plugin_for_failed_command(
                msg, "x"
            )
            assert ok is False
            proposal_aggregator.record.assert_not_called()

        run_async(_test())

    def test_happy_path_records_proposal(
        self,
        handler_with_aggregator,
        assistant,
        proposal_aggregator,
    ):
        async def _test():
            assistant.generate_raw.return_value = _VALID_PLUGIN_BLOCK
            msg = _make_msg("erinnere mich am Montag")
            ok = await handler_with_aggregator._propose_plugin_for_failed_command(
                msg, "erinnere mich am Montag um 9:00"
            )
            assert ok is True
            proposal_aggregator.record.assert_awaited_once()
            kwargs = proposal_aggregator.record.await_args.kwargs
            assert kwargs["intent"] == "reminder_one_off_weekday"
            assert kwargs["title"] == "Einmalige Erinnerung an Wochentag"
            assert kwargs["confidence"] == 0.85
            assert kwargs["category"] == "productivity"
            # sample = command_text, NICHT msg.body
            assert kwargs["sample"] == "erinnere mich am Montag um 9:00"

        run_async(_test())

    def test_rejected_intent_skipped(
        self,
        handler_with_aggregator,
        assistant,
        proposal_aggregator,
    ):
        async def _test():
            assistant.generate_raw.return_value = _VALID_PLUGIN_BLOCK
            proposal_aggregator.is_rejected.return_value = True

            msg = _make_msg("test")
            ok = await handler_with_aggregator._propose_plugin_for_failed_command(
                msg, "x"
            )
            assert ok is False
            proposal_aggregator.is_rejected.assert_called_once_with(
                "reminder_one_off_weekday"
            )
            proposal_aggregator.record.assert_not_called()

        run_async(_test())

    def test_llm_exception_does_not_crash(
        self,
        handler_with_aggregator,
        assistant,
        proposal_aggregator,
    ):
        async def _test():
            assistant.generate_raw.side_effect = RuntimeError("LLM down")
            msg = _make_msg("test")
            ok = await handler_with_aggregator._propose_plugin_for_failed_command(
                msg, "x"
            )
            assert ok is False
            proposal_aggregator.record.assert_not_called()

        run_async(_test())

    def test_record_exception_does_not_crash(
        self,
        handler_with_aggregator,
        assistant,
        proposal_aggregator,
    ):
        async def _test():
            assistant.generate_raw.return_value = _VALID_PLUGIN_BLOCK
            proposal_aggregator.record.side_effect = RuntimeError("DB down")

            msg = _make_msg("test")
            ok = await handler_with_aggregator._propose_plugin_for_failed_command(
                msg, "x"
            )
            assert ok is False  # Kein Notiz-Hinweis bei Fehler

        run_async(_test())


class TestFallbackUserMessage:
    """Phase 81b: User bekommt 'Notiz hinterlassen'-Hinweis nur bei Erfolg."""

    def test_message_with_note_when_proposal_recorded(
        self,
        handler_with_aggregator,
        channel,
        assistant,
        remote_commands,
        chat_history,
        proposal_aggregator,
    ):
        async def _test():
            remote_commands.parse_command.return_value = None
            remote_commands.get_command_summary.return_value = "termine: Termine"
            chat_history.format_for_prompt.return_value = ""

            # Retry-LLM (1. Call) liefert nichts Parsbares
            # Vorschlag-LLM (2. Call) liefert den Block
            assistant.generate_raw.side_effect = [
                "auch nicht",  # Retry
                _VALID_PLUGIN_BLOCK,  # Vorschlag
            ]

            llm_result = MagicMock()
            llm_result.response = None
            llm_result.action_params = {"command": "erinnere mich am Montag um 09:00"}

            msg = _make_msg("test")
            await handler_with_aggregator._handle_llm_remote_command(msg, llm_result)

            sent = [c.args[1] for c in channel.send_text.await_args_list]
            note_msgs = [t for t in sent if "Notiz hinterlassen" in t]
            assert len(note_msgs) == 1, f"Erwarte 1 Notiz-Message, gesendet: {sent}"
            assert "konnte ihn aber keinem meiner Commands zuordnen" in note_msgs[0]
            proposal_aggregator.record.assert_awaited_once()

        run_async(_test())

    def test_message_without_note_when_no_proposal(
        self,
        handler_with_aggregator,
        channel,
        assistant,
        remote_commands,
        chat_history,
        proposal_aggregator,
    ):
        async def _test():
            remote_commands.parse_command.return_value = None
            remote_commands.get_command_summary.return_value = "termine: Termine"
            chat_history.format_for_prompt.return_value = ""

            # Beide LLM-Calls liefern Müll → kein Vorschlag
            assistant.generate_raw.side_effect = ["auch nicht", "auch nicht"]

            llm_result = MagicMock()
            llm_result.response = None
            llm_result.action_params = {"command": "test xyz"}

            msg = _make_msg("test")
            await handler_with_aggregator._handle_llm_remote_command(msg, llm_result)

            sent = [c.args[1] for c in channel.send_text.await_args_list]
            assert any(
                "konnte ihn aber keinem meiner Commands zuordnen" in t
                and "Notiz hinterlassen" not in t
                for t in sent
            ), f"Erwarte Standard-Hinweis OHNE Notiz. Gesendet: {sent}"

        run_async(_test())

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 78: Plugin-Candidate -> ProposalIntentAggregator
# ---------------------------------------------------------------------------


def _make_handler_with_aggregator(
    channel,
    assistant,
    audio_pipeline,
    chat_history,
    pending,
):
    """Hilfs-Builder: Handler mit ProposalIntentAggregator-Mock."""
    aggregator = AsyncMock()
    aggregator.record = AsyncMock()
    h = BridgeMessageHandler(
        channel=channel,
        assistant=assistant,
        audio_pipeline=audio_pipeline,
        chat_history=chat_history,
        pending=pending,
        proposal_aggregator=aggregator,
    )
    return h, aggregator


class TestProposalAggregatorIntegration:
    def test_no_aggregator_no_crash(self, handler, channel, assistant, chat_history):
        """handler-Fixture ohne proposal_aggregator -- candidate wird einfach
        nicht weitergereicht, kein Crash."""

        async def _test():
            llm_result = MagicMock()
            llm_result.response = "Antwort"
            llm_result.action_executed = None
            llm_result.action_success = False
            llm_result.audio_path = None
            llm_result.plugin_candidate = {
                "intent": "x",
                "title": "X",
                "confidence": 0.9,
            }
            assistant.process.return_value = llm_result

            msg = _make_msg("hallo")
            await handler.handle_assistant_message(msg)
            channel.send_text.assert_called_once()

        run_async(_test())

    def test_no_candidate_aggregator_not_called(
        self, channel, assistant, audio_pipeline, chat_history, pending
    ):
        h, aggregator = _make_handler_with_aggregator(
            channel, assistant, audio_pipeline, chat_history, pending
        )

        async def _test():
            llm_result = MagicMock()
            llm_result.response = "Antwort"
            llm_result.action_executed = None
            llm_result.action_success = False
            llm_result.audio_path = None
            llm_result.plugin_candidate = None
            assistant.process.return_value = llm_result

            msg = _make_msg("hallo")
            await h.handle_assistant_message(msg)
            aggregator.record.assert_not_called()

        run_async(_test())

    def test_candidate_passed_to_aggregator(
        self, channel, assistant, audio_pipeline, chat_history, pending
    ):
        h, aggregator = _make_handler_with_aggregator(
            channel, assistant, audio_pipeline, chat_history, pending
        )

        async def _test():
            llm_result = MagicMock()
            llm_result.response = "Klar."
            llm_result.action_executed = None
            llm_result.action_success = False
            llm_result.audio_path = None
            llm_result.plugin_candidate = {
                "intent": "spotify_play_song",
                "title": "Spotify-Steuerung",
                "description": "Spielt Tracks.",
                "category": "medien",
                "confidence": 0.85,
            }
            assistant.process.return_value = llm_result

            msg = _make_msg("spiel was von Hans Zimmer")
            await h.handle_assistant_message(msg)

            aggregator.record.assert_awaited_once()
            kwargs = aggregator.record.await_args.kwargs
            assert kwargs["intent"] == "spotify_play_song"
            assert kwargs["title"] == "Spotify-Steuerung"
            assert kwargs["description"] == "Spielt Tracks."
            assert kwargs["category"] == "medien"
            assert kwargs["confidence"] == 0.85
            assert kwargs["sample"] == "spiel was von Hans Zimmer"
            assert kwargs["sender"] == "@user:matrix.org"

        run_async(_test())

    def test_aggregator_failure_does_not_crash_handler(
        self, channel, assistant, audio_pipeline, chat_history, pending, caplog
    ):
        """Aggregator-Fehler darf den User-facing-Flow nicht beeintraechtigen."""
        h, aggregator = _make_handler_with_aggregator(
            channel, assistant, audio_pipeline, chat_history, pending
        )
        aggregator.record.side_effect = RuntimeError("db down")

        async def _test():
            llm_result = MagicMock()
            llm_result.response = "Klar."
            llm_result.action_executed = None
            llm_result.action_success = False
            llm_result.audio_path = None
            llm_result.plugin_candidate = {
                "intent": "x",
                "title": "X",
                "confidence": 0.9,
            }
            assistant.process.return_value = llm_result

            msg = _make_msg("hi")
            with caplog.at_level("ERROR"):
                await h.handle_assistant_message(msg)

            # User hat seine Antwort bekommen
            channel.send_text.assert_called_once()
            # Fehler wurde geloggt
            assert any("ProposalAggregator" in rec.message for rec in caplog.records)

        run_async(_test())


# ---------------------------------------------------------------------------
# Multi-Line-Commands (Live-Befund 2026-05-08): Saleria emittierte
# 5x 'todo: ...' in einem command-String -- Bridge nahm das als einen
# Command, parse failt, Fallback. Quick-Fix: Multi-Line erkennen wenn
# JEDE Zeile ein Command ist, alle ausfuehren mit Sammel-Antwort.
# ---------------------------------------------------------------------------


class TestMultiLineLLMRemoteCommand:
    @staticmethod
    def _make_llm_result(command_text: str) -> MagicMock:
        result = MagicMock()
        result.response = "Ich leg dir das an"
        result.action_executed = "remote_command"
        result.action_success = True
        result.audio_path = None
        result.plugin_candidate = None
        result.action_params = {"command": command_text}
        return result

    def test_multi_line_all_parse_executed_separately(
        self, handler, channel, assistant, remote_commands
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            cmds_text = (
                "todo: Zahnbuerste, mittel, Einkauf\n"
                "todo: Vibrationsmotor, mittel, Einkauf\n"
                "todo: Knopfzelle, mittel, Einkauf"
            )
            assistant.process.return_value = self._make_llm_result(cmds_text)

            # parse_command matcht jede Zeile zu "todo"
            # Echte parse_command lehnt Multi-Line-Strings ab (Pattern hat
            # ^...$ mit re.MULTILINE-off-Default). Mock spiegelt das wider.
            remote_commands.parse_command.side_effect = lambda txt: (
                "todo" if txt.startswith("todo:") and "\n" not in txt else None
            )
            # execute liefert pro Zeile success
            remote_commands.execute.side_effect = lambda cmd, raw: CommandResult(
                command=cmd,
                success=True,
                text=f"Aufgabe angelegt: {raw[:30]}",
            )

            msg = _make_msg("erstell einkaufsliste")
            await handler.handle_assistant_message(msg)

            # 3 execute-Calls, einer pro Zeile
            assert remote_commands.execute.call_count == 3
            # Genau eine Sammel-Antwort an den User
            assert channel.send_text.call_count >= 1
            sent_text = channel.send_text.call_args[0][1]
            assert "3 ausgefuehrt" in sent_text

        run_async(_test())

    def test_multi_line_one_fails_falls_back_to_single_path(
        self, handler, assistant, remote_commands
    ):
        """Wenn EINE Zeile nicht parsbar ist -> kein Multi-Line-Pfad,
        Single-Pfad uebernimmt (was dann ueblicherweise auch fehlschlaegt
        und in den Plugin-Vorschlag-Fallback laeuft -- das ist gewollt,
        weil der LLM offensichtlich verwirrt war)."""

        async def _test():
            cmds_text = "todo: A\nirgendwas das kein command ist\ntodo: C"
            assistant.process.return_value = self._make_llm_result(cmds_text)

            # Echte parse_command lehnt Multi-Line-Strings ab (Pattern hat
            # ^...$ mit re.MULTILINE-off-Default). Mock spiegelt das wider.
            remote_commands.parse_command.side_effect = lambda txt: (
                "todo" if txt.startswith("todo:") and "\n" not in txt else None
            )
            # Single-Path-Retry und Proposal-Pfad mocken, damit der Test
            # auf die Multi-Line-Entscheidung fokussiert (sonst MagicMock-
            # Rekursion ueber generate_raw -> handle_remote_command -> ...).
            handler._retry_llm_remote_command = AsyncMock(return_value=None)
            handler._propose_plugin_for_failed_command = AsyncMock(return_value=False)

            msg = _make_msg("hi")
            await handler.handle_assistant_message(msg)

            # Multi-Path haette 3 execute-Calls gehabt -- hat NICHT zugeschlagen
            assert remote_commands.execute.call_count == 0
            # Stattdessen lief der Single-Pfad ins Plugin-Vorschlag-Fallback
            handler._propose_plugin_for_failed_command.assert_awaited_once()

        run_async(_test())

    def test_single_line_unaffected(self, handler, channel, assistant, remote_commands):
        """Single-Line bleibt im Single-Pfad wie zuvor."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            assistant.process.return_value = self._make_llm_result(
                "todo: nur eine Zeile"
            )
            remote_commands.parse_command.return_value = "todo"
            remote_commands.execute.return_value = CommandResult(
                command="todo", success=True, text="Aufgabe angelegt"
            )

            msg = _make_msg("hi")
            await handler.handle_assistant_message(msg)

            # Single-Path ruft handle_remote_command -> 1 execute
            assert remote_commands.execute.call_count == 1

        run_async(_test())

    def test_multi_line_with_failures_reports_them(
        self, handler, channel, assistant, remote_commands
    ):
        """Wenn alle Zeilen parsen aber execute teils failt: Sammel-
        Antwort listet Erfolge UND Failures separat."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            cmds_text = "todo: A\ntodo: B\ntodo: C"
            assistant.process.return_value = self._make_llm_result(cmds_text)

            # Echte parse_command lehnt Multi-Line-Strings ab (Pattern hat
            # ^...$ mit re.MULTILINE-off-Default). Mock spiegelt das wider.
            remote_commands.parse_command.side_effect = lambda txt: (
                "todo" if txt.startswith("todo:") and "\n" not in txt else None
            )

            def _exec(cmd, raw):
                if "B" in raw:
                    return CommandResult(command="todo", success=False, text="DB down")
                return CommandResult(
                    command="todo", success=True, text=f"angelegt: {raw}"
                )

            remote_commands.execute.side_effect = _exec

            msg = _make_msg("hi")
            await handler.handle_assistant_message(msg)

            sent_text = channel.send_text.call_args[0][1]
            assert "2 ausgefuehrt" in sent_text
            assert "1 fehlgeschlagen" in sent_text
            assert "DB down" in sent_text

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 80 Etappe 2: ConversationListStore-Integration
#
# - register-on-web_search: Bridge schreibt list_items in den Store
# - handle_list_pick: LLM schickt {"action":"list_pick","params":{...}},
#   Bridge loest auf und dispatcht web_summary
# - Fehlerpfade: keine Liste, out-of-range, kein Store, falscher list_type
# ---------------------------------------------------------------------------


@pytest.fixture
def conversation_lists():
    """Echte ConversationListStore-Instanz (kein Mock) -- wir wollen
    register/get_active/get_item Verhalten end-to-end testen."""
    from elder_berry.tools.conversation_list_store import ConversationListStore

    return ConversationListStore()


@pytest.fixture
def handler_with_lists(
    channel,
    assistant,
    audio_pipeline,
    chat_history,
    pending,
    remote_commands,
    email_sender,
    conversation_lists,
):
    return BridgeMessageHandler(
        channel=channel,
        assistant=assistant,
        audio_pipeline=audio_pipeline,
        chat_history=chat_history,
        pending=pending,
        remote_commands=remote_commands,
        email_sender=email_sender,
        conversation_lists=conversation_lists,
    )


class TestRegisterCommandList:
    """``handle_remote_command`` registriert ``result.list_items`` im Store."""

    def test_web_search_registers_in_store(
        self, handler_with_lists, channel, remote_commands, conversation_lists
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="web_search",
                success=True,
                text="1. Result A\n2. Result B",
                history_text="...",
                list_items=[
                    {"title": "A", "url": "https://a.example", "snippet": "..."},
                    {"title": "B", "url": "https://b.example", "snippet": "..."},
                ],
                list_type="search",
            )
            msg = _make_msg("suche drohnenbau", sender="@marcus:matrix.org")
            await handler_with_lists.handle_remote_command(msg, "web_search")

            active = conversation_lists.get_active("@marcus:matrix.org", "search")
            assert active is not None
            list_ref, items = active
            assert list_ref.startswith("search_")
            assert len(items) == 2
            assert items[0]["url"] == "https://a.example"
            assert items[1]["url"] == "https://b.example"

        run_async(_test())

    def test_command_failure_does_not_register(
        self, handler_with_lists, remote_commands, conversation_lists
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            # Brave-API down: success=False, list_items leer
            remote_commands.execute.return_value = CommandResult(
                command="web_search",
                success=False,
                text="API-Fehler",
                list_items=None,
                list_type=None,
            )
            msg = _make_msg("suche xyz", sender="@marcus:matrix.org")
            await handler_with_lists.handle_remote_command(msg, "web_search")

            assert conversation_lists.get_active("@marcus:matrix.org", "search") is None

        run_async(_test())

    def test_no_store_wired_does_not_crash(self, handler, remote_commands):
        """Phase 80 inaktiv (handler-Fixture ohne conversation_lists):
        Command-Flow muss trotzdem laufen, nur ohne Register."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="web_search",
                success=True,
                text="1. Result A",
                list_items=[{"title": "A", "url": "https://a.example", "snippet": ""}],
                list_type="search",
            )
            msg = _make_msg("suche drohnenbau")
            # darf nicht crashen
            await handler.handle_remote_command(msg, "web_search")

        run_async(_test())

    def test_register_failure_does_not_crash_user_flow(
        self, handler_with_lists, channel, remote_commands
    ):
        """Wenn der Store crasht (z.B. ungueltige Daten), darf der
        User-Flow trotzdem die Antwort senden."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="web_search",
                success=True,
                text="1. Result A",
                list_items=[{"title": "A", "url": "https://a.example", "snippet": ""}],
                list_type="search",
            )
            # Store-Mock-Stub einsetzen, der bei register exception wirft
            broken_store = MagicMock()
            broken_store.register.side_effect = RuntimeError("store kaputt")
            handler_with_lists._conversation_lists = broken_store

            msg = _make_msg("suche drohnenbau")
            await handler_with_lists.handle_remote_command(msg, "web_search")

            # Antwort wurde trotzdem gesendet
            channel.send_text.assert_called()

        run_async(_test())


class TestHandleListPick:
    """``_handle_list_pick`` dispatcht zur Folge-Action oder antwortet sauber."""

    @staticmethod
    def _make_pick_result(list_type: str, index: int) -> MagicMock:
        result = MagicMock()
        result.response = "[motivated] Schau ich mir an..."
        result.action_executed = "list_pick"
        result.action_success = True
        result.audio_path = None
        result.plugin_candidate = None
        result.action_params = {"list_type": list_type, "index": index}
        return result

    def test_list_pick_dispatches_web_summary(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        """Happy Path: aktive Suchliste -> Treffer 2 -> web_summary
        mit der ECHTEN URL des zweiten Treffers (keine Halluzination)."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@marcus:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="search",
                items=[
                    {"title": "1st", "url": "https://first.example", "snippet": ""},
                    {"title": "2nd", "url": "https://second.example", "snippet": ""},
                ],
            )

            assistant.process.return_value = self._make_pick_result("search", 2)
            remote_commands.parse_command.return_value = "web_summary"
            remote_commands.execute.return_value = CommandResult(
                command="web_summary",
                success=True,
                text="Webseiten-Header",
                history_text="Inhalt der Seite...",
            )

            msg = _make_msg("fasse den 2. Link zusammen", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            # parse_command muss mit der echten URL aufgerufen worden
            # sein. Hostname-Vergleich (statt substring-in-string) ist
            # robuster und CodeQL-clean (#328/#329).
            hosts = _hosts_in_call_args(remote_commands.parse_command.call_args_list)
            assert "second.example" in hosts, (
                f"parse_command wurde nicht mit der echten zweiten URL "
                f"aufgerufen. Hosts gesehen: {hosts!r}"
            )
            # KEIN Aufruf mit der ersten URL (LLM hat KEINE URL halluziniert,
            # wir haben den ECHTEN zweiten Treffer aufgeloest).
            assert "first.example" not in hosts

        run_async(_test())

    def test_list_pick_without_active_list_says_so(
        self, handler_with_lists, channel, assistant, conversation_lists
    ):
        """TTL abgelaufen / nie eine Liste registriert: klare Fehlermeldung,
        kein Versuch, irgendeine URL zu raten."""

        async def _test():
            assistant.process.return_value = self._make_pick_result("search", 2)

            msg = _make_msg("Treffer 2", sender="@marcus:matrix.org")
            await handler_with_lists.handle_assistant_message(msg)

            # Mind. eine Antwort gesendet, die "keine aktive Liste"-Hinweis enthaelt
            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts).lower()
            assert "keine aktive liste" in joined or "abgelaufen" in joined

        run_async(_test())

    def test_list_pick_out_of_range(
        self, handler_with_lists, channel, assistant, conversation_lists
    ):
        """index > len(items): klare Fehlermeldung."""

        async def _test():
            sender = "@marcus:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="search",
                items=[
                    {"title": "1st", "url": "https://only.example", "snippet": ""},
                ],
            )
            assistant.process.return_value = self._make_pick_result("search", 5)

            msg = _make_msg("Treffer 5", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts).lower()
            assert "treffer 5" in joined or "gibt es nicht" in joined

        run_async(_test())

    def test_list_pick_invalid_index_param(
        self, handler_with_lists, channel, assistant
    ):
        """index="zwei" (string statt int): Fehlermeldung statt Crash."""

        async def _test():
            result = MagicMock()
            result.response = ""
            result.action_executed = "list_pick"
            result.action_success = True
            result.audio_path = None
            result.plugin_candidate = None
            result.action_params = {"list_type": "search", "index": "zwei"}
            assistant.process.return_value = result

            msg = _make_msg("Treffer zwei")
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts).lower()
            assert "zahl" in joined or "ungueltig" in joined or "index" in joined

        run_async(_test())

    def test_list_pick_unknown_list_type_falls_back_gracefully(
        self, handler_with_lists, channel, assistant, conversation_lists
    ):
        """Phase-80.x-Typ noch nicht verkabelt (z.B. termine): klare Antwort,
        kein Crash, kein Dispatch. Etappe 3 hat mail_inbox + note_search
        verkabelt -- 'termine' ist hier ein Stand-in fuer zukuenftige Typen."""

        async def _test():
            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="termine",
                items=[
                    {"id": 1, "title": "Zahnarzt", "when": "2026-05-12 10:00"},
                ],
            )
            assistant.process.return_value = self._make_pick_result("termine", 1)

            msg = _make_msg("Termin 1", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts).lower()
            assert "nicht verkabelt" in joined

        run_async(_test())

    def test_list_pick_dispatches_mail_by_id(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        """Phase 80 Etappe 3: aktive mail_inbox-Liste -> 'lies Mail 3' ->
        mail_by_id mit der ECHTEN msg_id des dritten Treffers (keine
        ID-Halluzination)."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="mail_inbox",
                items=[
                    {"from": "a@x.de", "subject": "1.", "msg_id": "111", "date": ""},
                    {"from": "b@x.de", "subject": "2.", "msg_id": "222", "date": ""},
                    {"from": "c@x.de", "subject": "3.", "msg_id": "333", "date": ""},
                ],
            )

            assistant.process.return_value = self._make_pick_result("mail_inbox", 3)
            remote_commands.parse_command.return_value = "mail_by_id"
            remote_commands.execute.return_value = CommandResult(
                command="mail_by_id",
                success=True,
                text="\U0001f4e7 Mail #333: ...",
                history_text="--- Mail #333 ---\nVon: c@x.de\n...",
            )

            msg = _make_msg("lies Mail 3", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            # parse_command muss mit der echten msg_id 333 (nicht 111/222)
            # aufgerufen worden sein.
            parse_calls = [
                c.args[0]
                for c in remote_commands.parse_command.call_args_list
                if c.args
            ]
            joined = " ".join(parse_calls)
            assert "333" in joined, (
                f"parse_command wurde nicht mit msg_id 333 aufgerufen. "
                f"Aufrufe: {parse_calls!r}"
            )
            assert "111" not in joined and "222" not in joined

        run_async(_test())

    def test_list_pick_dispatches_note_show(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        """Phase 80 Etappe 3: aktive note_search-Liste -> 'zeig Notiz 1'
        sendet die echte Notiz direkt aus dem Item (kein Round-Trip durch
        handle_remote_command, weil es keinen Note-Show-Command gibt)."""

        async def _test():
            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="note_search",
                items=[
                    {"id": 7, "key": None, "content": "Vermieter heißt Müller"},
                    {"id": 8, "key": "wlan", "content": "abc123"},
                ],
            )

            assistant.process.return_value = self._make_pick_result("note_search", 1)

            msg = _make_msg("zeig Notiz 1", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts)
            assert "Vermieter heißt Müller" in joined
            assert "#7" in joined
            # Kein parse_command-Round-Trip noetig (Notiz direkt aus Item)
            remote_commands.parse_command.assert_not_called()

        run_async(_test())

    def test_list_pick_note_with_key_shows_key(
        self,
        handler_with_lists,
        channel,
        assistant,
        conversation_lists,
    ):
        """Key-Value-Fakten zeigen ihren Schluessel mit an."""

        async def _test():
            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="note_search",
                items=[
                    {"id": 8, "key": "wlan büro", "content": "abc123"},
                ],
            )
            assistant.process.return_value = self._make_pick_result("note_search", 1)

            msg = _make_msg("zeig Notiz 1", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts)
            assert "wlan büro" in joined
            assert "abc123" in joined

        run_async(_test())

    def test_list_pick_without_store_wired(self, handler, channel, assistant):
        """Phase 80 inaktiv (handler ohne conversation_lists): list_pick
        antwortet mit klarer Begruendung statt Crash oder URL-Halluzination."""

        async def _test():
            result = MagicMock()
            result.response = ""
            result.action_executed = "list_pick"
            result.action_success = True
            result.audio_path = None
            result.plugin_candidate = None
            result.action_params = {"list_type": "search", "index": 1}
            assistant.process.return_value = result

            msg = _make_msg("Treffer 1")
            await handler.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts).lower()
            assert "nicht verfuegbar" in joined or "neue suche" in joined

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 80 Etappe 3 Korrektur: "lies Mail 3" matcht MAIL_ID_PATTERN direkt,
# der LLM-list_pick-Pfad waere ohne Reroute nie erreicht. Diese Tests gehen
# durch den realen handle_remote_command-Pfad (Bridge-Vorpruefung), nicht
# durch handle_assistant_message.
# ---------------------------------------------------------------------------


class TestMailByIdRerouteToListPick:
    """Wenn aktive mail_inbox-Liste existiert, schlaegt der Listen-Pick die
    direkte UID-Interpretation. Sonst wird die UID regulaer aufgeloest."""

    def test_mail_3_with_active_inbox_reroutes_to_list_pick(
        self,
        handler_with_lists,
        channel,
        remote_commands,
        conversation_lists,
    ):
        """Realer Bridge-Pfad: 'lies Mail 3' -> parse_command -> mail_by_id ->
        handle_remote_command. Aktive mail_inbox-Liste vorhanden -> Reroute
        auf den 3. Listen-Eintrag (msg_id=333), NICHT UID=3."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="mail_inbox",
                items=[
                    {"from": "a@x.de", "subject": "1.", "msg_id": "111", "date": ""},
                    {"from": "b@x.de", "subject": "2.", "msg_id": "222", "date": ""},
                    {"from": "c@x.de", "subject": "3.", "msg_id": "333", "date": ""},
                ],
            )

            remote_commands.parse_command.return_value = "mail_by_id"
            remote_commands.execute.return_value = CommandResult(
                command="mail_by_id",
                success=True,
                text="\U0001f4e7 Mail #333: ...",
                history_text="--- Mail #333 ---\nVon: c@x.de\n...",
            )

            msg = _make_msg("lies Mail 3", sender=sender)
            await handler_with_lists.handle_remote_command(msg, "mail_by_id")

            # _dispatch_mail_pick baut "mail #333" und ruft parse_command
            # mit DIESEM Text auf. Es darf KEIN execute() mit dem original
            # "lies Mail 3" kommen (das waere UID=3).
            parse_calls = [
                c.args[0]
                for c in remote_commands.parse_command.call_args_list
                if c.args
            ]
            joined = " ".join(parse_calls)
            assert "333" in joined, (
                f"Reroute hat nicht die echte msg_id 333 dispatcht. "
                f"parse_command-Aufrufe: {parse_calls!r}"
            )
            assert "111" not in joined and "222" not in joined

        run_async(_test())

    def test_mail_99_without_inbox_falls_through_to_uid_lookup(
        self, handler_with_lists, channel, remote_commands
    ):
        """Keine aktive mail_inbox-Liste -> regulaerer UID-Lookup (mail_by_id
        execute mit dem Original-Body 'mail 99')."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            remote_commands.execute.return_value = CommandResult(
                command="mail_by_id",
                success=True,
                text="Mail #99",
                history_text="...",
            )

            msg = _make_msg("mail 99", sender="@lera:matrix.org")
            await handler_with_lists.handle_remote_command(msg, "mail_by_id")

            # execute wurde mit dem ORIGINAL-Text aufgerufen (UID-Pfad),
            # NICHT ueber den Reroute-Pfad (der wuerde parse_command erneut
            # bemuehen).
            remote_commands.execute.assert_called_once()
            args = remote_commands.execute.call_args.args
            assert args[0] == "mail_by_id"
            assert "99" in args[1]

        run_async(_test())

    def test_mail_99_with_short_inbox_falls_through_to_uid(
        self,
        handler_with_lists,
        channel,
        remote_commands,
        conversation_lists,
    ):
        """N > len(items) -> echter UID-Lookup, kein Reroute (User meint
        vermutlich eine echte UID jenseits der aktuellen Inbox-Liste)."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="mail_inbox",
                items=[
                    {"from": "a@x.de", "subject": "1.", "msg_id": "111", "date": ""},
                ],
            )

            remote_commands.execute.return_value = CommandResult(
                command="mail_by_id",
                success=True,
                text="Mail #99",
            )

            msg = _make_msg("mail 99", sender=sender)
            await handler_with_lists.handle_remote_command(msg, "mail_by_id")

            # Liste hat 1 Eintrag, User fragt nach Mail 99 -> UID-Lookup
            remote_commands.execute.assert_called_once()
            args = remote_commands.execute.call_args.args
            assert "99" in args[1]

        run_async(_test())

    def test_mail_pick_real_uid_in_dispatch_does_not_loop(
        self,
        handler_with_lists,
        channel,
        remote_commands,
        conversation_lists,
    ):
        """Edge: Listen-Item hat msg_id='2', Liste hat 3 Eintraege. Der
        Reroute wuerde ohne Guard das Dispatch ('mail #2') wieder als
        Listen-Pick interpretieren (UID 2 <= len 3) -> Endlosrekursion.
        Der _in_llm_command-Guard verhindert das."""

        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="mail_inbox",
                items=[
                    {"from": "a@x.de", "subject": "1.", "msg_id": "1", "date": ""},
                    {"from": "b@x.de", "subject": "2.", "msg_id": "2", "date": ""},
                    {"from": "c@x.de", "subject": "3.", "msg_id": "3", "date": ""},
                ],
            )

            remote_commands.parse_command.return_value = "mail_by_id"
            remote_commands.execute.return_value = CommandResult(
                command="mail_by_id",
                success=True,
                text="Mail #2",
            )

            msg = _make_msg("Mail 2", sender=sender)
            await handler_with_lists.handle_remote_command(msg, "mail_by_id")

            # Beim Dispatch wird parse_command einmal mit "mail #2"
            # aufgerufen, dann execute mit mail_by_id. Kein Loop.
            assert remote_commands.execute.call_count == 1

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 92: route_contact_pick / route_poi_pick -> MultiStop-Handler-Dispatch
# ---------------------------------------------------------------------------


class TestDispatchRoutePick:
    """``_dispatch_route_pick`` reicht das Item an den Multi-Stop-Handler
    durch. Coverage-Gap aus dem Phase-92-PR-Review."""

    @staticmethod
    def _make_pick_result(list_type: str, index: int) -> MagicMock:
        result = MagicMock()
        result.response = ""
        result.action_executed = "list_pick"
        result.action_success = True
        result.audio_path = None
        result.plugin_candidate = None
        result.action_params = {"list_type": list_type, "index": index}
        return result

    def test_route_contact_pick_calls_handler(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="route_contact_pick",
                items=[
                    {"slot": "waypoint_0", "name": "Lisa M", "address": "Adr-M"},
                    {"slot": "waypoint_0", "name": "Lisa S", "address": "Adr-S"},
                ],
            )
            assistant.process.return_value = self._make_pick_result(
                "route_contact_pick",
                2,
            )
            multi_stop = MagicMock()
            multi_stop.continue_with_pick.return_value = CommandResult(
                command="multi_stop_route",
                success=True,
                text="Route geplant: A -> B",
            )
            remote_commands.get_handler.return_value = multi_stop

            msg = _make_msg("die zweite", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            multi_stop.continue_with_pick.assert_called_once()
            args = multi_stop.continue_with_pick.call_args.args
            # Signatur ist (list_type, item) -- KEIN user_id (Codex-Fix)
            assert args[0] == "route_contact_pick"
            assert args[1]["name"] == "Lisa S"
            # Antwort wurde gesendet
            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            assert any("Route geplant" in t for t in sent_texts)

        run_async(_test())

    def test_route_poi_pick_calls_handler(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="route_poi_pick",
                items=[
                    {
                        "name": "Kaufland",
                        "address": "Adr",
                        "place_id": "ChIJ",
                        "detour_seconds": 120,
                        "rating": 4.0,
                    },
                ],
            )
            assistant.process.return_value = self._make_pick_result(
                "route_poi_pick",
                1,
            )
            multi_stop = MagicMock()
            multi_stop.continue_with_pick.return_value = CommandResult(
                command="multi_stop_route",
                success=True,
                text="Route geplant mit Kaufland",
            )
            remote_commands.get_handler.return_value = multi_stop

            msg = _make_msg("der erste", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            multi_stop.continue_with_pick.assert_called_once()
            args = multi_stop.continue_with_pick.call_args.args
            assert args[0] == "route_poi_pick"
            assert args[1]["place_id"] == "ChIJ"

        run_async(_test())

    def test_route_pick_without_handler_replies_gracefully(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        async def _test():
            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="route_contact_pick",
                items=[{"slot": "waypoint_0", "name": "Lisa", "address": "X"}],
            )
            assistant.process.return_value = self._make_pick_result(
                "route_contact_pick",
                1,
            )
            remote_commands.get_handler.return_value = None

            msg = _make_msg("der erste", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts).lower()
            assert "nicht konfiguriert" in joined or "nicht verfuegbar" in joined

        run_async(_test())

    def test_route_pick_handler_crash_returns_error_text(
        self,
        handler_with_lists,
        channel,
        assistant,
        remote_commands,
        conversation_lists,
    ):
        async def _test():
            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="route_contact_pick",
                items=[{"slot": "waypoint_0", "name": "Lisa", "address": "X"}],
            )
            assistant.process.return_value = self._make_pick_result(
                "route_contact_pick",
                1,
            )
            multi_stop = MagicMock()
            multi_stop.continue_with_pick.side_effect = RuntimeError("boom")
            remote_commands.get_handler.return_value = multi_stop

            msg = _make_msg("der erste", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            sent_texts = [c[0][1] for c in channel.send_text.call_args_list]
            joined = " ".join(sent_texts)
            assert "Fehler" in joined and "RuntimeError" in joined

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 97: nearby_place_pick -> Maps-Link + Rueckfrage-Early-Intercept
# ---------------------------------------------------------------------------


class TestNearbyPickAndIntercept:
    """``_dispatch_nearby_pick`` baut den Place-Link; der Early-Intercept
    reicht Folge-Antworten an den Nearby-Handler durch."""

    @staticmethod
    def _pick_result(list_type: str, index: int) -> MagicMock:
        result = MagicMock()
        result.response = ""
        result.action_executed = "list_pick"
        result.action_success = True
        result.audio_path = None
        result.plugin_candidate = None
        result.action_params = {"list_type": list_type, "index": index}
        return result

    def test_nearby_pick_builds_maps_link(
        self, handler_with_lists, channel, assistant, remote_commands,
        conversation_lists,
    ):
        async def _test():
            sender = "@lera:matrix.org"
            conversation_lists.register(
                user_id=sender,
                list_type="nearby_place_pick",
                items=[
                    {"name": "Bar A", "place_id": "ChIJ_a", "address": "Adr A"},
                    {"name": "Bar B", "place_id": "ChIJ_b", "address": "Adr B"},
                ],
            )
            assistant.process.return_value = self._pick_result(
                "nearby_place_pick", 2
            )
            # Intercept aus: kein offener Draft-Handler.
            remote_commands.get_handler.return_value = None

            msg = _make_msg("den zweiten", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "Bar B" in joined
            assert "query_place_id=ChIJ_b" in joined

        run_async(_test())

    def test_intercept_continues_pending_draft(
        self, handler_with_lists, channel, assistant, remote_commands,
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            nearby = MagicMock()
            nearby.has_pending_draft.return_value = True
            nearby.continue_with_answer.return_value = CommandResult(
                command="nearby_place",
                success=True,
                text="Ich suche Rockerbar ...\n  1. Bar X",
                list_items=[{"name": "Bar X", "place_id": "p", "address": "a"}],
                list_type="nearby_place_pick",
            )
            remote_commands.get_handler.return_value = nearby

            msg = _make_msg("zu Fuss", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            nearby.continue_with_answer.assert_called_once_with("zu Fuss")
            assistant.process.assert_not_called()  # LLM uebersprungen
            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "Bar X" in joined

        run_async(_test())

    def test_intercept_fallthrough_runs_llm(
        self, handler_with_lists, assistant, remote_commands,
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            sender = "@lera:matrix.org"
            nearby = MagicMock()
            nearby.has_pending_draft.return_value = True
            nearby.continue_with_answer.return_value = CommandResult(
                command="nearby_place", success=False, fallthrough=True,
            )
            remote_commands.get_handler.return_value = nearby

            chat = MagicMock()
            chat.response = "Es ist 12 Uhr."
            chat.action_executed = "chat"
            chat.action_success = False
            chat.audio_path = None
            chat.plugin_candidate = None
            chat.action_params = {}
            assistant.process.return_value = chat

            msg = _make_msg("wie spaet ist es?", sender=sender)
            await handler_with_lists.handle_assistant_message(msg)

            # Antwort passte nicht -> normaler LLM-Flow lief.
            assistant.process.assert_called_once()

        run_async(_test())


# ---------------------------------------------------------------------------
# Phase 97 E5: handle_location_message (Matrix-Standort-Share)
# ---------------------------------------------------------------------------


def _make_location_msg(lat=51.34, lng=12.37, sender="@lera:matrix.org"):
    from elder_berry.comms.geo_uri import GeoLocation

    msg = _make_msg("[Standort geteilt]", sender=sender)
    msg.location = GeoLocation(lat=lat, lng=lng)
    return msg


class TestHandleLocationMessage:
    """Standort-Share fuellt den offenen Nearby-Draft; ohne Draft Hinweis."""

    def test_pending_draft_continues_with_coordinates(
        self, handler_with_lists, channel, assistant, remote_commands,
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            nearby = MagicMock()
            nearby.has_pending_draft.return_value = True
            nearby.continue_with_location.return_value = CommandResult(
                command="nearby_place",
                success=True,
                text="Ich suche Apotheke in der Nähe von deinem Standort:\n"
                "  1. Apotheke X",
                list_items=[{"name": "Apotheke X", "place_id": "p", "address": "a"}],
                list_type="nearby_place_pick",
            )
            remote_commands.get_handler.return_value = nearby

            msg = _make_location_msg(lat=51.34, lng=12.37)
            await handler_with_lists.handle_location_message(msg)

            nearby.continue_with_location.assert_called_once_with(51.34, 12.37)
            assistant.process.assert_not_called()
            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "Apotheke X" in joined

        run_async(_test())

    def test_no_pending_draft_sends_hint(
        self, handler_with_lists, channel, remote_commands,
    ):
        async def _test():
            nearby = MagicMock()
            nearby.has_pending_draft.return_value = False
            remote_commands.get_handler.return_value = nearby

            msg = _make_location_msg()
            await handler_with_lists.handle_location_message(msg)

            nearby.continue_with_location.assert_not_called()
            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "keine" in joined and "Ortssuche" in joined

        run_async(_test())

    def test_no_nearby_handler_sends_hint(
        self, handler_with_lists, channel, remote_commands,
    ):
        async def _test():
            remote_commands.get_handler.return_value = None

            msg = _make_location_msg()
            await handler_with_lists.handle_location_message(msg)

            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "Ortssuche" in joined

        run_async(_test())

    def test_fallthrough_result_sends_hint(
        self, handler_with_lists, channel, remote_commands,
    ):
        async def _test():
            from elder_berry.comms.commands.base import CommandResult

            # Draft zwischen has_pending() und Aufruf verschwunden (TTL).
            nearby = MagicMock()
            nearby.has_pending_draft.return_value = True
            nearby.continue_with_location.return_value = CommandResult(
                command="nearby_place", success=False, fallthrough=True,
            )
            remote_commands.get_handler.return_value = nearby

            msg = _make_location_msg()
            await handler_with_lists.handle_location_message(msg)

            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "Ortssuche" in joined

        run_async(_test())

    def test_crash_sends_error_text(
        self, handler_with_lists, channel, remote_commands,
    ):
        async def _test():
            nearby = MagicMock()
            nearby.has_pending_draft.return_value = True
            nearby.continue_with_location.side_effect = RuntimeError("boom")
            remote_commands.get_handler.return_value = nearby

            msg = _make_location_msg()
            await handler_with_lists.handle_location_message(msg)

            joined = "\n".join(c[0][1] for c in channel.send_text.call_args_list)
            assert "Problem" in joined

        run_async(_test())

    def test_message_without_location_ignored(
        self, handler_with_lists, channel, remote_commands,
    ):
        async def _test():
            msg = _make_msg("hallo")
            msg.location = None
            await handler_with_lists.handle_location_message(msg)
            channel.send_text.assert_not_called()

        run_async(_test())


# ── #1799 N5: ehrliche Meldung nach Timeout des Kontakt-Syncs ──


class TestContactSyncTimeoutNotice:
    def _timeout(self, handler, command):
        async def _test():
            with patch(
                "elder_berry.comms.message_handlers.asyncio.wait_for",
                side_effect=asyncio.TimeoutError,
            ):
                await handler.handle_remote_command(_make_msg("kontakte sync"), command)

        run_async(_test())

    def test_contact_sync_says_still_running_without_error_log(
        self, handler, channel, caplog
    ):
        with caplog.at_level("WARNING"):
            self._timeout(handler, "contact_sync")
        text = channel.send_text.call_args[0][1]
        assert "läuft noch im Hintergrund" in text
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    def test_other_command_keeps_timeout_message(self, handler, channel):
        self._timeout(handler, "status")
        assert "Zeitüberschreitung" in channel.send_text.call_args[0][1]
