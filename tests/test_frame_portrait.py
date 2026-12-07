"""Tests fuer frame_portrait (Phase 111, E5): genau ein Anbieter, Rahmen-Schluessel."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import pytest

from elder_berry.core.secret_store import SecretStore
from elder_berry.llm.openai_image_generator import OpenAIImageGenerator
from elder_berry.llm.openrouter_image_generator import OpenRouterImageGenerator
from elder_berry.room_display.frame_config import load_frame_config
from elder_berry.room_display.frame_portrait import (
    OPENAI_FRAME_KEY,
    OPENROUTER_FRAME_KEY,
    SecretStoreMismatchError,
    build_generator,
    open_frame_secret_store,
)
from elder_berry.room_display.portrait.demo_image_generator import DemoImageGenerator
from elder_berry.room_display.portrait.scene_catalog import SceneCatalog

OR_KEY = "sk-or-v1-RAHMENTESTSCHLUESSEL000"
OA_KEY = "sk-proj-RAHMENTESTSCHLUESSEL000"


@pytest.fixture
def portrait_config(tmp_path):
    return load_frame_config(user_path=tmp_path / "keiner.yaml").portrait


@pytest.fixture
def store(tmp_path):
    secret_store = SecretStore(tmp_path / "eb", use_keyring=False)
    (tmp_path / "eb").mkdir()
    secret_store.set(OPENROUTER_FRAME_KEY, OR_KEY)
    secret_store.set(OPENAI_FRAME_KEY, OA_KEY)
    secret_store.set("openrouter_api_key", "sk-or-STAMMSCHLUESSEL-NICHT-NEHMEN")
    return secret_store


def _build(config, store):
    return build_generator(
        config, SceneCatalog.load(), secret_store_factory=lambda: store
    )


def test_default_is_openrouter_with_frame_key(portrait_config, store):
    setup = _build(portrait_config, store)
    assert setup.label == "openrouter"
    assert isinstance(setup.generator, OpenRouterImageGenerator)
    assert setup.generator._api_key == OR_KEY
    setup.close()


def test_openai_direct_uses_its_own_key_and_scenes_settings(portrait_config, store):
    setup = _build(replace(portrait_config, provider="openai"), store)
    generator = setup.generator
    assert isinstance(generator, OpenAIImageGenerator)
    assert generator._api_key == OA_KEY
    assert (generator._model, generator._quality, generator._size) == (
        "gpt-image-2.6-flare",
        "low",
        "1536x864",
    )
    setup.close()


def test_missing_key_gives_no_generator_and_no_fallback_provider(
    portrait_config, tmp_path, caplog
):
    empty = SecretStore(tmp_path / "leer", use_keyring=False)
    (tmp_path / "leer").mkdir()
    empty.set(OPENROUTER_FRAME_KEY, OR_KEY)  # nur OpenRouter gesetzt
    with caplog.at_level(logging.ERROR):
        setup = _build(replace(portrait_config, provider="openai"), empty)
    assert setup.generator is None  # KEINE Weiterleitung an OpenRouter
    assert "Kein Rahmen-Schluessel fuer Anbieter openai" in caplog.text
    assert OR_KEY not in caplog.text


def test_demo_needs_no_key(portrait_config):
    def no_store():
        raise AssertionError("Demo darf den SecretStore nicht oeffnen")

    setup = build_generator(
        replace(portrait_config, provider="demo"),
        SceneCatalog.load(),
        secret_store_factory=no_store,
    )
    assert isinstance(setup.generator, DemoImageGenerator)


def test_broken_store_does_not_crash(portrait_config, caplog):
    def broken():
        raise SecretStoreMismatchError("secrets.enc ohne secret.key")

    with caplog.at_level(logging.ERROR):
        setup = build_generator(
            portrait_config, SceneCatalog.load(), secret_store_factory=broken
        )
    assert setup.generator is None


def test_open_store_refuses_keyring_encrypted_file(tmp_path: Path):
    base = tmp_path / "eb"
    base.mkdir()
    (base / "secrets.enc").write_bytes(b"verschluesselt-mit-keyring")
    with pytest.raises(SecretStoreMismatchError):
        open_frame_secret_store(base)
    assert not (base / "secret.key").exists()  # kein neuer Schluessel angelegt


def test_open_store_fresh_directory_ok(tmp_path: Path):
    store = open_frame_secret_store(tmp_path / "neu")
    assert store.key_path == tmp_path / "neu" / "secret.key"


def test_frame_portrait_and_key_cli_import_without_pygame():
    """Windows-CI ohne [frame]-Extras: Schluessel-CLI und Anbieter-Bau
    duerfen pygame nicht laden (#438)."""
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    code = (
        "import sys; sys.modules['pygame'] = None; "
        "import elder_berry.room_display.frame_portrait as fp; "
        "import elder_berry.room_display.portrait.demo_image_generator; "
        "import importlib.util as u; "
        f"spec = u.spec_from_file_location('k', r'{root / 'scripts' / 'set_frame_api_key.py'}'); "
        "m = u.module_from_spec(spec); spec.loader.exec_module(m); "
        "print(fp.DEMO_PORTRAIT.name)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "demo_portraet.jpg"
