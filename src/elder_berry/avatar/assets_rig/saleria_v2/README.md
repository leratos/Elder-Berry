# Saleria V2 · Kopf-Rig-Assets

Aktueller Stand: `saleria-v2-idle-01` (elder-berry#1668). Er baut auf dem von
Lera freigegebenen Probe 14 auf (#1655, #1657).

- `manifest.json` und `ebenen/*.png` sind bytegleich zum Übergabepaket.
  `RigScene` prüft beim Laden die SHA-256-Prüfsummen aus dem Manifest.
- Probe 14: Körper relaxed, Hals, Nacken, Kragen und Haare, Augen offen/zu,
  Brauen neutral, fünf Lip-Sync-Münder.
- Idle-Sprites 01: `eye_*_side_open`, `eye_*_surprise_open`,
  `mouth_friendly_open`. Damit laufen die Neutral-Idle-Aktionen (glance,
  surprise, smile) im Rig.
- `sollbilder/*.png`: die neun Vollfiguren der Idle-Lieferung (640×1280 auf
  Schwarz, nativ komponiert und dann skaliert, wie in `pruefen.py` des Pakets).
- `sollbilder/probe14/`: sechs Ausschnitt-Sollbilder aus Probe 14 als
  Regressionsreferenz für Neutral, Blinzeln, Mund und Pony.
- Original-ORA, `vorschau.py` und `pruefen.py` liegen nur im Übergabepaket.

Kein produktiver Assetwechsel: Nur `RigRenderer` liest diesen Ordner, und der
ist nur per Opt-in aktiv (`scripts/start_rpi5.py --rig-v2`). Der produktive
Satz unter `assets/` bleibt unverändert.

Eine neue Lieferung ersetzt `manifest.json`, `ebenen/` und `sollbilder/` und
trägt im Manifest eine neue `version`. Neue Gesichtsebenen brauchen dort eine
Zuordnung als Augenpaar bzw. Mund, sonst lehnt der Loader das Manifest ab.
