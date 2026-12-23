"""Leere Telefon- und E-Mail-Einträge (F20 E7, K-f aus elder-berry#1944)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from elder_berry.tools.contact_store import ContactStore


@pytest.fixture
def store(tmp_path: Path):
    s = ContactStore(tmp_path / "contacts.db")
    yield s
    s.close()


CASES = [("phones", "number", "phone", "Telefon", "0170 1"), ("emails", "email", "email", "Email", "a@b.de")]


@pytest.mark.parametrize(("field", "key", "prop", "label", "value"), CASES)
def test_only_empty_entry_is_hidden(store, field, key, prop, label, value) -> None:
    raw = json.dumps([{"type": "home", key: " "}])
    c = store.add("u", "Lisa", **{field: raw})
    assert label not in c.format_detail() and getattr(c, prop) == ""
    assert getattr(c, field) == raw


@pytest.mark.parametrize(("field", "key", "prop", "label", "value"), CASES)
def test_empty_before_real_entry(store, field, key, prop, label, value) -> None:
    raw = json.dumps([{"type": "home", key: ""}, {"type": "work", key: value}])
    c = store.add("u", "Lisa", **{field: raw})
    assert f"  {label}: {value}" in c.format_detail().splitlines()
    assert getattr(c, prop) == value and getattr(c, field) == raw


@pytest.mark.parametrize(("field", "key", "prop", "label", "value"), CASES)
def test_two_real_entries_keep_their_labels(store, field, key, prop, label, value) -> None:
    raw = json.dumps([{"type": "home", key: value}, {"type": "x", key: ""}, {"type": "work", key: "z"}])
    c = store.add("u", "Lisa", **{field: raw})
    detail = c.format_detail()
    assert f"{label} (Privat): {value}" in detail and f"{label} (Arbeit): z" in detail
    assert detail.count(label) == 2
