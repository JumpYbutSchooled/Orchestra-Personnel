from orchestra.csv_import import import_players
from orchestra.models import Player


def all_players(db):
    return db.session.scalars(db.select(Player).order_by(Player.instrument_key, Player.priority_rank)).all()


def test_basic_import(db):
    r = import_players(
        "name,instrument,email,priority_rank,home_zip\n"
        "Ann Lee,Violin,ANN@x.org,2,30303\n"
        "Bo Park,Violin,bo@x.org,1,2134\n"
        "Cy Diaz,Cello,cy@x.org,1,\n")
    assert (r.created, r.updated, r.errors) == (3, 0, [])
    ps = all_players(db)
    assert [(p.name, p.priority_rank) for p in ps] == [("Cy Diaz", 1), ("Bo Park", 1), ("Ann Lee", 2)]
    assert ps[2].email == "ann@x.org"
    assert ps[1].home_zip == "02134"


def test_header_aliases_bom_and_missing_rank(db):
    import_players("name,instrument,email,rank\nOld,Viola,old@x.org,4\n")
    r = import_players("﻿Name,Section,E-mail,Zip\nNew1,viola,n1@x.org,30303\nNew2,Viola,n2@x.org,\n")
    assert r.created == 2 and not r.errors
    ranks = {p.name: p.priority_rank for p in all_players(db)}
    assert ranks == {"Old": 4, "New1": 5, "New2": 6}        # appended in file order


def test_reimport_updates_instead_of_duplicating(db):
    import_players("name,instrument,email,priority_rank,home_zip\nAnn,Violin,ann@x.org,3,30303\n")
    r = import_players("name,instrument,email,priority_rank,home_zip\nAnn Lee,violin,Ann@X.org,1,\n")
    assert (r.created, r.updated) == (0, 1)
    (p,) = all_players(db)
    assert (p.name, p.priority_rank, p.home_zip) == ("Ann Lee", 1, "30303")   # blank zip keeps old


def test_same_person_on_two_lists(db):
    r = import_players("name,instrument,email\nAnn,Violin,ann@x.org\nAnn,Viola,ann@x.org\n")
    assert r.created == 2


def test_errors_are_reported_per_line(db):
    r = import_players(
        "name,instrument,email,priority_rank,home_zip\n"
        "Good,Flute,good@x.org,1,30303\n"
        ",Flute,blank@x.org,2,\n"
        "Bad Email,Flute,not-an-email,3,\n"
        "Bad Rank,Flute,br@x.org,first,\n"
        "Bad Zip,Flute,bz@x.org,5,ABCDE\n")
    assert r.created == 2           # Good + Bad Zip (imported without zip)
    joined = " ".join(r.errors)
    assert "Line 3" in joined and "Line 4" in joined and "Line 5" in joined and "Line 6" in joined


def test_missing_columns(db):
    r = import_players("first,last\nA,B\n")
    assert r.created == 0 and "Missing column" in r.errors[0]


def test_inactive_column(db):
    import_players("name,instrument,email,active\nA,Harp,a@x.org,no\nB,Harp,b@x.org,yes\n")
    assert {p.name: p.active for p in all_players(db)} == {"A": False, "B": True}
