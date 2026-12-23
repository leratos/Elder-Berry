"""Tests für DeletedContactArchive (F17 E3, elder-berry#1906).

Inhalt wieder importierbar (vobject), Rolle/Notiz/Anrede enthalten, Rechte,
kein Personenname im Dateinamen, Aufräumen nach 30 Tagen, Fehler beim
Schreiben/Aufräumen.
"""

from __future__ import annotations

import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

vobject = pytest.importorskip("vobject", reason="vobject nicht installiert")

from elder_berry.tools.contact_store import ContactStore  # noqa: E402
from elder_berry.tools.deleted_contact_archive import (  # noqa: E402
    ARCHIVE_DIR_NAME,
    RETENTION_DAYS,
    DeletedContactArchive,
    DeletedContactArchiveError,
)

USER = "@u:m"
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path: Path):
    s = ContactStore(db_path=tmp_path / "contacts.db")
    yield s
    s.close()


def _archive(tmp_path: Path, now: datetime = NOW) -> DeletedContactArchive:
    return DeletedContactArchive(tmp_path / ARCHIVE_DIR_NAME, clock=lambda: now)


def test_for_store_lives_beside_contacts_db(store, tmp_path: Path) -> None:
    archive = DeletedContactArchive.for_store(store)
    assert archive is not None
    assert archive.directory == tmp_path / "deleted_contacts"


def test_for_store_without_real_path_is_none() -> None:
    assert DeletedContactArchive.for_store(MagicMock()) is None


def test_local_contact_roundtrip_keeps_role_notes_formality(store, tmp_path) -> None:
    c = store.add(
        USER,
        "Lisa Weber",
        role="Freundin",
        notes="mag Tulpen",
        formality="locker",
        phones='[{"type": "cell", "number": "0170 1"}]',
        address="Weg 1, 04109 Leipzig",
        vcard_uid="uuid-l",
    )
    path = _archive(tmp_path).save_contact(c)
    card = vobject.readOne(path.read_text(encoding="utf-8"))
    assert card.fn.value == "Lisa Weber"
    assert card.uid.value == "uuid-l"
    assert "[Rolle: Freundin]" in card.note.value
    assert "mag Tulpen" in card.note.value
    assert card.contents["x-elderberry-formality"][0].value == "locker"
    assert card.tel.value == "0170 1"


def test_nextcloud_text_is_stored_verbatim_with_photo(tmp_path) -> None:
    text = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:u\r\nFN:X\r\nPHOTO;ENCODING=b;TYPE=JPEG:QUJD\r\nEND:VCARD\r\n"
    path = _archive(tmp_path).save(7, text)
    assert path.read_bytes() == text.encode("utf-8")
    assert vobject.readOne(path.read_text(encoding="utf-8")).photo.value == b"ABC"


def test_filename_has_timestamp_and_id_but_no_name(store, tmp_path) -> None:
    c = store.add(USER, "Geheimer Name")
    path = _archive(tmp_path).save_contact(c)
    assert path.name == f"20261223T090000000000Z-{c.id}.vcf"
    assert "Geheim" not in path.name


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX-Rechte")
def test_permissions_dir_0700_file_0600(store, tmp_path) -> None:
    c = store.add(USER, "Lisa")
    path = _archive(tmp_path).save_contact(c)
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_write_error_raises_archive_error(tmp_path) -> None:
    blocker = tmp_path / "datei"
    blocker.write_text("x")
    archive = DeletedContactArchive(blocker / "sub", clock=lambda: NOW)
    with pytest.raises(DeletedContactArchiveError):
        archive.save(1, "BEGIN:VCARD\r\nEND:VCARD\r\n")


def test_empty_vcard_is_refused(tmp_path) -> None:
    with pytest.raises(DeletedContactArchiveError):
        _archive(tmp_path).save(1, "  ")


def test_two_saves_same_instant_do_not_overwrite(store, tmp_path) -> None:
    c = store.add(USER, "Lisa")
    archive = _archive(tmp_path)
    archive.save_contact(c)
    with pytest.raises(DeletedContactArchiveError):
        archive.save_contact(c)  # O_EXCL: nie still überschreiben


def test_cleanup_removes_only_older_than_30_days(tmp_path) -> None:
    old = _archive(tmp_path, NOW - timedelta(days=RETENTION_DAYS, minutes=1))
    young = _archive(tmp_path, NOW - timedelta(days=RETENTION_DAYS - 1))
    old_path = old.save(1, "BEGIN:VCARD\r\nEND:VCARD\r\n")
    young_path = young.save(2, "BEGIN:VCARD\r\nEND:VCARD\r\n")
    foreign = tmp_path / ARCHIVE_DIR_NAME / "notiz.txt"
    foreign.write_text("bleibt")

    assert _archive(tmp_path).cleanup() == 1
    assert not old_path.exists()
    assert young_path.exists()
    assert foreign.exists()


def test_cleanup_without_dir_is_noop(tmp_path) -> None:
    assert _archive(tmp_path).cleanup() == 0


def test_cleanup_error_never_raises(tmp_path) -> None:
    archive = _archive(tmp_path, NOW - timedelta(days=40))
    archive.save(1, "BEGIN:VCARD\r\nEND:VCARD\r\n")
    with patch.object(Path, "unlink", side_effect=PermissionError("gesperrt")):
        assert _archive(tmp_path).cleanup() == 0


def test_conversion_error_becomes_archive_error(store, tmp_path) -> None:
    """N1 (elder-berry#1920): defekter Kontakt -> DeletedContactArchiveError."""
    c = store.add(USER, "Kaputt", phones='[{"type": null, "number": "1"}]')
    with pytest.raises(DeletedContactArchiveError, match="AttributeError"):
        _archive(tmp_path).save_contact(c)


def test_filename_uid_gets_fresh_real_uid(store, tmp_path) -> None:
    """N2: Ersatz-UID href:<Datei> nie in die Sicherung."""
    c = store.add(USER, "Bert", vcard_uid="href:b")
    card = vobject.readOne(_archive(tmp_path).save_contact(c).read_text(encoding="utf-8"))
    assert card.uid.value.startswith("elderberry-restored-")
