"""Tests für VCardPatcher (F16 E4, #1790/#1822): genau eine Eigenschaft ändern."""

from __future__ import annotations

import pytest

vobject = pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.tools.contact_change import ContactChange  # noqa: E402
from elder_berry.tools.vcard_patcher import (  # noqa: E402
    VCardPatcher,
    VCardPatchQuestion,
)

REAL = "\r\n".join(
    [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "UID:abc-123",
        "FN:Lisa",
        "N:;Lisa;;;",
        "TEL;TYPE=CELL:0170 1",
        "TEL;TYPE=HOME:0341 2",
        "EMAIL;TYPE=HOME:l@x.de",
        "ADR;TYPE=HOME:;;Alte Str. 1;Leipzig;Sachsen;04109;Deutschland",
        "ADR;TYPE=WORK:;;Firmenweg 5;Halle;;06108;",
        "BDAY:1990-06-15",
        "PHOTO;ENCODING=b;TYPE=JPEG:QUJD",
        "CATEGORIES:Freunde",
        "NOTE:[Rolle: Freundin]\\nmag Katzen",
        "X-FOO:bar",
        "END:VCARD",
        "",
    ]
)


def _props(text: str) -> list[tuple[str, str, str]]:
    """Alle Eigenschaften als (Name, TYPE, Wert) -- semantisch, sortiert."""
    card = vobject.readOne(text)
    out = []
    for c in card.getChildren():
        types = ",".join(sorted(str(t).upper() for t in c.params.get("TYPE", [])))
        value = c.value
        shown = repr(sorted(vars(value).items())) if hasattr(value, "__dict__") else repr(value)
        out.append((c.name.upper(), types, shown))
    return sorted(out)


def _changed(before: str, after: str) -> set[tuple[str, str, str]]:
    return set(_props(before)) ^ set(_props(after))


class TestOnlyTargetChanges:
    """Roundtrip je K1-Feld: alle anderen Eigenschaften semantisch gleich."""

    @pytest.mark.parametrize(
        ("change", "prop"),
        [
            (ContactChange("address", "Böhlener Straße 7, 04571 Rötha", "home"), "ADR"),
            (ContactChange("phone", "0171 9", "cell"), "TEL"),
            (ContactChange("email", "neu@x.de", "home"), "EMAIL"),
            (ContactChange("birthday", "14.03.1991"), "BDAY"),
            (ContactChange("note", "mag Hunde"), "NOTE"),
        ],
    )
    def test_only_target_property_differs(self, change, prop):
        # Ohne alten Marker: dessen Umzug prüft TestNote.
        before = REAL.replace("[Rolle: Freundin]\\n", "")
        plan = VCardPatcher.plan(before, change, role="Freundin")
        diff = _changed(before, plan.new_vcard)
        assert diff, "Änderung fehlt"
        assert {name for name, _, _ in diff} == {prop}

    def test_address_keeps_type_and_second_adr(self):
        plan = VCardPatcher.plan(
            REAL, ContactChange("address", "Böhlener Straße 7 in 04571 Rötha", "home")
        )
        card = vobject.readOne(plan.new_vcard)
        home, work = card.contents["adr"]
        assert (home.value.street, home.value.code, home.value.city) == (
            "Böhlener Straße 7",
            "04571",
            "Rötha",
        )
        assert [t.upper() for t in home.params["TYPE"]] == ["HOME"]
        assert work.value.street == "Firmenweg 5"
        assert plan.before == "Alte Str. 1, 04109 Leipzig, Sachsen, Deutschland"
        assert plan.after == "Böhlener Straße 7, 04571 Rötha"


class TestQuestionsInsteadOfGuessing:
    def test_two_addresses_without_type_ask(self):
        with pytest.raises(VCardPatchQuestion, match="2 Adressen"):
            VCardPatcher.plan(REAL, ContactChange("address", "Weg 1, 12345 Ort"))

    def test_two_phones_without_type_offer_choice(self):
        """STOPP-5 S5-1: echte Auswahl mit Index und Typwörtern."""
        from elder_berry.tools.vcard_patcher import VCardPatchChoice

        with pytest.raises(VCardPatchChoice) as info:
            VCardPatcher.plan(REAL, ContactChange("phone", "0171 9"))
        options = info.value.options
        assert [o[0] for o in options] == [0, 1]
        assert options[0][1] == "Handy: 0170 1" and "handy" in options[0][2]
        assert options[1][1] == "privat: 0341 2" and "privat" in options[1][2]

    def test_address_without_plz_asks(self):
        with pytest.raises(VCardPatchQuestion, match="PLZ"):
            VCardPatcher.plan(REAL, ContactChange("address", "Hauptstraße 5 Leipzig", "home"))

    def test_bad_phone_email_date_ask(self):
        for change in (
            ContactChange("phone", "ruf mich an", "cell"),
            ContactChange("email", "keine-mail", "home"),
            ContactChange("birthday", "irgendwann"),
        ):
            with pytest.raises(VCardPatchQuestion):
                VCardPatcher.plan(REAL, change)


class TestPhoneEmail:
    def test_typed_phone_missing_is_added(self):
        plan = VCardPatcher.plan(REAL, ContactChange("phone", "0341 7", "work"))
        tels = vobject.readOne(plan.new_vcard).contents["tel"]
        assert len(tels) == 3
        assert plan.before == "(keine)"

    def test_additional_email_is_added(self):
        plan = VCardPatcher.plan(REAL, ContactChange("email", "zwei@x.de", "work", add=True))
        emails = [str(e.value) for e in vobject.readOne(plan.new_vcard).contents["email"]]
        assert emails == ["l@x.de", "zwei@x.de"]


