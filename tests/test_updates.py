"""Emailing an update to a concert's players."""
import html
from datetime import timedelta

import pytest

from orchestra import invites, replies, updates
from orchestra.emails import EmailError
from orchestra.models import ConcertUpdate, InboxItem, InvitationStatus as S, UpdateDelivery

from .conftest import T0, add_players
from .test_replies import inbox, mail, pending  # noqa: F401  (inbox is a fixture)
from .test_web import csrf


def _setup(db, make_concert):
    add_players("Violin", 4)
    add_players("Cello", 2)
    c = make_concert({"Violin": 2, "Cello": 1})
    vio = [i for i in pending(db, c) if i.slot.instrument == "Violin"]
    invites.respond(vio[0].token, accept=True, now=T0 + timedelta(hours=1))   # Violin Player1 confirmed
    return c


def test_update_goes_to_confirmed_players_with_details(db, make_concert, mailer):
    c = _setup(db, make_concert)
    before = len(mailer.outbox)
    upd = updates.create(c, subject="Rehearsal order", body="We'll start with the Brahms.\nSee you there!",
                         audience={"accepted"})
    new = mailer.outbox[before:]
    assert [m.to for m in new] == ["violin1@example.com"]
    m = new[0]
    assert m.subject.startswith("Update: Rehearsal order [ref:")
    assert "We'll start with the Brahms." in html.unescape(m.html) and "See you there!" in m.text
    assert "Beethoven 7" in m.text                         # details included
    assert "Yes, I'll play" not in html.unescape(m.html)   # already confirmed: no buttons
    assert upd.sent_count == 1 and not upd.failed


def test_players_still_deciding_get_buttons(db, make_concert, mailer):
    c = _setup(db, make_concert)
    before = len(mailer.outbox)
    updates.create(c, subject="", body="Parking has moved to the north lot.", audience={"pending"},
                   include_details=False)
    new = {m.to: m for m in mailer.outbox[before:]}
    assert set(new) == {"violin2@example.com", "cello1@example.com"}
    m = new["cello1@example.com"]
    assert "Yes, I'll play" in html.unescape(m.html) and "still waiting for your answer" in m.text
    assert "Beethoven 7" not in m.text                     # details left out
    assert m.subject.startswith("Update: Winter Gala")


def test_instrument_filter_and_nobody(db, make_concert, mailer):
    c = _setup(db, make_concert)
    assert [i.player.name for i in updates.recipients(c, {"accepted", "pending"}, "Cello")] == ["Cello Player1"]
    with pytest.raises(ValueError):
        updates.create(c, subject="x", body="y", audience={"accepted"}, instrument="Cello")


def test_failed_copy_is_retried_and_can_be_retried_by_hand(db, make_concert, mailer):
    c = _setup(db, make_concert)
    mailer.fail_next.append(EmailError("Gmail is down"))
    upd = updates.create(c, subject="x", body="y", audience={"accepted", "pending"})
    db.session.refresh(upd)
    assert upd.sent_count == 2 and len(upd.failed) == 1
    # the scheduler tries again after the backoff
    later = upd.failed[0].last_attempt_at + timedelta(minutes=2)
    assert updates.retry_failed(later)["sent"] == 1
    db.session.refresh(upd)
    assert upd.sent_count == 3 and not upd.failed
    # a bad address gives up straight away; Retry tries it once more
    upd2 = None
    mailer.fail_next.append(EmailError("Gmail refused the address", permanent=True))
    upd2 = updates.create(c, subject="x2", body="y", audience={"accepted"})
    d = db.session.scalar(db.select(UpdateDelivery).where(UpdateDelivery.update_id == upd2.id))
    assert d.gave_up and updates.retry_failed(T0 + timedelta(days=30))["sent"] == 0
    updates.retry_now(upd2)
    db.session.refresh(d)
    assert d.sent_at is not None


def test_reply_to_update_from_confirmed_player(db, make_concert, inbox):  # noqa: F811
    c = _setup(db, make_concert)
    inv = next(i for i in c.invitations if i.status == S.ACCEPTED)
    at = T0 + timedelta(days=2)
    inbox.queue.append(mail(inv, subject=f"Re: Update: Rehearsal order [ref:{inv.reply_code}]",
                            text="Thanks, see you then!", at=at))
    inbox.queue.append(mail(inv, subject=f"Re: Update: Rehearsal order [ref:{inv.reply_code}]",
                            text="Sorry, I can't make it anymore", at=at))
    replies.check_inbox(now=at)
    items = db.session.scalars(db.select(InboxItem).order_by(InboxItem.id)).all()
    assert items[0].state == "ignored" and "replied to an update" in items[0].note
    assert items[1].state == "review" and "cancelling" in items[1].note
    assert inv.status == S.ACCEPTED


