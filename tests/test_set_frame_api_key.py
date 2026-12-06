"""Tests fuer scripts/set_frame_api_key.py (Phase 111, E6, Ae6c)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from elder_berry.core.secret_store import SecretStore

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "set_frame_api_key.py"
_spec = importlib.util.spec_from_file_location("set_frame_api_key", _SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

KEY = "sk-proj-0123456789ABCDEFGHIJ"


def _answers(*values):
    it = iter(values)
    return lambda _prompt: next(it)


def test_sets_key_for_provider_without_echo(tmp_path, capsys):
    base = tmp_path / "eb"
    code = cli.main(
        ["--provider", "openai", "--base-dir", str(base)], ask=_answers(KEY, KEY)
    )
    assert code == cli.EXIT_OK
    store = SecretStore(base, use_keyring=False)
    assert store.get("openai_frame_api_key") == KEY
    assert not store.has("openrouter_frame_api_key")
    out = capsys.readouterr()
    assert KEY not in out.out + out.err
    assert (base / "secret.key").exists()


def test_check_and_delete(tmp_path, capsys):
    base = tmp_path / "eb"
    cli.main(
        ["--provider", "openrouter", "--base-dir", str(base)], ask=_answers(KEY, KEY)
    )
    assert (
        cli.main(["--provider", "openrouter", "--check", "--base-dir", str(base)]) == 0
    )
    out = capsys.readouterr().out
    assert "gesetzt" in out and KEY not in out and KEY[:-4] not in out
    assert (
        cli.main(["--provider", "openrouter", "--delete", "--base-dir", str(base)]) == 0
    )
    assert (
        cli.main(["--provider", "openrouter", "--check", "--base-dir", str(base)]) == 2
    )


@pytest.mark.parametrize("answers", [("kurz", "kurz"), (KEY, KEY + "x"), ("", "")])
def test_rejects_short_or_mismatching_input(tmp_path, answers):
    base = tmp_path / "eb"
    code = cli.main(
        ["--provider", "openai", "--base-dir", str(base)], ask=_answers(*answers)
    )
    assert code == cli.EXIT_INPUT
    assert not (base / "secrets.enc").exists()


def test_aborts_when_secrets_enc_exists_without_key_file(tmp_path, capsys):
    """Ae6c: Keyring-verschluesselter Bestand darf nicht ueberschrieben werden."""
    base = tmp_path / "eb"
    base.mkdir()
    (base / "secrets.enc").write_bytes(b"keyring-bestand")

    def never(_prompt):
        raise AssertionError("darf nicht fragen")

    code = cli.main(["--provider", "openai", "--base-dir", str(base)], ask=never)
    assert code == cli.EXIT_MISMATCH
    assert (base / "secrets.enc").read_bytes() == b"keyring-bestand"
    assert not (base / "secret.key").exists()
    assert "Abbruch" in capsys.readouterr().err
