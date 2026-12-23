"""CommandHandler ABC – Basisklasse für domänenspezifische Command-Handler.

Jeder Handler registriert seine Patterns und Keywords und kann
Commands parsen und ausführen.

Phase 77: Plugin-Registry-Format (CommandPlugin) und Service-Container
(HandlerContext) leben hier, damit jeder Handler sie ohne Zirkular-Import
nutzen kann.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx

from elder_berry.core.log_redaction import LogRedactor

if TYPE_CHECKING:
    from elder_berry.actions.base import ActionController
    from elder_berry.actions.computer_use import ComputerUseController
    from elder_berry.avatar.base import AvatarRenderer
    from elder_berry.comms.briefing_scheduler import BriefingScheduler
    from elder_berry.comms.pending_confirmation import PendingConfirmationStore
    from elder_berry.core.audio_router import AudioRouter
    from elder_berry.core.privacy_state import PrivacyState
    from elder_berry.core.secret_store import SecretStore
    from elder_berry.core.tower_agent import TowerAgent
    from elder_berry.llm.anthropic_client import AnthropicClient
    from elder_berry.robot.client import RobotClient
    from elder_berry.system.info import SystemMonitor
    from elder_berry.tools.brave_search_client import BraveSearchClient
    from elder_berry.tools.caldav_tasks import CalDAVTaskClient
    from elder_berry.tools.carddav_sync import CardDAVSyncClient
    from elder_berry.tools.contact_store import ContactStore
    from elder_berry.tools.document_classifier import DocumentClassifier
    from elder_berry.tools.document_reader import DocumentReader
    from elder_berry.tools.email_client import IMAPEmailClient
    from elder_berry.tools.mail_triage import MailTriageClassifier
    from elder_berry.tools.google_calendar import GoogleCalendarClient
    from elder_berry.tools.gym_data import GymDataClient
    from elder_berry.tools.fact_store import FactStore
    from elder_berry.tools.nextcloud_files import NextcloudFilesClient
    from elder_berry.tools.nextcloud_notes_client import NextcloudNotesClient
    from elder_berry.tools.reminder_store import ReminderStore
    from elder_berry.tools.google_maps_route_planner import (
        GoogleMapsRoutePlanner,
    )
    from elder_berry.tools.nearby_draft_store import NearbyDraftStore
    from elder_berry.tools.nearby_place_search import NearbyPlaceSearch
    from elder_berry.tools.route_place_resolver import RoutePlaceResolver
    from elder_berry.tools.route_planner import RoutePlanner
    from elder_berry.tools.route_session_store import RouteSessionStore
    from elder_berry.tools.stirling_pdf import StirlingPDFClient
    from elder_berry.tools.weather_client import WeatherClient
    from elder_berry.tools.web_fetcher import WebFetcher

logger = logging.getLogger(__name__)

ResultKind = Literal["error", "needs_input", "not_found", "denied"]
"""Art eines Command-Ergebnisses (#1644 R-E1).

Nur fuer ``success=False`` relevant: ``error`` ist ein echter Fehler und
loest wie bisher ein ERROR-Log (und damit den Matrix-Alarm) aus. Die
uebrigen Werte sind erwartbare Nutzerfaelle und werden nur auf INFO
geloggt:

- ``needs_input``: Rueckfrage bzw. fehlender Parameter
- ``not_found``: Suche ohne Treffer
- ``denied``: bewusst abgelehnt (Policy)
"""

#: Fuellwoerter am Satzende, die der Router fuer die Erkennung entfernt
#: ("termine woche bitte" -> "termine woche"). Lesende Handler duerfen sie
#: per :func:`strip_filler_suffix` ebenfalls ignorieren; schreibende
#: Handler (clip:, notiz:, ...) NICHT, sonst wird User-Content verstuemmelt
#: (siehe remote_commands._strip_filler_prefix).
FILLER_SUFFIXES: tuple[str, ...] = (
    "bitte",
    "mal",
    "zeigen",
    "anzeigen",
    "ausgeben",
    "checken",
)

FILLER_SUFFIX_RE = re.compile(
    r"[,\s]*\b(?:" + "|".join(re.escape(s) for s in FILLER_SUFFIXES) + r")$",
    re.IGNORECASE,
)


def strip_filler_suffix(text: str) -> str:
    """Entfernt Satzzeichen und Suffix-Fuellwoerter am Ende (iterativ).

    Nur fuer lesende Commands (z.B. Terminliste), siehe FILLER_SUFFIXES.
    """
    prev = None
    current = text.strip().rstrip("?!.").strip()
    while prev != current:
        prev = current
        current = FILLER_SUFFIX_RE.sub("", current).strip().rstrip("?!.").strip()
    return current or text.strip()


RESULT_KIND_ERROR: ResultKind = "error"
RESULT_KIND_NEEDS_INPUT: ResultKind = "needs_input"
RESULT_KIND_NOT_FOUND: ResultKind = "not_found"
RESULT_KIND_DENIED: ResultKind = "denied"


@dataclass
class CommandResult:
    """Ergebnis eines ausgeführten Remote-Commands."""

    command: str
    """Name des erkannten Commands (z.B. 'status', 'screenshot')."""

    success: bool
    """True wenn der Command erfolgreich ausgeführt wurde."""

    text: str | None = None
    """Text-Antwort für den Nutzer (z.B. Systemstatus)."""

    history_text: str | None = None
    """Alternativer Text für die Chat-History (z.B. Mail-Body für LLM-Kontext).
    Wenn gesetzt, wird dieser statt `text` in der History gespeichert."""

    image_path: Path | None = None
    """Pfad zum generierten Bild (z.B. Screenshot-PNG)."""

    file_path: Path | None = None
    """Pfad zur Datei die gesendet werden soll (z.B. PDF)."""

    file_paths: list[Path] = field(default_factory=list)
    """Mehrere Dateien zum Senden (z.B. Mail-Anhänge)."""

    restart: bool = False
    """True wenn der Bot nach diesem Command neu starten soll."""

    pending_confirmation: bool = False
    """True wenn diese Aktion eine Nutzer-Bestätigung erfordert.
    Die Bridge erstellt dann eine PendingAction aus pending_data."""

    pending_data: dict[str, Any] | None = None
    """Daten für die PendingAction (z.B. Draft-Text, Empfänger).
    Nur relevant wenn pending_confirmation=True."""

    fallthrough: bool = False
    """True wenn der Command nichts gefunden hat und die Bridge
    zum LLM-Fallback weiterleiten soll."""

    list_items: list[dict[str, Any]] | None = None
    """Phase 80: Strukturierte Mehrfachergebnisse, die der Bridge in den
    ConversationListStore registriert (zusammen mit ``list_type``).
    Reihenfolge entspricht der User-sichtbaren Nummerierung in ``text``
    (1-basiert). None wenn der Command keine Liste liefert."""

    list_type: str | None = None
    """Phase 80: Listen-Typ fuer den ConversationListStore-Key
    (z.B. ``"search"``, ``"mail_inbox"``, ``"note_search"``). None wenn
    ``list_items`` ungesetzt ist."""

    proposed_command: str | None = None
    """#1661: Unverbindlicher Folge-Vorschlag als Command-String (z.B.
    ``"mail suche Amazon"``). ``handle_remote_command`` legt ihn nach dem
    Senden von ``text`` als ``PendingInitiative`` ab: eine kurze Bestaetigung
    fuehrt ihn ueber den normalen Command-Pfad aus (nur Commands aus
    ``SAFE_PROPOSABLE_COMMANDS``), jede andere Nachricht verwirft ihn.
    Anders als ``pending_confirmation`` blockiert er nichts."""

    action_deferred: bool = False
    """#1689 E8: Der Command hat NICHTS ausgefuehrt, ``proposed_command`` IST
    die eigentliche Aktion (in einer eindeutigen Form, die nie erneut
    zurueckgestellt wird). Nur eine direkt getippte Nutzernachricht macht
    daraus einen Vorschlag; LLM-, Sequenz- und Ketten-Pfade fuehren die
    Aktion sofort aus (``RemoteCommandHandler.complete_deferred``)."""

    deferred_skip_text: str | None = None
    """#1769 D2 / #1775 (3): Bei einem zurueckgestellten Ergebnis fuehrt
    ``complete_deferred`` die Aktion NICHT aus, sondern liefert diesen Text
    (success=True, nichts geaendert). Beispiel: Termin-Duplikat im LLM-Pfad
    -> "'X' am ... gibt es schon, nicht erneut eingetragen." Fuer direkt
    getippte Nachrichten bleibt es beim Vorschlag."""

    without_confirmation_text: str | None = None
    """F17 N3 (elder-berry#1920): Der Befehl selbst ist gelaufen, die
    Rückfrage betrifft nur einen Folgeschritt (z.B. Sync gelaufen, Entfernen
    fehlender Kontakte offen). Pfade, die keine Rückfrage stellen können
    (Task-Chain, Action-Sequence), melden dann diesen Text als Erfolg statt
    "nicht ausgeführt". Ohne diesen Text gilt jede Rückfrage dort als NICHT
    ausgeführt."""

    kind: ResultKind = RESULT_KIND_ERROR
    """#1644 R-E1: Art des Ergebnisses bei ``success=False``. Default
    ``error`` (wie bisher: ERROR-Log + Matrix-Alarm). Rueckfragen,
    leere Suchen und Policy-Ablehnungen setzen einen der anderen Werte
    und werden dann nur auf INFO geloggt (siehe :data:`ResultKind`)."""


@dataclass
class PatternMatch:
    """Ergebnis eines Pattern-Checks."""

    command: str
    """Normalisierter Command-Name."""

    use_original_text: bool = False
    """True wenn parse_command den Originaltext (case-sensitiv) statt
    normalisierten Text verwenden soll (z.B. bei Pfad-Erkennung)."""


class CommandHandler(ABC):
    """Basisklasse für domänenspezifische Command-Handler.

    Jeder Handler definiert:
    - simple_commands: Set von Commands ohne Parameter (exakter Match)
    - patterns: Liste von (Pattern, command_name, use_original) Tuples
    - keywords: Dict von command_name → Keyword-Liste
    - execute(): Führt einen erkannten Command aus
    """

    @property
    def simple_commands(self) -> set[str]:
        """Commands ohne Parameter (exakter Match auf normalized text)."""
        return set()

    @property
    def patterns(self) -> Sequence[
        tuple[re.Pattern[str], str, bool, bool] | PatternSpec
    ]:
        """Regex-Patterns für parametrierte Commands.

        Returns:
            Liste von (compiled_pattern, command_name, use_original_text, use_search).
            use_original_text=True wenn der Pattern auf den Originaltext
            (nicht normalisierten) geprüft werden soll.
            use_search=True für pattern.search() statt pattern.match().

        Note:
            E6 erlaubt sowohl Legacy-Tupel als auch ``PatternSpec``-Einträge.
            ``iter_pattern_specs()`` bleibt der kanonische Weg, Pattern-
            Einträge zu konsumieren.
        """
        return []

    @property
    def keywords(self) -> dict[str, list[str]]:
        """Keyword-Map für natürliche Sprache.

        Returns:
            Dict von command_name → Liste von Keywords.
        """
        return {}

    @property
    def keyword_yields(self) -> dict[str, str]:
        """Keyword-Kandidaten, die hinter einem anderen Command zurücktreten.

        Returns:
            Dict von command_name → Command desselben Handlers. Liegt dieser
            schon als Kandidat vor, entsteht für ``command_name`` kein
            Keyword-Kandidat.
        """
        return {}

    @property
    def command_descriptions(self) -> list[str]:
        """Kompakte Beschreibungen aller Commands dieses Handlers.

        Wird von RemoteCommandHandler.get_command_summary() genutzt um
        den dynamischen Command-Block im System-Prompt zu generieren.

        Returns:
            Liste von Beschreibungs-Strings, z.B.
            ["mails: Ungelesene E-Mails anzeigen",
             "mail suche <begriff>: E-Mails durchsuchen"]
        """
        return []

    @staticmethod
    def not_configured(
        command: str,
        service: str,
        setup_step: int | None = None,
    ) -> CommandResult:
        """Einheitliche Antwort wenn ein Dienst nicht konfiguriert ist.

        Args:
            command: Command-Name für das CommandResult.
            service: Anzeigename des Dienstes (z.B. "E-Mail", "Nextcloud").
            setup_step: Optionale Schritt-Nummer im Setup-Wizard.
        """
        hint = "Einrichten unter http://localhost:8090/setup"
        if setup_step is not None:
            hint += f" (Schritt {setup_step})"
        return CommandResult(
            command=command,
            success=False,
            text=f"⚠ {service} nicht konfiguriert. {hint}",
        )

    @abstractmethod
    def execute(self, command: str, raw_text: str) -> CommandResult:
        """Führt einen erkannten Command aus.

        Args:
            command: Normalisierter Command-Name.
            raw_text: Originaler Nachrichtentext (für Parameter-Extraktion).

        Returns:
            CommandResult mit Ergebnis.
        """


# ---- Setup-Step-Mapping für not_configured()-Hinweise ----
SETUP_STEPS: dict[str, int] = {
    "llm": 2,
    "anthropic": 2,
    "ollama": 2,
    "matrix": 3,
    "nextcloud": 4,
    "caldav": 4,
    "carddav": 4,
    "cloud": 4,
    "email": 5,
    "imap": 5,
    "smtp": 5,
    "standort": 6,
    "wetter": 6,
    "brave": 7,
    "elevenlabs": 7,
    "groq": 7,
    "google_maps": 7,
    "rpi": 7,
    "gym": 7,
    "harmony": 7,
}


def user_friendly_error(exc: Exception, context: str = "") -> str:
    """Wandelt eine Exception in eine nutzerfreundliche Fehlermeldung um.

    Args:
        exc: Die aufgetretene Exception.
        context: Optionaler Kontext (z.B. "E-Mail-Abfrage", "Kalender").

    Returns:
        Nutzerfreundlicher Fehlertext mit Handlungsempfehlung.
    """
    prefix = f"{context}: " if context else ""
    exc_type = type(exc).__name__
    # #1513: str(httpx.HTTPStatusError) enthaelt die volle URL inkl. API-Key
    # (Google Directions/Geocoding) -- dieser Text geht als Antwort nach Matrix.
    exc_str = LogRedactor.redact(str(exc))

    # --- Netzwerk / Verbindung ---
    if isinstance(exc, ConnectionError) or "ConnectionRefused" in exc_type:
        return (
            f"❌ {prefix}Server nicht erreichbar. "
            "Prüfe ob der Dienst läuft und die Adresse stimmt."
        )

    if isinstance(exc, TimeoutError) or "Timeout" in exc_type:
        return (
            f"❌ {prefix}Zeitüberschreitung. "
            "Der Server antwortet nicht. Versuch es gleich nochmal."
        )

    if "ConnectError" in exc_type or "ConnectionError" in exc_type:
        return (
            f"❌ {prefix}Verbindung fehlgeschlagen. "
            "Prüfe Netzwerk und Server-Erreichbarkeit."
        )

    # --- Auth / API ---
    if "401" in exc_str or "Unauthorized" in exc_str:
        return (
            f"❌ {prefix}Zugangsdaten ungültig oder abgelaufen. "
            "Neu konfigurieren unter http://localhost:8090/setup"
        )

    if "403" in exc_str or "Forbidden" in exc_str:
        return (
            f"❌ {prefix}Zugriff verweigert. Prüfe ob die Berechtigungen korrekt sind."
        )

    if "404" in exc_str or "Not Found" in exc_str:
        return f"❌ {prefix}Nicht gefunden. Prüfe ob die Adresse/Ressource existiert."

    if "429" in exc_str or "RateLimit" in exc_type or "rate" in exc_str.lower():
        return f"❌ {prefix}Zu viele Anfragen. Warte kurz und versuch es dann nochmal."

    if "5" == exc_str[:1] and len(exc_str) >= 3 and exc_str[1:3].isdigit():
        return (
            f"❌ {prefix}Serverfehler ({exc_str[:3]}). "
            "Der Dienst hat ein Problem. Versuch es später nochmal."
        )

    # --- Dateisystem ---
    if isinstance(exc, FileNotFoundError):
        return f"❌ {prefix}Datei nicht gefunden: {exc_str}"

    if isinstance(exc, PermissionError):
        return f"❌ {prefix}Keine Berechtigung für diese Datei/diesen Ordner."

    if isinstance(exc, OSError) and "disk" in exc_str.lower():
        return f"❌ {prefix}Speicherplatz-Problem. Prüfe den verfügbaren Platz."

    # --- Daten / Parsing ---
    if isinstance(exc, (ValueError, KeyError)):
        return f"❌ {prefix}Ungültige Daten: {exc_str}"

    # --- Fallback: kurze Beschreibung ohne Stacktrace ---
    short = exc_str if len(exc_str) <= 120 else exc_str[:117] + "..."
    logger.debug("user_friendly_error fallback für %s: %s", exc_type, exc_str)
    return f"❌ {prefix}Fehler: {short}"


# ---------------------------------------------------------------------------
# Phase 96: RPi5/Robot-spezifische, differenzierte Fehlermeldungen
# ---------------------------------------------------------------------------

ROBOT_NOT_CONFIGURED_TEXT = (
    "⚠ RPi5 nicht konfiguriert (kein robot_host gesetzt). "
    "Einrichten unter http://localhost:8090/setup (Schritt 7)."
)
"""Antwort, wenn gar kein RobotClient existiert (``robot_host`` fehlt).

Bewusst getrennt von den Live-Fehlern in :func:`robot_error_message`: ein
fehlender ``robot_host`` ist ein Konfigurations-, kein Laufzeitproblem. Das
alte pauschale „RPi5 nicht verbunden" wurde beim Incident 2026-06-03 als
irreführend identifiziert (Auth-Fehler sahen wie Nichtverbunden aus)."""


def robot_error_message(exc: Exception) -> str:
    """Übersetzt einen Live-Fehler eines RobotClient-Calls in Nutzertext.

    Trennt Auth (401/403) und Rate-Limit (429) klar von Netz-/Timeout-Fehlern,
    damit ein fehlender/ungültiger Robot-Token nicht mehr als „nicht
    verbunden" fehlinterpretiert wird (Phase 96-C, Incident 2026-06-03).
    Nicht-``httpx``-Fehler (z.B. Programmierfehler) laufen über
    :func:`user_friendly_error`.

    Args:
        exc: Die beim RobotClient-Call aufgetretene Exception.

    Returns:
        Differenzierter, nutzerfreundlicher Fehlertext.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return "❌ RPi-Token ungültig – Konfiguration prüfen."
        if code == 429:
            return "❌ RPi gerade überlastet (Rate-Limit), versuch's gleich nochmal."
        if code >= 500:
            return "❌ RPi gerade nicht erreichbar, versuch's gleich nochmal."
        return user_friendly_error(exc, "RPi5")
    if isinstance(exc, httpx.HTTPError):
        # ConnectError / Timeout / ReadError / ... = Netz/Transport.
        return "❌ RPi gerade nicht erreichbar, versuch's gleich nochmal."
    return user_friendly_error(exc, "RPi5")


def privacy_refusal(command: str, feature: str) -> "CommandResult":
    """Standard-Ablehnung für Cloud-Funktionen im Privacy-Modus (Phase 98).

    Die Anthropic-gestützten Command-Pfade (Bildbeschreibung, Mail-Entwurf,
    Rezept-Generierung, Routen-/Umkreis-Intent-Parsing) würden Daten an die
    Cloud senden. Im Privacy-Modus wird hart abgelehnt statt still zu rufen –
    konsistent zur lokal-only-Semantik von STT/TTS/LLM.
    """
    return CommandResult(
        command=command,
        success=False,
        text=(
            f"🔒 Privacy-Modus aktiv – {feature} nutzt die Cloud (Anthropic) "
            "und ist deaktiviert. Mit „privatmodus aus“ wieder freigeben."
        ),
    )


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Registry
# ---------------------------------------------------------------------------


@dataclass
class HandlerContext:
    """Service-Container für Plugin-Factories (Phase 77).

    Ersetzt die alte Kwargs-Liste in ``RemoteCommandHandler.__init__``.
    Jede Factory liest, was sie braucht; optionale Felder sind ``None``,
    wenn der Service nicht konfiguriert ist. Field-Namen und -Typen
    spiegeln die bisherigen Konstruktor-Parameter 1:1, damit Migration
    in Etappe 2 mechanisch bleibt.
    """

    # --- Pflicht-/Quasi-Pflicht-Felder (in der Praxis fast immer gesetzt) ---
    project_root: Path | None = None
    secret_store: SecretStore | None = None
    default_user_id: str = ""

    # --- Aktionen / System ---
    system_monitor: SystemMonitor | None = None
    controller: ActionController | None = None
    download_dir: Path | None = None
    avatar_renderer: AvatarRenderer | None = None
    send_file_allowed_roots: tuple[Path, ...] | None = None
    audio_router: AudioRouter | None = None
    computer_use: ComputerUseController | None = None
    robot_client: RobotClient | None = None
    tower_agent: TowerAgent | None = None
    anthropic_client: AnthropicClient | None = None
    # Phase 98: geräteweiter Privacy-Schalter (lokaler Modus).
    privacy_state: PrivacyState | None = None
    local_llm_probe: Callable[[], bool] | None = None
    """STOPP-5 (#1837 S5-3b): Ist das lokale Sprachmodell erreichbar? Wird vor
    jedem Einschalten des Privatmodus gefragt. STOPP-5b (#1859 B1): prüft das
    konfigurierte Chat-Modell (LLMRouter.fallback_model_available). Fehlt die
    Probe, wird NICHT eingeschaltet (B2, fail-closed)."""
    local_llm_name: str | None = None
    """Name des lokalen Chat-Modells für die Absage (LLMRouter.fallback_name)."""

    # --- Tools ---
    weather: WeatherClient | None = None
    reminder_store: ReminderStore | None = None
    briefing_scheduler: BriefingScheduler | None = None
    email_client: IMAPEmailClient | None = None
    # Phase 101-T: LLM-Mail-Triage (in start_saleria aus dem LLMRouter gebaut).
    mail_triage_classifier: MailTriageClassifier | None = None
    calendar: GoogleCalendarClient | None = None
    fact_store: FactStore | None = None
    contact_store: ContactStore | None = None
    task_client: CalDAVTaskClient | None = None
    pending_store: PendingConfirmationStore | None = None
    nextcloud_files: NextcloudFilesClient | None = None
    nextcloud_notes: NextcloudNotesClient | None = None
    document_classifier: DocumentClassifier | None = None
    stirling_pdf: StirlingPDFClient | None = None
    route_planner: RoutePlanner | None = None
    multi_stop_route_planner: GoogleMapsRoutePlanner | None = None
    route_session_store: RouteSessionStore | None = None
    # #1556 E1: Ortsaufloesung freier Routenziele (Places searchText mit
    # Bias um den Start). In start_saleria mit dem geteilten Geocoder gebaut.
    route_place_resolver: RoutePlaceResolver | None = None
    # Phase 97 (Umkreissuche). Beide werden in start_saleria bei vorhandenem
    # google_maps_api_key gebaut; der NearbyIntentParser entsteht in der
    # Handler-Factory aus anthropic_client (wie RouteIntentParser).
    nearby_place_search: NearbyPlaceSearch | None = None
    nearby_draft_store: NearbyDraftStore | None = None
    web_fetcher: WebFetcher | None = None
    search_client: BraveSearchClient | None = None
    document_reader: DocumentReader | None = None
    gym_client: GymDataClient | None = None
    carddav_sync: CardDAVSyncClient | None = None


@dataclass(frozen=True)
class CommandPlugin:
    """Selbstbeschreibung eines Command-Handlers (Phase 77).

    Jedes Plugin-Modul exportiert genau ein PLUGIN-Objekt auf Modul-Ebene.
    Die Registry erkennt das automatisch (siehe registry.py).
    """

    name: str
    """Eindeutiger, snake_case Name. Wird als Key für Lookup, Help-Sektion
    und Logging genutzt."""

    priority: int
    """Niedrigere Zahl = früher geprüft. Empfohlene Werte:
    0–9     – kritische Pre-Filter (selten)
    10–49   – domänenspezifische Commands mit Pattern-Konflikten
    50–89   – normale Commands
    90–99   – Catch-All (z.B. AdvancedCommands für LLM-Fallback)"""

    category: str
    """Hilfe-Kategorie (siehe help_sections.CATEGORY_LABELS).
    Neue Kategorien müssen dort registriert werden."""

    help_section: str
    """Help-Text dieser Domäne. Wird in build_full_help() aggregiert
    (Etappe 2: aktuell parallel zur statischen HELP_SECTIONS-Map)."""

    factory: Callable[[HandlerContext], "CommandHandler | None"]
    """Konstruktor-Funktion. Liest aus HandlerContext, was sie braucht.
    Darf None zurückgeben, wenn benötigte Services fehlen
    (z.B. FactStore=None → kein NoteHandler)."""

    requires: tuple[str, ...] = field(default_factory=tuple)
    """Plugin-Namen, deren Handler vor diesem laufen müssen.
    Liefert Konflikt-Constraint für die Sortierung (Etappe 3)."""

    conflicts: tuple[str, ...] = field(default_factory=tuple)
    """Plugin-Namen, mit denen Patterns kollidieren könnten.
    Triggert Pattern-Konflikt-Test in CI (Etappe 3)."""

    version: str = "1.0.0"
    """Plugin-Version. Macht später Migrations möglich."""


# ---------------------------------------------------------------------------
# Phase 95 – Kandidaten-Router-Datenstrukturen (E1)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PatternSpec:
    """Normalisiertes Pattern-Tupel für den Kandidaten-Collector.

    Kann direkt als Eintrag in ``handler.patterns`` stehen (Forward-Compat)
    oder via ``iter_pattern_specs()`` aus Legacy-4-Tupeln erzeugt werden.
    """

    pattern: re.Pattern[str]
    command: str
    use_original_text: bool = False
    use_search: bool = False
    name: str | None = None
    confidence: int = 70
    conflict_group: str | None = None
    broad: bool = False


def iter_pattern_specs(handler: "CommandHandler") -> Iterator["PatternSpec"]:
    """Normalisiert Legacy-4-Tupel aus handler.patterns zu PatternSpec-Objekten.

    Gibt für jeden Eintrag in ``handler.patterns`` einen ``PatternSpec``
    zurück. Unterstützt sowohl Legacy-4-Tupel als auch direkte
    ``PatternSpec``-Einträge.
    """
    for entry in handler.patterns:
        if isinstance(entry, PatternSpec):
            yield entry
            continue
        pattern, command, use_original, *rest = entry
        use_search = rest[0] if rest else False
        yield PatternSpec(
            pattern=pattern,
            command=command,
            use_original_text=use_original,
            use_search=use_search,
        )


@dataclass(frozen=True)
class CommandMatchCandidate:
    """Einzelner Routing-Kandidat mit Herkunft und Konfidenz."""

    command: str
    plugin_name: str
    handler_name: str
    source: Literal["simple", "pattern_match", "pattern_search", "keyword"]
    priority: int
    confidence: int
    matched_text: str
    pattern_name: str | None = None
    keyword: str | None = None
    use_original_text: bool = False


@dataclass(frozen=True)
class RoutedCommand:
    """Ergebnis des Candidate-Routers: finaler Command + Herkunft."""

    command: str
    plugin_name: str
    handler: "CommandHandler"
    candidate: CommandMatchCandidate
