from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask

from .extensions import db

__version__ = "1.6.0"

log = logging.getLogger(__name__)


class Services:
    """Things the invite logic needs that depend on configuration."""

    def __init__(self, app: Flask, locator, mailer_override=None, inbox_override=None):
        self.app = app
        self.locator = locator
        self._mailer_override = mailer_override
        self._inbox_override = inbox_override
        self._mailer = None
        self.updater = None          # set by the desktop launcher when installed (updater.Updater)
        self.quit_app = None         # set by the desktop launcher: closes the window
        self.deliver_inline = app.config["DELIVER_INLINE"]
        # One worker: emails go out one at a time, in order, within the provider's rate limit.
        self._executor = None if self.deliver_inline else ThreadPoolExecutor(1, "orchestra-mail")

    @property
    def mailer(self):
        """Built from the current settings; rebuilt after the Settings page saves."""
        if self._mailer_override is not None:
            return self._mailer_override
        if self._mailer is None:
            from .emails import MisconfiguredBackend, make_backend
            try:
                self._mailer = make_backend(self.app.config)
            except ValueError as e:
                self._mailer = MisconfiguredBackend(str(e))
        return self._mailer

    def reset_mailer(self) -> None:
        self._mailer = None

    def email_problem(self) -> str | None:
        """Why emails can't be sent right now, or None if they can."""
        from .emails import MisconfiguredBackend
        m = self.mailer
        return m.reason if isinstance(m, MisconfiguredBackend) else None

    def inbox(self):
        if self._inbox_override is not None:
            return self._inbox_override
        from .gmail import GmailInbox
        return GmailInbox(self.app.config.get("GMAIL_ADDRESS", ""), self.app.config.get("GMAIL_APP_PASSWORD", ""))

    def deliver_in_background(self, invitation_ids: list[int]) -> None:
        app = self.app

        def job():
            from . import invites
            with app.app_context():
                try:
                    invites.deliver(invitation_ids)
                except Exception:
                    log.exception("background delivery failed; the scheduler will retry")
                finally:
                    db.session.remove()

        self._executor.submit(job)

    def run_in_background(self, fn, *args) -> None:
        """Run fn(*args) on the mail thread (inline in tests), inside an app context."""
        if self.deliver_inline:
            fn(*args)
            return
        app = self.app

        def job():
            with app.app_context():
                try:
                    fn(*args)
                except Exception:
                    log.exception("background job %s failed", getattr(fn, "__name__", fn))
                finally:
                    db.session.remove()

        self._executor.submit(job)


def create_app(overrides: dict | None = None) -> Flask:
    from dotenv import load_dotenv

    from . import config
    load_dotenv(config.ROOT / ".env")

    app = Flask(__name__, instance_path=str(config.data_dir()))
    app.config.update(config.from_env())
    if overrides:
        app.config.update(overrides)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)

    from .geo import ZipLocator
    locator = app.config.get("ZIP_LOCATOR_INSTANCE") or ZipLocator(
        app.config["ZIP_FILE"], road_factor=app.config["ROAD_FACTOR"])
    app.extensions["orchestra"] = Services(app, locator,
                                           mailer_override=app.config.get("EMAIL_BACKEND_INSTANCE"),
                                           inbox_override=app.config.get("INBOX_INSTANCE"))

    _register_filters(app)

    from .views import admin, respond
    app.register_blueprint(respond.bp)
    app.register_blueprint(admin.bp)

    from . import cli
    cli.register(app)

    with app.app_context():
        if db.engine.dialect.name == "sqlite":
            from sqlalchemy import event

            @event.listens_for(db.engine, "connect")
            def _sqlite_pragmas(dbapi_conn, _record):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA busy_timeout=15000")
                if ":memory:" not in str(db.engine.url):
                    cur.execute("PRAGMA journal_mode=WAL")
                cur.close()
        db.create_all()
        from .models import ensure_schema
        ensure_schema()
        from . import settings
        settings.apply(app)
        if not overrides or "ZIP_LOCATOR_INSTANCE" not in overrides:
            locator.road_factor = app.config["ROAD_FACTOR"]
    return app


def _register_filters(app: Flask) -> None:
    def tz() -> ZoneInfo:          # read each time: the Settings page can change it
        return ZoneInfo(app.config["TIMEZONE"])

    app.jinja_env.globals["zip"] = zip

    @app.template_filter("money")
    def money(value) -> str:
        return f"${Decimal(value or 0):,.2f}"

    @app.template_filter("longdate")
    def longdate(d: date) -> str:
        return f"{d:%A, %B} {d.day}, {d.year}"

    @app.template_filter("monthday")
    def monthday(d: date) -> str:
        return f"{d:%b} {d.day}"

    @app.template_filter("ampm")
    def ampm(t) -> str:
        """7:00PM"""
        if t is None:
            return ""
        return f"{t.strftime('%I').lstrip('0')}:{t:%M%p}"

    @app.template_filter("timerange")
    def timerange(s) -> str:
        """A service's times with the zone, e.g. '7:00PM - 9:30PM EST'."""
        if s.start_time is None:
            return ""
        zone = datetime.combine(s.day, s.start_time, tz()).tzname()
        span = ampm(s.start_time) + (f" - {ampm(s.end_time)}" if s.end_time else "")
        return f"{span} {zone}"

    @app.template_filter("localdt")
    def localdt(dt: datetime | None) -> str:
        if dt is None:
            return ""
        local = dt.replace(tzinfo=timezone.utc).astimezone(tz())
        hour = local.strftime("%I").lstrip("0")
        return f"{local:%a %b} {local.day}, {hour}:{local:%M %p %Z}"

    @app.template_filter("shortdt")
    def shortdt(dt: datetime | None) -> str:
        if dt is None:
            return ""
        local = dt.replace(tzinfo=timezone.utc).astimezone(tz())
        hour = local.strftime("%I").lstrip("0")
        return f"{local:%b} {local.day}, {hour}:{local:%M%p}".replace("AM", "am").replace("PM", "pm")
