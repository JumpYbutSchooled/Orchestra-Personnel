"""Turn email replies into accept/decline.

Each invitation email has a reply code in its subject ("[ref:K7PQ2MXA]") and
its Message-ID. The Accept/Decline buttons open a pre-filled email whose
subject starts with ACCEPT or DECLINE; a plain reply is read for yes/no.
Anything unclear goes to the Needs-attention list instead of guessing.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta

from flask import current_app

from . import invites, settings
from .clock import utcnow
from .emails import EmailError
from .extensions import db
from .gmail import InboundEmail, find_ref
from .models import InboxItem, Invitation, InvitationStatus as S

log = logging.getLogger(__name__)

# The scheduler and the Check now buttons can read the inbox at the same moment: one at a time.
_inbox_lock = threading.Lock()

ACCEPT_WORDS = [
    r"yes", r"yep", r"yeah", r"yup", r"accept(?:ed|ing)?", r"i'?m in", r"count me in",
    r"i can(?!'t|not| not)(?: do it| make it| play)?", r"(?<!not )(?<!n't be )available", r"sure", r"absolutely", r"definitely", r"happy to", r"glad to", r"of course",
    r"i'?ll be there", r"will be there", r"confirm(?:ed)?", r"sounds good", r"i'?d love to",
]
DECLINE_WORDS = [
    r"no", r"nope", r"declin(?:e|ed|ing)", r"can'?t", r"cannot", r"can not", r"unable", r"not available",
    r"unavailable", r"won'?t be able", r"have to pass", r"i'?ll pass", r"pass", r"regret(?:fully)?",
    r"not able", r"busy", r"conflict", r"out of town",
]
# Hedging: a reply with one of these is never read as a yes ("Not sure yet, let me check").
UNSURE = [r"not sure", r"unsure", r"maybe", r"might", r"perhaps", r"possibly", r"probably", r"tentative(?:ly)?",
          r"let me check", r"(?:i'?ll|i will|will) (?:let you know|get back|check|confirm|see)",
          r"not (?:yet )?(?:certain|confirmed|definite)", r"not yet", r"(?:still )?checking", r"hopefully",
          r"i think so", r"if i can"]
NEUTRALIZE = [r"no problem", r"no worries", r"not a problem", r"no doubt", r"can'?t wait",
              r"can'?t miss", r"wouldn'?t miss", r"not available\?"]

_ACCEPT_RE = re.compile(r"\b(" + "|".join(ACCEPT_WORDS) + r")\b", re.I)
_DECLINE_RE = re.compile(r"\b(" + "|".join(DECLINE_WORDS) + r")\b", re.I)
_NEUTRAL_RE = re.compile(r"\b(" + "|".join(NEUTRALIZE) + r")\b", re.I)
_UNSURE_RE = re.compile(r"\b(" + "|".join(UNSURE) + r")\b", re.I)
_QUOTE_START = re.compile(
    r"^(on .+wrote:?|-+\s*original message\s*-+|from:\s.+|sent from my .+|get outlook for .+|_{5,})\s*$", re.I)


def new_text(body: str) -> str:
    """The part of a reply the player typed: stop at the quoted original."""
    lines = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if s.startswith(">") or _QUOTE_START.match(s):
            break
        lines.append(s)
    return "\n".join(lines).strip()


def classify(m: InboundEmail) -> str:
    """accept | decline | unclear | bounce | auto_reply"""
    if m.is_report or m.from_addr.startswith(("mailer-daemon@", "postmaster@")):
        return "bounce"
    auto = m.headers.get("auto-submitted", "").lower()
    if (auto and auto != "no") or m.headers.get("x-autoreply") or m.headers.get("x-autorespond") \
            or re.match(r"^\s*(automatic reply|auto(?:matic)?[- ]?reply|out of (the )?office)", m.subject, re.I):
        return "auto_reply"
    subj = re.sub(r"^\s*((re|fwd?|aw|sv)\s*:\s*)+", "", m.subject, flags=re.I)
    if re.match(r"^\s*accept\b", subj, re.I):
        return "accept"
    if re.match(r"^\s*decline\b", subj, re.I):
        return "decline"
    typed = new_text(m.text).replace("’", "'").replace("‘", "'")
    # look at the first few lines only; signatures and chit-chat come later
    head = " ".join(typed.split("\n")[:4])[:400]
    head = _NEUTRAL_RE.sub(" ", head)
    yes, no = bool(_ACCEPT_RE.search(head)), bool(_DECLINE_RE.search(head))
    if yes and not no and not _UNSURE_RE.search(head):
        return "accept"
    if no and not yes:
        return "decline"
    return "unclear"


def _snippet(m: InboundEmail) -> str:
    t = new_text(m.text) if not m.is_report else ""
    t = re.sub(r"\s+", " ", t).strip()
    return t[:500]


_UPDATE_REPLY_RE = re.compile(r"^\s*((re|fwd?|aw|sv)\s*:\s*)*update\b", re.I)


def handle(m: InboundEmail, now: datetime) -> InboxItem | None:
    """Apply one inbound email. Returns the InboxItem recorded (None if seen before)."""
    if db.session.scalar(db.select(InboxItem.id).where(InboxItem.message_id == m.message_id)):
        return None
    code = find_ref(m)
    inv = db.session.scalar(db.select(Invitation).where(Invitation.reply_code == code)) if code else None
    decision = classify(m)
    item = InboxItem(message_id=m.message_id, invitation_id=inv.id if inv else None,
                     from_addr=m.from_addr, subject=m.subject[:500], snippet=_snippet(m),
                     received_at=m.received_at, decision=decision, state="review", note="")
    if inv is None:
        item.state, item.note = "ignored", "Reply code doesn't match any invitation."
    elif decision == "bounce":
        if inv.status == S.PENDING:
            invites.mark_undeliverable(inv.id, "The email bounced (address doesn't work).", now)
            item.state, item.note = "applied", "Invitation bounced; the next player was invited."
        else:
            item.state, item.note = "ignored", "Bounce for an invitation that's already closed."
    elif decision == "auto_reply":
        item.state, item.note = "ignored", "Automatic reply (out of office); still waiting for a real answer."
    elif inv.status == S.ACCEPTED and decision != "decline" and _UPDATE_REPLY_RE.match(m.subject):
        item.state = "ignored"
        item.note = "A confirmed player replied to an update. Nothing to record; read it in Gmail if needed."
    elif decision == "unclear":
        item.note = "Couldn't tell if this is a yes or a no."
    elif m.from_addr != inv.player.email.lower():
        item.note = (f"Sent from {m.from_addr}, but the invitation went to {inv.player.email}. "
                     "Check it's really them.")
    else:
        result = invites.respond(inv.token, accept=(decision == "accept"), now=now, at=m.received_at)
        item.state, item.note = _outcome_note(result.outcome)
        if result.outcome == "already_accepted" and decision == "decline":
            item.state = "review"
            item.note = ("They accepted earlier and now seem to be saying no. They may be cancelling: "
                         "read it and contact them.")
        if result.outcome in ("declined",):
            _ack(inv, "decline")
        elif result.outcome == "expired":
            _ack(inv, "late")
    db.session.add(item)
    db.session.commit()
    return item


def _outcome_note(outcome: str) -> tuple[str, str]:
    return {
        "accepted": ("applied", "Accepted. Confirmation sent."),
        "declined": ("applied", "Declined. The next player was invited."),
        "expired": ("applied", "Replied after the deadline; the spot had already moved on. They were told."),
        "already_accepted": ("ignored", "Already accepted earlier."),
        "already_declined": ("review", "They declined earlier and have now written again. Check what they want."),
        "already_expired": ("review", "Their invitation had already expired. Check what they want."),
    }.get(outcome, ("review", outcome))


def _ack(inv: Invitation, kind: str) -> None:
    from .messages import ack_message
    try:
        current_app.extensions["orchestra"].mailer.send(ack_message(inv, kind))
    except (EmailError, ValueError) as e:
        log.warning("acknowledgement to %s failed: %s", inv.player.email, e)


def resolve(item: InboxItem, action: str, now: datetime | None = None) -> str:
    """You decide what an unclear reply meant: accept | decline | dismiss."""
    now = now or utcnow()
    if action == "dismiss" or item.invitation is None:
        item.state, item.note = "resolved", (item.note + " Dismissed.").strip()
        db.session.commit()
        return "dismissed"
    result = invites.respond(item.invitation.token, accept=(action == "accept"), now=now, at=item.received_at)
    item.state = "resolved"
    item.note = (item.note + f" You marked it: {action}. Result: {result.outcome.replace('_', ' ')}.").strip()
    db.session.commit()
    if result.outcome == "declined":
        _ack(item.invitation, "decline")
    return result.outcome


# --------------------------------------------------------------------------- polling

def inbox_enabled() -> bool:
    cfg = current_app.config
    return (cfg.get("EMAIL_BACKEND") == "gmail" and cfg.get("REPLY_MODE") == "email"
            and bool(cfg.get("GMAIL_ADDRESS")) and bool(cfg.get("GMAIL_APP_PASSWORD")))


def check_inbox(now: datetime | None = None) -> dict:
    """Read new replies and apply them. Raises EmailError if Gmail can't be read."""
    with _inbox_lock:
        return _check_inbox(now or utcnow())


def _check_inbox(now: datetime) -> dict:
    inbox = current_app.extensions["orchestra"].inbox()
    validity = settings.get_state("INBOX_UIDVALIDITY")
    last = settings.get_state("INBOX_LAST_UID")
    last_uid = int(last) if last.isdigit() else None
    oldest = db.session.scalar(db.select(db.func.min(Invitation.created_at)))
    since = min(oldest or now, now) - timedelta(days=1)
    try:
        validity, highest, messages = inbox.fetch_new(validity, last_uid, since)
    except EmailError as e:
        settings.set_state("INBOX_LAST_ERROR", str(e))
        raise
    stats = {"read": len(messages), "applied": 0, "review": 0, "ignored": 0}
    for m in sorted(messages, key=lambda x: x.received_at):
        item = handle(m, now)
        if item:
            stats[item.state] = stats.get(item.state, 0) + 1
    settings.set_state("INBOX_UIDVALIDITY", validity)
    settings.set_state("INBOX_LAST_UID", highest)
    settings.set_state("INBOX_LAST_CHECK", now.isoformat(timespec="seconds"))
    settings.set_state("INBOX_LAST_ERROR", "")
    return stats
