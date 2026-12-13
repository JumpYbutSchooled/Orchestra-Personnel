"""Deleting a concert, and the concert page saying when replies were last read."""
from datetime import timedelta

import pytest

from orchestra import invites, replies, settings, updates
from orchestra.models import (
    Concert, ConcertSlot, ConcertUpdate, InboxItem, Invitation, Piece, Player, UpdateDelivery,
)

from .conftest import T0, add_players
from .test_replies import FakeInbox, mail
from .test_web import csrf


@pytest.fixture
def reply_mode():
    return "email"


@pytest.fixture
def client(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"     # local: no admin login
    return app.test_client()


@pytest.fixture
def inbox(app):
    fake = FakeInbox()
    app.extensions["orchestra"]._inbox_override = fake
    app.config.update(EMAIL_BACKEND="gmail", GMAIL_ADDRESS="pm@gmail.com", GMAIL_APP_PASSWORD="abcdabcdabcdabcd")
    return fake


def test_delete_asks_first_then_removes_everything(app, db, client, make_concert, inbox):
    add_players("Violin", 4)
    c = make_concert({"Violin": 2})
    other = make_concert({"Violin": 1}, name="Spring")
    db.session.add(Piece(concert_id=c.id, position=1, composer="Brahms", title="Symphony 2"))
    db.session.commit()
    first, second = sorted(c.invitations, key=lambda i: i.player.priority_rank)
    invites.respond(first.token, accept=True, now=T0 + timedelta(minutes=5))
    updates.create(c, subject="Update: parking", body="Lot B", audience={"accepted", "pending"}, now=T0)
    inbox.queue.append(mail(second, text="Not sure yet, let me check"))      # unclear: waits in Inbox
    replies.check_inbox(T0 + timedelta(hours=1))
    assert db.session.scalar(db.select(db.func.count()).select_from(InboxItem)) == 1

    html = client.get(f"/concerts/{c.id}/delete").get_data(as_text=True)
    assert "Delete Winter Gala?" in html and "1</b> player has accepted" in html and "1</b> is still deciding" in html
    assert db.session.get(Concert, c.id) is not None            # looking at the page deletes nothing

    r = client.post(f"/concerts/{c.id}/delete", data={"csrf": csrf(client, f"/concerts/{c.id}")},
                    follow_redirects=True)
    assert "Deleted Winter Gala." in r.get_data(as_text=True)
    db.session.expire_all()
    assert db.session.get(Concert, c.id) is None
    count = lambda model: db.session.scalar(db.select(db.func.count()).select_from(model))  # noqa: E731
    assert count(Invitation) == len(other.invitations) == 1
    assert count(ConcertSlot) == 1 and count(Piece) == 0
    assert count(ConcertUpdate) == 0 and count(UpdateDelivery) == 0
    assert count(Player) == 4
    item = db.session.scalar(db.select(InboxItem))
    assert item.invitation_id is None                           # the Inbox entry stays, unlinked

    # A late reply to the deleted concert is ignored, and the other concert carries on.
    inbox.queue.append(mail(second, text="Yes!", at=T0 + timedelta(hours=2)))
    assert replies.check_inbox(T0 + timedelta(hours=2))["ignored"] == 1
    assert invites.tick(T0 + timedelta(hours=3))["invited"] == 0


def test_delete_needs_the_csrf_token(app, db, client, make_concert):
    add_players("Violin", 1)
    c = make_concert({"Violin": 1})
    client.get("/concerts")
    assert client.post(f"/concerts/{c.id}/delete").status_code in (400, 403)
    assert db.session.get(Concert, c.id) is not None


def test_concert_page_says_replies_are_read_automatically(app, db, client, make_concert, inbox):
    add_players("Violin", 1)
    c = make_concert({"Violin": 1})
    assert "Replies checked not yet" in client.get(f"/concerts/{c.id}/roster").get_data(as_text=True)
    replies.check_inbox()
    html = client.get(f"/concerts/{c.id}").get_data(as_text=True)
    assert "Replies checked just now · automatically every 30 seconds" in html
    assert 'href="/concerts/%d/delete"' % c.id in html
    settings.set_state("INBOX_LAST_ERROR", "Gmail rejected the app password")
    assert "Couldn't read Gmail for replies" in client.get(f"/concerts/{c.id}/roster").get_data(as_text=True)


def test_replies_are_read_every_30_seconds_by_default(app):
    from orchestra import config
    assert config.from_env()["SCHEDULER_INTERVAL_SECONDS"] == 30
