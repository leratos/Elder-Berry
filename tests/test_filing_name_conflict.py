"""F22 E2a (#1973): Zieldatei existiert -> Vorschlag bleibt offen.

Läuft durch den echten Ablauf (PendingConfirmationStore, ConfirmationHandler,
FilingCommandHandler, NextcloudFilesClient, DocumentClassifier); nur Server,
LLM und Matrix-Kanal sind Attrappen.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from elder_berry.comms.commands.filing_commands import FilingCommandHandler
from elder_berry.comms.confirmation_handlers import ConfirmationHandler
from elder_berry.comms.pending_confirmation import (
    PendingAction,
    PendingConfirmationStore,
)
from elder_berry.tools.document_classifier import DocumentClassifier
from tests.fake_nextcloud_files import install

USER = "@user:matrix.org"
FOLDER = "Dokumente/Rechnungen"
TAKEN = "2026-12-01_Rechnung_Strom.pdf"


class Chat:
    """Schickt Nachrichten wie die Bridge an die offene Aktion."""

    def __init__(self, monkeypatch, tmp_path: Path) -> None:
        self.nc, client = install(monkeypatch)
        self.tmp = tmp_path
        llm = MagicMock()
        llm.generate.side_effect = RuntimeError("LLM aus")
        reader = MagicMock()
        reader.read_file.return_value = MagicMock(text="")
        self.parent = MagicMock()
        self.parent._channel.send_text = AsyncMock()
        self.pending = self.parent._pending = PendingConfirmationStore()
        self.parent._remote_commands._filing = FilingCommandHandler(
            nextcloud_files=client,
            document_classifier=DocumentClassifier(llm, reader),
        )
        self.handler = ConfirmationHandler(self.parent)

    def temp(self, name: str) -> str:
        folder = self.tmp / Path(name).stem
        folder.mkdir(exist_ok=True)
        (folder / name).write_text(name)
        return str(folder / name)

    def propose(self, source_type: str, source: str, **extra) -> str:
        local = self.temp(source.rsplit("/", 1)[-1])
        data = {
            "source_type": source_type,
            "source_path": source,
            "local_temp": local,
            "suggestion": {"filename": TAKEN, "target_folder": FOLDER},
            "remaining_files": [],
            "remaining_attachments": [],
            "confidence": "high",
            **extra,
        }
        self.pending.set(USER, PendingAction("filing", "x", data))
        return local

    async def say(self, text: str) -> str:
        self.parent._channel.send_text.reset_mock()
        msg = MagicMock(body=text, sender=USER, room_id="!r")
        kind, action = self.pending.check_response(USER, text)
        route = {
            "confirm": self.handler.handle_confirm,
            "modify": self.handler.handle_modify,
            "pending": self.handler.handle_filing_response,
        }[kind]
        await route(msg, action)
        return "\n".join(
            c.args[1] for c in self.parent._channel.send_text.call_args_list
        )


@pytest.fixture
def chat(monkeypatch, tmp_path) -> Chat:
    chat = Chat(monkeypatch, tmp_path)
    chat.nc.files[f"{FOLDER}/{TAKEN}"] = b"original"
    return chat


def _attachment(chat: Chat, source_type: str) -> str:
    """Erster Anhang mit belegtem Namen, ein zweiter wartet."""
    if source_type == "mail_attachment":
        rest = [("zwei.pdf", chat.temp("zwei.pdf"))]
        return chat.propose(
            source_type, "_mail_anhang/eins.pdf", remaining_attachments=rest
        )
    chat.nc.files["Saleria/2026-12/eins.pdf"] = b"eins"
    chat.nc.files["Saleria/2026-12/zwei.pdf"] = b"zwei"
    rest = [("zwei.pdf", chat.temp("zwei.pdf"), "Saleria/2026-12/zwei.pdf")]
    return chat.propose(
        source_type, "Saleria/2026-12/eins.pdf", remaining_attachments=rest
    )


@pytest.mark.parametrize("source_type", ["mail_attachment", "nc_attachment"])
async def test_existing_name_keeps_proposal_open(chat, source_type):
    local = _attachment(chat, source_type)
    before = dict(chat.nc.files)

    text = await chat.say("ja")

    assert text == (
        f"📄 In /{FOLDER}/ gibt es {TAKEN} schon, ich habe nichts überschrieben.\n"
        "Anderer Name: 'ändern: Rechnung <neue Beschreibung>'. "
        "Sonst: 'überspringen'."
    )
    assert chat.nc.files == before
    assert Path(local).exists()
    action = chat.pending.get(USER)
    assert action is not None
    assert action.data["suggestion"]["filename"] == TAKEN
    assert len(action.data["remaining_attachments"]) == 1


@pytest.mark.parametrize("source_type", ["mail_attachment", "nc_attachment"])
async def test_rename_as_suggested_then_confirm(chat, source_type):
    """Der Weg aus der Meldung funktioniert auch ohne LLM."""
    local = _attachment(chat, source_type)
    await chat.say("ja")

    renamed = f"{date.today().isoformat()}_Rechnung_Strom-Nachtrag.pdf"
    assert renamed in await chat.say("ändern: Rechnung Strom Nachtrag")
    text = await chat.say("ja")

    assert f"✅ Abgelegt: {renamed}" in text
    assert "zwei.pdf" in text
    assert f"{FOLDER}/{renamed}" in chat.nc.files
    assert chat.nc.files[f"{FOLDER}/{TAKEN}"] == b"original"
    assert not Path(local).exists()
    assert "zwei.pdf" in chat.pending.get(USER).data["source_path"]


@pytest.mark.parametrize("source_type", ["mail_attachment", "nc_attachment"])
async def test_skip_offers_next_attachment(chat, source_type):
    _attachment(chat, source_type)
    await chat.say("ja")
    assert "📎 zwei.pdf" in await chat.say("überspringen")
    assert chat.nc.files[f"{FOLDER}/{TAKEN}"] == b"original"
    assert "zwei.pdf" in chat.pending.get(USER).data["source_path"]


async def test_inbox_conflict_then_skip_offers_the_next_file(chat):
    """Die übersprungene Datei liegt noch im Eingang, kommt aber nicht wieder."""
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        chat.nc.files[f"Eingang/{name}"] = name.encode()
    chat.propose("inbox", "Eingang/a.pdf", remaining_files=["b.pdf", "c.pdf"])

    assert "nichts überschrieben" in await chat.say("ja")
    assert chat.nc.files["Eingang/a.pdf"] == b"a.pdf"
    assert "📄 b.pdf (1/2)" in await chat.say("überspringen")
    # Auch nach dem Ablegen von b.pdf kommt c.pdf, nicht wieder a.pdf.
    assert "📄 c.pdf" in await chat.say("ja")
    assert chat.nc.files[f"{FOLDER}/{TAKEN}"] == b"original"


async def test_unknown_category_falls_back_to_a_working_one(chat):
    chat.nc.files["Sonstiges/scan.pdf"] = b"original"
    chat.propose(
        "mail_attachment",
        "_mail_anhang/scan.pdf",
        suggestion={"filename": "scan.pdf", "target_folder": "Sonstiges"},
    )
    assert "'ändern: Sonstiges <neue Beschreibung>'" in await chat.say("ja")


async def test_other_errors_still_drop_the_proposal(chat):
    chat.propose("nc_attachment", "Saleria/weg.pdf")
    assert "Quelldatei nicht gefunden" in await chat.say("ja")
    assert chat.pending.get(USER) is None
