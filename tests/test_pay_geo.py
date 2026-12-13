from decimal import Decimal

import pytest

from orchestra.geo import ZipLocator, haversine_miles, normalize_zip
from orchestra.models import Concert, Player
from orchestra.pay import compensation

from .conftest import VENUE, ZIPS


@pytest.mark.parametrize("raw,expected", [
    ("30303", "30303"), (" 30303 ", "30303"), ("30303-1234", "30303"), ("303031234", "30303"),
    ("2134", "02134"), (2134, "02134"), ("601", "00601"), ("abcde", None), ("", None), (None, None),
])
def test_normalize_zip(raw, expected):
    assert normalize_zip(raw) == expected


def test_haversine_known_distance():
    # New York (40.7128,-74.0060) to Los Angeles (34.0522,-118.2437) is ~2445 miles.
    assert haversine_miles(40.7128, -74.0060, 34.0522, -118.2437) == pytest.approx(2445, abs=10)


def test_real_zip_table_loads_and_estimates():
    loc = ZipLocator(road_factor=1.0)
    # Midtown Atlanta to downtown Athens GA: roughly 60 miles straight-line.
    d = loc.distance_miles("30309", "30601")
    assert 55 < d < 70
    assert loc.distance_miles("30309", "00000") is None
    assert loc.coords("2134") is not None        # Boston, leading zero restored


def test_road_factor():
    a = ZipLocator(table=dict(ZIPS), road_factor=1.0).distance_miles("30050", VENUE)
    b = ZipLocator(table=dict(ZIPS), road_factor=1.2).distance_miles("30050", VENUE)
    assert a == pytest.approx(50, abs=0.05)
    assert b == pytest.approx(60, abs=0.05)


def _concert(**kw):
    args = dict(name="X", venue_zip=VENUE, base_pay=Decimal("200"), mileage_rate=Decimal("0.50"),
                mileage_threshold=Decimal("30"))
    args.update(kw)
    return Concert(**args)


def test_compensation_beyond_threshold(app):
    loc = ZipLocator(table=dict(ZIPS), road_factor=1.0)
    p = Player(name="P", instrument="Violin", email="p@x.org", priority_rank=1, home_zip="30100")
    pay = compensation(_concert(), p, loc)
    assert pay.miles == Decimal("100.0")
    assert pay.paid_miles == Decimal("70.0")
    assert pay.mileage_pay == Decimal("35.00")
    assert pay.total == Decimal("235.00")


def test_compensation_within_threshold_is_base_only(app):
    loc = ZipLocator(table=dict(ZIPS), road_factor=1.0)
    p = Player(name="P", instrument="Violin", email="p@x.org", priority_rank=1, home_zip="30010")
    pay = compensation(_concert(), p, loc)
    assert pay.paid_miles == 0 and pay.mileage_pay == 0 and pay.total == Decimal("200.00")


def test_compensation_unknown_zip_pays_base_and_flags_it(app):
    loc = ZipLocator(table=dict(ZIPS), road_factor=1.0)
    p = Player(name="P", instrument="Violin", email="p@x.org", priority_rank=1, home_zip=None)
    pay = compensation(_concert(), p, loc)
    assert not pay.distance_known and pay.total == Decimal("200.00")


def test_compensation_rounds_to_cents(app):
    loc = ZipLocator(table=dict(ZIPS), road_factor=1.0)
    p = Player(name="P", instrument="Violin", email="p@x.org", priority_rank=1, home_zip="30050")
    pay = compensation(_concert(mileage_rate=Decimal("0.655"), mileage_threshold=Decimal("0")), p, loc)
    assert pay.mileage_pay == Decimal("32.75")      # 50.0 * 0.655 = 32.75
