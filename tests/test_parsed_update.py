"""Tests für ParsedUpdate (F16, #1790)."""

from __future__ import annotations

import dataclasses

import pytest

from elder_berry.tools.contact_change import ContactChange
from elder_berry.tools.parsed_update import ParsedUpdate


def test_defaults_mean_nothing_parsed():
    p = ParsedUpdate()
    assert (p.contact_id, p.names, p.change, p.problem) == (None, (), None, "")


def test_holds_change_and_names():
    change = ContactChange("note", "x")
    p = ParsedUpdate(names=("Lisa", "Lisas"), change=change)
    assert p.names[0] == "Lisa" and p.change is change


def test_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        ParsedUpdate().problem = "x"  # type: ignore[misc]
