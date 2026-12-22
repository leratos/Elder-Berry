"""Tests für PatchPlan (F16, #1790)."""

from __future__ import annotations

from elder_berry.tools.patch_plan import PatchPlan


def test_unchanged_when_before_equals_after():
    assert PatchPlan("Adresse", "A", "A").unchanged
    assert not PatchPlan("Adresse", "A", "B").unchanged


def test_new_vcard_defaults_empty_for_local_plans():
    assert PatchPlan("Notiz", "(keine)", "x").new_vcard == ""
