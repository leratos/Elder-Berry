"""SelfcheckCommandHandler – Systemgesundheitsprüfung via Matrix.

Verwaltet:
- selfcheck / systemcheck / prüf dich / alles ok? → Infra + Fähigkeiten-Check
"""

from __future__ import annotations

import json
import os
import logging
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx

from elder_berry.comms.commands.base import (
    CommandHandler,
    CommandPlugin,
    CommandResult,
    HandlerContext,
)
from elder_berry.comms.commands.cmd_utils import run_cmd
from elder_berry.comms.commands.update_commands import (
    BACKUP_FILENAME,
    DEFAULT_BACKUP_DIR,
)

if TYPE_CHECKING:
    from elder_berry.core.secret_store import SecretStore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pattern
# ---------------------------------------------------------------------------

SELFCHECK_PATTERN = re.compile(
    r"^(?:self\s*check|system\s*check|prüf\s*dich|alles\s*ok\??|gesundheitscheck)$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Service-Beschreibungen für die Ausgabe
# ---------------------------------------------------------------------------

_SERVICE_LABELS: dict[str, str] = {
    "anthropic_client": "Anthropic API",
    "calendar": "Kalender",
    "email_client": "IMAP (E-Mail Empfang)",
    "email_sender": "SMTP (E-Mail Versand)",
    "weather": "Wetter (Open-Meteo)",
    "search_client": "Web-Suche (Brave)",
    "nextcloud_files": "Nextcloud Files",
    "nextcloud_notes": "Nextcloud Notes",
    "stirling_pdf": "Stirling-PDF",
    "carddav_sync": "CardDAV Sync",
    "robot_client": "RPi5 Robot",
    "gym_client": "Berry-Gym",
    "fact_store": "Fakten-DB",
    "contact_store": "Kontakte-DB",
    "task_client": "Aufgaben (Nextcloud Tasks)",
    "reminder_store": "Erinnerungen-DB",
    "tts": "Sprachausgabe (TTS)",
    "stt": "Spracherkennung (STT)",
    "memory": "Gedächtnis (ChromaDB)",
    "avatar": "Avatar-Renderer",
    "document_reader": "Dokument-Reader",
    "computer_use": "Computer Use (Vision)",
    "web_fetcher": "Web-Fetcher",
    "audio_router": "Audio-Router",
    "tower_agent": "Tower-Agent",
}


class SelfcheckCommandHandler(CommandHandler):
    """Handler für Systemgesundheitsprüfung."""

    def __init__(
        self,
        project_root: Path | None = None,
        secret_store: SecretStore | None = None,
        services: dict[str, Any] | None = None,
    ) -> None:
        self._project_root = project_root
        self._secret_store = secret_store
        self._services = services or {}

    def register_service(self, key: str, service: Any) -> None:
        """Registriert einen Service nachträglich für den Healthcheck.

        Nützlich für Services die nicht im RemoteCommandHandler leben
        (z.B. TTS, STT, Memory, Avatar).
        """
        if service is not None:
            self._services[key] = service

    @property
    def simple_commands(self) -> set[str]:
        return {"selfcheck"}

    @property
    def patterns(self) -> list[tuple[re.Pattern[str], str, bool, bool]]:
        return [
            (SELFCHECK_PATTERN, "selfcheck", False, False),
        ]

    @property
    def command_descriptions(self) -> list[str]:
        return [
            "selfcheck: Gesundheitsprüfung aller Komponenten + Fähigkeiten",
        ]

    @property
    def keywords(self) -> dict[str, list[str]]:
        return {
            "selfcheck": [
                "systemcheck",
                "prüf dich",
                "alles ok",
                "gesundheitscheck",
                "funktionierst du",
                "bist du ok",
                "status check",
                "läuft alles",
                "geht alles",
                "healthcheck",
                "fähigkeiten prüfen",
                "was funktioniert",
            ],
        }

    def execute(self, command: str, raw_text: str) -> CommandResult:
        if command == "selfcheck":
            return self._cmd_selfcheck()
        return CommandResult(
            command=command,
            success=False,
            text=f"Unbekannter SelfCheck-Command: {command}",
        )

    def _cmd_selfcheck(self) -> CommandResult:
        """Systemgesundheitsprüfung – Infrastruktur + Fähigkeiten."""
        checks: list[str] = []
        warnings = 0
        errors = 0

        # ================================================================
        # TEIL 1: Infrastruktur (bestehende Checks)
        # ================================================================
        checks.append("── Infrastruktur ──")

        w, e = self._check_git(checks)
        warnings += w
        errors += e

        # Python
        py_version = (
            f"{sys.version_info.major}.{sys.version_info.minor}"
            f".{sys.version_info.micro}"
        )
        checks.append(f"✅ Python: {py_version}")

        w, e = self._check_disk(checks)
        warnings += w
        errors += e

        w, e = self._check_ram(checks)
        warnings += w
        errors += e

        w, e = self._check_llm_backends(checks)
        warnings += w
        errors += e

        w, e = self._check_secret_store(checks)
        warnings += w
        errors += e

        w, e = self._check_imports(checks)
        warnings += w
        errors += e

        w, e = self._check_pip(checks)
        warnings += w
        errors += e

        self._check_backup(checks)

        # ================================================================
        # TEIL 2: Fähigkeiten (Service-Connectivity)
        # ================================================================
        if self._services:
            checks.append("")
            checks.append("── Fähigkeiten ──")
            w, e = self._check_services(checks)
            warnings += w
            errors += e

        # ================================================================
        # Zusammenfassung
        # ================================================================
        header = "Systemcheck Saleria"
        if errors == 0 and warnings == 0:
            header += " – Alles in Ordnung! ✅"
        elif errors > 0:
            header += f" – {errors} Fehler, {warnings} Warnungen"
        else:
            header += f" – {warnings} Warnung{'en' if warnings != 1 else ''}"

        result_text = f"{header}\n\n" + "\n".join(checks)

        return CommandResult(
            command="selfcheck",
            success=errors == 0,
            text=result_text,
        )

    # ------------------------------------------------------------------
    # Infrastruktur-Checks
    # ------------------------------------------------------------------

    def _check_git(self, checks: list[str]) -> tuple[int, int]:
        """Git-Status prüfen. Returns (warnings, errors)."""
        warnings = 0
        errors = 0

        if not self._project_root:
            checks.append("⚠️ Git: Projekt-Root nicht konfiguriert")
            return 1, 0

        cwd = str(self._project_root)
        branch = run_cmd(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            timeout=5,
        )
        status = run_cmd(
            ["git", "status", "--porcelain", "-uno"],
            cwd=cwd,
            timeout=10,
        )
        run_cmd(["git", "fetch", "origin"], cwd=cwd, timeout=15)
        behind = run_cmd(
            ["git", "rev-list", "--count", "HEAD..@{u}"],
            cwd=cwd,
            timeout=5,
        )

        branch_name = branch.output.strip() if branch.success else "?"
        is_dirty = status.success and status.output.strip()
        commits_behind = 0
        if behind.success and behind.output.strip().isdigit():
            commits_behind = int(behind.output.strip())

        git_parts = [f"Branch: {branch_name}"]
        if is_dirty:
            git_parts.append("uncommitted changes")
            warnings += 1
        else:
            git_parts.append("sauber")
        if commits_behind > 0:
            git_parts.append(f"{commits_behind} Commits hinter Remote")
            warnings += 1
        else:
            git_parts.append("aktuell")

        icon = "✅" if not is_dirty and commits_behind == 0 else "⚠️"
        checks.append(f"{icon} Git: {', '.join(git_parts)}")
        return warnings, errors

    def _check_disk(self, checks: list[str]) -> tuple[int, int]:
        """Disk-Belegung prüfen."""
        try:
            import shutil

            usage = shutil.disk_usage(self._project_root or Path.home())
            pct = usage.used / usage.total * 100
            free_gb = usage.free / (1024**3)
            if pct > 90:
                checks.append(f"⚠️ Disk: {pct:.0f}% belegt ({free_gb:.1f} GB frei)")
                return 1, 0
            checks.append(f"✅ Disk: {pct:.0f}% belegt ({free_gb:.1f} GB frei)")
            return 0, 0
        except Exception as e:
            checks.append(f"❌ Disk: Prüfung fehlgeschlagen ({e})")
            return 0, 1

    def _check_ram(self, checks: list[str]) -> tuple[int, int]:
        """RAM-Auslastung prüfen."""
        try:
            import psutil

            mem = psutil.virtual_memory()
            if mem.percent > 85:
                checks.append(f"⚠️ RAM: {mem.percent:.0f}% belegt")
                return 1, 0
            checks.append(f"✅ RAM: {mem.percent:.0f}% belegt")
            return 0, 0
        except ImportError:
            checks.append("⚠️ RAM: psutil nicht installiert")
            return 1, 0

    def _check_llm_backends(self, checks: list[str]) -> tuple[int, int]:
        """Zwei getrennte, ehrliche Zeilen (B3 #1881 T5).

        Das Server-Ollama ist der Embedding-Dienst (Memory/RAG, Rezepte); der
        Chat-Fallback läuft (mit Tower) über das Tower-LLM. Früher meldete eine
        einzige Zeile "Ollama erreichbar" und täuschte einen Chat-Fallback vor.
        """
        w1, e1 = self._check_embedding(checks)
        w2, e2 = self._check_chat_fallback(checks)
        return w1 + w2, e1 + e2

    @staticmethod
    def _check_embedding(checks: list[str]) -> tuple[int, int]:
        """Server-Ollama: erreichbar und Embedding-Modell vorhanden?"""
        from elder_berry.llm.ollama_client import listed_model_names, model_names_match

        label = "Embedding (Server-Ollama)"
        model = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")
        try:
            import urllib.request

            req = urllib.request.Request(
                "http://localhost:11434/api/tags",
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                names = listed_model_names(json.loads(resp.read().decode()))
        except Exception:
            checks.append(f"❌ {label}: nicht erreichbar")
            return 0, 1
        if any(model_names_match(n, model) for n in names):
            checks.append(f"✅ {label}: erreichbar, {model} vorhanden")
            return 0, 0
        checks.append(f"⚠️ {label}: erreichbar, {model} fehlt")
        return 1, 0

    def _check_chat_fallback(self, checks: list[str]) -> tuple[int, int]:
        """Chat-Fallback des LLMRouters (Tower-LLM bzw. lokales Ollama).

        Offline/Modell fehlt ist eine Warnung, kein Fehler: Der Laptop-Tower
        darf aus sein (dann gibt es im Privatmodus eine ehrliche Absage).
        """
        router = self._services.get("llm_router")
        if router is None:
            checks.append("➖ Chat-Fallback: nicht konfiguriert")
            return 0, 0
        backend = str(getattr(router, "fallback_backend", "ollama"))
        label = "Chat-Fallback (Tower-LLM)" if backend == "tower" else f"Chat-Fallback ({backend})"
        name = getattr(router, "fallback_name", "?")
        try:
            status = str(router.fallback_status)
        except Exception:  # noqa: BLE001 -- Probe darf den Selfcheck nicht kippen
            status = "offline"
        if status == "ok":
            checks.append(f"✅ {label}: erreichbar, Modell {name} vorhanden")
            return 0, 0
        if status == "model_missing":
            checks.append(f"⚠️ {label}: erreichbar, Modell {name} fehlt")
            return 1, 0
        hint = " (Laptop aus?)" if backend == "tower" else ""
        checks.append(f"⚠️ {label}: nicht erreichbar{hint}")
        return 1, 0

    def _check_secret_store(self, checks: list[str]) -> tuple[int, int]:
        """SecretStore-Lesbarkeit prüfen."""
        if self._secret_store:
            try:
                self._secret_store.list_keys()
                checks.append("✅ SecretStore: lesbar")
                return 0, 0
            except Exception as e:
                checks.append(f"❌ SecretStore: {e}")
                return 0, 1
        checks.append("⚠️ SecretStore: nicht konfiguriert")
        return 1, 0

    def _check_imports(self, checks: list[str]) -> tuple[int, int]:
        """Kritische Module importieren."""
        errors = 0
        critical_modules = [
            "elder_berry.core.assistant",
            "elder_berry.comms.bridge",
            "elder_berry.comms.remote_commands",
            "elder_berry.llm.router",
            "elder_berry.core.secret_store",
        ]
        import_ok = []
        import_fail = []
        for mod in critical_modules:
            try:
                __import__(mod)
                import_ok.append(mod.split(".")[-1])
            except Exception as e:
                import_fail.append(f"{mod.split('.')[-1]} ({e})")
                errors += 1

        if not import_fail:
            checks.append(f"✅ Imports: {len(import_ok)} kritische Module OK")
        else:
            checks.append(f"❌ Imports: {', '.join(import_fail)}")
        return 0, errors

    def _check_pip(self, checks: list[str]) -> tuple[int, int]:
        """pip check auf Dependency-Konflikte."""
        if not self._project_root:
            return 0, 0
        pip_check = run_cmd(
            [sys.executable, "-m", "pip", "check"],
            cwd=str(self._project_root),
            timeout=30,
        )
        if pip_check.success:
            checks.append("✅ Dependencies: keine Konflikte")
            return 0, 0
        lines = pip_check.output.strip().splitlines()[:3]
        detail = "\n".join(lines)
        checks.append(f"⚠️ Dependencies:\n{detail}")
        return 1, 0

    def _check_backup(self, checks: list[str]) -> None:
        """Backup-Status anzeigen (informativ, kein Warning/Error)."""
        backup_path = DEFAULT_BACKUP_DIR / BACKUP_FILENAME
        if backup_path.exists():
            try:
                backup_data = json.loads(backup_path.read_text(encoding="utf-8"))
                if "hash" in backup_data:
                    checks.append(
                        f"💾 Update-Backup: {backup_data['hash'][:8]} "
                        f"({backup_data.get('timestamp', '?')[:10]})"
                    )
            except (json.JSONDecodeError, OSError):
                pass

    # ------------------------------------------------------------------
    # Fähigkeiten-Checks (Service-Connectivity)
    # ------------------------------------------------------------------

    def _check_services(self, checks: list[str]) -> tuple[int, int]:
        """Prüft alle übergebenen Services auf Erreichbarkeit.

        Unterscheidet:
        - ✅ Verfügbar (is_available/is_online == True)
        - ❌ Konfiguriert aber nicht erreichbar
        - ➖ Nicht konfiguriert (kein Service-Objekt übergeben)

        Returns:
            (warnings, errors) – nicht-konfigurierte Services sind keine
            Warnings, nur fehlgeschlagene Verbindungen zählen als Error.
        """
        warnings = 0
        errors = 0

        # Reihenfolge der Checks (gruppiert nach Kategorie)
        check_order = [
            # LLM
            "anthropic_client",
            # Kommunikation
            "calendar",
            "email_client",
            "email_sender",
            # Cloud & Dateien
            "nextcloud_files",
            "nextcloud_notes",
            "stirling_pdf",
            "carddav_sync",
            # Web & Suche
            "weather",
            "search_client",
            "web_fetcher",
            # Hardware
            "tower_agent",
            "robot_client",
            # Ausgabe
            "tts",
            "stt",
            "avatar",
            "audio_router",
            # KI-Tools
            "memory",
            "computer_use",
            "document_reader",
            # Stores
            "fact_store",
            "contact_store",
            "task_client",
            "reminder_store",
            # Fitness
            "gym_client",
        ]

        # Services die optional sind – offline ist Warning, nicht Error
        optional_services = {"tower_agent", "robot_client", "avatar"}

        # Wird im Loop gesetzt wenn der tower_agent-Check erfolgreich war.
        # Dient als Fallback für Services die lokal fehlen aber über den
        # Tower remote verfügbar sind (z.B. Avatar-Renderer ohne pygame).
        tower_online = False

        for key in check_order:
            label = _SERVICE_LABELS.get(key, key)
            svc = self._services.get(key)

            if svc is None:
                # Avatar ist auf dem Server oft nicht lokal verfügbar
                # (kein pygame), läuft aber über den TowerAgent remote.
                if key == "avatar" and tower_online:
                    checks.append(f"✅ {label}: via Tower")
                    continue
                checks.append(f"➖ {label}: nicht konfiguriert")
                continue

            ok, detail = self._probe_service(key, svc)
            if ok:
                # Merken ob der Tower erreichbar ist (für spätere
                # Fallback-Checks wie Avatar via Tower).
                if key == "tower_agent":
                    tower_online = True
                suffix = f" ({detail})" if detail else ""
                checks.append(f"✅ {label}{suffix}")
                if key == "tower_agent" and not self._tower_tts_voice_ok(svc):
                    # #1889 F1: Tower erreichbar, aber TTS ohne Referenzstimme.
                    checks.append("⚠️ Tower-TTS: keine Stimme konfiguriert")
                    warnings += 1
            elif key in optional_services:
                suffix = f": {detail}" if detail else ""
                checks.append(f"⚠️ {label}{suffix} (optional)")
                warnings += 1
            else:
                suffix = f": {detail}" if detail else ""
                checks.append(f"❌ {label}{suffix}")
                errors += 1

        return warnings, errors

    @staticmethod
    def _tower_tts_voice_ok(svc: Any) -> bool:
        """False nur, wenn der Tower ausdrücklich ``tts_voice_configured: false``
        meldet (TTS geladen, aber ohne Stimme). Ältere Tower ohne das Feld und
        Fehler zählen als ok -- die Erreichbarkeit prüft schon ``_probe_service``.
        """
        try:
            headers = svc._auth_headers() if hasattr(svc, "_auth_headers") else {}
            r = httpx.get(f"http://{svc.host}/status", timeout=3.0, headers=headers)
            data = r.json() if r.status_code == 200 else {}
        except Exception:  # noqa: BLE001 -- Zusatzinfo, darf nie kippen
            return True
        if not isinstance(data, dict) or not data.get("tts_available"):
            return True
        return data.get("tts_voice_configured") is not False

    @staticmethod
    def _probe_service(key: str, svc: Any) -> tuple[bool, str]:
        """Prüft einen einzelnen Service auf Erreichbarkeit.

        Returns:
            (ok, detail) – ok=True wenn erreichbar, detail für Zusatzinfo.
        """
        try:
            # TowerAgent: synchroner HTTP-Check (async heartbeat geht nicht
            # wenn der Event-Loop bereits läuft, z.B. unter Matrix Bridge)
            # Phase 57.3: Token-Header mitsenden, sonst 401.
            if key == "tower_agent" and hasattr(svc, "host"):
                try:
                    host = getattr(svc, "host", "")
                    headers = {}
                    if hasattr(svc, "_auth_headers"):
                        headers = svc._auth_headers()
                    r = httpx.get(
                        f"http://{host}/status",
                        timeout=3.0,
                        headers=headers,
                    )
                    if r.status_code == 200:
                        return True, host
                    return False, "nicht erreichbar"
                except Exception:
                    return False, "nicht erreichbar"

            # Services mit is_available()
            if hasattr(svc, "is_available"):
                if svc.is_available():
                    return True, _get_service_detail(key, svc)
                return False, "nicht erreichbar"

            # Services mit is_online() oder is_online Property
            if hasattr(svc, "is_online"):
                online = svc.is_online() if callable(svc.is_online) else svc.is_online
                if online:
                    return True, _get_service_detail(key, svc)
                return False, "nicht erreichbar"

            # Stores: prüfe ob DB-Datei existiert und lesbar ist
            if hasattr(svc, "_db_path"):
                db_path = svc._db_path
                if db_path.exists():
                    return True, str(db_path)
                return False, f"DB nicht gefunden: {db_path}"

            # AudioRouter, WebFetcher etc. – wenn vorhanden, dann OK
            return True, ""

        except Exception as e:
            return False, str(e)


def _get_service_detail(key: str, svc: Any) -> str:
    """Extrahiert eine kurze Info-Zeile aus dem Service-Objekt."""
    # Calendar: Typ anzeigen
    if key == "calendar":
        cls_name = type(svc).__name__
        if "CalDAV" in cls_name:
            return "Nextcloud CalDAV"
        if "Google" in cls_name:
            return "Google Calendar"
        return cls_name

    # Email: Host anzeigen
    if key == "email_client" and hasattr(svc, "_host"):
        return cast(str, svc._host)

    # Nextcloud: URL
    if key == "nextcloud_files" and hasattr(svc, "_base_url"):
        return cast(str, svc._base_url)

    # Stirling-PDF: URL
    if key == "stirling_pdf" and hasattr(svc, "_base_url"):
        return cast(str, svc._base_url)

    # Robot: URL
    if key == "robot_client" and hasattr(svc, "_base_url"):
        return cast(str, svc._base_url)

    # TTS: Engine-Typ
    if key == "tts":
        cls_name = type(svc).__name__
        return cls_name

    # STT: Engine-Typ
    if key == "stt":
        cls_name = type(svc).__name__
        return cls_name

    # Memory: Typ
    if key == "memory":
        cls_name = type(svc).__name__
        return cls_name

    # Gym: URL
    if key == "gym_client" and hasattr(svc, "_base_url"):
        return cast(str, svc._base_url)

    return ""


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Manifest
# ---------------------------------------------------------------------------

HELP_SECTION_SELFCHECK = """Systemcheck:
  selfcheck / systemcheck / pruef dich -- Infrastruktur + Faehigkeiten
  alles ok? -- Kurzform fuer Systemcheck
  Prueft: Git, Python, Disk, RAM, Embedding (Server-Ollama),
  Chat-Fallback (Tower-LLM), SecretStore, Imports, Dependencies
  + Faehigkeiten: LLM, Kalender, Mail, Nextcloud, Wetter, TTS, STT, Memory, ..."""


def _factory(ctx: HandlerContext) -> CommandHandler | None:
    services: dict[str, object] = {
        "anthropic_client": ctx.anthropic_client,
        "calendar": ctx.calendar,
        "email_client": ctx.email_client,
        "nextcloud_files": ctx.nextcloud_files,
        "nextcloud_notes": ctx.nextcloud_notes,
        "stirling_pdf": ctx.stirling_pdf,
        "carddav_sync": ctx.carddav_sync,
        "weather": ctx.weather,
        "search_client": ctx.search_client,
        "robot_client": ctx.robot_client,
        "fact_store": ctx.fact_store,
        "contact_store": ctx.contact_store,
        "task_client": ctx.task_client,
        "reminder_store": ctx.reminder_store,
        "gym_client": ctx.gym_client,
        "computer_use": ctx.computer_use,
        "document_reader": ctx.document_reader,
        "web_fetcher": ctx.web_fetcher,
        "audio_router": ctx.audio_router,
        "tower_agent": ctx.tower_agent,
    }
    return SelfcheckCommandHandler(
        project_root=ctx.project_root,
        secret_store=ctx.secret_store,
        services=services,
    )


PLUGIN = CommandPlugin(
    name="selfcheck",
    priority=58,
    category="system",
    help_section=HELP_SECTION_SELFCHECK,
    factory=_factory,
)
