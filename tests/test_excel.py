import io
from datetime import date, timedelta

from openpyxl import Workbook, load_workbook

from orchestra import excel, invites
from orchestra.models import Invitation, InvitationStatus as S, Player

from .conftest import T0, add_players


def xlsx(rows, title_rows=()):
    wb = Workbook()
    ws = wb.active
    for r in title_rows:
        ws.append(r)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_xlsx_with_title_row_and_numeric_cells(db):
    data = xlsx([["Name", "Instrument", "E-mail", "Rank", "Zip Code"],
                 ["Ann Lee", "Violin", "Ann@X.org", 1.0, 2134],
                 ["Bo Park", "Violin", "bo@x.org", 2, "30303"],
                 [None, None, None, None, None],
                 ["Cy", "Cello", "cy@x.org", None, None]],
                title_rows=[["Spring roster"], []])
    r = excel.import_xlsx(data)
    assert (r.created, r.updated, r.errors) == (3, 0, [])
    ann = db.session.scalar(db.select(Player).where(Player.email == "ann@x.org"))
    assert ann.priority_rank == 1 and ann.home_zip == "02134"


def test_import_bad_file_and_missing_headers(db):
    assert "Couldn't open" in excel.import_xlsx(b"not a zip").errors[0]
    assert "header row" in excel.import_xlsx(xlsx([["a", "b"], [1, 2]])).errors[0]


def test_player_export_reimports_cleanly(db):
    add_players("Violin", 3, zip_code="02134")
    db.session.scalars(db.select(Player)).first().active = False
    db.session.commit()
    data = excel.export_players()
    ws = load_workbook(io.BytesIO(data)).active
    assert [c.value for c in ws[1]] == ["Instrument", "Rank", "Name", "Email", "Home zip", "Active", "Address", "Core",
                                        "Position"]
    assert ws["E2"].value == "02134"
    r = excel.import_xlsx(data)
    assert (r.created, r.updated, r.errors) == (0, 3, [])
    assert sum(1 for p in db.session.scalars(db.select(Player)) if not p.active) == 1


def test_concert_export(db, make_concert):
    add_players("Violin", 4, zip_code="30100")    # 100 miles: 200 + 0.5*70 = 235
    add_players("Cello", 2, zip_code="30010")     # 10 miles: 200
    c = make_concert({"Violin": 2, "Cello": 1})
    inv = lambda inst, rank: next(i for i in db.session.scalars(db.select(Invitation))
                                  if i.slot.instrument == inst and i.player.priority_rank == rank)
    invites.respond(inv("Violin", 1).token, True, now=T0)
    invites.respond(inv("Violin", 2).token, False, now=T0)
    invites.respond(inv("Cello", 1).token, True, now=T0)

    wb = load_workbook(io.BytesIO(excel.export_concert(c)))
    assert wb.sheetnames == ["Summary", "Roster", "Payroll"]
    summary = [[c.value for c in r] for r in wb["Summary"].iter_rows()]
    assert ["Violin", 2, 1, 1, 0] in [r[:5] for r in summary]
    roster = [[c.value for c in r] for r in wb["Roster"].iter_rows(min_row=2)]
    statuses = {(r[0], r[3]): r[1] for r in roster}
    assert statuses[("Violin", "Violin Player1")] == "Accepted"
    assert statuses[("Violin", "Violin Player2")] == "Declined"
    assert statuses[("Violin", "Violin Player3")] == "Pending"
    pay = wb["Payroll"]
    rows = [[c.value for c in r] for r in pay.iter_rows(min_row=2)]
    total = [c.value for c in pay[1]].index("Total pay")
    assert rows[0][0] == "Violin Player1" and rows[0][total] == 235.0 and rows[0][-1] == "Zip code (estimate)"
    assert rows[1][0] == "Cello Player1" and rows[1][total] == 200.0
    assert rows[-1][0] == "Total" and rows[-1][total] == "=SUM(J2:J3)"
    assert pay["J2"].number_format == excel.MONEY


def test_payroll_export_across_concerts(db, make_concert):
    add_players("Flute", 2, zip_code="30010")
    c1 = make_concert({"Flute": 1}, name="One")
    c2 = make_concert({"Flute": 1}, name="Two", date=date(2030, 4, 1))
    for c in (c1, c2):
        i = db.session.scalar(db.select(Invitation).where(Invitation.concert_id == c.id))
        invites.respond(i.token, True, now=T0)
    wb = load_workbook(io.BytesIO(excel.export_payroll()))
    by_player = [[c.value for c in r] for r in wb["By player"].iter_rows(min_row=2)]
    assert by_player == [["Flute Player1", "flute1@example.com", 2, 400.0, 0.0, 0.0, 400.0]]
    only_april = load_workbook(io.BytesIO(excel.export_payroll(start=date(2030, 3, 15))))
    rows = [[c.value for c in r] for r in only_april["By concert"].iter_rows(min_row=2)]
    assert rows[0][1] == "Two" and rows[-1][1] == "Total"


def test_export_routes(app, db, make_concert):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    add_players("Flute", 1)
    c = make_concert({"Flute": 1}, date=date.today() + timedelta(days=20), now=None)
    client = app.test_client()
    for url in ("/players/export.xlsx", f"/concerts/{c.id}/export.xlsx", "/payroll.xlsx", "/players/template.xlsx"):
        r = client.get(url)
        assert r.status_code == 200, url
        assert r.headers["Content-Type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
        assert "attachment" in r.headers["Content-Disposition"]
        load_workbook(io.BytesIO(r.data))       # it's a real workbook