class TestNote:
    @pytest.mark.parametrize(("role", "stored"), [("Schwester", "Schwester"), ("", "Freundin")])
    def test_marker_moves_to_property_and_is_not_shown(self, role, stored):
        """F19 E2: nur der Notiztext; lokale Rolle hat Vorrang vor dem Marker."""
        plan = VCardPatcher.plan(REAL, ContactChange("note", "mag Hunde"), role=role)
        assert (plan.before, plan.after) == ("mag Katzen", "mag Hunde")
        card = vobject.readOne(plan.new_vcard)
        assert card.note.value == "mag Hunde"
        assert card.contents["x-elderberry-role"][0].value == stored

    def test_note_without_marker_writes_no_role(self):
        text = REAL.replace("[Rolle: Freundin]\\n", "")
        plan = VCardPatcher.plan(text, ContactChange("note", "neu"), role="Freundin")
        assert "ELDERBERRY" not in plan.new_vcard


class TestLabelAfterChoice:
    """F19 E7 (#1854): Bestätigung nennt den Typ des gewählten Eintrags."""

    @pytest.mark.parametrize(
        ("change", "label"),
        [
            (ContactChange("address", "Weg 1, 12345 Ort", target=0), "Privatadresse"),
            (ContactChange("address", "Weg 1, 12345 Ort", target=1), "Arbeitsadresse"),
            (ContactChange("phone", "0171 9", target=1), "Festnetznummer"),
            (ContactChange("email", "a@b.de", target=0), "private E-Mail"),
            (ContactChange("birthday", "14.03.1990"), "Geburtstag"),
        ],
    )
    def test_label(self, change, label):
        assert VCardPatcher.plan(REAL, change).label == label

    def test_missing_target_still_asks(self):
        with pytest.raises(VCardPatchQuestion, match="nicht mehr"):
            VCardPatcher.plan(REAL, ContactChange("phone", "0171 9", target=9))


class TestBirthday:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("14.03.1990", "1990-03-14"),
            ("1.2.1980", "1980-02-01"),
            ("14.03.", "--03-14"),
            ("14.03", "--03-14"),
            ("1990-03-14", "1990-03-14"),
        ],
    )
    def test_formats(self, value, expected):
        assert VCardPatcher.normalize_birthday(value) == expected


def test_unchanged_value_is_detected():
    plan = VCardPatcher.plan(REAL, ContactChange("phone", "0170 1", "cell"))
    assert plan.unchanged


@pytest.mark.parametrize("value", ["2026-99-99", "31.02.1990", "29.02.2025", "32.01.", "1990-02-30"])
def test_impossible_birthdays_ask(value):
    """Codex PR #456: echte Kalenderdaten, kein Durchreichen."""
    with pytest.raises(VCardPatchQuestion):
        VCardPatcher.normalize_birthday(value)


def test_leap_day_without_year_is_allowed():
    assert VCardPatcher.normalize_birthday("29.02.") == "--02-29"
    assert VCardPatcher.normalize_birthday("29.02.2024") == "2024-02-29"


class TestCopilotReview456:
    """Copilot PR #456: weitere Absicherungen."""

    def test_phone_needs_a_digit(self):
        with pytest.raises(VCardPatchQuestion):
            VCardPatcher.normalize_phone("(())")

    def test_region_and_country_are_not_put_into_city(self):
        with pytest.raises(VCardPatchQuestion, match="ohne Bundesland"):
            VCardPatcher.normalize_address("Weg 1, 12345 Ort, Sachsen, Deutschland")

    def test_several_notes_ask(self):
        text = REAL.replace("X-FOO:bar", "NOTE:zweite\r\nX-FOO:bar")
        with pytest.raises(VCardPatchQuestion, match="mehrere Notizen"):
            VCardPatcher.plan(text, ContactChange("note", "neu"))

    def test_old_role_line_is_kept_as_property(self):
        text = REAL.replace("NOTE:[Rolle: Freundin]\\nmag Katzen", "NOTE:Rolle: Nachbarin\\nalt")
        plan = VCardPatcher.plan(text, ContactChange("note", "neu"), role="")
        assert plan.after == "neu"
        assert "X-ELDERBERRY-ROLE:Nachbarin" in plan.new_vcard

    def test_cell_home_is_not_landline(self):
        text = REAL.replace("TEL;TYPE=CELL:0170 1\r\nTEL;TYPE=HOME:0341 2", "TEL;TYPE=CELL,HOME:0170 1")
        plan = VCardPatcher.plan(text, ContactChange("phone", "0341 9", "home"))
        tels = [str(t.value) for t in vobject.readOne(plan.new_vcard).contents["tel"]]
        assert tels == ["0170 1", "0341 9"]


def test_fax_is_never_overwritten():
    """Codex PR #456: HOME,FAX ist kein Festnetz-Sprachanschluss."""
    text = REAL.replace("TEL;TYPE=HOME:0341 2", "TEL;TYPE=HOME,FAX:0341 FAX0")
    plan = VCardPatcher.plan(text, ContactChange("phone", "0341 9999", "home"))
    tels = [(str(t.value), sorted(t.params["TYPE"])) for t in vobject.readOne(plan.new_vcard).contents["tel"]]
    assert ("0341 FAX0", ["FAX", "HOME"]) in tels
    assert ("0341 9999", ["HOME"]) in tels
