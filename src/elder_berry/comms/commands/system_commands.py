"""SystemCommandHandler -- System, Media, Volume, Avatar, Screenshot, Restart.

Extrahiert aus remote_commands.py (Refactoring).
"""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING

from elder_berry.comms.commands.base import (
    CommandHandler,
    CommandPlugin,
    CommandResult,
    HandlerContext,
    user_friendly_error,
)

if TYPE_CHECKING:
    from elder_berry.actions.base import ActionController
    from elder_berry.avatar.base import AvatarRenderer
    from elder_berry.core.privacy_state import PrivacyState
    from elder_berry.core.tower_agent import TowerAgent
    from elder_berry.system.info import SystemMonitor

logger = logging.getLogger(__name__)

# Media-Key-Mapping: Command -> pyautogui Key-Name
MEDIA_KEYS = {
    "pause": "playpause",
    "play": "playpause",
    "skip": "nexttrack",
    "next": "nexttrack",
    "prev": "prevtrack",
    "previous": "prevtrack",
}

# Regex fuer Volume-Command: "volume 50", "vol 75", "lautstaerke 30",
# "stell lautstärke auf 70", "setz lautstärke 50", "lautstärke auf 50"
VOLUME_PATTERN = re.compile(
    r"^(?:(?:bitte\s+)?(?:(?:stell|setz)\s+)?(?:die\s+)?)?(?:volume|vol|lautst\u00e4rke|lautstarke)"
    r"\s+(?:auf\s+)?(\d{1,3})$",
    re.IGNORECASE,
)

# Regex fuer Avatar mit Emotion: "selfie angry", "avatar cheerful"
AVATAR_EMOTION_PATTERN = re.compile(
    r"^(?:avatar|selfie)\s+(\w+)$",
    re.IGNORECASE,
)

# Phase 98: Privacy-/Lokaler-Modus, optional mit Verb (an/aus/status).
# "privatmodus", "lokaler modus an", "privacy aus", "privacy status".
PRIVACY_PATTERN = re.compile(
    r"^(?:privat(?:er)?\s*modus|lokal(?:er)?\s+modus|privacy(?:[\s-]?mod[eu]s?)?)"
    r"(?:\s+(an|ein|on|aus|off|status))?$",
    re.IGNORECASE,
)

# STOPP-5 (#1837 S5-2): Privatmodus AUS in natürlichen Formen, deterministisch
# VOR dem LLM -- im Privatmodus ohne erreichbares lokales LLM ist das der
# einzige Weg zurück. Bewusst eng: "privat" muss direkt vor aus/ab/beenden
# stehen, "die Privatadresse ab ..." matcht nicht.
PRIVACY_OFF_PATTERN = re.compile(
    r"^(?:(?:bitte\s+)?schalte?\s+(?:den\s+|die\s+)?)?"
    r"(?:privat(?:er)?(?:\s*modus)?|privacy(?:[\s-]?mod[eu]s?)?|lokal(?:er)?\s+modus)"
    r"\s+(?:aus|ab|off|beenden)(?:\s+bitte)?[.!]?$"
    r"|^(?:bitte\s+)?beende\s+(?:den\s+)?(?:privat(?:er)?\s*modus|privacy(?:[\s-]?mod[eu]s?)?)[.!]?$",
    re.IGNORECASE,
)

PRIVACY_ENABLE_QUESTION = (
    "🔒 Privatmodus einschalten? Dann laufen Spracherkennung, Sprachausgabe und "
    "Sprachmodell nur lokal (Tower/Ollama). (ja/nein)"
)

#: STOPP-5b (#1859 B2): Ohne verdrahtete Probe wird NICHT eingeschaltet.
PRIVACY_NO_PROBE_REFUSAL = (
    "🔓 Prüfung des lokalen Sprachmodells nicht eingerichtet – "
    "Privatmodus NICHT eingeschaltet."
)


def privacy_model_refusal(model_name: str | None) -> str:
    """Absage, wenn das lokale Chat-Modell fehlt oder nicht erreichbar ist."""
    label = f"'{model_name}' " if model_name else ""
    return (
        f"🔓 Lokales Sprachmodell {label}nicht verfügbar "
        "(nicht erreichbar oder Modell fehlt) – Privatmodus NICHT eingeschaltet."
    )

