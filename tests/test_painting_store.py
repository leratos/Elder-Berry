"""Tests fuer PaintingStore (Phase 111, E5, §4.7): atomar, Dateiname, voller Speicher."""

from __future__ import annotations

import logging
from datetime import datetime

from elder_berry.room_display.portrait.painting_store import PaintingStore

FIXED = datetime(2026, 12, 31, 23, 58, 7)


def _store(tmp_path, free=10**12, **kwargs):
    return PaintingStore(
        tmp_path / "paintings",
        now=lambda: FIXED,
        free_bytes=lambda _path: free,
        **kwargs,
    )


def test_saves_with_timestamp_and_scene_name(tmp_path):
    store = _store(tmp_path)
    path = store.save(b"PNGDATA", "s1_moonlit_parlour")
    assert path is not None
    assert path.name == "20261231-235807_s1_moonlit_parlour.png"
    assert path.read_bytes() == b"PNGDATA"
    assert store.count() == 1


def test_same_second_gets_suffix_and_jpeg_extension(tmp_path):
    store = _store(tmp_path)
    first = store.save(b"a", "demo_s2", "image/jpeg")
    second = store.save(b"b", "demo_s2", "image/jpeg")
    assert first is not None and second is not None
    assert second.name == "20261231-235807_demo_s2-2.jpg"
    assert store.count() == 2


def test_unsafe_scene_id_is_sanitized(tmp_path):
    path = _store(tmp_path).save(b"x", "../../etc/Passwd")
    assert path is not None
    assert path.parent == tmp_path / "paintings"
    assert "/" not in path.name and ".." not in path.name


def test_no_save_when_disk_nearly_full(tmp_path, caplog):
    store = _store(tmp_path, free=150 * 1024 * 1024, min_free_mb=200)
    with caplog.at_level(logging.WARNING):
        assert store.save(b"x" * 100, "s1") is None
    assert "nicht gespeichert" in caplog.text
    assert store.count() == 0


def test_atomic_no_tmp_left_and_stale_tmp_cleaned(tmp_path):
    store = _store(tmp_path)
    store.prepare()
    stale = store.directory / ".20261231-000000_s1.png.tmp"
    stale.write_bytes(b"halb")
    store.prepare()
    assert not stale.exists()
    store.save(b"voll", "s1")
    assert [p.name for p in store.directory.iterdir() if p.name.endswith(".tmp")] == []


def test_write_error_returns_none_and_removes_tmp(tmp_path, monkeypatch, caplog):
    store = _store(tmp_path)
    store.prepare()

    def boom(*_args, **_kwargs):
        raise OSError("platt")

    monkeypatch.setattr(
        "elder_berry.room_display.portrait.painting_store.os.replace", boom
    )
    with caplog.at_level(logging.WARNING):
        assert store.save(b"x", "s1") is None
    assert list(store.directory.iterdir()) == []


def test_empty_data_not_saved(tmp_path):
    assert _store(tmp_path).save(b"", "s1") is None


def test_file_is_private_to_service_user(tmp_path):
    """Gemaelde zeigen Gaeste: 0o600 statt weltlesbar (CodeQL, #438)."""
    import os
    import stat

    import pytest

    if os.name != "posix":
        pytest.skip("Dateirechte nur unter POSIX pruefbar")
    store = _store(tmp_path)
    store.prepare()
    path = store.save(b"png", "s1")
    assert path is not None
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0


def test_fsync_error_removes_tmp(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.prepare()

    def boom(_fd):
        raise OSError("fsync")

    monkeypatch.setattr(
        "elder_berry.room_display.portrait.painting_store.os.fsync", boom
    )
    assert store.save(b"x", "s1") is None
    assert list(store.directory.iterdir()) == []


def test_interrupt_during_write_removes_tmp_and_propagates(tmp_path, monkeypatch):
    import pytest

    store = _store(tmp_path)
    store.prepare()

    def interrupt(_fd):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        "elder_berry.room_display.portrait.painting_store.os.fsync", interrupt
    )
    with pytest.raises(KeyboardInterrupt):
        store.save(b"x", "s1")
    assert list(store.directory.iterdir()) == []
