"""Invitation cascade.

Invariant: for every slot, accepted + pending <= needed_count.

Every change to a slot's invitations happens inside one transaction that
starts by locking the slot row (_lock_slot). Two fills of the same slot
therefore run one after the other, and the second one sees the first one's
invitations before it counts open seats.

Emails are sent after the transaction commits, never inside it. An invitation
whose email has not gone out yet is still "pending" (it holds its seat) but
has no deadline; the deadline starts when the email is actually sent.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from flask import current_app
from sqlalchemy import exists, update

from .clock import utcnow
from .emails import EmailError
from .extensions import db
from .models import (
    Concert, ConcertLink, ConcertSlot, Invitation, InvitationStatus as S, Piece, Player, Service,
    count_by_status, instrument_key, normalize_instrument,
)

log = logging.getLogger(__name__)

MAX_SEND_ATTEMPTS = 8          # with backoff 1,2,4..64 min this is ~4 hours of retries


def _services():
    return current_app.extensions["orchestra"]


# --------------------------------------------------------------------------- locking

def _lock_slot(slot_id: int) -> ConcertSlot:
    """Serialize all work on one slot for the rest of the current transaction.

    The UPDATE takes a row lock on Postgres and the database write lock on
    SQLite. Anything read after it is current.
    """
    db.session.execute(
        update(ConcertSlot)
        .where(ConcertSlot.id == slot_id)
        .values(lock_version=ConcertSlot.lock_version + 1)
        .execution_options(synchronize_session=False)
    )
    slot = db.session.get(ConcertSlot, slot_id)
    db.session.refresh(slot)
    return slot


# --------------------------------------------------------------------------- queries

def next_in_line(slot: ConcertSlot, limit: int | None = None) -> list[Player]:
    """Active players for this slot's instrument who have never been invited
    to this concert, best rank first."""
    already = exists().where(
        Invitation.player_id == Player.id, Invitation.concert_id == slot.concert_id
    )
    q = (
        db.select(Player)
        .where(Player.instrument_key == slot.instrument_key, Player.active.is_(True), ~already)
        .order_by(Player.priority_rank, Player.id)
    )
    if limit is not None:
        q = q.limit(limit)
    return list(db.session.scalars(q))


def open_seats(slot: ConcertSlot) -> int:
    c = count_by_status(slot)
    return slot.needed_count - c[S.ACCEPTED] - c[S.PENDING]


# --------------------------------------------------------------------------- filling

def _fill_slot_tx(slot_id: int, today: date) -> list[int]:
    """Invite next-in-line players into any open seats. Commits. Returns new invitation ids."""
    try:
        slot = _lock_slot(slot_id)
        if slot.concert.date < today or slot.concert.draft:      # a draft hasn't been sent yet
            db.session.commit()
            return []
        n = open_seats(slot)
        new: list[Invitation] = []
        if n > 0:
            for player in next_in_line(slot, limit=n):
                inv = Invitation(concert_id=slot.concert_id, player_id=player.id, slot_id=slot.id,
                                 status=S.PENDING)
                db.session.add(inv)
                new.append(inv)
            db.session.flush()
        db.session.commit()
        return [i.id for i in new]
    except Exception:
        db.session.rollback()
        raise


def fill_slots(slot_ids, now: datetime | None = None) -> list[int]:
    """Fill each slot, then send the new invitations. Returns new invitation ids."""
    now = now or utcnow()
    created: list[int] = []
    for sid in slot_ids:
        created += _fill_slot_tx(sid, now.date())
    if created:
        dispatch(created, now)
    return created


def fill_concert(concert: Concert, now: datetime | None = None) -> list[int]:
    return fill_slots([s.id for s in concert.slots], now)


DETAIL_FIELDS = ("message", "instrumentation", "venue_name", "venue_address")


def set_details(concert: Concert, *, pieces=None, services=None, links=None, **fields) -> None:
    """Replace a concert's program, schedule and links (lists of dicts) and text fields.
    Doesn't commit, and never touches slots, pay or invitations."""
    for k in DETAIL_FIELDS:
        if k in fields:
            setattr(concert, k, (fields[k] or "").strip() or None)
    if pieces is not None:
        concert.pieces = [Piece(position=i, composer=p.get("composer", "").strip(),
                                title=p.get("title", "").strip(),
                                instrumentation=p.get("instrumentation", "").strip())
                          for i, p in enumerate(pieces)]
    if services is not None:
        concert.services = [Service(kind=s.get("kind") or "rehearsal", day=s["day"],
                                    start_time=s.get("start_time"), end_time=s.get("end_time"),
                                    place=(s.get("place") or "").strip(), memo=(s.get("memo") or "").strip())
                            for s in services]
    if links is not None:
        concert.links = [ConcertLink(position=i, name=l.get("name", "").strip(), url=l.get("url", "").strip(),
                                     note=l.get("note", "").strip())
                         for i, l in enumerate(links)]


PAY_FIELDS = ("pay_section_core", "pay_principal", "pay_assoc_cm", "pay_cm")


