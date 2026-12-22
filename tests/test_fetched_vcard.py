"""Tests für FetchedVCard (F16, #1790)."""

from __future__ import annotations

import dataclasses

import pytest

from elder_berry.tools.fetched_vcard import FetchedVCard


def test_fields_and_frozen():
    f = FetchedVCard(href="/a.vcf", etag='"e1"', text="BEGIN:VCARD")
    assert (f.href, f.etag) == ("/a.vcf", '"e1"')
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.etag = '"e2"'  # type: ignore[misc]
