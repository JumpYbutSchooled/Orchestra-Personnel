"""Instrumentation codes, and concert details (program, schedule, links, contacts) in emails."""
import html
from datetime import date, timedelta

import pytest

from orchestra import instrumentation as instr, settings
from orchestra.models import Concert, Invitation

from .conftest import VENUE, add_players
from .test_web import csrf


# --------------------------------------------------------------------------- codes

@pytest.mark.parametrize("code, expected", [
    ("2 2 2 2 - 4 3 3 1 - timp+2, piano, strings 10 8 6 6 5",
     {"Flute": 2, "Oboe": 2, "Clarinet": 2, "Bassoon": 2, "Horn": 4, "Trumpet": 3, "Trombone": 3, "Tuba": 1,
      "Timpani": 1, "Percussion": 2, "Piano": 1, "Violin 1": 10, "Violin 2": 8, "Viola": 6, "Cello": 6, "Bass": 5}),
    ("3[1.2.pic] 2 2 3[1.2.cbn] — 4 3[1.2.picc.tpt] 2[1.btbn] 1 — 4 perc — str 10.8.6.5.4",
     {"Flute": 3, "Oboe": 2, "Clarinet": 2, "Bassoon": 3, "Horn": 4, "Trumpet": 3, "Trombone": 2, "Tuba": 1,
      "Percussion": 4, "Violin 1": 10, "Violin 2": 8, "Viola": 6, "Cello": 5, "Bass": 4}),
    ("2222-4231-timp-hp-str 10-8-6-6-5",
     {"Flute": 2, "Oboe": 2, "Clarinet": 2, "Bassoon": 2, "Horn": 4, "Trumpet": 2, "Trombone": 3, "Tuba": 1,
      "Timpani": 1, "Harp": 1, "Violin 1": 10, "Violin 2": 8, "Viola": 6, "Cello": 6, "Bass": 5}),
    ("(1 1 2 1 - 2 2 0 0 - tmp + 1, cel)",
     {"Flute": 1, "Oboe": 1, "Clarinet": 2, "Bassoon": 1, "Horn": 2, "Trumpet": 2, "Trombone": 0, "Tuba": 0,
      "Timpani": 1, "Percussion": 1, "Celesta": 1}),
])
def test_parse_codes(code, expected):
    p = instr.parse(code)
    assert p.counts == expected and not p.warnings


def test_unsized_strings_and_unknown_names():
    p = instr.parse("2 2 2 2 - 4 2 3 0 - tmp+3, glockenspiel - str")
    assert p.strings_unsized and p.counts["Percussion"] == 3
    assert p.counts["Glockenspiel"] == 1 and "Glockenspiel" in p.warnings[0]


def test_merge_takes_the_most_any_piece_needs():
    m = instr.merge(["2 2 2 2 - 2 2 0 0 - str 8 6 4 4 2", "3 2 2 3 - 4 3 3 1 - timp+2 - str"])
    assert m.counts["Flute"] == 3 and m.counts["Horn"] == 4 and m.counts["Violin 1"] == 8
    assert m.counts["Percussion"] == 2 and not m.strings_unsized


def test_slots_use_the_names_on_the_player_list():
    p = instr.parse("1 1 1 1 - 4 0 0 0 - str 10 8 6 6 5")
    slots = dict(instr.to_slots(p, ["French Horn", "Violin", "Double Bass", "Flute"]))
    assert slots["French Horn"] == 4 and slots["Violin"] == 18 and slots["Double Bass"] == 5
    assert slots["Viola"] == 6 and "Trumpet" not in slots
    # separate 1st/2nd violin lists are kept apart
    slots = dict(instr.to_slots(p, ["Violin I", "Violin II"]))
    assert slots["Violin I"] == 10 and slots["Violin II"] == 8


def test_count_for_a_players_instrument():
    code = "3 2 2 3 — 4 2 3 0 — tmp+3 — str"
    assert instr.count_for(code, "Tuba") == 0
    assert instr.count_for(code, "French Horn") == 4
    assert instr.count_for(code, "Violin") is None            # strings not sized: can't tell
    assert instr.count_for("", "Tuba") is None


# --------------------------------------------------------------------------- form + emails

