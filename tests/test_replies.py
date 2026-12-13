from datetime import timedelta

import pytest

from orchestra import invites, replies
from orchestra.emails import EmailError
from orchestra.gmail import InboundEmail
from orchestra.models import InboxItem, Invitation, InvitationStatus as S

from .conftest import T0, add_players


@pytest.fixture
def reply_mode():
    return "email"


class FakeInbox:
    def __init__(self):
        self.queue: list[InboundEmail] = []
        self.fail: EmailError | None = None
        self.calls = []

    def fetch_new(self, uidvalidity, last_uid, since):
        self.calls.append((uidvalidity, last_uid, since))
        if self.fail:
            raise self.fail
        msgs, self.queue = self.queue, []
        top = max([m.uid for m in msgs], default=last_uid or 0)
        return "777", top, msgs


@pytest.fixture
def inbox(app):
    fake = FakeInbox()
    svc = app.extensions["orchestra"]
    svc._inbox_override = fake
    app.config.update(EMAIL_BACKEND="gmail", GMAIL_ADDRESS="pm@gmail.com", GMAIL_APP_PASSWORD="abcdabcdabcdabcd")
    return fake


_uid = [100]


def mail(inv: Invitation, subject=None, text="", from_addr=None, at=T0 + timedelta(hours=1), **headers):
    _uid[0] += 1
    return InboundEmail(
        uid=_uid[0], message_id=f"<m{_uid[0]}@mail.example>",
        from_addr=(from_addr or inv.player.email).lower(),
        subject=subject if subject is not None else f"Re: Test Symphony: Winter Gala [ref:{inv.reply_code}]",
        received_at=at, text=text, headers={k.replace("_", "-"): v for k, v in headers.items()})


def pending(db, concert):
    return db.session.scalars(db.select(Invitation).where(Invitation.concert_id == concert.id,
                                                          Invitation.status == S.PENDING)
                              .order_by(Invitation.id)).all()


def by_rank(db, concert, rank):
    for i in db.session.scalars(db.select(Invitation).where(Invitation.concert_id == concert.id)):
        if i.player.priority_rank == rank:
            return i
    raise AssertionError(rank)


# --------------------------------------------------------------------------- classify

@pytest.mark.parametrize("subject,text,expected", [
    ("ACCEPT: Winter Gala [ref:X]", "", "accept"),
    ("Re: ACCEPT: Winter Gala [ref:X]", "", "accept"),
    ("DECLINE: Winter Gala [ref:X]", "", "decline"),
    ("Re: Winter Gala", "Yes!\n\nOn Tue, Jan 1, 2030 PM wrote:\n> please reply YES or NO", "accept"),
    ("Re: Winter Gala", "Count me in, thanks", "accept"),
    ("Re: Winter Gala", "Sorry, I can't make it that week.", "decline"),
    ("Re: Winter Gala", "No, I'm out of town", "decline"),
    ("Re: Winter Gala", "No problem, I'll be there", "accept"),
    ("Re: Winter Gala", "Unfortunately I have a conflict", "decline"),
    ("Re: Winter Gala", "Can I let you know on Friday?", "unclear"),
    ("Re: Winter Gala", "Yes but sorry I can't do the dress rehearsal", "unclear"),
    ("Re: Winter Gala", "", "unclear"),
    ("Re: Winter Gala", "> Yes quoted only", "unclear"),
    ("Re: Winter Gala", "Not sure yet, let me check", "unclear"),
    ("Re: Winter Gala", "Sure, I'll let you know once I check my calendar", "unclear"),
    ("Re: Winter Gala", "Maybe! I think I'm available", "unclear"),
    ("Re: Winter Gala", "Probably yes", "unclear"),
    ("Re: Winter Gala", "Sure thing, see you there", "accept"),
    ("Re: Winter Gala", "No, maybe next time", "decline"),
    ("Automatic reply: Winter Gala", "I'm away until Monday", "auto_reply"),
])
def test_classify(subject, text, expected):
    m = InboundEmail(uid=1, message_id="<x>", from_addr="a@x.org", subject=subject,
                     received_at=T0, text=text)
    assert replies.classify(m) == expected


