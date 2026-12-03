"""AdvancedCommandHandler -- Computer Use, Web Search, Document Summary, Audio.

Extrahiert aus remote_commands.py (Refactoring).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from elder_berry.comms.commands.base import (
    CommandHandler,
    PatternSpec,
    CommandPlugin,
    CommandResult,
    HandlerContext,
    user_friendly_error,
)
from elder_berry.core.path_guard import PathGuard

if TYPE_CHECKING:
    from elder_berry.actions.computer_use import ComputerUseController
    from elder_berry.core.audio_router import AudioRouter
    from elder_berry.tools.brave_search_client import BraveSearchClient
    from elder_berry.tools.document_reader import DocumentReader
    from elder_berry.tools.nextcloud_files import NextcloudFilesClient
    from elder_berry.tools.web_fetcher import WebFetcher

logger = logging.getLogger(__name__)

# Regex fuer Web-Zusammenfassung: "fasse https://... zusammen",
# "zusammenfassung von https://...", "fasse die seite https://... zusammen"
WEB_SUMMARY_PATTERN = re.compile(
    r"^(?:fasse(?:\s+mal)?\s+)?(https?://\S+)(?:\s+zusammen)?$"
    r"|^zusammenfassung\s+von\s+(https?://\S+)$"
    r"|^(?:fasse(?:\s+mal)?\s+)?(?:die\s+)?seite\s+(https?://\S+)(?:\s+zusammen)?$",
    re.IGNORECASE,
)

# Regex fuer Audio-Modus: "audio lokal an", "audio lokal aus"
AUDIO_LOCAL_PATTERN = re.compile(
    r"^audio\s+lokal\s+(an|aus|ein|off|on)$",
    re.IGNORECASE,
)

# Regex: "zusammenfassung C:\...\datei.pdf", "fasse zusammen /path/to/file.txt"
# Auch: "fasse C:\...\datei.pdf zusammen"
DOCUMENT_SUMMARY_PATTERN = re.compile(
    r"(?:zusammenfassung|fasse\s+zusammen)\s+"
    r"([a-zA-Z]:\\[^\s]+|/[^\s]+)"
    r"|fasse\s+([a-zA-Z]:\\[^\s]+|/[^\s]+)\s+zusammen",
    re.IGNORECASE,
)

# Regex fuer Computer Use: "klick auf den OK-Button", "tippe Hello World",
# "scroll runter", "drueck Strg+S"
# Toleriert natuerliche Sprache: "klick mal auf", "bitte klick auf", "auf X klicken"
COMPUTER_USE_PATTERN = re.compile(
    r"^(?:klick(?:e)?\s+(?:mal\s+)?auf\s+(.+)"  # klick [mal] auf <Element>
    r"|(?:auf\s+(.+?)\s+klicken)"  # auf <Element> klicken
    r"|tippe\s+(.+)"  # tippe <Text>
    r"|scroll(?:e?)\s+(runter|hoch|nach\s+\w+)"  # scroll runter/hoch/nach unten
    r"|dr\u00fcck(?:e)?\s+(.+))$",  # drueck <Taste>
    re.IGNORECASE,
)

# Regex fuer Web-Suche: "suche Dachdecker", "such mal Python Tutorial",
# "google Rezept Lasagne", "google mal was", "finde Dachdecker in der Naehe"
WEB_SEARCH_PATTERN = re.compile(
    r"^(?:"
    r"(?:google\s+mal|google\s+mir|google|recherchiere)\s+"
    r"(?!in\s+(?:mails?|emails?)\b)"
    r"(?!(?:in\s+)?meinen?\s+(?:mails?|emails?)\b)"
    r"(?!(?:meine?\s+(?:mails?|emails?)\s+(?:nach|von)\b))"
    r"(?!(?:(?:die\s+)?(?:mail|email)\s+von\b))"
    r"|(?:such\s+mal|suche?|finde)\s+"
    r"(?!in\s+(?:mails?|emails?)\b)"
    r"(?!(?:in\s+)?meinen?\s+(?:mails?|emails?)\b)"
    r"(?!(?:meine?\s+(?:mails?|emails?)\s+(?:nach|von)\b))"
    r"(?!(?:(?:die\s+)?(?:mail|email)\s+von\b))"
    r"(?!(?:kontakte?\s+(?!(?:app|android|outlook|importieren|client|server|vergleich|windows|amazon)\b)\S+(?:\s+\S+){0,2}\s*$))"
    r")(.+)$",
    re.IGNORECASE,
)


class AdvancedCommandHandler(CommandHandler):
    """Handler fuer Computer Use, Web Search, Document Summary, Audio."""

    def __init__(
        self,
        computer_use: ComputerUseController | None = None,
        search_client: BraveSearchClient | None = None,
        document_reader: DocumentReader | None = None,
        audio_router: AudioRouter | None = None,
        web_fetcher: WebFetcher | None = None,
        nextcloud_files: NextcloudFilesClient | None = None,
        path_guard: PathGuard | None = None,
    ) -> None:
        self._computer_use = computer_use
        self._search_client = search_client
        self._document_reader = document_reader
        self._audio_router = audio_router
        self._web_fetcher = web_fetcher
        self._nc_files = nextcloud_files
        self._path_guard = path_guard or PathGuard.default()

    @property
    def simple_commands(self) -> set[str]:
        return {"audio"}

    @property
    def patterns(self) -> list[PatternSpec]:
        return [
            PatternSpec(
                pattern=AUDIO_LOCAL_PATTERN,
                command="audio_toggle",
                use_original_text=False,
                use_search=False,
                name="advanced_audio_local",
            ),
            PatternSpec(
                pattern=WEB_SUMMARY_PATTERN,
                command="web_summary",
                use_original_text=True,
                use_search=True,
                name="advanced_web_summary",
            ),
            PatternSpec(
                pattern=DOCUMENT_SUMMARY_PATTERN,
                command="document_summary",
                use_original_text=True,
                use_search=True,
                name="advanced_document_summary",
            ),
            PatternSpec(
                pattern=COMPUTER_USE_PATTERN,
                command="computer_use",
                use_original_text=False,
                use_search=False,
                name="advanced_computer_use",
            ),
            PatternSpec(
                pattern=WEB_SEARCH_PATTERN,
                command="web_search",
                use_original_text=False,
                use_search=False,
                name="advanced_web_search",
            ),
        ]

    @property
    def command_descriptions(self) -> list[str]:
        return [
            "zusammenfassung <pfad>: PDF/TXT zusammenfassen",
            "fasse <url> zusammen: Webseite zusammenfassen",
            "suche <begriff>: Im Internet suchen (Brave Search). Ausdrücklich per "
            "'google <begriff>' oder 'suche im internet nach <begriff>'; "
            "'suche mail/rezept/termin/notiz ...' geht an den jeweiligen Fachbereich",
            "klick auf <element> / tippe <text> / scroll runter|hoch / drück <taste>: PC-Steuerung per Vision",
            "audio / audio lokal an / audio lokal aus: Audio-Modus steuern",
        ]

    @property
    def keywords(self) -> dict[str, list[str]]:
        return {
            "web_summary": [
                "fasse die seite zusammen",
                "webseite zusammenfassen",
                "url zusammenfassen",
                "fasse den artikel zusammen",
                "artikel zusammenfassen",
                "link zusammenfassen",
            ],
            "document_summary": [
                "fasse die pdf zusammen",
                "pdf zusammenfassen",
                "dokument zusammenfassen",
                "zusammenfassung der datei",
                "datei zusammenfassen",
                "fass das zusammen",
            ],
            "audio_toggle": [
                "audio lokal",
                "lokale wiedergabe",
                "ton am pc",
                "sound am pc",
                "lautsprecher am pc",
            ],
            "computer_use": [
                "klick auf",
                "klicke auf",
                "klick mal auf",
                "dr\u00fcck auf",
                "tippe in",
                "scroll runter",
                "scroll hoch",
                "scroll nach",
                "auf accept klicken",
                "auf ok klicken",
                "auf den button klicken",
                "kannst du das anklicken",
            ],
            "web_search": [
                "such mir",
                "suche mir",
                "suche mal",
                "such mal",
                "google mal",
                "google mir",
                "recherchiere",
                "finde heraus",
                "im internet suchen",
                "nachschauen im internet",
                "schau mal im netz",
                "im netz suchen",
                "kannst du nachschauen",
            ],
        }

    def execute(self, command: str, raw_text: str) -> CommandResult:
        if command == "web_summary":
            return self._cmd_web_summary(raw_text)

        if command == "document_summary":
            return self._cmd_document_summary(raw_text)

        if command in ("audio", "audio_toggle"):
            return self._cmd_audio(raw_text)

        if command == "computer_use":
            return self._cmd_computer_use(raw_text)

        if command == "web_search":
            return self._cmd_search(raw_text)

        return CommandResult(
            command=command,
            success=False,
            text=f"Unbekannter Command: {command}",
        )

    # ------------------------------------------------------------------
    # Dokument-Zusammenfassung
    # ------------------------------------------------------------------

    def _cmd_document_summary(self, raw_text: str) -> CommandResult:
        """Liest ein PDF/TXT-Dokument und liefert den extrahierten Text."""
        if not self._document_reader:
            return CommandResult(
                command="document_summary",
                success=False,
                text="DocumentReader nicht verf\u00fcgbar.",
            )

        # Pfad aus dem Regex extrahieren
        match = DOCUMENT_SUMMARY_PATTERN.search(raw_text.strip())
        if not match:
            return CommandResult(
                command="document_summary",
                success=False,
                text="Pfad nicht erkannt. Beispiel: zusammenfassung C:\\Docs\\report.pdf",
            )

        file_path_str = match.group(1) or match.group(2)
        file_path = Path(file_path_str)

        # Pfad-Validierung (Path-Traversal-Schutz, Phase 69).
        # PermissionError -> Abbruch ohne Pfad-Echo.
        # FileNotFoundError -> Datei lokal nicht vorhanden, NC-Fallback OK.
        path_validated = False
        try:
            file_path = self._path_guard.validate(file_path_str)
            path_validated = True
        except PermissionError:
            return CommandResult(
                command="document_summary",
                success=False,
                text="Zugriff verweigert. Datei liegt ausserhalb erlaubter "
                "Verzeichnisse (z.B. Documents, Downloads).",
            )
        except FileNotFoundError:
            # Datei lokal nicht vorhanden -- NC-Fallback weiter unten.
            pass

        # Pr\u00fcfe ob Datei unterst\u00fctzt wird (Suffix-Check
        # nach Pfad-Validierung)
        if not self._document_reader.is_supported(file_path):
            return CommandResult(
                command="document_summary",
                success=False,
                text=f"Dateiformat '{file_path.suffix}' nicht unterst\u00fctzt. "
                f"Erlaubt: PDF, TXT.",
            )

        # Datei nicht lokal lesbar -> Nextcloud-Download versuchen.
        # NC-Cache lebt in tempfile.gettempdir() -- bereits in PathGuard-Bases.
        nc_temp_path: Path | None = None
        if self._nc_files and not path_validated:
            nc_temp_path = self._download_from_nc(file_path_str)
            if nc_temp_path:
                file_path = nc_temp_path

        try:
            result = self._document_reader.read_file(file_path)

            # Header f\u00fcr User-Antwort (Bridge schickt das ans LLM)
            header = f"\U0001f4c4 {result.source} ({result.pages} Seite(n))"
            if result.truncated:
                header += " [gek\u00fcrzt]"

            # text: kurzer Header (Bridge ersetzt das durch LLM-Zusammenfassung)
            # history_text: Rohtext f\u00fcr LLM-Kontext (R\u00fcckfragen m\u00f6glich)
            return CommandResult(
                command="document_summary",
                success=True,
                text=header,
                history_text=f"Dokument '{result.source}' ({result.pages} Seiten):\n\n{result.text}",
            )

        except FileNotFoundError:
            return CommandResult(
                command="document_summary",
                success=False,
                text=f"Datei nicht gefunden: {file_path}",
            )
        except Exception as e:
            logger.error("Dokument-Zusammenfassung fehlgeschlagen: %s", e)
            return CommandResult(
                command="document_summary",
                success=False,
                text=user_friendly_error(e, "Dokument"),
            )
        finally:
            if nc_temp_path:
                nc_temp_path.unlink(missing_ok=True)
                # Auch das übergeordnete Temp-Verzeichnis aufräumen
                try:
                    nc_temp_path.parent.rmdir()
                except OSError as e:
                    logger.debug("Temp-Dir konnte nicht entfernt werden: %s", e)

    def _download_from_nc(self, path_str: str) -> Path | None:
        """Versucht eine Datei von Nextcloud herunterzuladen.

        Strategie:
        1. Exakter NC-Pfad versuchen (z.B. Dokumente/Haus/datei.pdf)
        2. Bei Fehler: Dateiname extrahieren und per NC-Suche finden

        Returns:
            Lokaler Pfad zur heruntergeladenen Datei oder None bei Fehler.
        """
        import shutil
        import tempfile

        # Caller filtert "if self._nc_files and not path_validated:".
        assert self._nc_files is not None
        nc_path = path_str.lstrip("/")
        if not nc_path:
            return None

        # Dateinamen-Check vor mkdtemp(): verhindert Temp-Dir-Leak wenn
        # der Pfad mit "/" endet (leerer Dateiname).
        filename = nc_path.rsplit("/", 1)[-1]
        if not filename:
            return None

        tmp_dir = Path(tempfile.mkdtemp(prefix="nc_summary_"))

        # 1. Exakter Pfad
        try:
            local_path = self._nc_files.download(nc_path, tmp_dir)
            logger.info("NC-Download (exakt): %s → %s", nc_path, local_path)
            return local_path
        except Exception as exc:
            logger.debug("NC exakter Pfad fehlgeschlagen '%s': %s", nc_path, exc)

        # 2. Fallback: Dateiname suchen
        try:
            results = self._nc_files.search(filename)
            # Exakten Treffer bevorzugen
            match = next(
                (f for f in results if f.name == filename),
                results[0] if results else None,
            )
            if match:
                local_path = self._nc_files.download(match.path, tmp_dir)
                logger.info(
                    "NC-Download (Suche): '%s' → %s → %s",
                    filename,
                    match.path,
                    local_path,
                )
                return local_path
        except Exception as exc:
            logger.debug("NC-Suche fehlgeschlagen für '%s': %s", filename, exc)

        # Beide Strategien fehlgeschlagen – Temp-Dir aufräumen
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return None

    # ------------------------------------------------------------------
    # Audio
    # ------------------------------------------------------------------

    def _cmd_audio(self, raw_text: str) -> CommandResult:
        """Audio-Modus anzeigen oder umschalten."""
        if not self._audio_router:
            return CommandResult(
                command="audio",
                success=False,
                text="AudioRouter nicht verf\u00fcgbar.",
            )

        from elder_berry.core.audio_router import AudioOutputMode

        normalized = raw_text.strip().lower()
        match = AUDIO_LOCAL_PATTERN.match(normalized)

        if match:
            flag = match.group(1)
            if flag in ("an", "ein", "on"):
                new_mode = self._audio_router.set_mode(AudioOutputMode.MATRIX_AND_LOCAL)
            else:
                new_mode = self._audio_router.set_mode(AudioOutputMode.MATRIX_ONLY)
        else:
            # Nur Status anzeigen (bei "audio" ohne Parameter)
            mode = self._audio_router.mode
            local = (
                "verf\u00fcgbar"
                if self._audio_router.local_available
                else "nicht verf\u00fcgbar"
            )
            return CommandResult(
                command="audio",
                success=True,
                text=f"Audio-Modus: {mode.value}\nLokale Wiedergabe: {local}",
            )

        mode_text = {
            AudioOutputMode.MATRIX_ONLY: "Nur Matrix",
            AudioOutputMode.MATRIX_AND_LOCAL: "Matrix + Lokal",
        }
        return CommandResult(
            command="audio",
            success=True,
            text=f"Audio-Modus: {mode_text.get(new_mode, new_mode.value)}",
        )

    # ------------------------------------------------------------------
    # Computer Use (Vision-gesteuerte PC-Bedienung)
    # ------------------------------------------------------------------

    def _cmd_computer_use(self, raw_text: str) -> CommandResult:
        """F\u00fchrt eine Computer-Use-Aktion aus (Vision + PC-Steuerung).

        Erkennt nat\u00fcrliche Anweisungen wie:
        - "klick auf den OK-Button"
        - "tippe Hello World"
        - "scroll runter"
        - "dr\u00fcck Strg+S"
        """
        if not self._computer_use:
            return CommandResult(
                command="computer_use",
                success=False,
                text="Computer Use nicht verf\u00fcgbar (AnthropicClient oder ActionController fehlt).",
            )

        # Originaltext als Anweisung an den Controller weiterleiten
        instruction = raw_text.strip()

        try:
            result = self._computer_use.execute_instruction(instruction)
        except Exception as e:
            logger.error("Computer Use fehlgeschlagen: %s", e)
            return CommandResult(
                command="computer_use",
                success=False,
                text=user_friendly_error(e, "Computer Use"),
            )

        return CommandResult(
            command="computer_use",
            success=result.success,
            text=result.message,
            image_path=result.verification_image_path,
        )

    # ------------------------------------------------------------------
    # Web-Zusammenfassung
    # ------------------------------------------------------------------

    def _cmd_web_summary(self, raw_text: str) -> CommandResult:
        """Webseite abrufen und Klartext fuer LLM-Zusammenfassung liefern."""
        if not self._web_fetcher:
            return CommandResult(
                command="web_summary",
                success=False,
                text="WebFetcher nicht verfuegbar.",
            )

        # URL aus dem Regex extrahieren (3 Gruppen moeglich)
        match = WEB_SUMMARY_PATTERN.search(raw_text.strip())
        if not match:
            return CommandResult(
                command="web_summary",
                success=False,
                text="URL nicht erkannt. Beispiel: fasse https://example.com zusammen",
            )

        url = match.group(1) or match.group(2) or match.group(3)

        try:
            content = self._web_fetcher.fetch(url)
        except ValueError as exc:
            return CommandResult(
                command="web_summary",
                success=False,
                text=f"Ungueltige URL: {exc}",
            )
        except Exception as exc:
            logger.error("Web-Zusammenfassung fehlgeschlagen fuer %s: %s", url, exc)

            # Fallback: Brave Search Snippet
            if self._search_client:
                try:
                    results = self._search_client.search(url)
                    snippet = self._search_client.format_results(results)
                    if snippet:
                        return CommandResult(
                            command="web_summary",
                            success=True,
                            text=f"\U0001f310 {url} [Volltext nicht verfuegbar, Snippet:]",
                            history_text=f"Webseite '{url}' (Snippet via Suche):\n\n{snippet}",
                        )
                except Exception as search_exc:
                    logger.warning(
                        "Brave-Search-Fallback fehlgeschlagen: %s", search_exc
                    )

            return CommandResult(
                command="web_summary",
                success=False,
                text=f"Seite konnte nicht gelesen werden: {exc}",
            )

        header = f"\U0001f310 {content.title} ({content.url})"
        if content.truncated:
            header += " [gekuerzt]"

        return CommandResult(
            command="web_summary",
            success=True,
            text=header,
            history_text=f"Webseite '{content.title}' ({content.url}):\n\n{content.text}",
        )

    # ------------------------------------------------------------------
    # Web-Suche
    # ------------------------------------------------------------------

    def _cmd_search(self, raw_text: str) -> CommandResult:
        """Web-Suche via Brave Search API.

        Extrahiert den Suchbegriff aus dem Text und gibt formatierte
        Ergebnisse zur\u00fcck. Rohe Ergebnisse werden in history_text
        gespeichert, damit das LLM bei R\u00fcckfragen darauf zugreifen kann.
        """
        if not self._search_client:
            return CommandResult(
                command="web_search",
                success=False,
                text="Web-Suche nicht verf\u00fcgbar (Brave API-Key fehlt).",
            )

        # Suchbegriff extrahieren
        match = WEB_SEARCH_PATTERN.match(raw_text.strip())
        if match:
            query = match.group(1).strip()
        else:
            # Keyword-Match: versuche "suche" / "google" etc. zu entfernen
            query = raw_text.strip()
            for prefix in (
                "such mir",
                "suche mir",
                "suche mal",
                "such mal",
                "google mal",
                "google mir",
                "recherchiere",
                "finde heraus",
                "im internet suchen",
            ):
                lower = query.lower()
                if lower.startswith(prefix):
                    query = query[len(prefix) :].strip()
                    break

        if not query:
            return CommandResult(
                command="web_search",
                success=False,
                text="Bitte gib einen Suchbegriff an (z.B. 'suche Dachdecker Plattenburg').",
            )

        try:
            results = self._search_client.search(query)
        except Exception as e:
            logger.error("Web-Suche fehlgeschlagen: %s", e)
            return CommandResult(
                command="web_search",
                success=False,
                text=user_friendly_error(e, "Web-Suche"),
            )

        text = self._search_client.format_results(results)
        history = self._search_client.format_results_detailed(results)

        # Phase 80: Strukturierte Items fuer den ConversationListStore.
        # Bridge registriert sie mit msg.sender als user_id (siehe
        # message_handlers._maybe_register_command_list). Reihenfolge
        # entspricht 1:1 der User-sichtbaren Nummerierung in `text`,
        # damit "Treffer 2" eindeutig auf items[1] zeigt.
        list_items: list[dict[str, Any]] = [
            {"title": r.title, "url": r.url, "snippet": r.description} for r in results
        ]

        return CommandResult(
            command="web_search",
            success=True,
            text=text,
            history_text=history,
            list_items=list_items if list_items else None,
            list_type="search" if list_items else None,
        )


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Manifest
# ---------------------------------------------------------------------------

HELP_SECTION_ADVANCED = """Web-Suche & Computer Use:
  suche <Begriff> / google <Begriff>
  suche im internet nach <Begriff> -- ausdruecklich Websuche
  (suche mail/rezept/termin/notiz ... landet im jeweiligen Fachbereich)
  fasse <URL> zusammen / zusammenfassung von <URL>
  zusammenfassung <Pfad> -- PDF/TXT zusammenfassen
  klick auf <Element> / tippe <Text> / scroll runter|hoch
  drueck <Taste> -- Tastenkombination

Audio:
  audio / audio lokal an / audio lokal aus

Claude-Agent:
  claude "<Auftrag>" -- Komplexe Anfrage an Claude API"""


def _factory(ctx: HandlerContext) -> CommandHandler | None:
    return AdvancedCommandHandler(
        computer_use=ctx.computer_use,
        search_client=ctx.search_client,
        document_reader=ctx.document_reader,
        audio_router=ctx.audio_router,
        web_fetcher=ctx.web_fetcher,
        nextcloud_files=ctx.nextcloud_files,
    )


PLUGIN = CommandPlugin(
    name="advanced",
    priority=99,
    category="web",
    help_section=HELP_SECTION_ADVANCED,
    factory=_factory,
)
