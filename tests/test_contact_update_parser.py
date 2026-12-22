"""Tests für ContactUpdateParser (F16 E1/E2, #1790)."""

from __future__ import annotations

import pytest

from elder_berry.comms.commands.contact_update_parser import ContactUpdateParser as P
from elder_berry.tools.contact_change import ContactChange


@pytest.mark.parametrize(
    ("text", "names", "change"),
    [
        (
            "Ändere Lisas Adresse auf 'Böhlener Straße 7 in 04571 Rötha'",
            ("Lisa", "Lisas"),
            ContactChange("address", "Böhlener Straße 7 in 04571 Rötha"),
        ),
        (
            "ändere die Adresse von Testperson Elder auf Weg 1, 12345 Ort",
            ("Testperson Elder",),
            ContactChange("address", "Weg 1, 12345 Ort"),
        ),
        (
            "neue Handynummer für Testperson Elder: 0170 1234567",
            ("Testperson Elder",),
            ContactChange("phone", "0170 1234567", "cell"),
        ),
        (
            "neue Festnetznummer von Lisa ist 0341 5",
            ("Lisa",),
            ContactChange("phone", "0341 5", "home"),
        ),
        (
            "zusätzliche E-Mail für Lisa: l2@x.de",
            ("Lisa",),
            ContactChange("email", "l2@x.de", add=True),
        ),
        (
            "Lisas Geburtstag ist jetzt 14.03.1990",
            ("Lisa", "Lisas"),
            ContactChange("birthday", "14.03.1990"),
        ),
        ("Klaus' Notiz ist jetzt mag Hunde", ("Klaus",), ContactChange("note", "mag Hunde")),
        (
            "Nadine ist umgezogen nach Weg 1, 04109 Leipzig",
            ("Nadine",),
            ContactChange("address", "Weg 1, 04109 Leipzig"),
        ),
        (
            "aktualisiere Lisas Arbeitsadresse auf Firmenweg 5, 06108 Halle",
            ("Lisa", "Lisas"),
            ContactChange("address", "Firmenweg 5, 06108 Halle", "work"),
        ),
    ],
)
def test_natural_forms(text, names, change):
    parsed = P.parse_natural(text)
    assert parsed is not None
    assert parsed.names == names
    assert parsed.change == change
    assert parsed.problem == ""


@pytest.mark.parametrize(
    "text",
    [
        "ändere den Termin morgen auf 15 Uhr",
        "Lisas Geburtstag ist wann?",
        "zeig Lisas Adresse",
        "Route zu Lisas Adresse",
        "ändere die notiz auf hallo",
        "ändere die notiz einkaufen auf milch",
        "wie ist die adresse von Lisa",
    ],
)
def test_counter_examples_are_not_updates(text):
    assert P.parse_natural(text) is None
    assert P.parse_formal(text) is None


def test_name_change_is_friendly_refusal():
    parsed = P.parse_natural("ändere Lisas Namen auf Lise")
    assert parsed is not None and parsed.change is None
    assert "Namen kann ich" in parsed.problem


@pytest.mark.parametrize(
    ("text", "contact_id", "names", "change"),
    [
        (
            "kontakt ändern #20: adresse=Böhlener Straße 7, 04571 Rötha",
            20,
            (),
            ContactChange("address", "Böhlener Straße 7, 04571 Rötha"),
        ),
        ("kontakt #20 adresse: Weg 1, 12345 Ort", 20, (), ContactChange("address", "Weg 1, 12345 Ort")),
        ("kontakt 7: email=a@b.de", 7, (), ContactChange("email", "a@b.de")),
        ("kontakt Lisa: handynummer=0170 1", None, ("Lisa",), ContactChange("phone", "0170 1", "cell")),
        (
            "kontakt bearbeiten Nadine Zuhause: notiz=hallo",
            None,
            ("Nadine Zuhause",),
            ContactChange("note", "hallo"),
        ),
        ("kontakt #3 +phone:cell=0171", 3, (), ContactChange("phone", "0171", "cell", add=True)),
        (
            "kontakt #3 address:home=Weg 1, 12345 Ort",
            3,
            (),
            ContactChange("address", "Weg 1, 12345 Ort", "home"),
        ),
    ],
)
def test_formal_forms(text, contact_id, names, change):
    parsed = P.parse_formal(text)
    assert parsed is not None
    assert (parsed.contact_id, parsed.names, parsed.change) == (contact_id, names, change)