# Gueltige Emotionen fuer Avatar-Rendering (lowercase -> Emotion-Name)
AVATAR_EMOTIONS = {
    "neutral",
    "cheerful",
    "angry",
    "sarcastic",
    "motivated",
    "thoughtful",
    "whisper",
    "shy",
    "depressed",
    "sad",
}


class SystemCommandHandler(CommandHandler):
    """Handler fuer System-, Media-, Volume-, Avatar- und Screenshot-Commands."""

    def __init__(
        self,
        system_monitor: SystemMonitor | None = None,
        controller: ActionController | None = None,
        avatar_renderer: AvatarRenderer | None = None,
        tower_agent: TowerAgent | None = None,
        privacy_state: PrivacyState | None = None,
        local_llm_probe: Callable[[], bool] | None = None,
        local_llm_name: str | None = None,
    ) -> None:
        self._monitor = system_monitor
        # STOPP-5 (#1837 S5-3b) / STOPP-5b (#1859 B1): Ist das konfigurierte
        # lokale Chat-Modell verfügbar? Vor jedem Einschalten des Privatmodus.
        self._local_llm_probe = local_llm_probe
        self._local_llm_name = local_llm_name
        self._controller = controller
        self._avatar_renderer = avatar_renderer
        self._tower_agent = tower_agent
        self._privacy_state = privacy_state

    @property
    def simple_commands(self) -> set[str]:
        return {
            "status",
            "systemstatus",
            "screenshot",
            "screen",
            "avatar",
            "selfie",
            "restart",
            "neustart",
        } | set(MEDIA_KEYS)

    @property
    def patterns(self) -> list[tuple[re.Pattern[str], str, bool, bool]]:
        return [
            (VOLUME_PATTERN, "volume", False, False),
            (AVATAR_EMOTION_PATTERN, "avatar", False, False),
            (PRIVACY_PATTERN, "privacy", False, False),
            (PRIVACY_OFF_PATTERN, "privacy_off", False, False),
        ]

    @property
    def command_descriptions(self) -> list[str]:
        return [
            "status: Systemstatus (CPU, RAM, GPU, Disk, Top-Prozesse)",
            "screenshot: Screenshot vom Bildschirm",
            "pause / play: Musik pausieren / fortsetzen",
            "skip / prev: Nächster / vorheriger Track",
            "volume <0-100>: Lautstärke setzen",
            "selfie [emotion]: Bild von Saleria senden",
            "privacy an / privacy aus: Privatmodus (STT/TTS/LLM nur lokal) schalten; "
            + "Einschalten nur mit erreichbarem lokalem Sprachmodell",
            "restart: Bot neu starten",
        ]

    @property
    def keywords(self) -> dict[str, list[str]]:
        return {
            "screenshot": [
                "screenshot",
                "bildschirmfoto",
                "bildschirm zeig",
                "mach ein foto vom bildschirm",
                "zeig mir den bildschirm",
                "was ist auf dem bildschirm",
            ],
            "status": [
                "systemstatus",
                "systemzustand",
                "pc status",
                "pc-status",
                "wie geht es dem pc",
                "wie l\u00e4uft der pc",
                "cpu auslastung",
                "ram auslastung",
                "speicherverbrauch",
            ],
            "pause": [
                "pausier",
                "stopp musik",
                "musik stopp",
                "musik aus",
                "musik pausieren",
                "halt die musik an",
            ],
            "play": [
                "musik an",
                "weiterspielen",
                "abspielen",
                "musik weiter",
                "spiel weiter",
            ],
            "skip": [
                "n\u00e4chster song",
                "n\u00e4chstes lied",
                "\u00fcberspringen",
                "n\u00e4chster track",
            ],
            "prev": [
                "vorheriger song",
                "vorheriges lied",
                "lied zur\u00fcck",
                "vorheriger track",
                "song zur\u00fcck",
            ],
            "volume": [
                "lautst\u00e4rke",
                "leiser",
                "lauter",
                "ton leiser",
                "ton lauter",
            ],
            "avatar": [
                "zeig dich",
                "wie siehst du aus",
                "bild von dir",
                "schick ein bild von dir",
                "selfie",
            ],
            "hilfe": [
                "was kannst du",
                "was geht",
                "welche befehle",
                "welche commands",
                "zeig mir die befehle",
            ],
            "restart": [
                "starte neu",
                "neustart",
                "restart dich",
                "bitte neustarten",
                "starte dich neu",
            ],
            "privacy": [
                "privatmodus",
                "privater modus",
                "lokaler modus",
                "privacy modus",
                "lokal modus",
            ],
        }

    def execute(self, command: str, raw_text: str) -> CommandResult:
        if command in ("status", "systemstatus"):
            return self._cmd_status()

        if command in ("screenshot", "screen"):
            return self._cmd_screenshot()

        if command in MEDIA_KEYS:
            return self._cmd_media(command)

        if command == "volume":
            return self._cmd_volume(raw_text)

        if command in ("avatar", "selfie"):
            return self._cmd_avatar(raw_text)

        if command in ("restart", "neustart"):
            return self._cmd_restart()

        if command == "privacy":
            return self._cmd_privacy(raw_text)

        if command == "privacy_off":
            return self._privacy_result(self._disable_privacy())

        return CommandResult(
            command=command,
            success=False,
            text=f"Unbekannter Command: {command}",
        )

    # ------------------------------------------------------------------
    # Tier 1: Status, Screenshot, Media, Volume (bestehend)
    # ------------------------------------------------------------------

    def _cmd_status(self) -> CommandResult:
        """Systemstatus abfragen – Tower bevorzugt, Server als Fallback."""
        # Versuch 1: Tower-Status (zeigt GPU, PC-Auslastung)
        tower_result = self._status_tower()
        if tower_result:
            return tower_result

        # Versuch 2: Lokaler Status
        return self._status_local()

    def _status_tower(self) -> CommandResult | None:
        """Systemstatus vom Tower via HTTP. None wenn nicht verfügbar."""
        if not self._tower_agent:
            return None

        try:
            import httpx

            r = httpx.get(
                f"http://{self._tower_agent.host}/system",
                timeout=5.0,
                headers=self._tower_agent._auth_headers(),
            )
            r.raise_for_status()
            data = r.json()

            cpu = data.get("cpu", {})
            ram = data.get("ram", {})
            lines = [
                f"🖥️ Tower ({data.get('platform', '?')})",
                f"CPU: {cpu.get('usage_percent', '?')}% "
                f"({cpu.get('core_count', '?')} Kerne, "
                f"{cpu.get('thread_count', '?')} Threads"
                + (f", {cpu['freq_mhz']:.0f} MHz" if cpu.get("freq_mhz") else "")
                + ")",
                f"RAM: {ram.get('used_mb', 0):.0f} / "
                f"{ram.get('total_mb', 0):.0f} MB "
                f"({ram.get('usage_percent', '?')}% belegt)",
            ]

            for gpu in data.get("gpus", []):
                lines.append(
                    f"GPU: {gpu['name']} – {gpu['gpu_util_percent']}% Auslastung, "
                    f"VRAM {gpu['vram_used_mb']:.0f}/{gpu['vram_total_mb']:.0f} MB, "
                    f"{gpu['temperature_c']}°C"
                )

            procs = data.get("top_processes", [])
            if procs:
                lines.append("Top-Prozesse (CPU):")
                for p in procs:
                    lines.append(
                        f"  {p['name']}: CPU {p['cpu_percent']}%, "
                        f"RAM {p['memory_percent']}%"
                    )

            return CommandResult(
                command="status",
                success=True,
                text="\n".join(lines),
            )
        except Exception as e:
            logger.debug("Tower-Status nicht verfügbar: %s", e)
            return None

    def _status_local(self) -> CommandResult:
        """Lokaler Systemstatus (Server oder Tower wenn lokal)."""
        if not self._monitor:
            return CommandResult(
                command="status",
                success=False,
                text="SystemMonitor nicht verfügbar.",
            )

        try:
            info = self._monitor.get_info(top_processes=5)
            lines = [
                f"CPU: {info.cpu.usage_percent}% "
                f"({info.cpu.core_count} Kerne, {info.cpu.thread_count} Threads"
                + (f", {info.cpu.freq_mhz:.0f} MHz" if info.cpu.freq_mhz else "")
                + ")",
                f"RAM: {info.ram.used_mb:.0f} / {info.ram.total_mb:.0f} MB "
                f"({info.ram.usage_percent}% belegt)",
            ]

            for gpu in info.gpus:
                lines.append(
                    f"GPU: {gpu.name} – {gpu.gpu_util_percent}% Auslastung, "
                    f"VRAM {gpu.vram_used_mb:.0f}/{gpu.vram_total_mb:.0f} MB, "
                    f"{gpu.temperature_c}°C"
                )

            # Disk-Info (psutil)
            try:
                import psutil

                for part in psutil.disk_partitions():
                    try:
                        usage = psutil.disk_usage(part.mountpoint)
                        total_gb = usage.total / (1024**3)
                        used_gb = usage.used / (1024**3)
                        lines.append(
                            f"Disk {part.mountpoint}: "
                            f"{used_gb:.1f} / {total_gb:.1f} GB "
                            f"({usage.percent}% belegt)"
                        )
                    except PermissionError:
                        continue
            except ImportError:  # pragma: no cover - psutil ist harte Dependency
                # Phase 104 (S3): psutil fehlt -> Disk-Block still uebersprungen.
                # Diagnose-Log, damit die fehlende Disk-Info nachvollziehbar ist.
                logger.debug("psutil nicht verfuegbar, Disk-Info uebersprungen")

            if info.top_processes:
                lines.append("Top-Prozesse (CPU):")
                for p in info.top_processes:
                    lines.append(
                        f"  {p['name']}: CPU {p['cpu_percent']}%, "
                        f"RAM {p['memory_percent']}%"
                    )

            return CommandResult(
                command="status",
                success=True,
                text="\n".join(lines),
            )
        except Exception as e:
            logger.error("Status-Abfrage fehlgeschlagen: %s", e)
            return CommandResult(
                command="status",
                success=False,
                text=user_friendly_error(e, "Systemstatus"),
            )

    @staticmethod
    def _is_locked() -> bool:
        """Gibt True zurück wenn der Windows-Sperrbildschirm aktiv ist.

        Nutzt ``OpenInputDesktop``: gibt unter dem Benutzer-Kontext einen
        gültigen Handle zurück wenn der interaktive Desktop zugänglich ist.
        Wenn der Sperrbildschirm aktiv ist, ist der Winlogon-Desktop der
        Input-Desktop und der Benutzer-Desktop ist nicht zugänglich → NULL.
        Auf Nicht-Windows-Plattformen wird immer False zurückgegeben.
        """
        import sys

        if sys.platform != "win32":
            return False
        # mypy auf Linux-CI sieht den try-Body als unreachable (sys.platform
        # ist dort Literal["linux"]). Auf Tower (win32) ist er erreichbar.
        # Dual-Ignore deckt beide Plattformen ab (Phase 76c b8ecbc0).
        try:  # type: ignore[unreachable,unused-ignore]
            import ctypes

            DESKTOP_READOBJECTS = 0x0001
            hdesk = ctypes.windll.user32.OpenInputDesktop(
                0,
                False,
                DESKTOP_READOBJECTS,
            )
            if hdesk:
                ctypes.windll.user32.CloseDesktop(hdesk)
                return False
            return True
        except Exception:
            return False

    @staticmethod
    def _wake_monitor() -> None:
        """Weckt den Monitor auf (Windows: SC_MONITORPOWER + Mouse-Jiggle).

        Nutzt ``SendMessageTimeoutW`` mit ``SMTO_ABORTIFHUNG``, damit ein
        hängendes Top-Level-Fenster den Broadcast nicht blockiert –
        ``SendMessageW`` mit ``HWND_BROADCAST`` hängt sonst indefinit,
        wenn irgendein Prozess im System seinen Message-Loop nicht
        bedient (Phase 55.2).

        Zusätzlich wird der Cursor minimal bewegt und sofort zurückgesetzt
        (Mouse-Jiggle). Das ist ein zuverlässigerer Weck-Trigger als
        SC_MONITORPOWER allein, da er den Display-Stack des Compositors
        aktiv anstößt. Sleep danach 2s statt 1s, da manche Monitore
        länger zum Rendern der ersten vollen Frame brauchen.
        """
        import sys

        if sys.platform != "win32":
            return
        # mypy auf Linux-CI: try-Body ist unreachable (siehe _is_session_locked).
        try:  # type: ignore[unreachable,unused-ignore]
            import ctypes
            import ctypes.wintypes
            import time

            HWND_BROADCAST = 0xFFFF
            WM_SYSCOMMAND = 0x0112
            SC_MONITORPOWER = 0xF170
            MONITOR_ON = -1
            SMTO_ABORTIFHUNG = 0x0002
            TIMEOUT_MS = 2000

            result = ctypes.wintypes.DWORD()
            ctypes.windll.user32.SendMessageTimeoutW(
                HWND_BROADCAST,
                WM_SYSCOMMAND,
                SC_MONITORPOWER,
                MONITOR_ON,
                SMTO_ABORTIFHUNG,
                TIMEOUT_MS,
                ctypes.byref(result),
            )

            # Mouse-Jiggle: Cursor +1 Pixel und sofort zurück.
            # Stößt den Display-Compositor zuverlässiger an als das
            # SC_MONITORPOWER-Signal allein.
            pt = ctypes.wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            ctypes.windll.user32.SetCursorPos(pt.x + 1, pt.y)
            ctypes.windll.user32.SetCursorPos(pt.x, pt.y)

            time.sleep(2)  # Monitor braucht bis zu 2s zum vollständigen Aufwachen
        except Exception as e:
            logger.debug("Monitor-Aufwecken fehlgeschlagen (ignoriert): %s", e)

    def _cmd_screenshot(self) -> CommandResult:
        """Screenshot aufnehmen und als PNG speichern.

        Strategie:
        1. Lokales mss (Windows/Tower) – weckt Monitor bei Bedarf
        2. TowerAgent (Server → Tower via SSH-Tunnel)
        """
        # Versuch 1: Lokales mss
        result = self._screenshot_local()
        if result:
            return result

        # Versuch 2: TowerAgent (Remote-Screenshot vom Tower)
        result = self._screenshot_tower()
        if result:
            return result

        return CommandResult(
            command="screenshot",
            success=False,
            text="Screenshot nicht möglich: weder mss noch TowerAgent verfügbar.",
        )

    @staticmethod
    def _is_black(rgb_bytes: bytes) -> bool:
        """Gibt True zurück wenn der Screenshot überwiegend schwarz ist.

        Samplet jeden 300. Byte (= jeden 100. R-Kanal-Wert) und prüft ob
        die Durchschnittshelligkeit unter dem Schwellwert liegt. Ein echter
        schwarzer Bildschirm hat Durchschnitt ~0; ein aufgewachter Monitor
        mit dunklem Hintergrund typischerweise > 15.
        """
        if not rgb_bytes:
            return True
        sample = rgb_bytes[::300]
        avg = sum(sample) / len(sample)
        return avg < 8

    def _screenshot_local(self) -> CommandResult | None:
        """Screenshot via lokales mss. Gibt None zurück wenn nicht verfügbar.

        Ablauf:
        1. Monitor wecken (_wake_monitor)
        2. Sperrbildschirm-Status ermitteln (_is_locked)
        3. Screenshot aufnehmen
        4. Falls Screenshot überwiegend schwarz: 1,5s warten und einmal
           wiederholen (Monitor war noch nicht vollständig aufgewacht)
        5. Lock-Status im Rückgabetext vermerken
        """
        try:
            import mss
            import mss.tools
        except ImportError:
            return None

        self._wake_monitor()
        locked = self._is_locked()

        def _grab() -> tuple[bytes, tuple[int, int]] | None:
            try:
                with mss.mss() as sct:
                    shot = sct.grab(sct.monitors[1])
                    return shot.rgb, shot.size
            except Exception as e:
                logger.error("Lokaler Screenshot fehlgeschlagen: %s", e)
                return None

        grabbed = _grab()
        if grabbed is None:
            return None

        rgb, size = grabbed

        # Schwarzbild-Erkennung: einmaliger Retry nach 1,5s
        if self._is_black(rgb):
            logger.debug("Screenshot schwarz – warte 1,5s und wiederhole")
            import time

            time.sleep(1.5)
            grabbed = _grab()
            if grabbed is None:
                return None
            rgb, size = grabbed

        try:
            tmp = tempfile.NamedTemporaryFile(
                suffix=".png",
                prefix="screenshot_",
                delete=False,
            )
            tmp_path = Path(tmp.name)
            tmp.close()
            mss.tools.to_png(rgb, size, output=str(tmp_path))
        except Exception as e:
            logger.error("Screenshot PNG-Schreiben fehlgeschlagen: %s", e)
            return None

        status = " (PC gesperrt)" if locked else ""
        return CommandResult(
            command="screenshot",
            success=True,
            text=f"Screenshot aufgenommen{status}.",
            image_path=tmp_path,
        )

    def _screenshot_tower(self) -> CommandResult | None:
        """Screenshot via TowerAgent (synchroner HTTP-Call).

        Gibt None zurück wenn nicht verfügbar.
        """
        if not self._tower_agent:
            return None

        try:
            import httpx

            r = httpx.get(
                f"http://{self._tower_agent.host}/screenshot",
                timeout=10.0,
                headers=self._tower_agent._auth_headers(),
            )
            r.raise_for_status()
            png_bytes = r.content

            tmp = tempfile.NamedTemporaryFile(
                suffix=".png",
                prefix="screenshot_tower_",
                delete=False,
            )
            tmp_path = Path(tmp.name)
            tmp.write(png_bytes)
            tmp.close()

            logger.info("Screenshot via TowerAgent: %d bytes", len(png_bytes))
            return CommandResult(
                command="screenshot",
                success=True,
                text="Screenshot aufgenommen (via Tower).",
                image_path=tmp_path,
            )
        except Exception as e:
            logger.error("Tower-Screenshot fehlgeschlagen: %s", e)
            return None

    def _cmd_media(self, command: str) -> CommandResult:
        """Media-Key senden (play/pause/skip/next/prev)."""
        if not self._controller:
            return CommandResult(
                command=command,
                success=False,
                text="ActionController nicht verf\u00fcgbar.",
            )

        key = MEDIA_KEYS.get(command)
        if not key:
            return CommandResult(
                command=command,
                success=False,
                text=f"Unbekannter Media-Command: {command}",
            )

        try:
            self._controller.press_key(key)
            return CommandResult(
                command=command,
                success=True,
                text=f"Media: {command}",
            )
        except Exception as e:
            logger.error("Media-Command '%s' fehlgeschlagen: %s", command, e)
            return CommandResult(
                command=command,
                success=False,
                text=user_friendly_error(e, "Mediensteuerung"),
            )

    def _cmd_volume(self, raw_text: str) -> CommandResult:
        """Lautst\u00e4rke setzen (0-100)."""
        if not self._controller:
            return CommandResult(
                command="volume",
                success=False,
                text="ActionController nicht verf\u00fcgbar.",
            )

        match = VOLUME_PATTERN.match(raw_text.strip().lower())
        if not match:
            return CommandResult(
                command="volume",
                success=False,
                text="Ung\u00fcltiges Format. Beispiel: volume 50",
            )

        level_percent = int(match.group(1))
        if level_percent > 100:
            return CommandResult(
                command="volume",
                success=False,
                text="Lautst\u00e4rke muss zwischen 0 und 100 liegen.",
            )

        level = level_percent / 100.0

        try:
            self._controller.set_volume(level)
            return CommandResult(
                command="volume",
                success=True,
                text=f"Lautst\u00e4rke: {level_percent}%",
            )
        except Exception as e:
            logger.error("Volume-Command fehlgeschlagen: %s", e)
            return CommandResult(
                command="volume",
                success=False,
                text=user_friendly_error(e, "Lautst\u00e4rke"),
            )

    def _cmd_avatar(self, raw_text: str) -> CommandResult:
        """Avatar-Bild rendern – lokal oder via TowerAgent."""
        # Emotion aus Befehl extrahieren (optional)
        emotion_str = "neutral"
        match = AVATAR_EMOTION_PATTERN.match(raw_text.strip())
        if match:
            parsed = match.group(1).lower()
            if parsed in AVATAR_EMOTIONS:
                emotion_str = parsed

        # Versuch 1: Lokal (pygame verfügbar)
        local_result = self._avatar_local(emotion_str)
        if local_result and local_result.success:
            return local_result

        # Versuch 2: Via TowerAgent
        tower_result = self._avatar_tower(emotion_str)
        if tower_result:
            return tower_result

        if local_result is not None:
            if (
                local_result.text
                == "Avatar Datei-Rendering ist lokal nicht implementiert."
            ):
                return CommandResult(
                    command="avatar",
                    success=False,
                    text="Avatar Datei-Rendering ist lokal nicht implementiert, weder lokal noch via Tower möglich.",
                )
            return local_result

        return CommandResult(
            command="avatar",
            success=False,
            text="Avatar nicht verfügbar: weder lokal noch via Tower möglich.",
        )

    def _avatar_local(self, emotion_str: str) -> CommandResult | None:
        """Avatar lokal rendern. None wenn kein Renderer."""
        if not self._avatar_renderer:
            return None

        from elder_berry.character.base import Emotion

        try:
            emotion = Emotion(emotion_str)
        except ValueError:
            emotion = Emotion.NEUTRAL

        try:
            tmp = tempfile.NamedTemporaryFile(
                suffix=".png",
                prefix="avatar_",
                delete=False,
            )
            tmp_path = Path(tmp.name)
            tmp.close()

            # #1704: V2-Rig oder Bestand je nach ``renderer`` der Avatar-Config.
            from elder_berry.avatar.selfie import render_selfie

            render_selfie(tmp_path, emotion, self._avatar_renderer)

            return CommandResult(
                command="avatar",
                success=True,
                text=f"Saleria ({emotion.value})",
                image_path=tmp_path,
            )
        except NotImplementedError as e:
            logger.error("Lokales Avatar-Rendering fehlgeschlagen: %s", e)
            return CommandResult(
                command="avatar",
                success=False,
                text="Avatar Datei-Rendering ist lokal nicht implementiert.",
            )
        except Exception as e:
            logger.error("Lokales Avatar-Rendering fehlgeschlagen: %s", e)
            return CommandResult(
                command="avatar",
                success=False,
                text=user_friendly_error(e, "Avatar"),
            )

    def _avatar_tower(self, emotion_str: str) -> CommandResult | None:
        """Avatar via TowerAgent rendern. None wenn nicht verfügbar."""
        if not self._tower_agent:
            return None

        try:
            import httpx

            r = httpx.get(
                f"http://{self._tower_agent.host}/avatar",
                params={"emotion": emotion_str},
                timeout=10.0,
                headers=self._tower_agent._auth_headers(),
            )
            r.raise_for_status()
            png_bytes = r.content

            tmp = tempfile.NamedTemporaryFile(
                suffix=".png",
                prefix="avatar_tower_",
                delete=False,
            )
            tmp_path = Path(tmp.name)
            tmp.write(png_bytes)
            tmp.close()

            logger.info(
                "Avatar via TowerAgent: %s, %d bytes", emotion_str, len(png_bytes)
            )
            return CommandResult(
                command="avatar",
                success=True,
                text=f"Saleria ({emotion_str}) (via Tower)",
                image_path=tmp_path,
            )
        except Exception as e:
            # WARNING statt ERROR (elder-berry#1462): Ein ausgeschalteter Tower
            # ist ein erwartbarer Fall und soll keinen Alert im Admin-Raum
            # ausloesen (ErrorCollectorHandler reagiert erst ab ERROR).
            logger.warning("Tower-Avatar fehlgeschlagen: %s", e)
            return None

    def _cmd_privacy(self, raw_text: str, from_llm: bool = False) -> CommandResult:
        """Privacy-/Lokaler-Modus schalten (Phase 98, STOPP-5 #1837).

        - Getippt ``privatmodus an``: direkt, nach Erreichbarkeitsprobe (S5-3b).
        - ``aus``/``off``: immer direkt -- der Weg zurück darf nie scheitern.
        - ``status``: nur lesen.
        - Ohne Verb (einzelnes Wort, Keyword-Treffer) bzw. vom LLM ausgelöst:
          EINschalten nie direkt, sondern PendingConfirmation (S5-3a).
          AUSschalten bleibt direkt.
        """
        if self._privacy_state is None:
            return CommandResult(
                command="privacy",
                success=False,
                text="Privacy-Modus ist in dieser Konfiguration nicht verfügbar.",
            )

        verb = ""
        match = PRIVACY_PATTERN.match(raw_text.strip())
        if match and match.group(1):
            verb = match.group(1).lower()

        if verb in ("aus", "off"):
            return self._privacy_result(self._disable_privacy())
        if verb == "status":
            return self._privacy_result(None)
        wants_on = verb in ("an", "ein", "on") or not self._privacy_state.is_enabled
        if not wants_on:
            # Ohne Verb bei eingeschaltetem Modus: ausschalten (sicher).
            return self._privacy_result(self._disable_privacy())
        if from_llm or not verb:
            return CommandResult(
                command="privacy",
                success=True,
                text=PRIVACY_ENABLE_QUESTION,
                pending_confirmation=True,
                pending_data={"action_type": "privacy_enable"},
            )
        return self._privacy_result(self._enable_privacy_checked())

    def execute_privacy_from_llm(self, raw_text: str) -> CommandResult:
        """Vom LLM ausgelöstes Privacy-Schalten: Einschalten nur mit "ja"."""
        return self._cmd_privacy(raw_text, from_llm=True)

    def confirm_privacy_enable(self) -> CommandResult:
        """Nach "ja" auf die Privatmodus-Frage: mit Erreichbarkeitsprobe."""
        if self._privacy_state is None:
            return CommandResult(
                command="privacy",
                success=False,
                text="Privacy-Modus ist in dieser Konfiguration nicht verfügbar.",
            )
        return self._privacy_result(self._enable_privacy_checked())

    def _enable_privacy_checked(self) -> str | None:
        """Einschalten nur mit verfügbarem lokalem Chat-Modell; sonst Absagetext.

        STOPP-5b (#1859): B1 – die Probe prüft das konfigurierte Modell, nicht
        nur die Erreichbarkeit. B2 – ohne verdrahtete Probe fail-closed.
        """
        assert self._privacy_state is not None
        if self._local_llm_probe is None:
            logger.warning("Privatmodus NICHT eingeschaltet: keine Probe verdrahtet")
            return PRIVACY_NO_PROBE_REFUSAL
        try:
            available = bool(self._local_llm_probe())
        except Exception as exc:  # Probe darf nie den Befehl kippen
            logger.warning("Probe lokales LLM fehlgeschlagen: %s", exc)
            available = False
        if not available:
            logger.info(
                "Privatmodus NICHT eingeschaltet: lokales Modell %s nicht verfügbar",
                self._local_llm_name or "?",
            )
            return privacy_model_refusal(self._local_llm_name)
        self._privacy_state.enable()
        return None

    def _disable_privacy(self) -> str | None:
        if self._privacy_state is not None:
            self._privacy_state.disable()
        return None

    def _privacy_result(self, refusal: str | None) -> CommandResult:
        if refusal is not None:
            return CommandResult(
                command="privacy", success=False, text=refusal, kind="needs_input"
            )
        if self._privacy_state is not None and self._privacy_state.is_enabled:
            text = (
                "🔒 Privacy-Modus AN – Spracherkennung, Sprachausgabe und "
                "Sprachmodell laufen nur noch lokal (Tower/Ollama). "
                "Cloud-Dienste (Groq/ElevenLabs/Anthropic) werden nicht genutzt. "
                "Ausschalten: 'privacy aus'."
            )
        else:
            text = (
                "🔓 Privacy-Modus AUS – Cloud-Backends "
                "(Groq/ElevenLabs/Anthropic) sind wieder erlaubt."
            )
        return CommandResult(command="privacy", success=True, text=text)

    @staticmethod
    def _cmd_restart() -> CommandResult:
        """Fragt vor dem Neustart nach Bestätigung."""
        return CommandResult(
            command="restart",
            success=True,
            text="🔄 Bot wird neugestartet. Sicher? Bestätige mit 'ja'.",
            pending_confirmation=True,
            pending_data={"action_type": "restart"},
        )


