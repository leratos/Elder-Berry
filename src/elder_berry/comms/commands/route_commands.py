"""RouteCommandHandler – Routenplanung via Google Maps Directions API.

Erkennt natürliche Spracheingaben wie:
- "plane meine fahrt zu Lisa"
- "fahrt von Mama zu Lisa, morgen um 16 uhr"
- "wie komme ich zu Lisa"
- "navigation zu Lisa"

Löst Kontaktnamen über ContactStore auf, berechnet Fahrtdauer via
RoutePlanner und liefert Abfahrtszeit + Google-Maps-Link.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from elder_berry.comms.commands.base import (
    CommandHandler,
    CommandPlugin,
    CommandResult,
    HandlerContext,
    user_friendly_error,
)
from elder_berry.tools.contact_address_resolver import (
    AddressResolution,
    HOME_SYNONYMS,
    is_home_synonym,
    looks_like_address,
    resolve_contact_address,
)
from elder_berry.tools.route_place_resolver import plausibility_hint

if TYPE_CHECKING:
    from elder_berry.tools.contact_store import ContactStore
    from elder_berry.tools.route_place_resolver import (
        RoutePlaceResolver,
        StopResolution,
    )
    from elder_berry.tools.route_planner import RoutePlanner


# Phase 92 (E0): Resolver in tools/contact_address_resolver.py
# ausgegliedert, damit der Multi-Stop-Handler die gleiche Logik nutzen
# kann. ``_AddressResolution`` (alt) heisst jetzt
# ``AddressResolution`` (oeffentlich) -- Alias bleibt fuer Klarheit.
_AddressResolution = AddressResolution


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

# "fahrt von Mama zu Lisa, morgen 16 uhr"
ROUTE_FROM_TO_PATTERN = re.compile(
    r"(?:plane|berechne|navigation)?\s*"
    r"(?:meine\s+)?(?:fahrt|reise|route|weg)?\s*"
    r"von\s+(.+?)\s+(?:zu|nach|richtung)\s+(.+)",
    re.IGNORECASE,
)

# #1589 E4: "Route von Lisa zum Glashaus" -- zum/zur NUR mit Pflicht-
# Routenwort vor "von X". Ohne diese Bedingung finge das unverankerte
# search auch "verschiebe termin von 10 zur besprechung" (#1583 F6).
ROUTE_FROM_TO_ROUTEWORD_PATTERN = re.compile(
    r"\b(?:plane|berechne|navigation|route|fahrt|reise)\b.*?"
    r"\bvon\s+(.+?)\s+(?:zum|zur)\s+(.+)",
    re.IGNORECASE,
)

# "plane (meine) fahrt/reise/route zu Lisa"
# "wie komme ich zu Lisa"
# "navigation zu Lisa"
# #1589 E4: zusaetzlich zum/zur, verblos am Satzanfang
# ("Route zum Glashaus", "die Route nach Berlin", "Fahrt zur Arbeit"; bewusst
# OHNE "weg", damit "weg zum Erfolg" nicht gefangen wird) und R3
# "fahr (mich) zum Bahnhof".
ROUTE_PLAN_PATTERN = re.compile(
    r"(?:"
    r"(?:plane|planen|berechne|navigation|navigiere|"
    r"wie\s+(?:komme|fahre)\s+ich)\s+"
    r"(?:meine\s+)?(?:fahrt|reise|route|weg)?\s*"
    r"|^(?:die\s+)?(?:route|fahrt|navigation)\s+"
    r"|^fahre?\s+(?:mich\s+)?"
    r")"
    r"(?:zu|zum|zur|nach|richtung)\s+(.+)",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Zeitparser
# ---------------------------------------------------------------------------

_TIME_PATTERN = re.compile(
    r"(?:um\s+)?(\d{1,2})(?::(\d{2}))?\s*(?:uhr)?",
    re.IGNORECASE,
)

_WEEKDAY_MAP: dict[str, int] = {
    "montag": 0,
    "dienstag": 1,
    "mittwoch": 2,
    "donnerstag": 3,
    "freitag": 4,
    "samstag": 5,
    "sonntag": 6,
}


def parse_arrival_time(text: str) -> datetime | None:
    """Extrahiert Ankunftszeit aus Freitext.

    Unterstützt:
    - "morgen um 16 uhr" → morgen 16:00
    - "übermorgen 10 uhr" → übermorgen 10:00
    - "um 14:30" → heute 14:30
    - "freitag um 9" → nächster Freitag 09:00
    - Keine Zeitangabe → None

    Returns:
        datetime oder None wenn keine Zeitangabe erkannt.
    """
    # Uhrzeit extrahieren
    time_match = _TIME_PATTERN.search(text)
    if not time_match:
        return None

    hour = int(time_match.group(1))
    minute = int(time_match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None

    now = datetime.now()
    target_date = now.date()

    text_lower = text.lower()

    # Datum-Keywords prüfen
    if "übermorgen" in text_lower:
        target_date = now.date() + timedelta(days=2)
    elif "morgen" in text_lower:
        target_date = now.date() + timedelta(days=1)
    else:
        # Wochentag prüfen
        for day_name, day_num in _WEEKDAY_MAP.items():
            if day_name in text_lower:
                days_ahead = day_num - now.weekday()
                if days_ahead <= 0:
                    days_ahead += 7
                target_date = now.date() + timedelta(days=days_ahead)
                break

    return datetime(target_date.year, target_date.month, target_date.day, hour, minute)


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class RouteCommandHandler(CommandHandler):
    """Routenplanung via Google Maps Directions API."""

    def __init__(
        self,
        route_planner: RoutePlanner,
        contact_store: ContactStore,
        default_user_id: str = "",
        place_resolver: RoutePlaceResolver | None = None,
    ) -> None:
        self._planner = route_planner
        self._contacts = contact_store
        self._default_user_id = default_user_id
        # #1568 E6: None -> bisheriges Verhalten (kein Ortsbezug).
        self._place_resolver = place_resolver

    @property
    def patterns(self) -> list[tuple[re.Pattern[str], str, bool, bool]]:
        return [
            # "von X zu Y" muss vor "zu Y" stehen (spezifischer)
            (ROUTE_FROM_TO_PATTERN, "route_from_to", False, True),
            (ROUTE_FROM_TO_ROUTEWORD_PATTERN, "route_from_to", False, True),
            (ROUTE_PLAN_PATTERN, "route_plan", False, True),
        ]

    @property
    def keywords(self) -> dict[str, list[str]]:
        return {
            "route_plan": [
                "plane fahrt",
                "plane reise",
                "plane route",
                "navigation zu",
                "navigiere zu",
                "wie komme ich",
                "wie fahre ich",
                "route zu",
                "fahrt zu",
            ],
        }

    @property
    def command_descriptions(self) -> list[str]:
        return [
            "plane fahrt zu <Name oder Ort>: Route von Zuhause zu Kontakt oder Ort "
            "berechnen",
            "route zum/zur/nach <Ort>: Route von Zuhause (auch 'fahr mich zum <Ort>')",
            "fahrt von <Name> zu <Name>: Route zwischen zwei Kontakten oder Orten "
            "(auch 'Route von <Name> zum <Ort>')",
            "wie komme ich zu/zum/nach <Name oder Ort>: Route von Zuhause berechnen",
            'Optional Ankunftszeit: "morgen um 16 uhr", "übermorgen 10 uhr"',
        ]

    def execute(self, command: str, raw_text: str) -> CommandResult:
        if command == "route_from_to":
            return self._cmd_route_from_to(raw_text)

        if command == "route_plan":
            return self._cmd_route_plan(raw_text)

        return CommandResult(command=command, success=False, fallthrough=True)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def _cmd_route_from_to(self, raw_text: str) -> CommandResult:
        """Route von X nach Y (expliziter Start)."""
        m = ROUTE_FROM_TO_PATTERN.search(raw_text)
        if not m:
            m = ROUTE_FROM_TO_ROUTEWORD_PATTERN.search(raw_text)
        if not m:
            return CommandResult(
                command="route_from_to",
                success=False,
                fallthrough=True,
            )
        origin_name = m.group(1).strip()
        dest_name = m.group(2).strip()
        # Zeitangabe aus dest_name entfernen
        dest_name = self._strip_time_suffix(dest_name)
        return self._plan_route(origin_name, dest_name, raw_text)

    def _cmd_route_plan(self, raw_text: str) -> CommandResult:
        """Route von Zuhause nach Y."""
        m = ROUTE_PLAN_PATTERN.search(raw_text)
        if not m:
            return CommandResult(
                command="route_plan",
                success=False,
                fallthrough=True,
            )
        dest_name = m.group(1).strip()
        dest_name = self._strip_time_suffix(dest_name)
        return self._plan_route(None, dest_name, raw_text)

    def _plan_route(
        self,
        origin_name: str | None,
        dest_name: str,
        raw_text: str,
    ) -> CommandResult:
        """Kernlogik: Adressen auflösen → API → Antwort formatieren."""
        command = "route_from_to" if origin_name else "route_plan"

        # 1. Kontakte auflösen -- Mehrdeutigkeit zuerst pruefen, sonst
        # faehrt Saleria still zum falschen Kontakt bei zwei "Lisa".
        origin_res = self._resolve_contact(origin_name)
        dest_res = self._resolve_contact(dest_name)

        if origin_res.ambiguous_matches:
            return self._ambiguous_response(command, origin_name, origin_res)
        if dest_res.ambiguous_matches:
            return self._ambiguous_response(command, dest_name, dest_res)

        origin_addr = origin_res.address
        dest_addr = dest_res.address

        if not origin_addr:
            if is_home_synonym(origin_name):
                return CommandResult(
                    command=command,
                    success=True,
                    text="Bitte lege einen Kontakt mit Gruppe 'home' an, "
                    "damit ich deinen Startpunkt kenne.",
                )
            return CommandResult(
                command=command,
                success=True,
                text=f"Ich konnte keine Adresse für '{origin_name}' finden. "
                f"Ist eine Adresse im Kontakt hinterlegt?",
            )

        # #1568 E6: Freies Ziel (Adresse oder kein Kontakt) per Places
        # searchText mit Bias um den Start aufloesen -- gleiche Regeln wie
        # Multi-Stop E1. None -> bisheriges Verhalten.
        place_res = self._resolve_destination(origin_addr, dest_name, dest_res)

        if not dest_addr and place_res is None:
            return CommandResult(
                command=command,
                success=True,
                text=f"Ich konnte keine Adresse für '{dest_name}' finden. "
                f"Verwende einen Kontaktnamen oder eine direkte Adresse "
                f"(z.B. Musterstr. 1, 12345 Berlin).",
            )

        dest_label = dest_name
        directions_dest = dest_addr or ""
        link_dest = dest_addr or ""
        link_place_id = ""
        hint: str | None = None
        if place_res is not None:
            place = place_res.place
            dest_label = place.name or dest_name
            directions_dest = f"place_id:{place.place_id}"
            link_dest = place.formatted_address or place.name or dest_name
            link_place_id = place.place_id
            hint = plausibility_hint(
                label=dest_label,
                distance_km=place_res.distance_km,
                is_area=place.is_area,
                locality=place.locality,
                query_text=dest_name,
            )

        # 2. Ankunftszeit parsen
        arrival = parse_arrival_time(raw_text)

        # 3. Route abfragen
        try:
            from elder_berry.tools.route_planner import RouteError

            result = self._planner.get_route(origin_addr, directions_dest)
        except RouteError as e:
            return CommandResult(
                command=command,
                success=True,
                text=user_friendly_error(e, "Route"),
            )
        except Exception as e:
            logger.error("Route-API Fehler: %s", e)
            return CommandResult(
                command=command,
                success=True,
                text=user_friendly_error(e, "Routenberechnung"),
            )

        # 4. Abfahrtszeit berechnen (wenn Ankunftszeit angegeben)
        departure_info = ""
        if arrival:
            departure = self._planner.calculate_departure(
                arrival,
                result.duration_seconds,
            )
            departure_info = (
                f"Du solltest spätestens um {departure.strftime('%H:%M')} "
                f"losfahren ({self._planner.buffer_minutes} Min Puffer).\n"
            )

        # 5. Google Maps Link
        link = self._planner.generate_maps_link(
            origin_addr,
            link_dest,
            destination_place_id=link_place_id,
        )

        # 6. Antwort zusammenbauen
        response = (
            f"Route zu {dest_label}:\n"
            f"{result.end_address}\n"
            f"Fahrtdauer: {result.duration_text} ({result.distance_text})\n"
            f"{departure_info}"
            f"{link}"
        )
        if hint:
            response += f"\n\n{hint}"
        return CommandResult(command=command, success=True, text=response)

    def _resolve_destination(
        self,
        origin_addr: str,
        dest_name: str,
        dest_res: _AddressResolution,
    ) -> StopResolution | None:
        """#1568 E6: Ziel mit Ortsbezug aufloesen, wenn es kein Kontakt ist.

        Aufgeloest werden direkte Adressen und Namen ohne Kontakttreffer
        ("Glashaus"). Kontakte und Zuhause bleiben unveraendert (wie E1:
        nur Stops vom Typ address).
        """
        resolver = self._place_resolver
        if resolver is None or is_home_synonym(dest_name):
            return None
        if not looks_like_address(dest_name):
            if dest_res.address is not None:
                return None  # eindeutiger Kontakt mit Adresse
            # address=None heisst "kein Kontakt" ODER "Kontakt ohne
            # Adresse". Letzteres NICHT per Places raten (sonst faehrt
            # Saleria fuer "Lisa" zu irgendeinem Laden namens Lisa).
            if self._contacts.search(self._default_user_id, dest_name):
                return None
        center = resolver.locate(origin_addr)
        return resolver.resolve_stop(dest_name, center, slot="destination")

    # ------------------------------------------------------------------
    # Hilfsmethoden
    # ------------------------------------------------------------------

    # Phase 92 (E0): Synonyme + Address-Pattern leben jetzt in
    # ``contact_address_resolver``. Aliase fuer bestehende Tests, die
    # ``handler._HOME_SYNONYMS`` referenzieren.
    _HOME_SYNONYMS = HOME_SYNONYMS

    def _resolve_contact(self, name: str | None) -> _AddressResolution:
        """Duenner Forwarder auf ``resolve_contact_address``.

        Phase 92 (E0): die Logik lebt in ``contact_address_resolver``;
        der Handler reicht nur den ContactStore + default_user_id durch.
        Bleibt als Methode bestehen, damit Tests (private Inspektion in
        ``TestResolveContact``) und Sub-Handler weiterhin denselben
        Aufruf nutzen koennen.
        """
        return resolve_contact_address(self._contacts, self._default_user_id, name)

    @staticmethod
    def _ambiguous_response(
        command: str,
        queried_name: str | None,
        res: _AddressResolution,
    ) -> CommandResult:
        """Rueckfrage-Antwort bei mehrdeutiger Kontakt-Suche.

        Listet die Kandidaten auf und bittet um spezifischere Eingabe.
        """
        name_display = queried_name or "Startpunkt"
        lines = [f"Mehrere Kontakte für '{name_display}' gefunden:"]
        for n in res.ambiguous_matches:
            lines.append(f"  • {n}")
        lines.append(
            "Bitte sei spezifischer (z.B. mit vollem Namen wie 'Lisa Müller')."
        )
        return CommandResult(
            command=command,
            success=True,
            text="\n".join(lines),
        )

    @staticmethod
    def _strip_time_suffix(name: str) -> str:
        """Entfernt Zeitangaben am Ende des Namens.

        'lisa, morgen um 16 uhr' → 'lisa'
        'lisa morgen 16 uhr' → 'lisa'
        """
        # Komma-Trennung: alles nach dem Komma ist vermutlich Zeitangabe
        if "," in name:
            name = name.split(",")[0].strip()
        # Zeitangabe ohne Komma: "lisa morgen um 16 uhr"
        for keyword in ("ankunft", "morgen", "übermorgen", "um ", "heute"):
            idx = name.lower().find(keyword)
            if idx > 0:
                name = name[:idx].strip()
                break
        # Wochentage
        for day in _WEEKDAY_MAP:
            idx = name.lower().find(day)
            if idx > 0:
                name = name[:idx].strip()
                break
        return name


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Manifest
# ---------------------------------------------------------------------------

HELP_SECTION_ROUTE = """Routenplanung:
  plane fahrt zu <Name|Ort> -- Route von Zuhause zu Kontakt oder Ort
  Route zum/nach <Ort> / fahr mich zum <Ort> -- Route von Zuhause
  wie komme ich zu/zum/nach <Name|Ort> -- Route von Zuhause
  fahrt von <Name> zu <Name> / Route von <Name> zum <Ort> -- mit Startpunkt
  Optional: "morgen um 16 uhr", "uebermorgen 10 uhr" -> Abfahrtszeit"""


def _factory(ctx: HandlerContext) -> CommandHandler | None:
    if ctx.route_planner is None or ctx.contact_store is None:
        return None
    return RouteCommandHandler(
        route_planner=ctx.route_planner,
        contact_store=ctx.contact_store,
        default_user_id=ctx.default_user_id,
        place_resolver=ctx.route_place_resolver,
    )


PLUGIN = CommandPlugin(
    name="route",
    priority=76,
    category="web",
    help_section=HELP_SECTION_ROUTE,
    factory=_factory,
)
