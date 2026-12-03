"""Tests fuer die Ortsaufloesung freier Routenziele im Multi-Stop-Handler.

#1556 E1-E4 (Befund #1554, "Glashaus" ~255 km statt 7,9 km). Alle
externen Dienste sind gemockt; kein Netzwerk. Mock-gruen ist kein
Nachweis gegen die echte API (Live-Abnahme L1-L4 durch Lera).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock

import httpx
import pytest

from elder_berry.comms.commands.multi_stop_route_commands import (
    MultiStopRouteCommandHandler,
)
from elder_berry.tools.google_geocoder import LatLng
from elder_berry.tools.google_maps_route_planner import (
    GoogleMapsRoutePlanner,
    MultiStopRouteResult,
    POICandidate,
    PlannedRoute,
    Stop,
)
from elder_berry.tools.maps_link_builder import MapsLinkBuilder
from elder_berry.tools.route_intent_parser import IntentStop, RouteIntent
from elder_berry.tools.route_place_resolver import (
    PLAUSIBLE_DISTANCE_KM,
    PlaceResolutionError,
    ResolvedPlace,
    RoutePlaceResolver,
)
from elder_berry.tools.route_session_store import RouteSessionStore

USER_ID = "@test:matrix.org"
API_KEY = "AIzaTESTKEY"
HOME_ADDR = "Musterstr. 5, 04109 Leipzig"
LISA_ADDR = "Hauptstr. 12, 04229 Leipzig"
START = LatLng(lat=51.3397, lng=12.3731)  # Leipzig

GLASHAUS = ResolvedPlace(
    place_id="ChIJglashaus",
    name="Glashaus im Clarapark",
    formatted_address="Karl-Tauchnitz-Straße 26, 04107 Leipzig, Deutschland",
    location=LatLng(lat=51.3325, lng=12.3630),  # ~1 km
    types=("restaurant", "establishment"),
    locality="Leipzig",
)
FAR_GLASHAUS = ResolvedPlace(
    place_id="ChIJfern",
    name="Glashaus",
    formatted_address="Am Markt 1, 96450 Coburg, Deutschland",
    location=LatLng(lat=51.3397, lng=15.95),  # ~250 km oestlich
    types=("establishment",),
    locality="Coburg",
)
BERLIN = ResolvedPlace(
    place_id="ChIJberlin",
    name="Berlin",
    formatted_address="Berlin, Deutschland",
    location=LatLng(lat=51.3397, lng=14.25),  # ~130 km
    types=("locality", "political"),
    locality="Berlin",
)
NEAR_SHOP = ResolvedPlace(
    place_id="ChIJnah",
    name="Laden",
    formatted_address="Nahstr. 1, 04109 Leipzig",
    location=LatLng(lat=51.3397, lng=12.488),  # ~8 km
    types=("store",),
    locality="Leipzig",
)


def _route(*labels: tuple[str, str, str]) -> MultiStopRouteResult:
    return MultiStopRouteResult(
        ordered_stops=tuple(Stop(a, label, pid) for a, label, pid in labels),
        total_duration_seconds=1080,
        total_duration_text="18 Minuten",
        total_distance_text="7,9 km",
        leg_durations_seconds=(1080,),
        encoded_polyline="POLY",
    )


@pytest.fixture
def contact_store() -> MagicMock:
    store = MagicMock()
    home = MagicMock()
    home.name = "Zuhause"
    home.address = HOME_ADDR
    store.find_by_group.return_value = [home]
    lisa = MagicMock()
    lisa.name = "Lisa"
    lisa.address = LISA_ADDR
    store.search.return_value = [lisa]
    return store


@pytest.fixture
def resolver() -> Any:
    # Echter Resolver (resolve_stop/Logging laufen echt), nur die beiden
    # API-nahen Methoden sind gemockt.
    r = RoutePlaceResolver(API_KEY, MagicMock(), client=MagicMock(spec=httpx.Client))
    r.locate = MagicMock(return_value=START)  # type: ignore[method-assign]
    r.resolve = MagicMock(return_value=GLASHAUS)  # type: ignore[method-assign]
    return r


@pytest.fixture
def planner() -> MagicMock:
    p = MagicMock()
    route = _route(
        (HOME_ADDR, "Zuhause", ""),
        (GLASHAUS.formatted_address, GLASHAUS.name, GLASHAUS.place_id),
    )
    p.plan.return_value = PlannedRoute(route=route)
    p.finalize_with_poi.return_value = route
    return p


@pytest.fixture
def session_store(tmp_path: Path) -> RouteSessionStore:
    return RouteSessionStore(db_path=tmp_path / "sessions.db")


def _handler(
    planner: Any,
    contact_store: MagicMock,
    session_store: RouteSessionStore,
    resolver: Any,
    intent: RouteIntent,
) -> MultiStopRouteCommandHandler:
    parser = MagicMock()
    parser.parse.return_value = intent
    return MultiStopRouteCommandHandler(
        intent_parser=parser,
        route_planner=planner,
        contact_store=contact_store,
        session_store=session_store,
        link_builder=MapsLinkBuilder(),
        default_user_id=USER_ID,
        place_resolver=resolver,
    )


def _intent(
    destination: str = "Glashaus",
    *,
    origin: IntentStop | None = None,
    waypoints: tuple[IntentStop, ...] = (),
) -> RouteIntent:
    return RouteIntent(
        origin=origin or IntentStop(type="home", value=""),
        destination=IntentStop(type="address", value=destination),
        waypoints=waypoints,
    )


TEXT = "plan meine Route zum Glashaus, vorher Lisa abholen"


def _link_params(text: str) -> dict[str, list[str]]:
    link = next(line for line in text.splitlines() if line.startswith("-> "))[3:]
    return parse_qs(urlparse(link).query)


class TestResolution:
    def test_glashaus_bias_place_id_label(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        result = h.execute("multi_stop_route", TEXT)

        resolver.locate.assert_called_once_with(HOME_ADDR)
        resolver.resolve.assert_called_once_with("Glashaus", START)
        dest = planner.plan.call_args.kwargs["destination"]
        assert dest.place_id == "ChIJglashaus"
        assert dest.directions_value == "place_id:ChIJglashaus"
        assert dest.label == "Glashaus im Clarapark"
        assert dest.address == GLASHAUS.formatted_address
        assert "Glashaus im Clarapark" in (result.text or "")
        assert "Hinweis" not in (result.text or "")

    def test_full_address_resolved(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.resolve.return_value = GLASHAUS
        h = _handler(
            planner, contact_store, session_store, resolver,
            _intent("Karl-Tauchnitz-Straße 26, Leipzig"),
        )
        h.execute("multi_stop_route", TEXT)
        resolver.resolve.assert_called_once_with(
            "Karl-Tauchnitz-Straße 26, Leipzig", START,
        )
        assert planner.plan.call_args.kwargs["destination"].place_id == "ChIJglashaus"

    def test_address_origin_resolved_without_bias_and_used_as_center(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        origin_place = ResolvedPlace(
            "ChIJstart", "Start", "Startstr. 1, 04109 Leipzig", START, ("premise",), "Leipzig",
        )
        resolver.resolve.side_effect = [origin_place, GLASHAUS]
        h = _handler(
            planner, contact_store, session_store, resolver,
            _intent(origin=IntentStop(type="address", value="Startstr. 1")),
        )
        h.execute("multi_stop_route", TEXT)
        assert resolver.resolve.call_args_list[0].args == ("Startstr. 1", None)
        assert resolver.resolve.call_args_list[1].args == ("Glashaus", START)
        resolver.locate.assert_not_called()
        assert planner.plan.call_args.kwargs["origin"].place_id == "ChIJstart"

    def test_address_waypoint_resolved(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.resolve.side_effect = [GLASHAUS, NEAR_SHOP]
        h = _handler(
            planner, contact_store, session_store, resolver,
            _intent(waypoints=(IntentStop(type="address", value="Laden"),)),
        )
        h.execute("multi_stop_route", TEXT)
        wps = planner.plan.call_args.kwargs["people_stops"]
        assert [w.place_id for w in wps] == ["ChIJnah"]

    def test_contact_destination_not_resolved(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        intent = RouteIntent(
            origin=IntentStop(type="home", value=""),
            destination=IntentStop(type="contact", value="Lisa"),
            waypoints=(),
        )
        h = _handler(planner, contact_store, session_store, resolver, intent)
        h.execute("multi_stop_route", TEXT)
        resolver.resolve.assert_not_called()
        assert planner.plan.call_args.kwargs["destination"].place_id == ""

    def test_without_resolver_old_behaviour(
        self, planner, contact_store, session_store,
    ) -> None:
        h = _handler(planner, contact_store, session_store, None, _intent())
        h.execute("multi_stop_route", TEXT)
        dest = planner.plan.call_args.kwargs["destination"]
        assert dest.address == "Glashaus"
        assert dest.place_id == ""


class TestFallback:
    def test_no_hit_free_text_and_warning(
        self, planner, contact_store, session_store, resolver, caplog,
    ) -> None:
        resolver.resolve.return_value = None
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        with caplog.at_level(logging.WARNING):
            h.execute("multi_stop_route", TEXT)
        dest = planner.plan.call_args.kwargs["destination"]
        assert dest.address == "Glashaus" and dest.place_id == ""
        assert any("ohne Treffer" in r.getMessage() for r in caplog.records)

    def test_api_error_falls_back_no_exception(
        self, planner, contact_store, session_store, resolver, caplog,
    ) -> None:
        resolver.resolve.side_effect = PlaceResolutionError("Places API: HTTP 500")
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        with caplog.at_level(logging.WARNING):
            result = h.execute("multi_stop_route", TEXT)
        assert result.success is True
        assert planner.plan.call_args.kwargs["destination"].address == "Glashaus"
        assert any("fehlgeschlagen" in r.getMessage() for r in caplog.records)

    def test_start_not_locatable_resolves_without_bias(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.locate.return_value = None
        resolver.resolve.return_value = FAR_GLASHAUS
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        result = h.execute("multi_stop_route", TEXT)
        resolver.resolve.assert_called_once_with("Glashaus", None)
        # Ohne Startkoordinaten keine Distanz -> kein Hinweis.
        assert "Hinweis" not in (result.text or "")


class TestPlausibilityHint:
    def test_far_establishment_gets_hint(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.resolve.return_value = FAR_GLASHAUS
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        text = h.execute("multi_stop_route", TEXT).text or ""
        hint = next(line for line in text.splitlines() if line.startswith("Hinweis"))
        assert "Glashaus liegt ca." in hint
        km = int(hint.split("ca. ")[1].split(" km")[0])
        assert 240 <= km <= 260
        assert "(Coburg)" in hint
        assert "nenn den Ort dazu" in hint
        # Route trotzdem berechnet.
        assert "Gesamt:" in text

    def test_far_locality_no_hint(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.resolve.return_value = BERLIN
        h = _handler(planner, contact_store, session_store, resolver, _intent("Berlin"))
        text = h.execute("multi_stop_route", TEXT).text or ""
        assert "Hinweis" not in text

    def test_near_establishment_no_hint(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.resolve.return_value = NEAR_SHOP
        h = _handler(planner, contact_store, session_store, resolver, _intent("Laden"))
        text = h.execute("multi_stop_route", TEXT).text or ""
        assert "Hinweis" not in text

    def test_locality_named_by_user_no_hint(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        """#1570 E8: "Glashaus in Coburg" -> Ort selbst genannt, kein Hinweis."""
        resolver.resolve.return_value = FAR_GLASHAUS
        h = _handler(
            planner, contact_store, session_store, resolver,
            _intent("Glashaus in coburg"),
        )
        text = h.execute("multi_stop_route", TEXT).text or ""
        assert "Hinweis" not in text

    def test_threshold_constant(self) -> None:
        assert PLAUSIBLE_DISTANCE_KM == 100.0


