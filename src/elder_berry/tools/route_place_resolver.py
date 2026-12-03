"""RoutePlaceResolver -- Freitext-Routenziele mit Ortsbezug aufloesen.

#1556 E1 (Befund #1554): Ziele vom Typ ``address`` gingen bisher als
Freitext an die Directions API. Ohne Ortsbezug waehlte Google fuer
"Glashaus" einen ca. 250 km entfernten Ort, waehrend der Maps-Link im
Browser (mit Standort-Kontext) das richtige Glashaus in Leipzig fand.

Diese Klasse loest einen Freitext per Places ``searchText`` auf, mit
weichem ``locationBias``-Kreis um den Startpunkt, und liefert
``place_id``, Anzeigename, Adresse, Koordinaten und Typen. Der Aufrufer
(MultiStopRouteCommandHandler) gibt die ``place_id`` an Directions und
in den Maps-Link weiter, damit Antwort und Link denselben Ort meinen.

Der Startpunkt fuer den Bias kommt aus dem ``GoogleGeocoder`` (Phase 97),
dieselbe Instanz wie in der Umkreissuche (Konstruktor-DI).

Fehler-Semantik: ``resolve`` liefert ``None`` bei "kein Treffer" und
wirft ``PlaceResolutionError`` bei API-/HTTP-Fehlern. ``locate`` faengt
alle Geocoder-Fehler und liefert dann ``None`` -- ein fehlender Bias ist
kein Grund, die Route abzubrechen. Logs enthalten keine Adressen und
keinen Key.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any

import httpx

from elder_berry.tools.google_geocoder import (
    GeocoderConfigError,
    GoogleGeocoder,
    LatLng,
)

logger = logging.getLogger(__name__)

PLACES_URL = "https://places.googleapis.com/v1/places:searchText"

# Radius des weichen locationBias-Kreises um den Start (Meter). Der Bias
# ist kein Filter: Ein Ziel ausserhalb bleibt erreichbar, Google zieht
# nur nahe Treffer vor. searchText erlaubt max. 50 km.
BIAS_RADIUS_M = 30_000

# Field-Mask: genau das, was Directions, Link und Plausibilitaetshinweis
# brauchen (alles Text-Search-Pro-Felder, kein Enterprise-SKU).
_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,"
    "places.location,places.types,places.addressComponents"
)

_EARTH_RADIUS_KM = 6_371.0

# #1556 E3: Ab dieser Luftlinie zum Start (km) bekommt ein aufgeloestes
# Nicht-Orts-Ziel (kein locality/administrative_area_*) einen Hinweis.
# Gemeinsam fuer Multi-Stop und Single-Stop (#1568 E6).
PLAUSIBLE_DISTANCE_KM = 100.0

_UMLAUT_MAP = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})

# Typen, die ein Stadt- oder Regionsziel markieren ("Berlin", "Sachsen").
# Bei solchen Zielen ist eine grosse Entfernung gewollt, kein Hinweis.
_AREA_TYPE = "locality"
_AREA_TYPE_PREFIX = "administrative_area_level_"


class PlaceResolutionError(Exception):
    """Places-API- oder HTTP-Fehler bei der Ortsaufloesung."""


@dataclass(frozen=True)
class ResolvedPlace:
    """Ein per searchText aufgeloester Ort."""

    place_id: str
    name: str
    """``displayName.text``, z.B. ``"Glashaus im Clarapark"``."""
    formatted_address: str
    location: LatLng | None
    types: tuple[str, ...]
    locality: str
    """Ort fuer den Hinweistext (``addressComponents`` locality,
    Fallback aus ``formattedAddress``). Leer, wenn nicht bestimmbar."""

    @property
    def is_area(self) -> bool:
        """``True`` fuer Stadt-/Regionsziele (locality/administrative_area_*)."""
        return any(
            t == _AREA_TYPE or t.startswith(_AREA_TYPE_PREFIX) for t in self.types
        )


@dataclass(frozen=True)
class StopResolution:
    """Ergebnis von ``resolve_stop``: Treffer plus Luftlinie zum Start."""

    place: ResolvedPlace
    distance_km: float | None
    """``None``, wenn kein Bias-Zentrum bekannt war."""


def _normalize(text: str) -> str:
    return text.casefold().translate(_UMLAUT_MAP)


def mentions_locality(query_text: str, locality: str) -> bool:
    """#1570 E8: Hat der Nutzer den Ort des Treffers selbst genannt?

    Case-insensitiv, Umlaute normalisiert (ae/oe/ue/ss), als ganzes Wort.
    Ortsteile oder Umschreibungen ("in Connewitz") werden bewusst nicht
    erkannt (bekannte Grenze laut #1570).
    """
    loc = _normalize(locality).strip()
    if not loc:
        return False
    pattern = r"(?<!\w)" + re.escape(loc) + r"(?!\w)"
    return re.search(pattern, _normalize(query_text)) is not None


def plausibility_hint(
    *,
    label: str,
    distance_km: float | None,
    is_area: bool,
    locality: str,
    query_text: str,
) -> str | None:
    """#1556 E3 / #1570 E8: Hinweiszeile fuer ein weit entferntes Ziel.

    Kein Hinweis bei Stadt-/Regionszielen, ohne bekannte Distanz, bis
    ``PLAUSIBLE_DISTANCE_KM`` und wenn der Nutzer den Ort selbst genannt
    hat. Gemeinsam fuer Multi-Stop- und Single-Stop-Routen.
    """
    if is_area or distance_km is None or distance_km <= PLAUSIBLE_DISTANCE_KM:
        return None
    if mentions_locality(query_text, locality):
        return None
    where = f" ({locality})" if locality else ""
    return (
        f"Hinweis: {label} liegt ca. {distance_km:.0f} km entfernt{where}. "
        "Falls du einen anderen Ort meinst, nenn den Ort dazu."
    )


def haversine_km(a: LatLng, b: LatLng) -> float:
    """Luftlinie zwischen zwei Punkten in km."""
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat = lat2 - lat1
    dlng = math.radians(b.lng - a.lng)
    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    )
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(h))


class RoutePlaceResolver:
    """Loest Routen-Freitexte per Places searchText mit Ortsbezug auf."""

    def __init__(
        self,
        api_key: str,
        geocoder: GoogleGeocoder,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
        bias_radius_m: int = BIAS_RADIUS_M,
    ) -> None:
        if not api_key:
            raise ValueError("api_key darf nicht leer sein")
        self._api_key = api_key
        self._geocoder = geocoder
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None
        self._bias_radius_m = bias_radius_m

    def locate(self, address: str) -> LatLng | None:
        """Koordinaten einer bekannten Adresse (Start fuer den Bias).

        Faengt alle Geocoder-Fehler: ohne Koordinaten wird nur ohne
        Ortsbezug aufgeloest, die Route selbst laeuft weiter.
        """
        if not address.strip():
            return None
        try:
            return self._geocoder.geocode(address)
        except (GeocoderConfigError, httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "Startpunkt nicht geocodierbar (%s), Aufloesung ohne Ortsbezug",
                type(exc).__name__,
            )
            return None

    def resolve(
        self,
        text: str,
        bias_center: LatLng | None = None,
    ) -> ResolvedPlace | None:
        """Freitext -> bester Treffer oder ``None`` (kein Treffer).

        Raises:
            PlaceResolutionError: HTTP-Fehler, Rate-Limit, Key-Problem
                oder unlesbare Antwort.
        """
        if not text.strip():
            return None
        headers = {
            "X-Goog-Api-Key": self._api_key,
            "X-Goog-FieldMask": _FIELD_MASK,
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "textQuery": text,
            "languageCode": "de",
            "pageSize": 1,
        }
        if bias_center is not None:
            body["locationBias"] = {
                "circle": {
                    "center": {
                        "latitude": bias_center.lat,
                        "longitude": bias_center.lng,
                    },
                    "radius": float(self._bias_radius_m),
                },
            }

        try:
            resp = self._client.post(PLACES_URL, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise PlaceResolutionError(
                f"Places API: {type(exc).__name__}",
            ) from exc
        if resp.status_code >= 400:
            raise PlaceResolutionError(f"Places API: HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise PlaceResolutionError("Places API: Antwort kein JSON") from exc

        places = data.get("places") if isinstance(data, dict) else None
        if not places or not isinstance(places[0], dict):
            return None
        return self._to_place(places[0])

    def resolve_stop(
        self,
        text: str,
        center: LatLng | None,
        *,
        slot: str,
        intent_type: str = "address",
    ) -> StopResolution | None:
        """Ein Routen-Stop: ``resolve`` plus Fallback-Logging (E1) und
        E4-Logzeile. Gemeinsam fuer Multi-Stop und Single-Stop.

        Returns:
            ``None`` bei "kein Treffer" oder API-Fehler -- der Aufrufer
            faellt dann auf sein bisheriges Verhalten (Freitext) zurueck.
            Logs enthalten weder Adresse noch Key.
        """
        try:
            place = self.resolve(text, center)
        except PlaceResolutionError as exc:
            logger.warning(
                "Stop-Aufloesung fehlgeschlagen (%s, Slot %s): %s -- Freitext",
                intent_type,
                slot,
                exc,
            )
            return None
        if place is None:
            logger.warning(
                "Stop-Aufloesung ohne Treffer (%s, Slot %s) -- Freitext",
                intent_type,
                slot,
            )
            return None
        distance: float | None = None
        if center is not None and place.location is not None:
            distance = haversine_km(center, place.location)
        logger.info(
            "Stop aufgeloest: Typ %s -> place (Slot %s, Distanz zum Start %s)",
            intent_type,
            slot,
            f"{distance:.0f} km" if distance is not None else "unbekannt",
        )
        return StopResolution(place=place, distance_km=distance)

    def close(self) -> None:
        """HTTP-Client schliessen, falls wir ihn besitzen."""
        if self._owns_client:
            self._client.close()

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    @classmethod
    def _to_place(cls, place: dict[str, Any]) -> ResolvedPlace | None:
        place_id = str(place.get("id") or "")
        if not place_id:
            return None
        display = place.get("displayName") or {}
        name = str(display.get("text") or "") if isinstance(display, dict) else ""
        formatted = str(place.get("formattedAddress") or "")
        types = tuple(str(t) for t in (place.get("types") or []))
        return ResolvedPlace(
            place_id=place_id,
            name=name,
            formatted_address=formatted,
            location=cls._location(place.get("location")),
            types=types,
            locality=cls._locality(place.get("addressComponents"), formatted),
        )

    @staticmethod
    def _location(raw: Any) -> LatLng | None:
        if not isinstance(raw, dict):
            return None
        lat, lng = raw.get("latitude"), raw.get("longitude")
        if lat is None or lng is None:
            return None
        try:
            return LatLng(lat=float(lat), lng=float(lng))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _locality(components: Any, formatted: str) -> str:
        """Ort aus ``addressComponents``, sonst aus ``formattedAddress``.

        Fallback-Heuristik fuer "Strasse 1, 04107 Leipzig, Deutschland":
        Land (letzter Teil) weg, vom vorletzten Teil die PLZ abschneiden.
        """
        if isinstance(components, list):
            for wanted in ("locality", "postal_town"):
                for comp in components:
                    if not isinstance(comp, dict):
                        continue
                    if wanted in (comp.get("types") or []):
                        text = str(comp.get("longText") or "").strip()
                        if text:
                            return text
        parts = [p.strip() for p in formatted.split(",") if p.strip()]
        if len(parts) >= 2:
            candidate = parts[-2]
        elif parts:
            candidate = parts[0]
        else:
            return ""
        tokens = candidate.split()
        while tokens and tokens[0].isdigit():
            tokens.pop(0)
        return " ".join(tokens)
