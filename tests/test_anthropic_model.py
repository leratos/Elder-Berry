"""Tests fuer llm/anthropic_model.py -- zentrale Modellaufloesung (Journal elder-berry#1503, E1)."""

from __future__ import annotations

import logging

from elder_berry.llm.anthropic_model import (
    ANTHROPIC_MODEL_ENV,
    COMPUTER_USE_MODEL,
    DEFAULT_ANTHROPIC_MODEL,
    SOURCE_ARGUMENT,
    SOURCE_DEFAULT,
    SOURCE_ENV,
    resolve_anthropic_model,
    resolve_anthropic_model_with_source,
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


class TestE3Guard:
    def _warnings(self, caplog):
        return [
            r.getMessage()
            for r in caplog.records
            if r.name == _LOGGER and r.levelno == logging.WARNING
        ]

    def test_warns_once_for_5x(self, caplog, monkeypatch):
        caplog.set_level(logging.INFO, logger=_LOGGER)
        monkeypatch.setenv(ANTHROPIC_MODEL_ENV, "claude-opus-5-5")
        resolve_anthropic_model()
        resolve_anthropic_model()
        resolve_anthropic_model("claude-opus-5-5")  # andere Quelle, gleiches Modell
        assert self._warnings(caplog) == [
            "claude-opus-5-5 ist erst mit E3 unterstuetzt (tool_call/Thinking)"
        ]

    def test_warns_for_bare_5_ids(self, caplog):
        caplog.set_level(logging.INFO, logger=_LOGGER)
        resolve_anthropic_model("claude-sonnet-5")
        resolve_anthropic_model("claude-opus-5")
        assert len(self._warnings(caplog)) == 2

    def test_does_not_block(self):
        assert resolve_anthropic_model("claude-sonnet-5-5") == "claude-sonnet-5-5"
