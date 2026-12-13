"""1.6: positions and core members, pay scales, mileage limits, doubling/tripling/cartage, driving
miles, draft concerts, player addresses, and ranks two players share."""
import io
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook

from orchestra import excel, invites, player_file as pf, routing, settings
from orchestra.csv_import import import_players
from orchestra.geo import ZipLocator
from orchestra.models import Concert, DistanceCache, Invitation, InvitationStatus as S, Player, parse_position
from orchestra.pay import compensation, for_invitation

from .conftest import VENUE, ZIPS, add_players
from .test_player_file import edit, find_row, rows
from .test_web import csrf


@pytest.fixture
def client(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"     # local: no admin login
    return app.test_client()


LOC = ZipLocator(table=dict(ZIPS), road_factor=1.0)


def _concert(**kw):
    args = dict(name="X", venue_zip=VENUE, base_pay=Decimal("200"), mileage_rate=Decimal("0.50"),
                mileage_threshold=Decimal("30"))
    args.update(kw)
    return Concert(**args)


def _player(**kw):
    args = dict(name="P", instrument="Violin", email="p@x.org", priority_rank=1, home_zip="30100")
    args.update(kw)
    return Player(**args)


def _settings(app, **kw):
    app.config.update({k: str(v) for k, v in kw.items()})


# --------------------------------------------------------------------------- pay

def test_fee_depends_on_position_and_core(app):
    c = _concert(pay_section_core=Decimal("250"), pay_principal=Decimal("300"), pay_assoc_cm=Decimal("350"),
                 pay_cm=Decimal("400"), mileage_rate=Decimal("0"))
    fee = lambda **kw: compensation(c, _player(**kw), LOC).base_pay          # noqa: E731
    assert fee() == Decimal("200.00")                       # section, not core
    assert fee(core=True) == Decimal("250.00")
    assert fee(position="principal") == fee(position="principal", core=True) == Decimal("300.00")
    assert fee(position="assoc_cm") == Decimal("350.00") and fee(position="cm") == Decimal("400.00")
    blank = _concert(mileage_rate=Decimal("0"))             # rates left blank are the section pay
    assert compensation(blank, _player(position="cm", core=True), LOC).base_pay == Decimal("200.00")
    assert compensation(c, _player(), LOC, position="cm").position_label == "Concertmaster"


@pytest.mark.parametrize("mode,round_trip,max_miles,zip_code,paid", [
    ("over", "0", None, "30100", 70),        # 100 mi, minimum 30: the 70 over it
    ("all", "0", None, "30100", 100),        # every mile once over the minimum
    ("all", "0", None, "30010", 0),          # 10 mi: under the minimum
    ("over", "0", 80, "30100", 50),          # counted up to 80: 80 - 30
    ("all", "0", 80, "30100", 80),
    ("over", "1", None, "30100", 170),       # round trip: 200 - 30
    ("all", "1", None, "30010", 0),          # 20 mi round trip, still under 30
    ("all", "1", 150, "30050", 100),         # 100 mi round trip, under the 150 cap
])
def test_mileage_minimum_maximum_and_round_trip(app, mode, round_trip, max_miles, zip_code, paid):
    _settings(app, MILEAGE_MODE=mode, MILEAGE_ROUND_TRIP=round_trip)
    c = _concert(mileage_max=Decimal(max_miles) if max_miles else None)
    pay = compensation(c, _player(home_zip=zip_code), LOC)
    assert pay.paid_miles == paid and pay.mileage_pay == Decimal(paid) * Decimal("0.5")


def test_doubling_tripling_and_cartage(app):
    _settings(app, DOUBLING_PAY="25", TRIPLING_PAY="40", CARTAGE_PAY="30", CARTAGE_INSTRUMENTS="Tuba, Double Bass")
    c = _concert(mileage_rate=Decimal("0"))
    flute = _player(instrument="Flute")
    assert compensation(c, flute, LOC).total == Decimal("200.00")
    assert compensation(c, flute, LOC, doubling=2).total == Decimal("225.00")
    pay = compensation(c, flute, LOC, doubling=3)
    assert pay.doubling_pay == Decimal("40.00") and pay.total == Decimal("240.00")
    tuba = compensation(c, _player(instrument="Tuba"), LOC)
    assert tuba.cartage and tuba.cartage_pay == Decimal("30.00") and tuba.total == Decimal("230.00")
    assert compensation(c, _player(instrument="Bass"), LOC).cartage            # 'Bass' is the double bass
    assert not compensation(c, _player(instrument="Tuba"), LOC, cartage=False).cartage
    assert compensation(c, flute, LOC, cartage=True).cartage_pay == Decimal("30.00")


def test_driving_miles_replace_the_zip_estimate_once_known(app, db):
    c = _concert(venue_address="810 2nd Ave, Tuscaloosa, AL", venue_zip=VENUE)
    p = _player(address="1 Elm St, Northport, AL", home_zip="30100")
    assert compensation(c, p, LOC).miles_source == "estimate"
    db.session.add(DistanceCache(origin=routing._key(routing.player_origin(p)),
                                 destination=routing._key(routing.venue_destination(c)), miles=Decimal("42.3")))
    db.session.commit()
    pay = compensation(c, p, LOC)
    assert pay.miles == Decimal("42.3") and pay.miles_source == "driving" and pay.paid_miles == Decimal("12.3")


def test_old_databases_take_mileage_settings_from_the_last_concert(app, make_concert, db):
    add_players("Violin", 1)
    make_concert({"Violin": 1}, mileage_rate="0.6", mileage_threshold=25)
    s = settings.pay_settings()
    assert s["MILEAGE_RATE"] == Decimal("0.6") and s["MILEAGE_MIN"] == Decimal("25") and s["MILEAGE_MAX"] is None


# --------------------------------------------------------------------------- driving miles

def fake_fetch(points, miles=None, fail=()):
    calls = []

    def fetch(url, data=None, headers=None):
        calls.append(url)
        if "census.gov" in url:
            addr = url.split("address=")[1].split("&")[0]
            if any(f in addr for f in fail):
                return {"result": {"addressMatches": []}}
            lat, lon = points.get(addr.split("+")[0], (33.2, -87.5))
            return {"result": {"addressMatches": [{"coordinates": {"x": lon, "y": lat}}]}}
        if "project-osrm" in url:
            return {"code": "Ok", "routes": [{"distance": (miles or 10) * routing.METERS_PER_MILE}]}
        if "googleapis" in url:
            assert headers["X-Goog-Api-Key"] == "k" and data["travelMode"] == "DRIVE"
            return {"routes": [{"distanceMeters": int(55 * routing.METERS_PER_MILE)}]}
        raise AssertionError(url)
    fetch.calls = calls
    return fetch


def test_osm_and_google_lookups(app):
    assert routing.osm_miles("1 A St 35401", "810 2nd Ave 35487", fake_fetch({}, miles=12.34)) == Decimal("12.3")
    app.config["GOOGLE_MAPS_KEY"] = "k"
    miles, source = routing.look_up("a", "b", fake_fetch({}))
    assert (miles, source) == (Decimal("55.0"), "google")
    with pytest.raises(routing.RouteError, match="address not found"):
        routing.geocode("Nowhere", fake_fetch({}, fail=("Nowhere",)))


def test_refresh_fills_the_cache_and_remembers_failures(app, db, client, make_concert):
    add_players("Violin", 3)
    ps = db.session.scalars(db.select(Player).order_by(Player.priority_rank)).all()
    ps[0].address, ps[1].address = "1 Good Rd, Town, AL", "Bad Address"
    db.session.commit()
    make_concert({"Violin": 1}, date=date.today() + timedelta(days=30), now=None,
                 venue_address="810 2nd Ave, Tuscaloosa, AL")
    assert routing.player_origin(ps[0]) == "1 Good Rd, Town, AL 30010"          # the zip is added
    fetch = fake_fetch({}, miles=20, fail=("Bad",))
    assert routing.refresh(fetch=fetch, pause=0) == {"looked_up": 1, "failed": 1}
    assert routing.status()["known"] == 1 and routing.status()["not_found"] == ["Bad Address 30010"]
    n = len(fetch.calls)
    assert routing.refresh(fetch=fetch, pause=0) == {"looked_up": 0, "failed": 0}   # nothing new
    assert len(fetch.calls) == n
    html = client.get("/players").get_data(as_text=True)
    assert "address not found" in html


# --------------------------------------------------------------------------- drafts

def test_a_draft_invites_nobody_until_sent(app, db, mailer, make_concert):
    add_players("Violin", 3)
    c = make_concert({"Violin": 2}, send=False)
    assert c.draft and not c.invitations and not mailer.outbox
    assert invites.tick()["invited"] == 0                   # the scheduler leaves it alone
    assert invites.send_invitations(c) and not c.draft
    assert len([m for m in mailer.outbox if "please reply" in m.subject]) == 2


def test_save_without_sending_from_the_form(app, db, client, mailer):
    add_players("Violin", 2)
    t = csrf(client, "/concerts/new")
    day = (date.today() + timedelta(days=20)).isoformat()
    r = client.post("/concerts/new", data={
        "csrf": t, "action": "draft", "name": "Draft One", "venue_zip": VENUE, "svc_kind": "performance",
        "svc_day": day, "svc_start": "", "svc_end": "", "svc_place": "", "svc_memo": "", "base_pay": "150", "pay_section_core": "175", "pay_principal": "200", "pay_cm": "300",
        "slot_instrument": "Violin", "slot_count": "1", "response_deadline_days": "3"}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "No invitations have been sent" in html and "Send invitations" in html
    c = db.session.scalar(db.select(Concert))
    assert c.draft and c.pay_section_core == Decimal("175") and c.pay_assoc_cm is None and not mailer.outbox
    # a draft's pay can still be changed on Edit details
    t = csrf(client, f"/concerts/{c.id}/edit")
    client.post(f"/concerts/{c.id}/edit", data={"csrf": t, "action": "save", "name": "Draft One", "base_pay": "160",
                                                "pay_assoc_cm": "250", "response_deadline_days": "4",
                                                "svc_kind": "performance", "svc_day": day})
    db.session.expire_all()
    assert c.base_pay == Decimal("160") and c.pay_assoc_cm == Decimal("250") and c.response_deadline_days == 4
    r = client.post(f"/concerts/{c.id}/send", data={"csrf": t}, follow_redirects=True)
    assert "1 invitation going out now" in r.get_data(as_text=True)
    db.session.expire_all()
    assert not c.draft and len(c.invitations) == 1 and len(mailer.outbox) == 1


def test_new_concert_takes_mileage_from_settings(app, db, client):
    add_players("Violin", 1)
    t = csrf(client, "/settings")
    client.post("/settings", data={"csrf": t, "ORG_NAME": "O", "TIMEZONE": "America/Chicago", "EMAIL_BACKEND": "test",
                                   "ROAD_FACTOR": "1.2", "MILEAGE_RATE": "0.70", "MILEAGE_MIN": "30",
                                   "MILEAGE_MAX": "500", "MILEAGE_MODE": "all", "DOUBLING_PAY": "25",
                                   "TRIPLING_PAY": "40", "CARTAGE_PAY": "30", "CARTAGE_INSTRUMENTS": "Tuba,  Bass"})
    s = settings.pay_settings()
    assert (s["MILEAGE_RATE"], s["MILEAGE_MIN"], s["MILEAGE_MAX"], s["MILEAGE_MODE"]) == (
        Decimal("0.7"), Decimal("30"), Decimal("500"), "all")
    assert s["CARTAGE_INSTRUMENTS"] == ["Tuba", "Bass"]
    html = client.get("/concerts/new").get_data(as_text=True)
    assert "over 30 miles, up to 500 miles" in html
    day = (date.today() + timedelta(days=20)).isoformat()
    client.post("/concerts/new", data={"csrf": t, "action": "create", "name": "C", "venue_zip": VENUE,
                                       "svc_kind": "performance", "svc_day": day, "svc_start": "", "svc_end": "", "svc_place": "", "svc_memo": "", "base_pay": "100",
                                       "slot_instrument": "Violin", "slot_count": "1"})
    c = db.session.scalar(db.select(Concert))
    assert (c.mileage_rate, c.mileage_threshold, c.mileage_max) == (Decimal("0.7"), Decimal("30"), Decimal("500"))
    r = client.post("/settings", data={"csrf": t, "ORG_NAME": "O", "TIMEZONE": "America/Chicago",
                                       "EMAIL_BACKEND": "test", "ROAD_FACTOR": "1.2", "MILEAGE_MIN": "50",
                                       "MILEAGE_MAX": "40"}, follow_redirects=True)
    assert "Maximum miles must be more than the minimum" in r.get_data(as_text=True)


# --------------------------------------------------------------------------- payroll page

def test_payroll_page_sets_doubling_cartage_and_position(app, db, client, make_concert):
    _settings(app, DOUBLING_PAY="25", TRIPLING_PAY="40", CARTAGE_PAY="30", CARTAGE_INSTRUMENTS="Tuba")
    add_players("Flute", 1, zip_code="30010")
    add_players("Tuba", 1, zip_code="30010")
    c = make_concert({"Flute": 1, "Tuba": 1}, date=date.today() + timedelta(days=30), now=None)
    for inv in c.invitations:
        invites.respond(inv.token, True)
    flute = next(i for i in c.invitations if i.slot.instrument == "Flute")
    tuba = next(i for i in c.invitations if i.slot.instrument == "Tuba")
    html = client.get(f"/concerts/{c.id}/payroll").get_data(as_text=True)
    assert f'name="cartage-{tuba.id}" checked' in html and f'name="cartage-{flute.id}" checked' not in html
    t = csrf(client, f"/concerts/{c.id}/payroll")
    r = client.post(f"/concerts/{c.id}/payroll", data={
        "csrf": t, f"position-{flute.id}": "principal", f"doubling-{flute.id}": "2",
        f"position-{tuba.id}": "section", f"doubling-{tuba.id}": "0", "then": "export"})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/concerts/{c.id}/export.xlsx")
    db.session.expire_all()
    assert (flute.position, flute.doubling, flute.cartage) == ("principal", 2, None)
    assert (tuba.position, tuba.doubling, tuba.cartage) == (None, None, False)   # cartage unticked
    wb = load_workbook(io.BytesIO(client.get(r.headers["Location"]).data))
    head = [c.value for c in wb["Payroll"][1]]
    got = {r[0]: dict(zip(head, r)) for r in wb["Payroll"].iter_rows(min_row=2, values_only=True)}
    assert got["Flute Player1"]["Position"] == "Principal" and got["Flute Player1"]["Doubling"] == 25
    assert got["Flute Player1"]["Total pay"] == 225 and got["Tuba Player1"]["Cartage"] is None
    assert got["Total"]["Total pay"] == "=SUM(J2:J3)"


def test_invitation_email_shows_the_players_own_fee(app, db, mailer, make_concert):
    add_players("Violin", 2, zip_code="30010")
    ps = db.session.scalars(db.select(Player).order_by(Player.priority_rank)).all()
    ps[0].position, ps[1].core = "cm", True
    db.session.commit()
    make_concert({"Violin": 2}, pay_cm=Decimal("400"), pay_section_core=Decimal("260"))
    sent = {m.to: m.text for m in mailer.outbox}
    assert "Pay: $400.00" in sent["violin1@example.com"] and "Pay: $260.00" in sent["violin2@example.com"]


# --------------------------------------------------------------------------- players

def test_player_details_and_taking_a_rank_that_is_already_used(app, db, client):
    add_players("Violin", 4)
    t = csrf(client, "/players")
    r = client.post("/players", data={"csrf": t, "name": "New Lead", "instrument": "Violin", "email": "lead@x.org",
                                      "priority_rank": "2", "address": "810 2nd Ave, Tuscaloosa, AL 35487",
                                      "core": "on", "position": "cm"}, follow_redirects=True)
    assert "Moved Violin Player2, Violin Player3, Violin Player4 down one" in r.get_data(as_text=True)
    ranks = {p.name: p.priority_rank for p in db.session.scalars(db.select(Player))}
    assert ranks == {"Violin Player1": 1, "New Lead": 2, "Violin Player2": 3, "Violin Player3": 4, "Violin Player4": 5}
    lead = db.session.scalar(db.select(Player).where(Player.email == "lead@x.org"))
    assert lead.home_zip == "35487" and lead.core and lead.position == "cm"      # zip taken from the address
    # moving #5 up to #2: the ones in between move down, nobody else does
    p4 = db.session.scalar(db.select(Player).where(Player.name == "Violin Player4"))
    client.post(f"/players/{p4.id}", data={"csrf": t, "name": p4.name, "instrument": "Violin", "email": p4.email,
                                          "priority_rank": "2", "active": "on", "position": "section"})
    db.session.expire_all()
    order = [p.name for p in db.session.scalars(db.select(Player).order_by(Player.priority_rank))]
    assert order == ["Violin Player1", "Violin Player4", "New Lead", "Violin Player2", "Violin Player3"]
    assert sorted(p.priority_rank for p in db.session.scalars(db.select(Player))) == [1, 2, 3, 4, 5]


def test_shared_ranks_from_a_file_are_pointed_out(app, db, client):
    add_players("Viola", 2)
    p2 = db.session.scalar(db.select(Player).where(Player.priority_rank == 2))
    p2.priority_rank = 1
    db.session.commit()
    html = client.get("/players").get_data(as_text=True)
    assert "Some players share a rank" in html and "the one added first is asked first" in html


def test_import_and_positions(app, db):
    rep = import_players("name,instrument,email,address,core,position\n"
                         "A,Violin,a@x.org,\"1 Main St, Town, AL 35401\",yes,Concertmaster\n"
                         "B,Violin,b@x.org,,no,ACM\n"
                         "C,Violin,c@x.org,,,lead\n")
    assert rep.created == 3 and "position 'lead'" in rep.errors[0]
    got = {p.name: p for p in db.session.scalars(db.select(Player))}
    assert (got["A"].address, got["A"].core, got["A"].position) == ("1 Main St, Town, AL 35401", True, "cm")
    assert (got["B"].core, got["B"].position) == (False, "assoc_cm") and got["C"].position == "section"
    assert parse_position("Principal") == "principal" and parse_position("") == "section"


# --------------------------------------------------------------------------- the live players file

@pytest.fixture
def linked(app, db, tmp_path):
    add_players("Violin", 2)
    path = tmp_path / "Players.xlsx"
    path.write_bytes(pf.template_bytes())
    pf.link(str(path))
    return path


def test_live_file_has_the_new_columns_both_ways(app, db, linked):
    got = rows(linked)
    assert {"Address", "Core", "Position"} <= set(got[0]) and got[0]["Core"] == "No" and got[0]["Position"] == "Section"

    def change(ws):
        r, col = find_row(ws, "violin1@example.com")
        ws.cell(r, col["Address"], "5 Oak Ln, Tuscaloosa, AL 35401")
        ws.cell(r, col["Core"], "Yes")
        ws.cell(r, col["Position"], "Principal")
    edit(linked, change)
    pf.sync()
    p = db.session.scalar(db.select(Player).where(Player.email == "violin1@example.com"))
    assert (p.address, p.core, p.position) == ("5 Oak Ln, Tuscaloosa, AL 35401", True, "principal")
    p.position = "cm"
    db.session.commit()
    pf.sync(app_changed=True)
    assert {r["Email"]: r["Position"] for r in rows(linked)}["violin1@example.com"] == "Concertmaster"


def test_a_file_from_before_these_columns_changes_none_of_them(app, db, tmp_path):
    add_players("Violin", 1)
    p = db.session.scalar(db.select(Player))
    p.core, p.position, p.address = True, "principal", "1 A St"
    db.session.commit()
    wb = Workbook()
    ws = wb.active
    ws.title = "Players"
    ws.append(["Instrument", "Rank", "Name", "Email", "Home zip", "Active", "ID"])
    ws.append(["Violin", 1, p.name, p.email, "30010", "Yes", p.id])
    path = tmp_path / "Old.xlsx"
    wb.save(path)
    pf.link(str(path))
    db.session.expire_all()
    assert (p.core, p.position, p.address) == (True, "principal", "1 A St")
    got = rows(path)[0]                         # the app wrote the new columns in
    assert (got["Core"], got["Position"], got["Address"]) == ("Yes", "Principal", "1 A St")
