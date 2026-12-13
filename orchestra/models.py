from __future__ import annotations

import enum
import secrets
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (
    Boolean, Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String,
    Text, Time, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .clock import utcnow
from .extensions import db


def normalize_instrument(name: str) -> str:
    """Trim and collapse whitespace. Matching is case-insensitive via instrument_key."""
    return " ".join((name or "").split())


def instrument_key(name: str) -> str:
    return normalize_instrument(name).lower()


class InvitationStatus(str, enum.Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    EXPIRED = "expired"


# A player's usual chair. Principal, associate concertmaster and concertmaster have their own pay.
POSITIONS = {"section": "Section", "principal": "Principal", "assoc_cm": "Associate concertmaster",
             "cm": "Concertmaster"}


def parse_position(value) -> str | None:
    """'Principal' -> 'principal', 'ACM' -> 'assoc_cm'... None if it isn't one; '' -> 'section'."""
    s = " ".join(str(value or "").replace(".", " ").replace("-", " ").split()).lower()
    if not s or s in ("section", "sec", "tutti", "none", "no"):
        return "section"
    if s in ("principal", "princ", "prin", "p", "principle"):
        return "principal"
    if s in ("associate concertmaster", "assoc concertmaster", "acm", "assoc cm", "associate cm", "assoc_cm",
             "associate concert master", "assistant concertmaster"):
        return "assoc_cm"
    if s in ("concertmaster", "concert master", "cm", "concertmistress"):
        return "cm"
    return None


class Player(db.Model):
    __tablename__ = "player"
    __table_args__ = (
        # The same person can be on two lists (e.g. violin and viola), but only once per instrument.
        UniqueConstraint("instrument_key", "email", name="uq_player_instrument_email"),
        Index("ix_player_instrument_rank", "instrument_key", "priority_rank"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    instrument: Mapped[str] = mapped_column(String(100))
    instrument_key: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(320))
    priority_rank: Mapped[int] = mapped_column(Integer)
    home_zip: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Inactive players (on leave, retired) stay on file but are never invited.
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Added in 1.6 (nullable so older databases can be upgraded in place)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)   # home street address, for driving miles
    core: Mapped[bool | None] = mapped_column(Boolean, nullable=True)         # core member: section pay is higher
    position: Mapped[str | None] = mapped_column(String(16), nullable=True)   # see POSITIONS; blank = section

    invitations: Mapped[list[Invitation]] = relationship(back_populates="player")

    @property
    def position_label(self) -> str:
        return POSITIONS.get(self.position or "section", "Section")

    def __init__(self, **kw):
        if "instrument" in kw:
            kw["instrument"] = normalize_instrument(kw["instrument"])
            kw["instrument_key"] = kw["instrument"].lower()
        if "email" in kw and kw["email"]:
            kw["email"] = kw["email"].strip().lower()
        kw.setdefault("core", False)
        kw.setdefault("position", "section")
        super().__init__(**kw)

    def set_instrument(self, name: str) -> None:
        self.instrument = normalize_instrument(name)
        self.instrument_key = self.instrument.lower()

    def __repr__(self):
        return f"<Player {self.name} {self.instrument} #{self.priority_rank}>"


class Concert(db.Model):
    __tablename__ = "concert"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    date: Mapped[date] = mapped_column(Date)
    venue_zip: Mapped[str] = mapped_column(String(10))
    repertoire: Mapped[str] = mapped_column(Text, default="")
    base_pay: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0"))
    mileage_rate: Mapped[Decimal] = mapped_column(Numeric(10, 3), default=Decimal("0"))
    mileage_threshold: Mapped[Decimal] = mapped_column(Numeric(10, 1), default=Decimal("0"))
    response_deadline_days: Mapped[int] = mapped_column(Integer, default=3)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Added in 1.1 (nullable so older databases can be upgraded in place)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)          # note at the top of emails
    instrumentation: Mapped[str | None] = mapped_column(String(300), nullable=True)
    venue_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    venue_address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Added in 1.6. base_pay is section pay for players who aren't core members; a blank rate below
    # means the same as base_pay. A draft concert is saved but hasn't invited anyone yet.
    pay_section_core: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    pay_principal: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    pay_assoc_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    pay_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    mileage_max: Mapped[Decimal | None] = mapped_column(Numeric(10, 1), nullable=True)   # blank: no limit
    draft: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    slots: Mapped[list[ConcertSlot]] = relationship(
        back_populates="concert", cascade="all, delete-orphan", order_by="ConcertSlot.id"
    )
    invitations: Mapped[list[Invitation]] = relationship(
        back_populates="concert", cascade="all, delete-orphan"
    )
    pieces: Mapped[list[Piece]] = relationship(
        back_populates="concert", cascade="all, delete-orphan", order_by="Piece.position"
    )
    services: Mapped[list[Service]] = relationship(
        back_populates="concert", cascade="all, delete-orphan",
        order_by="[Service.day, Service.start_time, Service.id]"
    )
    links: Mapped[list[ConcertLink]] = relationship(
        back_populates="concert", cascade="all, delete-orphan", order_by="ConcertLink.position"
    )
    updates: Mapped[list[ConcertUpdate]] = relationship(
        back_populates="concert", cascade="all, delete-orphan", order_by="ConcertUpdate.id.desc()"
    )

    @property
    def rehearsals(self) -> list[Service]:
        return [s for s in self.services if s.kind != "performance"]

    @property
    def performances(self) -> list[Service]:
        return [s for s in self.services if s.kind == "performance"]

    @property
    def schedule_summary(self) -> str:
        """'3 Rehearsals, 1 Performance'"""
        parts = []
        for n, word in ((len(self.rehearsals), "Rehearsal"), (len(self.performances), "Performance")):
            if n:
                parts.append(f"{n} {word}{'s' if n != 1 else ''}")
        return ", ".join(parts)

    @property
    def last_day(self) -> date:
        return max([s.day for s in self.services] + [self.date])

    def __repr__(self):
        return f"<Concert {self.name} {self.date}>"


class Piece(db.Model):
    """One work on the program."""
    __tablename__ = "piece"

    id: Mapped[int] = mapped_column(primary_key=True)
    concert_id: Mapped[int] = mapped_column(ForeignKey("concert.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    composer: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    instrumentation: Mapped[str] = mapped_column(String(300), default="")

    concert: Mapped[Concert] = relationship(back_populates="pieces")

    @property
    def label(self) -> str:
        return ", ".join(x for x in (self.composer, self.title) if x)


SERVICE_KINDS = {"rehearsal": "Rehearsal", "dress": "Dress Rehearsal", "performance": "Performance"}


class Service(db.Model):
    """A rehearsal or performance."""
    __tablename__ = "service"

    id: Mapped[int] = mapped_column(primary_key=True)
    concert_id: Mapped[int] = mapped_column(ForeignKey("concert.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16), default="rehearsal")       # see SERVICE_KINDS
    day: Mapped[date] = mapped_column(Date)
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    end_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    place: Mapped[str] = mapped_column(String(300), default="")             # blank: the concert's venue
    memo: Mapped[str] = mapped_column(Text, default="")

    concert: Mapped[Concert] = relationship(back_populates="services")

    @property
    def kind_label(self) -> str:
        return SERVICE_KINDS.get(self.kind, self.kind.title())


class ConcertLink(db.Model):
    """A document players can open: parts, the handbook, a call sheet..."""
    __tablename__ = "concert_link"

    id: Mapped[int] = mapped_column(primary_key=True)
    concert_id: Mapped[int] = mapped_column(ForeignKey("concert.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(200), default="")
    url: Mapped[str] = mapped_column(String(1000), default="")
    note: Mapped[str] = mapped_column(String(300), default="")

    concert: Mapped[Concert] = relationship(back_populates="links")


class ConcertUpdate(db.Model):
    """A message emailed to the players of a concert after invitations went out."""
    __tablename__ = "concert_update"

    id: Mapped[int] = mapped_column(primary_key=True)
    concert_id: Mapped[int] = mapped_column(ForeignKey("concert.id", ondelete="CASCADE"))
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    include_details: Mapped[bool] = mapped_column(Boolean, default=True)
    audience: Mapped[str] = mapped_column(String(64), default="accepted")   # "accepted", "pending" or both
    instrument: Mapped[str] = mapped_column(String(100), default="")       # blank: every instrument
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    concert: Mapped[Concert] = relationship(back_populates="updates")
    deliveries: Mapped[list[UpdateDelivery]] = relationship(
        back_populates="update", cascade="all, delete-orphan", order_by="UpdateDelivery.id"
    )

    @property
    def sent_count(self) -> int:
        return sum(1 for d in self.deliveries if d.sent_at)

    @property
    def failed(self) -> list[UpdateDelivery]:
        return [d for d in self.deliveries if not d.sent_at and d.last_error]


class UpdateDelivery(db.Model):
    """One player's copy of an update."""
    __tablename__ = "update_delivery"
    __table_args__ = (UniqueConstraint("update_id", "invitation_id", name="uq_update_invitation"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    update_id: Mapped[int] = mapped_column(ForeignKey("concert_update.id", ondelete="CASCADE"))
    invitation_id: Mapped[int] = mapped_column(ForeignKey("invitation.id", ondelete="CASCADE"))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    gave_up: Mapped[bool] = mapped_column(Boolean, default=False)

    update: Mapped[ConcertUpdate] = relationship(back_populates="deliveries")
    invitation: Mapped[Invitation] = relationship()


class ConcertSlot(db.Model):
    __tablename__ = "concert_slot"
    __table_args__ = (UniqueConstraint("concert_id", "instrument_key", name="uq_slot_concert_instrument"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    concert_id: Mapped[int] = mapped_column(ForeignKey("concert.id", ondelete="CASCADE"))
    instrument: Mapped[str] = mapped_column(String(100))
    instrument_key: Mapped[str] = mapped_column(String(100))
    needed_count: Mapped[int] = mapped_column(Integer)
    # Bumped at the start of every fill. The UPDATE takes a row lock on Postgres
    # and the database write lock on SQLite, so two fills of the same slot can
    # never interleave (see invites._lock_slot).
    lock_version: Mapped[int] = mapped_column(Integer, default=0)

    concert: Mapped[Concert] = relationship(back_populates="slots")

    def __init__(self, **kw):
        if "instrument" in kw:
            kw["instrument"] = normalize_instrument(kw["instrument"])
            kw["instrument_key"] = kw["instrument"].lower()
        super().__init__(**kw)


REPLY_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no I/O/0/1


def new_reply_code() -> str:
    return "".join(secrets.choice(REPLY_CODE_ALPHABET) for _ in range(8))


class Invitation(db.Model):
    __tablename__ = "invitation"
    __table_args__ = (
        # A player is invited to a given concert at most once, ever.
        UniqueConstraint("concert_id", "player_id", name="uq_invitation_concert_player"),
        Index("ix_invitation_status_expires", "status", "expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    concert_id: Mapped[int] = mapped_column(ForeignKey("concert.id", ondelete="CASCADE"))
    player_id: Mapped[int] = mapped_column(ForeignKey("player.id", ondelete="CASCADE"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("concert_slot.id", ondelete="CASCADE"))
    status: Mapped[InvitationStatus] = mapped_column(
        Enum(InvitationStatus, native_enum=False, length=16,
             values_callable=lambda e: [m.value for m in e]),
        default=InvitationStatus.PENDING,
    )
    token: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: secrets.token_urlsafe(32))
    # Short code in the email subject ("[ref:K7PQ2MXA]") so email replies can be matched.
    reply_code: Mapped[str | None] = mapped_column(String(16), unique=True, nullable=True, default=new_reply_code)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # sent_at / expires_at stay empty until the email actually goes out, so a
    # player never loses response time to an outage of the email provider.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    send_attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Added in 1.6: this concert's payroll. Blank = the player's usual position, no doubling,
    # cartage if the instrument is on the Settings list.
    position: Mapped[str | None] = mapped_column(String(16), nullable=True)
    doubling: Mapped[int | None] = mapped_column(Integer, nullable=True)      # 2 = doubling, 3 = tripling
    cartage: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    concert: Mapped[Concert] = relationship(back_populates="invitations")
    player: Mapped[Player] = relationship(back_populates="invitations")
    slot: Mapped[ConcertSlot] = relationship()

    @property
    def is_open(self) -> bool:
        return self.status == InvitationStatus.PENDING

    def __repr__(self):
        return f"<Invitation {self.player_id}->{self.concert_id} {self.status.value}>"


class InboxItem(db.Model):
    """One email from the inbox that mentioned an invitation's reply code."""
    __tablename__ = "inbox_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(512), unique=True)
    invitation_id: Mapped[int | None] = mapped_column(ForeignKey("invitation.id", ondelete="SET NULL"), nullable=True)
    from_addr: Mapped[str] = mapped_column(String(320), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(DateTime)
    # what the reply said: accept | decline | unclear | bounce | auto_reply
    decision: Mapped[str] = mapped_column(String(16))
    # applied (done automatically) | review (needs you) | resolved (you handled it) | ignored
    state: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    invitation: Mapped[Invitation | None] = relationship()


class TestEmail(db.Model):
    """Test mode: emails are stored here instead of being sent."""
    __tablename__ = "test_email"
    __test__ = False      # not a pytest test class

    id: Mapped[int] = mapped_column(primary_key=True)
    to: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text)
    html: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DistanceCache(db.Model):
    """Driving miles between two addresses, looked up once (routing.py)."""
    __tablename__ = "distance_cache"
    __table_args__ = (UniqueConstraint("origin", "destination", name="uq_distance_route"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    origin: Mapped[str] = mapped_column(String(400))
    destination: Mapped[str] = mapped_column(String(400))
    miles: Mapped[Decimal | None] = mapped_column(Numeric(10, 1), nullable=True)   # one way; None: not found
    source: Mapped[str] = mapped_column(String(16), default="")                   # google | osm
    error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AppSetting(db.Model):
    """Settings edited in the app (they override environment variables)."""
    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


def ensure_schema() -> None:
    """Add columns that newer versions introduced to an existing database.

    create_all() only creates missing tables; an installed copy upgraded to a
    new version still has its old tables. New columns must be nullable.
    """
    from sqlalchemy import inspect, text

    insp = inspect(db.engine)
    with db.engine.begin() as conn:
        for table in db.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                coltype = col.type.compile(dialect=db.engine.dialect)
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {coltype}'))
                if col.unique:
                    conn.execute(text(f'CREATE UNIQUE INDEX IF NOT EXISTS uq_{table.name}_{col.name} '
                                      f'ON {table.name} ({col.name})'))
        # invitations created before reply codes existed get one now
        if insp.has_table("invitation"):
            rows = conn.execute(text("SELECT id FROM invitation WHERE reply_code IS NULL")).fetchall()
            for (inv_id,) in rows:
                conn.execute(text("UPDATE invitation SET reply_code = :c WHERE id = :i"),
                             {"c": new_reply_code(), "i": inv_id})


def count_by_status(slot: ConcertSlot) -> dict[InvitationStatus, int]:
    rows = db.session.execute(
        db.select(Invitation.status, func.count())
        .where(Invitation.slot_id == slot.id)
        .group_by(Invitation.status)
    ).all()
    counts = {s: 0 for s in InvitationStatus}
    for status, n in rows:
        counts[InvitationStatus(status)] = n
    return counts
