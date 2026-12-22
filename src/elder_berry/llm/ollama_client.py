"""Ollama-Client – lokales LLM auf dem Tower."""

import logging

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
        try:
            resp = httpx.get(f"{self.base_url}/api/tags", timeout=PROBE_TIMEOUT)
            if resp.status_code != 200:
                return False
            models = resp.json().get("models") or []
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.info("Ollama-Modellprüfung fehlgeschlagen: %s", exc)
            return False
        wanted = _with_default_tag(self.model)
        for entry in models:
            if not isinstance(entry, dict):
                continue
            for key in ("name", "model"):
                value = entry.get(key)
                if isinstance(value, str) and _with_default_tag(value) == wanted:
                    return True
        logger.info("Ollama-Modell %s fehlt unter %s", self.model, self.base_url)
        return False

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
