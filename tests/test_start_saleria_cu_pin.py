"""Computer-Use bleibt auf COMPUTER_USE_MODEL gepinnt (Journal elder-berry#1503 E1 Punkt 3)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))
sys.path.insert(0, str(_PROJECT_ROOT / "src"))


def _run_init(monkeypatch) -> tuple[dict, MagicMock]:
    from start_saleria import _init_context_and_tools

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    secrets = MagicMock()
    secrets.get_or_none.return_value = None
    assistant = MagicMock()
    assistant._controller = MagicMock()
    cu_cls = MagicMock()
    with patch("elder_berry.actions.computer_use.ComputerUseController", cu_cls):
        tools = _init_context_and_tools(secrets, assistant, {})
    return tools, cu_cls


def test_cu_client_pinned_despite_anthropic_model_env(monkeypatch):
    from elder_berry.llm.anthropic_model import COMPUTER_USE_MODEL

    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-5-5")
    tools, cu_cls = _run_init(monkeypatch)

    cu_cls.assert_called_once()
    cu_client = cu_cls.call_args.kwargs["anthropic_client"]
    assert cu_client.model == COMPUTER_USE_MODEL
    # Gegenprobe: die uebrigen Anthropic-Pfade folgen ANTHROPIC_MODEL.
    assert tools["anthropic_client"].model == "claude-opus-5-5"
