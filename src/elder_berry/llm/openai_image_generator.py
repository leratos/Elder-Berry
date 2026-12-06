"""OpenAIImageGenerator -- direkte OpenAI Image API, gepuffert (Phase 111, E5).

Kandidat fuer den Probelauf am Rahmen-Pi (elder-berry#1767), neben der
bestehenden OpenRouter-Anbindung. Welcher Anbieter fuer Silvester laeuft,
entscheidet Lera nach dem Probelauf; pro Rahmen ist genau einer konfiguriert,
ohne automatische Weiterleitung an einen zweiten.

Request: ``POST https://api.openai.com/v1/images/edits`` als Multipart mit
``model``, ``prompt``, ``quality``, ``size``, ``output_format=png``, ``n=1``
und den Referenzfotos als ``image[]``. Kein Streaming (O2 entfaellt nach
#1764), die Antwort ist das vollstaendige Bild als ``data[0].b64_json``.
Gleiche Parameter wie die fuenf direkten Messlaeufe aus #1763/#1764
(gpt-image-2.6-flare, low, 1536x864; dort mit ``stream=true``).

Statuszuordnung (an Ae1 angelehnt, Fehlercodes laut OpenAI-Doku, NICHT
live gegen jeden Fall geprueft):

* 200 + ``data[0].b64_json``                         -> OK
* 200 ohne Bild                                      -> ERROR
* 402, 429/400 mit ``insufficient_quota`` oder
  ``billing_hard_limit_reached``                     -> CREDIT_EXHAUSTED
* 400 mit ``moderation_blocked`` oder
  ``content_policy_violation``                       -> REFUSED
* alles andere (401, 403, 404, 413, sonstige 429, 5xx) -> ERROR
* Client-Timeout                                     -> TIMEOUT

OpenAI meldet keine Kosten in USD, nur Tokenzahlen; ``cost_usd`` bleibt
``None``, die Tokens stehen in der Logzeile.

Log-Disziplin wie beim OpenRouter-Generator (Ae2): nie Request/Response-
Body, nie Schluessel, nie Bilddaten. Fehlertexte werden gekuerzt und
bereinigt (OpenAI nennt bei 401 einen maskierten Schluessel im Text).
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

import httpx

from elder_berry.core.http_defaults import with_user_agent
from elder_berry.llm.image_generator import (
    ImageGenerator,
    ImageRequest,
    ImageResult,
    ImageStatus,
)

logger = logging.getLogger(__name__)

OPENAI_EDITS_URL = "https://api.openai.com/v1/images/edits"
DEFAULT_MODEL = "gpt-image-2.6-flare"
DEFAULT_SIZE = "1536x864"
DEFAULT_TIMEOUT_S = 90.0
DEFAULT_CONNECT_TIMEOUT_S = 10.0

CREDIT_CODES = frozenset({"insufficient_quota", "billing_hard_limit_reached"})
REFUSAL_CODES = frozenset({"moderation_blocked", "content_policy_violation"})

_MAX_DETAIL_CHARS = 200
_SIZE_RE = re.compile(r"^\d{3,4}x\d{3,4}$")
_KEY_RE = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_*\-]{3,}")
_IMAGE_MARKERS = ("data:image", "base64,")
_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def sanitize_detail(text: str, secret: str) -> str:
    """Fehlertext ohne Bilddaten und ohne (auch maskierte) Schluessel."""
    lowered = text.lower()
    if any(marker in lowered for marker in _IMAGE_MARKERS):
        return "<entfernt: enthielt Bilddaten>"
    if secret and secret in text:
        text = text.replace(secret, "<schluessel>")
    text = _KEY_RE.sub("<schluessel>", text)
    if len(text) > _MAX_DETAIL_CHARS:
        return text[:_MAX_DETAIL_CHARS] + "..."
    return text


def _error_fields(body: object) -> tuple[str | None, str | None, str | None]:
    """``error.code``, ``error.type`` und ``error.message``."""
    if not isinstance(body, Mapping):
        return None, None, None
    error = body.get("error")
    if not isinstance(error, Mapping):
        return None, None, None
    code, kind, message = error.get("code"), error.get("type"), error.get("message")
    return (
        None if code is None else str(code),
        None if kind is None else str(kind),
        message if isinstance(message, str) else None,
    )


def _tokens(body: Mapping[str, Any]) -> str:
    usage = body.get("usage")
    if not isinstance(usage, Mapping):
        return "-"
    parts = []
    for key in ("input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            parts.append(f"{key.split('_')[0]}={value}")
    return " ".join(parts) or "-"


class OpenAIImageGenerator(ImageGenerator):
    """:class:`ImageGenerator` gegen ``POST /v1/images/edits`` (ohne Streaming).

    Args:
        api_key: OpenAI-Schluessel des Rahmens (per DI, nie geloggt).
        model: Default ``gpt-image-2.6-flare``.
        quality: ``low|medium|high|auto``.
        size: ``BREITExHOEHE``, Default ``1536x864`` (16:9).
        timeout_s: Read-Timeout (Default 90 s). Keine Wanduhr-Grenze -- die
            setzt der aufrufende Portrait-Modus durch.
        client: httpx-Client per DI (Tests: ``httpx.MockTransport``).
        url: Endpoint, Default :data:`OPENAI_EDITS_URL`.
    """

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        quality: str = "low",
        size: str = DEFAULT_SIZE,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        client: httpx.Client | None = None,
        url: str = OPENAI_EDITS_URL,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("api_key darf nicht leer sein.")
        if not model.strip():
            raise ValueError("model darf nicht leer sein.")
        if not _SIZE_RE.match(size):
            raise ValueError(f"size muss BREITExHOEHE sein (war: {size!r})")
        if timeout_s <= 0:
            raise ValueError("timeout_s muss > 0 sein.")
        self._api_key = api_key.strip()
        self._model = model.strip()
        self._quality = quality
        self._size = size
        self._timeout = httpx.Timeout(
            timeout_s, connect=min(DEFAULT_CONNECT_TIMEOUT_S, timeout_s)
        )
        self._owns_client = client is None
        self._client = client if client is not None else httpx.Client()
        self._url = url

    def __repr__(self) -> str:  # Schluessel nie im repr
        return (
            f"OpenAIImageGenerator(model={self._model!r}, quality={self._quality!r}, "
            f"size={self._size!r})"
        )

    def close(self) -> None:
        """Schliesst den httpx-Client, sofern er hier erzeugt wurde."""
        if self._owns_client:
            self._client.close()

    def build_form(self, request: ImageRequest) -> dict[str, str]:
        """Textfelder des Multipart-Requests (oeffentlich fuer Tests)."""
        return {
            "model": self._model,
            "prompt": request.prompt,
            "quality": self._quality,
            "size": self._size,
            "output_format": "png",
            "n": "1",
        }

    def generate(self, request: ImageRequest) -> ImageResult:
        if not request.input_images:
            # Ohne Referenzfoto waere es keine Bearbeitung; der Portrait-Modus
            # sendet immer genau ein Foto. Programmierfehler, kein API-Aufruf.
            raise ValueError(
                "OpenAIImageGenerator braucht mindestens ein Referenzbild."
            )
        extension = _EXTENSIONS.get(request.input_media_type, "jpg")
        files = [
            ("image[]", (f"referenz_{i}.{extension}", image, request.input_media_type))
            for i, image in enumerate(request.input_images)
        ]
        headers = with_user_agent({"Authorization": f"Bearer {self._api_key}"})
        start = time.monotonic()
        tokens = "-"
        try:
            response = self._client.post(
                self._url,
                data=self.build_form(request),
                files=files,
                headers=headers,
                timeout=self._timeout,
            )
        except httpx.TimeoutException as exc:
            result = ImageResult(
                status=ImageStatus.TIMEOUT,
                duration_s=time.monotonic() - start,
                detail=type(exc).__name__,
            )
        except httpx.HTTPError as exc:
            result = ImageResult(
                status=ImageStatus.ERROR,
                duration_s=time.monotonic() - start,
                detail=type(exc).__name__,
            )
        else:
            result, tokens = self._classify(response, time.monotonic() - start)
        finally:
            files.clear()  # Referenzfotos nicht laenger halten
        self._log_result(result, tokens)
        return result

    def _classify(
        self, response: httpx.Response, duration_s: float
    ) -> tuple[ImageResult, str]:
        status_code = response.status_code
        try:
            body: object = response.json()
        except ValueError:
            body = None
        code, kind, message = _error_fields(body)
        detail = None if message is None else sanitize_detail(message, self._api_key)
        tokens = _tokens(body) if isinstance(body, Mapping) else "-"

        def make(status: ImageStatus, **kwargs: Any) -> ImageResult:
            return ImageResult(
                status=status,
                duration_s=duration_s,
                http_status=status_code,
                error_code=code or kind,
                detail=kwargs.pop("detail", detail),
                **kwargs,
            )

        if status_code == 402 or code in CREDIT_CODES:
            return make(ImageStatus.CREDIT_EXHAUSTED), tokens
        if status_code == 400 and code in REFUSAL_CODES:
            return make(ImageStatus.REFUSED), tokens
        if status_code != 200:
            return make(ImageStatus.ERROR), tokens
        if not isinstance(body, Mapping):
            return make(ImageStatus.ERROR, detail="200 ohne JSON-Objekt"), tokens
        data = body.get("data")
        first = data[0] if isinstance(data, list) and data else None
        b64 = first.get("b64_json") if isinstance(first, Mapping) else None
        if not isinstance(b64, str) or not b64:
            return make(ImageStatus.ERROR, detail="200 ohne Bild"), tokens
        try:
            image = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            return make(ImageStatus.ERROR, detail="b64_json ungueltig"), tokens
        return (
            make(
                ImageStatus.OK, image_bytes=image, media_type="image/png", detail=None
            ),
            tokens,
        )

    def _log_result(self, result: ImageResult, tokens: str) -> None:
        level = logging.INFO if result.status is ImageStatus.OK else logging.WARNING
        logger.log(
            level,
            "OpenAI Image API: status=%s http=%s code=%s dauer=%.1fs tokens=%s "
            "modell=%s detail=%s",
            result.status.value,
            result.http_status,
            result.error_code,
            result.duration_s,
            tokens,
            self._model,
            result.detail if result.status is not ImageStatus.OK else "-",
        )
