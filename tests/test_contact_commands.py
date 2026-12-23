"""Tests für ContactCommandHandler (Phase 29 + Phase 38 Vollintegration)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from elder_berry.comms.commands.contact_commands import (
    CONTACT_ADD_NATURAL_PATTERN,
    CONTACT_ADD_PATTERN,
    CONTACT_DELETE_PATTERN,
    CONTACT_FIELD_QUERY_PATTERN,
    CONTACT_GROUP_PATTERN,
    CONTACT_LOOKUP_PATTERN,
    CONTACT_SEARCH_PATTERN,
    CONTACT_UPDATE_PATTERN,
    CONTACT_WHO_PATTERN,
    ContactCommandHandler,
)
from elder_berry.tools.contact_store import ContactStore

USER = "@test:matrix.org"


def _emails_json(*pairs: tuple[str, str]) -> str:
    return json.dumps([{"type": t, "email": e} for t, e in pairs])


def _phones_json(*pairs: tuple[str, str]) -> str:
    return json.dumps([{"type": t, "number": n} for t, n in pairs])


@pytest.fixture()
def store(tmp_path: Path) -> ContactStore:
    return ContactStore(db_path=tmp_path / "c.db")


@pytest.fixture()
def handler(store: ContactStore) -> ContactCommandHandler:
    return ContactCommandHandler(contact_store=store, default_user_id=USER)


# ── Pattern Tests ──


class TestContactAddPattern:
    def test_kontakt_with_all_fields(self) -> None:
        m = CONTACT_ADD_PATTERN.match("kontakt: Müller, Vermieter, x@y.de, förmlich")
        assert m and m.group(1) == "Müller, Vermieter, x@y.de, förmlich"

    def test_neuer_kontakt(self) -> None:
        m = CONTACT_ADD_PATTERN.match("neuer kontakt: Lisa, Schwester")
        assert m and m.group(1) == "Lisa, Schwester"

    def test_kontakt_without_email(self) -> None:
        m = CONTACT_ADD_PATTERN.match("kontakt: Dr. Weber, Zahnarzt, förmlich")
        assert m is not None

    def test_kontakt_minimal(self) -> None:
        m = CONTACT_ADD_PATTERN.match("kontakt: Max")
        assert m and m.group(1) == "Max"

    def test_no_match_kontakte(self) -> None:
        assert CONTACT_ADD_PATTERN.match("kontakte") is None


class TestContactWhoPattern:
    def test_wer_ist_name(self) -> None:
        m = CONTACT_WHO_PATTERN.match("wer ist Herr Müller?")
        assert m and m.group(1) == "Herr Müller"

    def test_wer_ist_without_question_mark(self) -> None:
        m = CONTACT_WHO_PATTERN.match("wer ist Lisa")
        assert m and m.group(1) == "Lisa"

    def test_no_match_was_ist(self) -> None:
        assert CONTACT_WHO_PATTERN.match("was ist WLAN?") is None


class TestContactSearchPattern:
    def test_kontakte_suche(self) -> None:
        m = CONTACT_SEARCH_PATTERN.match("kontakte suche Müller")
        assert m and m.group(1) == "Müller"

    def test_kontakt_suche(self) -> None:
        m = CONTACT_SEARCH_PATTERN.match("kontakt suche Zahnarzt")
        assert m and m.group(1) == "Zahnarzt"

    def test_finde_kontakt(self) -> None:
        m = CONTACT_SEARCH_PATTERN.match("finde kontakt Lisa")
        assert m and m.group(2) == "Lisa"

    def test_suche_kontakt(self) -> None:
        m = CONTACT_SEARCH_PATTERN.match("suche kontakt Zahnarzt")
        assert m and m.group(2) == "Zahnarzt"

    def test_finde_kontakt_multiword_name(self) -> None:
        m = CONTACT_SEARCH_PATTERN.match("finde kontakt Lisa Weber")
        assert m and m.group(2) == "Lisa Weber"

    def test_suche_kontakt_multiword_topic_no_match(self) -> None:
        assert CONTACT_SEARCH_PATTERN.match("suche kontakt app android") is None


class TestContactDeletePattern:
    def test_delete_by_id(self) -> None:
        m = CONTACT_DELETE_PATTERN.match("kontakt löschen #3")
        assert m and m.group(1) == "3"

    def test_delete_by_name(self) -> None:
        m = CONTACT_DELETE_PATTERN.match("kontakt löschen Herr Müller")
        assert m and m.group(2) == "Herr Müller"

    def test_loeschen_variation(self) -> None:
        m = CONTACT_DELETE_PATTERN.match("kontakt lösche Lisa")
        assert m is not None


class TestContactUpdatePattern:
    def test_update_by_id(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search("kontakt ändern #3: email=neu@x.de")
        assert m and m.group(1) == "3"

    def test_update_without_hash(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search("kontakt ändern 20: rolle=Freundin")
        assert m and m.group(1) == "20"

    def test_update_with_bearbeiten(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search("kontakt bearbeiten #20: name=Lisa")
        assert m and m.group(1) == "20"

    def test_update_with_update(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search("kontakt update #5: email=a@b.de")
        assert m and m.group(1) == "5"


# ── Parsing Tests ──


class TestParseContactFields:
    def test_all_fields(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Herr Müller, Vermieter, x@y.de, förmlich")
        assert r["name"] == "Herr Müller"
        assert r["role"] == "Vermieter"
        parsed_emails = json.loads(r["emails"])
        assert parsed_emails[0]["email"] == "x@y.de"
        assert r["formality"] == "förmlich"

    def test_email_detection(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Lisa, lisa@gmail.com, Schwester")
        parsed_emails = json.loads(r["emails"])
        assert parsed_emails[0]["email"] == "lisa@gmail.com"
        assert r["role"] == "Schwester"

    def test_phone_detection(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Lisa, Schwester, +49 170 1234567")
        parsed_phones = json.loads(r["phones"])
        assert parsed_phones[0]["number"] == "+49 170 1234567"
        assert r["role"] == "Schwester"

    def test_phone_without_plus(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Max, 030 12345678")
        parsed_phones = json.loads(r["phones"])
        assert parsed_phones[0]["number"] == "030 12345678"

    def test_formality_locker(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Lisa, Schwester, locker")
        assert r["formality"] == "locker"

    def test_formality_default(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Max, Kollege")
        assert r["formality"] == "förmlich"

    def test_extra_fields_to_notes(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Max, Kollege, x@y.de, hat Hund")
        assert r["notes"] == "hat Hund"


# ── Command Execution Tests ──


class TestCmdContactAdd:
    def test_add_success(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_add", "kontakt: Herr Müller, Vermieter, x@y.de")
        assert r.success
        assert "Herr Müller" in r.text

    def test_add_upsert(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        handler.execute("contact_add", "kontakt: Herr Müller, Vermieter")
        handler.execute("contact_add", "kontakt: Herr Müller, Chef")
        assert len(store.list_all(USER)) == 1

    def test_no_store(self) -> None:
        h = ContactCommandHandler(contact_store=None)
        r = h.execute("contact_add", "kontakt: Test")
        assert not r.success
        assert "nicht konfiguriert" in r.text


class TestCmdContactWho:
    def test_found(self, handler: ContactCommandHandler, store: ContactStore) -> None:
        store.add(USER, "Lisa", role="Schwester")
        r = handler.execute("contact_who", "wer ist Lisa?")
        assert r.success
        assert "Lisa" in r.text

    def test_not_found_fallthrough(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_who", "wer ist Einstein?")
        assert not r.success
        assert r.fallthrough is True


class TestCmdContactList:
    def test_list_contacts(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Alice")
        store.add(USER, "Bob")
        r = handler.execute("kontakte", "kontakte")
        assert r.success
        assert "2 Kontakte" in r.text

    def test_list_empty(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("kontakte", "kontakte")
        assert r.success
        assert "Keine Kontakte" in r.text


class TestCmdContactSearch:
    def test_search_results(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Herr Müller", role="Vermieter")
        r = handler.execute("contact_search", "kontakte suche Vermieter")
        assert r.success
        assert "1 Treffer" in r.text

    def test_search_no_results(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_search", "kontakte suche Zahnarzt")
        assert r.success
        assert "Keine Kontakte" in r.text

    def test_search_natural_form(self, handler: ContactCommandHandler, store: ContactStore) -> None:
        store.add(USER, "Lisa Weber", role="Freundin")
        r = handler.execute("contact_search", "finde kontakt lisa")
        assert r.success
        assert "Lisa Weber" in r.text

    def test_search_natural_form_multiword(self, handler: ContactCommandHandler, store: ContactStore) -> None:
        store.add(USER, "Lisa Weber", role="Freundin")
        r = handler.execute("contact_search", "finde kontakt lisa weber")
        assert r.success
        assert "Lisa Weber" in r.text


class TestCmdContactDelete:
    """F17 (elder-berry#1906): früher löschten diese Befehle sofort. Neuer
    Vertrag: nur eine Rückfrage, gelöscht wird erst nach "ja"."""

    def test_delete_by_id_only_asks(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        c = store.add(USER, "Lisa")
        r = handler.execute("contact_delete", f"kontakt löschen #{c.id}")
        assert r.pending_confirmation
        assert r.pending_data["action_type"] == "contact_delete"
        assert store.get_by_id(c.id) is not None

    def test_delete_by_name_only_asks(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa")
        r = handler.execute("contact_delete", "kontakt löschen Lisa")
        assert r.pending_confirmation
        assert "(ja/nein)" in r.text
        assert store.find_by_name(USER, "Lisa") is not None

    def test_delete_not_found(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_delete", "kontakt löschen #999")
        assert not r.success
        assert r.kind == "needs_input"
        assert "finde ich nicht" in r.text


class TestContactKeywords:
    def test_keyword_registration(self, handler: ContactCommandHandler) -> None:
        kw = handler.keywords
        assert "kontakte" in kw
        assert "contact_add" in kw

    def test_command_descriptions(self, handler: ContactCommandHandler) -> None:
        assert len(handler.command_descriptions) >= 3


# ── Sync-Pattern Tests ──


class TestContactSyncPattern:
    def test_sync_bidirectional(self) -> None:
        from elder_berry.comms.commands.contact_commands import CONTACT_SYNC_PATTERN

        m = CONTACT_SYNC_PATTERN.match("kontakte sync")
        assert m is not None
        assert m.group(1) is None

    def test_sync_push(self) -> None:
        from elder_berry.comms.commands.contact_commands import CONTACT_SYNC_PATTERN

        m = CONTACT_SYNC_PATTERN.match("kontakte sync push")
        assert m is not None
        assert m.group(1) == "push"

    def test_sync_pull(self) -> None:
        from elder_berry.comms.commands.contact_commands import CONTACT_SYNC_PATTERN

        m = CONTACT_SYNC_PATTERN.match("kontakte sync pull")
        assert m is not None
        assert m.group(1) == "pull"

    def test_sync_reset(self) -> None:
        from elder_berry.comms.commands.contact_commands import CONTACT_SYNC_PATTERN

        m = CONTACT_SYNC_PATTERN.match("kontakte sync reset")
        assert m is not None
        assert m.group(1) == "reset"

    def test_sync_singular(self) -> None:
        from elder_berry.comms.commands.contact_commands import CONTACT_SYNC_PATTERN

        m = CONTACT_SYNC_PATTERN.match("kontakt sync")
        assert m is not None


# ── Sync-Command Tests ──


class TestContactSyncCommand:
    def test_sync_no_carddav(self, store: ContactStore) -> None:
        h = ContactCommandHandler(
            contact_store=store,
            default_user_id=USER,
        )
        r = h.execute("contact_sync", "kontakte sync")
        assert not r.success
        assert "nicht konfiguriert" in r.text

    def test_sync_success(self, store: ContactStore) -> None:
        from unittest.mock import MagicMock
        from elder_berry.tools.carddav_sync import SyncResult

        mock_sync = MagicMock()
        mock_sync.sync.return_value = SyncResult(pushed=2, pulled=1)
        h = ContactCommandHandler(
            contact_store=store,
            default_user_id=USER,
            carddav_sync=mock_sync,
        )
        r = h.execute("contact_sync", "kontakte sync")
        assert r.success
        assert r.text == "📇 Kontakte-Sync: 1 neu aus Nextcloud, 2 in Nextcloud ergänzt."

    def test_sync_reset(self, store: ContactStore) -> None:
        """F17 E5: Reset erst nach Rückfrage, dann Ergebnis wie bisher."""
        from unittest.mock import MagicMock
        from elder_berry.tools.carddav_sync import SyncResult

        mock_sync = MagicMock()
        mock_sync.reset_and_pull.return_value = SyncResult(
            deleted=5,
            pulled=10,
        )
        h = ContactCommandHandler(
            contact_store=store,
            default_user_id=USER,
            carddav_sync=mock_sync,
        )
        r = h.execute("contact_sync", "kontakte sync reset")
        assert r.pending_confirmation
        mock_sync.reset_and_pull.assert_not_called()
        done = h.execute_reset_confirmed(r.pending_data)
        assert done.success
        assert "5 gelöscht" in done.text
        assert "10 neu aus Nextcloud" in done.text


# ── Pattern-Priorität ──


class TestPatternPriority:
    def test_update_not_matched_as_add(self) -> None:
        text = "kontakt ändern #20: rolle=Freundin"
        assert CONTACT_ADD_PATTERN.match(text) is None
        assert CONTACT_UPDATE_PATTERN.search(text) is not None

    def test_add_still_works(self) -> None:
        m = CONTACT_ADD_PATTERN.match("kontakt: Lisa, Freundin")
        assert m and m.group(1) == "Lisa, Freundin"

    def test_pattern_priority_update_before_add(self) -> None:
        h = ContactCommandHandler()
        names = [name for _, name, _, _ in h.patterns]
        assert names.index("contact_update") < names.index("contact_add")

# ── Formality ──


class TestFormalityExtended:
    def test_formality_persoenlich(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Lisa, persönlich")
        assert r["formality"] == "locker"

    def test_formality_freundschaftlich(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Max, freundschaftlich")
        assert r["formality"] == "locker"

    def test_formality_hoeflich(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Herr Dr. Müller, höflich")
        assert r["formality"] == "förmlich"

    def test_formality_casual(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Tom, casual")
        assert r["formality"] == "locker"

    def test_address_equals(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields(
            "Zuhause, adresse=Schumannstr 4 14772 Brandenburg",
        )
        assert r["name"] == "Zuhause"
        assert r["address"] == "Schumannstr 4 14772 Brandenburg"

    def test_address_colon(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields(
            "Zuhause, Adresse: Schumannstr 4 14772 Brandenburg",
        )
        assert r["name"] == "Zuhause"
        assert r["address"] == "Schumannstr 4 14772 Brandenburg"

    def test_gruppe_equals(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Zuhause, gruppe=Home")
        assert r["name"] == "Zuhause"
        assert r["categories"] == "Home"

    def test_gruppe_colon(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Zuhause, Gruppe: Home")
        assert r["name"] == "Zuhause"
        assert r["categories"] == "Home"

    def test_address_and_gruppe_combined(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields(
            "Zuhause, adresse=Schumannstr 4 14772 Brandenburg, gruppe=Home",
        )
        assert r["name"] == "Zuhause"
        assert r["address"] == "Schumannstr 4 14772 Brandenburg"
        assert r["categories"] == "Home"

    def test_llm_format_dash_prefix(self) -> None:
        """LLM-generiertes Format mit Dash-Prefix."""
        h = ContactCommandHandler()
        r = h._parse_contact_fields(
            "Zuhause, , , , – Adresse: Schumannstr 4 14772 Brandenburg, Gruppe: Home",
        )
        assert r["name"] == "Zuhause"
        assert r["address"] == "Schumannstr 4 14772 Brandenburg"
        assert r["categories"] == "Home"

    def test_rolle_equals(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Lisa, rolle=Schwester, anrede=locker")
        assert r["name"] == "Lisa"
        assert r["role"] == "Schwester"
        assert r["formality"] == "locker"

    def test_email_equals(self) -> None:
        h = ContactCommandHandler()
        r = h._parse_contact_fields("Max, email=max@example.com")
        assert r["name"] == "Max"
        parsed = json.loads(r["emails"])
        assert parsed[0]["email"] == "max@example.com"

    def test_mixed_assignment_and_auto(self) -> None:
        """Name + Rolle per Auto-Detection, Adresse per Zuweisung."""
        h = ContactCommandHandler()
        r = h._parse_contact_fields(
            "Lisa, Schwester, adresse=Hauptstr. 1, 10115 Berlin",
        )
        assert r["name"] == "Lisa"
        assert r["role"] == "Schwester"
        assert "Hauptstr" in r["address"]


# ── Feld-Aliase ──


class TestFieldAliases:
    def test_resolve_vermerk(self) -> None:
        assert ContactCommandHandler._resolve_field_key("vermerk") == "notes"

    def test_resolve_mail(self) -> None:
        assert ContactCommandHandler._resolve_field_key("mail") == "emails"

    def test_resolve_startswith(self) -> None:
        assert ContactCommandHandler._resolve_field_key("noti") == "notes"

    def test_resolve_telefon(self) -> None:
        assert ContactCommandHandler._resolve_field_key("telefon") == "phones"

    def test_resolve_handy(self) -> None:
        assert ContactCommandHandler._resolve_field_key("handy") == "phones"

    def test_resolve_unknown(self) -> None:
        assert ContactCommandHandler._resolve_field_key("xyz") is None

    def test_resolve_adresse(self) -> None:
        assert ContactCommandHandler._resolve_field_key("adresse") == "address"

    def test_resolve_firma(self) -> None:
        assert ContactCommandHandler._resolve_field_key("firma") == "organization"

    def test_resolve_gruppe(self) -> None:
        assert ContactCommandHandler._resolve_field_key("gruppe") == "categories"

    def test_resolve_spitzname(self) -> None:
        assert ContactCommandHandler._resolve_field_key("spitzname") == "nickname"

# ── Update ohne # ──


# ── Update mit Kolon-Format (LLM-Variante) ──


class TestUpdateColonFormat:
    def test_pattern_matches_colon_format(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search(
            "kontakt #118 adresse: Untere Eichstädtstraße 1g, 04299 Leipzig"
        )
        assert m is not None
        assert m.group(1) == "118"

    def test_pattern_matches_colon_without_keyword(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search("kontakt #5 email: lisa@x.de")
        assert m is not None
        assert m.group(1) == "5"

# ── Update per Name (LLM schreibt #name statt #ID) ──


class TestUpdateByName:
    def test_pattern_matches_hash_name(self) -> None:
        m = CONTACT_UPDATE_PATTERN.search("kontakt ändern #lisa: adresse=Musterstr. 1")
        assert m is not None
        assert m.group(1) is None  # keine numerische ID
        assert m.group(2) == "lisa"  # Name
        assert "adresse" in m.group(3)

    def test_pattern_hash_name_without_keyword(self) -> None:
        """kontakt #name: feld=wert (ohne ändern/bearbeiten)."""
        m = CONTACT_UPDATE_PATTERN.search("kontakt #lisa: adresse=Musterstr. 1")
        assert m is not None
        assert m.group(2) == "lisa"

    def test_lookup_plain_name_not_matched_as_update(self) -> None:
        """kontakt #Lisa (ohne Feldzuweisung) darf NICHT als Update matchen."""
        m = CONTACT_UPDATE_PATTERN.search("kontakt #Lisa")
        assert m is None


# ── Lookup-Pattern ──


class TestContactLookupPattern:
    def test_lookup_by_id(self) -> None:
        m = CONTACT_LOOKUP_PATTERN.match("kontakt #20")
        assert m is not None
        assert m.group(3) == "20"

    def test_lookup_was_weisst_du(self) -> None:
        m = CONTACT_LOOKUP_PATTERN.match("was weisst du zu Lisa")
        assert m is not None
        assert m.group(1) == "Lisa"

    def test_lookup_was_weisst_du_ueber(self) -> None:
        m = CONTACT_LOOKUP_PATTERN.match("was weisst du über meinen Kontakt Lisa")
        assert m is not None
        assert m.group(1) == "Lisa"

    def test_lookup_zeig_mir(self) -> None:
        m = CONTACT_LOOKUP_PATTERN.match("zeig mir kontakt #20")
        assert m is not None

    def test_lookup_info_zu(self) -> None:
        m = CONTACT_LOOKUP_PATTERN.match("info zu kontakt Lisa")
        assert m is not None

    def test_lookup_not_collide_with_add(self) -> None:
        assert CONTACT_LOOKUP_PATTERN.match("kontakt: Lisa, Freundin") is None


class TestCmdContactLookup:
    def test_lookup_by_id(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        emails = _emails_json(("home", "lisa@x.de"))
        c = store.add(USER, "Lisa", role="Freundin", emails=emails)
        r = handler.execute("contact_lookup", f"kontakt #{c.id}")
        assert r.success
        assert "Lisa" in r.text
        assert "Rolle: Freundin" in r.text

    def test_lookup_by_name(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa", role="Freundin")
        r = handler.execute("contact_lookup", "was weisst du zu Lisa")
        assert r.success
        assert "Lisa" in r.text

    def test_lookup_not_found(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_lookup", "kontakt #999")
        assert not r.success
        assert r.fallthrough is True


# ── Detail-Ausgabe ──


class TestDetailOutput:
    def test_who_shows_detail(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        emails = _emails_json(("home", "lisa@x.de"))
        store.add(
            USER,
            "Lisa",
            role="Freundin",
            emails=emails,
            formality="locker",
            notes="wichtig",
        )
        r = handler.execute("contact_who", "wer ist Lisa?")
        assert r.success
        assert "Rolle: Freundin" in r.text
        assert "Email: lisa@x.de" in r.text
        assert "Anrede: locker" in r.text
        assert "📝 wichtig" in r.text

    def test_lookup_shows_detail(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        emails = _emails_json(("work", "m@x.de"))
        c = store.add(
            USER, "Herr Müller", role="Vermieter", emails=emails, formality="förmlich"
        )
        r = handler.execute("contact_lookup", f"kontakt #{c.id}")
        assert r.success
        assert "Rolle: Vermieter" in r.text
        assert "Email: m@x.de" in r.text
        assert "Anrede: förmlich" in r.text


# ── Natürliche Sprache: Add ──


class TestContactAddNaturalPattern:
    def test_fuege_hinzu(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("füge Marie in meine Kontakte hinzu")
        assert m is not None
        assert m.group(1) == "Marie"

    def test_nimm_auf(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("nimm Lisa in meine Kontakte auf")
        assert m is not None
        assert m.group(1) == "Lisa"

    def test_trag_ein(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("trag Max in Kontakte ein")
        assert m is not None
        assert m.group(1) == "Max"

    def test_speicher_als_kontakt(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("speicher Lisa als Kontakt")
        assert m is not None
        assert m.group(2) == "Lisa"

    def test_merk_dir_als_kontakt(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("merk dir Marie als Kontakt")
        assert m is not None
        assert m.group(2) == "Marie"

    def test_erstell_kontakt_fuer(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("erstell einen Kontakt für Dr. Weber")
        assert m is not None
        assert m.group(3) == "Dr. Weber"

    def test_leg_neuen_kontakt_an(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("leg einen neuen Kontakt von Lisa an")
        assert m is not None

    def test_no_match_kontakt_aendern(self) -> None:
        assert CONTACT_ADD_NATURAL_PATTERN.match("kontakt ändern #3: name=X") is None

    def test_fuege_als_kontakt(self) -> None:
        m = CONTACT_ADD_NATURAL_PATTERN.match("füge Marie als Kontakt hinzu")
        assert m is not None
        assert m.group(1) == "Marie"


class TestCmdAddNatural:
    def test_fuege_hinzu_execution(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        r = handler.execute("contact_add_natural", "füge Marie in meine Kontakte hinzu")
        assert r.success
        assert "Marie" in r.text
        assert store.find_by_name(USER, "Marie") is not None

    def test_speicher_als_kontakt_execution(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        r = handler.execute("contact_add_natural", "speicher Dr. Weber als Kontakt")
        assert r.success
        assert store.find_by_name(USER, "Dr. Weber") is not None

    def test_with_comma_fields(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        r = handler.execute(
            "contact_add_natural", "füge Lisa, Freundin, locker in meine Kontakte hinzu"
        )
        assert r.success
        c = store.find_by_name(USER, "Lisa")
        assert c is not None
        assert c.role == "Freundin"
        assert c.formality == "locker"


# ── Fuzzy-Lookup ──


class TestFuzzyLookup:
    def test_who_exact_match(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa", role="Freundin")
        r = handler.execute("contact_who", "wer ist Lisa?")
        assert r.success
        assert "Lisa" in r.text
        assert "Rolle: Freundin" in r.text

    def test_who_fuzzy_single_match(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Herr Müller", role="Vermieter")
        r = handler.execute("contact_who", "wer ist Müller?")
        assert r.success
        assert "Herr Müller" in r.text
        assert "Rolle: Vermieter" in r.text

    def test_who_fuzzy_multiple_matches(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa Müller", role="Freundin")
        store.add(USER, "Max Müller", role="Kollege")
        r = handler.execute("contact_who", "wer ist Müller?")
        assert r.success
        assert "welchen meinst du" in r.text
        assert "Lisa Müller" in r.text
        assert "Max Müller" in r.text

    def test_who_no_match_fallthrough(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_who", "wer ist Gandalf?")
        assert not r.success
        assert r.fallthrough is True

    def test_lookup_fuzzy_single(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Dr. Weber", role="Zahnarzt")
        r = handler.execute("contact_lookup", "was weisst du zu Weber")
        assert r.success
        assert "Dr. Weber" in r.text

    def test_lookup_fuzzy_multiple(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa Weber", role="Freundin")
        store.add(USER, "Dr. Weber", role="Zahnarzt")
        r = handler.execute("contact_lookup", "was weisst du zu Weber")
        assert r.success
        assert "welchen meinst du" in r.text

    def test_lookup_by_id_still_exact(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        c = store.add(USER, "Lisa", role="Freundin")
        r = handler.execute("contact_lookup", f"kontakt #{c.id}")
        assert r.success
        assert "Lisa" in r.text


# ── Phase 38: Feld-Abfrage-Pattern ──


class TestFieldQueryPattern:
    def test_wann_hat_geburtstag(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("wann hat Lisa Geburtstag?")
        assert m is not None
        assert m.group(1) == "Lisa"

    def test_was_ist_adresse(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("was ist die Adresse von Herr Müller?")
        assert m is not None

    def test_wie_ist_telefonnummer(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("wie ist die Telefonnummer von Lisa?")
        assert m is not None

    def test_wie_ist_email(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("wie ist die Email von Max?")
        assert m is not None

    def test_in_welcher_gruppe_no_match(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("in welcher Gruppe ist Lisa?")
        assert m is None

    def test_wo_arbeitet_no_match(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("wo arbeitet Max?")
        assert m is None

    def test_wo_wohnt_no_match(self) -> None:
        m = CONTACT_FIELD_QUERY_PATTERN.match("wo wohnt Lisa?")
        assert m is None

    def test_no_match_random(self) -> None:
        assert CONTACT_FIELD_QUERY_PATTERN.match("wie wird das Wetter?") is None


class TestFieldQueryExecution:
    def test_birthday_query(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa", birthday="1990-06-15")
        r = handler.execute("contact_field_query", "wann hat Lisa Geburtstag?")
        assert r.success
        assert "Lisa" in r.text
        assert "1990-06-15" in r.text

    def test_birthday_query_unknown_year(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Max", birthday="0000-12-24")
        r = handler.execute("contact_field_query", "wann hat Max Geburtstag?")
        assert r.success
        assert "12-24" in r.text

    def test_birthday_query_not_set(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa")
        r = handler.execute("contact_field_query", "wann hat Lisa Geburtstag?")
        assert r.success
        assert "keinen Geburtstag" in r.text

    def test_address_query(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Herr Müller", address="Musterstr. 42, 10115 Berlin")
        r = handler.execute(
            "contact_field_query", "was ist die Adresse von Herr Müller?"
        )
        assert r.success
        assert "Musterstr. 42" in r.text

    def test_phone_query_single(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        phones = _phones_json(("cell", "+49 170 1234567"))
        store.add(USER, "Lisa", phones=phones)
        r = handler.execute(
            "contact_field_query", "wie ist die Telefonnummer von Lisa?"
        )
        assert r.success
        assert "+49 170 1234567" in r.text

    def test_phone_query_multiple(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        phones = json.dumps(
            [
                {"type": "cell", "number": "+49 170 111"},
                {"type": "home", "number": "+49 30 222"},
            ]
        )
        store.add(USER, "Lisa", phones=phones)
        r = handler.execute(
            "contact_field_query", "wie ist die Telefonnummer von Lisa?"
        )
        assert r.success
        assert "2 Nummern" in r.text
        assert "Mobil" in r.text

    def test_organization_query_falls_through(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Max", organization="Acme Corp", title="CTO")
        r = handler.execute("contact_field_query", "wo arbeitet Max?")
        assert not r.success
        assert r.fallthrough is True

    def test_categories_query_falls_through(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa", categories="Familie, Freunde")
        r = handler.execute("contact_field_query", "in welcher Gruppe ist Lisa?")
        assert not r.success
        assert r.fallthrough is True

    def test_contact_not_found(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_field_query", "wann hat Gandalf Geburtstag?")
        assert not r.success
        assert "nicht gefunden" in r.text


# ── Phase 38: Gruppen-Pattern ──


class TestGroupPattern:
    def test_kontakte_gruppe(self) -> None:
        m = CONTACT_GROUP_PATTERN.match("kontakte gruppe Familie")
        assert m is not None
        assert m.group(1) == "Familie"

    def test_kontakt_kategorie(self) -> None:
        m = CONTACT_GROUP_PATTERN.match("kontakt kategorie Arbeit")
        assert m is not None
        assert m.group(1) == "Arbeit"


class TestGroupExecution:
    def test_group_list(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        store.add(USER, "Lisa", categories="Familie, Freunde")
        store.add(USER, "Max", categories="Arbeit")
        store.add(USER, "Anna", categories="Familie")
        r = handler.execute("contact_group", "kontakte gruppe Familie")
        assert r.success
        assert "Lisa" in r.text
        assert "Anna" in r.text
        assert "Max" not in r.text
        assert "2 Kontakte" in r.text

    def test_group_empty(self, handler: ContactCommandHandler) -> None:
        r = handler.execute("contact_group", "kontakte gruppe Aliens")
        assert r.success
        assert "Keine Kontakte" in r.text

    def test_group_shows_phone(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        phones = _phones_json(("cell", "+49 170 111"))
        store.add(USER, "Dr. Weber", categories="Ärzte", phones=phones)
        r = handler.execute("contact_group", "kontakte gruppe Ärzte")
        assert r.success
        assert "📞" in r.text


# ── #1788 STOPP-3: Anlegen nur neu, nie überschreiben ──


def _raw_row(store: ContactStore, name: str) -> tuple:
    """Kompletter DB-Datensatz (alle Spalten inkl. updated_at) für Bytegleichheit."""
    return store._conn.execute(
        "SELECT * FROM contacts WHERE name = ? COLLATE NOCASE", (name,)
    ).fetchone()


@pytest.fixture()
def lisa(store: ContactStore) -> tuple:
    store.add(
        USER,
        "Lisa",
        role="Freundin",
        formality="locker",
        address="Alte Str. 1, 04109 Leipzig",
        phones=_phones_json(("cell", "0170 1"), ("home", "0341 2")),
        emails=_emails_json(("home", "l@x.de")),
        notes="wichtig",
    )
    return _raw_row(store, "Lisa")


class TestContactAddInsertOnly:
    @pytest.mark.parametrize(
        ("command", "text"),
        [
            ("contact_add", "kontakt: Lisa, adresse=Fremde Str. 9, 12345 X"),
            ("contact_add", "kontakt: lisa, adresse=Fremde Str. 9, 12345 X"),
            ("contact_add", "kontakt: LISA, Feindin, telefon=0999"),
            (
                "contact_add_natural",
                "speicher dir Lisa, adresse=Fremde Str. 9 als kontakt",
            ),
            ("contact_add_natural", "füge lisa in meine kontakte hinzu"),
        ],
    )
    def test_existing_name_is_not_changed(
        self,
        handler: ContactCommandHandler,
        store: ContactStore,
        lisa: tuple,
        command: str,
        text: str,
    ) -> None:
        """Regression upsert_probe (#1781): früher Adresse überschrieben,
        Telefon/E-Mail auf [] und Anrede auf förmlich gesetzt."""
        r = handler.execute(command, text)

        assert r.success is False
        assert r.kind == "needs_input"
        assert "gibt es schon" in r.text
        assert "nichts geändert" in r.text
        assert _raw_row(store, "Lisa") == lisa
        assert len(store.list_all(USER)) == 1

    def test_new_name_is_created_as_before(
        self, handler: ContactCommandHandler, store: ContactStore, lisa: tuple
    ) -> None:
        r = handler.execute("contact_add", "kontakt: Tom, Kollege, telefon=0123")

        assert r.success is True
        assert "Kontakt gespeichert" in r.text
        tom = store.find_by_name(USER, "Tom")
        assert tom is not None
        assert tom.role == "Kollege"
        assert tom.phone == "0123"
        assert _raw_row(store, "Lisa") == lisa

    def test_new_name_natural_is_created(
        self, handler: ContactCommandHandler, store: ContactStore
    ) -> None:
        r = handler.execute("contact_add_natural", "füge Lisa in meine kontakte hinzu")

        assert r.success is True
        assert store.find_by_name(USER, "Lisa") is not None


class TestContactAddRouting:
    """Router-Test über parse_command (#1781 P8: bisher nur Pattern direkt)."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("kontakt: Lisa, Freundin", "contact_add"),
            ("Kontakt: Lisa, adresse=Fremde Str. 9, 12345 X", "contact_add"),
            ("neuer kontakt: Tom, Kollege", "contact_add"),
            ("füge Lisa in meine kontakte hinzu", "contact_add_natural"),
            ("nimm Lisa als kontakt auf", "contact_add_natural"),
            ("speicher dir Lisa als kontakt", "contact_add_natural"),
            ("erstell einen neuen kontakt für Lisa", "contact_add_natural"),
        ],
    )
    def test_add_forms_route_to_add(
        self, store: ContactStore, text: str, expected: str
    ) -> None:
        from elder_berry.comms.remote_commands import RemoteCommandHandler

        rc = RemoteCommandHandler(contact_store=store)
        assert rc.parse_command(text) == expected


# ── #1808 V2 / N4: "sync push" abgeschafft, "läuft bereits" ──


class TestSyncPushRemovedAndBusy:
    def _handler(self, store: ContactStore):
        from unittest.mock import MagicMock

        from elder_berry.tools.carddav_sync import SyncResult

        sync = MagicMock()
        sync.sync.return_value = SyncResult(updated=3)
        sync.pull_into.return_value = SyncResult(pulled=2)
        return sync, ContactCommandHandler(
            contact_store=store, default_user_id=USER, carddav_sync=sync
        )

    def test_sync_push_runs_normal_sync_with_hint(self, store: ContactStore) -> None:
        sync, h = self._handler(store)
        r = h.execute("contact_sync", "kontakte sync push")
        assert r.success
        assert "push" in r.text and "gibt es nicht mehr" in r.text
        sync.sync.assert_called_once()
        sync.push_contacts.assert_not_called()

    def test_sync_pull_uses_pull_into(self, store: ContactStore) -> None:
        sync, h = self._handler(store)
        r = h.execute("contact_sync", "kontakte sync pull")
        assert "2 neu aus Nextcloud" in r.text
        sync.pull_into.assert_called_once()
        sync.pull_contacts.assert_not_called()

    def test_busy_is_needs_input_not_error(self, store: ContactStore, caplog) -> None:
        from elder_berry.tools.carddav_sync import CardDAVSyncBusy

        sync, h = self._handler(store)
        sync.sync.side_effect = CardDAVSyncBusy("läuft")
        with caplog.at_level("ERROR"):
            r = h.execute("contact_sync", "kontakte sync")
        assert r.success is False
        assert r.kind == "needs_input"
        assert "läuft bereits" in r.text
        assert "CardDAV Sync fehlgeschlagen" not in caplog.text

    def test_push_not_advertised(self, store: ContactStore) -> None:
        from elder_berry.comms.commands.contact_commands import HELP_SECTION_CONTACT
        from elder_berry.comms.commands.help_sections import HELP_SECTIONS

        _, h = self._handler(store)
        assert not any("push" in d for d in h.command_descriptions)
        assert "push" not in HELP_SECTION_CONTACT
        assert "sync push" not in HELP_SECTIONS["kontakte"]


# ── F16 (#1790): Router-Korpus, Änderung mit Bestätigung, Kontaktlisten ──


@pytest.fixture()
def router(store: ContactStore):
    from unittest.mock import MagicMock

    from elder_berry.comms.commands.base import HandlerContext
    from elder_berry.comms.remote_commands import RemoteCommandHandler

    return RemoteCommandHandler(
        ctx=HandlerContext(
            contact_store=store,
            default_user_id=USER,
            calendar=MagicMock(),
            email_client=MagicMock(),
        )
    )


_CORPUS = [
    # E1 formale Änderungsformen (früher: contact_lookup, #1781 P2)
    ("kontakt ändern #20: adresse=Böhlener Straße 7, 04571 Rötha", "contact_update"),
    ("kontakt #20 adresse: Weg 1, 12345 Ort", "contact_update"),
    ("kontakt Lisa: adresse=Weg 1, 12345 Ort", "contact_update"),
    ("kontakt bearbeiten Lisa: handynummer=0170", "contact_update"),
    ("kontakt aktualisieren #3: email=a@b.de", "contact_update"),
    # E2 natürliche Formen
    ("Ändere Lisas Adresse auf 'Böhlener Straße 7 in 04571 Rötha'", "contact_update"),
    ("ändere die Adresse von Testperson Elder auf Weg 1, 12345 Ort", "contact_update"),
    ("neue Handynummer für Testperson Elder: 0170 1234567", "contact_update"),
    ("Lisas Geburtstag ist jetzt 14.03.1990", "contact_update"),
    ("Nadine ist umgezogen nach Weg 1, 12345 Ort", "contact_update"),
    ("zusätzliche E-Mail für Lisa: l2@x.de", "contact_update"),
    ("ändere Lisas Namen auf Lise", "contact_update"),
    # Bestehende Kontaktbefehle bleiben, wo sie sind
    ("kontakt: Lisa, adresse=Weg 1", "contact_add"),
    ("neuer kontakt: Tom, Kollege", "contact_add"),
    ("füge Lisa in meine kontakte hinzu", "contact_add_natural"),
    ("kontakt #20", "contact_lookup"),
    ("kontakt Lisa", "contact_lookup"),
    ("wer ist Lisa", "contact_who"),
    ("kontakte suche Lisa", "contact_search"),
    ("was ist die adresse von Lisa", "contact_field_query"),
    ("wann hat Lisa geburtstag", "contact_field_query"),
    ("kontakte gruppe Familie", "contact_group"),
    ("kontakt löschen Lisa", "contact_delete"),
    # F17 E1 (elder-berry#1906): alle Löschformen -> contact_delete (nur Frage)
    ("lösche kontakt Lisa", "contact_delete"),
    ("kontakt loeschen Lisa", "contact_delete"),
    ("kontakt lösche Lisa", "contact_delete"),
    ("kontakt entfernen Lisa", "contact_delete"),
    ("kontakt entferne Lisa", "contact_delete"),
    ("kontakt löschen #3", "contact_delete"),
    ("lösche den kontakt Lisa", "contact_delete"),
    ("lösch meinen kontakt Lisa", "contact_delete"),
    ("entferne kontakt Lisa", "contact_delete"),
    ("entferne den kontakt Lisa", "contact_delete"),
    ("kontakt Lisa löschen", "contact_delete"),
    ("kontakt Lisa entfernen", "contact_delete"),
    ("kontakt: Lisa, löschen", "contact_delete"),
    ("lösche Lisa aus meinen kontakten", "contact_delete"),
    ("entferne Lisa aus den kontakten", "contact_delete"),
    ("lösche Lisa aus dem adressbuch", "contact_delete"),
    ("lösche alle kontakte", "contact_delete"),
    ("kontakte löschen alle", "contact_delete"),
    # F17 N4 (elder-berry#1920): Satzzeichen am Ende (Sprache, LLM)
    ("kontakt: Lisa, löschen.", "contact_delete"),
    ("kontakt: Lisa, lösche", "contact_delete"),
    ("kontakt: Lisa, entferne!", "contact_delete"),
    ("kontakt Lisa löschen.", "contact_delete"),
    ("lösche Lisa aus meinen kontakten.", "contact_delete"),
    ("lösche den kontakt Lisa?", "contact_delete"),
    ("kontakt löschen #3.", "contact_delete"),
    ("lösche alle kontakte.", "contact_delete"),
    ("kontakte sync reset.", "contact_sync"),
    ("kontakte sync.", "contact_sync"),
    ("kontakte sync", "contact_sync"),
    ("kontakte sync pull", "contact_sync"),
    ("kontakte", "kontakte"),
]


class TestContactRoutingCorpus:
    """Regressionsschutz Phase-95-Router (#1781 P2/P8): über parse_command."""

    @pytest.mark.parametrize(("text", "expected"), _CORPUS)
    def test_routes(self, router, text: str, expected: str) -> None:
        assert router.parse_command(text) == expected

    @pytest.mark.parametrize(
        "text",
        [
            "ändere den Termin morgen auf 15 Uhr",
            "Lisas Geburtstag ist wann?",
            "Route zu Lisas Adresse",
            "ändere die notiz auf hallo",
            "#20",
        ],
    )
    def test_counter_examples_never_contact_update(self, router, text: str) -> None:
        assert router.parse_command(text) != "contact_update"

    @pytest.mark.parametrize(
        "text",
        [t for t, cmd in _CORPUS if cmd == "contact_delete"],
    )
    def test_no_delete_form_ever_adds_a_contact(self, router, store, text: str) -> None:
        """N4: Keine Löschform legt einen Kontakt an (unbekannter Name)."""
        command = router.parse_command(text)
        router.execute(command, text)
        assert store.list_all(USER) == []

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("kontakt löschen #3.", ("id", "3")),
            ("kontakt Lisa löschen.", ("name", "Lisa")),
            ("lösche Lisa aus meinen kontakten!", ("name", "Lisa")),
            ("kontakt: Lisa, entferne", ("name", "Lisa")),
        ],
    )
    def test_delete_target_without_punctuation(self, text, expected) -> None:
        assert ContactCommandHandler._parse_delete_target(text) == expected

    @pytest.mark.parametrize(
        "text",
        [
            "lösche Lisa",
            "lösche den termin mit Lisa",
            "lösche die mail von Lisa",
            "notiz löschen #3",
            "ändere Lisas Adresse auf Weg 1, 12345 Ort",
            "kontakt Lisa",
        ],
    )
    def test_counter_examples_never_contact_delete(self, router, text: str) -> None:
        """F17 E1: diese Sätze dürfen nicht im Kontakt-Löschen landen."""
        assert router.parse_command(text) != "contact_delete"


class TestUpdateNeedsConfirmation:
    """E5: contact_update schreibt nie direkt (lokaler Kontakt ohne NC)."""

    def test_proposal_then_confirm(self, handler, store) -> None:
        c = store.add(USER, "Zuhause", address="Alt 1, 11111 A")
        r = handler.execute("contact_update", "ändere die Adresse von Zuhause auf Neu 2, 22222 B")
        assert r.pending_confirmation
        assert r.pending_data["action_type"] == "contact_update"
        assert "Alt 1, 11111 A → Neu 2, 22222 B" in r.text
        assert store.get_by_id(c.id).address == "Alt 1, 11111 A"
        done = handler.execute_update_confirmed(r.pending_data)
        assert done.success
        assert store.get_by_id(c.id).address == "Neu 2, 22222 B"

    def test_unknown_contact_is_needs_input(self, handler) -> None:
        r = handler.execute("contact_update", "ändere Bernds Adresse auf Weg 1, 12345 Ort")
        assert (r.kind, r.fallthrough) == ("needs_input", False)
        assert "Keinen Kontakt" in r.text

    def test_name_change_refused_without_fallthrough(self, handler, store) -> None:
        store.add(USER, "Lisa")
        r = handler.execute("contact_update", "ändere Lisas Namen auf Lise")
        assert r.kind == "needs_input" and not r.fallthrough

    def test_genitive_both_variants_exist_asks(self, handler, store) -> None:
        store.add(USER, "Andrea")
        store.add(USER, "Andreas")
        r = handler.execute("contact_update", "ändere Andreas Notiz auf hallo")
        assert r.list_type == "contact_pick"
        assert [i["name"] for i in r.list_items] == ["Andrea", "Andreas"]

    def test_ambiguous_name_gives_list_carrying_the_change(self, handler, store) -> None:
        a = store.add(USER, "Lisa Meier")
        b = store.add(USER, "Lisa Schulz")
        r = handler.execute("contact_update", "neue Handynummer für Lisa: 0170 9")
        assert r.list_type == "contact_pick" and not r.pending_confirmation
        assert "Welchen nehmen? Nummer oder Name." in r.text
        assert "#" not in r.text
        commands = {i["id"]: i["command"] for i in r.list_items}
        assert commands == {
            a.id: f'kontakt #{a.id} phone:cell="0170 9"',
            b.id: f'kontakt #{b.id} phone:cell="0170 9"',
        }
        # Der Pick-Befehl führt wieder zur Bestätigung, nicht zum Schreiben.
        picked = handler.execute("contact_update", commands[b.id])
        assert picked.pending_confirmation and picked.pending_data["contact_id"] == b.id


class TestContactListsWithoutHashId:
    """E3a: nummerierte Liste ohne "#id", registriert als contact_pick."""

    def test_search_list(self, handler, store) -> None:
        store.add(USER, "Lisa", role="Freundin", formality="persönlich")
        r = handler.execute("contact_search", "kontakte suche Lisa")
        assert "1. Lisa – Freundin (persönlich)" in r.text
        assert "#" not in r.text
        assert r.list_type == "contact_pick" and r.list_items[0]["name"] == "Lisa"

    def test_full_list_and_detail(self, handler, store) -> None:
        store.add(USER, "Lisa")
        r = handler.execute("kontakte", "kontakte")
        assert r.list_type == "contact_pick" and "#" not in r.text
        detail = handler.execute("contact_who", "wer ist Lisa")
        assert "#" not in detail.text

    def test_descriptions_teach_no_ids_and_no_push(self, handler) -> None:
        text = " ".join(handler.command_descriptions)
        assert "#<ID>" not in text.replace("kontakt löschen #<ID>", "")
        assert "ändere <Name>s <Feld>" in text
        assert "push" not in text


def test_single_fulltext_hit_is_offered_for_selection(handler, store) -> None:
    """Copilot PR #456: Volltext trifft Rollen/Notizen -> nie direkt ändern."""
    store.add(USER, "Marie", role="Schwester von Lisa")
    r = handler.execute("contact_update", "ändere Lisas Adresse auf Weg 1, 12345 Ort")
    assert r.list_type == "contact_pick" and not r.pending_confirmation
    assert [i["name"] for i in r.list_items] == ["Marie"]


def test_rejected_natural_match_falls_through(handler) -> None:
    r = handler.execute("contact_update", "Neue Mail von Chef ist da")
    assert r.fallthrough and r.text is None


def test_assistant_prompt_knows_contact_pick() -> None:
    """Codex PR #456: Auswahl per Name/Position braucht list_pick contact_pick."""
    yaml_text = (
        Path(__file__).resolve().parents[1] / "src/elder_berry/character/saleria.yaml"
    ).read_text(encoding="utf-8")
    assert "route_contact_pick, contact_pick." in yaml_text
    assert 'Nutze list_type "contact_pick"' in yaml_text
