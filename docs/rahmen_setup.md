# Rahmen-Pi: Setup, Autostart und Betrieb (Phase 111, E6)

Gilt für den **eigenen Silvester-Rahmen-Pi** (Raspberry Pi 5, 16 GB, #1484).
Er läuft mit `--profile frame`. Der Stamm-Pi und `docs/rpi5_setup.md`
bleiben davon unberührt.

Grundlagen: Konzept `docs/concepts/phase-111-raumdisplay-grusel-portrait.md`
(§4.1, §4.6–§4.8) und der Auftrag elder-berry#1767. Abnahmebefehle mit
erwarteten Ergebnissen stehen in `docs/rahmen_abnahme.md`.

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

```bash
cd /home/pi
git clone https://github.com/leratos/Elder-Berry.git elder-berry   # falls noch nicht vorhanden
cd /home/pi/elder-berry
git fetch origin
# Bis zum Merge: den Branch des Draft-PR (E5/E6) auschecken
git checkout feature/phase-111-e5-e6-silvester-rahmen
git pull --ff-only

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

## 4. Kalibrierung (User-Override)

Alle gerätespezifischen Werte stehen in `~/.elder-berry/frame_config.yaml`.
Die Datei enthält nur die Schlüssel, die vom Default abweichen. Ein
ungültiger Wert bricht den Start mit Exit 2 und einer klaren Meldung ab. Die
Messwerte stammen aus den Diagnoseansichten (siehe `docs/rahmen_abnahme.md`,
M3–M6):

```yaml
display:
  rotation: 90            # aus M3 (Testbild): 0/90/180/270
proximity:
  thresholds:             # aus M5 (Grundwert und Gesicht bei 40 cm)
    baseline: 128
    focused_on: 30
    focused_off: 15
camera:
  rotation: 0             # aus M6: Person steht aufrecht
  exposure_value: null    # aus M6 bei Partylicht, z.B. 0.5
face:
  detector: haar          # D2: haar, wenn Pruefung < 300 ms, sonst none
portrait:
  provider: openrouter    # Entscheidung Lera nach dem Probelauf: openrouter | openai
```

## 5. Schlüssel (A12)

Pro Rahmen ist genau **ein** Anbieter aktiv (`portrait.provider`), jeweils mit
eigenem Schlüssel und Kreditlimit. Es gibt keine automatische Weiterleitung
an einen zweiten Anbieter. Der Schlüssel landet verschlüsselt im
SecretStore des Rahmens (`~/.elder-berry/secrets.enc` + `secret.key`).
Er steht nie in der Shell-History, in einer Unit-Datei oder im Log.

```bash
cd /home/pi/elder-berry
# als Benutzer pi, NICHT mit sudo (der Dienst laeuft als pi)
.venv/bin/python scripts/set_frame_api_key.py --provider openrouter   # fragt verdeckt, zweimal
.venv/bin/python scripts/set_frame_api_key.py --provider openai       # nur falls OpenAI gewaehlt
.venv/bin/python scripts/set_frame_api_key.py --provider openrouter --check
```

- Schlüsselnamen: `openrouter_frame_api_key` bzw. `openai_frame_api_key`.
  Sie sind getrennt von den Stammschlüsseln.
- Exit 3 heißt: `secrets.enc` existiert ohne `secret.key` (Keyring-Bestand).
  Dann nichts überschreiben, sondern klären (Ae6).
- Löschen: `--delete`. Nach der Party die Schlüssel beim Anbieter
  **widerrufen** (Checkliste §8).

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

1. Dienst stoppen und Autostart aus: `sudo systemctl disable --now elder-berry-frame`.
2. Konfiguration zurück: `mv ~/.elder-berry/frame_config.yaml ~/.elder-berry/frame_config.yaml.bak`.
   Der Default-Modus ist `diagnostic`, ein Handstart löst also nichts aus.
3. Code zurück auf den Stand vor E5/E6:
   `git checkout phase-111-raumdisplay-portrait-tpr2` (PR #413). Danach
   `.venv/bin/pip install -e ".[frame]"`.
4. Unit entfernen: `sudo rm /etc/systemd/system/elder-berry-frame.service && sudo systemctl daemon-reload`.
5. Gemälde bleiben unter `~/.elder-berry/portrait/paintings/`, Schlüssel im
   SecretStore. Beides löschst du nur bewusst (§9).

## 9. Party-Checkliste

Vorher (eine Woche vorher und am Partytag):
- [ ] Anbieter laut Lera-Entscheidung in `portrait.provider`, Schlüssel gesetzt (`--check`), **Kreditlimit** beim Anbieter gesetzt.
- [ ] Datenpolitik:
  - OpenRouter: Data Policies des Kontos bzw. Workspaces des Rahmenschlüssels prüfen ("Allow paid endpoints that train on request data" AUS, D8). Der Request sendet `data_collection=deny`.
  - OpenAI direkt: Datenkontrollen und Aufbewahrung des Projekts prüfen. Bei der direkten API gibt es **kein** Request-Feld dafür.
- [ ] Modellverfügbarkeit OpenRouter ohne Schlüssel: `curl -s https://openrouter.ai/api/v1/images/models | grep -c gpt-image-2.6-flare` (> 0).
- [ ] OpenAI direkt: ein Probelauf mit Testfoto (`docs/rahmen_abnahme.md`, P1).
- [ ] Szenen getestet, Rückfallbilder vorhanden (Paket-Assets), Stromversorgung ohne Unterspannung (M9).
- [ ] `sudo systemctl is-enabled elder-berry-frame` → `enabled`; Kaltstart im Hotspot bis zum Gemälde (A1).

Nachher:
- [ ] Schlüssel beim Anbieter **widerrufen**, dann lokal löschen: `scripts/set_frame_api_key.py --provider <p> --delete`.
- [ ] Gemälde kopieren: `scp -r pi@<ip>:~/.elder-berry/portrait/paintings ./silvester-gemaelde`.
- [ ] Danach auf dem Pi löschen: `rm -r ~/.elder-berry/portrait/paintings`. Weitergabe per Nextcloud-Link mit 30 Tagen Ablauf (D4).
- [ ] Demo-Gemälde (`*_demo_*`) aus Abnahmeläufen vor dem Kopieren löschen.
