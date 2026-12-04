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
}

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
        if row is None:
            db.session.add(AppSetting(key=key, value=stored))
        else:
            row.value = stored
    db.session.commit()
    apply(app)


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
