"""Tests für ArchivedContact und die Leseseite des Archivs (F20 E1, #1945)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.tools.archived_contact import ArchivedContact  # noqa: E402
from elder_berry.tools.carddav_sync import CardDAVSyncClient  # noqa: E402
from elder_berry.tools.deleted_contact_archive import DeletedContactArchive  # noqa: E402
from tests.fake_carddav import vc  # noqa: E402

NOW = datetime(2026, 12, 23, 14, 8, tzinfo=timezone.utc)
PHOTO = "PHOTO;ENCODING=b;TYPE=JPEG:QUJD"


def _archive(tmp_path: Path, now: datetime = NOW) -> DeletedContactArchive:
    return DeletedContactArchive(tmp_path / "deleted_contacts", clock=lambda: now)


def _save(tmp_path: Path, text: str, contact_id: int = 1, days_ago: float = 0) -> str:
    return _archive(tmp_path, NOW - timedelta(days=days_ago)).save(contact_id, text).stem


def _parse(text: str) -> ArchivedContact:
    return ArchivedContact.parse("k", NOW, 1, text)


# ── Merkmale ──────────────────────────────────────────────────────────


def test_fields_are_read_and_text_is_unchanged(tmp_path) -> None:
    text = vc(
        "u-1", "Lisa Müller", "TEL:", "TEL;TYPE=CELL:0170 1",
        "ADR:;;Str. 1;Leipzig;;04109;", "X-ELDERBERRY-ROLE:Freundin", PHOTO,
    )
    key = _save(tmp_path, text, 7)
    entry = _archive(tmp_path).load(key)
    assert entry is not None
    assert (entry.key, entry.contact_id, entry.name, entry.uid) == (key, 7, "Lisa Müller", "u-1")
    assert (entry.role, entry.phone, entry.address) == ("Freundin", "0170 1", "04109 Leipzig")
    assert entry.has_photo and entry.deleted_at == NOW
    assert entry.text == text == entry.restore_text


def test_no_or_empty_photo_is_no_photo() -> None:
    assert not _parse(vc("u", "A")).has_photo
    assert not _parse(vc("u", "A", "PHOTO:")).has_photo


@pytest.mark.parametrize("newline", ["\r\n", "\n"])
def test_missing_uid_is_added_before_the_last_end(newline: str) -> None:
    text = vc("", "A", "NOTE:END:VCARD im Text").replace("\r\n", newline)
    entry = _parse(text)
    line = f"UID:{entry.restore_uid}{newline}"
    assert entry.uid == "" and entry.restore_uid.startswith("elderberry-restored-")
    assert entry.restore_text == text.replace(f"{newline}END:VCARD", f"{newline}{line}END:VCARD")
    assert CardDAVSyncClient.uid_of(entry.restore_text) == entry.restore_uid


def test_empty_uid_is_filled_not_doubled() -> None:
    entry = _parse(vc("", "A", "UID:"))
    assert entry.restore_text.count("UID:") == 1
    assert CardDAVSyncClient.uid_of(entry.restore_text) == entry.restore_uid


# ── Liste ─────────────────────────────────────────────────────────────


def test_list_is_newest_first_and_skips_expired(tmp_path) -> None:
    for name, days in (("Alt", 31), ("Mitte", 5), ("Neu", 0), ("Grenze", 30)):
        _save(tmp_path, vc(name, name), days_ago=days)
    archive = _archive(tmp_path)
    assert [e.name for e in archive.list_entries()] == ["Neu", "Mitte", "Grenze"]
    assert len(list(archive.directory.iterdir())) == 4  # Lesen löscht nichts


def test_missing_and_empty_folder(tmp_path) -> None:
    archive = _archive(tmp_path)
    assert archive.list_entries() == []
    archive.directory.mkdir()
    assert archive.list_entries() == []


def test_broken_files_are_skipped_without_logging_content(tmp_path, caplog) -> None:
    _save(tmp_path, vc("g", "Gut"))
    folder = _archive(tmp_path).directory
    stamp = "20261222T120000000000Z"
    (folder / f"{stamp}-2.vcf").write_bytes(b"GEHEIM\xff\xfe")
    (folder / f"{stamp}-3.vcf").write_text("GEHEIM ohne Karte", encoding="utf-8")
    (folder / f"{stamp}-4.vcf").write_text("BEGIN:VCARD\r\nNOTE:GEHEIM\r\nEND:VCARD\r\n")
    (folder / "20269999T999999000000Z-5.vcf").write_text(vc("x", "Datum"))
    (folder / f"{stamp}-6.vcf").mkdir()
    (folder / "fremd.vcf").write_text(vc("x", "Fremd"))
    with caplog.at_level(logging.WARNING):
        assert [e.name for e in _archive(tmp_path).list_entries()] == ["Gut"]
    for number in (2, 3, 4):
        assert f"{stamp}-{number}.vcf" in caplog.text
    assert "GEHEIM" not in caplog.text


@pytest.mark.parametrize("change", ["../{}", "x/../{}", "{}.vcf", "{}\n", "C:/{}", "/{}", " {}", ""])
def test_load_accepts_only_exact_keys(tmp_path, change: str) -> None:
    key = _save(tmp_path, vc("u", "A"))
    (tmp_path / f"{key}.vcf").write_text(vc("u", "Außerhalb"), encoding="utf-8")
    assert _archive(tmp_path).load(key) is not None
    assert _archive(tmp_path).load(change.format(key)) is None


def test_symlink_is_not_followed(tmp_path) -> None:
    _save(tmp_path, vc("u", "A"))
    outside = tmp_path / "draussen.vcf"
    outside.write_text(vc("x", "Draußen"), encoding="utf-8")
    link = _archive(tmp_path).directory / "20261222T120000000000Z-9.vcf"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks hier nicht erlaubt")
    assert [e.name for e in _archive(tmp_path).list_entries()] == ["A"]
    assert _archive(tmp_path).load(link.stem) is None


def test_symlink_check_without_symlink_rights(tmp_path) -> None:
    """Wie oben, auch dort wirksam, wo Windows keine Symlinks erlaubt."""
    key = _save(tmp_path, vc("u", "A"))
    with patch.object(Path, "is_symlink", return_value=True):
        assert _archive(tmp_path).load(key) is None
        assert _archive(tmp_path).list_entries() == []
