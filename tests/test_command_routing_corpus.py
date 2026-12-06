"""Phase 95 E0: Routing-Corpus-Test.

Simuliert das Kandidaten-Routing für eine kuratierte Menge von Eingaben
und prüft, ob der gewählte Command dem Erwarteten entspricht.

Markierungen:
  "smoke"          – sollte immer korrekt routen (Regression-Guard)
  "negative"       – darf NICHT gerouted werden (→ None)
    "known_conflict" – bekannte Mehrdeutigkeit; aktuell durch Priority/Gates gelöst

=== SIMULATION-BEFUNDE (Phase 95) ===

F1  MultiStopRouteCommandHandler: Factory benötigt `multi_stop_route_planner`
    und `route_session_store` im HandlerContext – ohne diese Dienste liefert
    `_factory()` None und der Handler wird nicht geladen. Im Test-Kontext
    müssen diese als MagicMock gesetzt werden; in Produktion werden sie über
    den echten HandlerContext bereitgestellt.
    → Korrektur: `_full_mock_ctx()` um beide Felder ergänzt (Session 50f3b1e3).

F2  HOW_TO_PATTERN (^wie\\s+mache\\s+ich\\s+(.+)$) ist zu breit: auch
    "wie mache ich das" (generisches Nachfragen ohne Rezept-Intent) matcht
    → recipe_lookup.  Konzept §P2 unterschätzt das Ausmaß des False-Positive.
    → Korrektur: Stopp-Wortliste oder Mindest-Substanz-Check ("das", "es"
      als Platzhalter blockieren).

F3  keyword_map ist command-indexiert ({command: [keywords]}), nicht
    keyword-indexiert.  Der ursprüngliche Testausdruck `kw not in km`
    (wo km command-indexed ist) lieferte immer True für Keyword-Strings.
    → Korrektur: Reverse-Lookup aufbauen: {kw for kws in km.values() for kw in kws}.

F4  Keyword-Konflikte zwischen System- und Harmony-Handler für "lauter",
    "leiser", "musik an" sowie zwischen Note- und Contact-Handler für
    "wer ist" existieren, waren aber nicht in EXPECTED_KEYWORD_CONFLICTS
    deklariert.

F5  [behoben] collect_candidates dedupliziert Commands vor der Keyword-Stufe,
    sodass ein bereits per Pattern gefundener Command nicht noch einmal als
    Keyword-Kandidat auftaucht. Das reduziert Rauschen in Logs und Tests.
"""

from __future__ import annotations

import pytest
from pathlib import Path
from unittest.mock import MagicMock

from elder_berry.comms.commands.base import CommandMatchCandidate, HandlerContext
from elder_berry.comms.remote_commands import RemoteCommandHandler


# ---------------------------------------------------------------------------
# Corpus-Definition
# ---------------------------------------------------------------------------
# Format: (text, expected_command_or_None, label, comment)
# label: "smoke" | "negative" | "known_conflict"

