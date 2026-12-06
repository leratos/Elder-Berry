# Saleria V2 · Rig-Assets

Aktueller Stand: `saleria-v2-armprobe-links-01` (elder-berry#1740, eingebunden
nach #1737). Er baut auf Armprobe 03 (#1730, Sichtfreigabe #1731), der
Brauenprobe 03 (#1694, Freigabe #1695), Probe 14 (#1655, #1657), den
Idle-Sprites 01 (#1668) und den Emotionsgesichtern 01 (#1679) auf.

- `ebenen/*.png` (55 Ebenen) sind bytegleich zum Übergabepaket, ebenso
  `manifest.json` mit einer Ausnahme: `reference_frames` behält die 21
  Kopf-Sollbilder der Brauenprobe 03. Die 12 Arm-Sollbilder des Pakets stehen
  unter `arm_reference_frames` als `sollbilder/arm_*.png`. `RigScene` prüft
  beim Laden die SHA-256-Prüfsummen.
- Arme (nur mit `--rig-arm`): gemeinsamer Rumpf `body_arms_base`, dazu je
  Bildseite `upper_arm_*`, `forearm_*`, `hand_*` und `hand_open_*`.
  - Der Abschnitt `arms` enthält Ketten, Drehpunkte, Grenzen, Zeichenfolge,
    Posen, Gesten mit Zuordnung zur Kette (`wave_bindings`) und Gleitzeiten
    (`transitions`). Dazu kommen `dynamic_rect_xywh` und
    `dynamic_rect_by_chain_xywh`.
  - Die Rechenvorschrift steht in `elder_berry/avatar/rig_arm*.py`.
  - `body_arm_right_base` (Rumpf aus Armprobe 03) liegt nur noch als Ebene
    im Paket und wird nicht geladen.
  - Ohne Arme zeichnet das Rig wie bisher `body`.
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
  Dazu kommen 12 Arm-Ausschnitte 877×986 (`dynamic_rect`) mit Ruhe, linker
  Armbeuge, linkem Gruß und beiden Armen, jeweils bei −10/0/+10°, unter
  `arm_reference_frames`.
- Original-ORA, `vorschau.py` und `pruefen.py` liegen nur im Übergabepaket.

Diesen Ordner lesen `RigRenderer` (Display) und das Selfie, sobald
`renderer: v2` gilt (Standard seit #1718). Die Arme sind zusätzlich Opt-in
(`--rig-arm`). Der Bestandssatz unter `assets/` bleibt unverändert.

Eine neue Lieferung ersetzt `manifest.json`, `ebenen/` und `sollbilder/` und
trägt im Manifest eine neue `version`. Jede neue Gesichtsebene braucht dort eine
Zuordnung, sonst lehnt der Loader das Manifest ab. Gültige Abschnitte sind
`eye_pairs_open_then_closed`, `mouth_keys_in_preview_order`, `idle_eye_pairs`,
`idle_mouth_keys`, `emotion_eye_pairs`, `emotion_mouth_keys`, `brows` und
`arms` (mit `dynamic_rect_xywh`, optional `dynamic_rect_by_chain_xywh`).
