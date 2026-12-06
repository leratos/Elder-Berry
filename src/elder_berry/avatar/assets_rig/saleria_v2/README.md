# Saleria V2 · Rig-Assets

Aktueller Stand: `saleria-v2-armprobe-03` (elder-berry#1730, Sichtfreigabe
#1731, eingebunden #1732). Er baut auf der Brauenprobe 03 (#1694, Freigabe
#1695), Probe 14 (#1655, #1657), den Idle-Sprites 01 (#1668) und den
Emotionsgesichtern 01 (#1679) auf.

- `ebenen/*.png` (50 Ebenen) sind bytegleich zum Übergabepaket, ebenso
  `manifest.json` mit einer Ausnahme: `reference_frames` behält die 21
  Kopf-Sollbilder der Brauenprobe 03. Die 6 Arm-Sollbilder des Pakets stehen
  unter `arm_reference_frames` als `sollbilder/arm_*.png`. `RigScene` prüft
  beim Laden die SHA-256-Prüfsummen.
- Arm (nur mit `--rig-arm`): `body_arm_right_base` (Rumpf), `upper_arm_right`,
  `forearm_right`, `hand_right` und `hand_open_right`.
  - Der Abschnitt `arms` enthält Kette, Drehpunkte, Grenzen, Posen und die
    Winkgeste; dazu kommt `dynamic_rect_xywh`.
  - Die Rechenvorschrift steht in `elder_berry/avatar/rig_arm.py`.
  - Ohne Arm zeichnet das Rig wie bisher `body`.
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
  Dazu kommen 6 Arm-Ausschnitte 658×986 (`dynamic_rect`) mit Ruhe und
  Winkspitze, jeweils bei −10/0/+10°, unter `arm_reference_frames`.
- Original-ORA, `vorschau.py` und `pruefen.py` liegen nur im Übergabepaket.

Diesen Ordner lesen `RigRenderer` (Display) und das Selfie, sobald
`renderer: v2` gilt (Standard seit #1718). Die Arme sind zusätzlich Opt-in
(`--rig-arm`). Der Bestandssatz unter `assets/` bleibt unverändert.

Eine neue Lieferung ersetzt `manifest.json`, `ebenen/` und `sollbilder/` und
trägt im Manifest eine neue `version`. Jede neue Gesichtsebene braucht dort eine
Zuordnung, sonst lehnt der Loader das Manifest ab. Gültige Abschnitte sind
`eye_pairs_open_then_closed`, `mouth_keys_in_preview_order`, `idle_eye_pairs`,
`idle_mouth_keys`, `emotion_eye_pairs`, `emotion_mouth_keys`, `brows` und
`arms` (mit `dynamic_rect_xywh`).
