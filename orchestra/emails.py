"""Email backends: console (dev), memory (tests) and Resend (production)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import requests

log = logging.getLogger(__name__)


@dataclass
class EmailMessage:
    to: str
    subject: str
    text: str
    html: str | None = None
    # Lets the provider drop a duplicate if we retry after a timeout.
    idempotency_key: str | None = None
    tags: dict[str, str] = field(default_factory=dict)


class EmailError(Exception):
    def __init__(self, message: str, permanent: bool = False, config: bool = False):
        super().__init__(message)
        # Permanent = retrying will never help (bad address, rejected content).
        self.permanent = permanent
        # Config = our setup is wrong (no/wrong password). Keep retrying without
        # giving the seat away: it isn't the player's fault.
        self.config = config


class MisconfiguredBackend:
    """Stands in when email isn't set up, so sends fail with a clear message and retry later."""

    def __init__(self, reason: str):
        self.reason = reason

    def send(self, msg) -> str:
        raise EmailError(f"Email isn't set up: {self.reason}", config=True)


class ConsoleBackend:
    """Prints emails to stdout. The default in development."""

    def __init__(self, stream=None):
        self.stream = stream

    def send(self, msg: EmailMessage) -> str:
        import sys
        out = self.stream or sys.stdout
        bar = "=" * 72
        print(f"\n{bar}\nTo: {msg.to}\nSubject: {msg.subject}\n{'-' * 72}\n{msg.text}\n{bar}\n",
              file=out, flush=True)
        return "console"


class MemoryBackend:
    """Keeps sent emails in a list. Used by the tests."""

    def __init__(self):
        self.outbox: list[EmailMessage] = []
        self.fail_next: list[EmailError] = []
        self._lock = threading.Lock()

    def send(self, msg: EmailMessage) -> str:
        with self._lock:
            if self.fail_next:
                raise self.fail_next.pop(0)
            self.outbox.append(msg)
            return f"mem-{len(self.outbox)}"

    def to(self, address: str) -> list[EmailMessage]:
        return [m for m in self.outbox if m.to == address.lower()]


class TestModeBackend:
    """Doesn't send anything: saves emails in the app's Test emails list."""

    def send(self, msg: EmailMessage) -> str:
        from .extensions import db
        from .models import TestEmail
        row = TestEmail(to=msg.to, subject=msg.subject, text=msg.text, html=msg.html or None)
        db.session.add(row)
        db.session.flush()
        return f"test-{row.id}"


class ResendBackend:
    """https://resend.com/docs/api-reference/emails/send-email"""

    API_URL = "https://api.resend.com/emails"

    def __init__(self, api_key: str, sender: str, reply_to: str | None = None,
                 timeout: float = 15.0, min_interval: float = 0.55, session=None):
        if not api_key:
            raise ValueError("RESEND_API_KEY is not set")
        if not sender:
            raise ValueError("EMAIL_FROM is not set (e.g. 'Orchestra <personnel@yourdomain.org>')")
        self.api_key = api_key
        self.sender = sender
        self.reply_to = reply_to
        self.timeout = timeout
        # Resend's default rate limit is a few requests per second per team.
        self.min_interval = min_interval
        self.session = session or requests.Session()
        self._lock = threading.Lock()
        self._last = 0.0

    def _throttle(self):
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def send(self, msg: EmailMessage) -> str:
        payload = {"from": self.sender, "to": [msg.to], "subject": msg.subject, "text": msg.text}
        if msg.html:
            payload["html"] = msg.html
        if self.reply_to:
            payload["reply_to"] = self.reply_to
        if msg.tags:
            payload["tags"] = [{"name": k, "value": v} for k, v in msg.tags.items()]
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if msg.idempotency_key:
            headers["Idempotency-Key"] = msg.idempotency_key

        for attempt in range(3):
            self._throttle()
            try:
                r = self.session.post(self.API_URL, json=payload, headers=headers, timeout=self.timeout)
            except requests.RequestException as e:
                raise EmailError(f"network error: {e}") from e
            if r.status_code == 429 and attempt < 2:
                time.sleep(float(r.headers.get("retry-after", 1) or 1))
                continue
            break

        if 200 <= r.status_code < 300:
            return (r.json() or {}).get("id", "")
        try:
            detail = r.json().get("message", r.text)
        except ValueError:
            detail = r.text
        # 4xx other than rate limiting means the request itself is bad
        # (e.g. invalid address) - retrying the same request won't help.
        # 401/403 are config problems: keep retrying so nobody is skipped while it gets fixed.
        permanent = 400 <= r.status_code < 500 and r.status_code not in (401, 403, 408, 409, 429)
        raise EmailError(f"Resend {r.status_code}: {detail}", permanent=permanent,
                         config=r.status_code in (401, 403))


def make_backend(config) -> object:
    kind = (config.get("EMAIL_BACKEND") or "console").lower()
    if kind == "console":
        return ConsoleBackend()
    if kind == "memory":
        return MemoryBackend()
    if kind == "test":
        return TestModeBackend()
    if kind == "gmail":
        from .gmail import GmailBackend
        return GmailBackend(config.get("GMAIL_ADDRESS", ""), config.get("GMAIL_APP_PASSWORD", ""),
                            sender_name=config.get("SENDER_NAME") or config.get("ORG_NAME", ""))
    if kind == "resend":
        return ResendBackend(
            api_key=config.get("RESEND_API_KEY", ""),
            sender=config.get("EMAIL_FROM", ""),
            reply_to=config.get("EMAIL_REPLY_TO") or None,
        )
    raise ValueError(f"Unknown EMAIL_BACKEND {kind!r} (use console, memory or resend)")
