"""Emailing an update (rehearsal order changed, parking, reminders...) to a concert's players.

Each recipient gets an UpdateDelivery row, so a failed send is retried by the scheduler
(with backoff) and shows on the concert page with a Retry button.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import update as sql_update

from .clock import utcnow
from .emails import EmailError
from .extensions import db
from .models import (
    Concert, ConcertUpdate, Invitation, InvitationStatus as S, Player, UpdateDelivery, instrument_key,
)

log = logging.getLogger(__name__)

AUDIENCES = {"accepted": "Confirmed players", "pending": "Players who haven't answered yet"}
MAX_ATTEMPTS = 6


def _services():
    from flask import current_app
    return current_app.extensions["orchestra"]


def recipients(concert: Concert, audience: set[str], instrument: str = "") -> list[Invitation]:
    """Accepted and/or still-open invitations (only ones whose invitation email went out)."""
    statuses = []
    if "accepted" in audience:
        statuses.append(S.ACCEPTED)
    if "pending" in audience:
        statuses.append(S.PENDING)
    if not statuses:
        return []
    q = (db.select(Invitation).join(Player)
         .where(Invitation.concert_id == concert.id, Invitation.status.in_(statuses),
                Invitation.sent_at.is_not(None))
         .order_by(Invitation.slot_id, Player.priority_rank, Player.id))
    invs = db.session.scalars(q).all()
    if instrument:
        key = instrument_key(instrument)
        invs = [i for i in invs if i.slot.instrument_key == key]
    return invs


def create(concert: Concert, *, subject: str, body: str, audience: set[str], instrument: str = "",
           include_details: bool = True, now: datetime | None = None) -> ConcertUpdate:
    invs = recipients(concert, audience, instrument)
    if not invs:
        raise ValueError("Nobody to send it to.")
    upd = ConcertUpdate(concert_id=concert.id, subject=subject.strip(), body=body.strip(),
                        include_details=include_details, audience=",".join(sorted(audience)),
                        instrument=instrument)
    upd.deliveries = [UpdateDelivery(invitation_id=i.id) for i in invs]
    db.session.add(upd)
    db.session.commit()
    dispatch(upd.id, now)
    return upd


def dispatch(update_id: int, now: datetime | None = None) -> None:
    _services().run_in_background(deliver, update_id, now)


def _claim(d: UpdateDelivery, now: datetime) -> bool:
    res = db.session.execute(
        sql_update(UpdateDelivery)
        .where(UpdateDelivery.id == d.id, UpdateDelivery.sent_at.is_(None),
               UpdateDelivery.attempts == d.attempts, UpdateDelivery.gave_up.is_(False))
        .values(attempts=UpdateDelivery.attempts + 1, last_attempt_at=now)
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    return res.rowcount == 1


def deliver(update_id: int, now: datetime | None = None, only: list[int] | None = None) -> dict[str, int]:
    """Send every unsent copy of an update (or just the delivery ids in `only`)."""
    from .messages import update_message

    mailer = _services().mailer
    stats = {"sent": 0, "failed": 0, "skipped": 0}
    ids = db.session.scalars(
        db.select(UpdateDelivery.id).where(UpdateDelivery.update_id == update_id,
                                           UpdateDelivery.sent_at.is_(None),
                                           UpdateDelivery.gave_up.is_(False))
        .order_by(UpdateDelivery.id)).all()
    for d_id in ids:
        if only is not None and d_id not in only:
            continue
        d = db.session.get(UpdateDelivery, d_id)
        db.session.refresh(d)
        when = now or utcnow()
        if d.invitation.status not in (S.ACCEPTED, S.PENDING):
            d.gave_up, d.last_error = True, "Not sent: they're no longer playing this concert."
            db.session.commit()
            stats["skipped"] += 1
            continue
        if not _claim(d, when):
            stats["skipped"] += 1
            continue
        db.session.refresh(d)
        try:
            mailer.send(update_message(d))
        except EmailError as e:
            stats["failed"] += 1
            d.last_error = str(e)[:2000]
            if e.config:
                d.attempts = max(0, d.attempts - 1)          # our setup, not their address
            elif e.permanent or d.attempts >= MAX_ATTEMPTS:
                d.gave_up = True
            db.session.commit()
            log.warning("update %s to %s failed (attempt %s): %s", update_id, d.invitation.player.email,
                        d.attempts, e)
            continue
        d.sent_at, d.last_error = when, None
        db.session.commit()
        stats["sent"] += 1
    return stats


def retry_failed(now: datetime | None = None) -> dict[str, int]:
    """Scheduler: resend copies that failed, waiting 1, 2, 4... minutes between tries."""
    now = now or utcnow()
    rows = db.session.scalars(
        db.select(UpdateDelivery).where(UpdateDelivery.sent_at.is_(None), UpdateDelivery.gave_up.is_(False))
    ).all()
    due: dict[int, list[int]] = {}
    for d in rows:
        if d.attempts == 0 or d.last_attempt_at is None \
                or now >= d.last_attempt_at + timedelta(minutes=2 ** (d.attempts - 1)):
            due.setdefault(d.update_id, []).append(d.id)
    total = {"sent": 0, "failed": 0, "skipped": 0}
    for update_id, only in due.items():
        for k, v in deliver(update_id, now, only).items():
            total[k] += v
    return total


def retry_now(upd: ConcertUpdate, now: datetime | None = None) -> None:
    """The Retry button: try every unsent copy again, including ones that gave up."""
    for d in upd.deliveries:
        if not d.sent_at and d.invitation.status in (S.ACCEPTED, S.PENDING):
            d.gave_up = False
    db.session.commit()
    dispatch(upd.id, now)