class TestPoiCorridorAndLink:
    def test_poi_search_uses_resolved_destination_once(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        cand = POICandidate("Blumeneck", "Blumenstr. 1, Leipzig", "ChIJblume", 120, 4.5)
        planner.plan.return_value = PlannedRoute(
            route=planner.plan.return_value.route, poi_candidates=(cand,),
        )
        h = _handler(
            planner, contact_store, session_store, resolver,
            _intent(waypoints=(IntentStop(type="poi", value="Blumen"),)),
        )
        listing = h.execute("multi_stop_route", TEXT)
        assert listing.list_type == "route_poi_pick"
        assert planner.plan.call_args.kwargs["destination"].place_id == "ChIJglashaus"

        planner.finalize_with_poi.return_value = _route(
            (HOME_ADDR, "Zuhause", ""),
            (cand.address, cand.name, ""),
            (GLASHAUS.formatted_address, GLASHAUS.name, GLASHAUS.place_id),
        )
        final = h.continue_with_pick("route_poi_pick", listing.list_items[0])
        # Aufloesung nur einmal je Session (Flag persistiert).
        assert resolver.resolve.call_count == 1
        assert (
            planner.finalize_with_poi.call_args.kwargs["destination"].place_id
            == "ChIJglashaus"
        )
        params = _link_params(final.text or "")
        assert params["destination"] == [GLASHAUS.formatted_address]
        assert params["destination_place_id"] == ["ChIJglashaus"]
        assert params["waypoint_place_ids"] == ["ChIJblume"]

    def test_far_hint_on_poi_list(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        resolver.resolve.return_value = FAR_GLASHAUS
        cand = POICandidate("Blumeneck", "Blumenstr. 1", "ChIJblume", 120, None)
        planner.plan.return_value = PlannedRoute(
            route=planner.plan.return_value.route, poi_candidates=(cand,),
        )
        h = _handler(
            planner, contact_store, session_store, resolver,
            _intent(waypoints=(IntentStop(type="poi", value="Blumen"),)),
        )
        text = h.execute("multi_stop_route", TEXT).text or ""
        assert text.splitlines()[0].startswith("Hinweis: Glashaus liegt ca.")

    def test_link_contains_resolved_values(
        self, planner, contact_store, session_store, resolver,
    ) -> None:
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        params = _link_params(h.execute("multi_stop_route", TEXT).text or "")
        assert params["destination"] == [GLASHAUS.formatted_address]
        assert params["destination_place_id"] == ["ChIJglashaus"]
        assert "origin_place_id" not in params


class TestLogging:
    def test_log_lines_without_address_and_key(
        self, planner, contact_store, session_store, resolver, caplog,
    ) -> None:
        resolver.resolve.return_value = FAR_GLASHAUS
        h = _handler(planner, contact_store, session_store, resolver, _intent())
        with caplog.at_level(logging.DEBUG):
            h.execute("multi_stop_route", TEXT)
        messages = [r.getMessage() for r in caplog.records]
        resolved = [m for m in messages if m.startswith("Stop aufgeloest")]
        assert resolved, messages
        assert "Typ address -> place" in resolved[0]
        assert "km" in resolved[0]
        joined = "\n".join(messages)
        for secret in (API_KEY, "AIza", "Glashaus", "Coburg", "Am Markt", HOME_ADDR):
            assert secret not in joined


# ---------------------------------------------------------------------------
# Integration: echter Resolver + echter Planner, nur httpx gemockt
# ---------------------------------------------------------------------------


def _directions_ok() -> dict[str, Any]:
    return {
        "status": "OK",
        "routes": [
            {
                "legs": [{"distance": {"value": 7900}, "duration": {"value": 1080}}],
                "waypoint_order": [],
                "overview_polyline": {"points": "POLY"},
            },
        ],
    }


def test_integration_directions_gets_place_id(
    contact_store: MagicMock, session_store: RouteSessionStore,
) -> None:
    places_resp = MagicMock(spec=httpx.Response)
    places_resp.status_code = 200
    places_resp.json.return_value = {
        "places": [
            {
                "id": "ChIJglashaus",
                "displayName": {"text": "Glashaus im Clarapark"},
                "formattedAddress": GLASHAUS.formatted_address,
                "location": {"latitude": 51.3325, "longitude": 12.3630},
                "types": ["restaurant"],
            },
        ],
    }
    dir_resp = MagicMock(spec=httpx.Response)
    dir_resp.status_code = 200
    dir_resp.json.return_value = _directions_ok()
    dir_resp.raise_for_status.return_value = None

    http = MagicMock(spec=httpx.Client)
    http.post.return_value = places_resp
    http.get.return_value = dir_resp
    geocoder = MagicMock()
    geocoder.geocode.return_value = START

    h = _handler(
        GoogleMapsRoutePlanner(API_KEY, client=http),
        contact_store,
        session_store,
        RoutePlaceResolver(API_KEY, geocoder, client=http),
        _intent(),
    )
    result = h.execute("multi_stop_route", TEXT)

    body = http.post.call_args.kwargs["json"]
    assert body["locationBias"]["circle"]["center"]["latitude"] == START.lat
    params = http.get.call_args.kwargs["params"]
    assert params["destination"] == "place_id:ChIJglashaus"
    assert params["origin"] == HOME_ADDR
    assert "Glashaus im Clarapark" in (result.text or "")
    assert "Gesamt: 7,9 km" in (result.text or "")