@pytest.fixture
def client(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"     # local: no admin login
    return app.test_client()


def _form(t, day, **extra):
    data = {
        "csrf": t, "name": "Subscription 3", "venue_zip": VENUE,
        "message": "We'll rehearse movements 1 & 2 first.",
        "venue_name": "Lucas Hall", "venue_address": "1 Main Street, Springfield",
        "piece_composer": ["Thomas", "Beethoven"], "piece_title": ["Aureole", "Symphony No. 9"],
        "piece_code": ["2 2 2 2 - 4 3 2 1 - 4 perc - str 6 5 4 3 2", "2 2 2 2 - 4 2 3 0 - tmp+3 - str 8 6 5 4 3"],
        "svc_kind": ["rehearsal", "rehearsal", "performance", "rehearsal"],
        "svc_day": [day(0), day(1), day(2), ""],
        "svc_start": ["19:00", "10:00", "19:35", ""], "svc_end": ["21:30", "12:30", "22:05", ""],
        "svc_place": ["", "Rehearsal Hall B", "", ""],
        "svc_memo": ["With chorus; Mvt. 4", "", "Concert order", ""],
        "link_name": ["Parts", ""], "link_url": ["drive.example.com/parts", ""], "link_note": ["All parts are bowed", ""],
        "instrumentation": "", "base_pay": "300", "response_deadline_days": "3",
    }
    data.update(extra)
    return data


def test_create_concert_with_details_and_codes(client, db, mailer):
    add_players("Tuba", 2)
    add_players("French Horn", 5)
    settings.save_contacts([{"name": "Pat Example", "role": "Personnel Manager",
                             "email": "pat@example.org", "phone": "+1 555 0100"}])
    start = date.today() + timedelta(days=30)
    day = lambda n: (start + timedelta(days=n)).isoformat()      # noqa: E731
    r = client.post("/concerts/new", data=_form(csrf(client, "/concerts/new"), day))
    assert r.status_code == 302, r.get_data(as_text=True)
    c = db.session.scalar(db.select(Concert))
    # no counts typed: worked out from the pieces' codes (the most either piece needs)
    slots = {s.instrument: s.needed_count for s in c.slots}
    assert slots["French Horn"] == 4 and slots["Tuba"] == 1 and slots["Percussion"] == 4
    assert slots["Violin 1"] == 8 and slots["Violin 2"] == 6     # no violin list on file: kept apart
    assert c.date == start + timedelta(days=2)                  # the performance
    assert [s.kind for s in c.services] == ["rehearsal", "rehearsal", "performance"]
    assert c.schedule_summary == "2 Rehearsals, 1 Performance"
    assert c.links[0].url == "https://drive.example.com/parts"

    tuba = next(m for m in mailer.outbox if m.to == "tuba1@example.com")
    for text in (html.unescape(tuba.html), tuba.text):
        assert "We'll rehearse movements 1 &" in text
        assert "Aureole" in text and "Symphony No. 9" in text
        assert "Not playing in this piece" in text              # Beethoven 9 has no tuba
        assert "7:00PM - 9:30PM" in text and "With chorus; Mvt. 4" in text and "Rehearsal Hall B" in text
        assert "Lucas Hall" in text and "2 Rehearsals, 1 Performance" in text
        assert "https://drive.example.com/parts" in text and "All parts are bowed" in text
        assert "Pat Example" in text and "pat@example.org" in text
    assert "Yes, I'll play" in html.unescape(tuba.html)
    horn = next(m for m in mailer.outbox if m.to == "frenchhorn1@example.com")
    assert "Not playing" not in horn.text and horn.text.count("Playing: French Horn") == 2

    page = client.get(f"/concerts/{c.id}").get_data(as_text=True)
    assert "2 Rehearsals, 1 Performance" in page and "Aureole" in page and "Edit details" in page


def test_typed_code_fills_counts_via_api(client, db):
    add_players("French Horn", 2)
    add_players("Violin", 2)
    r = client.get("/instrumentation", query_string={"code": "2 2 2 2 - 4 3 3 1 - timp+2, piano, strings 10 8 6 6 5"})
    data = r.get_json()
    slots = dict(data["slots"])
    assert slots["French Horn"] == 4 and slots["Violin"] == 18 and slots["Bass"] == 5 and slots["Piano"] == 1
    assert data["warnings"] == [] and data["strings_unsized"] is False


def test_schedule_errors(client, db):
    add_players("Tuba", 1)
    start = date.today() + timedelta(days=30)
    day = lambda n: (start + timedelta(days=n)).isoformat()      # noqa: E731
    data = _form(csrf(client, "/concerts/new"), day, svc_start=["21:00", "10:00", "19:35", ""],
                 svc_end=["19:00", "12:30", "22:05", ""], link_url=["not a url", ""])
    r = client.post("/concerts/new", data=data)
    body = r.get_data(as_text=True)
    assert r.status_code == 400 and "end time is before the start" in body and "should start with https://" in body
    assert db.session.scalar(db.select(db.func.count()).select_from(Concert)) == 0
    assert "Aureole" in body                                     # what was typed is kept


def test_edit_details_keeps_slots_and_sends_nothing(client, db, mailer, make_concert):
    add_players("Violin", 3)
    c = make_concert({"Violin": 1}, date=date.today() + timedelta(days=30), now=None)
    sent = len(mailer.outbox)
    t = csrf(client, f"/concerts/{c.id}/edit")
    new_day = (date.today() + timedelta(days=31)).isoformat()
    r = client.post(f"/concerts/{c.id}/edit", data={
        "csrf": t, "name": "Winter Gala (moved)", "message": "New date!", "venue_name": "Big Hall",
        "piece_composer": ["Brahms"], "piece_title": ["Symphony No. 4"], "piece_code": [""],
        "svc_kind": ["performance"], "svc_day": [new_day], "svc_start": ["19:30"], "svc_end": [""],
        "svc_place": [""], "svc_memo": [""],
    })
    assert r.status_code == 302
    db.session.expire_all()
    c = db.session.get(Concert, c.id)
    assert c.name == "Winter Gala (moved)" and c.message == "New date!" and c.date.isoformat() == new_day
    assert [p.title for p in c.pieces] == ["Symphony No. 4"] and c.slots[0].needed_count == 1
    assert len(mailer.outbox) == sent
    # emails from now on show the new details
    from orchestra.messages import confirmation_message
    inv = db.session.scalar(db.select(Invitation))
    msg = confirmation_message(inv)
    assert "Brahms, Symphony No. 4" in msg.text and "7:30PM" in msg.text and "Big Hall" in msg.text


def test_contacts_saved_on_settings_page(client, db):
    t = csrf(client, "/settings")
    client.post("/settings", data={
        "csrf": t, "ORG_NAME": "Test Symphony", "TIMEZONE": "America/New_York", "EMAIL_BACKEND": "test",
        "ROAD_FACTOR": "1.2", "contact_name": ["Pat Example", ""], "contact_role": ["Librarian", ""],
        "contact_email": ["lib@example.org", ""], "contact_phone": ["", ""],
    })
    assert settings.contacts() == [{"name": "Pat Example", "role": "Librarian", "email": "lib@example.org", "phone": ""}]
    assert "lib@example.org" in client.get("/settings").get_data(as_text=True)


# --------------------------------------------------------------------------- invitation test copies

def test_new_concert_test_copy_creates_nothing(client, db, mailer):
    add_players("Tuba", 2)
    add_players("French Horn", 3)
    start = date.today() + timedelta(days=30)
    day = lambda n: (start + timedelta(days=n)).isoformat()      # noqa: E731
    data = _form(csrf(client, "/concerts/new"), day, test_to="Me@Example.org", action="test")
    r = client.post("/concerts/new", data=data)
    page = html.unescape(r.get_data(as_text=True))
    assert r.status_code == 200 and "Test copy sent to me@example.org" in page
    assert "Aureole" in page                                     # the form keeps what was typed
    assert db.session.scalar(db.select(db.func.count()).select_from(Concert)) == 0
    assert db.session.scalar(db.select(db.func.count()).select_from(Invitation)) == 0
    assert len(mailer.outbox) == 1
    m = mailer.outbox[0]
    assert m.to == "me@example.org" and m.subject.startswith("[TEST] ") and "[ref:" not in m.subject
    body = html.unescape(m.html)
    assert "Test copy." in body and "French Horn Player1 (French Horn)" in body   # first list in score order
    assert 'href="#"' in body and "/r/" not in body and "mailto:" not in body.split("Contacts")[0]
    assert "We'll rehearse movements 1 &" in body and "7:00PM - 9:30PM" in body and "$300.00" in body
    # then create it for real from the same form
    data["action"] = "create"
    assert client.post("/concerts/new", data=data).status_code == 302
    assert db.session.scalar(db.select(db.func.count()).select_from(Concert)) == 1


def test_edit_details_test_copy_saves_nothing(client, db, mailer, make_concert):
    add_players("Violin", 2)
    c = make_concert({"Violin": 1}, date=date.today() + timedelta(days=30), now=None)
    sent = len(mailer.outbox)
    r = client.post(f"/concerts/{c.id}/edit", data={
        "csrf": csrf(client, f"/concerts/{c.id}/edit"), "name": "Winter Gala", "message": "Brand new message",
        "piece_composer": ["Brahms"], "piece_title": ["Symphony No. 4"], "piece_code": [""],
        "test_to": "me@example.org", "action": "test"})
    assert r.status_code == 200
    m = mailer.outbox[sent]
    assert len(mailer.outbox) == sent + 1 and m.to == "me@example.org"
    assert "Brand new message" in m.text and "Brahms, Symphony No. 4" in m.text and "Violin Player1" in m.text
    db.session.expire_all()
    c = db.session.get(Concert, c.id)
    assert c.message is None and c.pieces == []                  # nothing saved


def test_invitation_test_copy_needs_address(client, db, mailer):
    add_players("Tuba", 1)
    start = date.today() + timedelta(days=30)
    day = lambda n: (start + timedelta(days=n)).isoformat()      # noqa: E731
    r = client.post("/concerts/new", data=_form(csrf(client, "/concerts/new"), day, test_to="", action="test"))
    assert r.status_code == 400 and "address to send the test copy to" in r.get_data(as_text=True)
    assert mailer.outbox == []
