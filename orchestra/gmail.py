"""Gmail with an app password: send with SMTP, read replies with IMAP.

App passwords need 2-Step Verification on the Google account:
https://myaccount.google.com/apppasswords
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import re
import smtplib
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr, make_msgid, parseaddr, parsedate_to_datetime

from .emails import EmailError, EmailMessage

SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993

AUTH_HELP = ("Gmail rejected the login. Check the Gmail address and the 16-letter app password "
             "on the Settings page (2-Step Verification must be on to create one).")


def clean_app_password(pw: str) -> str:
    """Google shows app passwords as 'abcd efgh ijkl mnop'; the spaces aren't part of it."""
    return re.sub(r"\s+", "", pw or "")


class GmailBackend:
    def __init__(self, address: str, app_password: str, sender_name: str = "",
                 timeout: float = 30.0, min_interval: float = 1.0, smtp_factory=None):
        if not address or "@" not in address:
            raise ValueError("Gmail address isn't set (Settings page)")
        if not app_password:
            raise ValueError("Gmail app password isn't set (Settings page)")
        self.address = address.strip()
        self.password = clean_app_password(app_password)
        self.sender_name = sender_name
        self.timeout = timeout
        self.min_interval = min_interval
        self.smtp_factory = smtp_factory or (
            lambda: smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=self.timeout,
                                     context=ssl.create_default_context()))
        self._lock = threading.Lock()
        self._last = 0.0

    def build(self, msg: EmailMessage) -> MimeMessage:
        m = MimeMessage()
        m["From"] = formataddr((self.sender_name, self.address)) if self.sender_name else self.address
        m["To"] = msg.to
        m["Subject"] = msg.subject
        m["Reply-To"] = self.address
        # The reply code in the Message-ID comes back in the In-Reply-To header
        # of a reply, even if the player edits the subject.
        ref = msg.tags.get("ref")
        m["Message-ID"] = make_msgid(idstring=f"ref-{ref}" if ref else None, domain="orchestra-personnel")
        m.set_content(msg.text)
        if msg.html:
            m.add_alternative(msg.html, subtype="html")
        return m

    def send(self, msg: EmailMessage) -> str:
        mime = self.build(msg)
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                with self.smtp_factory() as smtp:
                    smtp.login(self.address, self.password)
                    refused = smtp.send_message(mime)
            except smtplib.SMTPAuthenticationError as e:
                raise EmailError(AUTH_HELP, config=True) from e
            except smtplib.SMTPRecipientsRefused as e:
                raise EmailError(f"Gmail refused the address {msg.to}", permanent=True) from e
            except smtplib.SMTPDataError as e:
                # 550 5.4.5 = daily sending limit reached; try again later
                raise EmailError(f"Gmail didn't accept the message: {e.smtp_code} {e.smtp_error!r}") from e
            except (smtplib.SMTPException, OSError, socket.timeout) as e:
                raise EmailError(f"couldn't reach Gmail: {e}") from e
        if refused:
            raise EmailError(f"Gmail refused the address {msg.to}", permanent=True)
        return mime["Message-ID"]


# --------------------------------------------------------------------------- reading replies

@dataclass
class InboundEmail:
    uid: int
    message_id: str
    from_addr: str
    subject: str
    received_at: datetime            # naive UTC (Gmail's arrival time)
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    is_report: bool = False          # delivery failure report


REF_RE = re.compile(r"\[ref:([A-Z0-9]{8})\]", re.I)
MSGID_REF_RE = re.compile(r"ref-([A-Z0-9]{8})", re.I)


def _naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _body_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        return part.get_content()
    part = msg.get_body(preferencelist=("html",))
    if part is not None:
        html = part.get_content()
        html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
        html = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html)
        return re.sub(r"<[^>]+>", " ", html)
    return ""


def parse_message(uid: int, raw: bytes, internal_date: datetime | None) -> InboundEmail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    received = internal_date
    if received is None:
        try:
            received = parsedate_to_datetime(msg.get("Date"))
        except (TypeError, ValueError):
            received = datetime.now(timezone.utc)
    ctype = msg.get_content_type()
    headers = {k.lower(): str(v) for k, v in msg.items()
               if k.lower() in ("in-reply-to", "references", "auto-submitted", "x-autoreply",
                                "x-autorespond", "precedence", "return-path")}
    try:
        text = _body_text(msg)
    except (KeyError, LookupError):
        text = ""
    is_report = ctype == "multipart/report"
    if is_report:
        # the bounced message (with our subject/ref) is attached; search all of it
        text = raw.decode("utf-8", errors="replace")
    return InboundEmail(
        uid=uid,
        message_id=str(msg.get("Message-ID") or f"<uid-{uid}@local>").strip(),
        from_addr=parseaddr(str(msg.get("From", "")))[1].lower(),
        subject=str(msg.get("Subject", "")),
        received_at=_naive_utc(received),
        text=text,
        headers=headers,
        is_report=is_report,
    )


