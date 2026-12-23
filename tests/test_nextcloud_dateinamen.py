"""F22 (#1971): Dateinamen mit Sonderzeichen, Pfadprüfung, kein Überschreiben."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from elder_berry.comms.commands.pdf_commands import PDFCommandHandler
from elder_berry.tools.nextcloud_files import (
    NextcloudError,
    NextcloudFile,
    NextcloudFileExistsError,
)
from tests.fake_nextcloud_files import PREFIX, install

BASE = f"https://cloud.example.com{PREFIX}"

SPECIAL = [
    ("Rechnung #1.pdf", "Rechnung%20%231.pdf"),
    ("Was?.pdf", "Was%3F.pdf"),
    ("50%.pdf", "50%25.pdf"),
    ("a%2e%2e.pdf", "a%252e%252e.pdf"),
    ("A&B.pdf", "A%26B.pdf"),
    ("A+B.pdf", "A%2BB.pdf"),
    ("mit Leerzeichen.pdf", "mit%20Leerzeichen.pdf"),
    ("Größe.pdf", "Gr%C3%B6%C3%9Fe.pdf"),
    ("Katze🐈.pdf", "Katze%F0%9F%90%88.pdf"),
]

INVALID = [
    "..",
    ".",
    "a/../b",
    "a/./b",
    "Doku/../../addressbooks/x",
    "a\\b",
    "a\nb",
    "a\rb",
    "a\x00b",
    "a\x7fb",
    "a/\ud800",
]


@pytest.fixture
def nc(monkeypatch):
    return install(monkeypatch)


@pytest.fixture
def local(tmp_path) -> Path:
    path = tmp_path / "quelle.pdf"
    path.write_bytes(b"inhalt")
    return path


# ── E1: Adresse ───────────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "encoded"), SPECIAL)
def test_every_method_addresses_the_full_name(nc, local, tmp_path, name, encoded):
    fake, client = nc
    path = f"Doku/{name}"
    url = f"{BASE}Doku/{encoded}"

    assert client.upload(local, path) == path
    assert str(fake.requests[-1].url) == url
    assert set(fake.files) == {path}

    client.download(path, tmp_path / "ziel")
    assert str(fake.requests[-1].url) == url

    assert client.move(path, f"Ziel/{name}") == f"Ziel/{name}"
    assert str(fake.requests[-1].url) == url
    assert fake.requests[-1].headers["Destination"] == f"{BASE}Ziel/{encoded}"

    client.delete(f"Ziel/{name}")
    assert str(fake.requests[-1].url) == f"{BASE}Ziel/{encoded}"
    assert fake.files == {}

    client.mkdir(name)
    assert str(fake.requests[-1].url) == f"{BASE}{encoded}/"
    client.list_dir(name)
    assert str(fake.requests[-1].url) == f"{BASE}{encoded}/"
    with pytest.raises(NextcloudError, match="File-ID"):
        client.share_link(name)
    assert str(fake.requests[-1].url) == f"{BASE}{encoded}"


@pytest.mark.parametrize("name", [name for name, _ in SPECIAL])
def test_roundtrip_from_listing_hits_the_same_file(nc, tmp_path, name):
    fake, client = nc
    # Nachbar, den ein abgeschnittener Name treffen würde.
    neighbour = "Doku/" + name.split("#")[0].split("?")[0]
    fake.files = {neighbour: b"nachbar", f"Doku/{name}": b"richtig"}

    entry = next(e for e in client.list_dir("Doku") if e.name == name)
    assert entry.path == f"Doku/{name}"
    assert client.download(entry.path, tmp_path).read_bytes() == b"richtig"
    client.delete(entry.path)
    assert f"Doku/{name}" not in fake.files
    if neighbour != f"Doku/{name}":
        assert fake.files == {neighbour: b"nachbar"}


def test_two_numbered_invoices_stay_two_files(nc, tmp_path):
    fake, client = nc
    for number in ("1", "2"):
        source = tmp_path / f"Rechnung #{number}.pdf"
        source.write_text(number)
        client.upload(source, "Doku/")
    assert fake.files == {
        "Doku/Rechnung #1.pdf": b"1",
        "Doku/Rechnung #2.pdf": b"2",
    }


def test_move_destination_with_umlaut_is_ascii(nc):
    fake, client = nc
    fake.files["Eingang/a.pdf"] = b"x"
    client.move("Eingang/a.pdf", "Verträge/Größe #1.pdf")
    destination = fake.requests[-1].headers["Destination"]
    assert destination.isascii()
    assert destination == f"{BASE}Vertr%C3%A4ge/Gr%C3%B6%C3%9Fe%20%231.pdf"
    assert fake.files == {"Verträge/Größe #1.pdf": b"x"}


@pytest.mark.parametrize(
    "path",
    [
        "report.pdf",
        "Dokumente/Haus/2026-04-02_Haus_RK-Bedachung.pdf",
        "Saleria/2026-12/Mein Scan.pdf",
        "Bücher/Übersicht.txt",
    ],
)
def test_ordinary_names_keep_their_address(nc, path):
    """Was httpx bisher aus dem rohen Pfad machte, bleibt gleich."""
    _, client = nc
    before = httpx.URL(f"{BASE}{path}")
    assert httpx.URL(client._webdav_url(path)).raw_path == before.raw_path


def test_download_replaces_chars_windows_forbids(nc, tmp_path):
    fake, client = nc
    fake.files['a:b?"c".pdf'] = b"x"
    result = client.download('a:b?"c".pdf', tmp_path)
    assert result == tmp_path / "a_b__c_.pdf"
    assert result.read_bytes() == b"x"


def test_download_keeps_files_apart_that_share_a_local_name(nc, tmp_path):
    fake, client = nc
    fake.files = {"report:1.pdf": b"a", "report|1.pdf": b"b"}
    first = client.download("report:1.pdf", tmp_path)
    second = client.download("report|1.pdf", tmp_path)
    assert (first.name, second.name) == ("report_1.pdf", "report_1 (2).pdf")
    assert (first.read_bytes(), second.read_bytes()) == (b"a", b"b")


def test_pdf_merge_keeps_same_names_from_two_folders_apart(nc):
    fake, client = nc
    fake.files = {"A/scan.pdf": b"a", "B/scan.pdf": b"b"}
    hits = {
        path: [NextcloudFile("scan.pdf", path, False, 1, "")] for path in fake.files
    }
    client.search = hits.__getitem__
    merged: list[bytes] = []

    def merge(paths, output):
        merged.extend(path.read_bytes() for path in paths)
        output.write_bytes(b"ab")
        return MagicMock(success=True, message="ok")

    stirling = MagicMock()
    stirling.merge.side_effect = merge
    handler = PDFCommandHandler(stirling_pdf=stirling, nextcloud_files=client)
    result = handler._cmd_merge("pdf zusammenfügen A/scan.pdf B/scan.pdf")
    assert result.success, result.text
    assert merged == [b"a", b"b"]


# ── D3: ungültige Pfade ───────────────────────────────────────────────


@pytest.mark.parametrize("path", INVALID)
def test_invalid_path_sends_nothing(nc, local, tmp_path, path):
    fake, client = nc
    calls = [
        lambda: client.upload(local, path),
        lambda: client.upload(local, f"Neu/Ordner/{path}"),
        lambda: client.download(path, tmp_path / "neu"),
        lambda: client.delete(path),
        lambda: client.move(path, "ziel.pdf"),
        lambda: client.move("quelle.pdf", f"Neu/{path}"),
        lambda: client.mkdir(path),
        lambda: client.list_dir(path),
        lambda: client.share_link(path),
    ]
    for call in calls:
        with pytest.raises(NextcloudError, match="Ungültiger Pfad"):
            call()
    assert fake.requests == []
    assert not (tmp_path / "neu").exists()


def test_leading_dots_in_a_name_are_allowed(nc, local):
    fake, client = nc
    client.upload(local, "..alt.pdf")
    assert set(fake.files) == {"..alt.pdf"}


# ── E2: overwrite ─────────────────────────────────────────────────────


def test_upload_overwrites_by_default(nc, local):
    fake, client = nc
    fake.files["a.pdf"] = b"alt"
    client.upload(local, "a.pdf")
    assert fake.files["a.pdf"] == b"inhalt"
    assert "If-None-Match" not in fake.requests[-1].headers


def test_upload_without_overwrite_keeps_the_original(nc, local):
    fake, client = nc
    fake.files["a.pdf"] = b"alt"
    with pytest.raises(NextcloudFileExistsError, match="existiert bereits"):
        client.upload(local, "a.pdf", overwrite=False)
    assert fake.files["a.pdf"] == b"alt"
    assert local.exists()


def test_upload_without_overwrite_creates_new_file(nc, local):
    fake, client = nc
    client.upload(local, "neu.pdf", overwrite=False)
    assert fake.files["neu.pdf"] == b"inhalt"


def test_move_onto_existing_file_has_its_own_error(nc):
    fake, client = nc
    fake.files = {"a.pdf": b"a", "b.pdf": b"b"}
    with pytest.raises(NextcloudFileExistsError):
        client.move("a.pdf", "b.pdf")
    assert fake.files == {"a.pdf": b"a", "b.pdf": b"b"}
