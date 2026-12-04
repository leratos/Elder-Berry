"""IMAPEmailClient – E-Mails lesen via IMAP (Strato, GMX, Gmail, etc.).

Liest ungelesene E-Mails und bietet Zusammenfassungen.
Keine extra Dependencies – nutzt Python-Standardbibliothek (imaplib, email).

Verwendung:
    client = IMAPEmailClient(
        host="imap.strato.de",
        user="saleria@example.com",
        password="...",
    )
    mails = client.get_unread(max_results=10)
    mails = client.get_recent(days=3, max_results=20)
    summary = client.format_mails(mails)
"""

from __future__ import annotations

import email
import email.header
import email.utils
import imaplib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from elder_berry.tools.html_email_sanitizer import HtmlEmailSanitizer

if TYPE_CHECKING:
    from elder_berry.core.secret_store import SecretStore

logger = logging.getLogger(__name__)


def _uid(
    conn: imaplib.IMAP4,
    command: str,
    *args: object,
) -> tuple[str, list[Any]]:
    """imaplib.IMAP4.uid()-Wrapper (Pattern §10.8 aus Phase-76c-Konzept).

    stdlib-Stub deklariert *args: AnyStr (TypeVar-Constraint, alle Args
    muessen einheitlich str ODER einheitlich bytes sein). CPythons
    echte Implementation in Lib/imaplib.py akzeptiert mixed
    str/bytes/None und encoded selbst (RFC 3501 §6.4.4 erlaubt
    SEARCH None criteria fuer "kein CHARSET"). Kein Bug-Fix noetig --
    runtime-Semantik ist seit Python 2 stabil.
    """
    return conn.uid(command, *args)  # type: ignore[arg-type]


#: #1644 M-E2: Fuellwoerter, die in der Mailsuche keine UND-Pflichtwoerter
#: sind ("Lisa mit dem Foto" sucht Lisa + Foto, nicht "mit"/"dem").
SEARCH_STOPWORDS = frozenset(
    {
        "von", "vom", "mit", "zu", "zum", "zur", "ueber", "über", "nach",
        "der", "die", "das", "dem", "den", "des",
        "ein", "eine", "einer", "einem", "einen",
    }
)  # fmt: skip

#: Fuehrende Artikel vor einem Absendernamen ("von der Sparkasse").
_SENDER_LEADING_WORDS = frozenset({"der", "die", "das", "dem", "den"})


def search_words(text: str) -> list[str]:
    """Zerlegt einen Suchtext in Pflichtwoerter ohne Fuellwoerter."""
    return [w for w in text.split() if w.lower() not in SEARCH_STOPWORDS]


def strip_sender(text: str) -> str:
    """Absender-Phrase ohne fuehrende Artikel ("der Sparkasse" -> "Sparkasse")."""
    words = text.split()
    while words and words[0].lower() in _SENDER_LEADING_WORDS:
        words.pop(0)
    return " ".join(words)


# Maximale Textlaenge pro Mail fuer Zusammenfassung.
#
# Phase 85.3 (2026-05-12): Hochgezogen von 2000 auf 8020.
# Source of Truth fuer HTML-Bodies ist der Sanitizer-Cap
# (HtmlEmailSanitizer.max_chars=8000 + 20-Zeichen Cap-Marker
# "\n[...gekuerzt...]"). MAX_BODY_CHARS ist universelles
# Sicherheitsnetz fuer beide Pfade -- text/plain hat keinen
# vorgelagerten Cap, text/html schon. 8020 = sanitizer.max_chars
# + len(_CAP_MARKER), damit Marker erhalten bleibt und kein
# zweiter Cap-Pfad im _parse_email noetig ist.
MAX_BODY_CHARS = 8020

# Phase 100-A (D2): Socket-Timeout fuer IMAP-Verbindungen (Sekunden).
# Spiegelt das bereits vorhandene SMTP-Timeout (email_sender.py) -- ohne
# Timeout kann ein haengender IMAP-Server einen Aufruf unbegrenzt blockieren.
_IMAP_TIMEOUT = 30


