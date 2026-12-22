"""TowerAgent – Proxy für Tower-Dienste (PC-Steuerung, Audio-Fallback).

Der Tower exponiert einen FastAPI-Server. Der Bot auf dem Rootserver
ruft Tower-Dienste per HTTP auf – wenn verfügbar.

Konnektivität: SSH Reverse Tunnel (Tower → Server), z.B. Port 12769.
Heartbeat prüft periodisch ob der Tower erreichbar ist.
"""

from __future__ import annotations

import logging
from typing import Any, cast

import httpx

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = httpx.Timeout(connect=3.0, read=30.0, write=10.0, pool=5.0)
#: B3 #1881 T2: Modellliste (Probe) kurz, Chat etwas über dem Tower-Timeout
#: (120 s), damit der Tower seine 504 selbst melden kann.
_LLM_PROBE_TIMEOUT = httpx.Timeout(3.0)
_LLM_CHAT_TIMEOUT = httpx.Timeout(connect=3.0, read=125.0, write=10.0, pool=5.0)


class TowerAgentError(Exception):
    """Fehler bei der Tower-Kommunikation.

    ``status_code`` ist gesetzt, wenn der Tower mit einem HTTP-Fehler
    geantwortet hat (sonst ``None``: nicht erreichbar / Timeout).
    """

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TowerAgent:
    """Proxy für Tower-Dienste (TTS-Fallback, STT-Fallback, PC-Steuerung).

    Args:
        tower_host: Host:Port des Tower-FastAPI-Servers
            (z.B. "127.0.0.1:12769" via SSH-Tunnel).
        tower_token: Phase 57.3 – Token für ``X-Saleria-Tower-Token``
            Header. Ohne Token werden Requests mit 401 abgelehnt.
        heartbeat_timeout: Timeout für Heartbeat-Checks in Sekunden.
    """

    HEADER_NAME = "X-Saleria-Tower-Token"

    def __init__(
        self,
        tower_host: str,
        tower_token: str | None = None,
        heartbeat_timeout: float = 3.0,
        sync_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._host = tower_host.rstrip("/")
        self._tower_token = tower_token
        self._heartbeat_timeout = heartbeat_timeout
        self._online = False
        # Nur für die synchronen LLM-Methoden (Tests injizieren MockTransport).
        self._sync_transport = sync_transport

    def _auth_headers(self) -> dict[str, str]:
        """Gibt den Auth-Header als Dict zurück (leer wenn kein Token)."""
        if self._tower_token:
            return {self.HEADER_NAME: self._tower_token}
        return {}

    @property
    def is_online(self) -> bool:
        """True wenn der Tower beim letzten Heartbeat erreichbar war."""
        return self._online

    @property
    def host(self) -> str:
        """Tower-Host:Port."""
        return self._host

    async def heartbeat(self) -> bool:
        """Prüft ob der Tower erreichbar ist.

        Returns:
            True wenn Tower antwortet, False sonst.
        """
        try:
            timeout = httpx.Timeout(
                connect=self._heartbeat_timeout, read=self._heartbeat_timeout
            )
            async with httpx.AsyncClient(
                timeout=timeout, headers=self._auth_headers()
            ) as client:
                r = await client.get(f"http://{self._host}/status")
                self._online = r.status_code == 200
        except Exception:
            self._online = False

        if self._online:
            logger.debug("Tower Heartbeat OK (%s)", self._host)
        else:
            logger.debug("Tower nicht erreichbar (%s)", self._host)
        return self._online

    async def tts(self, text: str, emotion: str | None = None) -> bytes:
        """XTTS v2 Synthese auf dem Tower.

        Args:
            text: Zu synthetisierender Text.
            emotion: Optionaler Emotions-Name.

        Returns:
            WAV-Bytes.

        Raises:
            TowerAgentError: Bei Verbindungs- oder Verarbeitungsfehlern.
        """
        payload = {"text": text}
        if emotion:
            payload["emotion"] = emotion

        try:
            async with httpx.AsyncClient(
                timeout=_DEFAULT_TIMEOUT, headers=self._auth_headers()
            ) as client:
                r = await client.post(
                    f"http://{self._host}/tts",
                    json=payload,
                )
                r.raise_for_status()
                logger.debug(
                    "Tower TTS: %d Zeichen → %d bytes WAV",
                    len(text),
                    len(r.content),
                )
                return r.content
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower TTS fehlgeschlagen: %s" % e) from e

    async def stt(self, audio_bytes: bytes) -> str:
        """FasterWhisper Transkription auf dem Tower.

        Args:
            audio_bytes: Audio-Daten (OGG/WAV).

        Returns:
            Transkribierter Text.

        Raises:
            TowerAgentError: Bei Verbindungs- oder Verarbeitungsfehlern.
        """
        try:
            async with httpx.AsyncClient(
                timeout=_DEFAULT_TIMEOUT, headers=self._auth_headers()
            ) as client:
                files = {"file": ("audio.ogg", audio_bytes, "audio/ogg")}
                r = await client.post(
                    f"http://{self._host}/stt",
                    files=files,
                )
                r.raise_for_status()
                text = str(r.json().get("text", ""))
                logger.debug("Tower STT: %d bytes → '%s'", len(audio_bytes), text[:60])
                return text
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower STT fehlgeschlagen: %s" % e) from e

    async def execute_action(
        self,
        action: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """WindowsActionController / Computer Use auf dem Tower.

        Args:
            action: Aktionsname (z.B. "press_key", "open_url").
            params: Aktionsparameter.

        Returns:
            Ergebnis-Dict vom Tower.

        Raises:
            TowerAgentError: Bei Verbindungs- oder Verarbeitungsfehlern.
        """
        payload: dict[str, Any] = {"action": action, "params": params or {}}
        try:
            async with httpx.AsyncClient(
                timeout=_DEFAULT_TIMEOUT, headers=self._auth_headers()
            ) as client:
                r = await client.post(
                    f"http://{self._host}/action",
                    json=payload,
                )
                r.raise_for_status()
                return cast(dict[str, Any], r.json())
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower Action fehlgeschlagen: %s" % e) from e

    async def get_monitors(self) -> dict[str, Any]:
        """Verfügbare Monitore vom Tower abfragen.

        Returns:
            Dict mit available, monitors, selected, monitorCount.

        Raises:
            TowerAgentError: Bei Verbindungsfehlern.
        """
        try:
            async with httpx.AsyncClient(
                timeout=_DEFAULT_TIMEOUT, headers=self._auth_headers()
            ) as client:
                r = await client.get(f"http://{self._host}/monitors")
                r.raise_for_status()
                return cast(dict[str, Any], r.json())
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower Monitor-Abfrage fehlgeschlagen: %s" % e) from e

    async def set_monitor(self, index: int) -> dict[str, Any]:
        """Monitor-Index auf dem Tower setzen.

        Args:
            index: Monitor-Index (1=primär, 2=zweiter, ...).

        Returns:
            Ergebnis-Dict mit selected.

        Raises:
            TowerAgentError: Bei Verbindungs- oder Validierungsfehlern.
        """
        try:
            async with httpx.AsyncClient(
                timeout=_DEFAULT_TIMEOUT, headers=self._auth_headers()
            ) as client:
                r = await client.post(
                    f"http://{self._host}/monitor",
                    json={"index": index},
                )
                r.raise_for_status()
                return cast(dict[str, Any], r.json())
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower Monitor-Setzen fehlgeschlagen: %s" % e) from e

    async def update_tower(self) -> dict[str, Any]:
        """Tower aktualisieren: git pull + pip install + Neustart.

        Returns:
            Ergebnis-Dict mit ``success`` und ``message``.

        Raises:
            TowerAgentError: Bei Verbindungs- oder Verarbeitungsfehlern.
        """
        try:
            timeout = httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0)
            async with httpx.AsyncClient(
                timeout=timeout, headers=self._auth_headers()
            ) as client:
                r = await client.post(f"http://{self._host}/system/update")
                r.raise_for_status()
                return cast(dict[str, Any], r.json())
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower Update fehlgeschlagen: %s" % e) from e

    async def screenshot(self) -> bytes:
        """Screenshot vom Tower-Desktop.

        Returns:
            PNG-Bytes.

        Raises:
            TowerAgentError: Bei Verbindungs- oder Verarbeitungsfehlern.
        """
        try:
            async with httpx.AsyncClient(
                timeout=_DEFAULT_TIMEOUT, headers=self._auth_headers()
            ) as client:
                r = await client.get(f"http://{self._host}/screenshot")
                r.raise_for_status()
                return r.content
        except httpx.HTTPError as e:
            raise TowerAgentError("Tower Screenshot fehlgeschlagen: %s" % e) from e

    # ------------------------------------------------------------------
    # B3 (a2) #1881 T2: Tower-LLM – SYNCHRON, weil LLMClient synchron ist
    # und im Executor-Thread läuft (kein Event-Loop-Zugriff nötig).
    # ------------------------------------------------------------------

    def _sync_request(
        self,
        method: str,
        path: str,
        timeout: httpx.Timeout,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            with httpx.Client(
                timeout=timeout,
                headers=self._auth_headers(),
                transport=self._sync_transport,
            ) as client:
                r = client.request(method, f"http://{self._host}{path}", json=json_body)
                r.raise_for_status()
                data = r.json()
        except httpx.HTTPStatusError as e:
            raise TowerAgentError(
                "Tower %s: HTTP %d" % (path, e.response.status_code),
                status_code=e.response.status_code,
            ) from e
        except httpx.HTTPError as e:
            raise TowerAgentError(
                "Tower %s nicht erreichbar: %s" % (path, type(e).__name__)
            ) from e
        except ValueError as e:
            raise TowerAgentError("Tower %s: ungültige Antwort" % path) from e
        if not isinstance(data, dict):
            raise TowerAgentError("Tower %s: ungültige Antwort" % path)
        return data

    def llm_models(self) -> dict[str, Any]:
        """``GET /llm/models``: ``{"chat_model": str, "models": [str, ...]}``.

        Raises:
            TowerAgentError: Tower nicht erreichbar oder HTTP-Fehler.
        """
        return self._sync_request("GET", "/llm/models", _LLM_PROBE_TIMEOUT)

    def llm_chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``POST /llm/chat``: ``{"content": str, "model": str, "eval_count": ...}``.

        Raises:
            TowerAgentError: Tower nicht erreichbar oder HTTP-Fehler
                (403 fremdes Modell, 429 belegt, 504 Timeout …).
        """
        body: dict[str, Any] = {"model": model, "messages": messages}
        if options:
            body["options"] = options
        return self._sync_request("POST", "/llm/chat", _LLM_CHAT_TIMEOUT, body)
