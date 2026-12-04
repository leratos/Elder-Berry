#!/usr/bin/env python3
"""Prüft die wirksame Saleria-V2-Auswahl auf diesem Rechner (elder-berry#1704).

Gedacht für Server, Tower und Pi vor und nach dem Umschalten:

- wirksame Avatar-Config (USER-Override oder getrackter Default) und ihr
  ``renderer`` (``legacy``/``v2``)
- V2-Manifest-Version und SHA-256-Prüfung aller Ebenen
- Abdeckungsmatrix: welche Emotionen, Idle-Aktionen und Lip-Sync-Münder V2
  zeichnet und wo der Bestand übernimmt
- optional Beispiel-Selfies über denselben Weg wie der Befehl ``avatar``

Verwendung:
    python scripts/avatar_v2_check.py
    python scripts/avatar_v2_check.py --render ~/selfie_check --emotion neutral angry

Rendert ohne Fenster und ohne ``pygame.init`` (kein Mixer).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

logger = logging.getLogger("elder_berry.avatar_v2_check")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--render",
        type=Path,
        default=None,
        help="Ordner für Beispiel-Selfies (wird angelegt)",
    )
    parser.add_argument(
        "--emotion",
        nargs="+",
        default=["neutral", "angry"],
        help="Emotionen für --render (default: neutral angry)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    from elder_berry.avatar.avatar_config_loader import (
        load_avatar_config,
        resolve_active_config_path,
    )
    from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigAssetError, RigManifest
    from elder_berry.avatar.v2_coverage import coverage_rows, format_rows

    config_path = resolve_active_config_path()
    config = load_avatar_config()
    logger.info("Wirksame Avatar-Config: %s", config_path)
    if config is None:
        logger.error("Avatar-Config nicht ladbar -- Bestand nutzt hardcoded Defaults")
        return 1
    logger.info("renderer: %s", config.renderer)

    try:
        manifest = RigManifest.load(DEFAULT_RIG_DIR)
        manifest.verify_files()
    except RigAssetError as exc:
        logger.error("V2-Assets fehlerhaft: %s -- V2 fällt auf den Bestand zurück", exc)
        manifest = None
    else:
        logger.info(
            "V2-Manifest: %s (%d Ebenen, Prüfsummen ok)",
            manifest.version,
            len(manifest.layers),
        )

    if manifest is not None:
        for line in format_rows(coverage_rows(config, manifest)):
            logger.info("Abdeckung: %s", line)

    if args.render is not None:
        return _render(args.render, args.emotion)
    return 0


def _render(directory: Path, emotions: list[str]) -> int:
    from elder_berry.avatar.layered_renderer import LayeredSpriteRenderer
    from elder_berry.avatar.selfie import render_selfie
    from elder_berry.character.base import Emotion

    directory.mkdir(parents=True, exist_ok=True)
    legacy = LayeredSpriteRenderer()
    for name in emotions:
        try:
            emotion = Emotion(name)
        except ValueError:
            logger.error("Unbekannte Emotion: %s", name)
            return 2
        target = directory / f"selfie_{emotion.value}.png"
        result = render_selfie(target, emotion, legacy)
        logger.info(
            "Selfie %s: %s%s -> %s",
            emotion.value,
            result.render_path,
            f" ({result.reason})" if result.reason else "",
            target,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
