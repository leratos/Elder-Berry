"""Tests fuer scripts/import_landhaus_assets.py (Phase 111, E5): Hash und Box-Pruefung."""

from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

_SCRIPT = (
    Path(__file__).resolve().parent.parent / "scripts" / "import_landhaus_assets.py"
)
_spec = importlib.util.spec_from_file_location("import_landhaus_assets", _SCRIPT)
assert _spec is not None and _spec.loader is not None
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

BOXES = {
    "G1": [10, 10, 30, 30],
    "N1": [0, 600, 1280, 720],
}


def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _zip(tmp_path: Path, *, tamper_outside: bool = False) -> Path:
    base = Image.new("RGB", tool.SIZE, (40, 50, 60))
    g1 = base.copy()
    g1.paste((200, 0, 0), (10, 10, 30, 30))
    if tamper_outside:
        g1.putpixel((500, 500), (255, 255, 255))
    n1 = Image.new("RGBA", tool.SIZE, (0, 0, 0, 0))
    n1.paste((90, 90, 90, 120), (0, 600, 1280, 720))
    root = tool.PACKAGE_ROOT
    path = tmp_path / "paket.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(root + "Silvester_Mondschein_Landhaus.png", _png(base))
        archive.writestr(root + "Schockbild.jpg", b"jpg-schock")
        archive.writestr(root + "Demo_Portraet.jpg", b"jpg-demo")
        archive.writestr(root + "animation/G1.png", _png(g1))
        archive.writestr(root + "animation/N1.png", _png(n1))
        boxes = {
            name: {"datei": f"{name}.png", "box": box} for name, box in BOXES.items()
        }
        archive.writestr(root + "animation/boxen.json", json.dumps(boxes))
    return path


def _expect(monkeypatch, path: Path) -> None:
    monkeypatch.setattr(tool, "EXPECTED_ZIP_SHA256", tool.sha256(path.read_bytes()))


def test_imports_crops_and_manifest(tmp_path, monkeypatch):
    path = _zip(tmp_path)
    _expect(monkeypatch, path)
    out = tmp_path / "out"
    manifest = tool.import_assets(path, out)
    with Image.open(out / "g1.png") as g1:
        assert g1.size == (20, 20) and g1.getpixel((0, 0)) == (200, 0, 0)
    with Image.open(out / "n1.png") as n1:
        n1_mode = n1.mode
    assert n1_mode == "RGBA"
    assert (out / "schockbild.jpg").read_bytes() == b"jpg-schock"
    assert json.loads((out / "manifest.json").read_text())["layers"]["G1"]["box"] == [
        10,
        10,
        30,
        30,
    ]
    assert manifest["source_zip_sha256"] == tool.EXPECTED_ZIP_SHA256


def test_wrong_hash_is_rejected(tmp_path):
    with pytest.raises(tool.AssetImportError, match="SHA-256"):
        tool.import_assets(_zip(tmp_path), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_change_outside_box_is_rejected(tmp_path, monkeypatch):
    path = _zip(tmp_path, tamper_outside=True)
    _expect(monkeypatch, path)
    with pytest.raises(tool.AssetImportError, match="ausserhalb der Box"):
        tool.import_assets(path, tmp_path / "out")
