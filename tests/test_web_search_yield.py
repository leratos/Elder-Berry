"""#1589 E1: Routing-Regel "Websuche tritt bei Fachobjekten zurueck".

Grundlage: Preflight #1583. web_search ist ein pattern_match (90) und
gewann gegen Mail-/Termin-pattern_search (70) und Rezept-Keyword (30),
sobald ein Fuellwort, Plural oder "mail mit" die Lookaheads in
WEB_SEARCH_PATTERN umging. Die Regel in
``RemoteCommandHandler._apply_web_search_yield`` entfernt web_search,
wenn die extrahierte Query mit einem Fachobjekt beginnt und die
Fachdomaene einen eigenen Kandidaten hat.
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.commands.base import HandlerContext
from elder_berry.comms.remote_commands import RemoteCommandHandler


def _full_ctx() -> HandlerContext:
    return HandlerContext(
        project_root=Path("."),
        secret_store=MagicMock(),
        default_user_id="@test:matrix",
        anthropic_client=MagicMock(),
        email_client=MagicMock(),
        calendar=MagicMock(),
        fact_store=MagicMock(),
        contact_store=MagicMock(),
        nextcloud_notes=MagicMock(),
        search_client=MagicMock(),
        route_planner=MagicMock(),
        multi_stop_route_planner=MagicMock(),
        route_session_store=MagicMock(),
        route_place_resolver=MagicMock(),
        nearby_place_search=MagicMock(),
        nearby_draft_store=MagicMock(),
    )


@pytest.fixture(scope="module")
def handler() -> RemoteCommandHandler:
    return RemoteCommandHandler(ctx=_full_ctx())


@pytest.mark.parametrize(
    "text,expected",
    [
        # Mail: Fuellwort, Plural, Artikel, "mit" (vorher alle web_search)
        ("such mal die Mail von Amazon", "mail_search"),
        ("suche die mail mit Rechnung", "mail_search"),
        ("suche mails von Lisa", "mail_search"),
        ("suche eine mail von Lisa", "mail_search"),
        ("suche nach mail von Lisa", "mail_search"),
        ("suche mir die mail von Lisa", "mail_search"),
        ("suche bitte die mail von Lisa", "mail_search"),
        ("suche emails von Lisa", "mail_search"),
        # Termin
        ("suche termin am Freitag", "termin_search"),
        # #1644 T-E1/T-E4: Plural und Objekt ohne Praeposition
        ("suche termine mit mutter", "termin_search"),
        ("suche termin mutter", "termin_search"),
        ("suche termine mutter", "termin_search"),
        ("such mal den termin mit mutter", "termin_search"),
        ("suche meine termine mit mutter", "termin_search"),
        ("suche termine für morgen", "termin_search"),
        # Rezept (R1: Fachobjekt genuegt, auch ohne Praeposition)
        ("suche ein Rezept für Kürbissuppe", "recipe_lookup"),
        ("such mir ein rezept mit hähnchen", "recipe_lookup"),
        ("suche rezept lasagne", "recipe_lookup"),
        ("such mal Rezept", "recipe_lookup"),
        ("such mir bitte ein gutes Rezept", "recipe_lookup"),
        ("suche nach einem rezept für lasagne", "recipe_lookup"),
        # Notiz (R2, Pattern aus #1589 E3)
        ("suche notiz zu Heizung", "note_search"),
        ("such mal die notiz von gestern", "note_search"),
        ("suche notizen für Urlaub", "note_search"),
    ],
)
def test_web_search_yields_to_domain(
    handler: RemoteCommandHandler, text: str, expected: str
) -> None:
    assert handler.parse_command(text) == expected
    assert all(c.command != "web_search" for c in handler.collect_candidates(text))


@pytest.mark.parametrize(
    "text",
    [
        # Kein Praeposition/Satzende nach dem Objekt -> externes Thema
        "suche mail client windows",
        "suche kontakt app android",
        "suche mail Rechnung",
        # cocktail braucht eine Praeposition
        "suche cocktail bars leipzig",
        # #1644 T: Termin-Gegenproben (Wortgrenze bzw. expliziter Marker)
        "suche terminplaner app",
        "suche terminvereinbarung zahnarzt",
        "suche termin beim arzt online",
        "google termin buergeramt",
        "suche nach termin buergeramt im internet",
        # Explizite Websuche: Verb bzw. Marker
        "google Lasagne Rezept",
        "google mal rezept fuer lasagne",
        "recherchiere rezept fuer lasagne",
        "suche im internet nach Lasagne Rezept",
        "suche online ein rezept fuer lasagne",
        "suche im web nach mails von lisa",
        # Kein Fachobjekt
        "suche dachdecker plattenburg",
        "suche nach Öffnungszeiten Baumarkt Leipzig",
    ],
)
def test_web_search_stays(handler: RemoteCommandHandler, text: str) -> None:
    assert handler.parse_command(text) == "web_search"


@pytest.mark.parametrize(
    "text",
    [
        # Nur Listen-Keyword "notizen"/"mails", kein Such-Command -> Websuche
        # bleibt (Codex-Review PR #425: sonst wuerde der Suchbegriff von
        # einem Listen-Command ignoriert).
        "suche notizen",
        "suche mails",
        # "suche termine für morgen" stand hier (#1596: termin_search kannte
        # den Plural nicht). Seit #1644 T-E1/T-E4 ist es eine Terminsuche,
        # siehe test_web_search_yields_to_domain.
    ],
)
def test_non_search_domain_candidate_does_not_suppress_web_search(
    handler: RemoteCommandHandler, text: str
) -> None:
    assert handler.parse_command(text) == "web_search"


def test_listing_keyword_alone_does_not_suppress_web_search() -> None:
    """Direkter Nachweis: Ein reiner Keyword-Kandidat ``notizen`` (Liste)
    reicht nicht, damit web_search entfaellt."""
    h = RemoteCommandHandler(ctx=_full_ctx())
    texts = ["suche notizen app empfehlung", "suche notizen"]
    for text in texts:
        commands = {c.command for c in h.collect_candidates(text)}
        assert "note_search" not in commands
        assert "web_search" in commands


def test_without_domain_candidate_web_search_stays() -> None:
    """Ohne Fachkandidat (kein Rezept-Handler geladen) bleibt die Websuche.

    Sonst ginge der Satz ganz ans LLM statt an irgendeinen Handler.
    """
    bare = RemoteCommandHandler(ctx=HandlerContext(search_client=MagicMock()))
    assert bare.get_handler("recipe") is None
    assert bare.parse_command("such mal Rezept") == "web_search"


def test_yield_logs_plugin_without_query(
    handler: RemoteCommandHandler, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="elder_berry.comms.remote_commands"):
        handler.collect_candidates("suche die mail mit Geheimrechnung")
    messages = [
        r.getMessage() for r in caplog.records if "web_search_yield" in r.getMessage()
    ]
    assert messages, "Regel hat nicht geloggt"
    assert "'mail_search'" in messages[0]
    assert "geheimrechnung" not in messages[0].lower()


def test_no_log_when_rule_does_not_fire(
    handler: RemoteCommandHandler, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="elder_berry.comms.remote_commands"):
        handler.collect_candidates("suche dachdecker plattenburg")
    assert not [r for r in caplog.records if "web_search_yield" in r.getMessage()]