def create_concert(*, name: str, date: date, venue_zip: str, repertoire: str = "",
                   base_pay=0, mileage_rate=0, mileage_threshold=0, mileage_max=None,
                   pay_section_core=None, pay_principal=None, pay_assoc_cm=None, pay_cm=None,
                   send: bool = True,
                   response_deadline_days: int = 3,
                   slots: list[tuple[str, int]] | dict[str, int],
                   pieces=None, services=None, links=None,
                   message: str = "", instrumentation: str = "", venue_name: str = "", venue_address: str = "",
                   now: datetime | None = None) -> Concert:
    """Create a concert and email the top N players per instrument (send=False: save it as a
    draft that invites nobody until send_invitations)."""
    from .geo import normalize_zip

    items = list(slots.items()) if isinstance(slots, dict) else list(slots)
    merged: dict[str, tuple[str, int]] = {}
    for inst, count in items:
        inst = normalize_instrument(inst)
        if not inst:
            continue
        count = int(count)
        if count < 0:
            raise ValueError(f"{inst}: needed count can't be negative")
        key = instrument_key(inst)
        prev = merged.get(key, (inst, 0))
        merged[key] = (prev[0], prev[1] + count)
    if not merged:
        raise ValueError("A concert needs at least one instrument")
    if int(response_deadline_days) < 1:
        raise ValueError("Response deadline must be at least 1 day")

    concert = Concert(
        name=name.strip(), date=date, venue_zip=normalize_zip(venue_zip) or venue_zip.strip(),
        repertoire=repertoire or "", base_pay=base_pay, mileage_rate=mileage_rate,
        mileage_threshold=mileage_threshold, mileage_max=mileage_max or None,
        response_deadline_days=int(response_deadline_days), draft=not send,
        pay_section_core=pay_section_core, pay_principal=pay_principal, pay_assoc_cm=pay_assoc_cm, pay_cm=pay_cm,
    )
    for inst, count in merged.values():
        concert.slots.append(ConcertSlot(instrument=inst, needed_count=count))
    set_details(concert, pieces=pieces or [], services=services or [], links=links or [],
                message=message, instrumentation=instrumentation, venue_name=venue_name,
                venue_address=venue_address)
    db.session.add(concert)
    db.session.commit()
    if send:
        fill_concert(concert, now)
    return concert


def send_invitations(concert: Concert, now: datetime | None = None) -> list[int]:
    """A draft concert goes live: invite the top of each list. Returns the new invitation ids."""
    concert.draft = False
    db.session.commit()
    return fill_concert(concert, now)


# --------------------------------------------------------------------------- responses

@dataclass
class ResponseResult:
    outcome: str              # accepted | declined | expired | already_<status> | not_found
    invitation: Invitation | None = None


def respond(token: str, accept: bool, now: datetime | None = None,
            at: datetime | None = None) -> ResponseResult:
    """Record a player's answer.

    at: when the player answered (an email's arrival time). Defaults to now.
    A reply that arrived before the deadline counts even if it's processed later.
    """
    now = now or utcnow()
    at = at or now
    inv = db.session.scalar(db.select(Invitation).where(Invitation.token == token))
    if inv is None:
        return ResponseResult("not_found")
    refill = False
    try:
        _lock_slot(inv.slot_id)
        db.session.refresh(inv)
        if inv.status != S.PENDING:
            outcome = f"already_{inv.status.value}"
        elif inv.expires_at is not None and at >= inv.expires_at:
            # The scheduler hasn't got to it yet, but the deadline has passed.
            inv.status = S.EXPIRED
            outcome, refill = "expired", True
        elif accept:
            inv.status, inv.responded_at = S.ACCEPTED, at
            outcome = "accepted"
        else:
            inv.status, inv.responded_at = S.DECLINED, at
            outcome, refill = "declined", True
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    if outcome == "accepted":
        _send_confirmation(inv)
    if refill:
        fill_slots([inv.slot_id], now)
    return ResponseResult(outcome, inv)


def _send_confirmation(inv: Invitation) -> None:
    from .messages import confirmation_message
    try:
        _services().mailer.send(confirmation_message(inv))
    except EmailError as e:  # the acceptance stands; the confirmation is a courtesy
        log.warning("confirmation email to %s failed: %s", inv.player.email, e)


def mark_undeliverable(inv_id: int, reason: str, now: datetime | None = None) -> bool:
    """The email bounced: close the invitation and invite the next player."""
    now = now or utcnow()
    inv = db.session.get(Invitation, inv_id)
    if inv is None:
        return False
    try:
        _lock_slot(inv.slot_id)
        db.session.refresh(inv)
        changed = inv.status == S.PENDING
        if changed:
            inv.status = S.EXPIRED
            inv.last_error = reason
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    if changed:
        fill_slots([inv.slot_id], now)
    return changed


# --------------------------------------------------------------------------- expiry

