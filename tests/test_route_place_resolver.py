"""Tests fuer RoutePlaceResolver (#1556 E1).

Kein Netzwerk: httpx.Client und GoogleGeocoder sind gemockt.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from elder_berry.tools.google_geocoder import GeocoderConfigError, LatLng
from elder_berry.tools.route_place_resolver import (
    BIAS_RADIUS_M,
    PLACES_URL,
    PlaceResolutionError,
    ResolvedPlace,
    RoutePlaceResolver,
    haversine_km,
)

API_KEY = "test-key"
LEIPZIG = LatLng(lat=51.3397, lng=12.3731)
BERLIN = LatLng(lat=52.5200, lng=13.4050)


def _place(
    *,
    place_id: str = "ChIJglashaus",
    name: str = "Glashaus im Clarapark",
    address: str = "Karl-Tauchnitz-Straße 26, 04107 Leipzig, Deutschland",
    location: dict[str, float] | None = None,
    types: list[str] | None = None,
    components: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    place: dict[str, Any] = {
        "id": place_id,
        "displayName": {"text": name, "languageCode": "de"},
        "formattedAddress": address,
        "location": location or {"latitude": 51.3325, "longitude": 12.3630},
        "types": types or ["restaurant", "establishment"],
    }
    if components is not None:
        place["addressComponents"] = components
    return place


def _client(
    *,
    response: dict[str, Any] | None = None,
    status: int = 200,
    exc: Exception | None = None,
) -> MagicMock:
    client = MagicMock(spec=httpx.Client)
    if exc is not None:
        client.post.side_effect = exc
        return client
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status
    resp.json.return_value = response if response is not None else {}
    client.post.return_value = resp
    return client


def _resolver(client: MagicMock, geocoder: MagicMock | None = None) -> RoutePlaceResolver:
    return RoutePlaceResolver(API_KEY, geocoder or MagicMock(), client=client)


class TestConstructor:
    def test_empty_key_raises(self) -> None:
        with pytest.raises(ValueError, match="api_key"):
            RoutePlaceResolver("", MagicMock())

    def test_close_keeps_injected_client(self) -> None:
        client = _client()
        _resolver(client).close()
        client.close.assert_not_called()


class TestResolveRequest:
    def test_bias_circle_around_start(self) -> None:
        client = _client(response={"places": [_place()]})
        _resolver(client).resolve("Glashaus", LEIPZIG)

        url = client.post.call_args.args[0]
        body = client.post.call_args.kwargs["json"]
        headers = client.post.call_args.kwargs["headers"]
        assert url == PLACES_URL
        assert body["textQuery"] == "Glashaus"
        circle = body["locationBias"]["circle"]
        assert circle["center"] == {"latitude": LEIPZIG.lat, "longitude": LEIPZIG.lng}
        assert circle["radius"] == float(BIAS_RADIUS_M)
        assert headers["X-Goog-Api-Key"] == API_KEY
        for field in ("places.id", "places.location", "places.types"):
            assert field in headers["X-Goog-FieldMask"]
        # Key nur im Header, nie im Body.
        assert API_KEY not in str(body)

    def test_no_bias_without_center(self) -> None:
        client = _client(response={"places": [_place()]})
        _resolver(client).resolve("Karl-Tauchnitz-Str. 26, Leipzig", None)
        assert "locationBias" not in client.post.call_args.kwargs["json"]

    def test_result_fields(self) -> None:
        client = _client(response={"places": [_place()]})
        place = _resolver(client).resolve("Glashaus", LEIPZIG)
        assert place is not None
        assert place.place_id == "ChIJglashaus"
        assert place.name == "Glashaus im Clarapark"
        assert place.formatted_address.startswith("Karl-Tauchnitz")
        assert place.location == LatLng(lat=51.3325, lng=12.3630)
        assert place.locality == "Leipzig"
        assert place.is_area is False

    def test_empty_text_no_call(self) -> None:
        client = _client()
        assert _resolver(client).resolve("   ", LEIPZIG) is None
        client.post.assert_not_called()


class TestResolveErrors:
    def test_no_hit_returns_none(self) -> None:
        assert _resolver(_client(response={})).resolve("xyz", LEIPZIG) is None

    def test_place_without_id_returns_none(self) -> None:
        client = _client(response={"places": [_place(place_id="")]})
        assert _resolver(client).resolve("xyz", LEIPZIG) is None

    @pytest.mark.parametrize("status", [400, 403, 429, 500])
    def test_http_error_raises(self, status: int) -> None:
        with pytest.raises(PlaceResolutionError, match=str(status)):
            _resolver(_client(status=status)).resolve("Glashaus", LEIPZIG)

    def test_transport_error_raises(self) -> None:
        client = _client(exc=httpx.ConnectTimeout("timeout"))
        with pytest.raises(PlaceResolutionError, match="ConnectTimeout"):
            _resolver(client).resolve("Glashaus", LEIPZIG)

    def test_non_json_raises(self) -> None:
        client = _client()
        client.post.return_value.json.side_effect = ValueError("kaputt")
        with pytest.raises(PlaceResolutionError):
            _resolver(client).resolve("Glashaus", LEIPZIG)


class TestLocality:
    def test_from_address_components(self) -> None:
        comps = [
            {"longText": "26", "types": ["street_number"]},
            {"longText": "Leipzig", "types": ["locality", "political"]},
        ]
        client = _client(
            response={"places": [_place(address="irgendwas", components=comps)]},
        )
        place = _resolver(client).resolve("Glashaus", LEIPZIG)
        assert place is not None and place.locality == "Leipzig"

    def test_fallback_strips_postal_code(self) -> None:
        client = _client(
            response={"places": [_place(address="Hauptstr. 1, 96450 Coburg, Deutschland")]},
        )
        place = _resolver(client).resolve("Glashaus", LEIPZIG)
        assert place is not None and place.locality == "Coburg"

    def test_fallback_empty_address(self) -> None:
        client = _client(response={"places": [_place(address="")]})
        place = _resolver(client).resolve("Glashaus", LEIPZIG)
        assert place is not None and place.locality == ""


class TestIsArea:
    @pytest.mark.parametrize(
        ("types", "expected"),
        [
            (("locality", "political"), True),
            (("administrative_area_level_1", "political"), True),
            (("restaurant", "establishment"), False),
            ((), False),
        ],
    )
    def test_is_area(self, types: tuple[str, ...], expected: bool) -> None:
        place = ResolvedPlace("id", "n", "a", None, types, "")
        assert place.is_area is expected


class TestLocate:
    def test_delegates_to_geocoder(self) -> None:
        geocoder = MagicMock()
        geocoder.geocode.return_value = LEIPZIG
        assert _resolver(_client(), geocoder).locate("Hauptstr. 12, Leipzig") == LEIPZIG

    @pytest.mark.parametrize(
        "exc",
        [GeocoderConfigError("denied"), httpx.ReadTimeout("t"), ValueError("leer")],
    )
    def test_errors_return_none(self, exc: Exception) -> None:
        geocoder = MagicMock()
        geocoder.geocode.side_effect = exc
        assert _resolver(_client(), geocoder).locate("Hauptstr. 12") is None

    def test_empty_address_no_call(self) -> None:
        geocoder = MagicMock()
        assert _resolver(_client(), geocoder).locate("") is None
        geocoder.geocode.assert_not_called()


def test_haversine_leipzig_berlin() -> None:
    # Luftlinie Leipzig-Berlin ca. 150 km.
    assert 145 < haversine_km(LEIPZIG, BERLIN) < 155
    assert haversine_km(LEIPZIG, LEIPZIG) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# #1568 E6 / #1570 E8: gemeinsame Logik fuer Multi- und Single-Stop
# ---------------------------------------------------------------------------

from elder_berry.tools.route_place_resolver import (  # noqa: E402
    PLAUSIBLE_DISTANCE_KM,
    mentions_locality,
    plausibility_hint,
)


class TestResolveStop:
    def test_hit_with_distance_and_log(self, caplog: pytest.LogCaptureFixture) -> None:
        client = _client(response={"places": [_place()]})
        with caplog.at_level(logging.INFO):
            res = _resolver(client).resolve_stop("Glashaus", LEIPZIG, slot="destination")
        assert res is not None
        assert res.place.place_id == "ChIJglashaus"
        assert res.distance_km is not None and res.distance_km < 2
        msgs = [r.getMessage() for r in caplog.records]
        assert msgs == [
            "Stop aufgeloest: Typ address -> place (Slot destination, "
            "Distanz zum Start 1 km)",
        ]

    def test_without_center_distance_unknown(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        client = _client(response={"places": [_place()]})
        with caplog.at_level(logging.INFO):
            res = _resolver(client).resolve_stop("Glashaus", None, slot="origin")
        assert res is not None and res.distance_km is None
        assert "Distanz zum Start unbekannt" in caplog.records[-1].getMessage()

    def test_no_hit_warns_returns_none(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            res = _resolver(_client(response={})).resolve_stop(
                "Glashaus", LEIPZIG, slot="destination",
            )
        assert res is None
        assert "ohne Treffer" in caplog.records[-1].getMessage()

    def test_api_error_warns_returns_none(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING):
            res = _resolver(_client(status=500)).resolve_stop(
                "Glashaus", LEIPZIG, slot="destination",
            )
        assert res is None
        msg = caplog.records[-1].getMessage()
        assert "fehlgeschlagen" in msg and "Glashaus" not in msg


class TestMentionsLocality:
    @pytest.mark.parametrize(
        ("text", "locality", "expected"),
        [
            ("Glashaus in Leipzig", "Leipzig", True),
            ("glashaus in LEIPZIG", "Leipzig", True),
            ("Cafe in Muenchen", "München", True),
            ("Cafe in München", "Muenchen", True),
            ("Glashaus", "Leipzig", False),
            ("Hallenbad", "Halle", False),
            ("Glashaus in Connewitz", "Leipzig", False),
            ("Glashaus in Leipzig", "", False),
        ],
    )
    def test_cases(self, text: str, locality: str, expected: bool) -> None:
        assert mentions_locality(text, locality) is expected


class TestPlausibilityHint:
    def _hint(self, **kw: Any) -> str | None:
        args: dict[str, Any] = {
            "label": "Glashaus",
            "distance_km": 200.0,
            "is_area": False,
            "locality": "Leipzig",
            "query_text": "Glashaus",
        }
        args.update(kw)
        return plausibility_hint(**args)

    def test_far_establishment(self) -> None:
        assert self._hint() == (
            "Hinweis: Glashaus liegt ca. 200 km entfernt (Leipzig). "
            "Falls du einen anderen Ort meinst, nenn den Ort dazu."
        )

    def test_e8_locality_named(self) -> None:
        assert self._hint(query_text="Glashaus in Leipzig") is None

    def test_area_no_hint(self) -> None:
        assert self._hint(is_area=True) is None

    def test_threshold_and_unknown(self) -> None:
        assert self._hint(distance_km=PLAUSIBLE_DISTANCE_KM) is None
        assert self._hint(distance_km=None) is None

    def test_without_locality_no_parentheses(self) -> None:
        hint = self._hint(locality="")
        assert hint is not None and "entfernt." in hint
