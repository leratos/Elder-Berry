# Rahmen-Pi: Abnahme Phase 111 E5/E6 (Auftrag elder-berry#1767)

Protokollvorlage für Lera. Jeder Prüfpunkt nennt das Kommando, das
erwartete Ergebnis bzw. den Grenzwert und Felder für Messwert und Status.
**Status:** `offen` (noch nicht am Pi geprüft), `bestanden`, `nicht bestanden`.
Ein Punkt gilt erst als bestanden, wenn er am tatsächlichen Aufbau
gemessen wurde. Ein grüner CI-Test ist kein Hardware-Nachweis. #1767 verlangt ausdrücklich:
keine Freigabe aus einem simulierten Test.

Setup und Befehlsgrundlagen: `docs/rahmen_setup.md`. Alle Befehle laufen auf
dem Rahmen-Pi in `/home/pi/elder-berry`. `LOG` steht kurz für
`journalctl -u elder-berry-frame -o cat --since "<Startzeit>"`.

**Konfig-Wechsel für Testläufe:** In `~/.elder-berry/frame_config.yaml`
unter `portrait:` die genannten Schlüssel setzen, dann
`sudo systemctl restart elder-berry-frame`. Nach dem Test wieder entfernen.
`--frame-config <datei>` ersetzt den User-Override vollständig (die
Kalibrierung ginge verloren). Für Testläufe deshalb den User-Override
bearbeiten.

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

Override: `portrait: {provider: demo, demo_delay_s: 13}`. Dann Dienst
neu starten und eine Person auslösen lassen.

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
`touch /tmp/startmarke; date`.

| # | Prüfung | Kommando / Vorgehen | Erwartet / Grenzwert | Messwert | Status |
|---|---|---|---|---|---|
| A1 | autark, Start bis Gemälde | Strom aus/an, Zeit stoppen; `ss -tlnp \| grep 8000`; `LOG \| grep -iE "tower\|matrix\|tunnel\|8000"` | Gemälde ≤ 90 s nach Einschalten ohne Eingriff; kein Port 8000; keine Treffer | | offen |
| A2 | Auslösung | 1 Person nähert sich und bleibt 60 s; geht ≥ 3 s weg und kommt wieder; 10× Vorbeigehen in 1 m (mit `provider: demo`) | genau 1 Aufnahme pro Annäherung; kein Doppelauslösen beim Stehenbleiben; Vorbeigehen 0 Auslösungen (`LOG \| grep -c Ausloesung`) | | offen |
| A3/M7 | 10 Auslösungen, 1–2 Personen | danach `LOG \| .venv/bin/python scripts/frame_log_summary.py` | alle enden in Porträt oder Rückfall, kein Hänger, Maximum ≤ 95 s (Exit 0, „BESTANDEN“); keine Szene doppelt, bis alle dran waren | | offen |
| A4a | Netz weg | Hotspot aus, auslösen | Schockbild ≤ 10 s, dann zurück zum Landhaus | | offen |
| A4b | 90-s-Timeout | Override `provider: demo, demo_outcome: timeout, demo_delay_s: 120` | Schockbild nach 90 s; Auswertung zeigt `rueckfall:timeout` ≈ 90,6 s | | offen |
| A4c | kein Gesicht | Gesicht abwenden bzw. Kamera abdecken | `LOG \| grep "Rueckfall (no_face)"`; **keine** Zeile „Image API“ für diesen Zyklus | | offen |
| A4d | 402/Kredit | Override `provider: demo, demo_outcome: 402`; zweimal auslösen | 1. Zyklus Rückfall, 2. „Rueckfall ohne Aufnahme (credit_locked)“, kein Aufnahme-Log | | offen |
| A5 | keine Gästefotos/Schlüssel auf Platte/Log | `sudo find / -xdev -newer /tmp/startmarke \( -iname '*.jpg' -o -iname '*.png' \) 2>/dev/null \| grep -v portrait/paintings`; `LOG \| grep -ciE "sk-or\|sk-proj\|base64,\|data:image"` | keine Treffer; Zähler 0 | | offen |
| A6 | Persistenz | `ls ~/.elder-berry/portrait/paintings \| grep -vc demo` vor/nach `sudo reboot`; mit „Gemaelde gespeichert“ aus der Auswertung vergleichen | Zahl gleich vor/nach Neustart = erfolgreiche Generierungen | | offen |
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