def expire_overdue(now: datetime | None = None) -> list[int]:
    """Expire pending invitations past their deadline and invite the next players.
    Returns the ids of the expired invitations."""
    now = now or utcnow()
    candidates = db.session.execute(
        db.select(Invitation.id, Invitation.slot_id)
        .where(Invitation.status == S.PENDING, Invitation.expires_at.is_not(None),
               Invitation.expires_at <= now)
    ).all()
    expired, slots = [], []
    for inv_id, slot_id in candidates:
        try:
            _lock_slot(slot_id)
            inv = db.session.get(Invitation, inv_id)
            db.session.refresh(inv)
            if inv.status == S.PENDING and inv.expires_at and inv.expires_at <= now:
                inv.status = S.EXPIRED
                expired.append(inv_id)
                slots.append(slot_id)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    if slots:
        fill_slots(dict.fromkeys(slots), now)
    return expired


# --------------------------------------------------------------------------- sending

def dispatch(invitation_ids: list[int], now: datetime | None = None) -> None:
    """Send these invitations now (tests, CLI) or on a background thread (web requests)."""
    services = _services()
    if services.deliver_inline:
        deliver(invitation_ids, now)
    else:
        services.deliver_in_background(invitation_ids)


def _claim(inv: Invitation, now: datetime) -> bool:
    """Mark one send attempt. Only one process can win the claim for a given attempt."""
    res = db.session.execute(
        update(Invitation)
        .where(Invitation.id == inv.id, Invitation.sent_at.is_(None),
               Invitation.status == S.PENDING, Invitation.send_attempts == inv.send_attempts)
        .values(send_attempts=Invitation.send_attempts + 1, last_attempt_at=now)
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    return res.rowcount == 1


def deliver(invitation_ids, now: datetime | None = None) -> dict[str, int]:
    """Email each pending, unsent invitation. Starts its deadline when sent."""
    from .messages import invitation_message

    mailer = _services().mailer
    stats = {"sent": 0, "failed": 0, "skipped": 0}
    refill: list[int] = []
    for inv_id in invitation_ids:
        inv = db.session.get(Invitation, inv_id)
        if inv is None:
            stats["skipped"] += 1
            continue
        db.session.refresh(inv)
        if inv.status != S.PENDING or inv.sent_at is not None or not _claim(inv, now or utcnow()):
            stats["skipped"] += 1
            continue
        db.session.refresh(inv)
        sent = now or utcnow()
        deadline = sent + timedelta(days=inv.concert.response_deadline_days)
        try:
            mailer.send(invitation_message(inv, deadline))
        except EmailError as e:
            stats["failed"] += 1
            inv.last_error = str(e)[:2000]
            if e.config:
                # Our setup, not the player's address: retry forever, don't burn attempts.
                inv.send_attempts = max(0, inv.send_attempts - 1)
                inv.last_attempt_at = sent
            elif e.permanent or inv.send_attempts >= MAX_SEND_ATTEMPTS:
                # Give the seat to the next player rather than hold it forever.
                _lock_slot(inv.slot_id)
                db.session.refresh(inv)
                if inv.status == S.PENDING and inv.sent_at is None:
                    inv.status = S.EXPIRED
                    refill.append(inv.slot_id)
            db.session.commit()
            log.warning("invitation %s to %s failed (attempt %s): %s",
                        inv.id, inv.player.email, inv.send_attempts, e)
            continue
        inv.sent_at = sent
        inv.expires_at = deadline
        inv.last_error = None
        db.session.commit()
        stats["sent"] += 1
    if refill:
        fill_slots(dict.fromkeys(refill), now)
    return stats


def retry_unsent(now: datetime | None = None) -> dict[str, int]:
    """Retry invitations whose email failed earlier, with exponential backoff."""
    now = now or utcnow()
    rows = db.session.scalars(
        db.select(Invitation).where(Invitation.status == S.PENDING, Invitation.sent_at.is_(None))
        .order_by(Invitation.id)
    ).all()
    due = []
    for inv in rows:
        if inv.send_attempts == 0 or inv.last_attempt_at is None:
            due.append(inv.id)
        elif now >= inv.last_attempt_at + timedelta(minutes=2 ** (inv.send_attempts - 1)):
            due.append(inv.id)
    return deliver(due, now) if due else {"sent": 0, "failed": 0, "skipped": 0}


# --------------------------------------------------------------------------- scheduler tick

def tick(now: datetime | None = None) -> dict:
    """One scheduler pass: retry failed sends, expire overdue invitations, and
    top up any upcoming concert with open seats (e.g. after new players were added)."""
    from . import replies

    now = now or utcnow()
    result: dict = {}
    inbox_ok = True
    if replies.inbox_enabled():
        # Replies first: an answer that arrived before its deadline must win
        # over the expiry below, even if the program was closed for a while.
        try:
            result["inbox"] = replies.check_inbox(now)
        except EmailError as e:
            inbox_ok = False
            result["inbox"] = {"error": str(e)}
            log.warning("couldn't read the inbox, so nothing is expired this round: %s", e)
    result["retried"] = retry_unsent(now)
    from . import updates
    result["updates"] = updates.retry_failed(now)
    result["expired"] = len(expire_overdue(now)) if inbox_ok else 0
    slot_ids = db.session.scalars(
        db.select(ConcertSlot.id).join(Concert).where(Concert.date >= now.date(), Concert.draft.isnot(True))
        .order_by(ConcertSlot.id)
    ).all()
    result["invited"] = len(fill_slots(slot_ids, now))
    return result
