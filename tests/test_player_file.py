"""The live players file: template, linking, and keeping it in step both ways."""
import io
import os

import pytest
from openpyxl import load_workbook

from orchestra import player_file as pf
from orchestra.models import Player

from .conftest import add_players
from .test_web import csrf


@pytest.fixture
def client(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"     # local: no admin login
    return app.test_client()


def rows(path):
    """The players table as dicts keyed by header."""
    wb = load_workbook(path)
    ws = wb.worksheets[0]
    head = [c.value for c in ws[1]]
    out = [dict(zip(head, r)) for r in ws.iter_rows(min_row=2, values_only=True) if any(v is not None for v in r)]
    wb.close()
    return out


def edit(path, fn):
    """Change the file like Excel would: load, change, save (with a newer modified time)."""
    wb = load_workbook(path)
    fn(wb["Players"])
    wb.save(path)
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def find_row(ws, email):
    head = [c.value for c in ws[1]]
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, head.index("Email") + 1).value == email:
            return r, {h: head.index(h) + 1 for h in head if h}
    raise AssertionError(email)


def players(db):
    return {p.email: p for p in db.session.scalars(db.select(Player))}


@pytest.fixture
def linked(app, db, tmp_path):
    """Two violins and a cello in the app, linked to a fresh template."""
    add_players("Violin", 2)
    add_players("Cello", 1)
    path = tmp_path / "Players.xlsx"
    path.write_bytes(pf.template_bytes())
    pf.link(str(path))
    return path


# --------------------------------------------------------------------------- template + linking

def test_template_has_the_columns_and_current_players(app, db):
    wb = load_workbook(io.BytesIO(pf.template_bytes()))
    assert [c.value for c in wb["Players"][1]] == pf.HEADERS
    assert wb["Players"].max_row == 1 and "How to use" in wb.sheetnames
    add_players("Viola", 2)
    got = rows(io.BytesIO(pf.template_bytes()))
    assert [(r["Instrument"], r["Rank"], r["Email"], r["Active"]) for r in got] == [
        ("Viola", 1, "viola1@example.com", "Yes"), ("Viola", 2, "viola2@example.com", "Yes")]
    assert all(isinstance(r["ID"], int) for r in got)


def test_linking_a_filled_in_template_adds_its_players(app, db, tmp_path):
    path = tmp_path / "Players.xlsx"
    path.write_bytes(pf.template_bytes())
    edit(path, lambda ws: (ws.append(["Flute", 1, "Fay Flute", "FAY@example.com", "30010", "Yes"]),
                           ws.append(["Flute", None, "Gil Flute", "gil@example.com", None, None])))
    report = pf.link(str(path))
    assert report.added == ["Fay Flute", "Gil Flute"]
    ps = players(db)
    assert ps["fay@example.com"].priority_rank == 1 and ps["fay@example.com"].home_zip == "30010"
    assert ps["gil@example.com"].priority_rank == 2 and ps["gil@example.com"].active
    # the file now has the IDs and the rank the app gave Gil
    got = {r["Email"]: r for r in rows(path)}
    assert got["gil@example.com"]["Rank"] == 2 and got["gil@example.com"]["ID"] == ps["gil@example.com"].id
    st = pf.status()
    assert st["name"] == "Players.xlsx" and not st["pending"] and not st["error"]


def test_linking_keeps_players_only_in_the_app_and_writes_them_to_the_file(app, db, tmp_path):
    add_players("Violin", 2)
    path = tmp_path / "Mine.xlsx"
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Name", "Instrument", "Email", "Notes"])        # their own layout
    wb.active.append(["Ann Oboe", "Oboe", "ann@example.com", "plays English horn"])
    wb.active.append(["Violin Player1 (new name)", "Violin", "violin1@example.com", "concertmaster"])
    wb.save(path)
    pf.link(str(path))
    ps = players(db)
    assert set(ps) == {"violin1@example.com", "violin2@example.com", "ann@example.com"}
    assert ps["violin1@example.com"].name == "Violin Player1 (new name)"
    got = {r["Email"]: r for r in rows(path)}
    assert set(got) == set(ps)
    assert got["violin1@example.com"]["Notes"] == "concertmaster"     # their column kept with the player
    assert got["ann@example.com"]["Notes"] == "plays English horn"
    assert got["violin2@example.com"]["Rank"] == 2 and got["violin2@example.com"]["ID"]


