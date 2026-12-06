# Saleria V2: Display und Selfie umschalten (M2)

Stand: elder-berry#1704. Gilt für das Display am RPi5 und beide Selfie-Wege
(lokal auf dem Rootserver, über den Tower).

**Seit der M2-Freigabe (Lera, 2026-12-04) ist V2 der getrackte Standard**
(`renderer: v2`). Der Bestand bleibt über `renderer: legacy` erreichbar.

## Paket

- Assets: `src/elder_berry/avatar/assets_rig/saleria_v2/`, Version
  `saleria-v2-armprobe-links-01`. Darin: Kopf und Brauen (Freigabe #1695),
  der gemeinsame Körper `relaxed` (#1666) und beide beweglichen Bildarme mit
  gemeinsamem Rumpf: rechts aus Armprobe 03 (#1730, Sichtfreigabe #1731),
  links aus Armprobe links 01 (#1740).
- Beim Laden prüft der Code die SHA-256 aller 55 Ebenen gegen `manifest.json`.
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

Stand: elder-berry#1740. Beide Arme aus Bildsicht sind eigene Ketten
(Oberarm, Unterarm, Hand) auf einem gemeinsamen Rumpf und bewegen sich
unabhängig voneinander. Ziel ist eine Figur, die sich wie ein V-Tuber jederzeit
spontan bewegt (#1737). Die Arme sind **nur am Display und nur per Opt-in**
aktiv: `scripts/start_rpi5.py --rig-arm`. Das Flag schließt `--rig-v2` ein.
Ohne das Flag bleibt alles wie bisher, auch beim Standard `renderer: v2`. Das
Selfie zeigt nie Arme.

- Gesten (aus `arms.gestures`, Zuordnung zur Kette über `arms.wave_bindings`):
  - `wave`, rechter Arm: 0,9 s Heben, 1,65 s Pendeln mit drei Winkern, 0,9 s
    Senken (3,45 s)
  - `wave_left`, linker Arm: 0,8 s Heben, 1,05 s Pendeln mit zwei Winkern,
    0,8 s Senken (2,65 s)
  - `wave_both`: beide gemeinsam (kein Manifest-Name)
- Haltungen (übrige Posen aus `arms.poses`, z. B. `slight_bend` links): Die
  Kette gleitet in 0,45 s (smoothstep) aus ihrer aktuellen Lage dorthin und
  bleibt dort.
- Auslösen:
  - Tasten im Fenster: **W** rechts winken, **Q** links winken, **Leertaste**
    beide, **P** Haltung durchschalten (Ruhe → Armbeuge links → Ruhe)
  - `POST /avatar/gesture` mit `{"gesture": "wave" | "wave_left" |
    "wave_both"}` (Robot-Token wie bei `/avatar/emotion`). Ohne `--rig-arm`
    antwortet die API mit `success: false`.
- Regeln:
  - Jede Kette hat höchstens eine Geste gleichzeitig. Eine zweite Geste auf
    derselben Kette wird ignoriert, die andere Kette bleibt frei.
  - Steht eine Kette beim Start einer Geste in einer Haltung, gleitet sie
    zuerst zurück in die Ruhe. Mit `wave_both` warten beide Arme darauf und
    beginnen gemeinsam (wie die Leertaste in der Laptop-Vorschau).
  - Nach der Geste ruht die Kette.
  - Gesicht, Kopfneigung, Blinzeln, Lip-Sync und Emotion laufen weiter.
- Zeichenfolge aus `arms.draw_order`: Rumpf, linker Arm, rechter Arm (je
  Oberarm, Hand, Unterarm), dann Hinterkragen, Hals, Kopf und Vorderkragen.
- Aufwand:
  - Ruhende Ketten liegen im statischen Hintergrund. Pro Frame wird wie beim
    Kopf-Rig nur der Kopfausschnitt komponiert.
  - Bewegt sich eine Kette, wird zusätzlich nur ihr Bereich
    (`dynamic_rect_by_chain_xywh`) neu komponiert.
  - Eine erreichte Haltung wird einmal in den Hintergrund gebacken (am Laptop
    1,8 ms). Danach ist ein Frame wieder so günstig wie in Ruhe.
  - Laptop bei 720×1280: ohne Bewegung 3,5 ms je Frame, ein Arm winkt 5,1 ms,
    beide winken 5,6 ms (p95 6,6 ms). Die Messung am Pi steht aus.
- Log:
  - `V2-Rig geladen: … bewegliche Arme aktiv (arm_right, arm_left)`
  - `Geste gestartet: wave, wave_left`, `Armhaltung: slight_bend`
  - ohne `arms`-Abschnitt im Manifest: Warnung, dann das Kopf-Rig ohne Arme

Abnahme am Laptop:

```bash
python scripts/start_rpi5.py --windowed --rotation 0 --rig-arm
```

Kriterien:
- W, Q und Leertaste während echter Sprachausgabe: Die Arme winken einzeln und
  gemeinsam, Blinzeln läuft weiter.
- P: Der linke Arm gleitet in die Armbeuge und zurück. Leertaste aus der
  Armbeuge: Erst gleitet links zurück, dann winken beide gemeinsam.
- Gelenke und Schultern bleiben geschlossen, die Mantelseiten unter den Armen
  wirken vollständig.
- Beide Hände bleiben im Bild, danach kehren die Arme in die Ruhe zurück.

Messung am Pi: siehe `docs/rpi5_setup.md`.

## Rückweg nach der Freigabe

V2 ist Standard. Zurück zur alten Figur auf einem einzelnen Rechner: dort im
Home des Dienstbenutzers `~/.elder-berry/avatar_config.yaml` mit
`renderer: legacy` anlegen (Kopie der getrackten Datei) und den Dienst neu
starten bzw. neu laden. Für alle Rechner auf einmal den getrackten Default
per PR auf `legacy` setzen und `update alles` ausführen. Am Pi ist
`--rig-v2` nicht mehr nötig. Das Flag erzwingt V2 und würde einen Rückweg
über die Config am Display verhindern.
