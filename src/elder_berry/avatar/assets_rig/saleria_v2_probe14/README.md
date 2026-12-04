# Saleria V2 · Kopf-Rig Probe 14

Eingefrorener Assetvertrag aus dem Übergabepaket Probe 14 (elder-berry#1657),
von Lera als visuelle Referenz freigegeben (#1655).

- `manifest.json` und `ebenen/*.png` sind bytegleich zum Paket. `RigScene`
  prüft beim Laden die SHA-256-Prüfsummen aus dem Manifest.
- `sollbilder/` enthält sechs der neun Referenzbilder (Standard sowie
  Blinzeln + Mund + Pony bei −10°, 0° und +10°, jeweils auf Schwarz). Die drei
  haarlosen Kontrollbilder auf hellem Grund gehören zur Vorschau und werden
  vom Renderer nicht erzeugt.
- Original-ORA, `vorschau.py` und `pruefen.py` liegen nur im Übergabepaket.

Kein produktiver Assetwechsel: Nur `RigRenderer` liest diesen Ordner, und der
ist nur per Opt-in aktiv (`scripts/start_rpi5.py --rig-v2`). Der produktive
Satz unter `assets/` bleibt unverändert.

Änderungen an Ebenen nur als neue Probe mit neuem Manifest, nicht in diesem
Ordner überschreiben.