def test_classify_auto_submitted_header_and_bounce():
    auto = InboundEmail(1, "<x>", "a@x.org", "Re: Gala", T0, "Yes", {"auto-submitted": "auto-replied"})
    assert replies.classify(auto) == "auto_reply"
    bounce = InboundEmail(2, "<y>", "mailer-daemon@googlemail.com", "Delivery Status Notification", T0, "", {},
                          is_report=True)
    assert replies.classify(bounce) == "bounce"


# --------------------------------------------------------------------------- invitation emails

def test_email_mode_invitation_has_reply_buttons(db, make_concert, mailer, inbox):
    add_players("Viola", 1)
    c = make_concert({"Viola": 1})
    inv = pending(db, c)[0]
    msg = mailer.outbox[0]
    assert f"[ref:{inv.reply_code}]" in msg.subject
    assert msg.tags["ref"] == inv.reply_code
    assert "mailto:pm@gmail.com?subject=ACCEPT" in msg.html
    assert "mailto:pm@gmail.com?subject=DECLINE" in msg.html
    assert "/r/" not in msg.html and "/r/" not in msg.text        # no web links in email mode
    assert "REPLY to this email with YES or NO" in msg.text


# --------------------------------------------------------------------------- applying replies

def test_reply_yes_accepts(db, make_concert, mailer, inbox):
    add_players("Violin", 3)
    c = make_concert({"Violin": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, text="Yes, I'd love to!"))
    stats = replies.check_inbox(now=T0 + timedelta(hours=2))
    assert stats["read"] == 1 and stats["applied"] == 1
    db.session.refresh(inv)
    assert inv.status == S.ACCEPTED and inv.responded_at == T0 + timedelta(hours=1)
    assert mailer.outbox[-1].subject.startswith("Confirmed")


def test_decline_button_reply_cascades_and_acknowledges(db, make_concert, mailer, inbox):
    add_players("Violin", 3)
    c = make_concert({"Violin": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, subject=f"DECLINE: Winter Gala, Mar 1, Violin [ref:{inv.reply_code}]"))
    replies.check_inbox(now=T0 + timedelta(hours=2))
    assert [i.player.priority_rank for i in pending(db, c)] == [2]
    tos = [m.to for m in mailer.outbox]
    assert "violin2@example.com" in tos                                  # next player invited
    ack = [m for m in mailer.outbox if m.to == "violin1@example.com" and "thanks for letting us know" in m.subject]
    assert len(ack) == 1
    assert "ref" not in ack[0].tags      # replying to the thank-you isn't treated as a new answer by Message-ID


def test_reply_in_time_counts_even_if_read_after_deadline(db, make_concert, inbox):
    """Program was closed: the reply arrived before the deadline but is read after it."""
    add_players("Cello", 3)
    c = make_concert({"Cello": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, text="yes", at=T0 + timedelta(days=2, hours=23)))
    invites.tick(now=T0 + timedelta(days=6))            # opened 3 days after the deadline
    db.session.refresh(inv)
    assert inv.status == S.ACCEPTED
    assert pending(db, c) == []


def test_reply_after_deadline_is_expired_and_told(db, make_concert, mailer, inbox):
    add_players("Cello", 3)
    c = make_concert({"Cello": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, text="yes!", at=T0 + timedelta(days=3, hours=1)))
    invites.tick(now=T0 + timedelta(days=4))
    db.session.refresh(inv)
    assert inv.status == S.EXPIRED
    assert [i.player.priority_rank for i in pending(db, c)] == [2]
    assert any("deadline passed" in m.subject for m in mailer.outbox if m.to == "cello1@example.com")


def test_inbox_failure_blocks_expiry(db, make_concert, inbox):
    add_players("Oboe", 2)
    c = make_concert({"Oboe": 1})
    inbox.fail = EmailError("network down")
    r = invites.tick(now=T0 + timedelta(days=5))
    assert "error" in r["inbox"] and r["expired"] == 0
    assert [i.player.priority_rank for i in pending(db, c)] == [1]       # nothing expired
    inbox.fail = None
    invites.tick(now=T0 + timedelta(days=5, minutes=2))
    assert [i.player.priority_rank for i in pending(db, c)] == [2]