def find_ref(m: InboundEmail) -> str | None:
    for s in (m.subject, m.headers.get("in-reply-to", ""), m.headers.get("references", "")):
        hit = REF_RE.search(s) or MSGID_REF_RE.search(s)
        if hit:
            return hit.group(1).upper()
    if m.is_report:
        hit = REF_RE.search(m.text) or MSGID_REF_RE.search(m.text)
        if hit:
            return hit.group(1).upper()
    return None


INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')
UID_RE = re.compile(rb"UID (\d+)")


class GmailInbox:
    """Fetch new messages from INBOX since the last UID we saw."""

    def __init__(self, address: str, app_password: str, timeout: float = 30.0, imap_factory=None):
        self.address = address.strip()
        self.password = clean_app_password(app_password)
        self.imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=timeout))

    def fetch_new(self, uidvalidity: str, last_uid: int | None, since: datetime) -> tuple[str, int, list[InboundEmail]]:
        """Returns (uidvalidity, highest uid seen, messages that carry a reply code)."""
        try:
            imap = self.imap_factory()
        except OSError as e:
            raise EmailError(f"couldn't reach Gmail: {e}") from e
        try:
            try:
                imap.login(self.address, self.password)
            except imaplib.IMAP4.error as e:
                raise EmailError(AUTH_HELP, config=True) from e
            typ, data = imap.select("INBOX", readonly=True)
            if typ != "OK":
                raise EmailError(f"couldn't open the inbox: {data!r}")
            typ, data = imap.response("UIDVALIDITY")
            current_validity = (data[0].decode() if data and data[0] else "")
            if current_validity != uidvalidity:
                last_uid = None          # mailbox was rebuilt: rescan by date
            if last_uid:
                typ, data = imap.uid("SEARCH", None, f"UID {last_uid + 1}:*")
            else:
                typ, data = imap.uid("SEARCH", None, "SINCE", since.strftime("%d-%b-%Y"))
            uids = sorted(int(u) for u in (data[0].split() if data and data[0] else []))
            if last_uid:
                uids = [u for u in uids if u > last_uid]   # "N:*" always returns the last message
            highest = max(uids) if uids else (last_uid or 0)
            found: list[InboundEmail] = []
            for start in range(0, len(uids), 200):
                chunk = uids[start:start + 200]
                typ, data = imap.uid(
                    "FETCH", ",".join(map(str, chunk)),
                    "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS (SUBJECT IN-REPLY-TO REFERENCES CONTENT-TYPE FROM)])")
                candidates = []
                for item in data or []:
                    if not isinstance(item, tuple):
                        continue
                    meta, hdr = item
                    if REF_RE.search(hdr.decode("utf-8", "replace")) or MSGID_REF_RE.search(hdr.decode("utf-8", "replace")) \
                            or b"multipart/report" in hdr.lower():
                        m = UID_RE.search(meta)
                        if m:
                            candidates.append(int(m.group(1)))
                for uid in candidates:
                    typ, data = imap.uid("FETCH", str(uid), "(UID INTERNALDATE BODY.PEEK[])")
                    for item in data or []:
                        if isinstance(item, tuple):
                            meta, raw = item
                            d = INTERNALDATE_RE.search(meta)
                            internal = None
                            if d:
                                tt = imaplib.Internaldate2tuple(b'INTERNALDATE "' + d.group(1) + b'"')
                                if tt:   # local-time struct -> aware UTC
                                    internal = datetime.fromtimestamp(time.mktime(tt), timezone.utc)
                            msg = parse_message(uid, raw, internal)
                            if find_ref(msg):
                                found.append(msg)
            return current_validity, highest, found
        except imaplib.IMAP4.error as e:
            raise EmailError(f"Gmail inbox error: {e}") from e
        except OSError as e:
            raise EmailError(f"couldn't reach Gmail: {e}") from e
        finally:
            try:
                imap.logout()
            except Exception:
                pass
