# Rahmen-Pi: Setup, Autostart und Betrieb (Phase 111, E6)

Gilt für den **eigenen Silvester-Rahmen-Pi** (Raspberry Pi 5, 16 GB, #1484).
Er läuft mit `--profile frame`. Der Stamm-Pi und `docs/rpi5_setup.md`
bleiben davon unberührt.

Grundlagen: Konzept `docs/concepts/phase-111-raumdisplay-grusel-portrait.md`
(§4.1, §4.6–§4.8), der Auftrag elder-berry#1767 und die Berichtigung für den
Endaufbau elder-berry#1992. Abnahmebefehle mit erwarteten Ergebnissen stehen
in `docs/rahmen_abnahme.md`, die Reihenfolge für den Endaufbau dort im
Abschnitt „Endaufbau“.

Stand dieser Anleitung: E5/E6 sind seit 2026-12-07 auf `main` (Commit
`30843cc`, PR #438, elder-berry#1779). Die Befehle wurden am 2026-12-24 gegen
`main` `ce1586c` geprüft (Skripte, CLI-Optionen, Logzeilen); Hardware-Läufe
gab es dabei nicht.

Platzhalter: Benutzer `pi`, Repo `/home/pi/elder-berry`. Wenn bei dir ein
anderer Benutzer oder Pfad gilt, ersetze ihn überall, auch in der Unit.

---

## 1. Betriebssystem

- Raspberry Pi OS **Lite** (Bookworm oder neuer, 64 bit), ohne Desktop. Ein
  laufender Desktop belegt das DRM-Gerät, dann kann kmsdrm das Display nicht
  öffnen (#1489). Wenn ein Desktop installiert ist:
  `sudo systemctl set-default multi-user.target && sudo reboot`.
- Display (Touch Display 2), Camera Module 3 und APDS-9960/BME280 an I²C-Bus 1
  angeschlossen.

## 2. Systempakete, I²C, Gruppen

```bash
sudo apt update
sudo apt install -y git python3-venv python3-picamera2 python3-pil \
    python3-opencv opencv-data i2c-tools
sudo raspi-config nonint do_i2c 0
sudo usermod -aG video,render,i2c pi
sudo reboot
```

Wichtig (§4.8, Ae7):
- Installiere **kein** `python3-pygame` per apt. Im venv liegt nur pygame-ce.
- Pillow, numpy, picamera2 und OpenCV kommen **nur per apt**. Installiere
  sie nicht per pip, auch nicht `opencv-python`.

Kontrolle nach dem Neustart:

```bash
groups                 # enthaelt video render i2c
i2cdetect -y 1         # 39 (APDS-9960) und 76 (BME280)
rpicam-hello --list-cameras   # imx708 sichtbar
```

## 3. Repo und venv

Installiert und aktualisiert wird **über `main`**. Die früher genannten
Branches `feature/phase-111-e5-e6-silvester-rahmen` und
`phase-111-raumdisplay-portrait-tpr2` sind auf GitHub gelöscht; ein
`git checkout` darauf scheitert.

```bash
cd /home/pi
git clone https://github.com/leratos/Elder-Berry.git elder-berry   # falls noch nicht vorhanden
cd /home/pi/elder-berry
git fetch origin
git checkout main
git pull --ff-only
git rev-parse --short HEAD    # Stand notieren (§3.1)

python3 -m venv --system-site-packages .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[frame]"
```

Das venv **muss** `--system-site-packages` haben, sonst fehlen picamera2,
Pillow und OpenCV. Bei einem vorhandenen venv prüfst du das mit
`grep include-system-site-packages .venv/pyvenv.cfg`. Steht dort `false`,
legst du das venv mit `rm -rf .venv` neu an.

Die Landhaus-Assets liegen im Paket (`src/elder_berry/room_display/portrait/assets/landhaus/`)
und werden über die editierbare Installation (`-e`) gefunden.

Kontrolle (A11):

```bash
.venv/bin/pip show pygame            # -> WARNING: Package(s) not found
.venv/bin/pip show pygame-ce | head -2
.venv/bin/python -c "import PIL, numpy, cv2, picamera2; print(PIL.__file__, numpy.__file__, cv2.__version__, cv2.__file__)"
# erwartet: alle unter /usr/lib/python3/dist-packages, cv2 4.x
```

### 3.1 Stand festhalten, aktualisieren, festschreiben

Der Rahmen läuft auf einem **festen Commit**, nicht auf „dem neuesten
Stand“. Jeder Commit auf `main` ab `30843cc` enthält E5/E6 (Portrait-Modus,
Unit, Skripte); ältere Stände haben keinen Portrait-Modus.

**Zwei Dateien, zwei Bedeutungen:**
- `~/.elder-berry/rahmen_commit.txt` = der **abgenommene** Stand. Sie wird
  **ausschließlich** im letzten Schritt der Abnahme geschrieben
  (`docs/rahmen_abnahme.md`, Endaufbau Schritt 11), nie beim Aktualisieren.
- `~/.elder-berry/rahmen_commit_vorher.txt` = der Stand **vor** der letzten
  Aktualisierung. Sie wird beim Aktualisieren geschrieben, damit ein
  fehlerhaftes Update zurückgenommen werden kann (§8a).

**Stand ansehen** (jederzeit):

```bash
cd /home/pi/elder-berry
git status --short            # muss leer sein (keine lokalen Aenderungen)
git rev-parse --short HEAD
cat ~/.elder-berry/rahmen_commit.txt 2>/dev/null || echo "noch kein abgenommener Stand"
```

**Aktualisieren** (nur vor der Abnahme, oder wenn ein Fehler am Rahmen einen
Fix von `main` braucht):

```bash
sudo systemctl stop elder-berry-frame
cd /home/pi/elder-berry
git rev-parse HEAD | tee ~/.elder-berry/rahmen_commit_vorher.txt   # Stand VOR dem Update sichern
git fetch origin
git checkout main
git pull --ff-only
git diff --stat "$(cat ~/.elder-berry/rahmen_commit_vorher.txt)" HEAD -- pyproject.toml   # Ausgabe leer: pip-Schritt entfaellt
.venv/bin/pip install -e ".[frame]"              # nur, wenn pyproject.toml geaendert wurde
sudo systemctl start elder-berry-frame
```

`rahmen_commit.txt` bleibt dabei unverändert. Scheitert `git pull --ff-only`
(„Not possible to fast-forward“), gibt es lokale Commits oder Änderungen.
Nichts erzwingen: `git status`, `git log --oneline -3` ansehen und klären.
Nach jeder Aktualisierung nach bestandener Abnahme mindestens Kaltstart und
eine Demo-Auslösung wiederholen (`docs/rahmen_abnahme.md`, Endaufbau
Schritte 5 und 9) und erst dann Schritt 11 erneut ausführen.

**Festschreiben:** Nach bestandener Abnahme (Schritt 11) bleibt der Rahmen
bis nach der Party auf genau dem Commit aus `rahmen_commit.txt`. Kein
`git pull`, kein `pip install`.

## 4. Kalibrierung (User-Override)

Alle gerätespezifischen Werte stehen in `~/.elder-berry/frame_config.yaml`.
Die Datei enthält nur die Schlüssel, die vom Default abweichen. Ein
ungültiger Wert bricht den Start mit Exit 2 und einer klaren Meldung ab
(`Konfiguration ungueltig: ...` im Log; systemd startet alle 5 s neu, bis die
Datei stimmt). Die Messwerte stammen aus den Diagnoseansichten (siehe
`docs/rahmen_abnahme.md`, M3–M6):

```yaml
display:
  rotation: 90            # aus M3 (Testbild): 0/90/180/270
proximity:
  fault_after_s: 240      # elder-berry#1997 R1: Default 60 s ist zu kurz, ein wartender Gast
  fault_clear_s: 3        # steht laenger; direkt unter proximity, NICHT unter thresholds
  thresholds:             # aus M5 (Grundwert und Gesicht bei 40 cm), eingebaut gemessen
    baseline: 128
    focused_on: 30        # relativ zum Grundwert
    focused_off: 15
camera:
  rotation: 0             # aus M6: Person steht aufrecht
  exposure_value: null    # aus M6 bei Partylicht, z.B. 0.5
face:
  detector: haar          # D2: haar, wenn Pruefung < 300 ms, sonst none
portrait:
  provider: openai        # Entscheidung Lera elder-berry#1983: OpenAI direkt; openrouter = Reserve (§5.1)
```

Der Paket-Default für `portrait.provider` bleibt `openrouter`
(`src/elder_berry/room_display/frame_config.yaml`). Der Rahmen bekommt
`openai` deshalb über den User-Override, nicht im Repo.

Schreibweise: **Blockform** wie oben, je Sektion genau **ein** Block. Ein
zweiter `portrait:`-Block (z. B. unten angehängt) überschreibt den ersten
ohne Meldung, und die Kurzform `portrait: {provider: demo}` in einer Zeile
wird vom Umschalt-Befehl in §5.1 nicht gefunden. Für Testläufe änderst du
deshalb den vorhandenen `portrait:`-Block und legst keinen zweiten an.

`proximity.fault_after_s`/`fault_clear_s` (elder-berry#1997 R1): Der
Paket-Default meldet nach 60 s ununterbrochen FOCUSED einen Sensorfehler.
Wer auf sein Porträt wartet und es dann ansieht, steht länger. Mit dem
Default verschwindet das Gemälde nach 60 s, und der nächste Gast löst nicht
aus, solange jemand steht. 240 s liegt über dem längsten Zyklus (90 s
Zeitlimit + 90 s Anzeige), 3 s Rückkehr reicht, weil Wiederscharf ohnehin
AWAY ≥ 3 s braucht. Die Schlüssel gehören **direkt unter `proximity:`**;
unter `thresholds:` werden sie ohne Meldung ignoriert. Der Paket-Default
wird erst nach Silvester entschieden.

## 5. Schlüssel (A12)

Pro Rahmen ist genau **ein** Anbieter aktiv (`portrait.provider`), jeweils mit
eigenem Schlüssel und Kreditlimit. Es gibt keine automatische Weiterleitung
an einen zweiten Anbieter. Für Silvester (elder-berry#1983) gilt:
**Hauptweg OpenAI direkt, Reserve OpenRouter, beide Schlüssel eingespielt.**
Der Schlüssel landet verschlüsselt im SecretStore des Rahmens
(`~/.elder-berry/secrets.enc` + `secret.key`). Er steht nie in der
Shell-History, in einer Unit-Datei oder im Log.

```bash
cd /home/pi/elder-berry
# als Benutzer pi, NICHT mit sudo (der Dienst laeuft als pi)
.venv/bin/python scripts/set_frame_api_key.py --provider openai       # Hauptweg; fragt verdeckt, zweimal
.venv/bin/python scripts/set_frame_api_key.py --provider openrouter   # Reserve; ebenso
.venv/bin/python scripts/set_frame_api_key.py --provider openai --check
.venv/bin/python scripts/set_frame_api_key.py --provider openrouter --check
```

- `--check` gibt `openai: gesetzt.` bzw. `openrouter: gesetzt.` aus (Exit 0).
  `kein Schluessel gesetzt.` hat Exit 2. Der Wert wird nie angezeigt.
- Schlüsselnamen: `openai_frame_api_key` bzw. `openrouter_frame_api_key`.
  Sie sind getrennt von den Stammschlüsseln.
- Exit 3 heißt: `secrets.enc` existiert ohne `secret.key` (Keyring-Bestand).
  Dann nichts überschreiben, sondern klären (Ae6).
- Beim Anbieter je Schlüssel ein **Ausgabenlimit** setzen, soweit möglich.
  Lokal greift zusätzlich `portrait.hourly_limit` (40 Generierungen je
  Stunde).
- Löschen: `--delete`. Nach der Party **beide** Schlüssel beim Anbieter
  **widerrufen** (Checkliste §9).
- Fehlt der Schlüssel des aktiven Anbieters, startet der Rahmen trotzdem.
  Im Log steht dann `Kein Rahmen-Schluessel fuer Anbieter openai --
  Ausloesungen enden im Rueckfall.`, jede Auslösung endet im Schockbild.

### 5.1 Umschalten auf die Reserve (OpenRouter) – genau zwei Schritte

Es gibt keine Automatik. Fällt OpenAI aus (Fehler, Guthaben, Sperre), stellst
du per SSH (auch über den Hotspot, vorher geübt) um:

```bash
# Schritt 1: Anbieter im User-Override umstellen und kontrollieren
sed -i 's/^\( *provider: *\).*/\1openrouter/' ~/.elder-berry/frame_config.yaml && grep -n "provider:" ~/.elder-berry/frame_config.yaml
# Schritt 2: Dienst neu starten
sudo systemctl restart elder-berry-frame
```

Erwartete Ausgabe von Schritt 1: **genau eine** Zeile, und sie endet auf
`provider: openrouter`, z. B. `14:  provider: openrouter`. Alles andere
heißt, das Umschalten hat **nicht** gegriffen:
- Zwei Zeilen: zwei `portrait:`-Blöcke in der Datei; der letzte gewinnt
  ohne Meldung.
- Eine Zeile mit `portrait: {provider: ...}`: Kurzform, das `sed` trifft sie
  nicht (geprüft).
- Keine Zeile: Tippfehler.
Dann die Datei mit `nano ~/.elder-berry/frame_config.yaml` auf einen Block in
Blockform bringen (§4) und Schritt 1 wiederholen; sonst bleibt Schritt 2
wirkungslos.

Kontrolle, etwa 10 s nach dem Neustart:

```bash
journalctl -u elder-berry-frame -n 80 -o cat | grep -E "Bildanbieter|Portrait: Anbieter|Konfiguration ungueltig|Kein Rahmen-Schluessel"
```

Erwartete Logzeilen (Wortlaut aus `room_display/frame_portrait.py`):

```text
Bildanbieter: OpenRouter (OpenRouterImageGenerator(model='openai/gpt-image-2.6-flare', quality='low', provider={'data_collection': 'deny'})).
Portrait: Anbieter=openrouter Zeitlimit=90s Obergrenze=40/h Szenen=6 Sensor=ja Kamera=ja
```

Zurück auf den Hauptweg: dieselben zwei Schritte mit `openai`; erwartet dann
`Bildanbieter: OpenAI direkt (OpenAIImageGenerator(model='gpt-image-2.6-flare', quality='low', size='1536x864')).`
und `Portrait: Anbieter=openai ...`.

Wenn stattdessen erscheint:
- `Kein Rahmen-Schluessel fuer Anbieter openrouter`: Schlüssel fehlt, §5.
- `Konfiguration ungueltig: ... portrait.provider muss eins von
  ['openrouter', 'openai', 'demo'] sein`: Tippfehler in der Datei; der Dienst
  startet alle 5 s neu, bis sie stimmt.
- Gar keine `Bildanbieter`-Zeile: Der Dienst läuft im Diagnosemodus
  (`Modus=diagnostic`), also ohne `--frame-mode portrait`; Unit prüfen (§7).

Das `sed` ersetzt jede Zeile, die mit `provider:` beginnt (Blockform). Im
User-Override gibt es diesen Schlüssel nur unter `portrait:`; die
Modell-Einstellungen in `scenes.yaml` sind davon nicht betroffen.

## 6. Netzwerk (#1467 Punkt 3)

WLANs vorab speichern: Heim, Partyort und Handy-Hotspot. Mit `--ask` fragt
nmcli das Passwort ab, es landet also nicht in der History:

```bash
nmcli general status
sudo nmcli --ask dev wifi connect "<SSID-Hotspot>"
sudo nmcli --ask dev wifi connect "<SSID-Partyort>"
nmcli -f NAME,AUTOCONNECT,AUTOCONNECT-PRIORITY connection show
# Hotspot bevorzugen, falls gewuenscht:
sudo nmcli connection modify "<SSID-Hotspot>" connection.autoconnect-priority 10
```

SSH über den Hotspot vorher testen. Die IP findest du in der Geräteliste des
Handys. Im Notfall setzt du neue Netze per `sudo nmtui`. Der Rahmen braucht
weder Tower noch Bot noch Tunnel. Ohne Netz enden Auslösungen im Rückfall
(Schockbild).

## 7. Autostart (systemd)

```bash
cd /home/pi/elder-berry
sed -e 's|__DEPLOY_USER__|pi|g' -e 's|__DEPLOY_GROUP__|pi|g' \
    -e 's|__APP_DIR__|/home/pi/elder-berry|g' \
    server/elder-berry-frame.service | sudo tee /etc/systemd/system/elder-berry-frame.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now elder-berry-frame
systemctl status elder-berry-frame --no-pager
```

Die Unit startet `scripts/start_rpi5.py --profile frame --frame-mode portrait`.
Sie läuft ohne RobotServer (kein Port 8000), ohne `ELDER_BERRY_ROBOT_TOKEN`
und ohne `DISPLAY`, mit `Restart=always`.

| Aktion | Befehl |
|---|---|
| Logs live | `journalctl -u elder-berry-frame -f` |
| Logs seit Start | `journalctl -u elder-berry-frame -b -o cat` |
| Abnahme-Auswertung | `journalctl -u elder-berry-frame -o cat --since "<Zeit>" \| .venv/bin/python scripts/frame_log_summary.py` |
| Stoppen | `sudo systemctl stop elder-berry-frame` |
| Starten | `sudo systemctl start elder-berry-frame` |
| Neustart nach Konfig-Änderung | `sudo systemctl restart elder-berry-frame` |
| Autostart aus | `sudo systemctl disable --now elder-berry-frame` |

Exit-Codes von `run_frame`: 0 normal/SIGTERM, 1 Display-Init fehlgeschlagen,
2 Konfiguration ungültig, 3 Portrait-Watchdog. Bei Exit 3 hing ein Zyklus
länger als Zeitlimit + 30 s, z. B. weil die Kamera blockierte. systemd
startet dann nach 5 s neu.

Für Diagnoseansichten stoppst du zuerst den Dienst, weil Display und Kamera
sonst belegt sind. Danach startest du von Hand, z. B.
`.venv/bin/python scripts/start_rpi5.py --profile frame --frame-view testbild`.

## 8. Rückrollpfad

### 8a. Nur Code zurück (Override, Unit, Schlüssel und Gemälde bleiben)

Für den Partytag: Ein Update hat etwas verschlechtert, Kalibrierung und
Autostart sollen bleiben.

```bash
sudo systemctl stop elder-berry-frame
cd /home/pi/elder-berry
git status --short                                   # leer, sonst klaeren
git checkout --detach "$(cat ~/.elder-berry/rahmen_commit.txt)"           # abgenommener Stand (Schritt 11)
# ohne abgenommenen Stand: zurueck auf den Stand vor dem letzten Update
#   git checkout --detach "$(cat ~/.elder-berry/rahmen_commit_vorher.txt)"
# ohne beides: erster main-Stand mit E5/E6
#   git checkout --detach 30843cc
git diff --stat HEAD@{1} HEAD -- pyproject.toml      # Ausgabe leer: pip-Schritt entfaellt
.venv/bin/pip install -e ".[frame]"                  # nur, wenn pyproject.toml abweicht
sudo systemctl start elder-berry-frame
```

Danach Kaltstart und eine Demo-Auslösung (`docs/rahmen_abnahme.md`, Endaufbau
Schritte 5 und 9). Zurück auf `main` später mit `git checkout main`. Ein
Stand **vor** E5/E6 (z. B. `1c1a29b`, PR #413) hat weder Unit noch
Portrait-Modus, nur die Diagnoseansichten; er ist kein Rückrollziel für die
Party.

### 8b. Rahmen ganz außer Betrieb nehmen

Nicht für den Partytag. Kostet die Kalibrierung, deshalb zuerst sichern.

1. Dienst stoppen und Autostart aus: `sudo systemctl disable --now elder-berry-frame`.
2. Konfiguration sichern und wegnehmen:
   `mv ~/.elder-berry/frame_config.yaml ~/.elder-berry/frame_config.yaml.bak`.
   Der Default-Modus ist `diagnostic`, ein Handstart löst also nichts aus.
   Zurück: `mv` in die andere Richtung.
3. Code wie in §8a oder auf `main` lassen.
4. Unit entfernen: `sudo rm /etc/systemd/system/elder-berry-frame.service && sudo systemctl daemon-reload`.
5. Gemälde bleiben unter `~/.elder-berry/portrait/paintings/`, Schlüssel im
   SecretStore. Beides löschst du nur bewusst (§9).

## 9. Party-Checkliste

Vorher (eine Woche vorher und am Partytag):
- [ ] `portrait.provider: openai` im User-Override (#1983), **beide** Schlüssel gesetzt (`--check` für openai und openrouter), **Ausgabenlimit** bei beiden Anbietern gesetzt.
- [ ] Umschalten auf OpenRouter einmal per SSH über den Hotspot geübt und zurückgestellt (§5.1, Endaufbau Schritt 10).
- [ ] Datenpolitik:
  - OpenAI direkt (Hauptweg): Datenkontrollen und Aufbewahrung des Projekts prüfen. Bei der direkten API gibt es **kein** Request-Feld dafür.
  - OpenRouter (Reserve): Data Policies des Kontos bzw. Workspaces des Rahmenschlüssels prüfen ("Allow paid endpoints that train on request data" AUS, D8). Der Request sendet `data_collection=deny`.
- [ ] Modellverfügbarkeit OpenRouter ohne Schlüssel: `curl -s https://openrouter.ai/api/v1/images/models | grep -c gpt-image-2.6-flare` (> 0).
- [ ] OpenAI direkt: Probelauf mit Testfoto bestanden (`docs/rahmen_abnahme.md`, Endaufbau Schritt 7).
- [ ] Szenen getestet, Rückfallbilder vorhanden (Paket-Assets), Stromversorgung ohne Unterspannung (M9), Netzteil außerhalb des Styropor-Pfostens (#1938).
- [ ] `sudo systemctl is-enabled elder-berry-frame` → `enabled`; Kaltstart im Hotspot bis zum Gemälde (A1).
- [ ] Abnahme bestanden, Commit in `rahmen_commit.txt` festgeschrieben (Endaufbau Schritt 11, §3.1), `git status --short` leer.

Nachher:
- [ ] **Beide** Schlüssel beim Anbieter **widerrufen**, dann lokal löschen: `scripts/set_frame_api_key.py --provider openai --delete` und `--provider openrouter --delete`.
- [ ] Gemälde kopieren: `scp -r pi@<ip>:~/.elder-berry/portrait/paintings ./silvester-gemaelde`.
- [ ] Danach auf dem Pi löschen: `rm -r ~/.elder-berry/portrait/paintings`. Weitergabe per Nextcloud-Link mit 30 Tagen Ablauf (D4).
- [ ] Demo-Gemälde (`*_demo_*`, Dateiname `JJJJMMTT-HHMMSS_demo_<szene>.png`) aus Abnahmeläufen vor dem Kopieren löschen.
