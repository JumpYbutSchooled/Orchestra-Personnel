import re
from datetime import date, timedelta

import pytest

from orchestra import invites, settings
from orchestra.emails import EmailError, MisconfiguredBackend
from orchestra.models import AppSetting, Invitation, InvitationStatus as S, TestEmail

from .conftest import T0, add_players


@pytest.fixture(autouse=True)
def _local(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"


def csrf(client, path):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).get_data(as_text=True)).group(1)


def test_desktop_gate(app):
    app.config["DESKTOP_KEY"] = "launch-secret"
    client = app.test_client()
    assert client.get("/").status_code == 403
    assert client.get("/players").status_code == 403
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/?key=wrong").status_code == 403
    r = client.get("/?key=launch-secret")
    assert r.status_code == 302
    assert client.get("/players").status_code == 200        # the session remembers
    other = app.test_client()                               # another program on the PC
    assert other.get("/players").status_code == 403


def test_settings_page_saves_and_encrypts_password(app, db):
    app.config["EMAIL_BACKEND_INSTANCE"] = None
    app.extensions["orchestra"]._mailer_override = None
    client = app.test_client()
    t = csrf(client, "/settings")
    r = client.post("/settings", data={
        "csrf": t, "ORG_NAME": "Metro Symphony", "SENDER_NAME": "Jane Doe", "TIMEZONE": "America/Chicago",
        "ROAD_FACTOR": "1.3", "EMAIL_BACKEND": "gmail", "GMAIL_ADDRESS": "PM@gmail.com",
        "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop"}, follow_redirects=True)
    assert "Settings saved" in r.get_data(as_text=True)
    assert app.config["ORG_NAME"] == "Metro Symphony" and app.config["GMAIL_ADDRESS"] == "pm@gmail.com"
    assert app.config["GMAIL_APP_PASSWORD"] == "abcdefghijklmnop"
    stored = db.session.get(AppSetting, "GMAIL_APP_PASSWORD").value
    assert "abcdefghijklmnop" not in stored                 # encrypted at rest
    assert app.extensions["orchestra"].locator.road_factor == 1.3
    from orchestra.gmail import GmailBackend
    assert isinstance(app.extensions["orchestra"].mailer, GmailBackend)

    # blank password keeps the saved one
    client.post("/settings", data={"csrf": t, "ORG_NAME": "Metro Symphony", "TIMEZONE": "America/Chicago",
                                   "ROAD_FACTOR": "1.3", "EMAIL_BACKEND": "gmail",
                                   "GMAIL_ADDRESS": "pm@gmail.com", "GMAIL_APP_PASSWORD": ""})
    assert app.config["GMAIL_APP_PASSWORD"] == "abcdefghijklmnop"

    # a normal password is rejected with a helpful message
    r = client.post("/settings", data={"csrf": t, "ORG_NAME": "x", "TIMEZONE": "America/Chicago",
                                       "ROAD_FACTOR": "1.2", "EMAIL_BACKEND": "gmail",
                                       "GMAIL_ADDRESS": "pm@gmail.com", "GMAIL_APP_PASSWORD": "hunter2!"},
                    follow_redirects=True)
    assert "16 letters" in r.get_data(as_text=True)


def test_settings_survive_restart(app, db, tmp_path):
    settings.save(app, {"ORG_NAME": "Saved Name", "GMAIL_APP_PASSWORD": "abcdabcdabcdabcd"})
    from orchestra import create_app
    app2 = create_app({"SQLALCHEMY_DATABASE_URI": app.config["SQLALCHEMY_DATABASE_URI"], "TESTING": True})
    assert app2.config["ORG_NAME"] == "Saved Name"
    assert app2.config["GMAIL_APP_PASSWORD"] == "abcdabcdabcdabcd"


