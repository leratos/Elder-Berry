"""Tests fuer den deterministischen List-Pick (#1355 E3/E4, #1518 Teil A).

``PickDispatchMixin._maybe_dispatch_list_index`` faengt nackte Zahlen,
"Treffer N"/"nr N" und "#N" VOR dem LLM ab. Getestet ueber
``BridgeMessageHandler.handle_assistant_message`` mit echtem
``ConversationListStore`` und gemocktem Channel/Assistant.

Mock-gruen ist kein Nachweis gegen die Produktivinstanz (Live-Abnahme
LA1-LA9 in #1518/#1519).
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from elder_berry.comms.commands.base import CommandResult
from elder_berry.comms.handlers.bridge_picks import (
    LIST_INDEX_PATTERN,
    MAIL_UID_REF_PATTERN,
)
from elder_berry.comms.message_handlers import BridgeMessageHandler
from elder_berry.tools.conversation_list_store import ConversationListStore

SENDER = "@lera:matrix.org"
ROOM = "!room:matrix.org"
_PROJECT_ROOT = Path(__file__).parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _msg(body: str, sender: str = SENDER) -> MagicMock:
    msg = MagicMock()
    msg.body = body
    msg.sender = sender
    msg.room_id = ROOM
    msg.timestamp = time.time()
    msg.raw = {}
    return msg


@pytest.fixture
def channel() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def assistant() -> MagicMock:
    return MagicMock()


@pytest.fixture
def chat_history() -> MagicMock:
    return MagicMock()


@pytest.fixture
def remote_commands() -> MagicMock:
    rc = MagicMock()
    # Kein Nearby-Draft-Handler -> _maybe_continue_nearby_draft greift nicht.
    rc.get_handler.return_value = None
    return rc


@pytest.fixture
def lists() -> ConversationListStore:
    return ConversationListStore()


@pytest.fixture
def handler(
    channel: AsyncMock,
    assistant: MagicMock,
    chat_history: MagicMock,
    remote_commands: MagicMock,
    lists: ConversationListStore,
) -> BridgeMessageHandler:
    audio = MagicMock()
    audio.audio_to_matrix = False
    audio.send_audio_if_available = AsyncMock()
    return BridgeMessageHandler(
        channel=channel,
        assistant=assistant,
        audio_pipeline=audio,
        chat_history=chat_history,
        pending=MagicMock(),
        remote_commands=remote_commands,
        email_sender=MagicMock(),
        conversation_lists=lists,
    )


def _sent(channel: AsyncMock) -> list[str]:
    return [c.args[1] for c in channel.send_text.call_args_list]


def _nearby_items(n: int) -> list[dict[str, str]]:
    return [
        {"name": f"Tankstelle {i}", "place_id": f"ChIJ_{i}", "address": f"Adr {i}"}
        for i in range(1, n + 1)
    ]


def _poi_items() -> list[dict[str, Any]]:
    return [
        {
            "name": "Baukopp Brandenburg",
            "address": "Baumarktweg 1, Brandenburg",
            "place_id": "ChIJbau",
            "detour_seconds": 300,
            "rating": 4.2,
        },
        {
            "name": "Hornbach Leipzig",
            "address": "Hornbachstr. 2, Leipzig",
            "place_id": "ChIJhorn",
            "detour_seconds": 600,
            "rating": 4.4,
        },
    ]


# ---------------------------------------------------------------------------
# Muster (Lera-Entscheidung 1: eng)
# ---------------------------------------------------------------------------


class TestPatterns:
    @pytest.mark.parametrize(
        ("text", "index"),
        [
            ("1", 1),
            (" 12 ", 12),
            ("Treffer 3", 3),
            ("treffer3", 3),
            ("Nummer 7", 7),
            ("nr 2", 2),
            ("Nr. 2", 2),
            ("999", 999),
        ],
    )
    def test_index_matches(self, text: str, index: int) -> None:
        m = LIST_INDEX_PATTERN.match(text)
        assert m is not None
        assert int(m.group(1)) == index

    @pytest.mark.parametrize(
        "text",
        [
            "nimm die 12, danke",
            "12 Grad",
            "den zwölften",
            "1234",
            "#3",
            "Treffer",
            "",
            "1.",
        ],
    )
    def test_index_no_match(self, text: str) -> None:
        assert LIST_INDEX_PATTERN.match(text) is None

    @pytest.mark.parametrize("text", ["#66", " #3 ", "#1234567"])
    def test_uid_ref_matches(self, text: str) -> None:
        assert MAIL_UID_REF_PATTERN.match(text) is not None

    @pytest.mark.parametrize("text", ["#", "# 66", "#66 danke", "66", "mail #66"])
    def test_uid_ref_no_match(self, text: str) -> None:
        assert MAIL_UID_REF_PATTERN.match(text) is None


# ---------------------------------------------------------------------------
# E3: Index-Intercept
# ---------------------------------------------------------------------------


class TestIndexIntercept:
    async def test_route_poi_pick_bare_one_no_llm(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Live-Befund #1515: "1" nach Route-POI-Liste -> route_poi_pick."""
        lists.register(SENDER, "route_poi_pick", _poi_items())
        multi_stop = MagicMock()
        multi_stop.continue_with_pick.return_value = CommandResult(
            command="multi_stop_route",
            success=True,
            text="Route mit Zwischenstopp Baukopp",
        )
        remote_commands.get_handler.side_effect = lambda name: (
            multi_stop if name == "multi_stop_route" else None
        )

        with caplog.at_level(logging.INFO):
            await handler.handle_assistant_message(_msg("1"))

        assistant.process.assert_not_called()
        multi_stop.continue_with_pick.assert_called_once()
        list_type, item = multi_stop.continue_with_pick.call_args.args
        assert list_type == "route_poi_pick"
        assert item["name"] == "Baukopp Brandenburg"
        assert "Route mit Zwischenstopp Baukopp" in _sent(channel)
        assert any(
            "List-Index-Intercept" in r.getMessage()
            and "list_type=route_poi_pick" in r.getMessage()
            for r in caplog.records
        )

    async def test_route_poi_real_handler_default_user_differs(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        lists: ConversationListStore,
        tmp_path: Path,
    ) -> None:
        """A-P3: Store-Key = msg.sender (Registrierung ueber
        ``_maybe_register_command_list``), Session-Key im Multi-Stop-Handler
        = default_user_id. Beide verschieden -> Pick muss trotzdem greifen."""
        from elder_berry.comms.commands.multi_stop_route_commands import (
            MultiStopRouteCommandHandler,
        )
        from elder_berry.tools.google_maps_route_planner import (
            MultiStopRouteResult,
            PlannedRoute,
            POICandidate,
            Stop,
        )
        from elder_berry.tools.maps_link_builder import MapsLinkBuilder
        from elder_berry.tools.route_intent_parser import IntentStop, RouteIntent
        from elder_berry.tools.route_session_store import RouteSessionStore

        bot_uid = "@saleria-bot:matrix.org"
        assert bot_uid != SENDER

        route = MultiStopRouteResult(
            ordered_stops=(
                Stop("Musterstr. 5, Berlin", "Zuhause"),
                Stop("Leipzig", "Leipzig"),
            ),
            total_duration_seconds=7200,
            total_duration_text="2 Stunden",
            total_distance_text="190 km",
            leg_durations_seconds=(7200,),
            encoded_polyline="POLY",
        )
        planner = MagicMock()
        planner.plan.return_value = PlannedRoute(
            route=route,
            poi_candidates=(
                POICandidate(
                    name="Baukopp Brandenburg",
                    address="Baumarktweg 1, Brandenburg",
                    place_id="ChIJbau",
                    detour_seconds=300,
                    rating=4.2,
                ),
            ),
        )
        planner.finalize_with_poi.return_value = route
        intent_parser = MagicMock()
        intent_parser.parse.return_value = RouteIntent(
            origin=IntentStop(type="home", value=""),
            destination=IntentStop(type="address", value="Leipzig"),
            waypoints=(
                IntentStop(
                    type="poi",
                    value="Baumarkt",
                    poi_category="hardware_store",
                    constraint="along_route",
                ),
            ),
            arrival_time_text="",
        )
        contacts = MagicMock()
        home = MagicMock()
        home.name = "Zuhause"
        home.address = "Musterstr. 5, Berlin"
        contacts.find_by_group.return_value = [home]
        contacts.search.return_value = []
        multi_stop = MultiStopRouteCommandHandler(
            intent_parser=intent_parser,
            route_planner=planner,
            contact_store=contacts,
            session_store=RouteSessionStore(db_path=tmp_path / "s.db"),
            link_builder=MapsLinkBuilder(),
            default_user_id=bot_uid,
        )
        remote_commands.get_handler.side_effect = lambda name: (
            multi_stop if name == "multi_stop_route" else None
        )

        # Turn 1: Route mit POI-Wunsch -> Liste route_poi_pick, registriert
        # ueber den echten Bridge-Pfad (msg.sender).
        first = multi_stop.execute(
            "multi_stop_route",
            "Plane mir eine Route nach Leipzig, unterwegs zu einem Baumarkt",
        )
        assert first.list_type == "route_poi_pick"
        handler._maybe_register_command_list(_msg("Route ..."), first)
        assert lists.get_active(SENDER, "route_poi_pick") is not None
        assert lists.get_active(bot_uid, "route_poi_pick") is None

        # Turn 2: nackte "1"
        await handler.handle_assistant_message(_msg("1"))

        assistant.process.assert_not_called()
        planner.finalize_with_poi.assert_called_once()
        chosen = planner.finalize_with_poi.call_args.kwargs["chosen_poi"]
        assert chosen.name == "Baukopp Brandenburg"

    async def test_nearby_valid_index_maps_link(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
    ) -> None:
        """AK1: 17 Treffer, "12" -> Maps-Link zu Treffer 12."""
        lists.register(SENDER, "nearby_place_pick", _nearby_items(17))
        await handler.handle_assistant_message(_msg("12"))
        assistant.process.assert_not_called()
        joined = "\n".join(_sent(channel))
        assert "Tankstelle 12" in joined
        assert "query_place_id=ChIJ_12" in joined

    async def test_out_of_range_deterministic_text(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
        chat_history: MagicMock,
    ) -> None:
        """AK2: "22" bei 17 Treffern -> Text nennt 17, kein LLM."""
        lists.register(SENDER, "nearby_place_pick", _nearby_items(17))
        await handler.handle_assistant_message(_msg("22"))
        assistant.process.assert_not_called()
        sent = _sent(channel)
        assert len(sent) == 1
        assert "22" in sent[0]
        assert "17 Einträge" in sent[0]
        assert "Orte in der Nähe" in sent[0]
        chat_history.add.assert_any_call(SENDER, "user", "22")
        chat_history.add.assert_any_call(SENDER, "assistant", sent[0])

    async def test_index_zero_out_of_range(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
    ) -> None:
        lists.register(SENDER, "route_poi_pick", _poi_items()[:1])
        await handler.handle_assistant_message(_msg("0"))
        assistant.process.assert_not_called()
        assert "1 Eintrag" in _sent(channel)[0]
        assert "Zwischenstopp-Auswahl" in _sent(channel)[0]

    async def test_no_active_list_goes_to_llm(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
    ) -> None:
        assistant.process.side_effect = RuntimeError("LLM erreicht")
        await handler.handle_assistant_message(_msg("3"))
        assistant.process.assert_called_once()

    @pytest.mark.parametrize("body", ["nimm die 12, danke", "12 Grad"])
    async def test_non_matching_goes_to_llm(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
        body: str,
    ) -> None:
        lists.register(SENDER, "nearby_place_pick", _nearby_items(17))
        assistant.process.side_effect = RuntimeError("LLM erreicht")
        await handler.handle_assistant_message(_msg(body))
        assistant.process.assert_called_once()

    async def test_youngest_list_wins(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
    ) -> None:
        """AK3: Mail-Inbox, dann Nearby, dann "3" -> Nearby-Treffer 3."""
        lists.register(
            SENDER, "mail_inbox", [{"msg_id": str(100 + i)} for i in range(5)]
        )
        lists.register(SENDER, "nearby_place_pick", _nearby_items(4))
        await handler.handle_assistant_message(_msg("3"))
        assistant.process.assert_not_called()
        assert "Tankstelle 3" in "\n".join(_sent(channel))

    async def test_other_users_list_ignored(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
    ) -> None:
        lists.register("@bob:matrix.org", "nearby_place_pick", _nearby_items(3))
        assistant.process.side_effect = RuntimeError("LLM erreicht")
        await handler.handle_assistant_message(_msg("2"))
        assistant.process.assert_called_once()

    async def test_search_pick_builds_summary_command(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        lists: ConversationListStore,
    ) -> None:
        lists.register(
            SENDER,
            "search",
            [{"title": "A", "url": "https://a.example/", "snippet": ""}],
        )
        remote_commands.parse_command.return_value = None  # Abbruch nach parse
        await handler.handle_assistant_message(_msg("Treffer 1"))
        assistant.process.assert_not_called()
        remote_commands.parse_command.assert_called_once_with(
            "fasse https://a.example/ zusammen"
        )

    async def test_note_pick_adds_user_turn(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        lists: ConversationListStore,
        chat_history: MagicMock,
        channel: AsyncMock,
    ) -> None:
        lists.register(
            SENDER, "note_search", [{"id": 5, "key": "", "content": "Milch kaufen"}]
        )
        await handler.handle_assistant_message(_msg("1"))
        assistant.process.assert_not_called()
        chat_history.add.assert_any_call(SENDER, "user", "1")
        assert any("Milch kaufen" in t for t in _sent(channel))

    async def test_no_store_goes_to_llm(
        self,
        channel: AsyncMock,
        assistant: MagicMock,
        chat_history: MagicMock,
        remote_commands: MagicMock,
    ) -> None:
        audio = MagicMock()
        audio.audio_to_matrix = False
        h = BridgeMessageHandler(
            channel=channel,
            assistant=assistant,
            audio_pipeline=audio,
            chat_history=chat_history,
            pending=MagicMock(),
            remote_commands=remote_commands,
            email_sender=MagicMock(),
        )
        assistant.process.side_effect = RuntimeError("LLM erreicht")
        await h.handle_assistant_message(_msg("2"))
        assistant.process.assert_called_once()


