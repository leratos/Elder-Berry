# Saleria V2: Display und Selfie umschalten (M2)

Stand: elder-berry#1704. Gilt für das Display am RPi5 und beide Selfie-Wege
(lokal auf dem Rootserver, über den Tower).

**Seit der M2-Freigabe (Lera, 2026-12-04) ist V2 der getrackte Standard**
(`renderer: v2`). Der Bestand bleibt über `renderer: legacy` erreichbar.

## Paket

- Assets: `src/elder_berry/avatar/assets_rig/saleria_v2/`, Version
  `saleria-v2-armprobe-03`. Darin: Kopf und Brauen (Freigabe #1695), der
  gemeinsame Körper `relaxed` (#1666) und der bewegliche rechte Bildarm aus
  Armprobe 03 (#1730, Sichtfreigabe #1731).
- Beim Laden prüft der Code die SHA-256 aller 50 Ebenen gegen `manifest.json`.
  Bei Abweichung zeichnet der Bestand.
- Der bisherige Satz unter `src/elder_berry/avatar/assets/` bleibt unverändert
  und ist jederzeit über `renderer: legacy` erreichbar.

## Schalter

In der Avatar-Config:

```yaml
renderer: v2   # oder: legacy (Rückweg)
```

Wirksam ist die Datei, die der Loader findet:

1. `~/.elder-berry/avatar_config.yaml` (USER-Override, schreibt der
   Web-Avatar-Editor). Gibt es sie, gilt sie **vollständig**, also muss
   `renderer` dort stehen.
2. Sonst der getrackte Default `src/elder_berry/avatar/assets/avatar_config.yaml`
   (`renderer: v2`).

Fehlt der Eintrag in einer Override-Datei oder ist keine Config ladbar, gilt
`legacy` (sicherer Rückfall). Ein unbekannter Wert gilt ebenfalls als
`legacy`, mit Warnung im Log.

| Rechner | Wirkung | Übernahme |
|---|---|---|
| Rootserver | Selfie lokal (`avatar`-Befehl) | Neustart oder Hot-Reload im Avatar-Editor |
| Tower | Selfie über `GET /avatar` | sofort, Config wird je Anfrage gelesen |
| RPi5 | Display | Dienst neu starten; `--rig-v2` erzwingt V2 unabhängig von der Config |

## Prüfen

```bash
python scripts/avatar_v2_check.py
python scripts/avatar_v2_check.py --render ~/selfie_check --emotion neutral angry
```

Ausgabe:
- wirksame Config-Datei und `renderer`
- Manifest-Version und Prüfsummen
- Abdeckungsmatrix
- mit `--render` Beispiel-Selfies und der gewählte Weg

## Rendering-Wege und Log

| Weg | Log | Wann |
|---|---|---|
| V2 | `Selfie: V2-Rig (<Version>, emotion=…)` bzw. `Avatar: RigRenderer (V2-Kopf-Rig, …)` | `renderer: v2`, Zustand abgedeckt |
| Bestand | `Selfie: Bestand (renderer: legacy)` bzw. `Avatar: LayeredSpriteRenderer (Bestand, …)` | `renderer: legacy` |
| Bestand-Rückfall | `Selfie: Bestand-Rückfall – <Grund>` (WARNING) | V2 gewählt, aber Assets fehlerhaft oder Zustand nicht abgedeckt |
| Tower | Antwort `Saleria (<emotion>) (via Tower)`, Tower-Log wie oben | lokal kein Renderer (z. B. pygame fehlt) |

Ein Frame bzw. Bild ist immer ganz V2 oder ganz Bestand, die beiden werden nie
gemischt. Display-Rückfälle protokolliert der RigRenderer
(`Avatar-Darstellung: Bestandsrenderer (…)`), und der Messmodus zählt sie
(`Rückfall-Frames`).

## Abdeckung (getrackte Config, Stand #1704)

| Bereich | V2 | Bestand-Rückfall |
|---|---|---|
| Emotionen | alle 10 (neutral, cheerful, angry, sarcastic, motivated, thoughtful, whisper, shy, depressed, sad), je mit Brauen-Pose | - |
| Idle | glance_left, glance_right, smile, soft_close, surprise (mit Brauen), brow_raise | - |
| Blink | eye_*_close | - |
| Lip-Sync | neutral_close, tiny, halfopen, open, wide | - |
| Effekte | - | jeder Plan mit `effect` |
| Eigene Keys im USER-Override | nur wenn als V2-Ebene vorhanden | sonst ja (Grund im Log) |

Das Selfie zeigt die Grundpose der Emotion: aufrecht (0°), mit Augen, Mund und
Brauen der Emotion, ohne Blink und Idle. Größe 512×1024 auf Schwarz wie
bisher. Der Körper ist immer der gemeinsame V2-Körper.

Bekannte Abweichung im Bestand (#1681, #1697): `glance_left` wird mangels
Bestandsebene übersprungen, `brow_raise` belegt einen Idle-Slot ohne sichtbare
Änderung.

## Rückweg-Prüfung vor der Freigabe

Auf jedem betroffenen Rechner, Ergebnis ins Journal:

1. `python scripts/avatar_v2_check.py` und den Stand notieren: Commit,
   wirksame Config, `renderer`.
2. `renderer: legacy` setzen (Pi: zusätzlich `--rig-v2` aus dem Drop-in
   entfernen, Token stehen lassen, siehe `docs/rpi5_setup.md`), dann den
   Dienst neu starten bzw. den Hot-Reload auslösen.
3. Bestand prüfen: Display am Pi, Befehl `avatar` und `avatar angry`, Log
   `Selfie: Bestand`.
4. `renderer: v2` setzen und neu starten bzw. neu laden.
5. V2 prüfen: Display, `avatar` und `avatar angry`, Log `Selfie: V2-Rig`.
   Zusätzlich einmal den Tower-Weg auslösen (lokales Rendering nicht
   verfügbar bzw. Tower direkt: `GET /avatar?emotion=angry`).

Die produktive Aktivierung, also `renderer: v2` als Standard für Display und
Selfie, legt Lera nach der Geräteabnahme (#1703) gesondert fest.

## Bewegliche Arme (M4, Opt-in)

Stand: elder-berry#1732. Der rechte Arm aus Bildsicht kann winken. Er ist
**nur am Display und nur per Opt-in** aktiv: `scripts/start_rpi5.py --rig-arm`.
Das Flag schließt `--rig-v2` ein. Ohne das Flag bleibt alles wie bisher, auch
beim Standard `renderer: v2`. Das Selfie zeigt nie den Arm.

- Auslösen:
  - Taste **W** im Fenster
  - `POST /avatar/gesture` mit `{"gesture": "wave"}` (Robot-Token wie bei
    `/avatar/emotion`). Ohne `--rig-arm` antwortet die API mit
    `success: false`.
- Ablauf: Die Geste dauert 3,45 s:
  - 0,9 s Heben
  - 1,65 s Pendeln: drei Winker, an den Rändern weich ein- und ausgeblendet
  - 0,9 s Senken
- Gesicht, Kopfneigung, Blinzeln, Lip-Sync und Emotion laufen während der
  Geste weiter. Eine zweite Geste während einer laufenden wird ignoriert.
- Ruhepose: Der Arm ist aus Einzelteilen zusammengesetzt. Gegenüber dem
  bisherigen Körper weichen im Ärmelbereich etwa 154 Pixel leicht ab
  (Armprobe 03).
- Aufwand: In Ruhe ist der Arm in den Hintergrund gebacken, der Aufwand pro
  Frame bleibt wie beim Kopf-Rig. Nur während der Geste wird der größere
  Ausschnitt `dynamic_rect_xywh` neu komponiert. Am Laptop kostet das etwa
  1,7 ms mehr pro Frame; die Messung am Pi steht aus.
- Log:
  - `V2-Rig geladen: … bewegliche Arme aktiv`
  - `Geste gestartet: wave (3.45 s)`
  - ohne `arms`-Abschnitt im Manifest: Warnung, dann das Kopf-Rig ohne Arm

Abnahme am Laptop:

```bash
python scripts/start_rpi5.py --windowed --rotation 0 --rig-arm
```

Kriterien:
- W während echter Sprachausgabe: drei Winker, Blinzeln läuft weiter.
- Gelenke bleiben geschlossen.
- Die Hand bleibt im Bild.
- Danach kehrt der Arm in die Ruhepose zurück.

Messung am Pi: siehe `docs/rpi5_setup.md`.

## Rückweg nach der Freigabe

V2 ist Standard. Zurück zur alten Figur auf einem einzelnen Rechner: dort im
Home des Dienstbenutzers `~/.elder-berry/avatar_config.yaml` mit
`renderer: legacy` anlegen (Kopie der getrackten Datei) und den Dienst neu
starten bzw. neu laden. Für alle Rechner auf einmal den getrackten Default
per PR auf `legacy` setzen und `update alles` ausführen. Am Pi ist
`--rig-v2` nicht mehr nötig. Das Flag erzwingt V2 und würde einen Rückweg
über die Config am Display verhindern.
