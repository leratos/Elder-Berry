"""CLI: Bild-API-Schluessel des Rahmen-Pi setzen (Phase 111, E6, §4.6/Ae6).

Verwendung (auf dem Rahmen-Pi, als Dienstbenutzer)::

    .venv/bin/python scripts/set_frame_api_key.py --provider openrouter
    .venv/bin/python scripts/set_frame_api_key.py --provider openai
    .venv/bin/python scripts/set_frame_api_key.py --provider openai --check
    .venv/bin/python scripts/set_frame_api_key.py --provider openai --delete

Der Schluessel wird per ``getpass`` verdeckt abgefragt (nicht in der
Shell-History, nicht im Log) und unter ``openrouter_frame_api_key`` bzw.
``openai_frame_api_key`` im SecretStore des Rahmens abgelegt -- getrennt von
den Stammschluesseln. SecretStore mit ``use_keyring=False``
(``~/.elder-berry/secret.key``), damit SSH-Session und systemd-Dienst
denselben Schluessel lesen.

Abbruch (Exit 3), wenn ``secrets.enc`` existiert, ``secret.key`` aber fehlt:
Dann waere der Bestand mit einem Keyring-Schluessel verschluesselt, und ein
neuer Dateischluessel wuerde ihn unlesbar machen (Ae6b).

``--check`` zeigt nur, OB ein Schluessel gesetzt ist (Laenge, letzte vier
Zeichen maskiert), nie den Wert.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "src"))

from elder_berry.room_display.frame_portrait import (  # noqa: E402
    SECRET_NAMES,
    SecretStoreMismatchError,
    open_frame_secret_store,
)

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_MISMATCH = 3
_MIN_KEY_LENGTH = 20


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Setzt den Bild-API-Schluessel des Rahmen-Pi im SecretStore."
    )
    parser.add_argument("--provider", choices=sorted(SECRET_NAMES), required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="nur pruefen, ob gesetzt")
    action.add_argument("--delete", action="store_true", help="Schluessel entfernen")
    parser.add_argument(
        "--base-dir", type=Path, default=None, help="SecretStore-Verzeichnis (Tests)"
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    ask: Callable[[str], str] = getpass.getpass,
) -> int:
    args = build_parser().parse_args(argv)
    name = SECRET_NAMES[args.provider]
    try:
        store = open_frame_secret_store(args.base_dir)
    except SecretStoreMismatchError as exc:
        print(f"Abbruch: {exc}", file=sys.stderr)
        return EXIT_MISMATCH
    if args.check:
        value = store.get_or_none(name)
        if not value:
            print(f"{args.provider}: kein Schluessel gesetzt.")
            return EXIT_INPUT
        # Bewusst keine Zeichen und keine Laenge des Schluessels (CodeQL).
        print(f"{args.provider}: gesetzt.")
        return EXIT_OK
    if args.delete:
        if store.has(name):
            store.delete(name)
            print(f"{args.provider}: Schluessel entfernt.")
        else:
            print(f"{args.provider}: kein Schluessel gesetzt.")
        return EXIT_OK
    first = ask(f"{args.provider}-Schluessel des Rahmens (Eingabe verdeckt): ").strip()
    if len(first) < _MIN_KEY_LENGTH:
        print("Fehler: Schluessel fehlt oder ist zu kurz.", file=sys.stderr)
        return EXIT_INPUT
    second = ask("Bestaetigung: ").strip()
    if first != second:
        print("Fehler: Eingaben stimmen nicht ueberein.", file=sys.stderr)
        return EXIT_INPUT
    store.set(name, first)
    print(
        f"{args.provider}: Schluessel gespeichert in {store.secrets_path} "
        f"(Masterkey {store.key_path})."
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