# ---------------------------------------------------------------------------
# E4: "#N" als Mail-UID-Referenz
# ---------------------------------------------------------------------------


def _not_found(command: str, body: str) -> CommandResult:
    uid = body.split("#", 1)[1]
    return CommandResult(
        command=command, success=False, text=f"Mail #{uid} nicht gefunden"
    )


class TestMailUidRef:
    async def test_uid_beyond_inbox_list_does_lookup(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
    ) -> None:
        lists.register(SENDER, "mail_inbox", [{"msg_id": "500"}, {"msg_id": "501"}])
        remote_commands.execute.side_effect = _not_found
        await handler.handle_assistant_message(_msg("#66"))
        assistant.process.assert_not_called()
        remote_commands.execute.assert_called_once_with("mail_by_id", "mail #66")
        assert "Mail #66 nicht gefunden" in _sent(channel)

    async def test_uid_within_inbox_list_rerouted(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        lists: ConversationListStore,
    ) -> None:
        """ "#2" bei aktiver Inbox (len 3) -> Listen-Eintrag 2 (echte msg_id)."""
        lists.register(
            SENDER,
            "mail_inbox",
            [{"msg_id": "4710"}, {"msg_id": "4711"}, {"msg_id": "4712"}],
        )
        remote_commands.parse_command.return_value = "mail_by_id"
        remote_commands.execute.side_effect = _not_found
        await handler.handle_assistant_message(_msg("#2"))
        assistant.process.assert_not_called()
        remote_commands.execute.assert_called_once_with("mail_by_id", "mail #4711")

    async def test_uid_without_inbox_list(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        channel: AsyncMock,
    ) -> None:
        """AK5 / Entscheidung 4a: keine Liste -> echter UID-Lookup."""
        remote_commands.execute.side_effect = _not_found
        await handler.handle_assistant_message(_msg("#66"))
        assistant.process.assert_not_called()
        remote_commands.execute.assert_called_once_with("mail_by_id", "mail #66")
        assert "Mail #66 nicht gefunden" in _sent(channel)

    async def test_uid_ignores_younger_nearby_list(
        self,
        handler: BridgeMessageHandler,
        assistant: MagicMock,
        remote_commands: MagicMock,
        lists: ConversationListStore,
    ) -> None:
        """E4 umgeht Entscheidung 3 bewusst: "#N" ist immer Mail."""
        lists.register(SENDER, "nearby_place_pick", _nearby_items(5))
        remote_commands.execute.side_effect = _not_found
        await handler.handle_assistant_message(_msg("#3"))
        assistant.process.assert_not_called()
        remote_commands.execute.assert_called_once_with("mail_by_id", "mail #3")

    async def test_uid_out_of_range_rule_not_applied(
        self,
        handler: BridgeMessageHandler,
        remote_commands: MagicMock,
        lists: ConversationListStore,
        channel: AsyncMock,
    ) -> None:
        """Die E3-Out-of-range-Meldung gilt NICHT fuer den Mail-Pfad."""
        lists.register(SENDER, "mail_inbox", [{"msg_id": "1"}])
        remote_commands.execute.side_effect = _not_found
        await handler.handle_assistant_message(_msg("#99"))
        assert not any("gibt es nicht" in t for t in _sent(channel))

    async def test_without_remote_commands_goes_to_llm(
        self,
        channel: AsyncMock,
        assistant: MagicMock,
        chat_history: MagicMock,
        lists: ConversationListStore,
    ) -> None:
        audio = MagicMock()
        audio.audio_to_matrix = False
        h = BridgeMessageHandler(
            channel=channel,
            assistant=assistant,
            audio_pipeline=audio,
            chat_history=chat_history,
            pending=MagicMock(),
            remote_commands=None,
            email_sender=MagicMock(),
            conversation_lists=lists,
        )
        assistant.process.side_effect = RuntimeError("LLM erreicht")
        await h.handle_assistant_message(_msg("#66"))
        assistant.process.assert_called_once()


# ---------------------------------------------------------------------------
# E6: saleria.yaml lehrt route_*_pick
# ---------------------------------------------------------------------------


class TestSaleriaPromptRoutePick:
    def _list_pick_block(self) -> str:
        text = (_PROJECT_ROOT / "src/elder_berry/character/saleria.yaml").read_text(
            encoding="utf-8"
        )
        m = re.search(r"- list_pick:(.*?)\n  - propose_action:", text, re.DOTALL)
        assert m is not None, "list_pick-Block nicht gefunden"
        return m.group(1)

    def test_route_types_listed(self) -> None:
        block = self._list_pick_block()
        assert "route_poi_pick" in block
        assert "route_contact_pick" in block

    def test_route_poi_example(self) -> None:
        block = self._list_pick_block()
        assert '"list_type": "route_poi_pick"' in block
        assert "Baukopp" in block
