"""MapsLinkBuilder -- Google-Maps-Deep-Links fuer Multi-Stop-Routen.

Phase 92 (E1): Provider-unabhaengige Util. Bewusst von
``GoogleMapsRoutePlanner`` getrennt, damit der Link auch funktioniert,
wenn die Route aus einer anderen Quelle kommt (Cache, persistierte
Route, externe Anfrage).

Format:
    https://www.google.com/maps/dir/?api=1
      &origin=<encoded>
      &destination=<encoded>
      &waypoints=<encoded>|<encoded>|...
      &travelmode=driving

Detail: ``quote_plus`` fuer origin / destination / einzelne Waypoints.
Die Pipes (|) zwischen Waypoints duerfen NICHT URL-encoded werden --
Google erwartet sie literal, sonst funktioniert der Link nicht.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote_plus


_BASE = "https://www.google.com/maps/dir/?api=1"
# Such-/Place-Endpoint (Phase 97): oeffnet EINEN Ort, keine Route. ``query``
# ist Pflicht (Google nutzt es als Anzeige-/Fallback-Text), ``query_place_id``
# pinnt den exakten Ort. Maps routet ab "Dein Standort" -- daher kein
# zweiter Routing-Call noetig (Konzept §5, YAGNI).
_PLACE_BASE = "https://www.google.com/maps/search/?api=1"

# Single source of truth fuer das Reisemodus-Vokabular (Phase 97, B3).
# Bewusst OEFFENTLICH (kein Unterstrich), damit place_types.normalize_travel_mode()
# und RADIUS_BY_MODE (NearbyPlaceSearch) hiergegen validieren, statt das Vokabular
# zu duplizieren. Aenderung hier ist die einzige Stelle.
VALID_TRAVEL_MODES = frozenset({"driving", "walking", "bicycling", "transit"})


@dataclass(frozen=True)
class Stop:
    """Ein Stop in der Route.

    Identisch zur ``Stop``-Dataclass im ``GoogleMapsRoutePlanner``, aber
    hier dupliziert, damit der LinkBuilder keinen Routing-Provider-Import
    braucht (provider-unabhaengig laut Konzept §MapsLinkBuilder).
    """

    address: str
    """Aufloesbare Adresse oder ``"lat,lng"``-Koordinaten-String."""

    label: str = ""
    """Anzeigename, derzeit nicht im Link verwendet -- Google nimmt nur
    den ``address``-String fuer das URL-Encoding."""

    place_id: str = ""
    """#1556 E2: Optionale Google-Place-ID. Wird als ``origin_place_id``/
    ``destination_place_id``/``waypoint_place_ids`` gesetzt und pinnt den
    Ort; ``address`` bleibt als Pflicht-Text im Link."""


class MapsLinkBuilder:
    """Baut Google-Maps-Deep-Links fuer Android-Auto-Anzeige."""

    def build_multi_stop_link(
        self,
        origin: Stop,
        waypoints: list[Stop],
        destination: Stop,
        travel_mode: str = "driving",
    ) -> str:
        """Baut den Deep-Link aus Origin + Waypoints + Destination.

        Args:
            origin: Startpunkt. Pflicht, ``address`` darf nicht leer sein.
            waypoints: Zwischenstops in der gewuenschten Reihenfolge.
                Leere Liste -> kein ``waypoints``-Parameter im URL.
            destination: Ziel. Pflicht, ``address`` darf nicht leer sein.
            travel_mode: ``driving`` (Default), ``walking``, ``bicycling``,
                ``transit``. Bei unbekanntem Wert: ValueError.

        Returns:
            Vollstaendige Google-Maps-URL.

        Raises:
            ValueError: leerer Origin/Destination oder unbekannter
                ``travel_mode``.
        """
        if not origin.address.strip():
            raise ValueError("origin.address darf nicht leer sein")
        if not destination.address.strip():
            raise ValueError("destination.address darf nicht leer sein")
        if travel_mode not in VALID_TRAVEL_MODES:
            raise ValueError(
                f"Unbekannter travel_mode '{travel_mode}'. "
                f"Erlaubt: {sorted(VALID_TRAVEL_MODES)}",
            )
        # Reihenfolge: origin, destination, waypoints, travelmode --
        # Google ignoriert Reihenfolge, aber lesbar bleibt's so.
        params = [
            f"origin={quote_plus(origin.address)}",
            f"destination={quote_plus(destination.address)}",
        ]
        # #1556 E2: Place-IDs pinnen den Ort (Place-IDs sind URL-sicher).
        if origin.place_id:
            params.append(f"origin_place_id={origin.place_id}")
        if destination.place_id:
            params.append(f"destination_place_id={destination.place_id}")
        if waypoints:
            non_empty = [wp for wp in waypoints if wp.address.strip()]
            if non_empty:
                encoded = [quote_plus(wp.address) for wp in non_empty]
                # Pipes BLEIBEN literal -- nicht durch quote_plus jagen.
                params.append("waypoints=" + "|".join(encoded))
                # waypoint_place_ids braucht genau einen Eintrag je
                # Waypoint -> nur setzen, wenn ALLE eine Place-ID haben.
                if all(wp.place_id for wp in non_empty):
                    params.append(
                        "waypoint_place_ids="
                        + "|".join(wp.place_id for wp in non_empty),
                    )
        params.append(f"travelmode={travel_mode}")
        return _BASE + "&" + "&".join(params)

    def build_place_link(self, name: str, place_id: str) -> str:
        """Baut einen Google-Maps-Link, der EINEN Ort oeffnet (Phase 97).

        Format:
            https://www.google.com/maps/search/?api=1
              &query=<encoded name>
              &query_place_id=<place_id>

        ``query_place_id`` pinnt den exakten Ort; ``query`` (der Name) ist
        Pflicht und dient Google als Anzeige-/Fallback-Text. Der Nutzer ist
        vor Ort -- Maps routet ab "Dein Standort", daher kein Routing-Link.

        Args:
            name: Anzeigename des Orts (wird URL-encodet).
            place_id: Google-Place-ID. Wird NICHT encodet -- Place-IDs sind
                bereits URL-sicher (``[A-Za-z0-9_-]``).

        Returns:
            Vollstaendige Google-Maps-URL.

        Raises:
            ValueError: leerer ``name`` oder leere ``place_id``.
        """
        if not name.strip():
            raise ValueError("name darf nicht leer sein")
        if not place_id.strip():
            raise ValueError("place_id darf nicht leer sein")
        return (
            f"{_PLACE_BASE}"
            f"&query={quote_plus(name)}"
            f"&query_place_id={place_id}"
        )