def test_command_key_roundtrip_for_pick():
    for change in (
        ContactChange("address", "Weg 1, 12345 Ort", "work"),
        ContactChange("phone", "0171", "cell", add=True),
        ContactChange("note", "mag Hunde"),
    ):
        parsed = P.parse_formal(f"kontakt #5 {change.as_command_key()}={change.value}")
        assert parsed is not None and parsed.change == change


def test_one_field_per_command_and_k1_only():
    assert "ein Feld" in P.parse_formal("kontakt #3: adresse=A, telefon=1").problem
    assert "nicht ändern" in P.parse_formal("kontakt Lisa: firma=ACME").problem


def test_genitive_candidates():
    assert P.genitive_candidates("Lisas") == ("Lisa", "Lisas")
    assert P.genitive_candidates("Klaus'") == ("Klaus",)
    assert P.genitive_candidates("Bo") == ("Bo",)


@pytest.mark.parametrize(
    ("text", "change"),
    [
        ("ändere Lisas Rolle auf Schwester", ContactChange("role", "Schwester")),
        ("Lisas Anrede ist jetzt locker", ContactChange("formality", "locker")),
        ("kontakt Lisa: beziehung=Nachbarin", ContactChange("role", "Nachbarin")),
    ],
)
def test_role_and_formality(text, change):
    parsed = P.parse_formal(text) or P.parse_natural(text)
    assert parsed is not None and parsed.change == change


def test_free_text_keeps_trailing_punctuation():
    """Codex PR #456: Notiz/Rolle verbatim, strukturierte Werte ohne Satzende."""
    note = P.parse_natural("Lisas Notiz ist jetzt Unbedingt vorher anrufen!")
    assert note.change.value == "Unbedingt vorher anrufen!"
    dots = P.parse_natural("Lisas Notiz ist jetzt kommt später...")
    assert dots.change.value == "kommt später..."
    addr = P.parse_natural("ändere Lisas Adresse auf Weg 1, 12345 Ort.")
    assert addr.change.value == "Weg 1, 12345 Ort"


def test_note_with_assignment_text_survives_pick_roundtrip():
    """Codex PR #456: "WLAN=Gastnetz" in einer Notiz ist kein zweites Feld."""
    natural = P.parse_natural("ändere die Notiz von Lisa auf Router im Flur, WLAN=Gastnetz")
    change = natural.change
    picked = P.parse_formal(f"kontakt #2 {change.as_command_key()}={change.value}")
    assert picked.problem == "" and picked.change == change
    assert "ein Feld" in P.parse_formal("kontakt #2: adresse=A, telefon=1").problem


@pytest.mark.parametrize(
    "text",
    [
        "Mein Handy ist jetzt kaputt",
        "Meine Schwester ist umgezogen nach Berlin",
        "Neue Mail von Chef ist da",
        "Seine Nummer ist jetzt egal",
        "ändere meine Adresse auf Weg 1, 12345 Ort",
    ],
)
def test_chat_sentences_are_not_updates(text):
    """Copilot PR #456: normale Sätze gehen ans LLM, nicht an contact_update."""
    assert P.parse_natural(text) is None


def test_ist_form_accepts_complete_phone():
    parsed = P.parse_natural("neue Handynummer von Lisa ist 0170 1234567")
    assert parsed.change == ContactChange("phone", "0170 1234567", "cell")


def test_typed_second_assignment_is_detected():
    parsed = P.parse_formal("kontakt #3 adresse=Weg 1, 12345 Ort, phone:cell=0171")
    assert "ein Feld" in parsed.problem


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('Lisas Notiz ist jetzt mag "Katzen"', 'mag "Katzen"'),
        ("Lisas Notiz ist jetzt 'ganz wichtig'", "ganz wichtig"),
        ('ändere Lisas Adresse auf „Weg 1, 12345 Ort“', "Weg 1, 12345 Ort"),
    ],
)
def test_only_enclosing_quote_pair_is_removed(text, value):
    assert P.parse_natural(text).change.value == value