def test_unclear_reply_waits_for_you_then_resolve(db, make_concert, inbox):
    add_players("Horn", 2)
    c = make_concert({"Horn": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, text="Can I let you know Friday?"))
    stats = replies.check_inbox(now=T0 + timedelta(hours=2))
    assert stats["review"] == 1
    item = db.session.scalar(db.select(InboxItem))
    assert item.state == "review" and item.decision == "unclear"
    db.session.refresh(inv)
    assert inv.status == S.PENDING
    assert replies.resolve(item, "decline", now=T0 + timedelta(hours=3)) == "declined"
    assert item.state == "resolved"
    assert [i.player.priority_rank for i in pending(db, c)] == [2]


def test_reply_from_other_address_needs_review(db, make_concert, inbox):
    add_players("Horn", 2)
    c = make_concert({"Horn": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, text="yes", from_addr="someone.else@x.org"))
    replies.check_inbox(now=T0 + timedelta(hours=2))
    item = db.session.scalar(db.select(InboxItem))
    assert item.state == "review" and "someone.else@x.org" in item.note
    db.session.refresh(inv)
    assert inv.status == S.PENDING


def test_bounce_moves_to_next_player(db, make_concert, inbox):
    add_players("Tuba", 2)
    c = make_concert({"Tuba": 1})
    inv = pending(db, c)[0]
    bounce = InboundEmail(uid=999, message_id="<bounce1@google>", from_addr="mailer-daemon@googlemail.com",
                          subject="Delivery Status Notification (Failure)", received_at=T0 + timedelta(minutes=5),
                          text=f"Subject: Winter Gala please reply [ref:{inv.reply_code}]", is_report=True)
    inbox.queue.append(bounce)
    replies.check_inbox(now=T0 + timedelta(minutes=10))
    db.session.refresh(inv)
    assert inv.status == S.EXPIRED and "bounced" in inv.last_error
    assert [i.player.priority_rank for i in pending(db, c)] == [2]


def test_out_of_office_is_ignored(db, make_concert, inbox):
    add_players("Tuba", 2)
    c = make_concert({"Tuba": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, subject=f"Automatic reply: Winter Gala [ref:{inv.reply_code}]", text="Away"))
    replies.check_inbox(now=T0 + timedelta(hours=1))
    db.session.refresh(inv)
    assert inv.status == S.PENDING
    assert db.session.scalar(db.select(InboxItem)).state == "ignored"


def test_cancellation_after_accepting_is_flagged(db, make_concert, inbox):
    add_players("Harp", 2)
    c = make_concert({"Harp": 1})
    inv = pending(db, c)[0]
    inbox.queue.append(mail(inv, text="yes"))
    replies.check_inbox(now=T0 + timedelta(hours=2))
    inbox.queue.append(mail(inv, subject=f"Re: Confirmed: Winter Gala [ref:{inv.reply_code}]",
                            text="So sorry, I can't make it after all", at=T0 + timedelta(days=5)))
    replies.check_inbox(now=T0 + timedelta(days=5))
    items = db.session.scalars(db.select(InboxItem).order_by(InboxItem.id)).all()
    assert items[-1].state == "review" and "cancelling" in items[-1].note


def test_same_message_is_processed_once(db, make_concert, inbox):
    add_players("Harp", 3)
    c = make_concert({"Harp": 1})
    inv = pending(db, c)[0]
    m = mail(inv, text="no")
    inbox.queue.append(m)
    replies.check_inbox(now=T0 + timedelta(hours=2))
    inbox.queue.append(m)
    replies.check_inbox(now=T0 + timedelta(hours=3))
    assert db.session.scalar(db.select(db.func.count()).select_from(InboxItem)) == 1
    assert [i.player.priority_rank for i in pending(db, c)] == [2]


def test_inbox_position_is_remembered(db, make_concert, inbox):
    add_players("Harp", 1)
    make_concert({"Harp": 1})
    replies.check_inbox(now=T0)
    from orchestra import settings
    assert settings.get_state("INBOX_UIDVALIDITY") == "777"
    replies.check_inbox(now=T0)
    assert inbox.calls[-1][0] == "777"


def test_unknown_reply_code_is_ignored(db, make_concert, inbox):
    add_players("Harp", 1)
    c = make_concert({"Harp": 1})
    inv = pending(db, c)[0]
    m = mail(inv, text="yes", subject="Re: something [ref:ZZZZZZZZ]")
    inbox.queue.append(m)
    replies.check_inbox(now=T0)
    assert db.session.scalar(db.select(InboxItem)).state == "ignored"
    db.session.refresh(inv)
    assert inv.status == S.PENDING
