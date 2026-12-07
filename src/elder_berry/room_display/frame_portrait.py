"""frame_portrait -- Wiring des Portrait-Modus im Profil "frame" (Phase 111, E5).

* :func:`build_generator`: genau EIN Anbieter pro Rahmen (``portrait.provider``),
  Schluessel aus dem Rahmen-SecretStore, keine automatische Weiterleitung an
  einen zweiten Anbieter (#1767).
* :func:`build_portrait_mode`: Zustandsmaschine, Worker, Ablage und Modus.

Schluessel (§4.6, Ae6): ``openrouter_frame_api_key`` bzw.
``openai_frame_api_key`` -- bewusst getrennt von den Stammschluesseln
``openrouter_api_key``/Anthropic. SecretStore mit ``use_keyring=False``
(deterministisch ``~/.elder-berry/secret.key``, auch unter systemd ohne
Session-Bus). Existiert ``secrets.enc``, aber ``secret.key`` fehlt, wird der
Store NICHT geoeffnet: Er wuerde still einen neuen Schluessel anlegen und den
Bestand unlesbar machen (Ae6b).
"""

from __future__ import annotations

import io
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from elder_berry.llm.image_generator import ImageGenerator
from elder_berry.room_display.portrait.landhaus_assets import (
    LANDHAUS_ASSETS_DIR as DEFAULT_ASSETS_DIR,
)
from elder_berry.room_display.portrait.scene_catalog import SceneCatalog
from elder_berry.room_display.portrait_config import PortraitConfig

logger = logging.getLogger(__name__)

OPENROUTER_FRAME_KEY = "openrouter_frame_api_key"
OPENAI_FRAME_KEY = "openai_frame_api_key"
SECRET_NAMES = {"openrouter": OPENROUTER_FRAME_KEY, "openai": OPENAI_FRAME_KEY}
DEMO_PORTRAIT = DEFAULT_ASSETS_DIR / "demo_portraet.jpg"


class SecretStoreMismatchError(RuntimeError):
    """``secrets.enc`` ohne ``secret.key``: Store nicht oeffnen (Ae6b)."""


def open_frame_secret_store(base_dir: Path | None = None) -> Any:
    """SecretStore des Rahmens (Datei-Schluessel, kein Keyring).

    Raises:
        SecretStoreMismatchError: ``secrets.enc`` existiert, ``secret.key`` fehlt.
    """
    from elder_berry.core.secret_store import DEFAULT_BASE_DIR, SecretStore

    directory = base_dir or DEFAULT_BASE_DIR
    store = SecretStore(directory, use_keyring=False)
    if store.secrets_path.exists() and not store.key_path.exists():
        raise SecretStoreMismatchError(
            f"{store.secrets_path} existiert, {store.key_path} fehlt -- vermutlich "
            "mit Keyring-Schluessel verschluesselt. Abbruch, damit der Bestand "
            "lesbar bleibt (Ae6)."
        )
    return store


@dataclass
class GeneratorSetup:
    generator: ImageGenerator | None
    label: str
    close: Callable[[], None]


def build_generator(
    config: PortraitConfig,
    catalog: SceneCatalog,
    *,
    secret_store_factory: Callable[[], Any] = open_frame_secret_store,
    stop_event: threading.Event | None = None,
) -> GeneratorSetup:
    """Anbieter laut ``portrait.provider``; ``generator=None`` ohne Schluessel."""
    if config.provider == "demo":
        from elder_berry.room_display.portrait.demo_image_generator import (
            DemoImageGenerator,
        )

        demo = DemoImageGenerator(
            DEMO_PORTRAIT,
            delay_s=config.demo_delay_s,
            outcome=config.demo_outcome,
            stop_event=stop_event,
        )
        logger.warning(
            "Bildanbieter: DEMO (%s) -- keine Netzanfrage, kein echtes Portraet.", demo
        )
        return GeneratorSetup(demo, "demo", lambda: None)

    secret_name = SECRET_NAMES[config.provider]
    try:
        store = secret_store_factory()
        api_key = store.get_or_none(secret_name)
    except SecretStoreMismatchError as exc:
        logger.error("Rahmen-Schluessel nicht lesbar: %s", exc)
        return GeneratorSetup(None, config.provider, lambda: None)
    except Exception as exc:  # noqa: BLE001 -- defekter Store darf den Rahmen nicht stoppen
        logger.error("Rahmen-SecretStore nicht lesbar (%s).", type(exc).__name__)
        return GeneratorSetup(None, config.provider, lambda: None)
    if not api_key:
        # Bewusst ohne Secret-Namen im Log (CodeQL clear-text-logging, vgl.
        # SecretStore.set); der Anbieter reicht fuer die Diagnose.
        logger.error(
            "Kein Rahmen-Schluessel fuer Anbieter %s -- Ausloesungen enden im "
            "Rueckfall. Setzen: python scripts/set_frame_api_key.py --provider %s",
            config.provider,
            config.provider,
        )
        return GeneratorSetup(None, config.provider, lambda: None)

    generation = catalog.generation
    if config.provider == "openai":
        from elder_berry.llm.openai_image_generator import OpenAIImageGenerator

        direct = generation.openai_direct
        if direct is None:
            logger.error(
                "scenes.yaml: generation.openai_direct fehlt -- kein Generator."
            )
            return GeneratorSetup(None, "openai", lambda: None)
        openai = OpenAIImageGenerator(
            api_key,
            model=direct.model,
            quality=direct.quality,
            size=direct.size,
            timeout_s=config.timeout_s,
        )
        logger.info("Bildanbieter: OpenAI direkt (%s).", openai)
        return GeneratorSetup(openai, "openai", openai.close)

    from elder_berry.llm.openrouter_image_generator import OpenRouterImageGenerator

    openrouter = OpenRouterImageGenerator(
        api_key,
        model=generation.model,
        quality=generation.quality,
        provider_options=generation.provider_options,
        timeout_s=config.timeout_s,
    )
    logger.info("Bildanbieter: OpenRouter (%s).", openrouter)
    return GeneratorSetup(openrouter, "openrouter", openrouter.close)