@pytest.mark.parametrize("name,msg", [("players.csv", "Excel workbook"), ("missing.xlsx", "no file")])
def test_link_refuses_bad_paths(app, db, tmp_path, name, msg):
    if name.endswith(".csv"):
        (tmp_path / name).write_text("name,instrument,email\n")
    with pytest.raises(ValueError, match=msg):
        pf.link(str(tmp_path / name))
    assert pf.status() is None


# --------------------------------------------------------------------------- app -> file

def test_changes_in_the_app_are_written_to_the_file(client, db, linked):
    t = csrf(client)
    client.post("/players", data={"csrf": t, "name": "New Viola", "instrument": "Viola",
                                  "email": "nv@example.com", "home_zip": "30050"})
    v1 = players(db)["violin1@example.com"]
    client.post(f"/players/{v1.id}", data={"csrf": t, "name": "Renamed", "instrument": "Violin",
                                           "email": "violin1@example.com", "home_zip": "30100",
                                           "priority_rank": "1", "active": "on"})
    cello = players(db)["cello1@example.com"]
    client.post(f"/players/{cello.id}/delete", data={"csrf": t})
    got = {r["Email"]: r for r in rows(linked)}
    assert set(got) == {"violin1@example.com", "violin2@example.com", "nv@example.com"}
    assert got["violin1@example.com"]["Name"] == "Renamed" and got["violin1@example.com"]["Home zip"] == "30100"
    assert got["nv@example.com"]["Instrument"] == "Viola"
    assert [r["Instrument"] for r in rows(linked)] == ["Violin", "Violin", "Viola"]     # score order


# --------------------------------------------------------------------------- file -> app

def test_changes_saved_in_excel_come_into_the_app(app, db, linked):
    def change(ws):
        r, col = find_row(ws, "violin2@example.com")
        ws.cell(r, col["Home zip"], "30100")
        ws.cell(r, col["Rank"], 1)
        r, col = find_row(ws, "violin1@example.com")
        ws.cell(r, col["Rank"], 2)
        ws.cell(r, col["Active"], "No")
        ws.append(["Cello", None, "Cy New", "cy@example.com", None, "Yes"])
    edit(linked, change)
    report = pf.sync()
    assert report.added == ["Cy New"] and len(report.updated) == 2
    ps = players(db)
    assert ps["violin2@example.com"].home_zip == "30100" and ps["violin2@example.com"].priority_rank == 1
    assert ps["violin1@example.com"].priority_rank == 2 and not ps["violin1@example.com"].active
    assert ps["cy@example.com"].priority_rank == 2
    assert pf.status()["changes"] == 1          # the open page reloads
    assert pf.sync() is None                    # nothing new: the file isn't read again
    got = {r["Email"]: r for r in rows(linked)}
    assert got["cy@example.com"]["ID"] == ps["cy@example.com"].id     # IDs filled in


def test_rows_deleted_in_the_file_are_removed_or_made_inactive(app, db, linked, make_concert):
    make_concert({"Cello": 1})                  # the cello now has invitation history
    edit(linked, lambda ws: [ws.delete_rows(find_row(ws, e)[0]) for e in ("violin2@example.com", "cello1@example.com")])
    report = pf.sync()
    assert report.removed == ["Violin Player2"] and report.deactivated == ["Cello Player1"]
    ps = players(db)
    assert "violin2@example.com" not in ps and not ps["cello1@example.com"].active
    got = {r["Email"]: r for r in rows(linked)}
    assert got["cello1@example.com"]["Active"] == "No"      # back in the file, marked inactive


def test_an_emptied_sheet_changes_nothing(app, db, linked):
    edit(linked, lambda ws: ws.delete_rows(2, ws.max_row))
    assert pf.sync() is None
    assert len(players(db)) == 3
    assert "empty" in pf.status()["error"]


def test_problem_rows_are_reported_not_applied(app, db, linked):
    def change(ws):
        r, col = find_row(ws, "violin1@example.com")
        ws.cell(r, col["Home zip"], "3001x")                      # typo on an existing player
        ws.append(["Viola", None, "Half Done", "not-an-email", None, None])
    edit(linked, change)
    report = pf.sync()
    assert len(report.problems) == 2 and not report.changed
    assert players(db)["violin1@example.com"].home_zip == "30010"
    got = rows(linked)
    assert {r["Email"]: r for r in got}["violin1@example.com"]["Home zip"] == "30010"   # put back
    assert got[-1]["Name"] == "Half Done"                         # kept for them to finish
    edit(linked, lambda ws: ws.cell(find_row(ws, "not-an-email")[0], 4, "half@example.com"))
    assert pf.sync().added == ["Half Done"]


