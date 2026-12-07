"""Sektion ``portrait`` der frame_config (Phase 111, E5).

Anbieterwahl (genau einer pro Rahmen, #1767), Zeiten der Zustandsmaschine
(§4.4), Gemaelde-Ablage (§4.7) und Leerlauf-Variante. Ungueltige Werte
brechen mit ``FrameConfigError`` ab (Muster E2-E4).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from elder_berry.room_display.config_values import (
    FrameConfigError,
    int_in_range,
    number_in_range,
    section,
)
from elder_berry.room_display.portrait.demo_image_generator import DEMO_OUTCOMES

#: openrouter = bestehende Anbindung, openai = direkte OpenAI Image API,
#: demo = keine Netzanfrage (Abnahmen ohne Kosten).
PROVIDERS = ("openrouter", "openai", "demo")


@dataclass(frozen=True)
class PortraitConfig:
    provider: str
    demo_delay_s: float
    demo_outcome: str
    timeout_s: float
    rearm_away_s: float
    min_cycle_s: float
    hourly_limit: int
    reveal_min_s: float
    reveal_max_s: float
    idle_variant_min_s: float
    idle_variant_max_s: float
    idle_variant_s: float
    flash_capture_delay_s: float
    paintings_dir: Path
    min_free_mb: int


def parse_portrait(data: Mapping[str, Any], source: str) -> PortraitConfig:
    p = section(data, "portrait", source)
    w = f"{source}: portrait"
    provider = p.get("provider")
    if provider not in PROVIDERS:
        raise FrameConfigError(
            f"{w}.provider muss eins von {list(PROVIDERS)} sein (war: {provider!r})"
        )
    outcome = p.get("demo_outcome", "ok")
    if outcome not in DEMO_OUTCOMES:
        raise FrameConfigError(
            f"{w}.demo_outcome muss eins von {sorted(DEMO_OUTCOMES)} sein "
            f"(war: {outcome!r})"
        )
    paintings = p.get("paintings_dir")
    if not isinstance(paintings, str) or not paintings.strip():
        raise FrameConfigError(f"{w}.paintings_dir muss ein Pfad sein")
    config = PortraitConfig(
        provider=str(provider),
        demo_delay_s=number_in_range(
            p.get("demo_delay_s"), f"{w}.demo_delay_s", 0, 300
        ),
        demo_outcome=str(outcome),
        timeout_s=number_in_range(p.get("timeout_s"), f"{w}.timeout_s", 5, 300),
        rearm_away_s=number_in_range(
            p.get("rearm_away_s"), f"{w}.rearm_away_s", 0, 120
        ),
        min_cycle_s=number_in_range(p.get("min_cycle_s"), f"{w}.min_cycle_s", 0, 600),
        hourly_limit=int_in_range(p.get("hourly_limit"), f"{w}.hourly_limit", 1, 1000),
        reveal_min_s=number_in_range(
            p.get("reveal_min_s"), f"{w}.reveal_min_s", 1, 600
        ),
        reveal_max_s=number_in_range(
            p.get("reveal_max_s"), f"{w}.reveal_max_s", 1, 600
        ),
        idle_variant_min_s=number_in_range(
            p.get("idle_variant_min_s"), f"{w}.idle_variant_min_s", 1, 3600
        ),
        idle_variant_max_s=number_in_range(
            p.get("idle_variant_max_s"), f"{w}.idle_variant_max_s", 1, 3600
        ),
        idle_variant_s=number_in_range(
            p.get("idle_variant_s"), f"{w}.idle_variant_s", 0, 60
        ),
        flash_capture_delay_s=number_in_range(
            p.get("flash_capture_delay_s"), f"{w}.flash_capture_delay_s", 0, 2
        ),
        paintings_dir=Path(paintings).expanduser(),
        min_free_mb=int_in_range(p.get("min_free_mb"), f"{w}.min_free_mb", 0, 100_000),
    )
    if config.reveal_max_s < config.reveal_min_s:
        raise FrameConfigError(f"{w}.reveal_max_s muss >= reveal_min_s sein")
    if config.idle_variant_max_s < config.idle_variant_min_s:
        raise FrameConfigError(
            f"{w}.idle_variant_max_s muss >= idle_variant_min_s sein"
        )
    return config