def decode_painting(data: bytes, media_type: str | None) -> Any:
    """Bildbytes -> pygame-Surface (ohne ``convert``; laeuft im Worker-Thread)."""
    import pygame

    hint = "bild.jpg" if media_type == "image/jpeg" else "bild.png"
    try:
        return pygame.image.load(io.BytesIO(data), hint)
    except pygame.error as exc:
        raise ValueError(f"Bild nicht lesbar: {exc}") from exc


@dataclass
class PortraitSetup:
    mode: Any
    close: Callable[[], None]


def build_portrait_mode(
    config: Any,
    proximity_provider: Any,
    pipeline: Any,
    *,
    catalog: SceneCatalog | None = None,
    secret_store_factory: Callable[[], Any] = open_frame_secret_store,
    assets_dir: Path = DEFAULT_ASSETS_DIR,
) -> PortraitSetup:
    """Baut den Portrait-Modus aus der FrameConfig (``config``).

    ``proximity_provider``/``pipeline`` duerfen ``None`` sein (Hardware fehlt).
    """
    from elder_berry.room_display.portrait.painting_store import PaintingStore
    from elder_berry.room_display.portrait.portrait_mode import PortraitMode
    from elder_berry.room_display.portrait.portrait_state_machine import (
        PortraitStateMachine,
        PortraitTimings,
    )
    from elder_berry.room_display.portrait.portrait_worker import PortraitWorker

    portrait: PortraitConfig = config.portrait
    catalog = catalog if catalog is not None else SceneCatalog.load()
    stop_event = threading.Event()
    generator = build_generator(
        portrait,
        catalog,
        secret_store_factory=secret_store_factory,
        stop_event=stop_event,
    )
    store = PaintingStore(portrait.paintings_dir, min_free_mb=portrait.min_free_mb)
    try:
        store.prepare()
        logger.info("Gemaelde-Ablage %s: %d vorhanden.", store.directory, store.count())
    except OSError as exc:
        logger.warning(
            "Gemaelde-Ablage nicht nutzbar (%s) -- es wird nicht gespeichert.", exc
        )
    worker = PortraitWorker(
        pipeline,
        catalog,
        generator.generator,
        store,
        decode=decode_painting,
        flash_capture_delay_s=portrait.flash_capture_delay_s,
        scene_prefix="demo_" if generator.label == "demo" else "",
    )
    machine = PortraitStateMachine(
        PortraitTimings(
            timeout_s=portrait.timeout_s,
            rearm_away_s=portrait.rearm_away_s,
            min_cycle_s=portrait.min_cycle_s,
            hourly_limit=portrait.hourly_limit,
            reveal_min_s=portrait.reveal_min_s,
            reveal_max_s=portrait.reveal_max_s,
            cooldown_s=config.display.transition_s,
            idle_variant_min_s=portrait.idle_variant_min_s,
            idle_variant_max_s=portrait.idle_variant_max_s,
            idle_variant_s=portrait.idle_variant_s,
        )
    )
    logger.info(
        "Portrait: Anbieter=%s Zeitlimit=%.0fs Obergrenze=%d/h Szenen=%d Sensor=%s Kamera=%s",
        generator.label,
        portrait.timeout_s,
        portrait.hourly_limit,
        len(catalog.scenes),
        "ja" if proximity_provider is not None else "nein",
        "ja" if pipeline is not None else "nein",
    )
    mode = PortraitMode(
        machine,
        worker,
        proximity_provider,
        timeout_s=portrait.timeout_s,
        idle_variant_s=portrait.idle_variant_s,
        assets_dir=assets_dir,
    )

    def close() -> None:
        stop_event.set()
        generator.close()

    return PortraitSetup(mode=mode, close=close)
