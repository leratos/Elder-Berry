"""Tests für ContactChange (F16, #1790)."""

from __future__ import annotations

import dataclasses

import pytest

from elder_berry.tools.contact_change import (
    FIELD_KINDS,
    FORMALITY_FOERMLICH,
    FORMALITY_LOCKER,
    LOCAL_FIELDS,
    ContactChange,
)


@pytest.mark.parametrize(
    ("change", "label"),
    [
        (ContactChange("address", "x"), "Adresse"),
        (ContactChange("address", "x", "work"), "Arbeitsadresse"),
        (ContactChange("phone", "1", "cell"), "Handynummer"),
        (ContactChange("phone", "1", "home"), "Festnetznummer"),
        (ContactChange("email", "a@b.de", "home", add=True), "zusätzliche private E-Mail"),
        (ContactChange("birthday", "1.1.2000"), "Geburtstag"),
        (ContactChange("note", "x"), "Notiz"),
        (ContactChange("role", "x"), "Rolle"),
        (ContactChange("formality", "du"), "Anrede"),
    ],
)
def test_label(change, label):
    assert change.label == label


@pytest.mark.parametrize(
    ("change", "key"),
    [
        (ContactChange("note", "x"), "note"),
        (ContactChange("address", "x", "home"), "address:home"),
        (ContactChange("phone", "1", "cell", add=True), "+phone:cell"),
    ],
)
def test_command_key(change, key):
    assert change.as_command_key() == key


def test_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        ContactChange("note", "x").value = "y"  # type: ignore[misc]


def test_constants_are_consistent():
    assert LOCAL_FIELDS <= set(FIELD_KINDS)
    assert not FORMALITY_FOERMLICH & FORMALITY_LOCKER
    assert {"sie", "du"} <= FORMALITY_FOERMLICH | FORMALITY_LOCKER