def test_a_copied_row_with_the_same_id_becomes_a_new_player(app, db, linked):
    def change(ws):
        r, col = find_row(ws, "violin1@example.com")
        ws.append([ws.cell(r, c).value for c in range(1, 8)])     # copy, then change the person
        ws.cell(ws.max_row, col["Name"], "Copy Person")
        ws.cell(ws.max_row, col["Email"], "copy@example.com")
        ws.cell(ws.max_row, col["Rank"], 3)
    edit(linked, change)
    report = pf.sync()
    assert report.added == ["Copy Person"] and not report.updated
    assert players(db)["violin1@example.com"].name == "Violin Player1"


# --------------------------------------------------------------------------- while Excel has it open

def test_app_changes_wait_while_the_file_is_open_and_merge_with_excel_saves(client, app, db, linked, monkeypatch):
    real_replace = os.replace

    def locked(src, dst):
        if str(dst) == str(linked):
            raise PermissionError(13, "in use")
        return real_replace(src, dst)
    monkeypatch.setattr(pf.os, "replace", locked)
    (linked.parent / ("~$" + linked.name)).write_text("")       # Excel's lock file

    t = csrf(client)
    v1 = players(db)["violin1@example.com"]
    r = client.post(f"/players/{v1.id}", data={"csrf": t, "name": "Changed In App", "instrument": "Violin",
                                               "email": "violin1@example.com", "home_zip": "30010",
                                               "priority_rank": "1", "active": "on"}, follow_redirects=True)
    assert "open in Excel" in r.get_data(as_text=True)
    st = pf.status()
    assert st["pending"] and "open in Excel" in st["wait"]

    # meanwhile they change another player in Excel and save (the file still has the old name)
    edit(linked, lambda ws: ws.cell(find_row(ws, "violin2@example.com")[0], 5, "30050"))
    pf.sync()
    ps = players(db)
    assert ps["violin1@example.com"].name == "Changed In App"    # not undone by Excel's older copy
    assert ps["violin2@example.com"].home_zip == "30050"
    assert pf.status()["pending"]

    monkeypatch.setattr(pf.os, "replace", real_replace)         # Excel closed
    (linked.parent / ("~$" + linked.name)).unlink()
    pf.sync()
    assert not pf.status()["pending"]
    got = {r["Email"]: r for r in rows(linked)}
    assert got["violin1@example.com"]["Name"] == "Changed In App" and got["violin2@example.com"]["Home zip"] == "30050"


def test_a_moved_file_shows_an_error_until_it_is_back(app, db, linked):
    moved = linked.with_name("elsewhere.xlsx")
    linked.rename(moved)
    pf.sync()
    assert "Can't find the file" in pf.status()["error"]
    moved.rename(linked)
    pf.sync()
    assert not pf.status()["error"]


# --------------------------------------------------------------------------- page

def test_players_page_and_routes(client, app, db, tmp_path):
    add_players("Violin", 1)
    html = client.get("/players").get_data(as_text=True)
    assert "Download template" in html and "Link file" in html
    r = client.get("/players/template.xlsx")
    assert r.status_code == 200 and "Players.xlsx" in r.headers["Content-Disposition"]
    path = tmp_path / "Players.xlsx"
    path.write_bytes(r.data)
    t = csrf(client)
    html = client.post("/players/file/link", data={"csrf": t, "path": f'"{path}"'},
                       follow_redirects=True).get_data(as_text=True)
    assert "is now your live players file" in html and "Live file:" in html and "In step" in html
    assert client.get("/players/file/status").get_json()["linked"] is True
    html = client.post("/players/file/sync", data={"csrf": t}, follow_redirects=True).get_data(as_text=True)
    assert "Checked Players.xlsx" in html
    html = client.post("/players/file/unlink", data={"csrf": t}, follow_redirects=True).get_data(as_text=True)
    assert "no longer linked" in html and "Download template" in html
    assert client.get("/players/file/status").get_json() == {"linked": False}
    assert path.exists() and len(rows(path)) == 1