CORPUS: list[tuple[str, str | None, str, str]] = [
    # ------------------------------------------------------------------
    # Smoke-Tests: positive Fälle die immer funktionieren sollten
    # ------------------------------------------------------------------
    ("status", "status", "smoke", "Simple-Command"),
    ("wetter morgen", "wetter", "smoke", "Wetter-Pattern"),
    ("lösche erinnerung 3", "reminder_delete", "smoke", "Reminder vor Calendar"),
    ("mails", "mails", "smoke", "Mail Simple-Command"),
    ("git status", "git", "smoke", "GitHandler: alle git-Subcommands als 'git'"),
    ("docker ps", "docker", "smoke", "DockerHandler: alle docker-Subcommands als 'docker'"),
    ("wie mache ich carbonara", "recipe_lookup", "smoke", "Recipe-Intent HOW_TO"),
    ("was ist das wlan passwort", "note_get_fact", "smoke", "Fakt-Abfrage"),
    ("merk dir wlan büro ist xyz123", "note_set_fact", "smoke", "Fakt-Speichern"),
    ("notizen suche kennwort", "note_search", "smoke", "Notiz-Suche"),
    ("termine woche", "termine", "smoke", "CalendarHandler: Termin-Pattern → 'termine'"),
    ("lösche alle termine", "termin_delete", "smoke", "Calendar-Delete mit Marker"),
    ("storniere termin 2", "termin_delete", "smoke", "Calendar-Delete via Storno + Termin-Marker"),
    ("aufgabe löschen 2", "todo_delete", "smoke", "Todo-Delete mit Aufgaben-Marker"),
    ("mail löschen #2", "mail_delete", "smoke", "Mail-Delete mit Domain-Marker + ID"),
    ("lösche die mail", "mail_delete", "smoke", "Mail-Delete ohne ID bleibt domain-markiert"),
    ("mail 2 löschen", "mail_delete", "smoke", "Mail-Delete in ID-Verb-Reihenfolge"),
    ("lösche alle timer", "reminder_delete", "smoke", "Reminder/Timer-Delete mit Domain-Marker"),
    ("entferne timer", "reminder_delete", "smoke", "Timer-Delete ohne ID bleibt domain-markiert"),
    ("suche dachdecker plattenburg", "web_search", "smoke", "Advanced-Websuche fuer externe Themen"),
    ("suche mail client windows", "web_search", "smoke", "Externe Mail-Themen bleiben Websuche"),
    ("google kontakt amazon", "web_search", "smoke", "Explizite Google-Kontakt-Websuche bleibt Websuche"),
    ("google kontakte importieren outlook", "web_search", "smoke", "Externe Kontakt-Themen bleiben Websuche"),
    ("suche kontakt app android", "web_search", "smoke", "Kontakt-App-Websuche darf nicht in contact_search kippen"),
    ("klick auf ok", "computer_use", "smoke", "Computer-Use mit klarem UI-Aktionsverb"),
    ("termin: Zahnarzt morgen 14:00", "termin_create", "smoke", "Termin erstellen"),
    # ------------------------------------------------------------------
    # Negative-Samples: darf NICHT gerouted werden (→ None)
    # ------------------------------------------------------------------
    ("lösch alle", None, "negative", "Zu unspezifisch – kein Domain-Marker"),
    (
        "speichere es bitte als notiz ab",
        None,
        "negative",
        "Kein Pattern/Keyword-Match ohne Doppelpunkt",
    ),
    (
        "entferne 2",
        None,
        "negative",
        "Markerloses Delete darf nicht im Direct-Router landen.",
    ),
    (
        "storniere 2",
        None,
        "negative",
        "Markerloses Storno darf nicht im Direct-Router landen.",
    ),
    (
        "vergiss alles",
        None,
        "negative",
        "Generisches 'vergiss alles' darf nicht als note_delete_fact geroutet werden.",
    ),
    (
        "finde meine mail von max",
        "mail_search",
        "smoke",
        "Plausible Mail-Suche wird als Mail-Command geroutet, nicht als web_search.",
    ),
    (
        "finde mail von max",
        "mail_search",
        "smoke",
        "Mail-von-Form ohne Possessiv bleibt bei mail_search statt web_search.",
    ),
    (
        "suche die mail von max",
        "mail_search",
        "smoke",
        "Mail-von-Form mit Artikel bleibt bei mail_search.",
    ),
    (
        "suche in mails max",
        "mail_search",
        "smoke",
        "Interne Mail-Suche bleibt bei mail_search statt Advanced-Websearch.",
    ),
    (
        "suche in meinen mails max",
        "mail_search",
        "smoke",
        "Interne Mail-Suche (deklinierte Pluralform) bleibt bei mail_search.",
    ),
    (
        "suche meine mails von max",
        "mail_search",
        "smoke",
        "Possessive Mail-Suche bleibt bei mail_search statt web_search.",
    ),
    (
        "suche in meinen emails max",
        "mail_search",
        "smoke",
        "Interne Mail-Suche mit Alias 'emails' bleibt bei mail_search.",
    ),
    (
        "finde in emails nach max",
        "mail_search",
        "smoke",
        "Interne Mail-Suche mit Alias 'emails' und nach-Form bleibt bei mail_search.",
    ),
    (
        "finde kontakt lisa",
        "contact_search",
        "smoke",
        "Kontakt-Suche bleibt im Contact-Handler statt web_search.",
    ),
    (
        "finde kontakt lisa weber",
        "contact_search",
        "smoke",
        "Mehrwort-Kontaktname bleibt bei contact_search statt web_search.",
    ),
    # ------------------------------------------------------------------
    # Known Conflicts: gelöst durch Priority, aber Kollision existiert
    # ------------------------------------------------------------------
    (
        "lauter",
        "harmony_volume_up",
        "known_conflict",
        "System(volume) + Harmony(harmony_volume_up) – Harmony (prio=62) schlägt System (prio=10) via Pattern-Match",
    ),
    (
        "wer ist max mustermann",
        "contact_who",
        "known_conflict",
        "Note(note_get_fact) + Contact(contact_who) – Contact-Pattern gewinnt über Note-Keyword",
    ),
    (
        "wann ist lisa geburtstag",
        "contact_field_query",
        "known_conflict",
        "Contact-Feldabfrage gewinnt über die generische Note-Faktfrage",
    ),
    (
        "was ist die adresse von max mustermann",
        "contact_field_query",
        "known_conflict",
        "Contact-Feldabfrage gewinnt über die generische Note-Faktfrage",
    ),
    (
        "was ist die telefonnummer von max mustermann",
        "contact_field_query",
        "known_conflict",
        "Contact-Telefon-Feldabfrage gewinnt gegen die generische Note-Faktfrage.",
    ),
    (
        "was ist die mailadresse von max mustermann",
        "contact_field_query",
        "known_conflict",
        "Contact-Mail-Feldabfrage gewinnt gegen die generische Note-Faktfrage.",
    ),
    # ------------------------------------------------------------------
    # Negative HOW_TO-Faelle: generische Nachfragen dürfen nicht auf
    # recipe_lookup routen.
    # ------------------------------------------------------------------
    (
        "wie mache ich das",
        None,
        "negative",
        "Generisches HOW_TO ohne Rezept-Substanz soll nicht als Rezept gelten",
    ),
    (
        "wie mache ich das?",
        None,
        "negative",
        "Generisches HOW_TO mit Satzzeichen soll nicht als Rezept gelten",
    ),
    (
        "wie mache ich das, bitte?",
        None,
        "negative",
        "Generisches HOW_TO mit Hoeflichkeitsendung soll nicht als Rezept gelten",
    ),
    (
        "ich muss von zuhause zu nadine und dann zu lisa",
        "multi_stop_route",
        "smoke",
        "MultiStopRouteCommandHandler: Multi-Stop-Absicht wird korrekt erkannt",
    ),
    (
        "ich muss von zuhause zu nadine und dann lisa",
        "route_from_to",
        "smoke",
        "Unvollstaendiges 'und dann' darf nicht auf multi_stop_route gehen.",
    ),
    (
        "plane route nach leipzig",
        "route_plan",
        "smoke",
        "Single-Stop bleibt bei RouteCommandHandler; Multi-Stop-Gate blockt Catch-All.",
    ),
    (
        "notiz route: ich muss nach leipzig, vorher lisa abholen",
        "note_add",
        "known_conflict",
        "Explizite Notiz darf nicht vom breiten multi_stop_route-Search uebersteuert werden.",
    ),
    (
        "mail suche route nach leipzig, vorher lisa",
        "mail_search",
        "known_conflict",
        "Explizite Mail-Suche (pattern_search) darf nicht vom multi_stop-Boost uebersteuert werden.",
    ),
    (
        "fasse zusammen /tmp/route-nach-leipzig-vorher-lisa.txt",
        "document_summary",
        "known_conflict",
        "Explizite Dokument-Zusammenfassung (pattern_search) darf nicht vom multi_stop-Boost uebersteuert werden.",
    ),
    (
        "wie mache ich ein backup",
        None,
        "negative",
        "System-Task darf nicht als Rezept-Intent erkannt werden",
    ),
    (
        "wie mache ich ein backup?",
        None,
        "negative",
        "Backup-HOW_TO mit Satzzeichen darf nicht als Rezept-Intent erkannt werden",
    ),
    (
        "wie mache ich ein backup, bitte?",
        None,
        "negative",
        "Backup-HOW_TO mit Hoeflichkeitsendung darf nicht als Rezept-Intent erkannt werden",
    ),
    (
        "wie mache ich das perfekte risotto",
        "recipe_lookup",
        "smoke",
        "Substanz nach 'das' darf nicht pauschal geblockt werden",
    ),
    (
        "wie mache ich einen screenshot",
        "screenshot",
        "smoke",
        "Screenshot-Frage darf nicht als Rezept-Intent erkannt werden; System-Command ist erlaubt",
    ),
    (
        "wie mache ich einen screenshot?",
        "screenshot",
        "smoke",
        "Screenshot-HOW_TO mit Satzzeichen darf nicht als Rezept-Intent erkannt werden",
    ),
    (
        "wie mache ich einen screenshot, bitte?",
        "screenshot",
        "smoke",
        "Screenshot-HOW_TO mit Hoeflichkeitsendung darf nicht als Rezept-Intent erkannt werden",
    ),
    # ------------------------------------------------------------------
    # #1589 E7: Korpus aus #1577 plus Zusatzvarianten aus #1583.
    # Vorher 16/46 korrekt (#1583); Soll nach R1-R3 (Lera 2026-12-03).
    # ------------------------------------------------------------------
    ('suche mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('such mal die Mail von Amazon', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche die mail mit Rechnung', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('finde mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche in meinen mails nach Rechnung', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche mails von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche die mails von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche eine mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche nach mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche mir die mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche bitte die mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche mal mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche emails von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche mail mit Rechnung', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('such mail von Lisa', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche mail von Lisa Müller', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('suche mail von Lisa zum Geburtstag', 'mail_search', 'smoke', '#1589 E1: Mail-Fachobjekt, Websuche tritt zurueck'),
    ('ich suche ein rezept zu Lasagne', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('suche ein Rezept fuer Kuerbissuppe', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('suche ein Rezept für Kürbissuppe', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('such mir ein rezept mit hähnchen', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('rezept für pfannkuchen', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('suche ein rezept zu lasagne', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('suche mir ein rezept für lasagne', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('suche nach einem rezept für lasagne', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('ich suche ein rezept zu Kürbissuppe mit Ingwer und Kokosmilch und Chili', 'recipe_lookup', 'smoke', '#1589 E1/E2: Rezeptsuche ins Kochbuch'),
    ('suche rezept lasagne', 'recipe_lookup', 'smoke', '#1589 R1: Rezept ohne explizite Websuche -> Kochbuch'),
    ('such mal Rezept', 'recipe_lookup', 'smoke', '#1589 R1: Rezept ohne explizite Websuche -> Kochbuch'),
    ('such mir bitte ein gutes Rezept', 'recipe_lookup', 'smoke', '#1589 R1: Rezept ohne explizite Websuche -> Kochbuch'),
    ('suche notiz zu Heizung', 'note_search', 'smoke', '#1589 R2/E3: Notizsuche'),
    ('suche kontakt Lisa', 'contact_search', 'smoke', '#1577 Kollisionspruefung'),
    ('suche termin am Freitag', 'termin_search', 'smoke', '#1589 E1: Termin-Fachobjekt'),
    ('Route zum Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('Route zur Karl-Tauchnitz-Straße 26', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('Route nach Berlin', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('navigiere zum Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('wie komme ich zur Arbeit', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('plane fahrt zu Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('Route zu Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('zeig mir die Route zum Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('wie komme ich nach Hamburg', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('wie komme ich zum Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('navigiere nach Berlin', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('fahrt zum Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('wie fahre ich zum Bahnhof', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('plane route zum Glashaus', 'route_plan', 'smoke', '#1589 E4: Route mit zu/zum/zur/nach bzw. verblos'),
    ('fahr mich zum Bahnhof', 'route_plan', 'smoke', '#1589 R3: fahr (mich) zum X -> Route'),
    ('fahr zum Bahnhof', 'route_plan', 'smoke', '#1589 R3: fahr (mich) zum X -> Route'),
    ('Route von Lisa zum Glashaus', 'route_from_to', 'smoke', '#1589 E4: zum mit Pflicht-Routenwort'),
    ('Route zum Glashaus, unterwegs Blumen', 'multi_stop_route', 'known_conflict', '#1589 E4: Multi-Stop-Hint gewinnt gegen route_plan'),
    ('suche nach Öffnungszeiten Baumarkt Leipzig', 'web_search', 'smoke', '#1589: Kontrollgruppe #1577'),
    ('suche im internet nach Glashaus Leipzig', 'web_search', 'smoke', '#1589: Kontrollgruppe #1577'),
    ('google Lasagne Rezept', 'web_search', 'smoke', '#1589: explizite Websuche (Verb google)'),
    ('suche im internet nach Lasagne Rezept', 'web_search', 'smoke', '#1589: explizite Websuche (Marker im internet)'),
    ('suche mail Rechnung', 'web_search', 'smoke', '#1589: Mail ohne Praeposition/Satzende bleibt Websuche (E1-Regel)'),
    ('verschiebe termin von 10 zur besprechung', None, 'negative', '#1589 E4: zur ohne Routenwort ist keine Route'),
    ('was ist der weg zum erfolg', 'note_get_fact', 'smoke', "#1589 E4: 'weg' bewusst nicht im verblosen Route-Zweig (unveraendert)"),
    ('suche termine mit mutter', 'termin_search', 'smoke', '#1644 T-E1: Plural termine'),
    ('suche termin mit mutter', 'termin_search', 'smoke', '#1644 T: Termin mit Praeposition'),
    ('suche termin mutter', 'termin_search', 'smoke', '#1644 T-E4: Objekt ohne Praeposition'),
    ('suche termine mutter', 'termin_search', 'smoke', '#1644 T-E1/E4'),
    ('finde termin mit Lisa', 'termin_search', 'smoke', '#1644 T'),
    ('such mal den termin mit mutter', 'termin_search', 'smoke', '#1644 T-E1: Fuellwoerter'),
    ('suche meine termine mit mutter', 'termin_search', 'smoke', '#1644 T-E1: meine termine'),
    ('termine suche mutter', 'termin_search', 'smoke', '#1644 T: Bestandsform'),
    ('suche termin zahnarzt', 'termin_search', 'smoke', '#1644 T-E4'),
    ('suche den termin zahnarzt', 'termin_search', 'smoke', '#1644 T-E4'),
    ('suche termin buergeramt', 'termin_search', 'smoke', '#1644 T-E4: Preis der Entscheidung #1636 (google hilft)'),
    ('suche terminplaner app', 'web_search', 'smoke', '#1644 T: Gegenprobe Wortgrenze'),
    ('suche terminvereinbarung zahnarzt', 'web_search', 'smoke', '#1644 T: Gegenprobe Wortgrenze'),
    ('suche termin beim arzt online', 'web_search', 'smoke', '#1644 T: Gegenprobe Marker online'),
    # #1676 F3 E4: Datumsangaben routen unveraendert auf termin_search (P4 #1678)
    ('suche termine morgen', 'termin_search', 'smoke', '#1676 F3: Datum als Zeitraum'),
    ('suche termine für morgen', 'termin_search', 'smoke', '#1676 F3'),
    ('suche termin übermorgen', 'termin_search', 'smoke', '#1676 F3'),
    ('suche termin am 24.12.', 'termin_search', 'smoke', '#1676 F3'),
    ('suche termine nächste woche', 'termin_search', 'smoke', '#1676 F3: vor Keyword termine_woche'),
    ('suche termine diese woche', 'termin_search', 'smoke', '#1676 F3: vor Keyword termine_woche'),
    ('suche termine am wochenende', 'termin_search', 'smoke', '#1676 F3'),
    ('suche termin mit Lisa am Freitag', 'termin_search', 'smoke', '#1676 F3: Text plus Zeitraum'),
    # #1684 E5: Terminliste fuer Kalendertage wie die Suche
    ('termine übermorgen', 'termine', 'smoke', '#1684 E5'),
    ('termine freitag', 'termine', 'smoke', '#1684 E5: Wochentag'),
    ('termine am freitag', 'termine', 'smoke', '#1684 E5: Wochentag'),
    ('termine nächsten freitag', 'termine', 'smoke', '#1684 E5'),
    ('termine heute', 'termine', 'smoke', '#1684 E5: jetzt Pattern statt Keyword'),
    ('termine naechste woche', 'termine', 'smoke', '#1684 E5'),
    # #1689 E7: "in der nächsten woche" (Kalenderwoche)
    ('termine in der nächsten woche', 'termine', 'smoke', '#1689 E7'),
    ('zeig mir termine in der nächsten woche', 'termine', 'smoke', '#1689 E7'),
    # #1684 E6: "termine mit X [Datum]" ohne Suchverb -> Terminsuche
    ('termine mit Lisa morgen', 'termin_search', 'smoke', '#1684 E6'),
    ('termine mit Lisa', 'termin_search', 'smoke', '#1684 E6'),
    ('termin mit Lisa', 'termin_search', 'smoke', '#1684 E6: Singular ohne Datum'),
    ('termine von Mutter am Freitag', 'termin_search', 'smoke', '#1684 E6'),
    ('termine beim Zahnarzt', 'termin_search', 'smoke', '#1684 E6'),
    ('termine zum Zahnarzt', 'termin_search', 'smoke', '#1684 E6'),
    ('termine über Steuer', 'termin_search', 'smoke', '#1684 E6'),
    ('termin mit Lisa morgen', 'termin_create', 'smoke', '#1684 E6: Singular+Datum bleibt Erstellen'),
    # #1689 E8: eindeutige Anlege-Form des bestaetigten Vorschlags
    ('termin eintragen: mit Lisa 2026-12-05', 'termin_create', 'smoke', '#1689 E8'),
    ('termin eintragen: Zahnarzt 2026-12-05 14:00', 'termin_create', 'smoke', '#1689 E8'),
    # #1735 F9/F10: termin_create mit natuerlichen Uhrzeiten und Tageslogik
    ('termin Zahnarzt morgen 14 uhr', 'termin_create', 'smoke', '#1735 D2/F9: vorher keine Route'),
    ('termin Zahnarzt morgen um 14', 'termin_create', 'smoke', '#1735 D2'),
    ('termin Zahnarzt morgen um 9:30', 'termin_create', 'smoke', '#1735 D2'),
    ('termin Zahnarzt morgen 14.30 uhr', 'termin_create', 'smoke', '#1735 D2'),
    ('termin Zahnarzt am Freitag 10:00', 'termin_create', 'smoke', '#1735 D1: Wochentag'),
    ('termin Zahnarzt nächsten Freitag 10:00', 'termin_create', 'smoke', '#1735 D1'),
    ('termin Zahnarzt heute 18:00', 'termin_create', 'smoke', '#1735 D1: heute'),
    ('termin Urlaub 24.12.', 'termin_create', 'smoke', '#1735 D1: Schlusspunkt'),
    ('termin Zahnarzt am 24.12 10:00', 'termin_create', 'smoke', '#1735 D1: am nicht im Titel'),
    ('termin Zahnarzt morgen 25 uhr', 'termin_create', 'smoke', '#1735 D3: Rueckfrage im Handler'),
    ('termin Zahnarzt 31.02. 10:00', 'termin_create', 'smoke', '#1735 D3: Rueckfrage im Handler'),
    # #1735 D5: Such-/Loeschverb am Titelanfang ist kein Anlegen (vorher create)
    ('termin suche zahnarzt morgen', 'termin_search', 'smoke', '#1735 D5: vorher create 90 vs search 70'),
    ('termin löschen zahnarzt morgen', 'termin_delete', 'smoke', '#1735 D5: vorher create vs delete 90/90'),
    ('termin löschen zahnarzt morgen 14:00', 'termin_delete', 'smoke', '#1735 D5: legte vorher sofort an'),
    # #1684 E6 Gegenproben: bleiben Terminliste
    ('termine morgen', 'termine', 'smoke', '#1684 E6 Gegenprobe'),
    ('termine der nächsten tage', 'termine', 'smoke', '#1684 E6 Gegenprobe'),
    ('termine nächste woche', 'termine', 'smoke', '#1684 E6 Gegenprobe'),
    ('zeig meine termine', 'termine', 'smoke', '#1684 E6 Gegenprobe'),
    ('lösche termin mit Lisa', 'termin_delete', 'smoke', '#1684 E6 Gegenprobe Delete'),
    # #1756 F11: Loeschen per Event-ID (LLM-Multi-Line-Pfad)
    ('lösche termin 5ab846d8-dc2d-4336-8ba3-ea5ac848f111', 'termin_delete', 'smoke', '#1756 F11: UUID'),
    ('termin löschen 05326c66-2297-4397-ae7b-5f36cbc3713e', 'termin_delete', 'smoke', '#1756 F11: UUID Alt A'),
    ('lösche termin #5ab846d8-dc2d-4336-8ba3-ea5ac848f111', 'termin_delete', 'smoke', '#1756 F11: ID aus Anzeige [#...]'),
    ('google termin buergeramt', 'web_search', 'smoke', '#1644 T: Gegenprobe Verb google'),
    ('suche nach termin buergeramt im internet', 'web_search', 'smoke', '#1644 T: Gegenprobe Marker im internet'),
    ('zeig meine termine', 'termine', 'smoke', '#1644 T-E6: Terminliste statt contact_lookup'),
    ('zeig mir termine der nächsten tage', 'termine', 'smoke', '#1644 T-E6'),
    ('zeig mir termine in den nächsten tage', 'termine', 'smoke', '#1644 T-E6: Live-Wortlaut #1636'),
    ('termine der nächsten woche', 'termine', 'smoke', '#1644 T-E6'),
    ('zeig Lisa', 'contact_lookup', 'smoke', '#1644 T-E6: Gegenprobe Kontakt'),
    ('zeig mir kontakt Lisa', 'contact_lookup', 'smoke', '#1644 T-E6: Gegenprobe Kontakt'),
]


EXPECTED_CANDIDATE_CONFLICTS: dict[str, dict[str, object]] = {
    "fasse zusammen /tmp/route-nach-leipzig-vorher-lisa.txt": {
        "winner": "document_summary",
        "losers": {"multi_stop_route"},
        "sources": {"pattern_search"},
        "reason": "Document-Summary bleibt vor broad multi_stop pattern_search.",
    },
    "mail suche route nach leipzig, vorher lisa": {
        "winner": "mail_search",
        "losers": {"multi_stop_route"},
        "sources": {"pattern_search"},
        "reason": "Mail-Suche bleibt vor broad multi_stop/route pattern_search.",
    },
    "wer ist max mustermann": {
        "winner": "contact_who",
        "losers": {"note_get_fact"},
        "sources": {"pattern_match", "keyword"},
        "reason": "Contact-Pattern gewinnt gegen Note-Keyword.",
    },
    "wann ist lisa geburtstag": {
        "winner": "contact_field_query",
        "losers": {"note_get_fact"},
        "sources": {"pattern_match", "keyword"},
        "reason": "Kontakt-Feldabfrage gewinnt gegen Note-Keyword.",
    },
    "was ist die adresse von max mustermann": {
        "winner": "contact_field_query",
        "losers": {"note_get_fact"},
        "sources": {"pattern_match"},
        "reason": "Kontakt-Feldabfrage gewinnt gegen Note-Keyword.",
    },
    "was ist die telefonnummer von max mustermann": {
        "winner": "contact_field_query",
        "losers": {"note_get_fact"},
        "sources": {"pattern_match"},
        "reason": "Kontakt-Telefon-Feldabfrage gewinnt gegen generische Note-Faktfrage.",
    },
    "was ist die mailadresse von max mustermann": {
        "winner": "contact_field_query",
        "losers": {"note_get_fact"},
        "sources": {"pattern_match"},
        "reason": "Kontakt-Mail-Feldabfrage gewinnt gegen generische Note-Faktfrage.",
    },
    # #1589 E7: Mehrkandidaten-Faelle aus dem Korpus #1577/#1583
    "suche nach Öffnungszeiten Baumarkt Leipzig": {
        "winner": "web_search",
        "losers": {"nearby_place"},
        "sources": {"pattern_match", "pattern_search"},
        "reason": "Kein Fachobjekt: Websuche (90) vor Nearby-pattern_search (70).",
    },
    "google Lasagne Rezept": {
        "winner": "web_search",
        "losers": {"recipe_lookup"},
        "sources": {"pattern_match", "keyword"},
        "reason": "Verb google ist explizite Websuche; Rezept-Keyword verliert.",
    },
    "suche im internet nach Lasagne Rezept": {
        "winner": "web_search",
        "losers": {"recipe_lookup"},
        "sources": {"pattern_match", "keyword"},
        "reason": "Marker 'im internet' setzt die Fachobjekt-Regel aus.",
    },
    "suche mail client windows": {
        "winner": "web_search",
        "losers": {"mail_search"},
        "sources": {"pattern_match", "pattern_search"},
        "reason": "Mail ohne Praeposition danach ist externes Thema (E1-Regel).",
    },
    "suche mail Rechnung": {
        "winner": "web_search",
        "losers": {"mail_search"},
        "sources": {"pattern_match", "pattern_search"},
        "reason": "Mail ohne Praeposition danach bleibt Websuche (E1-Regel).",
    },
    "suche kontakt app android": {
        "winner": "web_search",
        "losers": {"contact_search"},
        "sources": {"pattern_match", "keyword"},
        "reason": "Kontakt-App-Websuche; Kontakt-Keyword verliert.",
    },
    "suche emails von Lisa": {
        "winner": "mail_search",
        "losers": {"mails"},
        "sources": {"pattern_search", "keyword"},
        "reason": "Mail-Suche (Pattern) vor Posteingang-Keyword 'emails'.",
    },
    "Route zum Glashaus, unterwegs Blumen": {
        "winner": "multi_stop_route",
        "losers": {"route_plan"},
        "sources": {"pattern_search"},
        "reason": "Multi-Stop-Hint: Multi-Stop (95) vor Single-Route (70).",
    },
    # #1684 E6: "termin mit X <Datum>" (Singular) bleibt Termin-Erstellen
    "termin mit Lisa morgen": {
        "winner": "termin_create",
        "losers": {"termin_search"},
        "sources": {"pattern_match", "pattern_search"},
        "reason": "Create (90) vor E6-Suche (70); Verhalten wie vor E6.",
    },
    "termin zum Zahnarzt morgen 14:00": {
        "winner": "termin_create",
        "losers": {"termin_search"},
        "sources": {"pattern_match", "pattern_search"},
        "reason": "Mit Uhrzeit eindeutig Erstellen; E6-Suche verliert.",
    },
}


_SOURCE_ORDER: dict[str, int] = {
    "simple": 0,
    "pattern_match": 1,
    "pattern_search": 2,
    "keyword": 3,
}


def _candidate_sort_key(candidate: CommandMatchCandidate) -> tuple[int, int, int]:
    c = candidate
    return (-c.confidence, _SOURCE_ORDER[c.source], c.priority)


def _best_candidate_per_command(
    candidates: list[CommandMatchCandidate],
) -> dict[str, CommandMatchCandidate]:
    best: dict[str, CommandMatchCandidate] = {}
    for cand in candidates:
        current = best.get(cand.command)
        if current is None or _candidate_sort_key(cand) < _candidate_sort_key(current):
            best[cand.command] = cand
    return best


def _corpus_params() -> list[pytest.param]:
    """Wandelt CORPUS-Einträge in pytest.param um."""
    params = []
    for text, expected, label, comment in CORPUS:
        p_id = f"{label}:{text[:50]}"
        params.append(pytest.param(text, expected, label, comment, id=p_id))
    return params


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------


def _full_mock_ctx() -> HandlerContext:
    return HandlerContext(
        project_root=Path("."),
        secret_store=MagicMock(),
        default_user_id="@test:matrix",
        system_monitor=MagicMock(),
        controller=MagicMock(),
        download_dir=Path("."),
        avatar_renderer=MagicMock(),
        send_file_allowed_roots=(Path("."),),
        audio_router=MagicMock(),
        computer_use=MagicMock(),
        robot_client=MagicMock(),
        tower_agent=MagicMock(),
        anthropic_client=MagicMock(),
        weather=MagicMock(),
        reminder_store=MagicMock(),
        briefing_scheduler=MagicMock(),
        email_client=MagicMock(),
        calendar=MagicMock(),
        fact_store=MagicMock(),
        contact_store=MagicMock(),
        task_client=MagicMock(),
        pending_store=MagicMock(),
        nextcloud_files=MagicMock(),
        document_classifier=MagicMock(),
        stirling_pdf=MagicMock(),
        route_planner=MagicMock(),
        multi_stop_route_planner=MagicMock(),
        route_session_store=MagicMock(),
        # #1589 E7 / #1583 F5: wie in Produktion (start_saleria) auch
        # Nearby-Suche und Ortsaufloesung, sonst fehlt nearby_place
        # als Kandidat in den Konflikttests.
        route_place_resolver=MagicMock(),
        nearby_place_search=MagicMock(),
        nearby_draft_store=MagicMock(),
        web_fetcher=MagicMock(),
        search_client=MagicMock(),
        document_reader=MagicMock(),
        gym_client=MagicMock(),
        carddav_sync=MagicMock(),
    )


@pytest.fixture(scope="module")
def handler() -> RemoteCommandHandler:
    return RemoteCommandHandler(ctx=_full_mock_ctx())


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text,expected,label,comment", _corpus_params())
def test_routing_corpus(
    handler: RemoteCommandHandler,
    text: str,
    expected: str | None,
    label: str,
    comment: str,
) -> None:
    """Corpus-Test: parse_command soll für jeden Eintrag das Erwartete liefern."""
    result = handler.parse_command(text)
    assert result == expected, (
        f"[{label}] '{text}' → '{result}', erwartet '{expected}' ({comment})"
    )


def test_collect_candidates_multi_candidate_log(
    handler: RemoteCommandHandler,
) -> None:
    """Bekannte Konflikte muessen winner/losers/source-Mix stabil zeigen."""
    for text, expected in EXPECTED_CANDIDATE_CONFLICTS.items():
        candidates = handler.collect_candidates(text)
        best_by_command = _best_candidate_per_command(candidates)
        assert len(best_by_command) > 1, (
            f"Erwartet Mehrdeutigkeit fuer '{text}', "
            f"aber nur {len(best_by_command)} Command-Kandidat(en): "
            f"{[(c.command, c.source) for c in candidates]}"
        )

        chosen = handler.choose_candidate(candidates)
        assert chosen is not None
        assert chosen.command == expected["winner"], (
            f"'{text}': winner='{chosen.command}', erwartet "
            f"'{expected['winner']}' ({expected['reason']})"
        )

        losers = {cmd for cmd in best_by_command if cmd != chosen.command}
        assert losers == expected["losers"], (
            f"'{text}': losers={losers}, erwartet {expected['losers']} "
            f"({expected['reason']})"
        )

        actual_sources = {c.source for c in candidates}
        assert expected["sources"] <= actual_sources, (
            f"'{text}': sources={actual_sources}, erwartet mindestens "
            f"{expected['sources']} ({expected['reason']})"
        )


def test_route_command_returns_routed_command(
    handler: RemoteCommandHandler,
) -> None:
    """route_command soll für einen erkannten Command ein RoutedCommand liefern."""
    routed = handler.route_command("status")
    assert routed is not None
    assert routed.command == "status"
    assert routed.candidate.source == "simple"
    assert routed.candidate.confidence == 100


def test_route_command_returns_none_for_unknown(
    handler: RemoteCommandHandler,
) -> None:
    """route_command soll None für nicht erkannten Text liefern."""
    routed = handler.route_command("blablabla xyz komplett unbekannt")
    assert routed is None


def test_candidates_confidence_hierarchy(
    handler: RemoteCommandHandler,
) -> None:
    """Simple-Commands haben höhere Konfidenz als Pattern-Matches."""
    simple_candidates = handler.collect_candidates("status")
    pattern_candidates = handler.collect_candidates("wetter morgen")

    simple = [c for c in simple_candidates if c.source == "simple"]
    assert simple, "Keine Simple-Kandidaten für 'status'"
    assert simple[0].confidence == 100

    pattern = [c for c in pattern_candidates if c.source == "pattern_match"]
    assert pattern, "Keine Pattern-Kandidaten für 'wetter morgen'"
    assert pattern[0].confidence == 90
    assert all(c.confidence < 100 for c in pattern)


def test_note_get_fact_pattern_uses_medium_confidence(
    handler: RemoteCommandHandler,
) -> None:
    """E5: Generische Note-Faktfragen bleiben anchored, aber mit 75er Confidence."""
    candidates = handler.collect_candidates("was ist das wlan passwort")
    note_candidates = [
        c
        for c in candidates
        if c.command == "note_get_fact" and c.source == "pattern_match"
    ]
    assert note_candidates, "Erwartet note_get_fact als Pattern-Match-Kandidat"
    assert max(c.confidence for c in note_candidates) == 75


def test_multi_stop_pattern_search_is_downgraded_with_explicit_non_route_pattern(
    handler: RemoteCommandHandler,
) -> None:
    """E5: Broad multi_stop pattern_search darf explizite Pattern-Kandidaten nicht übersteuern."""
    candidates = handler.collect_candidates("mail suche route nach leipzig, vorher lisa")
    multi_stop = [
        c
        for c in candidates
        if c.command == "multi_stop_route" and c.source == "pattern_search"
    ]
    assert multi_stop, "Erwartet multi_stop_route als Pattern-Search-Kandidat"
    assert max(c.confidence for c in multi_stop) == 40


def test_multi_stop_keyword_candidate_rejected_without_route_intro(
    handler: RemoteCommandHandler,
) -> None:
    """Deckt den Keyword-Gate-False-Pfad in collect_candidates ab."""
    candidates = handler.collect_candidates("unterwegs tanken")
    assert all(c.command != "multi_stop_route" for c in candidates)


def test_multi_stop_keyword_candidate_boosted_when_gate_true(
    handler: RemoteCommandHandler,
) -> None:
    """Deckt den Keyword-Gate-True-Pfad inkl. Confidence-Boost ab."""
    text = "nach leipzig unterwegs tanken"
    candidates = handler.collect_candidates(text)
    multi_stop = [
        c for c in candidates if c.command == "multi_stop_route" and c.source == "keyword"
    ]
    assert multi_stop, "Erwartet multi_stop_route als Keyword-Kandidat"
    assert max(c.confidence for c in multi_stop) == 95
