"""Tests fuer die Ortsaufloesung im Single-Stop-Routenpfad (#1568 E6, #1570 E8).

Gleiche Regeln wie Multi-Stop (#1556 E1-E4), ueber denselben
RoutePlaceResolver. Kein Netzwerk; Mock-gruen ist kein Nachweis gegen die
echte API (Live-Abnahme durch Lera).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from elder_berry.comms.commands.route_commands import RouteCommandHandler
from elder_berry.tools.google_geocoder import LatLng
from elder_berry.tools.route_place_resolver import (
    PlaceResolutionError,
    ResolvedPlace,
    RoutePlaceResolver,
)
from elder_berry.tools.route_planner import RoutePlanner, RouteResult

USER_ID = "@test:matrix.org"
API_KEY = "AIzaTESTKEY"
HOME_ADDR = "Musterstr. 5, 04109 Leipzig"
START = LatLng(lat=51.3397, lng=12.3731)

GLASHAUS = ResolvedPlace(
    "ChIJglashaus",
    "Glashaus im Clarapark",
    "Karl-Tauchnitz-Straße 26, 04107 Leipzig, Deutschland",
    LatLng(lat=51.3325, lng=12.3630),
    ("restaurant", "establishment"),
    "Leipzig",
)
FAR = ResolvedPlace(
    "ChIJfern",
    "Glashaus",
    "Am Markt 1, 96450 Coburg, Deutschland",
    LatLng(lat=51.3397, lng=15.95),  # ~250 km
    ("establishment",),
    "Coburg",
)
BERLIN = ResolvedPlace(
    "ChIJberlin", "Berlin", "Berlin, Deutschland",
    LatLng(lat=51.3397, lng=14.25), ("locality", "political"), "Berlin",
)
NEAR = ResolvedPlace(
    "ChIJnah", "Laden", "Nahstr. 1, 04109 Leipzig",
    LatLng(lat=51.3397, lng=12.488), ("store",), "Leipzig",
)


def _contact(name: str, address: str) -> MagicMock:
    c = MagicMock()
    c.name = name
    c.address = address
    return c


@pytest.fixture
def contact_store() -> MagicMock:
    store = MagicMock()
    store.find_by_group.return_value = [_contact("Zuhause", HOME_ADDR)]
    store.search.return_value = []  # "Glashaus" ist kein Kontakt
    return store


@pytest.fixture
def planner() -> MagicMock:
    p = MagicMock()
    p.get_route.return_value = RouteResult(
        duration_seconds=1080,
        duration_text="18 Min.",
        distance_text="7,9 km",
        summary="B2",
        start_address=HOME_ADDR,
        end_address=GLASHAUS.formatted_address,
    )
    p.buffer_minutes = 15
    p.calculate_departure.return_value = datetime(2026, 12, 4, 15, 27)
    p.generate_maps_link.return_value = "https://maps.example/link"
    return p


@pytest.fixture
def resolver() -> Any:
    r = RoutePlaceResolver(API_KEY, MagicMock(), client=MagicMock(spec=httpx.Client))
    r.locate = MagicMock(return_value=START)  # type: ignore[method-assign]
    r.resolve = MagicMock(return_value=GLASHAUS)  # type: ignore[method-assign]
    return r


def _handler(planner: Any, contact_store: MagicMock, resolver: Any) -> RouteCommandHandler:
    return RouteCommandHandler(
        route_planner=planner,
        contact_store=contact_store,
        default_user_id=USER_ID,
        place_resolver=resolver,
    )


def _run(h: RouteCommandHandler, text: str) -> str:
    return h.execute("route_plan", text).text or ""


class TestResolution:
    def test_glashaus_bias_place_id_link_label(
        self, planner, contact_store, resolver,
    ) -> None:
        text = _run(_handler(planner, contact_store, resolver), "plane fahrt zu Glashaus")
        resolver.locate.assert_called_once_with(HOME_ADDR)
        resolver.resolve.assert_called_once_with("Glashaus", START)
        planner.get_route.assert_called_once_with(HOME_ADDR, "place_id:ChIJglashaus")
        planner.generate_maps_link.assert_called_once_with(
            HOME_ADDR,
            GLASHAUS.formatted_address,
            destination_place_id="ChIJglashaus",
        )
        assert text.startswith("Route zu Glashaus im Clarapark:")
        assert "Hinweis" not in text

    def test_full_address_resolved(self, planner, contact_store, resolver) -> None:
        _run(
            _handler(planner, contact_store, resolver),
            "wie komme ich nach Karl-Tauchnitz-Straße 26, Leipzig",
        )
        # Komma-Teil wird wie bisher als Zeitangabe abgeschnitten.
        resolver.resolve.assert_called_once_with("Karl-Tauchnitz-Straße 26", START)
        assert planner.get_route.call_args.args[1] == "place_id:ChIJglashaus"

    def test_contact_with_address_not_resolved(
        self, planner, contact_store, resolver,
    ) -> None:
        contact_store.search.return_value = [_contact("Lisa", "Hauptstr. 12, Leipzig")]
        _run(_handler(planner, contact_store, resolver), "plane fahrt zu Lisa")
        resolver.resolve.assert_not_called()
        planner.get_route.assert_called_once_with(HOME_ADDR, "Hauptstr. 12, Leipzig")

    def test_contact_without_address_not_guessed(
        self, planner, contact_store, resolver,
    ) -> None:
        contact_store.search.return_value = [_contact("Lisa", "")]
        text = _run(_handler(planner, contact_store, resolver), "plane fahrt zu Lisa")
        resolver.resolve.assert_not_called()
        planner.get_route.assert_not_called()
        assert "keine Adresse" in text

    def test_home_destination_not_resolved(
        self, planner, contact_store, resolver,
    ) -> None:
        _run(_handler(planner, contact_store, resolver), "wie komme ich nach zuhause")
        resolver.resolve.assert_not_called()

    def test_without_resolver_old_behaviour(self, planner, contact_store) -> None:
        text = _run(_handler(planner, contact_store, None), "plane fahrt zu Glashaus")
        planner.get_route.assert_not_called()
        assert "keine Adresse" in text

    def test_arrival_time_unchanged(self, planner, contact_store, resolver) -> None:
        text = _run(
            _handler(planner, contact_store, resolver),
            "plane fahrt zu Glashaus morgen um 16 uhr",
        )
        resolver.resolve.assert_called_once_with("Glashaus", START)
        assert planner.calculate_departure.call_args.args[1] == 1080
        assert "spätestens um 15:27" in text


class TestFallback:
    def test_no_hit_name_keeps_old_error(
        self, planner, contact_store, resolver, caplog,
    ) -> None:
        resolver.resolve.return_value = None
        with caplog.at_level(logging.WARNING):
            text = _run(_handler(planner, contact_store, resolver), "plane fahrt zu Glashaus")
        assert "keine Adresse" in text
        planner.get_route.assert_not_called()
        assert any("ohne Treffer" in r.getMessage() for r in caplog.records)

    def test_no_hit_address_uses_free_text(
        self, planner, contact_store, resolver,
    ) -> None:
        resolver.resolve.return_value = None
        _run(_handler(planner, contact_store, resolver), "plane fahrt zu Hauptstr. 12 Leipzig")
        planner.get_route.assert_called_once_with(HOME_ADDR, "Hauptstr. 12 Leipzig")
        assert planner.generate_maps_link.call_args.kwargs["destination_place_id"] == ""

    def test_api_error_falls_back_no_exception(
        self, planner, contact_store, resolver, caplog,
    ) -> None:
        resolver.resolve.side_effect = PlaceResolutionError("Places API: HTTP 500")
        with caplog.at_level(logging.WARNING):
            result = _handler(planner, contact_store, resolver).execute(
                "route_plan", "plane fahrt zu Hauptstr. 12 Leipzig",
            )
        assert result.success is True
        planner.get_route.assert_called_once_with(HOME_ADDR, "Hauptstr. 12 Leipzig")
        assert any("fehlgeschlagen" in r.getMessage() for r in caplog.records)

    def test_start_not_locatable_no_hint(self, planner, contact_store, resolver) -> None:
        resolver.locate.return_value = None
        resolver.resolve.return_value = FAR
        text = _run(_handler(planner, contact_store, resolver), "plane fahrt zu Glashaus")
        resolver.resolve.assert_called_once_with("Glashaus", None)
        assert "Hinweis" not in text


class TestPlausibilityHint:
    def test_far_establishment_hint(self, planner, contact_store, resolver) -> None:
        resolver.resolve.return_value = FAR
        text = _run(_handler(planner, contact_store, resolver), "plane fahrt zu Glashaus")
        last = text.splitlines()[-1]
        assert last.startswith("Hinweis: Glashaus liegt ca. ")
        assert "(Coburg)" in last and "nenn den Ort dazu" in last
        assert "Fahrtdauer:" in text

    def test_far_locality_no_hint(self, planner, contact_store, resolver) -> None:
        resolver.resolve.return_value = BERLIN
        text = _run(_handler(planner, contact_store, resolver), "wie komme ich nach Berlin")
        assert "Hinweis" not in text

    def test_near_establishment_no_hint(self, planner, contact_store, resolver) -> None:
        resolver.resolve.return_value = NEAR
        text = _run(_handler(planner, contact_store, resolver), "plane fahrt zu Laden")
        assert "Hinweis" not in text

    def test_e8_locality_named_no_hint(self, planner, contact_store, resolver) -> None:
        resolver.resolve.return_value = FAR
        text = _run(
            _handler(planner, contact_store, resolver),
            "plane fahrt zu Glashaus in Coburg",
        )
        resolver.resolve.assert_called_once_with("Glashaus in Coburg", START)
        assert "Hinweis" not in text


class TestLogging:
    def test_log_line_without_address_and_key(
        self, planner, contact_store, resolver, caplog,
    ) -> None:
        resolver.resolve.return_value = FAR
        with caplog.at_level(logging.DEBUG):
            _run(_handler(planner, contact_store, resolver), "plane fahrt zu Glashaus")
        messages = [r.getMessage() for r in caplog.records]
        resolved = [m for m in messages if m.startswith("Stop aufgeloest")]
        assert resolved == [
            "Stop aufgeloest: Typ address -> place (Slot destination, "
            "Distanz zum Start 248 km)",
        ]
        joined = "\n".join(messages)
        for secret in (API_KEY, "AIza", "Glashaus", "Coburg", "Am Markt", HOME_ADDR):
            assert secret not in joined


def test_maps_link_destination_place_id() -> None:
    planner = RoutePlanner(API_KEY)
    try:
        link = planner.generate_maps_link("A", "Ziel-Adr", destination_place_id="ChIJz")
        without = planner.generate_maps_link("A", "Ziel-Adr")
    finally:
        planner.close()
    params = parse_qs(urlparse(link).query)
    assert params["destination"] == ["Ziel-Adr"]
    assert params["destination_place_id"] == ["ChIJz"]
    assert "destination_place_id" not in without


def test_integration_directions_gets_place_id(contact_store: MagicMock) -> None:
    """Echter Resolver + echter RoutePlanner, nur httpx gemockt."""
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
    dir_resp.raise_for_status.return_value = None
    dir_resp.json.return_value = {
        "status": "OK",
        "routes": [
            {
                "summary": "B2",
                "legs": [
                    {
                        "duration": {"value": 1080, "text": "18 Min."},
                        "distance": {"value": 7900, "text": "7,9 km"},
                        "start_address": HOME_ADDR,
                        "end_address": GLASHAUS.formatted_address,
                    },
                ],
            },
        ],
    }
    http = MagicMock(spec=httpx.Client)
    http.post.return_value = places_resp
    http.get.return_value = dir_resp
    geocoder = MagicMock()
    geocoder.geocode.return_value = START

    route_planner = RoutePlanner(API_KEY)
    route_planner._client.close()
    route_planner._client = http
    h = _handler(route_planner, contact_store, RoutePlaceResolver(API_KEY, geocoder, client=http))
    text = _run(h, "plane fahrt zu Glashaus")

    assert http.post.call_args.kwargs["json"]["locationBias"]["circle"]["center"] == {
        "latitude": START.lat,
        "longitude": START.lng,
    }
    params = http.get.call_args.kwargs["params"]
    assert params["destination"] == "place_id:ChIJglashaus"
    assert "Route zu Glashaus im Clarapark:" in text
    assert "destination_place_id=ChIJglashaus" in text
