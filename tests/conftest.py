import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Never let a developer's .env (real Resend key, real database) leak into tests.
for var in ("DATABASE_URL", "EMAIL_BACKEND", "RESEND_API_KEY", "ADMIN_PASSWORD", "SCHEDULER_ENABLED",
            "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "REPLY_MODE", "ORCHESTRA_DATA_DIR", "ORCHESTRA_DESKTOP_KEY"):
    os.environ.pop(var, None)
import dotenv  # noqa: E402
dotenv.load_dotenv = lambda *a, **k: False

from orchestra import create_app  # noqa: E402
from orchestra.emails import MemoryBackend  # noqa: E402
from orchestra.extensions import db as _db  # noqa: E402
from orchestra.geo import ZipLocator  # noqa: E402
from orchestra.models import Player  # noqa: E402

# A tiny zip table. 1 degree of latitude is ~69.09 miles.
VENUE = "30000"
ZIPS = {
    VENUE: (33.0, -84.0),
    "30010": (33.0 + 10 / 69.093, -84.0),   # 10 miles north
    "30050": (33.0 + 50 / 69.093, -84.0),   # 50 miles north
    "30100": (33.0 + 100 / 69.093, -84.0),  # 100 miles north
}
T0 = datetime(2030, 1, 10, 15, 0, 0)        # "now" in most tests (naive UTC)
CONCERT_DATE = date(2030, 3, 1)


class FakeKeychain:
    """Stands in for the Mac Keychain, so tests on a Mac never touch the real one."""
    def __init__(self):
        self.items = {}

    def set_password(self, service, account, value):
        self.items[(service, account)] = value

    def get_password(self, service, account):
        return self.items.get((service, account))

    def delete_password(self, service, account):
        self.items.pop((service, account), None)


@pytest.fixture(autouse=True)
def fake_keychain(monkeypatch):
    from orchestra import secret_box
    kc = FakeKeychain()
    monkeypatch.setattr(secret_box, "_keychain", lambda: kc)
    monkeypatch.setattr(secret_box, "_cache", {})
    return kc


@pytest.fixture
def mailer():
    return MemoryBackend()


@pytest.fixture
def reply_mode():
    return "web"


@pytest.fixture
def app(tmp_path, mailer, reply_mode, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_DATA_DIR", str(tmp_path))
    app = create_app({
        "REPLY_MODE": reply_mode,
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        "EMAIL_BACKEND_INSTANCE": mailer,
        "ZIP_LOCATOR_INSTANCE": ZipLocator(table=dict(ZIPS), road_factor=1.0),
        "DELIVER_INLINE": True,
        "PUBLIC_BASE_URL": "https://orch.example.org",
        "ADMIN_PASSWORD": "",
        "SECRET_KEY": "test",
        "ORG_NAME": "Test Symphony",
    })
    with app.app_context():
        yield app
        _db.session.remove()
        _db.engine.dispose()


@pytest.fixture
def db(app):
    return _db


def add_players(instrument, n, zip_code="30010", start_rank=1, prefix=None):
    prefix = prefix or instrument.lower().replace(" ", "")
    players = []
    for i in range(n):
        p = Player(name=f"{instrument} Player{start_rank + i}", instrument=instrument,
                   email=f"{prefix}{start_rank + i}@example.com",
                   priority_rank=start_rank + i, home_zip=zip_code)
        _db.session.add(p)
        players.append(p)
    _db.session.commit()
    return players


@pytest.fixture
def make_concert(app):
    from orchestra import invites

    def _make(slots, now=T0, **kw):
        args = dict(name="Winter Gala", date=CONCERT_DATE, venue_zip=VENUE, repertoire="Beethoven 7",
                    base_pay=200, mileage_rate="0.50", mileage_threshold=30,
                    response_deadline_days=3)
        args.update(kw)
        return invites.create_concert(slots=slots, now=now, **args)
    return _make
