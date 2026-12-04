from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from flask import current_app, render_template

from . import settings
from .emails import EmailMessage
from .instrumentation import count_for
from .models import Invitation
from .pay import compensation


def _base_url() -> str:
    return current_app.config["PUBLIC_BASE_URL"].rstrip("/")


def reply_address() -> str:
    cfg = current_app.config
    return cfg.get("GMAIL_ADDRESS") or cfg.get("EMAIL_REPLY_TO") or ""


def _mailto(inv: Invitation, accept: bool) -> str:
    c, d = inv.concert, inv.concert.date
    when = f"{d:%b} {d.day}"
    if accept:
        subject = f"ACCEPT: {c.name}, {when}, {inv.slot.instrument} [ref:{inv.reply_code}]"
        body = f"Yes, I'll play {inv.slot.instrument} for {c.name} on {when}."
    else:
        subject = f"DECLINE: {c.name}, {when}, {inv.slot.instrument} [ref:{inv.reply_code}]"
        body = f"Sorry, I can't play {c.name} on {when}."
    body += "\n\n(Just press Send. Please keep the [ref] code in the subject.)"
    return f"mailto:{reply_address()}?subject={quote(subject)}&body={quote(body)}"


def response_links(inv: Invitation) -> dict[str, str]:
    if current_app.config.get("REPLY_MODE") == "web":
        base = _base_url()
        return {
            "accept_url": f"{base}/r/{inv.token}/accept",
            "decline_url": f"{base}/r/{inv.token}/decline",
        }
    return {"accept_url": _mailto(inv, True), "decline_url": _mailto(inv, False)}


def program(concert, instrument: str) -> list[dict]:
    """The pieces, each with whether this instrument plays in it (from the piece's code)."""
    rows = []
    for p in concert.pieces:
        n = count_for(p.instrumentation, instrument)
        rows.append({"piece": p, "playing": n is None or n > 0})
    return rows


def _context(inv: Invitation) -> dict:
    concert = inv.concert
    cfg = current_app.config
    return {
        "inv": inv,
        "player": inv.player,
        "concert": concert,
        "slot": inv.slot,
        "program": program(concert, inv.slot.instrument),
        "contacts": settings.contacts(),
        "venue_line": ", ".join(x for x in (concert.venue_name, concert.venue_address) if x),
        "pay": compensation(concert, inv.player, current_app.extensions["orchestra"].locator),
        "org_name": cfg["ORG_NAME"],
        "signature": cfg.get("SENDER_NAME") or cfg["ORG_NAME"],
        "reply_mode": cfg.get("REPLY_MODE", "email"),
        "reply_address": reply_address(),
        **response_links(inv),
    }


def _when(inv: Invitation) -> str:
    return f"{inv.concert.date:%b} {inv.concert.date.day}"


def invitation_message(inv: Invitation, deadline: datetime) -> EmailMessage:
    """deadline: naive UTC time the reply is due (shown in the configured time zone)."""
    ctx = _context(inv)
    ctx["deadline"] = deadline
    return EmailMessage(
        to=inv.player.email,
        subject=f"{ctx['org_name']}: {inv.concert.name} on {_when(inv)} - {inv.slot.instrument} - "
                f"please reply [ref:{inv.reply_code}]",
        text=render_template("email/invite.txt", **ctx),
        html=render_template("email/invite.html", **ctx),
        # Same key on every retry: if a "failed" send actually went through,
        # Resend drops the duplicate instead of emailing the player twice.
        idempotency_key=f"invite-{inv.token[:40]}",
        tags={"kind": "invite", "concert": str(inv.concert_id), "ref": inv.reply_code or ""},
    )


