"""Settings you edit on the Settings page. Stored in the database and applied
on top of the environment-variable config, so the desktop app needs no .env."""
from __future__ import annotations

from flask import Flask

from . import secret_box
from .extensions import db
from .models import AppSetting

# key -> type. Only these can be changed from the app.
EDITABLE = {
    "ORG_NAME": str,
    "SENDER_NAME": str,          # e.g. "Jane Doe, Personnel Manager" - signs the emails
    "TIMEZONE": str,
    "ROAD_FACTOR": float,
    "EMAIL_BACKEND": str,        # gmail | console | resend
    "GMAIL_ADDRESS": str,
    "GMAIL_APP_PASSWORD": "secret",
    # Pay (see pay_settings). Mileage rate/min/max are copied into each new concert.
    "MILEAGE_RATE": str,         # $ per mile
    "MILEAGE_MIN": str,          # nothing is paid under this many miles
    "MILEAGE_MAX": str,          # miles above this aren't paid; blank = no limit
    "MILEAGE_MODE": str,         # over: pay the miles over the minimum | all: pay every mile once over it
    "MILEAGE_ROUND_TRIP": str,   # "1": count miles there and back
    "DOUBLING_PAY": str,
    "TRIPLING_PAY": str,
    "CARTAGE_PAY": str,
    "CARTAGE_INSTRUMENTS": str,  # comma list: these get cartage unless it's unticked on the payroll page
    "GOOGLE_MAPS_KEY": "secret", # optional: driving miles from Google instead of OpenStreetMap
}

PAY_DEFAULTS = {"MILEAGE_RATE": "0", "MILEAGE_MIN": "0", "MILEAGE_MAX": "", "MILEAGE_MODE": "over",
                "MILEAGE_ROUND_TRIP": "0", "DOUBLING_PAY": "0", "TRIPLING_PAY": "0", "CARTAGE_PAY": "0",
                "CARTAGE_INSTRUMENTS": "Tuba, Bass, Harp, Timpani"}

# Internal state that also lives in the settings table.
STATE_KEYS = ("INBOX_UIDVALIDITY", "INBOX_LAST_UID", "INBOX_LAST_CHECK", "INBOX_LAST_ERROR")


def _raw() -> dict[str, str]:
    return {s.key: s.value for s in db.session.scalars(db.select(AppSetting))}


def apply(app: Flask) -> None:
    """Copy saved settings into app.config."""
    for key, value in _raw().items():
        kind = EDITABLE.get(key)
        if kind is None:
            continue
        if kind == "secret":
            try:
                app.config[key] = secret_box.decrypt(value)
            except OSError:
                app.config[key] = ""          # saved on another PC/user: ask again
        elif kind is float:
            try:
                app.config[key] = float(value)
            except ValueError:
                pass
        else:
            app.config[key] = value
    services = app.extensions.get("orchestra")
    if services:
        services.reset_mailer()


def save(app: Flask, values: dict) -> None:
    for key, value in values.items():
        kind = EDITABLE[key]
        stored = secret_box.encrypt(value) if kind == "secret" else str(value)
        row = db.session.get(AppSetting, key)
        if row is not None and kind == "secret" and row.value != stored:
            secret_box.forget(row.value)        # the old Keychain entry (Mac)
        if row is None:
            db.session.add(AppSetting(key=key, value=stored))
        else:
            row.value = stored
    db.session.commit()
    apply(app)


def _dec(value, default=None):
    from decimal import Decimal, InvalidOperation
    try:
        s = str(value).replace("$", "").replace(",", "").strip()
        return Decimal(s) if s else default
    except (InvalidOperation, ValueError):
        return default


def pay_settings() -> dict:
    """The pay settings, as Decimals (MILEAGE_MAX None = no limit). A database from before these
    settings existed takes the mileage rate and minimum from its most recent concert."""
    from decimal import Decimal

    from flask import current_app
    cfg = current_app.config
    raw = {k: cfg.get(k, d) for k, d in PAY_DEFAULTS.items()}
    if "MILEAGE_RATE" not in cfg and "MILEAGE_MIN" not in cfg:
        from .models import Concert
        last = db.session.scalars(db.select(Concert).order_by(Concert.created_at.desc(), Concert.id.desc())).first()
        if last is not None:
            raw["MILEAGE_RATE"], raw["MILEAGE_MIN"] = last.mileage_rate or 0, last.mileage_threshold or 0
    out = {k: _dec(raw[k], Decimal("0")) for k in ("MILEAGE_RATE", "MILEAGE_MIN", "DOUBLING_PAY",
                                                  "TRIPLING_PAY", "CARTAGE_PAY")}
    out["MILEAGE_MAX"] = _dec(raw["MILEAGE_MAX"])
    out["MILEAGE_MODE"] = "all" if raw["MILEAGE_MODE"] == "all" else "over"
    out["MILEAGE_ROUND_TRIP"] = str(raw["MILEAGE_ROUND_TRIP"]) == "1"
    out["CARTAGE_INSTRUMENTS"] = [s.strip() for s in str(raw["CARTAGE_INSTRUMENTS"]).split(",") if s.strip()]
    return out


def get_state(key: str, default: str = "") -> str:
    row = db.session.get(AppSetting, key)
    return row.value if row else default


CONTACT_FIELDS = ("name", "role", "email", "phone")


def contacts() -> list[dict[str, str]]:
    """People listed at the bottom of every email (name, role, email, phone)."""
    import json
    try:
        rows = json.loads(get_state("CONTACTS", "[]") or "[]")
    except ValueError:
        return []
    return [{k: str(r.get(k, "")) for k in CONTACT_FIELDS} for r in rows if isinstance(r, dict)]


def save_contacts(rows: list[dict]) -> None:
    import json
    clean = [{k: (r.get(k) or "").strip() for k in CONTACT_FIELDS} for r in rows]
    set_state("CONTACTS", json.dumps([r for r in clean if r["name"] or r["email"] or r["phone"]]))


def set_state(key: str, value) -> None:
    row = db.session.get(AppSetting, key)
    if row is None:
        db.session.add(AppSetting(key=key, value=str(value)))
    else:
        row.value = str(value)
    db.session.commit()
