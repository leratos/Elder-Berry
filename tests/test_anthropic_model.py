"""Tests fuer llm/anthropic_model.py -- zentrale Modellaufloesung (Journal elder-berry#1503/#1506)."""

from __future__ import annotations

import logging

import pytest

from elder_berry.llm.anthropic_model import (
    ANTHROPIC_MODEL_ENV,
    COMPUTER_USE_MODEL,
    DEFAULT_ANTHROPIC_MODEL,
    SOURCE_ARGUMENT,
    SOURCE_DEFAULT,
    SOURCE_ENV,
    build_output_config,
    resolve_anthropic_model,
    resolve_anthropic_model_with_source,
    supports_effort,
)

_LOGGER = "elder_berry.llm.anthropic_model"


class TestResolutionOrder:
    def test_default_without_argument_and_env(self):
        assert resolve_anthropic_model_with_source() == (
            DEFAULT_ANTHROPIC_MODEL,
            SOURCE_DEFAULT,
        )

    def test_env_beats_default(self, monkeypatch):
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "claude-opus-4-6")
        assert resolve_anthropic_model_with_source() == ("claude-opus-4-6", SOURCE_ENV)

    def test_argument_beats_env(self, monkeypatch):
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "claude-opus-4-6")
        assert resolve_anthropic_model_with_source("claude-haiku-4-5") == (
            "claude-haiku-4-5",
            SOURCE_ARGUMENT,
        )

    def test_empty_env_counts_as_unset(self, monkeypatch):
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "   ")
        assert resolve_anthropic_model() == DEFAULT_ANTHROPIC_MODEL

    def test_empty_argument_counts_as_unset(self, monkeypatch):
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "claude-opus-4-6")
        assert resolve_anthropic_model("") == "claude-opus-4-6"

    def test_values_are_stripped(self, monkeypatch):
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, " claude-opus-4-6\n")
        assert resolve_anthropic_model() == "claude-opus-4-6"

    def test_computer_use_model_is_pinned_4x(self):
        # Bis E4 (#1505) muss CU auf einem Modell mit computer_20251124 bleiben.
        assert COMPUTER_USE_MODEL == "claude-sonnet-4-6"


class TestLogging:
    def test_info_logged_once_per_combination(self, caplog):
        caplog.set_level(logging.INFO, logger=_LOGGER)
        resolve_anthropic_model()
        resolve_anthropic_model()
        lines = [r.getMessage() for r in caplog.records if r.name == _LOGGER]
        assert lines == [
            f"Anthropic-Modell: {DEFAULT_ANTHROPIC_MODEL} (Quelle: default)"
        ]

    def test_new_combination_logged_again(self, caplog, monkeypatch):
        caplog.set_level(logging.INFO, logger=_LOGGER)
        resolve_anthropic_model()
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "claude-opus-4-6")
        resolve_anthropic_model()
        resolve_anthropic_model("claude-opus-4-6")
        lines = [r.getMessage() for r in caplog.records if r.name == _LOGGER]
        assert lines == [
            f"Anthropic-Modell: {DEFAULT_ANTHROPIC_MODEL} (Quelle: default)",
            "Anthropic-Modell: claude-opus-4-6 (Quelle: env)",
            "Anthropic-Modell: claude-opus-4-6 (Quelle: argument)",
        ]

    def test_no_warning_for_4x(self, caplog):
        caplog.set_level(logging.INFO, logger=_LOGGER)
        resolve_anthropic_model("claude-sonnet-4-6")
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


class TestE3Values:
    """E3 (Journal elder-berry#1506): Default 5.5, Guard entfernt, Werte zentral."""

    def test_default_is_sonnet_5_5(self):
        assert DEFAULT_ANTHROPIC_MODEL == "claude-sonnet-5-5"
        assert resolve_anthropic_model() == "claude-sonnet-5-5"

    def test_no_warning_for_5x_anymore(self, caplog, monkeypatch):
        caplog.set_level(logging.INFO, logger=_LOGGER)
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "claude-opus-5-5")
        assert resolve_anthropic_model() == "claude-opus-5-5"
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_effort_and_max_tokens_constants(self):
        from elder_berry.llm import anthropic_model as m

        assert m.EFFORT_DEFAULT == "low"
        assert m.EFFORT_CLAUDE_AGENT == "medium"
        assert m.MAX_TOKENS_GENERATE == 8192
        assert m.MAX_TOKENS_TOOL_CALL == 4096
        assert m.MAX_TOKENS_DESCRIBE_IMAGE == 4096
        assert m.MAX_TOKENS_CLAUDE_AGENT == 4096


class TestSupportsEffort:
    """Codex-Befund PR #420: effort nur fuer Modelle, die ihn akzeptieren."""

    @pytest.mark.parametrize(
        "model",
        [
            "claude-sonnet-5-5",
            "claude-opus-5-5",
            "claude-haiku-5-5",
            "claude-sonnet-5",
            "claude-opus-5",
            "claude-fable-5-2",
            "claude-sonnet-4-6",
            "claude-opus-4-8",
            "claude-opus-4-7",
            "claude-opus-4-6",
            "claude-opus-4-5",
            "claude-opus-4-5-20251101",
            "irgendein-kuenftiges-modell",
        ],
    )
    def test_supported(self, model):
        assert supports_effort(model) is True

    @pytest.mark.parametrize(
        "model",
        [
            "claude-haiku-4-5",
            "claude-haiku-4-5-20251001",
            "claude-sonnet-4-5",
            "claude-sonnet-4-5-20250929",
            "claude-opus-4-1",
            "claude-opus-4-1-20250805",
            "claude-opus-4-0",
            "claude-opus-4-20250514",
            "claude-sonnet-4-0",
            "claude-sonnet-4-20250514",
            "claude-3-5-haiku-20241022",
            "claude-3-7-sonnet-latest",
        ],
    )
    def test_not_supported(self, model):
        assert supports_effort(model) is False


class TestBuildOutputConfig:
    def test_effort_only(self):
        assert build_output_config("claude-sonnet-5-5", "low") == {"effort": "low"}

    def test_none_when_empty(self):
        assert build_output_config("claude-haiku-4-5", "low") is None

    def test_format_without_effort_for_old_model(self):
        fmt = {"type": "json_schema", "schema": {}}
        assert build_output_config("claude-haiku-4-5", "low", fmt) == {"format": fmt}

    def test_effort_and_format(self):
        fmt = {"type": "json_schema", "schema": {}}
        assert build_output_config("claude-opus-5-5", "medium", fmt) == {
            "effort": "medium",
            "format": fmt,
        }
