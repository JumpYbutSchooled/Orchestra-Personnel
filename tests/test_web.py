import io
import re
from datetime import date, timedelta

import pytest

from orchestra.extensions import db as _db
from orchestra.models import Concert, Invitation, InvitationStatus as S, Player

from .conftest import VENUE, add_players


def csrf(client, path="/players"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@pytest.fixture
def client(app):
    return app.test_client()


# --------------------------------------------------------------------------- player links

def _one_invite(make_concert, db):
    add_players("Violin", 3)
    c = make_concert({"Violin": 1}, date=date.today() + timedelta(days=30), now=None)
    return c, db.session.scalars(db.select(Invitation)).first()


def test_link_open_shows_confirmation_but_changes_nothing(client, db, make_concert):
    """Mail scanners open links; a GET must never record an answer."""
    _c, inv = _one_invite(make_concert, db)
    for action in ("accept", "decline"):
        r = client.get(f"/r/{inv.token}/{action}")
        assert r.status_code == 200
        assert "Winter Gala" in r.get_data(as_text=True)
    db.session.refresh(inv)
    assert inv.status == S.PENDING
    assert r.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_accept_via_button(client, db, make_concert, mailer):
    _c, inv = _one_invite(make_concert, db)
    r = client.post(f"/r/{inv.token}/accept")
    assert r.status_code == 200 and "You're in" in r.get_data(as_text=True)
    db.session.refresh(inv)
    assert inv.status == S.ACCEPTED
    # reopening the link now says so
    assert "You've accepted" in client.get(f"/r/{inv.token}/decline").get_data(as_text=True)


def test_decline_via_button_invites_next(client, db, make_concert):
    c, inv = _one_invite(make_concert, db)
    r = client.post(f"/r/{inv.token}/decline")
    assert "Thanks for letting us know" in r.get_data(as_text=True)
    pending = db.session.scalars(db.select(Invitation).where(Invitation.status == S.PENDING)).all()
    assert [i.player.priority_rank for i in pending] == [2]


def test_bad_token_404(client):
    assert client.get("/r/not-a-token/accept").status_code == 404
    assert client.post("/r/not-a-token/accept").status_code == 404


# --------------------------------------------------------------------------- admin auth

def test_admin_open_locally_without_password(client):
    assert client.get("/").status_code == 200


def test_admin_requires_password_when_set(app, client):
    app.config["ADMIN_PASSWORD"] = "s3cret"
    r = client.get("/players")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    token = csrf(client, "/login")
    assert "Wrong password" in client.post("/login", data={"password": "nope", "csrf": token},
                                           follow_redirects=True).get_data(as_text=True)
    r = client.post("/login?next=/players", data={"password": "s3cret", "csrf": token})
    assert r.status_code == 302 and r.headers["Location"].endswith("/players")
    assert client.get("/players").status_code == 200


def test_admin_requires_password_when_public(app, client):
    app.config["PUBLIC_BASE_URL"] = "https://orch.example.org"
    app.config["ADMIN_PASSWORD"] = ""
    assert client.get("/").status_code == 302


def test_post_without_csrf_rejected(client):
    r = client.post("/players", data={"name": "X", "instrument": "Violin", "email": "x@x.org"})
    assert r.status_code == 400


@pytest.fixture(autouse=True)
def _local(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"


# --------------------------------------------------------------------------- admin pages

def test_add_edit_delete_player(client, db):
    t = csrf(client)
    client.post("/players", data={"csrf": t, "name": "Ann Lee", "instrument": "Violin",
                                  "email": "Ann@x.org", "home_zip": "30303"})
    client.post("/players", data={"csrf": t, "name": "Bo", "instrument": "violin", "email": "bo@x.org"})
    ps = db.session.scalars(db.select(Player).order_by(Player.priority_rank)).all()
    assert [(p.name, p.priority_rank, p.email) for p in ps] == [("Ann Lee", 1, "ann@x.org"), ("Bo", 2, "bo@x.org")]

    # duplicate email on the same list
    r = client.post("/players", data={"csrf": t, "name": "Dup", "instrument": "Violin", "email": "ann@x.org"},
                    follow_redirects=True)
    assert "already on the Violin list" in r.get_data(as_text=True)

    client.post(f"/players/{ps[1].id}", data={"csrf": t, "name": "Bo Park", "instrument": "Violin",
                                              "email": "bo@x.org", "priority_rank": "1", "home_zip": ""})
    db.session.refresh(ps[1])
    assert (ps[1].name, ps[1].priority_rank, ps[1].active) == ("Bo Park", 1, False)  # checkbox unticked

    client.post(f"/players/{ps[1].id}/delete", data={"csrf": t})
    assert db.session.get(Player, ps[1].id) is None


def test_player_with_history_cannot_be_deleted(client, db, make_concert):
    _c, inv = _one_invite(make_concert, db)
    t = csrf(client)
    r = client.post(f"/players/{inv.player_id}/delete", data={"csrf": t}, follow_redirects=True)
    assert "can't be deleted" in r.get_data(as_text=True).replace("&#39;", "'")
    assert db.session.get(Player, inv.player_id) is not None


def test_csv_upload(client, db):
    t = csrf(client)
    data = {"csrf": t, "file": (io.BytesIO(b"name,instrument,email,priority_rank,home_zip\n"
                                           b"A,Cello,a@x.org,1,30303\nB,Cello,b@x.org,2,30309\n"), "p.csv")}
    r = client.post("/players/import", data=data, content_type="multipart/form-data", follow_redirects=True)
    assert "2 added" in r.get_data(as_text=True)
    assert db.session.scalar(db.select(db.func.count()).select_from(Player)) == 2


def test_create_concert_via_form_and_view_roster(client, db, mailer):
    add_players("Violin", 5)
    add_players("Cello", 2)
    t = csrf(client, "/concerts/new")
    when = (date.today() + timedelta(days=40)).isoformat()
    r = client.post("/concerts/new", data={
        "csrf": t, "name": "Fall Opener", "date": when, "venue_zip": VENUE, "repertoire": "Dvorak 8",
        "base_pay": "$200", "mileage_rate": "0.5", "mileage_threshold": "30", "response_deadline_days": "2",
        "slot_instrument": ["Violin", "Cello", "Tuba", ""], "slot_count": ["3", "2", "1", ""],
    })
    assert r.status_code == 302
    c = db.session.scalar(db.select(Concert))
    assert c.name == "Fall Opener" and c.response_deadline_days == 2
    assert sorted((s.instrument, s.needed_count) for s in c.slots) == [("Cello", 2), ("Tuba", 1), ("Violin", 3)]
    assert len(mailer.outbox) == 5

    page = client.get(r.headers["Location"]).get_data(as_text=True)
    assert "Fall Opener" in page and "Violin Player4" in page          # next in line
    assert "list exhausted" in page                                       # tuba
    frag = client.get(f"/concerts/{c.id}/roster").get_data(as_text=True)
    assert "<html" not in frag and "Violin Player1" in frag
    assert "Fall Opener" in client.get("/").get_data(as_text=True)


def test_create_concert_form_errors(client, db):
    t = csrf(client, "/concerts/new")
    r = client.post("/concerts/new", data={"csrf": t, "name": "", "date": "2001-01-01", "venue_zip": "abc",
                                           "slot_instrument": ["Violin"], "slot_count": ["0"]})
    body = r.get_data(as_text=True)
    assert r.status_code == 400
    assert "Give the concert a name" in body and "in the past" in body and "Venue zip" in body
    assert db.session.scalar(db.select(db.func.count()).select_from(Concert)) == 0


def test_needed_count_cannot_drop_below_held(client, db, make_concert):
    add_players("Violin", 6)
    c = make_concert({"Violin": 3}, date=date.today() + timedelta(days=30), now=None)
    slot = c.slots[0]
    t = csrf(client, f"/concerts/{c.id}")
    r = client.post(f"/concerts/{c.id}/slots/{slot.id}", data={"csrf": t, "needed_count": "1"},
                    follow_redirects=True)
    assert "can't go below 3" in r.get_data(as_text=True).replace("&#39;", "'")
    client.post(f"/concerts/{c.id}/slots/{slot.id}", data={"csrf": t, "needed_count": "5"})
    db.session.expire_all()
    assert db.session.scalar(db.select(db.func.count()).where(Invitation.status == S.PENDING)) == 5