def test_unconfigured_gmail_blocks_concert_creation(app, db):
    app.extensions["orchestra"]._mailer_override = None
    app.config.update(EMAIL_BACKEND="gmail", GMAIL_ADDRESS="", GMAIL_APP_PASSWORD="")
    app.extensions["orchestra"].reset_mailer()
    assert isinstance(app.extensions["orchestra"].mailer, MisconfiguredBackend)
    add_players("Violin", 2)
    client = app.test_client()
    page = client.get("/").get_data(as_text=True)
    assert "Emails can't be sent yet" in page
    t = csrf(client, "/concerts/new")
    r = client.post("/concerts/new", data={
        "csrf": t, "name": "X", "date": (date.today() + timedelta(days=9)).isoformat(), "venue_zip": "30000",
        "base_pay": "100", "slot_instrument": ["Violin"], "slot_count": ["1"]})
    assert r.status_code == 400 and "Set up Gmail" in r.get_data(as_text=True)
    assert db.session.scalar(db.select(db.func.count()).select_from(Invitation)) == 0


def test_setup_errors_never_give_the_seat_away(db, make_concert, mailer):
    add_players("Viola", 3)
    mailer.fail_next = [EmailError("bad password", config=True)] * 30
    c = make_concert({"Viola": 1})
    t = T0
    for _ in range(20):
        t += timedelta(hours=1)
        invites.retry_unsent(now=t)
    invs = db.session.scalars(db.select(Invitation)).all()
    assert [(i.player.priority_rank, i.status) for i in invs] == [(1, S.PENDING)]
    assert invs[0].sent_at is None and "bad password" in invs[0].last_error
    mailer.fail_next = []
    invites.retry_unsent(now=t + timedelta(hours=1))
    db.session.refresh(invs[0])
    assert invs[0].sent_at is not None


def test_test_mode_stores_emails_and_manual_marking(app, db):
    app.extensions["orchestra"]._mailer_override = None
    app.config["EMAIL_BACKEND"] = "test"
    app.extensions["orchestra"].reset_mailer()
    add_players("Cello", 3)
    c = invites.create_concert(name="Trial", date=date.today() + timedelta(days=10), venue_zip="30000",
                               base_pay=100, slots={"Cello": 1})
    rows = db.session.scalars(db.select(TestEmail)).all()
    assert len(rows) == 1 and rows[0].to == "cello1@example.com"
    client = app.test_client()
    assert "cello1@example.com" in client.get("/test-emails").get_data(as_text=True)

    inv = db.session.scalar(db.select(Invitation))
    t = csrf(client, f"/concerts/{c.id}")
    r = client.post(f"/invitations/{inv.id}/mark", data={"csrf": t, "action": "decline"}, follow_redirects=True)
    assert "marked as declined" in r.get_data(as_text=True)
    assert len(db.session.scalars(db.select(TestEmail)).all()) == 2        # next cellist invited


def test_schema_upgrade_adds_missing_columns(app, db):
    from sqlalchemy import inspect, text
    with db.engine.begin() as conn:
        conn.execute(text("CREATE TABLE legacy_probe (id INTEGER PRIMARY KEY)"))
    # simulate an old database: drop reply_code by rebuilding the table without it
    add_players("Oboe", 1)
    invites.create_concert(name="Old", date=date.today() + timedelta(days=5), venue_zip="30000",
                           slots={"Oboe": 1})
    with db.engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        cols = [c["name"] for c in inspect(db.engine).get_columns("invitation") if c["name"] != "reply_code"]
        conn.execute(text(f"CREATE TABLE inv_old AS SELECT {', '.join(cols)} FROM invitation"))
        conn.execute(text("DROP TABLE invitation"))
        conn.execute(text("ALTER TABLE inv_old RENAME TO invitation"))
    db.session.remove()
    from orchestra.models import ensure_schema
    ensure_schema()
    names = {c["name"] for c in inspect(db.engine).get_columns("invitation")}
    assert "reply_code" in names
    code = db.session.execute(text("SELECT reply_code FROM invitation")).scalar()
    assert code and len(code) == 8