@dataclass(frozen=True)
class EmailMessage:
    """Eine E-Mail-Nachricht (Zusammenfassung)."""

    subject: str
    """Betreff."""

    sender: str
    """Absender (Name <email> oder nur email)."""

    date: datetime | None
    """Datum der Mail."""

    body_preview: str
    """Textvorschau (gekürzt)."""

    is_unread: bool = True
    """True wenn ungelesen."""

    msg_id: str = ""
    """IMAP UID für späteren Zugriff (Anhänge, Details)."""

    message_id: str = ""
    """RFC Message-ID Header (für In-Reply-To bei Replies)."""

    references: str = ""
    """References Header (Message-ID-Kette für Threading)."""

    def format_short(self) -> str:
        """Einzeilige Darstellung."""
        date_str = self.date.strftime("%d.%m. %H:%M") if self.date else "?"
        sender_short = self.sender.split("<")[0].strip().strip('"') or self.sender
        if len(sender_short) > 25:
            sender_short = sender_short[:22] + "..."
        unread = "●" if self.is_unread else "○"
        id_suffix = f" [#{self.msg_id}]" if self.msg_id else ""
        return f"{unread} {date_str} | {sender_short} | {self.subject}{id_suffix}"


class IMAPEmailClient:
    """IMAP E-Mail Client – liest Mails von beliebigem Provider.

    Verbindung wird pro Aufruf aufgebaut und geschlossen (kein Langzeit-Socket).
    """

    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        port: int = 993,
        use_ssl: bool = True,
        mailbox: str = "INBOX",
        sanitizer: HtmlEmailSanitizer | None = None,
    ) -> None:
        self._host = host
        self._user = user
        self._password = password
        self._port = port
        self._use_ssl = use_ssl
        self._mailbox = mailbox
        # Phase 85 V1: immer eine Sanitizer-Instanz halten, damit kein
        # zweiter Code-Pfad ohne Filter ueberlebt. Tests koennen einen
        # frischen Sanitizer (oder Stub) injecten.
        self._sanitizer = sanitizer or HtmlEmailSanitizer()

    @classmethod
    def from_secret_store(cls, store: SecretStore) -> IMAPEmailClient:
        """Erstellt Client aus SecretStore-Einträgen.

        Erwartet: email_imap_host, email_user, email_password
        Optional: email_imap_port (default 993)
        """
        return cls(
            host=store.get("email_imap_host"),
            user=store.get("email_user"),
            password=store.get("email_password"),
            port=int(store.get_or_none("email_imap_port") or "993"),
        )

    def is_available(self) -> bool:
        """Prüft ob IMAP-Verbindung möglich ist."""
        try:
            conn = self._connect()
            conn.logout()
            return True
        except Exception as e:
            logger.debug("IMAP nicht verfügbar: %s", e)
            return False

    def get_unread(self, max_results: int = 10) -> list[EmailMessage]:
        """Holt ungelesene E-Mails.

        Args:
            max_results: Maximale Anzahl Mails.

        Returns:
            Liste von EmailMessage, neueste zuerst.
        """
        return self._fetch_mails("UNSEEN", max_results=max_results, is_unread=True)

    def get_recent(
        self,
        days: int = 3,
        max_results: int = 20,
    ) -> list[EmailMessage]:
        """Holt E-Mails der letzten N Tage.

        Args:
            days: Anzahl Tage zurück.
            max_results: Maximale Anzahl Mails.

        Returns:
            Liste von EmailMessage, neueste zuerst.
        """
        since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
        return self._fetch_mails(
            f"SINCE {since}",
            max_results=max_results,
            is_unread=False,
        )

    def search(
        self,
        query: str = "",
        max_results: int = 10,
        days: int = 90,
        *,
        sender: str | None = None,
        content: str | None = None,
    ) -> list[EmailMessage]:
        """Sucht E-Mails serverseitig per IMAP SEARCH.

        Drei Teilkriterien, UND-verknuepft (#1644 M-E1):

        - ``query``: jedes Wort in SUBJECT, FROM oder BODY (wie bisher).
        - ``sender``: Absender (FROM, als zusammenhaengender Teilstring;
          laut RFC 3501 Name + Adresse des From-Feldes).
        - ``content``: jedes Wort in SUBJECT oder BODY. Bewusst NICHT
          ``TEXT``, weil TEXT die Header einschliesst und damit FROM
          wieder hereinholt (#1639 M5a).

        Fuellwoerter (von, mit, dem, ...) sind keine Pflichtwoerter
        (#1644 M-E2). Bleibt kein Kriterium uebrig, wird nicht gesucht
        (leere Liste statt "alle Mails des Zeitraums").

        Args:
            query: Freie Suchbegriffe (SUBJECT/FROM/BODY je Wort).
            max_results: Maximale Anzahl Ergebnisse.
            days: Zeitraum in Tagen (default 90).
            sender: Absender-Teilstring (FROM).
            content: Begriffe fuer Betreff/Text (SUBJECT/BODY je Wort).

        Returns:
            Liste von EmailMessage, neueste zuerst.
        """
        since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")

        parts: list[str] = []
        for w in search_words(query):
            ew = self._escape_imap_quoted(w)
            # "RK Bedachung" → Mails die "RK" UND "Bedachung" irgendwo enthalten
            parts.append(f'(OR OR SUBJECT "{ew}" FROM "{ew}" BODY "{ew}")')
        sender_phrase = strip_sender(sender or "")
        if sender_phrase:
            parts.append(f'FROM "{self._escape_imap_quoted(sender_phrase)}"')
        for w in search_words(content or ""):
            ew = self._escape_imap_quoted(w)
            parts.append(f'(OR SUBJECT "{ew}" BODY "{ew}")')

        if not parts:
            return []

        criteria = " ".join(parts) + f" SINCE {since}"
        return self._fetch_mails(criteria, max_results=max_results, is_unread=False)

    def get_unread_count(self) -> int:
        """Anzahl ungelesener Mails."""
        try:
            conn = self._connect()
            conn.select(self._mailbox, readonly=True)
            _, data = conn.search(None, "UNSEEN")
            conn.logout()
            ids = data[0].split() if data[0] else []
            return len(ids)
        except Exception as e:
            logger.error("IMAP unread count fehlgeschlagen: %s", e)
            return -1

    def get_unread_uids(self) -> list[int] | None:
        """Gibt die IMAP-UIDs aller ungelesenen Mails zurueck (nur SEARCH,
        KEIN Body-Fetch -- guenstig, vollstaendig, ohne Seitenlimit).

        Phase 101-N: Basis fuer die Neuerkennung im MailWatcher. Liefert die
        VOLLSTAENDIGE Unread-Menge (kein max_results-Cap), sodass ein Burst die
        Erkennung nicht trunkiert. Rueckgabe ``None`` bei Verbindungs-/IMAP-
        Fehler -- damit unterscheidbar vom leeren Posteingang (``[]``), was der
        Watcher fuer eine korrekte Baseline braucht.
        """
        try:
            conn = self._connect()
            # PR #318 Codex P2: SELECT und SEARCH koennen 'NO'/'BAD' liefern OHNE
            # Exception. Status pruefen und None zurueckgeben, damit der Watcher
            # einen transienten Fehler nicht als leeren Posteingang missdeutet.
            sel_status, _ = conn.select(self._mailbox, readonly=True)
            if sel_status != "OK":
                conn.logout()
                logger.error("IMAP SELECT (UID-Suche) -> %s", sel_status)
                return None
            status, data = _uid(conn, "search", None, "UNSEEN")
            conn.logout()
            if status != "OK":
                logger.error("IMAP UID SEARCH (UNSEEN) -> %s", status)
                return None
            raw = data[0].split() if data and data[0] else []
            uids: list[int] = []
            for token in raw:
                try:
                    uids.append(int(token))
                except (ValueError, TypeError):
                    continue
            return sorted(uids)
        except Exception as e:
            logger.error("IMAP UID-Suche (UNSEEN) fehlgeschlagen: %s", e)
            return None

    def format_mails(self, mails: list[EmailMessage]) -> str:
        """Formatiert eine Liste von Mails als Text."""
        if not mails:
            return "Keine E-Mails."

        lines = [f"{len(mails)} E-Mail(s):"]
        for m in mails:
            lines.append(f"  {m.format_short()}")
        return "\n".join(lines)

    def format_mails_detailed(self, mails: list[EmailMessage]) -> str:
        """Detaillierte Formatierung mit Body-Preview (für LLM-Zusammenfassung)."""
        if not mails:
            return "Keine E-Mails."

        parts = []
        for i, m in enumerate(mails, 1):
            date_str = m.date.strftime("%d.%m.%Y %H:%M") if m.date else "?"
            id_info = f" (ID: {m.msg_id})" if m.msg_id else ""
            part = (
                f"--- Mail {i}{id_info} ---\n"
                f"Von: {m.sender}\n"
                f"Datum: {date_str}\n"
                f"Betreff: {m.subject}\n"
                f"Inhalt: {m.body_preview}\n"
            )
            parts.append(part)
        return "\n".join(parts)

    def get_attachments(
        self,
        msg_id: str,
    ) -> list[tuple[str, bytes]]:
        """Holt Anhänge einer E-Mail per IMAP UID.

        Args:
            msg_id: IMAP UID der Mail.

        Returns:
            Liste von (filename, bytes)-Tupeln. Leer wenn keine Anhänge.

        Raises:
            RuntimeError: Wenn Mail nicht gefunden oder Verbindung fehlschlägt.
        """
        try:
            conn = self._connect()
            conn.select(self._mailbox, readonly=True)

            uid_bytes = msg_id.encode() if isinstance(msg_id, str) else msg_id
            _, msg_data = _uid(conn, "fetch", uid_bytes, "(RFC822)")

            if not msg_data or not msg_data[0]:
                conn.logout()
                raise RuntimeError(f"Mail mit UID {msg_id} nicht gefunden")

            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)
            conn.logout()

            attachments: list[tuple[str, bytes]] = []
            for part in msg.walk():
                disposition = part.get("Content-Disposition", "")
                if "attachment" not in disposition:
                    continue

                filename = part.get_filename()
                if filename:
                    # MIME-encodierte Dateinamen dekodieren
                    filename = self._decode_header(filename)
                else:
                    filename = f"attachment_{len(attachments) + 1}"

                payload = cast("bytes | None", part.get_payload(decode=True))
                if payload:
                    attachments.append((filename, payload))

            return attachments

        except RuntimeError:
            raise
        except Exception as e:
            logger.error("Anhänge abrufen fehlgeschlagen (UID %s): %s", msg_id, e)
            raise RuntimeError(f"Anhänge abrufen fehlgeschlagen: {e}") from e

    def get_by_uid(self, msg_id: str) -> EmailMessage | None:
        """Holt eine einzelne Mail per IMAP UID (vollständiger Body).

        Args:
            msg_id: IMAP UID der Mail.

        Returns:
            EmailMessage mit vollem Body oder None wenn nicht gefunden.
        """
        try:
            conn = self._connect()
            conn.select(self._mailbox, readonly=True)

            uid_bytes = msg_id.encode() if isinstance(msg_id, str) else msg_id
            # Phase 100-D: FLAGS mitholen fuer ehrlichen is_unread-Status.
            _, msg_data = _uid(conn, "fetch", uid_bytes, "(FLAGS RFC822)")

            if not msg_data or not msg_data[0]:
                conn.logout()
                return None

            raw = self._extract_raw(msg_data)
            if raw is None:
                conn.logout()
                return None
            seen = self._is_seen(msg_data)
            conn.logout()

            return self._parse_email(
                raw,
                self._sanitizer,
                is_unread=(not seen) if seen is not None else False,
                msg_id=msg_id,
            )

        except Exception as e:
            logger.error("Mail UID %s abrufen fehlgeschlagen: %s", msg_id, e)
            return None

    def delete(self, msg_id: str) -> bool:
        """Löscht eine E-Mail per IMAP UID.

        Setzt das \\Deleted-Flag und führt EXPUNGE aus.

        Args:
            msg_id: IMAP UID der Mail.

        Returns:
            True wenn erfolgreich gelöscht.

        Raises:
            RuntimeError: Bei Verbindungs- oder IMAP-Fehlern.
        """
        try:
            conn = self._connect()
            conn.select(self._mailbox, readonly=False)

            uid_bytes = msg_id.encode() if isinstance(msg_id, str) else msg_id
            result, _ = _uid(conn, "store", uid_bytes, "+FLAGS", "(\\Deleted)")

            if result != "OK":
                conn.logout()
                raise RuntimeError(
                    f"IMAP STORE fehlgeschlagen für UID {msg_id}: {result}"
                )

            conn.expunge()
            conn.logout()
            logger.info("Mail UID %s gelöscht", msg_id)
            return True

        except RuntimeError:
            raise
        except Exception as e:
            logger.error("Mail UID %s löschen fehlgeschlagen: %s", msg_id, e)
            raise RuntimeError(f"Mail löschen fehlgeschlagen: {e}") from e

    def copy_to_sent_folder(
        self,
        msg_bytes: bytes,
        sent_folder: str = "",
    ) -> bool:
        """Kopiert eine gesendete E-Mail in den IMAP Gesendet-Ordner.

        Nutzt IMAP APPEND um die Nachricht mit \\Seen-Flag abzulegen.
        Wenn kein sent_folder angegeben wird, wird der Ordner automatisch
        über XLIST/LIST mit \\Sent-Attribut ermittelt.

        Args:
            msg_bytes: Die vollständige RFC822-Nachricht als Bytes.
            sent_folder: IMAP-Ordnername (z.B. "Sent", "INBOX.Sent").
                         Leer = automatische Erkennung.

        Returns:
            True wenn erfolgreich kopiert.
        """
        try:
            conn = self._connect()

            folder = sent_folder or self._detect_sent_folder(conn)
            if not folder:
                logger.warning(
                    "Gesendet-Ordner nicht gefunden – Mail wird nicht in Sent kopiert"
                )
                conn.logout()
                return False

            result, _ = conn.append(
                folder,
                "\\Seen",
                None,
                msg_bytes,
            )
            conn.logout()

            if result == "OK":
                logger.info(
                    "Mail in Gesendet-Ordner '%s' kopiert",
                    folder,
                )
                return True

            logger.warning(
                "IMAP APPEND in '%s' fehlgeschlagen: %s",
                folder,
                result,
            )
            return False

        except Exception as e:
            logger.warning(
                "Kopie in Gesendet-Ordner fehlgeschlagen: %s",
                e,
            )
            return False

    @staticmethod
    def _detect_sent_folder(
        conn: imaplib.IMAP4_SSL | imaplib.IMAP4,
    ) -> str:
        """Erkennt den Gesendet-Ordner über IMAP LIST-Attribute.

        Sucht nach Ordnern mit \\Sent-Attribut (RFC 6154 / SPECIAL-USE).
        Fallback auf bekannte Namen: Sent, INBOX.Sent, Gesendet.

        Returns:
            Ordnername oder leerer String wenn nicht gefunden.
        """
        # Versuch 1: XLIST / LIST mit Special-Use-Attributen
        try:
            _, data = conn.list()
            if data:
                for item in data:
                    if not item:
                        continue
                    line = (
                        item.decode("utf-8", errors="replace")
                        if isinstance(
                            item,
                            bytes,
                        )
                        else str(item)
                    )
                    if "\\Sent" in line:
                        # Format: '(\\Sent \\HasNoChildren) "/" "Sent"'
                        # Ordnername ist das letzte Element in Anführungszeichen
                        parts = line.rsplit('"', 2)
                        if len(parts) >= 2:
                            return parts[-2]
        except Exception as e:
            logger.debug("IMAP LIST für Sent-Erkennung fehlgeschlagen: %s", e)

        # Versuch 2: Bekannte Ordnernamen direkt prüfen
        for candidate in (
            "Sent",
            "INBOX.Sent",
            "Gesendet",
            "Sent Items",
            "Sent Messages",
        ):
            try:
                result, _ = conn.select(candidate, readonly=True)
                if result == "OK":
                    conn.close()
                    return candidate
            except Exception as e:
                # Phase 100-E: Silent-Swallow aufgehoben -- Kandidat existiert
                # nicht/nicht waehlbar, naechsten probieren (jetzt geloggt).
                logger.debug("Sent-Ordner-Kandidat %r nicht waehlbar: %s", candidate, e)
                continue

        return ""

    # ------------------------------------------------------------------
    # Interne Methoden
    # ------------------------------------------------------------------

    @staticmethod
    def _escape_imap_quoted(value: str) -> str:
        """Phase 100-B (D3): macht einen Suchbegriff sicher fuer IMAP
        quoted-strings (RFC 3501 4.3).

        - CR/LF werden durch Space ersetzt (PR #311 Codex P2): IMAP-Befehle
          sind zeilenbegrenzt, ein eingebettetes CR/LF wuerde den SEARCH-Befehl
          trotz Quote-Escape terminieren/korrumpieren (Command-Injection).
          quoted-strings duerfen ohnehin kein CR/LF enthalten.
        - Backslash + Double-Quote werden escaped, sonst bricht ein ``"`` das
          per f-String in ``... SUBJECT "{query}" ...`` interpolierte Kriterium.
        """
        value = value.replace("\r", " ").replace("\n", " ")
        return value.replace("\\", "\\\\").replace('"', '\\"')

    @staticmethod
    def _is_seen(msg_data: list[Any]) -> bool | None:
        """Phase 100-D: liest das echte ``\\Seen``-Flag aus einer
        FETCH-Antwort mit ``(FLAGS RFC822)``.

        Robust gegen die Server-Variante, in der FLAGS und RFC822 in
        unterschiedlichen Antwort-Segmenten landen: es werden alle
        Descriptor-Bytes eingesammelt und ``imaplib.ParseFlags`` darueber
        laufen gelassen.

        Returns:
            ``True``  = ``\\Seen`` gesetzt (gelesen),
            ``False`` = nicht gesetzt (ungelesen),
            ``None``  = keine FLAGS in der Antwort gefunden (unbekannt) ->
            der Aufrufer behaelt seinen Default.
        """
        descriptor = b""
        for part in msg_data:
            if isinstance(part, tuple) and part and isinstance(part[0], (bytes, bytearray)):
                descriptor += bytes(part[0]) + b" "
            elif isinstance(part, (bytes, bytearray)):
                descriptor += bytes(part) + b" "
        if b"FLAGS" not in descriptor.upper():
            return None
        flags = imaplib.ParseFlags(descriptor)
        return any(f.upper() == b"\\SEEN" for f in flags)

    @staticmethod
    def _extract_raw(msg_data: list[Any]) -> bytes | None:
        """Phase 100-D Folge (PR #311 Codex P2): findet den RFC822-Payload in
        einer FETCH-Antwort robust.

        Bei ``(FLAGS RFC822)`` koennen FLAGS und der (descriptor, literal)-Body
        je nach Server in getrennten Segmenten kommen -- dieselbe Form, die
        ``_is_seen`` schon beruecksichtigt. ``msg_data[0]`` ist dann evtl. ein
        nackter Bytes-Descriptor statt des Body-Tupels, und ``msg_data[0][1]``
        wuerde ein Metadaten-Byte statt der Mail liefern (Mail faellt durch).
        Daher das erste Tupel mit Bytes-Payload suchen.
        """
        for part in msg_data:
            if (
                isinstance(part, tuple)
                and len(part) >= 2
                and isinstance(part[1], (bytes, bytearray))
            ):
                return bytes(part[1])
        return None

    def _connect(self) -> imaplib.IMAP4_SSL | imaplib.IMAP4:
        """Erstellt IMAP-Verbindung und loggt ein.

        Phase 100-A (D2): Socket-Timeout (analog SMTP, das schon 30s nutzt).
        Ohne Timeout blockiert ein haengender/halb-toter IMAP-Server jeden
        Aufruf unbegrenzt -- besonders kritisch fuer den Dauer-Poller des
        Mail-Watchers (Phase 101).
        """
        conn: imaplib.IMAP4_SSL | imaplib.IMAP4
        if self._use_ssl:
            conn = imaplib.IMAP4_SSL(self._host, self._port, timeout=_IMAP_TIMEOUT)
        else:
            conn = imaplib.IMAP4(self._host, self._port, timeout=_IMAP_TIMEOUT)
        conn.login(self._user, self._password)
        return conn

    def _fetch_mails(
        self,
        search_criteria: str,
        max_results: int,
        is_unread: bool,
    ) -> list[EmailMessage]:
        """Generische Mail-Abfrage.

        Args:
            search_criteria: IMAP-Suchkriterium (z.B. "UNSEEN", "SINCE 01-Jan-2026").
            max_results: Max. Anzahl.
            is_unread: Flag für EmailMessage.is_unread.

        Returns:
            Liste von EmailMessage, neueste zuerst.
        """
        try:
            conn = self._connect()
            conn.select(self._mailbox, readonly=True)

            # UID-basierte Suche (stabiler als Sequenznummern).
            # IMAP SEARCH ist standardmäßig ASCII; bei Umlauten (z.B.
            # "Müller", "über") muss CHARSET UTF-8 + bytes-Criterion
            # verwendet werden, sonst UnicodeEncodeError in imaplib.
            try:
                search_criteria.encode("ascii")
                _, data = _uid(conn, "search", None, search_criteria)
            except UnicodeEncodeError:
                _, data = _uid(
                    conn,
                    "search",
                    "CHARSET",
                    "UTF-8",
                    search_criteria.encode("utf-8"),
                )
            uids = data[0].split() if data[0] else []

            # Neueste zuerst, limitieren
            uids = uids[-max_results:]
            uids.reverse()

            mails = []
            for uid in uids:
                try:
                    # Phase 100-D: FLAGS mitholen, um is_unread aus dem echten
                    # \Seen-Flag zu setzen statt aus einem Caller-Literal.
                    _, msg_data = _uid(conn, "fetch", uid, "(FLAGS RFC822)")
                    if not msg_data or not msg_data[0]:
                        continue
                    raw = self._extract_raw(msg_data)
                    if raw is None:
                        continue
                    seen = self._is_seen(msg_data)
                    actual_unread = (not seen) if seen is not None else is_unread
                    uid_str = uid.decode() if isinstance(uid, bytes) else str(uid)
                    parsed = self._parse_email(
                        raw,
                        self._sanitizer,
                        is_unread=actual_unread,
                        msg_id=uid_str,
                    )
                    if parsed:
                        mails.append(parsed)
                except Exception as e:
                    logger.debug("Mail UID %s parsen fehlgeschlagen: %s", uid, e)

            conn.logout()
            return mails

        except Exception as e:
            logger.error("IMAP fetch fehlgeschlagen: %s", e)
            return []

    @staticmethod
    def _parse_email(
        raw: bytes,
        sanitizer: HtmlEmailSanitizer,
        is_unread: bool = True,
        msg_id: str = "",
    ) -> EmailMessage | None:
        """Parst eine rohe E-Mail in ein EmailMessage-Objekt.

        ``sanitizer`` ist Pflicht-Param (Phase 85 V2): wird an
        ``_extract_body``/``_decode_payload`` durchgereicht. Aufrufer
        mit ``self``-Zugriff geben ``self._sanitizer`` mit; Test-Helper
        eine frische ``HtmlEmailSanitizer()``-Instanz.
        """
        msg = email.message_from_bytes(raw)

        # Subject dekodieren
        subject = IMAPEmailClient._decode_header(msg.get("Subject", ""))
        sender = IMAPEmailClient._decode_header(msg.get("From", ""))

        # Datum parsen
        date_str = msg.get("Date", "")
        date = None
        if date_str:
            try:
                parsed = email.utils.parsedate_to_datetime(date_str)
                date = parsed
            except Exception as e:
                # Phase 100-E: Silent-Swallow aufgehoben -- degradiert weiter
                # zu date=None, aber sichtbar im Log (Diagnose).
                logger.debug("Date-Header nicht parsebar (%r): %s", date_str, e)

        # Body extrahieren (Text/Plain bevorzugt)
        body = IMAPEmailClient._extract_body(msg, sanitizer)

        # Reply-Header für Threading extrahieren
        message_id_header = msg.get("Message-ID", "").strip()
        references_header = msg.get("References", "").strip()

        return EmailMessage(
            subject=subject or "(Kein Betreff)",
            sender=sender or "(Unbekannt)",
            date=date,
            body_preview=body[:MAX_BODY_CHARS] if body else "",
            is_unread=is_unread,
            msg_id=msg_id,
            message_id=message_id_header,
            references=references_header,
        )

    @staticmethod
    def _decode_header(raw: str) -> str:
        """Dekodiert MIME-encodierte Header (Subject, From)."""
        if not raw:
            return ""
        parts = email.header.decode_header(raw)
        decoded = []
        for part, charset in parts:
            if isinstance(part, bytes):
                decoded.append(part.decode(charset or "utf-8", errors="replace"))
            else:
                decoded.append(part)
        return " ".join(decoded)

    @staticmethod
    def _extract_body(
        msg: email.message.Message,
        sanitizer: HtmlEmailSanitizer,
    ) -> str:
        """Extrahiert den Text-Body aus einer E-Mail.

        Bevorzugt text/plain, Fallback auf text/html (durch
        ``sanitizer`` in Plain-Text konvertiert). ``sanitizer`` ist
        Pflicht-Param -- Phase 85 V1/V2: kein zweiter Code-Pfad ohne
        Filter, keine versteckte Default-Konstruktion in statischen
        Helpern.

        Phase 88: ein text/plain-Part wird nur dann bevorzugt, wenn
        sein Payload nach ``.strip()`` nicht-leer ist. Marketing-Mail-
        Tools (z.B. Fewo-Direkt) liefern oft einen leeren text/plain-
        Part als Pseudo-Multipart-Signal, der echte Body steht im
        text/html. Ohne diesen Fallback wuerde der Sanitizer fuer
        diese Mails gar nicht aufgerufen.

        Phase 88.1: ``msg.walk()`` iteriert auch ueber Attachments.
        Bei einer multipart/mixed-Mail mit leerem Alternative-Plain
        und einem text/plain-Attachment wuerde der Attachment-Body
        als Mail-Body extrahiert (Codex-Folgefinding). Daher filtern
        wir Parts mit ``Content-Disposition: attachment`` explizit
        raus, bevor wir text/plain- und text/html-Listen sammeln.
        ``inline`` und ``None`` zaehlen weiter als Body-Kandidat.
        """
        if msg.is_multipart():
            text_parts = []
            html_parts = []
            for part in msg.walk():
                if part.get_content_disposition() == "attachment":
                    continue
                content_type = part.get_content_type()
                if content_type == "text/plain":
                    text_parts.append(part)
                elif content_type == "text/html":
                    html_parts.append(part)

            # text/plain bevorzugt -- aber nur wenn nicht effektiv leer.
            meaningful_plain = next(
                (p for p in text_parts if IMAPEmailClient._has_meaningful_content(p)),
                None,
            )
            target = meaningful_plain or (html_parts[0] if html_parts else None)
            if target:
                return IMAPEmailClient._decode_payload(target, sanitizer)
            return ""
        else:
            return IMAPEmailClient._decode_payload(msg, sanitizer)

    @staticmethod
    def _has_meaningful_content(part: email.message.Message) -> bool:
        """Phase 88: ``True`` wenn der Payload nach ``.strip()`` nicht
        leer ist. Faengt Marketing-Mail-Pseudo-Plain-Parts ab (Body
        nur Whitespace), die sonst den text/html-Pfad blockieren
        wuerden.
        """
        payload = cast("bytes | None", part.get_payload(decode=True))
        if not payload:
            return False
        charset = part.get_content_charset() or "utf-8"
        return bool(payload.decode(charset, errors="replace").strip())

    @staticmethod
    def _decode_payload(
        part: email.message.Message,
        sanitizer: HtmlEmailSanitizer,
    ) -> str:
        """Dekodiert den Payload eines MIME-Parts.

        Bei text/html laeuft der Payload durch den ``sanitizer``
        (Phase 85). Die alte naive Regex (``<[^>]+>`` -> Space) wurde
        ersatzlos entfernt -- siehe
        docs/concepts/phase-85-html-email-sanitizer.md Abschnitt 1.1.
        """
        # get_payload(decode=True) returnt bytes laut docs (oder None
        # bei multipart). Stub deklariert Message[str,str] | Any | bytes
        # weil get_payload() ueberladen ist; mit decode=True ist nur
        # bytes/None moeglich.
        payload = cast("bytes | None", part.get_payload(decode=True))
        if not payload:
            return ""

        charset = part.get_content_charset() or "utf-8"
        text = payload.decode(charset, errors="replace")

        if part.get_content_type() == "text/html":
            return sanitizer.sanitize(text)

        return text.strip()
