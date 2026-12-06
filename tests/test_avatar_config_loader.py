"""Tests: avatar_config_loader -- Pfad-Resolution USER vs. DEFAULT.

Stellt sicher, dass der Loader den USER-Override-Pfad
(`~/.elder-berry/avatar_config.yaml`) vor dem getrackten DEFAULT-Template
priorisiert. Vermeidet den Bug aus dem 2026-05-20-Live-Test, wo
``update alles`` am dirty DEFAULT-File scheiterte.
"""

from __future__ import annotations

import yaml
import pytest

from elder_berry.avatar import avatar_config_loader as acl
from elder_berry.avatar.avatar_config_loader import (
    load_avatar_config,
    resolve_active_config_path,
)
from elder_berry.character.base import Emotion


_MINIMAL_CONFIG = {
    "emotions": {
        "neutral": {
            "body": "relaxed",
            "eye_left": "eye_left_open",
            "eye_right": "eye_right_open",
            "mouth": "mouth_neutral_close",
            "can_blink": True,
        }
    },
    "lip_sync": {"frames": {}, "interval": 0.18, "jitter": 0.03},
    "breathing": {"enabled": True, "speed": 1.0, "amplitude": 1.0},
    "idle_actions": [],
}


def _user_config_with_body(body_value: str) -> dict:
    """Variante von _MINIMAL_CONFIG mit anderem Body-Wert (Marker fuer den
    USER-Override-Pfad in Tests)."""
    return {
        **_MINIMAL_CONFIG,
        "emotions": {
            "neutral": {
                **_MINIMAL_CONFIG["emotions"]["neutral"],
                "body": body_value,
            }
        },
    }


@pytest.fixture
def patched_paths(tmp_path, monkeypatch):
    """Patcht DEFAULT_CONFIG_PATH + USER_CONFIG_PATH auf tmp_path.

    DEFAULT existiert mit _MINIMAL_CONFIG; USER existiert anfangs NICHT
    (jeder Test kann ihn explizit anlegen).
    """
    default = tmp_path / "default.yaml"
    user = tmp_path / "user.yaml"
    with open(default, "w", encoding="utf-8") as f:
        yaml.dump(_MINIMAL_CONFIG, f)
    monkeypatch.setattr(acl, "DEFAULT_CONFIG_PATH", default)
    monkeypatch.setattr(acl, "USER_CONFIG_PATH", user)
    return default, user


class TestResolveActiveConfigPath:
    def test_returns_default_when_user_missing(self, patched_paths):
        default, user = patched_paths
        assert not user.exists()
        assert resolve_active_config_path() == default

    def test_returns_user_when_present(self, patched_paths):
        _, user = patched_paths
        with open(user, "w", encoding="utf-8") as f:
            yaml.dump(_MINIMAL_CONFIG, f)
        assert resolve_active_config_path() == user

    def test_reevaluates_on_each_call(self, patched_paths):
        """Nach dem ersten Editor-Save sieht der naechste Aufruf sofort
        USER -- es darf kein Cache im Modul haengen."""
        default, user = patched_paths
        assert resolve_active_config_path() == default

        with open(user, "w", encoding="utf-8") as f:
            yaml.dump(_MINIMAL_CONFIG, f)
        assert resolve_active_config_path() == user


class TestLoadAvatarConfigResolution:
    def test_no_arg_uses_user_when_present(self, patched_paths):
        _, user = patched_paths
        with open(user, "w", encoding="utf-8") as f:
            yaml.dump(_user_config_with_body("user_body"), f)

        cfg = load_avatar_config()
        assert cfg is not None
        assert cfg.emotions[Emotion.NEUTRAL].body == "user_body"

    def test_no_arg_falls_back_to_default(self, patched_paths):
        _, user = patched_paths
        assert not user.exists()
        cfg = load_avatar_config()
        assert cfg is not None
        assert cfg.emotions[Emotion.NEUTRAL].body == "relaxed"

    def test_explicit_path_overrides_resolution(self, patched_paths):
        """Backward-Compat: ein expliziter Pfad ignoriert die Resolution
        komplett -- USER existiert, aber wir lesen trotzdem DEFAULT."""
        default, user = patched_paths
        with open(user, "w", encoding="utf-8") as f:
            yaml.dump(_user_config_with_body("user_body"), f)

        cfg = load_avatar_config(default)
        assert cfg is not None
        assert cfg.emotions[Emotion.NEUTRAL].body == "relaxed"

    def test_returns_none_when_both_missing(self, tmp_path, monkeypatch):
        missing_default = tmp_path / "nonexistent_default.yaml"
        missing_user = tmp_path / "nonexistent_user.yaml"
        monkeypatch.setattr(acl, "DEFAULT_CONFIG_PATH", missing_default)
        monkeypatch.setattr(acl, "USER_CONFIG_PATH", missing_user)
        assert load_avatar_config() is None

    def test_no_arg_falls_back_to_default_when_user_invalid_yaml(self, patched_paths):
        """USER existiert aber ist syntaktisch kaputt -> Loader nimmt
        DEFAULT statt still auf hardcoded zu degradieren (Codex P2)."""
        _, user = patched_paths
        # Bewusst kaputtes YAML
        user.write_text(
            "emotions:\n  neutral: {body: ['unclosed",
            encoding="utf-8",
        )

        cfg = load_avatar_config()
        assert cfg is not None
        # Werte stammen aus DEFAULT (= _MINIMAL_CONFIG)
        assert cfg.emotions[Emotion.NEUTRAL].body == "relaxed"

    def test_no_arg_falls_back_to_default_when_user_misses_required_fields(
        self, patched_paths
    ):
        """USER ist valides YAML aber semantisch leer (keine 'emotions'-
        Dict-Substanz) -> _parse_config liefert leere Emotions, der Loader
        gibt das zurueck. Wir testen den syntaktisch kaputten Pfad
        gesondert -- dieser Test dokumentiert das aktuelle Verhalten."""
        _, user = patched_paths
        # Leeres YAML -> data ist None, _load_one returnt None,
        # Fallback auf DEFAULT
        user.write_text("", encoding="utf-8")

        cfg = load_avatar_config()
        assert cfg is not None
        assert cfg.emotions[Emotion.NEUTRAL].body == "relaxed"

    def test_explicit_path_does_not_fall_back(self, patched_paths, tmp_path):
        """Bei expliziter Pfad-Angabe wird KEIN Fallback auf DEFAULT
        gemacht -- der Caller hat eine bewusste Wahl getroffen."""
        broken = tmp_path / "broken.yaml"
        broken.write_text("not: [valid: yaml: {{", encoding="utf-8")
        assert load_avatar_config(broken) is None