# ---------------------------------------------------------------------------
# Phase 77: Plugin-Manifest
# ---------------------------------------------------------------------------

HELP_SECTION_SYSTEM = """Basis:
  status / systemstatus -- CPU, RAM, GPU, Disk, Top-Prozesse
  screenshot / screen -- Screenshot als Bild
  hilfe / help -- Kategorien-Uebersicht

Medien:
  pause / play / skip / next / prev / volume <0-100>
  audio / audio lokal an / audio lokal aus

Avatar:
  selfie / avatar -- Bild von Saleria senden
  selfie <emotion> -- Mit Emotion (angry, cheerful, sad, ...)

System:
  privacy an / privacy aus -- Privatmodus: STT/TTS/LLM nur lokal (kein Cloud)
  privat aus / schalte privatmodus ab -- Privatmodus beenden (immer moeglich)
  restart / neustart -- Bot neu starten"""


def _factory(ctx: HandlerContext) -> CommandHandler | None:
    return SystemCommandHandler(
        system_monitor=ctx.system_monitor,
        controller=ctx.controller,
        avatar_renderer=ctx.avatar_renderer,
        tower_agent=ctx.tower_agent,
        privacy_state=ctx.privacy_state,
        local_llm_probe=ctx.local_llm_probe,
        local_llm_name=ctx.local_llm_name,
    )


PLUGIN = CommandPlugin(
    name="system",
    priority=10,
    category="basis",
    help_section=HELP_SECTION_SYSTEM,
    factory=_factory,
)