def invitation_test_copy(concert, player, instrument: str, deadline: datetime, to: str) -> EmailMessage:
    """The invitation `player` would get for `concert` (which may be an unsaved draft), sent to
    `to` instead. No invitation exists: the buttons go nowhere and there's no [ref:]."""
    from types import SimpleNamespace
    inv = SimpleNamespace(concert=concert, player=player, slot=SimpleNamespace(instrument=instrument),
                          reply_code="TEST", token="test", concert_id=getattr(concert, "id", None))
    ctx = _context(inv)
    ctx.update(deadline=deadline, test_copy=True, accept_url="#", decline_url="#")
    return EmailMessage(
        to=to,
        subject=f"[TEST] {ctx['org_name']}: {concert.name} on {_when(inv)} - {instrument} - please reply",
        text=render_template("email/invite.txt", **ctx),
        html=render_template("email/invite.html", **ctx),
        tags={"kind": "invite-test"},
    )


def confirmation_message(inv: Invitation) -> EmailMessage:
    ctx = _context(inv)
    return EmailMessage(
        to=inv.player.email,
        subject=f"Confirmed: {inv.concert.name} on {_when(inv)} [ref:{inv.reply_code}]",
        text=render_template("email/confirmed.txt", **ctx),
        html=render_template("email/confirmed.html", **ctx),
        idempotency_key=f"confirm-{inv.token[:40]}",
        tags={"kind": "confirmation", "concert": str(inv.concert_id), "ref": inv.reply_code or ""},
    )


def _update_subject(upd, inv: Invitation) -> str:
    subject = upd.subject or inv.concert.name
    if not subject.lower().startswith("update"):
        subject = f"Update: {subject}"      # replies.py recognises replies to updates by this
    return subject


def update_test_copy(upd, inv: Invitation, to: str) -> EmailMessage:
    """What `inv`'s player would get, sent to `to` instead. Nothing is recorded, the Yes/No
    buttons go nowhere and there's no [ref:], so a reply to it can't be taken as an answer."""
    ctx = _context(inv)
    ctx.update(update=upd, waiting=inv.status.value == "pending", deadline=inv.expires_at,
               test_copy=True, accept_url="#", decline_url="#")
    return EmailMessage(
        to=to,
        subject=f"[TEST] {_update_subject(upd, inv)}",
        text=render_template("email/update.txt", **ctx),
        html=render_template("email/update.html", **ctx),
        tags={"kind": "update-test", "concert": str(inv.concert_id)},
    )


def update_message(delivery) -> EmailMessage:
    """One player's copy of an update. Players still deciding also get the Yes/No buttons."""
    inv, upd = delivery.invitation, delivery.update
    ctx = _context(inv)
    ctx.update(update=upd, waiting=inv.status.value == "pending", deadline=inv.expires_at)
    subject = _update_subject(upd, inv)
    return EmailMessage(
        to=inv.player.email,
        subject=f"{subject} [ref:{inv.reply_code}]",
        text=render_template("email/update.txt", **ctx),
        html=render_template("email/update.html", **ctx),
        idempotency_key=f"update-{delivery.id}-{inv.token[:24]}",
        # the ref brings replies back to the app: a confirmed player writing that they
        # can't make it any more lands in Inbox for you to see
        tags={"kind": "update", "concert": str(inv.concert_id), "ref": inv.reply_code or ""},
    )


def ack_message(inv: Invitation, kind: str) -> EmailMessage:
    """Short reply to an emailed answer: kind = decline | late."""
    ctx = _context(inv)
    if kind == "late":
        subject = f"Re: {inv.concert.name} on {_when(inv)} - reply deadline passed [ref:{inv.reply_code}]"
    else:
        subject = f"Re: {inv.concert.name} on {_when(inv)} - thanks for letting us know [ref:{inv.reply_code}]"
    return EmailMessage(
        to=inv.player.email, subject=subject,
        text=render_template("email/ack.txt", kind=kind, **ctx),
        idempotency_key=f"ack-{kind}-{inv.token[:40]}",
        tags={"kind": f"ack-{kind}", "concert": str(inv.concert_id)},   # no ref: replies to this aren't answers
    )
