"""Routing-Tests "kontakt wiederherstellen" (F20 E2, elder-berry#1945)."""

from __future__ import annotations

import dataclasses
from unittest.mock import MagicMock

import pytest

from elder_berry.comms.commands.base import HandlerContext
from elder_berry.comms.commands.contact_restore_patterns import (
    RestoreTarget,
    parse_restore_target,
)
from elder_berry.comms.pending_initiative import SAFE_PROPOSABLE_COMMANDS
from elder_berry.comms.remote_commands import RemoteCommandHandler
from elder_berry.tools.contact_store import ContactStore

KEY = "20261223T140800000000Z-5"

NAMED = [
    "kontakt wiederherstellen Lisa",
    "kontakt  wiederherstellen Lisa",
    "kontakt Lisa wiederherstellen",
    "kontakt: Lisa, wiederherstellen",
    "stelle kontakt Lisa wieder her",
    "stelle den kontakt Lisa wieder her!",
    "hole kontakt Lisa zurück",
    "hole den kontakt Lisa zurück.",
    "hol den kontakt Lisa zurueck",
    "kontakt Lisa zurückholen",
    "kontakt Lisa zurückholen?",
    "bitte hole den kontakt Lisa zurück",
    "hole den kontakt Lisa zurück bitte",
]
LISTED = [
    "kontakt wiederherstellen",
    "kontakte wiederherstellen",
    "Kontakte wiederherstellen.",
    "gelöschte kontakte",
    "geloeschte kontakte?",
    "zeig gelöschte kontakte",
    "zeige die gelöschten kontakte",
    "zeig mir gelöschte kontakte",
    "zeig mir die gelöschten kontakte",
]


@pytest.fixture(scope="module")
def router(tmp_path_factory):
    store = ContactStore(tmp_path_factory.mktemp("r") / "contacts.db")
    ctx = HandlerContext(contact_store=store, default_user_id="u", carddav_sync=MagicMock())
    yield RemoteCommandHandler(ctx=ctx)
    store.close()


@pytest.fixture(scope="module")
def full_router(tmp_path_factory):
    """Alle Handler geladen, damit auch fremde Muster mitspielen."""
    root = tmp_path_factory.mktemp("f")
    store = ContactStore(root / "contacts.db")
    given = {
        "project_root": root,
        "default_user_id": "u",
        "download_dir": root,
        "send_file_allowed_roots": (root,),
        "contact_store": store,
        "local_llm_name": "x",
    }
    fields = {f.name: given.get(f.name, MagicMock()) for f in dataclasses.fields(HandlerContext)}
    yield RemoteCommandHandler(ctx=HandlerContext(**fields))
    store.close()


@pytest.mark.parametrize("text", [*NAMED, *LISTED, f"kontakt wiederherstellen @{KEY}"])
def test_every_form_has_exactly_one_candidate(router, full_router, text: str) -> None:
    for rc in (router, full_router):
        assert [c.command for c in rc.collect_candidates(text)] == ["contact_restore"]


@pytest.mark.parametrize(
    "text",
    [
        "stelle Lisa wieder her",
        "kontakt Lisa",
        "alten stand wiederherstellen",
        "stelle die notiz wieder her",
        "kontakte",
        "zeig kontakte",
        "kontakt löschen Lisa",
        "kontakt: Lisa, Freundin",
        "kontakt Lisa: notiz=Foto wiederherstellen",
        "kontakt: Lisa, notiz: Foto wiederherstellen",
    ],
)
def test_other_texts_are_not_restore(full_router, text: str) -> None:
    assert "contact_restore" not in {c.command for c in full_router.collect_candidates(text)}


def test_contact_list_keyword_still_works(router) -> None:
    assert router.parse_command("zeige mir alle kontakte") == "kontakte"
    assert router.parse_command("kontakte") == "kontakte"


@pytest.mark.parametrize("text", NAMED)
def test_name_is_parsed(text: str) -> None:
    assert parse_restore_target(text.removeprefix("bitte ")) == RestoreTarget(name="Lisa")


@pytest.mark.parametrize("text", [*LISTED, "hast du noch gelöschte kontakte für mich"])
def test_without_name_is_the_list(text: str) -> None:
    assert parse_restore_target(text) == RestoreTarget()


def test_key_and_case_are_kept() -> None:
    assert parse_restore_target(f"kontakt wiederherstellen @{KEY}") == RestoreTarget(key=KEY)
    assert parse_restore_target("stelle den kontakt Lisa Müller wieder her").name == "Lisa Müller"


def test_restore_is_never_proposable() -> None:
    assert "contact_restore" not in SAFE_PROPOSABLE_COMMANDS
