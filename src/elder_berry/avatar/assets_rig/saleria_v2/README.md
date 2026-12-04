# Saleria V2 · Kopf-Rig-Assets

Aktueller Stand: `saleria-v2-brauenprobe-03` (elder-berry#1694, von Lera
freigegeben in #1695). Er baut auf Probe 14 (#1655, #1657), den Idle-Sprites 01
(#1668) und den Emotionsgesichtern 01 (#1679) auf.

- `manifest.json` und `ebenen/*.png` (45 Ebenen) sind bytegleich zum
  Übergabepaket. `RigScene` prüft beim Laden die SHA-256-Prüfsummen.
- Ein gemeinsamer Körper `relaxed` für alle Emotionen (#1666). Hals, Nacken,
  Kragen, Haare und Kopf-Pivot stammen aus Probe 14.
- Gesichter: 11 Augenpaare und 12 Münder. Damit sind alle Augen- und Mund-Keys
  der getrackten `avatar_config.yaml` abgedeckt.
- Brauen: `brow_left` und `brow_right` (links/rechts aus Bildansicht) ersetzen
  `brows_neutral`. Sie haben Außenpivots, Posen je Emotion sowie `surprise` und
  `brow_raise` im Abschnitt `brows`. Die Rendervorschrift steht in
  `elder_berry/avatar/rig_brows.py`.
- `sollbilder/*.png`: 21 Ausschnitte 430×486 auf Schwarz bei −10/0/+10°. Augen,
  Mund und Brauen-Pose je Bild stehen in `reference_frames` im Manifest.
- Original-ORA, `vorschau.py` und `pruefen.py` liegen nur im Übergabepaket.

Kein produktiver Assetwechsel: Nur `RigRenderer` liest diesen Ordner, und der
ist nur per Opt-in aktiv (`scripts/start_rpi5.py --rig-v2`). Der produktive
Satz unter `assets/` bleibt unverändert.

Eine neue Lieferung ersetzt `manifest.json`, `ebenen/` und `sollbilder/` und
trägt im Manifest eine neue `version`. Jede neue Gesichtsebene braucht dort eine
Zuordnung, sonst lehnt der Loader das Manifest ab. Gültige Abschnitte sind
`eye_pairs_open_then_closed`, `mouth_keys_in_preview_order`, `idle_eye_pairs`,
`idle_mouth_keys`, `emotion_eye_pairs`, `emotion_mouth_keys` und `brows`.
