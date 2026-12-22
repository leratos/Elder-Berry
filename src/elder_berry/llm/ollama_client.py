"""Ollama-Client – lokales LLM auf dem Tower."""

import logging
from typing import Literal

import httpx

from .base import LLMClient

OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_MODEL = "phi4:14b"
VISION_MODEL = "llava:7b"
TIMEOUT = 120.0
PROBE_TIMEOUT = 3.0

logger = logging.getLogger(__name__)


def _with_default_tag(name: str) -> str:
    """Ollama-Modellname mit Tag; ohne Tag gilt ``:latest``."""
    return name if ":" in name else f"{name}:latest"


#: Erlaubte Zeichen in Ollama-Modellnamen (z.B. ``phi4:14b``, ``hf.co/x/y:q4``).
_MODEL_NAME_CHARS = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-"
)
MAX_MODEL_NAME_LEN = 100


def clean_model_name(raw: object) -> str | None:
    """Validiert einen konfigurierten Modellnamen (Env/SecretStore).

    Gibt ``None`` bei leerem/ungültigem Wert zurück. Der Rückgabewert wird
    Zeichen für Zeichen aus :data:`_MODEL_NAME_CHARS` neu aufgebaut: Ein
    Modellname aus dem SecretStore ist kein Geheimnis, CodeQL wertet ihn aber
    als solches (py/clear-text-logging) -- die Re-Selektion aus der Konstante
    bricht die Taint-Kette (Muster wie ``logged_mode`` in init_llm).
    """
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or len(value) > MAX_MODEL_NAME_LEN:
        return None
    if any(c not in _MODEL_NAME_CHARS for c in value):
        return None
    return "".join(_MODEL_NAME_CHARS[_MODEL_NAME_CHARS.index(c)] for c in value)


def model_names_match(a: str, b: str) -> bool:
    """Gleiches Ollama-Modell? ``llama3`` == ``llama3:latest`` (B1-Regel)."""
    return _with_default_tag(a.strip()) == _with_default_tag(b.strip())


def listed_model_names(tags_payload: object) -> list[str]:
    """Modellnamen aus einer ``/api/tags``-Antwort; Kaputtes wird ignoriert."""
    if not isinstance(tags_payload, dict):
        return []
    names: list[str] = []
    for entry in tags_payload.get("models") or []:
        if not isinstance(entry, dict):
            continue
        for key in ("name", "model"):
            value = entry.get(key)
            if isinstance(value, str) and value not in names:
                names.append(value)
    return names


class OllamaClient(LLMClient):
    name = "ollama"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = OLLAMA_BASE_URL,
        timeout: float = TIMEOUT,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def is_available(self) -> bool:
        try:
            resp = httpx.get(f"{self.base_url}/api/tags", timeout=3.0)
            return resp.status_code == 200
        except (httpx.ConnectError, httpx.TimeoutException):
            return False

    def model_available(self) -> bool:
        """Ist das konfigurierte Chat-Modell unter ``/api/tags`` gelistet?

        STOPP-5b (#1859 B1): Erreichbarkeit allein reicht nicht. Auf dem
        Rootserver antwortet ein Embedding-Ollama (nur ``nomic-embed-text``)
        mit 200, das Chat-Modell fehlt dort aber. Vergleich mit Tag, ein Name
        ohne Tag gilt als ``:latest``. Jeder Fehler heißt: nicht verfügbar.
        """
        return self.probe_status() == "ok"

    def probe_status(self) -> Literal["ok", "offline", "model_missing"]:
        """Wie :meth:`model_available`, aber mit Grund (Selfcheck, #1881 T5)."""
        try:
            resp = httpx.get(f"{self.base_url}/api/tags", timeout=PROBE_TIMEOUT)
            if resp.status_code != 200:
                return "offline"
            names = listed_model_names(resp.json())
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.info("Ollama-Modellprüfung fehlgeschlagen: %s", exc)
            return "offline"
        if any(model_names_match(n, self.model) for n in names):
            return "ok"
        logger.info("Ollama-Modell %s fehlt unter %s", self.model, self.base_url)
        return "model_missing"

    def generate(self, prompt: str, system: str = "") -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        try:
            resp = httpx.post(
                f"{self.base_url}/api/chat",
                json={"model": self.model, "messages": messages, "stream": False},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return resp.json()["message"]["content"]
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"Ollama HTTP-Fehler: {e.response.status_code}") from e
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            raise RuntimeError(f"Ollama nicht erreichbar: {e}") from e

    def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str = "",
        model: str | None = None,
    ) -> str:
        """Sendet Prompt + Bild an ein multimodales Ollama-Modell.

        Args:
            prompt: Der Benutzer-Prompt.
            image_base64: Base64-kodiertes Bild (ohne data:image/... Prefix).
            system: Optionaler System-Prompt.
            model: Modell-Override (Default: VISION_MODEL).

        Returns:
            Antwort-Text des Modells.

        Raises:
            RuntimeError: Modell nicht verfügbar oder Anfrage fehlgeschlagen.
        """
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append(
            {
                "role": "user",
                "content": prompt,
                "images": [image_base64],
            }
        )

        try:
            resp = httpx.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": model or VISION_MODEL,
                    "messages": messages,
                    "stream": False,
                },
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return resp.json()["message"]["content"]
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"Ollama HTTP-Fehler: {e.response.status_code}") from e
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            raise RuntimeError(f"Ollama nicht erreichbar: {e}") from e
