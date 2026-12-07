"""Tests fuer OpenAIImageGenerator (Phase 111, E5): Multipart, Kategorien, Log-Disziplin."""

from __future__ import annotations

import base64
import logging

import httpx
import pytest

from elder_berry.llm.image_generator import ImageRequest, ImageStatus
from elder_berry.llm.openai_image_generator import (
    OPENAI_EDITS_URL,
    OpenAIImageGenerator,
    sanitize_detail,
)

KEY = "sk-proj-TESTKEY1234567890abcdef"
PHOTO = b"\xff\xd8\xff\xe0GAESTEFOTO"
PNG = b"\x89PNG\r\n\x1a\nPORTRAET"


def _generator(handler, **kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAIImageGenerator(KEY, client=client, **kwargs)


def _request():
    return ImageRequest("Ein Gemaelde. Landscape format 16:9.", (PHOTO,))


def _ok_body():
    return {
        "created": 1,
        "data": [{"b64_json": base64.b64encode(PNG).decode()}],
        "usage": {"input_tokens": 751, "output_tokens": 504},
    }


def test_request_is_multipart_edits_with_expected_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["ua"] = request.headers.get("user-agent", "")
        seen["ctype"] = request.headers["content-type"]
        seen["body"] = request.read()
        return httpx.Response(200, json=_ok_body())

    result = _generator(handler).generate(_request())
    assert result.ok and result.image_bytes == PNG
    assert seen["url"] == OPENAI_EDITS_URL
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["ctype"].startswith("multipart/form-data")
    assert seen["ua"]
    body = seen["body"]
    for field, value in (
        (b"model", b"gpt-image-2.6-flare"),
        (b"quality", b"low"),
        (b"size", b"1536x864"),
        (b"output_format", b"png"),
        (b"n", b"1"),
    ):
        assert b'name="' + field + b'"' in body
        assert value in body
    assert b'name="image[]"' in body and PHOTO in body
    assert b"stream" not in body  # gepuffert, kein Teilbild (O2 entfaellt)
    assert result.cost_usd is None


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (402, None, ImageStatus.CREDIT_EXHAUSTED),
        (429, "insufficient_quota", ImageStatus.CREDIT_EXHAUSTED),
        (400, "billing_hard_limit_reached", ImageStatus.CREDIT_EXHAUSTED),
        (400, "moderation_blocked", ImageStatus.REFUSED),
        (400, "invalid_value", ImageStatus.ERROR),
        (401, "invalid_api_key", ImageStatus.ERROR),
        (429, "rate_limit_exceeded", ImageStatus.ERROR),
        (500, None, ImageStatus.ERROR),
        (503, None, ImageStatus.ERROR),
    ],
)
def test_status_mapping(status, code, expected):
    body = {"error": {"message": "nope", "type": "x", "code": code}}
    result = _generator(lambda _r: httpx.Response(status, json=body)).generate(
        _request()
    )
    assert result.status is expected
    assert result.http_status == status


@pytest.mark.parametrize(
    "body",
    [
        {"data": []},
        {"data": [{"url": "https://x"}]},
        {"data": [{"b64_json": "%%%"}]},
        ["x"],
    ],
)
def test_200_without_usable_image_is_error(body):
    result = _generator(lambda _r: httpx.Response(200, json=body)).generate(_request())
    assert result.status is ImageStatus.ERROR


def test_timeout_and_connection_error():
    def timeout(_r):
        raise httpx.ReadTimeout("zu langsam")

    def offline(_r):
        raise httpx.ConnectError("kein Netz")

    assert _generator(timeout).generate(_request()).status is ImageStatus.TIMEOUT
    assert _generator(offline).generate(_request()).status is ImageStatus.ERROR


def test_logs_never_contain_key_or_image_data(caplog):
    body = {
        "error": {
            "message": f"Incorrect API key provided: {KEY[:8]}****cdef. data:image/png;base64,AAAA",
            "code": "invalid_api_key",
        }
    }
    with caplog.at_level(logging.DEBUG):
        _generator(lambda _r: httpx.Response(401, json=body)).generate(_request())
        _generator(lambda _r: httpx.Response(200, json=_ok_body())).generate(_request())
    text = caplog.text
    for forbidden in (
        KEY,
        "sk-proj",
        "base64,",
        "data:image",
        "GAESTEFOTO",
        "PORTRAET",
    ):
        assert forbidden not in text


def test_sanitize_detail_masks_keys_and_shortens():
    assert "<schluessel>" in sanitize_detail("bad key sk-proj-abc****wxyz given", "x")
    assert sanitize_detail("a" * 500, "x").endswith("...")
    assert sanitize_detail("task-runner ok", "x") == "task-runner ok"


def test_repr_hides_key_and_validation():
    assert KEY not in repr(OpenAIImageGenerator(KEY))
    with pytest.raises(ValueError):
        OpenAIImageGenerator(" ")
    with pytest.raises(ValueError):
        OpenAIImageGenerator(KEY, size="gross")
    with pytest.raises(ValueError):
        _generator(lambda _r: httpx.Response(200)).generate(ImageRequest("p"))