def test_idle_action_brows_parsed(tmp_path) -> None:
    """``brows`` einer Idle-Aktion (V2-Rig, #1696) wird gelesen, sonst None."""
    data = {
        **_MINIMAL_CONFIG,
        "idle_actions": [
            {"name": "brow_raise", "brows": "brow_raise", "duration": 1.4},
            {"name": "soft_close", "eye_left": "a", "eye_right": "b"},
        ],
    }
    path = tmp_path / "avatar_config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    config = load_avatar_config(path)
    assert config is not None
    raise_action, close_action = config.idle_actions
    assert raise_action.brows == "brow_raise"
    assert raise_action.eye_left is None
    assert close_action.brows is None


class TestRendererSwitch:
    """``renderer: legacy | v2`` (elder-berry#1704)."""

    def _load(self, tmp_path, value):
        data = dict(_MINIMAL_CONFIG)
        if value is not None:
            data["renderer"] = value
        path = tmp_path / "avatar_config.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return load_avatar_config(path)

    def test_missing_is_legacy(self, tmp_path) -> None:
        assert self._load(tmp_path, None).renderer == "legacy"

    @pytest.mark.parametrize(("value", "expected"), [("v2", "v2"), (" V2 ", "v2")])
    def test_v2(self, tmp_path, value, expected) -> None:
        assert self._load(tmp_path, value).renderer == expected

    def test_unknown_value_is_legacy_with_warning(self, tmp_path, caplog) -> None:
        assert self._load(tmp_path, "v3").renderer == "legacy"
        assert "unbekannter renderer" in caplog.text

    def test_tracked_default_is_v2(self) -> None:
        """M2-Freigabe (2026-12-04): V2 ist getrackter Standard."""
        config = load_avatar_config(acl.DEFAULT_CONFIG_PATH)
        assert config is not None and config.renderer == "v2"

    def test_configured_renderer_follows_user_override(
        self, tmp_path, monkeypatch
    ) -> None:
        user = tmp_path / "user.yaml"
        user.write_text(
            yaml.safe_dump({**_MINIMAL_CONFIG, "renderer": "v2"}), encoding="utf-8"
        )
        monkeypatch.setattr(acl, "USER_CONFIG_PATH", user)
        assert acl.configured_renderer() == "v2"
        user.unlink()
        assert acl.configured_renderer() == "v2"  # DEFAULT-Chain (getrackt)

    def test_configured_renderer_without_any_config(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(acl, "USER_CONFIG_PATH", tmp_path / "none_user.yaml")
        monkeypatch.setattr(acl, "DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        assert acl.configured_renderer() == "legacy"


class TestEffectiveConfigPrecedence:
    """Pack-Config vor USER → DEFAULT, wie im Bestandsrenderer (#1704, Codex P2)."""

    def _write(self, path, renderer):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump({**_MINIMAL_CONFIG, "renderer": renderer}), encoding="utf-8"
        )

    def test_pack_config_wins_over_user(self, tmp_path, monkeypatch) -> None:
        user = tmp_path / "user.yaml"
        self._write(user, "legacy")
        monkeypatch.setattr(acl, "USER_CONFIG_PATH", user)
        pack = tmp_path / "pack"
        self._write(pack / "avatar_config.yaml", "v2")
        assert acl.configured_renderer(pack) == "v2"
        assert acl.configured_renderer() == "legacy"

    def test_pack_without_config_uses_chain(self, tmp_path, monkeypatch) -> None:
        user = tmp_path / "user.yaml"
        self._write(user, "v2")
        monkeypatch.setattr(acl, "USER_CONFIG_PATH", user)
        assert acl.configured_renderer(tmp_path / "empty_pack") == "v2"

    def test_default_pack_dir_uses_chain(self, tmp_path, monkeypatch) -> None:
        """Der getrackte Ordner selbst zählt nicht als Pack (USER gilt)."""
        user = tmp_path / "user.yaml"
        self._write(user, "v2")
        monkeypatch.setattr(acl, "USER_CONFIG_PATH", user)
        assert acl.configured_renderer(acl.DEFAULT_CONFIG_PATH.parent) == "v2"
