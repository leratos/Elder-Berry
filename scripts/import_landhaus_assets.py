"""Landhaus-Assets aus dem freigegebenen PC-Testpaket uebernehmen (Phase 111, E5).

Quelle: ``Silvester_PC_Test_Landhaus_OpenAI.zip`` (elder-berry#1767, freigegeben
in #1766). Das Skript

1. prueft den SHA-256 der ZIP gegen den Hash aus #1767,
2. liest die Bilder direkt aus der ZIP (kein Entpacken auf die Platte),
3. prueft je Ebene laut ``boxen.json``, dass sie ausserhalb ihrer Box mit dem
   Grundgemaelde identisch ist (RGB-Ebenen) bzw. vollstaendig transparent
   (RGBA-Ebene N1),
4. speichert NUR den Box-Ausschnitt jeder Ebene. Ausserhalb der Box ist die
   Ebene laut Schritt 3 ohnehin das Grundgemaelde; im Repo liegen damit
   statt ca. 15 MB Vollbildern nur wenige kB je Ebene,
5. uebernimmt Grundgemaelde, Schockbild und Demo-Portraet byte-gleich und
6. schreibt ``manifest.json`` mit Boxen, Quell-Hash und SHA-256 jeder Datei.

Aufruf (Windows, aus dem Repo-Root)::

    .\\.venv\\Scripts\\python.exe scripts\\import_landhaus_assets.py --zip <Pfad zur ZIP>

Braucht Pillow. Schreibt nur nach ``--out`` (Default: Paket-Assets).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

EXPECTED_ZIP_SHA256 = "44ffaf119ce0caa30c94d76c7d0c857cdf61eff568a0a861f4c293465a23a953"
PACKAGE_ROOT = "Silvester_PC_Test_Landhaus/assets/"
SIZE = (1280, 720)
DEFAULT_OUT = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "elder_berry"
    / "room_display"
    / "portrait"
    / "assets"
    / "landhaus"
)
#: Dateien, die byte-gleich uebernommen werden (Ziel-Name -> Quelle in der ZIP).
WHOLE_FILES = {
    "landhaus.png": "Silvester_Mondschein_Landhaus.png",
    "schockbild.jpg": "Schockbild.jpg",
    "demo_portraet.jpg": "Demo_Portraet.jpg",
}
ALPHA_LAYERS = frozenset({"N1"})


class AssetImportError(RuntimeError):
    """Paket unvollstaendig, Hash falsch oder Ebene veraendert ausserhalb der Box."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        return archive.read(PACKAGE_ROOT + name)
    except KeyError as exc:
        raise AssetImportError(f"{name} fehlt in der ZIP") from exc


def _check_outside_box(name: str, layer: Any, base: Any, box: list[int]) -> None:
    """Ausserhalb der Box: RGB gleich Grundbild bzw. Alpha 0 (N1)."""
    from PIL import ImageChops

    if layer.size != SIZE:
        raise AssetImportError(f"{name}: Groesse {layer.size}, erwartet {SIZE}")
    if name in ALPHA_LAYERS:
        alpha = layer.convert("RGBA").getchannel("A")
        alpha.paste(0, tuple(box))
        if alpha.getbbox() is not None:
            raise AssetImportError(f"{name}: ausserhalb der Box nicht transparent")
        return
    diff = ImageChops.difference(layer.convert("RGB"), base)
    diff.paste((0, 0, 0), tuple(box))
    if diff.getbbox() is not None:
        raise AssetImportError(
            f"{name}: weicht ausserhalb der Box vom Grundgemaelde ab "
            f"(Bereich {diff.getbbox()})"
        )


def import_assets(zip_path: Path, out_dir: Path) -> dict[str, Any]:
    """Prueft und uebernimmt die Assets. Rueckgabe: das geschriebene Manifest."""
    from PIL import Image

    raw_zip = zip_path.read_bytes()
    zip_hash = sha256(raw_zip)
    if zip_hash != EXPECTED_ZIP_SHA256:
        raise AssetImportError(
            f"SHA-256 der ZIP ist {zip_hash}, erwartet {EXPECTED_ZIP_SHA256}"
        )
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as archive:
        boxes = json.loads(_read(archive, "animation/boxen.json").decode("utf-8"))
        whole = {
            target: _read(archive, source) for target, source in WHOLE_FILES.items()
        }
        base = Image.open(io.BytesIO(whole["landhaus.png"])).convert("RGB")
        if base.size != SIZE:
            raise AssetImportError(f"Grundgemaelde hat {base.size}, erwartet {SIZE}")
        crops: dict[str, bytes] = {}
        layers: dict[str, Any] = {}
        for name, entry in sorted(boxes.items()):
            box = [int(v) for v in entry["box"]]
            x0, y0, x1, y1 = box
            if not (0 <= x0 < x1 <= SIZE[0] and 0 <= y0 < y1 <= SIZE[1]):
                raise AssetImportError(f"{name}: Box {box} ausserhalb des Bildes")
            source = _read(archive, "animation/" + entry["datei"])
            layer = Image.open(io.BytesIO(source))
            layer.load()
            _check_outside_box(name, layer, base, box)
            mode = "RGBA" if name in ALPHA_LAYERS else "RGB"
            buffer = io.BytesIO()
            layer.convert(mode).crop(tuple(box)).save(
                buffer, format="PNG", optimize=True
            )
            crop_name = f"{name.lower()}.png"
            crops[crop_name] = buffer.getvalue()
            layers[name] = {
                "file": crop_name,
                "box": box,
                "mode": mode,
                "source_sha256": sha256(source),
                "sha256": sha256(crops[crop_name]),
            }
    out_dir.mkdir(parents=True, exist_ok=True)
    for target, data in {**whole, **crops}.items():
        (out_dir / target).write_bytes(data)
    manifest = {
        "source": "Silvester_PC_Test_Landhaus_OpenAI.zip (elder-berry#1767, Freigabe #1766)",
        "source_zip_sha256": zip_hash,
        "size": list(SIZE),
        "box_convention": "[links, oben, rechts, unten), rechts/unten exklusiv",
        "files": {
            "landscape": {
                "file": "landhaus.png",
                "sha256": sha256(whole["landhaus.png"]),
            },
            "shock": {
                "file": "schockbild.jpg",
                "sha256": sha256(whole["schockbild.jpg"]),
            },
            "demo_portrait": {
                "file": "demo_portraet.jpg",
                "sha256": sha256(whole["demo_portraet.jpg"]),
            },
        },
        "layers": layers,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--zip", type=Path, required=True, help="Pfad zur Paket-ZIP")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Zielverzeichnis")
    args = parser.parse_args(argv)
    try:
        manifest = import_assets(args.zip, args.out)
    except (AssetImportError, OSError, zipfile.BadZipFile) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    print(f"ZIP geprueft: {manifest['source_zip_sha256']}")
    for name, layer in manifest["layers"].items():
        print(f"  {name}: Box {layer['box']} -> {layer['file']}")
    print(f"Geschrieben nach {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
