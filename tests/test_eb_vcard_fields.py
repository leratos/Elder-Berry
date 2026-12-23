"""Tests für EbVCardFields (F19 E1/E3, elder-berry#1936)."""

from __future__ import annotations

import pytest

vobject = pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.tools.eb_vcard_fields import EbVCardFields  # noqa: E402


def _card(*lines: str):
    return vobject.readOne(
        "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", "FN:X", *lines, "END:VCARD", ""])
    )


@pytest.mark.parametrize(
    ("lines", "role", "note", "marker"),
    [
        ((), "", "", False),
        (("NOTE:",), "", "", False),
        (("NOTE:[Rolle: A] Text",), "A", "Text", True),
        (("NOTE:[Rolle: A]\\nText",), "A", "Text", True),
        (("NOTE:[Rolle: A]\\n\\n Text ",), "A", "\n Text ", True),
        (("NOTE:[Rolle: A]",), "A", "", True),
        (("NOTE:Plan [Rolle: A] B",), "", "Plan [Rolle: A] B", False),
        (("NOTE:Rolle: A\\nText",), "A", "Rolle: A\nText", False),
        (("NOTE:Text\\nRolle: A",), "", "Text\nRolle: A", False),
        (("X-ELDERBERRY-ROLE:P", "NOTE:[Rolle: A] Text"), "P", "Text", True),
        (("X-ELDERBERRY-ROLE:P", "NOTE:Rolle: A"), "P", "Rolle: A", False),
    ],
)
def test_reading_order(lines, role, note, marker) -> None:
    fields = EbVCardFields.of(_card(*lines))
    assert (fields.role, fields.note, fields.has_marker) == (role, note, marker)


@pytest.mark.parametrize(
    ("lines", "role", "formality", "expected"),
    [
        ((), "", "förmlich", False),
        ((), "", "", False),
        ((), "", "locker", True),
        ((), "A", "förmlich", True),
        (("X-ELDERBERRY-ROLE:A",), "A", "förmlich", False),
        (("X-ELDERBERRY-ROLE:A",), "", "förmlich", False),  # Löschen: nicht im Scope
        (("X-ELDERBERRY-ROLE:A",), "B", "förmlich", True),
        (("X-ELDERBERRY-FORMALITY:locker",), "", "förmlich", True),
        (("X-ELDERBERRY-FORMALITY:locker",), "", "locker", False),
        (("NOTE:[Rolle: A]",), "A", "förmlich", True),
        (("NOTE:Rolle: A", "X-ELDERBERRY-ROLE:A"), "A", "förmlich", False),
    ],
)
def test_needs_update(lines, role, formality, expected) -> None:
    card = _card(*lines)
    assert EbVCardFields.of(card).needs_update(role, formality) is expected
    # Nach dem Schreiben ist nichts mehr offen, auch nach dem Rundlauf.
    EbVCardFields.write(card, role, formality)
    after = EbVCardFields.of_text(card.serialize())
    assert not after.needs_update(role, formality)


@pytest.mark.parametrize(
    "role",
    ["Chefin, Büro; 2. OG", "Zeile 1\nZeile 2", "a\r\nb", " Rand ", "C:\\x [y]", "Freundin aus Köln " * 12],
)
def test_special_roles_roundtrip_without_new_difference(role) -> None:
    card = _card()
    EbVCardFields.write(card, role, "förmlich")
    fields = EbVCardFields.of_text(card.serialize())
    assert fields.role == EbVCardFields.normalize(role)
    assert not fields.needs_update(role, "förmlich")


def test_write_never_adds_default_formality_but_replaces_existing() -> None:
    card = _card()
    EbVCardFields.write(card, "", "förmlich")
    assert "ELDERBERRY" not in card.serialize()
    card = _card("X-ELDERBERRY-FORMALITY:locker", "X-ELDERBERRY-FORMALITY:alt")
    EbVCardFields.write(card, "", "förmlich")
    assert [c.value for c in card.contents["x-elderberry-formality"]] == ["förmlich"]


def test_marker_role_is_kept_without_local_role() -> None:
    card = _card("NOTE:[Rolle: A] Text")
    EbVCardFields.write(card, "", "förmlich")
    assert EbVCardFields.of(card).role_property == "A"
    assert card.note.value == "Text"