def test_update_page(app, db, make_concert, mailer):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    client = app.test_client()
    c = _setup(db, make_concert)
    page = client.get(f"/concerts/{c.id}/update").get_data(as_text=True)
    assert "Email an update" in page and "Confirmed players" in page
    r = client.post(f"/concerts/{c.id}/update", data={
        "csrf": csrf(client, f"/concerts/{c.id}/update"), "subject": "Update: Parking",
        "body": "Use the north lot.", "audience": ["accepted", "pending"], "instrument": "",
        "include_details": "1"})
    assert r.status_code == 302
    upd = db.session.scalar(db.select(ConcertUpdate))
    assert len(upd.deliveries) == 3 and upd.sent_count == 3
    page = client.get(f"/concerts/{c.id}").get_data(as_text=True)
    assert "Updates sent" in page and "Update: Parking" in page and "3/3 sent" in page
    r = client.post(f"/concerts/{c.id}/update", data={
        "csrf": csrf(client, f"/concerts/{c.id}/update"), "subject": "", "body": "", "audience": []})
    assert r.status_code == 400 and "Write the message" in r.get_data(as_text=True)


def test_send_me_a_test_copy(app, db, make_concert, mailer):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    client = app.test_client()
    c = _setup(db, make_concert)
    before = len(mailer.outbox)
    data = {"csrf": csrf(client, f"/concerts/{c.id}/update"), "subject": "Update: Parking",
            "body": "Use the north lot.", "audience": ["accepted", "pending"], "instrument": "",
            "include_details": "1", "test_to": "Me@Example.org", "action": "test"}
    r = client.post(f"/concerts/{c.id}/update", data=data)
    page = html.unescape(r.get_data(as_text=True))
    assert r.status_code == 200 and "Test copy sent to me@example.org" in page
    assert "Use the north lot." in page                      # the form keeps what was typed
    new = mailer.outbox[before:]
    assert len(new) == 1 and new[0].to == "me@example.org"
    m = new[0]
    assert m.subject == "[TEST] Update: Parking" and "[ref:" not in m.subject and "ref" not in m.tags
    body = html.unescape(m.html)
    assert "Test copy." in body and "Use the north lot." in body
    assert "Yes, I'll play" in body and 'href="#"' in body   # a player still deciding, buttons inert
    assert "mailto:" not in body.split("Contacts")[0] and "/r/" not in body
    assert db.session.scalar(db.select(db.func.count()).select_from(ConcertUpdate)) == 0   # nothing recorded

    # then the real thing still works from the same page
    data["action"] = "send"
    assert client.post(f"/concerts/{c.id}/update", data=data).status_code == 302
    assert len(mailer.outbox) == before + 1 + 3


def test_test_copy_needs_an_address_and_reports_failures(app, db, make_concert, mailer):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    client = app.test_client()
    c = _setup(db, make_concert)
    data = {"csrf": csrf(client, f"/concerts/{c.id}/update"), "subject": "", "body": "Hi",
            "audience": ["accepted"], "test_to": "", "action": "test"}
    r = client.post(f"/concerts/{c.id}/update", data=data)
    assert r.status_code == 400 and "address to send the test copy to" in r.get_data(as_text=True)
    mailer.fail_next.append(EmailError("Gmail said no"))
    data["test_to"] = "me@example.org"
    r = client.post(f"/concerts/{c.id}/update", data=data)
    assert r.status_code == 502 and "Gmail said no" in r.get_data(as_text=True)


def test_test_copy_is_kept_in_test_mode(app, db, make_concert):
    from orchestra.emails import TestModeBackend
    from orchestra.models import TestEmail
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    client = app.test_client()
    c = _setup(db, make_concert)
    app.extensions["orchestra"]._mailer_override = TestModeBackend()
    r = client.post(f"/concerts/{c.id}/update", data={
        "csrf": csrf(client, f"/concerts/{c.id}/update"), "subject": "", "body": "Dress is all black.",
        "audience": ["accepted"], "test_to": "me@example.org", "action": "test"})
    assert r.status_code == 200
    db.session.expire_all()
    row = db.session.scalar(db.select(TestEmail).where(TestEmail.to == "me@example.org"))
    assert row is not None and row.subject.startswith("[TEST]") and "Dress is all black." in row.html
