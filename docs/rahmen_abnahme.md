# Rahmen-Pi: Abnahme Phase 111 E5/E6 (Auftrag elder-berry#1767, Endaufbau elder-berry#1992)

Protokollvorlage für Lera. Jeder Prüfpunkt nennt das Kommando, das
erwartete Ergebnis bzw. den Grenzwert und Felder für Messwert und Status.
**Status:** `offen` (noch nicht am Pi geprüft), `bestanden`, `nicht bestanden`.
Ein Punkt gilt erst als bestanden, wenn er am tatsächlichen Aufbau
gemessen wurde. Ein grüner CI-Test ist kein Hardware-Nachweis. #1767 verlangt ausdrücklich:
keine Freigabe aus einem simulierten Test.

Setup und Befehlsgrundlagen: `docs/rahmen_setup.md`. Alle Befehle laufen auf
dem Rahmen-Pi in `/home/pi/elder-berry`. `LOG` steht kurz für
`journalctl -u elder-berry-frame -o cat --since "<Startzeit>"`.

Für die Live-Abnahme im fertigen Rahmen gilt die Reihenfolge im Abschnitt
**Endaufbau** (unten, elder-berry#1992). Teil A ist der CI-/Lokalstand, Teil B
die ausführlichen Prüftabellen, auf die der Endaufbau verweist.

**Konfig-Wechsel für Testläufe:** In `~/.elder-berry/frame_config.yaml`
im **vorhandenen** `portrait:`-Block die genannten Schlüssel setzen (Blockform,
keinen zweiten `portrait:`-Block anlegen und keine Kurzform
`portrait: {…}`, `docs/rahmen_setup.md` §4), dann
`sudo systemctl restart elder-berry-frame`. Nach dem Test wieder entfernen.
`--frame-config <datei>` ersetzt den User-Override vollständig (die
Kalibrierung ginge verloren). Für Testläufe deshalb den User-Override
bearbeiten.

---

## Endaufbau – Reihenfolge für die Live-Abnahme (elder-berry#1992)

Eine Reihenfolge ohne Rücksprünge für den fertigen Rahmen (Resin-Rahmen im
Styropor-Pfosten, elder-berry#1938). Jeder Schritt nennt Befehl, Grenzwert
und was bei „nicht bestanden“ zu tun ist. Die ausführlichen Tabellen in Teil
B gelten weiter; dieser Abschnitt legt nur die Reihenfolge fest und ergänzt
die Folgen aus dem Einbau. Messwerte und Status trägst du hier ein.

Befehle gelten auf dem Rahmen-Pi in `/home/pi/elder-berry`. Vor jeder
Diagnoseansicht (Schritte 2–4) den Dienst stoppen:
`sudo systemctl stop elder-berry-frame`. Diagnoseansichten startest du mit
`.venv/bin/python scripts/start_rpi5.py --profile frame --frame-view <ansicht>`
und beendest sie mit Strg+C. Konfigurationswerte setzt du im User-Override
`~/.elder-berry/frame_config.yaml` (`docs/rahmen_setup.md` §4), danach
`sudo systemctl restart elder-berry-frame`.

Regel aus #1938: M5, M6 und M8 zählen nur **eingebaut** (Sensor hinter dem
Schild, Kamera hinter der Rosette, Rahmen im Pfosten). Steckbrett-Werte sind
kein Nachweis.

### Schritt 0 – Einbau prüfen (ohne Software)

| # | Prüfung | Erwartet | Bei „nicht bestanden“ | Status |
|---|---|---|---|---|
| E-0a | Montagehöhe | Displaymitte etwa auf Augenhöhe (150–160 cm); M5 und M6 werden in dieser Höhe gemessen | Höhe vor Schritt 3 festlegen, sonst sind M5/M6 zu wiederholen | offen |
| E-0b | Netzteil und Steckverbindungen | **außerhalb** des Styropors bzw. belüftet; schwer entflammbares EPS; keine Kerzen oder Wunderkerzen am Pfosten | Umbauen, bevor M8 läuft | offen |
| E-0c | Lüftung des Pfostens | Luftweg vorhanden (Öffnungen unten und oben, Kamineffekt, oder Luftweg hinter dem Rahmen) | Öffnungen nachrüsten; M8 (Schritt 6) entscheidet | offen |
| E-0d | APDS-Öffnung im Schild | LED und Fotodiode frei, kein tiefer Kanal; Resin dunkel/opak oder Kanal innen schwarz | Lackieren oder Material wechseln; M5 (Schritt 3) entscheidet | offen |
| E-0e | Kamera-Bohrung in der Rosette | Objektiv frei, keine Abschattung am Rand; Kamera optional ca. 10° zur Displaymitte geneigt | Bohrung aufweiten oder Kamera neigen; M6 (Schritt 4) entscheidet | offen |

### Schritt 1 – Installation auf `main`

`docs/rahmen_setup.md` §1–§7 vollständig, dann:

| # | Prüfung | Befehl | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| E-1a | Stand notiert | `git status --short; git rev-parse --short HEAD` | Ausgabe leer, dann der Commit (ein Stand ab `30843cc` auf `main`) | Lokale Änderungen nicht überschreiben, zuerst klären | | offen |
| E-1b | Pakete (M-E0-1, A11) | wie Teil B0 | Pillow/numpy/cv2 aus `/usr/lib/python3/dist-packages`, cv2 4.x; `pip show pygame` not found, pygame-ce vorhanden | venv ohne `--system-site-packages` neu anlegen (§3) bzw. pip-OpenCV/pygame entfernen | | offen |
| E-1c | AF und Haar (M-E0-3) | wie Teil B0 | `True`, `True` | `python3-picamera2`/`python3-opencv`/`opencv-data` per apt nachinstallieren | | offen |
| E-1d | Beide Schlüssel (A12a) | `.venv/bin/python scripts/set_frame_api_key.py --provider openai --check; .venv/bin/python scripts/set_frame_api_key.py --provider openrouter --check; git grep -nE "sk-(or\|proj)-" -- . ':!tests'` | zweimal `gesetzt.`; git grep ohne Treffer | Schlüssel setzen (§5); bei Exit 3 nichts überschreiben, klären (Ae6) | | offen |
| E-1e | Unit | `systemctl is-enabled elder-berry-frame; systemctl status elder-berry-frame --no-pager \| head -5` | `enabled`; `active (running)` oder nach Stopp `inactive` | `activating (auto-restart)`: `journalctl -u elder-berry-frame -b -o cat \| tail -30` lesen; Exit 2 = Override-Tippfehler, Exit 1 = Display (Desktop aktiv? `systemctl get-default` muss `multi-user.target` sein) | | offen |

### Schritt 2 – M3 Testbild (Ausrichtung)

Ansicht `testbild`. Der Rahmen deckt außen ca. 15–20 px je Rand ab (#1938
Punkt 6); die Marke „OBEN LINKS“ kann darunter verschwinden. Auswerten nur
Pfeil und Kreis, oder M3 am offenen Display vor dem Einbau machen.

| # | Prüfung | Befehl | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| M3 | Querformat | `--frame-view testbild`; Logzeile `Diagnosemodus 'testbild': physisch ... Rotation ... logisch 1280x720` | Pfeil zeigt nach oben, Kreis rund; `display.rotation` in den Override | Bild steht auf dem Kopf oder seitlich: `display.rotation` 90 ↔ 270 (bzw. 0 ↔ 180) im Override tauschen, wiederholen. Kreis oval: Stopp, Log sichern, Journal-Eintrag (Modus/Seitenverhältnis), nicht weiter | | offen |

### Schritt 3 – M5 Näherung, eingebaut hinter dem Schild

Ansicht `naeherung`, in Montagehöhe. Logzeile alle Sekunde:
`PDATA Xs: min A, mittel B, max C (n=N) | Zustand ...`. Reihenfolge ohne
Rücksprung: erst messen (a–c), dann Werte übernehmen (d), Ansicht neu starten
(e), dann erst das Vorbeigehen (f), weil der Zustand FOCUSED sonst noch mit
dem Platzhalter-Grundwert 128 bewertet wird.

| # | Prüfung | Vorgehen | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| M5-a | Grundwert | 2 min niemand vor dem Rahmen | min/max schwanken höchstens ±15 um den Mittelwert; kein 255 | Grundwert hoch oder gesättigt (255): Übersprechen durch das Resin (#1938 Punkt 3). Kanal und Umgebung innen schwarz lackieren oder opakes Material; danach `proximity.offset_ur`/`offset_dl` (#1440) im Override, wiederholen | | offen |
| M5-b | Gesicht 40 cm | Gesicht 30/40/50 cm vor der Displaymitte, PDATA notieren | bei 40 cm ≥ Grundwert + 40 | Öffnung im Schild vergrößern; sonst Auslöseabstand kürzer wählen (`focused_on` höher) und mit M6 abgleichen | | offen |
| M5-c | Dunkler Stoff 40 cm | dunkle Jacke/Stoff statt Gesicht, PDATA notieren | ≥ Grundwert + 30 (FOCUSED ein) | `focused_on` senken, bis der Stoffwert darüber liegt; dabei über den Vorbeigeh-Werten aus M5-f bleiben (niedrigere Schwelle = größerer Auslöseabstand) | | offen |
| M5-d | Übernahme | Override, direkt unter `proximity:`: `fault_after_s: 240`, `fault_clear_s: 3` (#1997 R1); unter `proximity.thresholds:`: `baseline` = Grundwert, `focused_on` ≈ 30, `focused_off` ≈ 15 (relativ) | Datei wie `docs/rahmen_setup.md` §4 | Tippfehler: der nächste Start meldet `Konfiguration ungueltig` | | offen |
| M5-e | Ansicht neu starten | Strg+C, Ansicht `naeherung` erneut starten; Logzeile `Naeherungsansicht: Grundwert G, AWAY < .., PRESENT >= .., FOCUSED ein >= .. / aus < ..` | Grundwert G = gemessener Wert, Schwellen absolut passend | Werte stimmen nicht: Override prüfen (Schlüssel unter `thresholds`, Einrückung), wiederholen | | offen |
| M5-f | Vorbeigehen 1 m | 10× in 1 m Abstand vorbeigehen, PDATA-Maximum notieren | Zustand erreicht nie FOCUSED | `focused_on` anheben (über das Vorbeigeh-Maximum), M5-d/e wiederholen; bleibt es, Montagehöhe/Ausrichtung des Schilds prüfen | | offen |

### Schritt 4 – M6 Kamera, AF, D2 und Belichtung, eingebaut hinter der Rosette

Ansicht `kamera`, in Montagehöhe, Abstand wie bei M5-b. Logzeile je Burst:
`Kamera-Burst N: Gesichter: k, groesstes WxH px, gewaehlt #i/3, Aufnahme mittel .. ms, max .. ms, Pruefung [haar] mittel .. ms, max .. ms, AF ja (scharf)`.
Die Kamera sitzt ca. 10 cm seitlich und ca. 6 cm über der Displaymitte
(#1938 Punkt 4); eine Person vor der Displaymitte steht deshalb nicht in der
Bildmitte.

| # | Prüfung | Vorgehen | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| M6-a | Ausschnitt 1 und 2 Personen | je 3 Bursts | Gesichter vollständig, nicht am Rand, aufrecht; keine dunklen Ecken (Vignettierung) | Angeschnitten: Kamera ca. 10° zur Displaymitte neigen oder Höhe ändern, wiederholen. Person liegt: `camera.rotation` 90/180/270 bzw. `hflip`/`vflip` im Override. Dunkle Ecken: Bohrung in der Rosette aufweiten | | offen |
| D2 | Dauer Gesichtsprüfung | aus der Logzeile `Pruefung [haar] mittel .. ms` | mittel < 300 ms → `face.detector: haar`, sonst `none` | `none` setzen; die Kein-Gesicht-Prüfung (A4c) entfällt dann | | offen |
| AF | ein AF-Zyklus pro Burst | Logzeile `AF ja (scharf)` bzw. `ja (scharf), Fokus wiederverwendet` | im Burst „Fokus wiederverwendet“ | `ja (NICHT scharf/Timeout)` bei jedem Burst: Objektiv/Abstand prüfen; `nein (Kamera ohne AfMode)`: falsches Modul oder picamera2 veraltet | | offen |
| AF-Timeout | kein Hänger (#1772, B1) | Objektiv abdecken bzw. sehr nah verdecken, 3 Bursts | WARNING `Autofokus-Zyklus abgebrochen (Zeitlimit 2.0 s, Job abgeraeumt) -- Aufnahme trotzdem.`; nächster Burst läuft nach 2 s. Scheitert eine Aufnahme: `AUFNAHME FEHLGESCHLAGEN` auf dem Display, Log `Kamera-Burst fehlgeschlagen (...)`, neuer Versuch nach 2 s | Kein weiterer Burst binnen 10 s = Hänger: Stopp (Strg+C), `journalctl`-Ausschnitt sichern, Journal-Eintrag an cc. Der Watchdog (Exit 3) bleibt nur Notbremse | | offen |
| Belichtung | Partylicht | Raum so beleuchten wie an Silvester (gedimmt, Blitz nicht nötig), 3 Bursts | Gesicht weder ab- noch überbelichtet (Sichtprüfung auf dem Display) | `camera.exposure_value` setzen (z. B. 0.5, Bereich −8..8), Dienst-Neustart, wiederholen | | offen |

### Schritt 5 – Demo-Lauf im Portrait-Modus (ohne Kosten)

Override, im vorhandenen `portrait:`-Block (Blockform, kein zweiter Block):

```yaml
portrait:
  provider: demo
  demo_delay_s: 13
```

Dienst starten. Startmarke setzen: `touch ~/.elder-berry/startmarke; date`
(nicht unter `/tmp`, das wird beim Neustart geleert). `LOG` wie oben.

| # | Prüfung | Befehl / Vorgehen | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| Blitz | Aufnahme im hellen Blitz | eine Auslösung; `LOG \| grep "nach Blitz"` | `Aufnahme X ms nach Blitz, Burst Y ms, Gesicht ja (1), Pruefung haar`; heller Blitz dauert 120 ms | X + Y deutlich über 120 ms: Entscheidung Lera, so lassen oder `portrait.flash_capture_delay_s` (0–2 s) anpassen; kein Fehler | | offen |
| FPS | Wartefolge bei Rotation 90 | `LOG \| grep "FPS (Ueberblendung)"` | mittel ≥ 24 FPS | 10–24: `display.transition_s: 0.5` im Override, wiederholen, Wert melden; < 10: Journal-Eintrag an cc (keine Umbauten vor Silvester) | | offen |
| A2 | Auslösung, zwei Durchgänge | Durchgang 1: 1 Person nähert sich, bleibt **60 s**, geht ≥ 5 s weg, kommt wieder. Durchgang 2: dieselbe Person bleibt **120 s** (Gemälde muss die ganze Zeit stehen), geht ≥ 5 s weg, kommt wieder. Danach 10× Vorbeigehen in 1 m. `LOG \| grep -c "Ausloesung"`; `LOG \| grep -c "Sensorfehler angenommen"` | je Annäherung genau 1 Auslösung (gesamt 4), kein Doppelauslösen beim Stehen, Gemälde verschwindet nicht vor Ablauf der Haltezeit, Vorbeigehen 0, Zähler `Sensorfehler angenommen` = 0 | `Sensorfehler angenommen` > 0 oder zweite Annäherung ohne Auslösung: `proximity.fault_after_s: 240`/`fault_clear_s: 3` fehlen oder stehen unter `thresholds` (M5-d, #1997 R1). Doppelauslösung: `focused_off`/`rearm_away_s` prüfen (Zustand fällt zwischendurch auf AWAY?), M5 wiederholen. Vorbeigehen löst aus: `focused_on` anheben | | offen |
| A-W1 | kein Text | Sichtprüfung über alle Zustände | zu keinem Zeitpunkt Text sichtbar | Journal-Eintrag mit Foto an cc | | offen |
| A-W2/W3/W4 | 13 s und 45 s mit zwei Personen | `demo_delay_s: 13` bzw. `45`, je ein Lauf; Hinweis an die Personen nur „Das Bild macht Fotos.“ | beide bleiben bis zur Enthüllung; niemand sagt „hängt/kaputt“ (45 s); Gestalt kommt bei 13 s etwa zur Enthüllung an der Tür an | Sicht-Befund ins Journal; keine Code-Änderung vor Silvester | | offen |
| A4b | 90-s-Timeout | Override `provider: demo, demo_outcome: timeout, demo_delay_s: 120`; eine Auslösung; `LOG \| .venv/bin/python scripts/frame_log_summary.py` | Log `Portrait: Zeitlimit 90 s erreicht -- Rueckfall.`; Schockbild nach 90 s; Auswertung `rueckfall:timeout` ≈ 90,6 s | Schockbild deutlich früher/später oder gar nicht: Log sichern, Journal-Eintrag an cc | | offen |
| A4c | kein Gesicht | `demo_outcome: ok`; Kamera abdecken bzw. Gesicht abwenden, auslösen. `LOG \| grep -E "Gesicht nein\|Rueckfall \(no_face\)\|capture -> generating\|Image API"` | `Gesicht nein (0)` und `Zyklus N: Rueckfall (no_face).`; **kein** `Portrait: capture -> generating` und **keine** `Image API`-Zeile für diesen Zyklus (nur mit `face.detector: haar` prüfbar) | Zyklus läuft trotz „Gesicht nein“ weiter: Stopp, Journal-Eintrag an cc (Datenschutz, §4.7) | | offen |
| A4d | 402/Kredit | Override `demo_outcome: 402`; zweimal auslösen (dazwischen ≥ 3 s weg und 20 s warten) | 1. Zyklus `Rueckfall (credit_exhausted)` und WARNING `Kreditlimit erreicht -- keine weiteren Anfragen bis zum Neustart.`; 2. Auslösung `Rueckfall ohne Aufnahme (credit_locked).`, kein `Blitz und Aufnahme` | Zweite Aufnahme findet statt: Stopp, Journal-Eintrag an cc | | offen |
| Reset | Demo für M8 | Override zurück auf `provider: demo, demo_delay_s: 13, demo_outcome: ok`, Neustart | Log `Bildanbieter: DEMO (DemoImageGenerator(delay_s=13.0, outcome='ok'))` | Tippfehler beheben | | offen |

### Schritt 6 – M8 Wärme und M9 Strom, 3 h im geschlossenen Pfosten (mit Demo-Lauf)

Rahmen eingebaut, Pfosten geschlossen, Dienst im Demo-Modus aus Schritt 5
(Reset-Zeile). Alle 10–15 min eine Auslösung, damit Kamera, Blitz und
Rendering Last erzeugen. Styropor isoliert stark (#1938 Punkt 1); der Pi 5
staut im geschlossenen Hohlraum Wärme. Temperatur-Logzeile alle 5 min.

| # | Prüfung | Befehl | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| M8/A10 | 3 h Wärme | nach 3 h: `vcgencmd get_throttled`; `LOG \| grep "Temperatur: CPU" \| tail -5`; `LOG \| grep -cE "Kuehlung/Lueftung pruefen\|Rueckkasten/Lueftung pruefen\|Drosselung/Unterspannung"` | `throttled=0x0`; CPU < 80 °C; Gehäuseluft < 50 °C (`-` heißt kein BME280, dann nur CPU bewerten, D1); Zähler 0 | Drosselung (Bit 1–3/17–19) oder ≥ 80 °C: Lüftung des Pfostens nachbessern (Öffnungen unten und oben, Luftweg hinter dem Rahmen), 3 h wiederholen. Gehäuseluft ≥ 50 °C ohne Drosselung: Wert notieren, Entscheidung Lera | | offen |
| M9 | Strom unter Last | während Auslösung mit Blitz: `vcgencmd get_throttled` | Bit 0 und 16 nicht gesetzt (`0x0`, `0x2`, `0x20000` ohne Bit 0/16 sind ok) | Bit 0/16 gesetzt: anderes Netzteil (5 V/5 A, offizielles Pi-5-Netzteil) oder kürzeres Kabel, wiederholen | | offen |
| Gemälde | Demo-Ablage | `ls ~/.elder-berry/portrait/paintings \| grep -c _demo_` | Zahl = Anzahl der Demo-Auslösungen mit `ok` | WARNING `Gemaelde nicht gespeichert`: `df -h ~` (unter 200 MB frei wird nicht gespeichert) | | offen |

### Schritt 7 – OpenAI-Probelauf mit Testfoto (Kosten)

Dienst stoppen. Dasselbe Testfoto wie bei B3 (`~/Testfoto_Fiktiv.jpg`). Der
Schlüssel wird verdeckt abgefragt und nicht gespeichert.

```bash
.venv/bin/python scripts/portrait_scene_test.py ~/Testfoto_Fiktiv.jpg --scene s1_moonlit_parlour --runs 2 --provider openai
```

| # | Prüfung | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|
| P1 | Dauer je Lauf (Ausgabe `... lauf N: ok X.Xs`, CSV `dauer_s`) | beide `ok`; Referenz PC 6,6–10,0 s (#1764); Pi-Werte notieren | `status=error http=401`: Schlüssel falsch, neu setzen und im Skript neu eingeben. `insufficient_quota`/`billing_hard_limit_reached`: Guthaben/Limit beim Anbieter. `moderation_blocked`: anderes Testfoto. Netzfehler: Netz prüfen | | offen |
| P2 | Szenenqualität | Ergebnisbild aus dem ausgegebenen Verzeichnis per `scp` holen und ansehen: Gesicht erkennbar, Stil passt | Nicht brauchbar: Journal-Eintrag mit Bild an cd (Szenenwahl), keine Code-Änderung | | offen |
| P3 | Kosten | OpenAI-Nutzungsübersicht des Projekts; Ausgabenlimit gesetzt | Limit setzen (§5) | | offen |
| P4 | Anbieter aktiv: Override `portrait.provider: openai` (Demo-Schlüssel `demo_delay_s`, `demo_outcome` entfernen), Neustart; `journalctl -u elder-berry-frame -n 80 -o cat \| grep -E "Bildanbieter\|Portrait: Anbieter"` | `Bildanbieter: OpenAI direkt (OpenAIImageGenerator(model='gpt-image-2.6-flare', quality='low', size='1536x864')).` und `Portrait: Anbieter=openai Zeitlimit=90s Obergrenze=40/h Szenen=6 Sensor=ja Kamera=ja` | `Kein Rahmen-Schluessel fuer Anbieter openai`: Schlüssel setzen; `Sensor=nein`/`Kamera=nein`: I²C/Kamera prüfen (§2) | | offen |

### Schritt 8 – M7 Ende-zu-Ende im Hotspot (A1, A3, A4a, A5, A6, A7)

Tower aus, nur Handy-Hotspot, `provider: openai`. Der Pi sitzt zwischen
Display-Rückseite und Querleisten; Metall dort kann den Empfang dämpfen
(#1938 Punkt 7). Startmarke: `touch ~/.elder-berry/startmarke; date`
(nicht unter `/tmp`). Journald kann auf dem Pi flüchtig sein; deshalb A3,
A5 und A6 **vor** dem Neustart aus A6 auswerten und das Log vorher in eine
Datei sichern (Zeile „Log sichern“).

| # | Prüfung | Befehl / Vorgehen | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| A1 | autark, Start bis Gemälde | Strom aus/an, Zeit stoppen; `ss -tlnp \| grep 8000`; `LOG \| grep -iE "tower\|matrix\|tunnel\|8000"` | Landhaus ≤ 90 s nach Einschalten ohne Eingriff; kein Port 8000; keine Treffer | Treffer oder Port: Unit prüfen (`ExecStart` mit `--profile frame`), Journal-Eintrag an cc. Kein Bild: Schritt 1 E-1e | | offen |
| Log sichern | vor jeder Auswertung | `journalctl -u elder-berry-frame -o cat --since "$(date -r ~/.elder-berry/startmarke '+%F %T')" > ~/.elder-berry/m7.log; wc -l ~/.elder-berry/m7.log` | Datei vorhanden, Zeilenzahl > 0; `LOG` kann ab hier durch `cat ~/.elder-berry/m7.log` ersetzt werden | 0 Zeilen: Startmarke fehlt oder Zeit falsch; `journalctl -u elder-berry-frame -b -o cat > ~/.elder-berry/m7.log` als Ersatz | | offen |
| A3/M7 | 10 Auslösungen, 1–2 Personen | zwischen den Auslösungen ≥ 5 s weg und 20 s warten; danach Log sichern und `cat ~/.elder-berry/m7.log \| .venv/bin/python scripts/frame_log_summary.py` | `BESTANDEN` (Exit 0): alle Zyklen `portraet` oder `rueckfall:*`, `Haenger 0`, `Watchdog 0`, `Maximum bis Anzeige ≤ 95 s`; Spalte Szene ohne Wiederholung, bis alle 6 dran waren | `NICHT BESTANDEN` wegen Maximum: Hotspot-Signal (Handy näher, Pi-Position), einzelne Dauern mit P1 vergleichen. `HAENGER` oder `Watchdog > 0`: Stopp, `journalctl -u elder-berry-frame -b -o cat > ~/m7.log` sichern, Journal-Eintrag an cc | | offen |
| A4a | Netz weg | Hotspot aus, eine Auslösung | Schockbild ≤ 10 s; Log `Zyklus N: Rueckfall (error).` oder `(timeout)`, danach Landhaus | Schockbild erst nach 90 s: nur `timeout`, akzeptabel aber notieren. Kein Rückfall: Stopp, Journal-Eintrag an cc | | offen |
| A5 | keine Gästefotos/Schlüssel auf Platte/Log | **vor** dem Neustart in A6: `test -f ~/.elder-berry/startmarke && echo MARKE OK`; dann `sudo find / -xdev -newer ~/.elder-berry/startmarke \( -iname '*.jpg' -o -iname '*.png' \) 2>/dev/null \| grep -v portrait/paintings`; `cat ~/.elder-berry/m7.log \| grep -ciE "sk-or\|sk-proj\|base64,\|data:image"` | `MARKE OK` erscheint (sonst ist das find-Ergebnis wertlos); keine Treffer; Zähler 0 | Keine Marke: Marke neu setzen, A1–A3 wiederholen. Treffer: Stopp, Pfad notieren, **nicht** löschen, Journal-Eintrag an cc (Datenschutz) | | offen |
| A6 | Persistenz | `ls ~/.elder-berry/portrait/paintings \| grep -vc _demo_` notieren und mit `Gemaelde gespeichert N` aus der A3-Auswertung vergleichen; erst dann `sudo reboot`; danach den `ls`-Befehl erneut | Zahl = N und gleich vor/nach Neustart | Ungleich: `df -h ~`, WARNING `Gemaelde nicht gespeichert` in `~/.elder-berry/m7.log`; Journal-Eintrag an cc | | offen |
| A7 | Ausrichtung | Sichtprüfung am Display | Gemälde quer, unverzerrt; Person aufrecht | `camera.rotation` (Schritt 4) bzw. `display.rotation` (Schritt 2) prüfen | | offen |

### Schritt 9 – Kaltstart im Endzustand

Alle Overrides stehen (Rotation, Schwellen, Kamera, `face.detector`,
`provider: openai`). Strom aus, 30 s warten, Strom an, nichts anfassen.

| # | Prüfung | Befehl | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| K-1 | Autostart | `systemctl is-enabled elder-berry-frame`; `journalctl -u elder-berry-frame -b -o cat \| head -20` | `enabled`; Zeilen `Raumdisplay 'frame': Treiber=kmsdrm Rotation=<M3> FPS=30 Modus=portrait/-`, `Bildanbieter: OpenAI direkt`, `Portrait-Modus bereit (Landhaus, textfrei).`; Landhaus ≤ 90 s | `Display-Init fehlgeschlagen`: Desktop aktiv oder Gruppen fehlen (§1, §2). `Konfiguration ungueltig`: Override. Kein Log: Unit nicht enabled (§7) | | offen |
| K-2 | Stamm getrennt | auf dem **Stamm-Pi**: `systemctl list-unit-files \| grep elder-berry` | keine `elder-berry-frame`-Unit | Unit dort entfernen (`rahmen_setup.md` §8 Punkt 4) | | offen |
| K-3 | erste Auslösung nach Kaltstart | eine Person, `LOG \| grep -E "Ausloesung 1\|Zyklus 1"` | `Ausloesung 1: Blitz und Aufnahme.` und `Zyklus 1: Portraet nach X s` | Rückfall: Grund aus dem Log, nach Schritt 8 behandeln | | offen |

### Schritt 10 – Umschalten auf OpenRouter üben (Reserve)

Per SSH über den Hotspot, `docs/rahmen_setup.md` §5.1.

| # | Prüfung | Befehl | Erwartet / Grenzwert | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| R-1 | Modell verfügbar | `curl -s https://openrouter.ai/api/v1/images/models \| grep -c gpt-image-2.6-flare` | > 0 | 0: OpenRouter als Reserve entfällt, im Journal vermerken | | offen |
| R-2 | Umschalten | §5.1 Schritt 1 und 2; `journalctl -u elder-berry-frame -n 80 -o cat \| grep -E "Bildanbieter\|Portrait: Anbieter"` | `Bildanbieter: OpenRouter (...)` und `Portrait: Anbieter=openrouter ...` | `Kein Rahmen-Schluessel fuer Anbieter openrouter`: Schlüssel setzen. SSH über Hotspot geht nicht: IP in der Geräteliste des Handys, `nmcli` (§6) | | offen |
| R-3 | 1–2 Auslösungen über OpenRouter | `LOG \| .venv/bin/python scripts/frame_log_summary.py` | `portraet`, Dauer notieren (PC-Referenz 13,1 s, #1753) | `rueckfall:credit_exhausted`/`refused`: Guthaben bzw. Data Policies des Rahmenschlüssels (§9) | | offen |
| R-4 | Zurück auf OpenAI | §5.1 mit `openai`, Kontrolle wie R-2 | `Bildanbieter: OpenAI direkt (...)` | wie R-2 | | offen |

### Schritt 11 – Abschluss: Commit festschreiben

| # | Prüfung | Befehl | Erwartet | Bei „nicht bestanden“ | Messwert | Status |
|---|---|---|---|---|---|---|
| F-1 | Stand sauber | `cd /home/pi/elder-berry && git status --short` | leer | Lokale Änderungen klären, nicht verwerfen ohne Blick | | offen |
| F-2 | Abgenommenen Commit festschreiben (einzige Stelle, die diese Datei schreibt) | `git rev-parse HEAD \| tee ~/.elder-berry/rahmen_commit.txt` | Commit hier eintragen: `________________` | Alle Schritte 1–10 bestanden? Sonst nicht schreiben | | offen |
| F-3 | Override sichern | `cp ~/.elder-berry/frame_config.yaml ~/.elder-berry/frame_config.yaml.abnahme` | Kopie vorhanden | – | | offen |
| F-4 | Festschreiben | kein `git pull`, kein `pip install`, keine Override-Änderung bis nach der Party (außer §5.1) | – | Nach jeder Änderung Schritt 9 wiederholen | | offen |

---

## Teil A – in CI bzw. lokal geprüft (kein Hardware-Nachweis)

| Bereich | Tests | Ergebnis |
|---|---|---|
| Zustandsmaschine: Auslösung nur bei FOCUSED, eine Auslösung pro Anwesenheit, Wiederscharf nach AWAY ≥ 3 s + Mindestzykluszeit + freiem Worker, 90-s-Timeout, Haltezeit 30/90 s, Kredit-Sperre, Stundenlimit, Leerlauf-Variante | `tests/test_portrait_state_machine.py` | siehe PR / Journal |
| Zeitachse (Zeitraffer, Tür nicht vor 3 s, Werte wie Paket 4/7/13/45 s) | `tests/test_house_timeline.py` | |
| Landhaus-Animation: Assets gegen Manifest/ZIP-Hash, kein Text in keinem Zustand, Schwelle ändert sich ≤ 4 s, Blitz hell | `tests/test_house_animation.py` | |
| Worker: kein API-Aufruf ohne Gesicht, Fehlerkategorien, verspätete Antwort verworfen + nicht gespeichert, **kein Datei-I/O** im Zyklus, Foto/Anfrage nach Ausgang frei (weakref) | `tests/test_portrait_worker.py` | |
| Portrait-Modus mit Dummy-Display bei Rotation 90: Ablauf, Rückfälle, Timeout, Watchdog, ohne Sensor, ohne Kamera | `tests/test_portrait_mode.py` | |
| OpenAI direkt: Multipart-Request, Statuszuordnung, keine Schlüssel/Bilddaten im Log | `tests/test_openai_image_generator.py` | |
| Anbieterwahl: genau ein Anbieter, eigener Rahmenschlüssel, keine Weiterleitung, Keyring-Bestand geschützt | `tests/test_frame_portrait.py`, `tests/test_set_frame_api_key.py` | |
| Gemäldeablage atomar, voller Speicher, Dateiname | `tests/test_painting_store.py` | |
| Profil `frame --frame-mode portrait` ohne Hardware, Exit 3 bei Watchdog | `tests/test_frame_profile.py` | |
| Konfiguration `portrait`, `camera.exposure_value` | `tests/test_portrait_config.py`, `tests/test_camera_controller_frame.py` | |
| Log-Auswertung für A3/M7 | `tests/test_frame_log_summary.py` | |

Lokaler Lauf 2026-12-24 an `main` `ce1586c` (Windows, Worktree, venv des
Hauptordners, Auswahl von 29 Testdateien zu Rahmen, Portrait, Sensoren,
Kamera und Bild-APIs): 522 passed, 4 skipped. Kein Hardware-Nachweis.

Nicht in CI: OpenCV/Haar mit echter Kaskade, picamera2, I²C, kmsdrm, echte
API-Aufrufe.

---

## Teil B – am Rahmen-Pi (Lera)

### B0 Vorbedingungen

| # | Prüfung | Kommando | Erwartet / Grenzwert | Messwert | Status |
|---|---|---|---|---|---|
| M-E0-1 | Pillow-/numpy-/cv2-Quelle | `.venv/bin/python -c "import PIL, numpy, cv2; print(PIL.__file__, numpy.__file__, cv2.__version__)"` | alle `/usr/lib/python3/dist-packages`, cv2 4.x | | offen |
| A11 | nur pygame-ce | `.venv/bin/pip show pygame; .venv/bin/pip show pygame-ce \| head -2` | pygame: not found; pygame-ce vorhanden | | offen |
| M-E0-2 | SecretStore-Pfad | `.venv/bin/python -c "import keyring; print(keyring.get_keyring())"` | Ausgabe notieren; der Rahmen nutzt unabhängig davon `use_keyring=False` | | offen |
| M-E0-3 | AF + Haar-Kaskade | `.venv/bin/python -c "from picamera2 import Picamera2 as P; c=P(); print('AfMode' in c.camera_controls); c.close()"` und `.venv/bin/python -c "import cv2; print(hasattr(cv2,'CascadeClassifier'))"` | `True`, `True` | | offen |
| M-E0-4 | Importzeit/RAM | `.venv/bin/python -X importtime -c "import elder_berry.room_display.frame_portrait" 2>&1 \| sort -t'\|' -k2 -n \| tail -5` und im Betrieb `ps -o rss= -C python3` | notieren (keine Grenze im Konzept) | | offen |
| A12a | Schlüssel gesetzt, nicht im Repo | `.venv/bin/python scripts/set_frame_api_key.py --provider <p> --check; git grep -nE "sk-(or\|proj)-" -- . ':!tests'` | „gesetzt“; git grep ohne Treffer | | offen |

### B1 Hardware-Probeläufe (Diagnoseansichten, Dienst vorher stoppen)

`sudo systemctl stop elder-berry-frame`, danach jeweils
`.venv/bin/python scripts/start_rpi5.py --profile frame --frame-view <ansicht>`.

| # | Prüfung | Ansicht | Erwartet / Grenzwert | Messwert | Status |
|---|---|---|---|---|---|
| M3 | Querformat | `testbild` | „OBEN LINKS“ oben links, Kreis rund; Rotation in den Override | | offen |
| M4′ | Überblendungen | `ueberblendung` | Zusammenfassung im Log: mittel ≥ 24 FPS | | offen |
| M5 | APDS-Auslöseabstand | `naeherung` | Grundwert stabil ±15; Gesicht 40 cm ≥ Grundwert+40; Schwellen in den Override | | offen |
| M6 | Kameraausschnitt 1 und 2 Personen | `kamera` | Gesichter vollständig, nicht am Rand, aufrecht; `camera.rotation` im Override | | offen |
| D2 | Dauer Gesichtsprüfung | `kamera` | Logzeile „Pruefung [haar] mittel … max …“ < 300 ms → `face.detector: haar`, sonst `none` | | offen |
| AF | ein AF-Zyklus pro Burst | `kamera` | AF-Status „ja (scharf)“, im Burst „Fokus wiederverwendet“ | | offen |
| AF-Timeout | kein Hänger nach AF-Timeout (#1772) | `kamera`, Objektiv abdecken bzw. sehr nah verdecken | WARNING „Autofokus-Zyklus abgebrochen (Zeitlimit … Job abgeraeumt)“, nächste Aufnahme läuft; scheitert eine Aufnahme, „AUFNAHME FEHLGESCHLAGEN“ und neuer Versuch nach 2 s; kein Stillstand | | offen |
| Belichtung | Partylicht | `kamera` | Gesicht weder ab- noch überbelichtet; sonst `camera.exposure_value` (z. B. +0,5) setzen und wiederholen | | offen |

### B2 Blitz-Zeitpunkt und Wartefolge am Rahmen (ohne Kosten)

Override im vorhandenen `portrait:`-Block (Blockform): `provider: demo`,
`demo_delay_s: 13`. Dann Dienst neu starten und eine Person auslösen lassen.

| # | Prüfung | Kommando / Vorgehen | Erwartet / Grenzwert | Messwert | Status |
|---|---|---|---|---|---|
| Blitz | Aufnahme fällt in den hellen Blitz | `LOG \| grep "nach Blitz"` | Logzeile „Aufnahme X ms nach Blitz, Burst Y ms“. Der helle Blitz dauert 120 ms. Liegt X+Burst deutlich darüber, profitiert nur die erste Aufnahme. Entscheidung Lera: so lassen oder `flash_capture_delay_s` anpassen | | offen |
| FPS | Wartefolge flüssig bei Rotation 90 | `LOG \| grep "FPS (Ueberblendung)"` | mittel ≥ 24 FPS während Wartefolge/Enthüllung (Maßstab M4′) | | offen |
| A-W1 | kein Text | Sichtprüfung über alle Zustände | zu keinem Zeitpunkt Text sichtbar | | offen |
| A-W2 | 13 s und 45 s mit zwei Personen | `demo_delay_s: 13` bzw. `45`; je eine Person, Hinweis nur „Das Bild macht Fotos.“ | beide bleiben bis zur Enthüllung | | offen |
| A-W3 | 45-s-Lauf hängt nicht | wie A-W2 (45 s) | keine Person sagt „hängt/kaputt“ | | offen |
| A-W4 | 13-s-Lauf: Gestalt an der Tür | wie A-W2 (13 s) | Gestalt kommt ungefähr bei Enthüllung an der Tür an | | offen |

### B3 Probelauf Anbieter mit Testfoto (Kosten!)

Dasselbe Testfoto (z. B. `Testfoto_Fiktiv.jpg` aus dem Paket #1767), dieselbe
Szene, je Anbieter 2 Läufe. Der Schlüssel wird je Lauf verdeckt abgefragt und
nicht gespeichert. Die Ergebnisbilder landen im ausgegebenen Temp-Verzeichnis.

```bash
.venv/bin/python scripts/portrait_scene_test.py ~/Testfoto_Fiktiv.jpg --scene s1_moonlit_parlour --runs 2
.venv/bin/python scripts/portrait_scene_test.py ~/Testfoto_Fiktiv.jpg --scene s1_moonlit_parlour --runs 2 --provider openai
```

| # | Prüfung | Erwartet | Messwert | Status |
|---|---|---|---|---|
| P1 | Dauer je Lauf (CSV `dauer_s`) | Referenz PC: OpenAI direkt 6,6–10,0 s (#1764), OpenRouter 13,1 s (#1753). Pi-Werte notieren | | offen |
| P2 | Szenenqualität am 7-Zoll-Display | Gesichter erkennbar, Stil passt | | offen |
| P3 | Kosten | OpenRouter: CSV `kosten_usd`; OpenAI: Nutzungsübersicht des Kontos | | offen |
| P4 | Entscheidung Anbieter | Lera trägt `portrait.provider` ein | | offen |

### B4 Ende-zu-Ende im Hotspot (M7, A1–A7, A12)

Tower aus, nur Handy-Hotspot, gewählter echter Anbieter. Startmarke setzen:
`touch ~/.elder-berry/startmarke; date` (nicht unter `/tmp`, das wird beim
Neustart geleert). A3, A5 und A6 vor dem Neustart auswerten, Log vorher
sichern (Endaufbau Schritt 8, Zeile „Log sichern“).

| # | Prüfung | Kommando / Vorgehen | Erwartet / Grenzwert | Messwert | Status |
|---|---|---|---|---|---|
| A1 | autark, Start bis Gemälde | Strom aus/an, Zeit stoppen; `ss -tlnp \| grep 8000`; `LOG \| grep -iE "tower\|matrix\|tunnel\|8000"` | Gemälde ≤ 90 s nach Einschalten ohne Eingriff; kein Port 8000; keine Treffer | | offen |
| A2 | Auslösung | zwei Durchgänge (mit `provider: demo`): 1 Person bleibt 60 s bzw. 120 s, geht ≥ 5 s weg und kommt wieder; 10× Vorbeigehen in 1 m | genau 1 Aufnahme pro Annäherung; kein Doppelauslösen beim Stehenbleiben; Gemälde bleibt die Haltezeit stehen; Vorbeigehen 0 Auslösungen (`LOG \| grep -c Ausloesung`); `LOG \| grep -c "Sensorfehler angenommen"` = 0 (braucht `proximity.fault_after_s: 240`, #1997 R1) | | offen |
| A3/M7 | 10 Auslösungen, 1–2 Personen | danach `LOG \| .venv/bin/python scripts/frame_log_summary.py` | alle enden in Porträt oder Rückfall, kein Hänger, Maximum ≤ 95 s (Exit 0, „BESTANDEN“); keine Szene doppelt, bis alle dran waren | | offen |
| A4a | Netz weg | Hotspot aus, auslösen | Schockbild ≤ 10 s, dann zurück zum Landhaus | | offen |
| A4b | 90-s-Timeout | Override `provider: demo, demo_outcome: timeout, demo_delay_s: 120` | Schockbild nach 90 s; Auswertung zeigt `rueckfall:timeout` ≈ 90,6 s | | offen |
| A4c | kein Gesicht | Gesicht abwenden bzw. Kamera abdecken (nur mit `face.detector: haar`) | `LOG \| grep -E "Gesicht nein\|Rueckfall \(no_face\)"` trifft; **kein** `Portrait: capture -> generating` und **keine** Zeile „Image API“ für diesen Zyklus (OpenAI loggt jede Anfrage als `OpenAI Image API: status=...`; OpenRouter loggt nur Fehler, dort zählt die fehlende `capture -> generating`-Zeile) | | offen |
| A4d | 402/Kredit | Override `provider: demo, demo_outcome: 402`; zweimal auslösen | 1. Zyklus Rückfall, 2. „Rueckfall ohne Aufnahme (credit_locked)“, kein Aufnahme-Log | | offen |
| A5 | keine Gästefotos/Schlüssel auf Platte/Log | vor dem Neustart: `test -f ~/.elder-berry/startmarke && echo MARKE OK`; `sudo find / -xdev -newer ~/.elder-berry/startmarke \( -iname '*.jpg' -o -iname '*.png' \) 2>/dev/null \| grep -v portrait/paintings`; `LOG \| grep -ciE "sk-or\|sk-proj\|base64,\|data:image"` | `MARKE OK`; keine Treffer; Zähler 0 | | offen |
| A6 | Persistenz | `ls ~/.elder-berry/portrait/paintings \| grep -vc _demo_` vor dem `sudo reboot` notieren und mit „Gemaelde gespeichert“ aus der (vorher gezogenen) Auswertung vergleichen, danach erneut zählen | Zahl gleich vor/nach Neustart = erfolgreiche Generierungen | | offen |
| A7 | Ausrichtung | Sichtprüfung | Gemälde quer, unverzerrt; Person im Porträt aufrecht | | offen |
| A12b | Limit, Widerruf | Anbieter-Konto | Kreditlimit gesetzt; Widerruf in Checkliste (`rahmen_setup.md` §9) | | offen |
| Autostart | getrennt vom Stamm | `systemctl is-enabled elder-berry-frame`; auf dem **Stamm-Pi** `systemctl list-unit-files \| grep elder-berry` | Rahmen: enabled; Stamm-Pi: keine frame-Unit | | offen |

### B5 Wärme, Strom, Stamm (A8, A10/M8, M9)

| # | Prüfung | Kommando | Erwartet / Grenzwert | Messwert | Status |
|---|---|---|---|---|---|
| M8/A10 | 3 h im geschlossenen Rahmen | danach `vcgencmd get_throttled`; `LOG \| grep "Temperatur: CPU" \| tail -5` | `throttled=0x0`, CPU < 80 °C, Gehäuse < 50 °C | | offen |
| M9 | Strom unter Last | während Generierung + Blitz: `vcgencmd get_throttled` | Bit 0/16 nicht gesetzt | | offen |
| A8 | Stamm unverändert | Stamm-Pi: `python scripts/start_rpi5.py` wie bisher | Avatar rendert; CI grün | | offen |
| A9 | Qualität | CI des Draft-PR | alle Jobs grün (Ausnahme: bekannte `codecov/patch`) | | offen |

---

## Bekannte offene Punkte (vor der Live-Abnahme klären)

- **B1 (im Code behoben, am Pi offen):** Die Korrekturen aus #1496 wurden
  neu umgesetzt (#1772, PR #439): AF-Timeout mit `cancel_all_and_flush` und
  `AfTrigger=Cancel`, `camera.capture_timeout_s` (5 s), APDS-Lesefehler-
  Kontinuität, letzter M4′-Frame. Am Pi noch zu prüfen (Zeile AF-Timeout in
  B1 oben). Der Portrait-Watchdog bleibt als zweite Sicherung (Exit 3,
  systemd-Neustart).
- Die Fehlercodes der direkten OpenAI-API (`moderation_blocked`,
  `insufficient_quota`, `billing_hard_limit_reached`) sind nach Doku
  zugeordnet, aber nicht live gegen jeden Fall geprüft.
