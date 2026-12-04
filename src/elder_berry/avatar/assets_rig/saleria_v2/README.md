# Saleria V2 · Kopf-Rig-Assets

Aktueller Stand: `saleria-v2-emotions-01` (elder-berry#1679). Er baut auf dem
freigegebenen Probe 14 (#1655, #1657) und den abgenommenen Idle-Sprites 01
(#1668, #1673) auf.

- `manifest.json` und `ebenen/*.png` (44 Ebenen) sind bytegleich zum
  Übergabepaket. `RigScene` prüft beim Laden die SHA-256-Prüfsummen.
- Ein gemeinsamer Körper `relaxed` für alle Emotionen (#1666). Hals, Nacken,
  Kragen, Haare, Pivot und Neutralbrauen stammen aus Probe 14.
- Gesichter: 11 Augenpaare und 12 Münder. Damit sind alle Augen-/Mund-Keys der
  getrackten `avatar_config.yaml` abgedeckt: Emotionen, Idle-Aktionen
  einschließlich Linksblick `eye_*_glance_left_open`, Lip-Sync.
- `sollbilder/*.png`: 30 Ausschnitte 430×486 auf Schwarz bei −10/0/+10°, Augen
  und Mund je Bild stehen in `reference_frames` im Manifest.
- `sollbilder/probe14/`: sechs Probe-14-Ausschnitte als Regressionsreferenz.
- `sollbilder/idle01/`: neun Vollfiguren 640×1280 der Idle-Lieferung als
  Regressionsreferenz.
- Original-ORA, `vorschau.py` und `pruefen.py` liegen nur im Übergabepaket.

Kein produktiver Assetwechsel: Nur `RigRenderer` liest diesen Ordner, und der
ist nur per Opt-in aktiv (`scripts/start_rpi5.py --rig-v2`). Der produktive
Satz unter `assets/` bleibt unverändert.

Eine neue Lieferung ersetzt `manifest.json`, `ebenen/` und die Sollbilder im
Hauptordner und trägt im Manifest eine neue `version`. Jede neue Gesichtsebene
braucht dort eine Zuordnung, sonst lehnt der Loader das Manifest ab. Gültige
Abschnitte sind `eye_pairs_open_then_closed`, `mouth_keys_in_preview_order`,
`idle_eye_pairs`, `idle_mouth_keys`, `emotion_eye_pairs` und
`emotion_mouth_keys`.
