from __future__ import annotations

import hmac
import os
import re
import secrets
import sys
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from types import SimpleNamespace
from urllib.parse import urlparse

from flask import (
    Blueprint, abort, current_app, flash, has_request_context, redirect, render_template, request, session, url_for,
)
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from werkzeug.datastructures import MultiDict

from .. import (
    __version__, excel, instrumentation as instr, invites, player_file, replies, routing, settings as settings_mod,
    updates as updates_mod,
)
from ..clock import utcnow
from ..csv_import import import_players
from ..emails import EmailError, EmailMessage
from ..extensions import db
from ..geo import normalize_zip
from ..models import (
    POSITIONS, SERVICE_KINDS, Concert, ConcertSlot, ConcertUpdate, InboxItem, Invitation, InvitationStatus as S, Player,
    TestEmail, instrument_key, normalize_instrument,
)
from ..messages import invitation_test_copy, update_test_copy
from ..pay import compensation, for_invitation

bp = Blueprint("admin", __name__)


# --------------------------------------------------------------------------- auth + csrf

def _local_dev() -> bool:
    host = urlparse(current_app.config["PUBLIC_BASE_URL"]).hostname or ""
    return host in ("127.0.0.1", "localhost")


def _auth_required() -> bool:
    if current_app.config.get("DESKTOP_KEY"):
        return False            # desktop app: the window's launch key protects it instead
    return bool(current_app.config["ADMIN_PASSWORD"]) or not _local_dev()


@bp.before_app_request
def _desktop_gate():
    """In the desktop app the server listens on 127.0.0.1 only, but any program or
    web page on this PC could still call it. The window opens with a secret key
    once; without that session, everything is refused."""
    key = current_app.config.get("DESKTOP_KEY")
    if not key or request.endpoint == "static" or session.get("desktop"):
        return None
    given = request.args.get("key", "")
    if given and hmac.compare_digest(given, key):
        session.clear()
        session["desktop"] = True
        session.permanent = True
        return redirect(url_for("admin.concerts"))
    abort(403)


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if _auth_required() and not session.get("admin"):
            return redirect(url_for("admin.login", next=request.full_path))
        return view(*a, **kw)
    return wrapped


@bp.app_context_processor
def _inject():
    if not has_request_context():   # emails rendered by the background sender
        return {}
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    ctx = {"csrf_token": session["csrf"], "org_name": current_app.config["ORG_NAME"],
           "auth_on": _auth_required(), "desktop": bool(current_app.config.get("DESKTOP_KEY")),
           "mac": sys.platform == "darwin",
           "email_backend": current_app.config.get("EMAIL_BACKEND")}
    if request.endpoint and request.endpoint.startswith("admin.") and request.endpoint != "admin.login":
        ctx["email_problem"] = current_app.extensions["orchestra"].email_problem()
        ctx["review_count"] = db.session.scalar(
            db.select(func.count()).select_from(InboxItem).where(InboxItem.state == "review"))
        ctx["inbox_error"] = settings_mod.get_state("INBOX_LAST_ERROR") if replies.inbox_enabled() else ""
        upd = current_app.extensions["orchestra"].updater
        ctx["update"] = upd.status() if upd else None
    return ctx


# --------------------------------------------------------------------------- updates

@bp.post("/update/install")
@login_required
def update_install():
    services = current_app.extensions["orchestra"]
    upd = services.updater
    if upd is None or not upd.install(relaunch=True):
        flash("The update couldn't be started" + (f": {upd.error}" if upd and upd.error else ".")
              + " It will be tried again when you close the app.", "error")
        return redirect(request.referrer or url_for("admin.concerts"))
    if services.quit_app:
        import threading
        threading.Timer(1.5, services.quit_app).start()   # let this page show first
    return render_template("admin/updating.html", version=upd.latest)


@bp.post("/update/check")
@login_required
def update_check():
    upd = current_app.extensions["orchestra"].updater
    if upd is None:
        flash("Only the installed app updates itself.", "warn")
    else:
        upd.check_soon()
        flash("Checking for updates. If there's a new version it downloads in the background, "
              "and a banner appears when it's ready.", "ok")
    return redirect(url_for("admin.settings_page") + "#updates")


@bp.before_request
def _csrf_check():
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Form expired - go back, reload the page and try again.")


@bp.route("/login", methods=["GET", "POST"])
def login():
    pw = current_app.config["ADMIN_PASSWORD"]
    if request.method == "POST":
        if not pw:
            flash("ADMIN_PASSWORD isn't set on the server, so nobody can log in. Set it in .env.", "error")
        elif hmac.compare_digest(request.form.get("password", ""), pw):
            session.clear()
            session["admin"] = True
            session.permanent = True
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("admin.concerts"))
        else:
            flash("Wrong password.", "error")
    return render_template("admin/login.html", no_password=not pw)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


# --------------------------------------------------------------------------- helpers

def _dec(value: str, label: str, errors: list[str], default="0") -> Decimal:
    try:
        d = Decimal((value or default).replace("$", "").replace(",", "").strip())
        if d < 0:
            raise InvalidOperation
        return d
    except InvalidOperation:
        errors.append(f"{label} must be a number, 0 or more.")
        return Decimal(default)


def _instruments() -> list[tuple[str, int]]:
    """Instruments on the player list with active-player counts, in score order."""
    rows = db.session.execute(
        db.select(func.min(Player.instrument), Player.instrument_key, func.count())
        .where(Player.active.is_(True)).group_by(Player.instrument_key)
    ).all()
    return sorted(((name, n) for name, _key, n in rows), key=lambda r: score_order(r[0]))


def score_order(name: str):
    """Sort key: instruments in score order, whatever they're called ('French Horn', 'Vln 1'...)."""
    k = " ".join(name.lower().split())
    c = instr.canonical(k)
    if c is None and k in ("violin", "violins"):
        c = "Violin 1"
    return (instr.ORDER.index(c) if c else len(instr.ORDER), k)


# --------------------------------------------------------------------------- concerts

@bp.get("/")
@login_required
def concerts():
    today = date.today()
    all_concerts = db.session.scalars(db.select(Concert).order_by(Concert.date)).all()
    summaries = {}
    for c in all_concerts:
        needed = sum(s.needed_count for s in c.slots)
        counts = dict(db.session.execute(
            db.select(Invitation.status, func.count()).where(Invitation.concert_id == c.id)
            .group_by(Invitation.status)).all())
        summaries[c.id] = {"needed": needed, "accepted": counts.get(S.ACCEPTED, 0),
                           "pending": counts.get(S.PENDING, 0)}
    upcoming = [c for c in all_concerts if c.last_day >= today]
    past = [c for c in all_concerts if c.last_day < today][::-1]
    return render_template("admin/concerts.html", upcoming=upcoming, past=past, summaries=summaries)


@bp.get("/instrumentation")
@login_required
def instrumentation_api():
    """Reads instrumentation codes for the concert form: ?code=...&code=... -> slots."""
    codes = [c for c in request.args.getlist("code") if c.strip()]
    parsed = instr.merge(codes)
    names = [name for name, _n in _instruments()]
    return {
        "slots": instr.to_slots(parsed, names),
        "warnings": parsed.warnings,
        "strings_unsized": parsed.strings_unsized,
    }


def _rows(form, *names: str) -> list[dict[str, str]]:
    """Zip the repeated inputs of a form section into dicts, dropping blank rows."""
    cols = [form.getlist(n) for n in names]
    out = []
    for values in zip(*cols) if cols else []:
        row = {n: (v or "").strip() for n, v in zip(names, values)}
        if any(row.values()):
            out.append(row)
    return out


def _time(value: str, label: str, errors: list[str]):
    if not value:
        return None
    try:
        return time.fromisoformat(value)
    except ValueError:
        errors.append(f"{label}: '{value}' isn't a time.")
        return None


def _details_from_form(form, errors: list[str]) -> dict:
    """Message, venue, program, schedule and links from the concert form."""
    pieces = []
    for i, r in enumerate(_rows(form, "piece_composer", "piece_title", "piece_code"), 1):
        if not r["piece_title"] and not r["piece_composer"]:
            errors.append(f"Piece {i}: add the title.")
        pieces.append({"composer": r["piece_composer"], "title": r["piece_title"],
                       "instrumentation": r["piece_code"]})

    services = []
    for i, r in enumerate(_rows(form, "svc_kind", "svc_day", "svc_start", "svc_end", "svc_place", "svc_memo"), 1):
        if not (r["svc_day"] or r["svc_start"] or r["svc_end"] or r["svc_place"] or r["svc_memo"]):
            continue                                   # only the type was left at its default
        label = f"Schedule line {i}"
        try:
            day = date.fromisoformat(r["svc_day"])
        except ValueError:
            errors.append(f"{label}: pick a date.")
            continue
        start = _time(r["svc_start"], label, errors)
        end = _time(r["svc_end"], label, errors)
        if start and end and end <= start:
            errors.append(f"{label}: the end time is before the start time.")
        kind = r["svc_kind"] if r["svc_kind"] in SERVICE_KINDS else "rehearsal"
        services.append({"kind": kind, "day": day, "start_time": start, "end_time": end,
                         "place": r["svc_place"], "memo": r["svc_memo"]})

    links = []
    for r in _rows(form, "link_name", "link_url", "link_note"):
        url = r["link_url"]
        if not url:
            errors.append(f"Link '{r['link_name']}': add the web address.")
            continue
        if not re.match(r"(?i)^(https?://|mailto:)", url):
            if re.match(r"^[\w.-]+\.[a-z]{2,}(/|$)", url, re.I):
                url = "https://" + url
            else:
                errors.append(f"Link '{r['link_name'] or url}': the address should start with https://")
                continue
        links.append({"name": r["link_name"], "url": url, "note": r["link_note"]})

    return {
        "message": form.get("message", ""),
        "venue_name": form.get("venue_name", ""),
        "venue_address": form.get("venue_address", ""),
        "pieces": pieces, "services": services, "links": links,
    }


def _concert_day(services: list[dict]) -> date | None:
    """The concert's date: its first performance (or first service if none is a performance)."""
    perf = [s["day"] for s in services if s["kind"] == "performance"]
    days = perf or [s["day"] for s in services]
    return min(days) if days else None


def _num(v) -> str:
    """Decimal('250.00') -> '250'"""
    return format(Decimal(v).normalize(), "f")


PAY_LABELS = {"base_pay": "Section pay (not core)", "pay_section_core": "Section pay (core member)",
              "pay_principal": "Principal pay", "pay_assoc_cm": "Associate concertmaster pay",
              "pay_cm": "Concertmaster pay"}


def _pay_from_form(form, errors: list[str]) -> dict:
    """The concert's pay rates. Section (not core) is required; a blank other rate = the same."""
    out = {"base_pay": _dec(form.get("base_pay"), PAY_LABELS["base_pay"], errors)}
    for k in invites.PAY_FIELDS:
        v = (form.get(k) or "").strip()
        out[k] = _dec(v, PAY_LABELS[k], errors) if v else None
    return out


def _mileage_terms() -> dict:
    """Mileage for a new concert, from Settings (each concert keeps its own copy)."""
    s = settings_mod.pay_settings()
    return {"mileage_rate": s["MILEAGE_RATE"], "mileage_threshold": s["MILEAGE_MIN"], "mileage_max": s["MILEAGE_MAX"]}


def _new_form_defaults() -> MultiDict:
    """Start a new concert with the venue, pay and links of the most recent one."""
    last = db.session.scalars(db.select(Concert).order_by(Concert.created_at.desc(), Concert.id.desc())).first()
    d = MultiDict({"response_deadline_days": "3", "svc_kind": "performance",
                   "test_to": current_app.config.get("GMAIL_ADDRESS", "")})
    if last is None:
        return d
    for k in ("venue_name", "venue_address", "venue_zip"):
        if getattr(last, k):
            d[k] = getattr(last, k)
    for k in ("base_pay",) + invites.PAY_FIELDS:
        v = getattr(last, k)
        if v is not None:
            d[k] = _num(v)
    d["response_deadline_days"] = str(last.response_deadline_days)
    for l in last.links:
        d.add("link_name", l.name)
        d.add("link_url", l.url)
        d.add("link_note", l.note)
    return d


def _form_from_concert(c: Concert) -> MultiDict:
    d = MultiDict({"name": c.name, "message": c.message or "", "venue_name": c.venue_name or "",
                   "venue_address": c.venue_address or "", "venue_zip": c.venue_zip,
                   "test_to": current_app.config.get("GMAIL_ADDRESS", ""),
                   "response_deadline_days": str(c.response_deadline_days)})
    for k in ("base_pay",) + invites.PAY_FIELDS:
        if getattr(c, k) is not None:
            d[k] = _num(getattr(c, k))
    for p in c.pieces:
        d.add("piece_composer", p.composer)
        d.add("piece_title", p.title)
        d.add("piece_code", p.instrumentation)
    for s in c.services:
        d.add("svc_kind", s.kind)
        d.add("svc_day", s.day.isoformat())
        d.add("svc_start", s.start_time.strftime("%H:%M") if s.start_time else "")
        d.add("svc_end", s.end_time.strftime("%H:%M") if s.end_time else "")
        d.add("svc_place", s.place)
        d.add("svc_memo", s.memo)
    for l in c.links:
        d.add("link_name", l.name)
        d.add("link_url", l.url)
        d.add("link_note", l.note)
    return d


def _render_form(form, concert=None, status=200):
    return render_template("admin/concert_form.html", instruments=_instruments(), form=form,
                           concert=concert, kinds=SERVICE_KINDS, pay_labels=PAY_LABELS,
                           pay_settings=settings_mod.pay_settings()), status


def _send_invitation_test(draft: Concert, instruments: list[str], form) -> int:
    """'Send me a test copy' on the concert forms: email the invitation the top player on the
    first list would get for this (unsaved) concert. Nothing is created. Returns an HTTP status."""
    to = form.get("test_to", "").strip().lower()
    problem = current_app.extensions["orchestra"].email_problem()
    if problem:
        flash(f"Emails can't be sent yet ({problem}). Set up Gmail on the Settings page, "
              "or turn on Test mode there.", "error")
        return 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", to):
        flash("Type the address to send the test copy to.", "error")
        return 400
    player, instrument = None, instruments[0] if instruments else "Violin"
    for name in instruments:
        player = db.session.scalar(
            db.select(Player).where(Player.instrument_key == instrument_key(name), Player.active.is_(True))
            .order_by(Player.priority_rank, Player.id).limit(1))
        if player:
            instrument = name
            break
    if player is None:
        player = SimpleNamespace(name="Sample Player", email="", home_zip=None, priority_rank=1, address=None,
                                 core=False, position="section", instrument=instrument)
    deadline = utcnow() + timedelta(days=draft.response_deadline_days or 3)
    try:
        current_app.extensions["orchestra"].mailer.send(
            invitation_test_copy(draft, player, instrument, deadline, to))
        db.session.commit()          # Test mode keeps the copy in the database
    except EmailError as e:
        db.session.rollback()
        flash(f"The test copy couldn't be sent: {e}", "error")
        return 502
    where = "It's under Test emails." if current_app.config.get("EMAIL_BACKEND") == "test" else "Check your inbox."
    flash(f"Test copy sent to {to}, showing the invitation {player.name} ({instrument}) would get. {where} "
          "Nothing was saved or sent to players.", "ok")
    return 200


@bp.route("/concerts/new", methods=["GET", "POST"])
@login_required
def concert_new():
    if request.method == "GET":
        return _render_form(_new_form_defaults())
    form = request.form
    errors: list[str] = []
    send = form.get("action") != "draft"
    problem = current_app.extensions["orchestra"].email_problem()
    if problem and send:
        errors.append(f"Emails can't be sent yet ({problem}). Set up Gmail on the Settings page, "
                      "or turn on Test mode there to try things out.")
    name = form.get("name", "").strip()
    if not name:
        errors.append("Give the concert a name.")
    details = _details_from_form(form, errors)
    cdate = _concert_day(details["services"])
    if cdate is None and form.get("date"):              # simple form: just a date
        try:
            cdate = date.fromisoformat(form["date"])
        except ValueError:
            pass
    if cdate is None:
        errors.append("Add at least one date to the schedule.")
    elif cdate < date.today():
        errors.append("The concert date is in the past.")
    if not details["pieces"] and form.get("repertoire", "").strip():
        repertoire = form["repertoire"].strip()
    else:
        repertoire = ""
    venue_zip = normalize_zip(form.get("venue_zip", ""))
    if not venue_zip:
        errors.append("Venue zip must be a 5-digit US zip code.")
    elif current_app.extensions["orchestra"].locator.coords(venue_zip) is None:
        errors.append(f"Zip {venue_zip} isn't in the zip-code table, so mileage can't be worked out.")
    pay = _pay_from_form(form, errors)
    try:
        days = int(form.get("response_deadline_days", "3"))
        if days < 1:
            raise ValueError
    except ValueError:
        days = 3
        errors.append("Response deadline must be a whole number of days, 1 or more.")

    code = form.get("instrumentation", "").strip()
    slots: dict[str, tuple[str, int]] = {}
    for inst, cnt in zip(form.getlist("slot_instrument"), form.getlist("slot_count")):
        inst = normalize_instrument(inst)
        if not inst or not cnt.strip():
            continue
        try:
            n = int(cnt)
            if n < 0:
                raise ValueError
        except ValueError:
            errors.append(f"{inst}: number needed must be a whole number.")
            continue
        if n == 0:
            continue
        key = instrument_key(inst)
        slots[key] = (slots.get(key, (inst, 0))[0], slots.get(key, (inst, 0))[1] + n)
    if not slots:
        # counts not filled in on the page: work them out from the code(s) here
        codes = [code] if code else [p["instrumentation"] for p in details["pieces"] if p["instrumentation"]]
        if codes:
            names = [n for n, _c in _instruments()]
            for inst, n in instr.to_slots(instr.merge(codes), names):
                slots[instrument_key(inst)] = (inst, n)
    if not slots:
        errors.append("Say how many players you need for at least one instrument.")
    if errors:
        for e in errors:
            flash(e, "error")
        return _render_form(form, status=400)
    if form.get("action") == "test":
        draft = Concert(name=name, date=cdate, venue_zip=venue_zip, repertoire=repertoire,
                        response_deadline_days=days, **pay, **_mileage_terms())
        invites.set_details(draft, instrumentation=code, **details)
        names = sorted((inst for inst, _n in slots.values()), key=score_order)
        return _render_form(form, status=_send_invitation_test(draft, names, form))
    concert = invites.create_concert(
        name=name, date=cdate, venue_zip=venue_zip, repertoire=repertoire, send=send,
        response_deadline_days=days, slots=list(slots.values()), instrumentation=code, **details,
        **pay, **_mileage_terms(),
    )
    if not send:
        flash("Concert saved. No invitations have been sent. Click Send invitations when you're ready.", "ok")
        return redirect(url_for("admin.concert", concert_id=concert.id))
    n_inv = db.session.scalar(db.select(func.count()).where(Invitation.concert_id == concert.id))
    flash(f"Concert created. {n_inv} invitation{'s' if n_inv != 1 else ''} going out now.", "ok")
    return redirect(url_for("admin.concert", concert_id=concert.id))


@bp.route("/concerts/<int:concert_id>/edit", methods=["GET", "POST"])
@login_required
def concert_edit(concert_id):
    """Change the name, message, venue, program, schedule and links. Players needed and
    pay are left alone (they're part of offers already made). Nothing is re-sent: emails
    sent from now on (new invitations, confirmations) show the new details."""
    c = db.get_or_404(Concert, concert_id)
    if request.method == "GET":
        return _render_form(_form_from_concert(c), concert=c)
    form = request.form
    errors: list[str] = []
    name = form.get("name", "").strip()
    if not name:
        errors.append("Give the concert a name.")
    details = _details_from_form(form, errors)
    pay = _pay_from_form(form, errors) if c.draft else None
    if c.draft:
        try:
            days = int(form.get("response_deadline_days", "3"))
            if days < 1:
                raise ValueError
        except ValueError:
            days = c.response_deadline_days
            errors.append("Response deadline must be a whole number of days, 1 or more.")
    if errors:
        for e in errors:
            flash(e, "error")
        return _render_form(form, concert=c, status=400)
    if form.get("action") == "test":
        terms = {k: getattr(c, k) for k in ("base_pay", "mileage_rate", "mileage_threshold", "mileage_max")
                 + invites.PAY_FIELDS}
        if pay:
            terms.update(pay)
        draft = Concert(name=name, date=_concert_day(details["services"]) or c.date, venue_zip=c.venue_zip,
                        response_deadline_days=c.response_deadline_days, repertoire=c.repertoire, **terms)
        invites.set_details(draft, **details)
        names = sorted((s.instrument for s in c.slots), key=score_order)
        return _render_form(form, concert=c, status=_send_invitation_test(draft, names, form))
    c.name = name
    invites.set_details(c, **details)
    if c.draft:                     # nothing's been offered yet, so pay can still change
        for k, v in pay.items():
            setattr(c, k, v)
        c.response_deadline_days = days
    new_day = _concert_day(details["services"])
    if new_day:
        c.date = new_day
    db.session.commit()
    flash("Details saved." if c.draft else "Details saved. Emails from now on use them; nothing was re-sent.", "ok")
    return redirect(url_for("admin.concert", concert_id=c.id))


@bp.route("/concerts/<int:concert_id>/update", methods=["GET", "POST"])
@login_required
def concert_update(concert_id):
    """Email a message (plus, optionally, the full details) to the concert's players."""
    c = db.get_or_404(Concert, concert_id)
    instruments = sorted({s.instrument for s in c.slots}, key=score_order)
    # how many each choice reaches, for the live count on the page
    counts = {}
    for aud in ("accepted", "pending"):
        for inv in updates_mod.recipients(c, {aud}):
            counts.setdefault(aud, {}).setdefault(inv.slot.instrument, 0)
            counts[aud][inv.slot.instrument] += 1
    form = request.form if request.method == "POST" else MultiDict(
        {"subject": f"Update: {c.name}", "audience": "accepted", "include_details": "1",
         "test_to": current_app.config.get("GMAIL_ADDRESS", "")})

    def page(status=200):
        return render_template("admin/concert_update.html", concert=c, form=form, counts=counts,
                               instruments=instruments, audiences=updates_mod.AUDIENCES), status

    if request.method == "POST":
        testing = form.get("action") == "test"
        errors = []
        problem = current_app.extensions["orchestra"].email_problem()
        if problem:
            errors.append(f"Emails can't be sent yet ({problem}). Set up Gmail on the Settings page, "
                          "or turn on Test mode there.")
        body = form.get("body", "").strip()
        if not body:
            errors.append("Write the message.")
        audience = {a for a in form.getlist("audience") if a in updates_mod.AUDIENCES}
        if not audience:
            errors.append("Choose who gets it.")
        instrument = form.get("instrument", "")
        if instrument and instrument not in instruments:
            instrument = ""
        people = updates_mod.recipients(c, audience, instrument) if not errors else []
        if not errors and not people:
            errors.append("Nobody matches that choice yet.")
        test_to = form.get("test_to", "").strip().lower()
        if testing and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", test_to):
            errors.append("Type the address to send the test copy to.")
        if errors:
            for e in errors:
                flash(e, "error")
            return page(400)
        if testing:
            # Show the version with Yes/No buttons if anyone getting it is still deciding.
            sample = next((i for i in people if i.status == S.PENDING), people[0])
            draft = SimpleNamespace(subject=form.get("subject", "").strip(), body=body,
                                    include_details=bool(form.get("include_details")))
            try:
                current_app.extensions["orchestra"].mailer.send(update_test_copy(draft, sample, test_to))
                db.session.commit()          # Test mode keeps the copy in the database
            except EmailError as e:
                flash(f"The test copy couldn't be sent: {e}", "error")
                return page(502)
            where = ("It's under Test emails." if current_app.config.get("EMAIL_BACKEND") == "test"
                     else "Check your inbox.")
            flash(f"Test copy sent to {test_to}, showing what {sample.player.name} will get. {where} "
                  "Nothing went to players.", "ok")
            return page()
        upd = updates_mod.create(c, subject=form.get("subject", "").strip() or f"Update: {c.name}",
                                 body=body, audience=audience, instrument=instrument,
                                 include_details=bool(form.get("include_details")))
        n = len(upd.deliveries)
        flash(f"Update going out to {n} player{'s' if n != 1 else ''}.", "ok")
        return redirect(url_for("admin.concert", concert_id=c.id) + "#updates")
    return render_template("admin/concert_update.html", concert=c, form=form, counts=counts,
                           instruments=instruments, audiences=updates_mod.AUDIENCES)


@bp.post("/updates/<int:update_id>/retry")
@login_required
def update_retry(update_id):
    upd = db.get_or_404(ConcertUpdate, update_id)
    updates_mod.retry_now(upd)
    flash("Trying the unsent copies again.", "ok")
    return redirect(url_for("admin.concert", concert_id=upd.concert_id) + "#updates")


def _roster(concert: Concert) -> list[dict]:
    locator = current_app.extensions["orchestra"].locator
    pay_s = settings_mod.pay_settings()
    now = utcnow()
    sections = []
    for slot in sorted(concert.slots, key=lambda s: score_order(s.instrument)):
        invs = db.session.scalars(
            db.select(Invitation).where(Invitation.slot_id == slot.id)
            .join(Player).order_by(Player.priority_rank, Player.id)).all()
        by = {s: [] for s in S}
        for inv in invs:
            by[inv.status].append(inv)
        open_n = slot.needed_count - len(by[S.ACCEPTED]) - len(by[S.PENDING])
        upcoming = invites.next_in_line(slot, limit=max(3, open_n + 2))
        sections.append({
            "slot": slot,
            "accepted": [(i, for_invitation(i, locator, pay_s)) for i in by[S.ACCEPTED]],
            "pending": by[S.PENDING],
            "closed": sorted(by[S.DECLINED] + by[S.EXPIRED],
                             key=lambda i: i.responded_at or i.expires_at or i.created_at, reverse=True),
            "next": [(p, compensation(concert, p, locator, instrument=slot.instrument, settings=pay_s))
                     for p in upcoming],
            "open": open_n,
            "short": max(0, open_n - len(upcoming)),
        })
    return sections, now


def _payroll(sections) -> Decimal:
    return sum((pay.total for sec in sections for _i, pay in sec["accepted"]), Decimal("0"))


def _reply_check() -> SimpleNamespace | None:
    """When Gmail was last read for replies (None when replies aren't read from Gmail)."""
    if not replies.inbox_enabled():
        return None
    from datetime import datetime
    every = current_app.config["SCHEDULER_INTERVAL_SECONDS"]
    error = settings_mod.get_state("INBOX_LAST_ERROR")
    try:
        last = datetime.fromisoformat(settings_mod.get_state("INBOX_LAST_CHECK"))
    except ValueError:
        last = None
    ago = None if last is None else max(0, int((utcnow() - last).total_seconds()))
    if ago is None:
        when = "not yet"
    elif ago < 60:
        when = "just now" if ago < 10 else f"{ago} seconds ago"
    else:
        mins = ago // 60
        when = f"{mins} minute{'s' if mins != 1 else ''} ago"
    return SimpleNamespace(when=when, every=every, error=error)


def _concert_page(template: str, c: Concert):
    sections, now = _roster(c)
    return render_template(template, concert=c, sections=sections, now=now,
                           payroll=_payroll(sections), reply_check=_reply_check())


@bp.get("/concerts/<int:concert_id>")
@login_required
def concert(concert_id):
    return _concert_page("admin/concert.html", db.get_or_404(Concert, concert_id))


@bp.get("/concerts/<int:concert_id>/roster")
@login_required
def concert_roster(concert_id):
    """HTML fragment the concert page polls to stay live."""
    return _concert_page("admin/_roster.html", db.get_or_404(Concert, concert_id))


@bp.post("/concerts/<int:concert_id>/send")
@login_required
def concert_send(concert_id):
    """A concert saved without sending: invite the top of each list now."""
    c = db.get_or_404(Concert, concert_id)
    if not c.draft:
        flash("Invitations for this concert have already gone out.", "warn")
        return redirect(url_for("admin.concert", concert_id=c.id))
    problem = current_app.extensions["orchestra"].email_problem()
    if problem:
        flash(f"Emails can't be sent yet ({problem}). Set up Gmail on the Settings page, "
              "or turn on Test mode there.", "error")
        return redirect(url_for("admin.concert", concert_id=c.id))
    if c.date < date.today():
        flash("This concert's date has passed, so no invitations were sent.", "error")
        return redirect(url_for("admin.concert", concert_id=c.id))
    n = len(invites.send_invitations(c))
    flash(f"{n} invitation{'s' if n != 1 else ''} going out now.", "ok")
    return redirect(url_for("admin.concert", concert_id=c.id))


@bp.route("/concerts/<int:concert_id>/payroll", methods=["GET", "POST"])
@login_required
def concert_payroll(concert_id):
    """Each confirmed player's pay for this concert: position, doubling/tripling and cartage can be
    set here before exporting."""
    c = db.get_or_404(Concert, concert_id)
    accepted = sorted((i for i in c.invitations if i.status == S.ACCEPTED),
                      key=lambda i: (score_order(i.slot.instrument), i.player.priority_rank, i.player.id))
    locator = current_app.extensions["orchestra"].locator
    s = settings_mod.pay_settings()
    if request.method == "POST":
        f = request.form
        for inv in accepted:
            pos = f.get(f"position-{inv.id}", "")
            if pos in POSITIONS:
                inv.position = None if pos == (inv.player.position or "section") else pos
            dbl = f.get(f"doubling-{inv.id}", "0")
            inv.doubling = int(dbl) if dbl in ("2", "3") else None
            want = f.get(f"cartage-{inv.id}") == "on"
            default = compensation(c, inv.player, locator, instrument=inv.slot.instrument, settings=s).cartage
            inv.cartage = None if want == default else want
        db.session.commit()
        flash("Payroll saved.", "ok")
        if f.get("then") == "export":
            return redirect(url_for("admin.concert_export", concert_id=c.id))
        return redirect(url_for("admin.concert_payroll", concert_id=c.id))
    rows = [(inv, for_invitation(inv, locator, s)) for inv in accepted]
    return render_template("admin/concert_payroll.html", concert=c, rows=rows, positions=POSITIONS, s=s,
                           total=sum((pay.total for _i, pay in rows), Decimal("0")))


@bp.route("/concerts/<int:concert_id>/delete", methods=["GET", "POST"])
@login_required
def concert_delete(concert_id):
    """Delete a concert with its roster, invitations and updates. Asks first; nobody is emailed."""
    c = db.get_or_404(Concert, concert_id)
    if request.method == "POST":
        name = c.name
        db.session.delete(c)
        db.session.commit()
        flash(f"Deleted {name}.", "ok")
        return redirect(url_for("admin.concerts"))
    counts = {s: 0 for s in S}
    for inv in c.invitations:
        counts[inv.status] += 1
    return render_template("admin/concert_delete.html", concert=c,
                           accepted=counts[S.ACCEPTED], pending=counts[S.PENDING],
                           total=len(c.invitations))


@bp.post("/concerts/<int:concert_id>/check")
@login_required
def concert_check(concert_id):
    c = db.get_or_404(Concert, concert_id)
    r = invites.tick()
    inbox = r.get("inbox") or {}
    if "error" in inbox:
        flash(f"Couldn't read replies from Gmail: {inbox['error']}", "error")
    parts = []
    if "read" in inbox:
        parts.append(f"{inbox['read']} new repl{'y' if inbox['read'] == 1 else 'ies'}")
    parts += [f"{r['expired']} expired", f"{r['invited']} new invitation{'s' if r['invited'] != 1 else ''}"]
    flash("Checked: " + ", ".join(parts) + ".", "ok")
    return redirect(url_for("admin.concert", concert_id=c.id))


@bp.post("/concerts/<int:concert_id>/slots/<int:slot_id>")
@login_required
def slot_update(concert_id, slot_id):
    """Raise the number needed (invites more players). Lowering it is only
    allowed down to accepted + pending, so it never strands an invitation."""
    slot = db.get_or_404(ConcertSlot, slot_id)
    if slot.concert_id != concert_id:
        abort(404)
    try:
        n = int(request.form.get("needed_count", ""))
        if n < 0:
            raise ValueError
    except ValueError:
        flash("Number needed must be a whole number.", "error")
        return redirect(url_for("admin.concert", concert_id=concert_id))
    try:
        slot = invites._lock_slot(slot_id)
        held = slot.needed_count - invites.open_seats(slot)
        if n < held:
            db.session.rollback()
            flash(f"{slot.instrument}: {held} players have accepted or still have an open invitation, "
                  f"so it can't go below {held}.", "error")
            return redirect(url_for("admin.concert", concert_id=concert_id))
        slot.needed_count = n
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    invites.fill_slots([slot_id])
    flash(f"{slot.instrument}: now need {n}.", "ok")
    return redirect(url_for("admin.concert", concert_id=concert_id))


@bp.post("/invitations/<int:inv_id>/retry")
@login_required
def invitation_retry(inv_id):
    inv = db.get_or_404(Invitation, inv_id)
    invites.deliver([inv.id])
    db.session.refresh(inv)
    if inv.sent_at:
        flash(f"Invitation to {inv.player.name} sent.", "ok")
    else:
        flash(f"Still couldn't send to {inv.player.name}: {inv.last_error}", "error")
    return redirect(url_for("admin.concert", concert_id=inv.concert_id))


# --------------------------------------------------------------------------- players

@bp.get("/players")
@login_required
def players():
    try:
        player_file.sync()          # pick up anything just saved in Excel
    except Exception:
        current_app.logger.exception("players file sync failed")
        db.session.rollback()
    rows = db.session.scalars(db.select(Player).order_by(Player.instrument_key, Player.priority_rank, Player.id)).all()
    groups: dict[str, list[Player]] = {}
    for p in rows:
        groups.setdefault(p.instrument_key, []).append(p)
    ordered = sorted(groups.values(), key=lambda g: score_order(g[0].instrument))
    locator = current_app.extensions["orchestra"].locator
    unknown_zip = {p.id for p in rows if p.home_zip and locator.coords(p.home_zip) is None}
    # Two players with the same rank on one list: say so (the one added first is asked first).
    shared: dict[str, list[int]] = {}
    for g in ordered:
        counts: dict[int, int] = {}
        for p in g:
            counts[p.priority_rank] = counts.get(p.priority_rank, 0) + 1
        dup = sorted(r for r, n in counts.items() if n > 1)
        if dup:
            shared[g[0].instrument] = dup
    not_found = set(routing.status()["not_found"])
    bad_address = {p.id for p in rows if routing.player_origin(p) in not_found}
    return render_template("admin/players.html", groups=ordered, instruments=_instruments(),
                           unknown_zip=unknown_zip, total=len(rows), pf=player_file.status(),
                           shared=shared, positions=POSITIONS, bad_address=bad_address)


def _players_changed() -> None:
    """After changing players in the app: write them to the linked players file."""
    try:
        player_file.sync(app_changed=True)
    except Exception:
        current_app.logger.exception("players file sync failed")
        db.session.rollback()
    st = player_file.status()
    if st and st["pending"] and st["wait"]:
        flash(f"Not saved to {st['name']} yet: {st['wait']}", "warn")


@bp.post("/players/file/link")
@login_required
def players_file_link():
    try:
        report = player_file.link(request.form.get("path", ""))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("admin.players"))
    st = player_file.status()
    flash(f"{st['name']} is now your live players file. From the file: {report.summary()}.", "ok")
    for line in report.lines()[:15]:
        flash(line, "warn" if line in report.problems or "inactive" in line else "ok")
    if st["error"]:
        flash(st["error"], "error")
    elif st["pending"] and st["wait"]:
        flash(f"The app's players aren't in the file yet: {st['wait']}", "warn")
    return redirect(url_for("admin.players"))


@bp.post("/players/file/unlink")
@login_required
def players_file_unlink():
    st = player_file.status()
    player_file.unlink()
    if st:
        flash(f"{st['name']} is no longer linked. The file and your players are both left as they are.", "ok")
    return redirect(url_for("admin.players"))


@bp.post("/players/file/sync")
@login_required
def players_file_sync():
    report = player_file.sync(force=True)
    st = player_file.status()
    if st is None:
        return redirect(url_for("admin.players"))
    if st["error"]:
        flash(st["error"], "error")
    else:
        flash(f"Checked {st['name']}: {report.summary() if report else 'no changes'}."
              + (f" Not saved to the file yet: {st['wait']}" if st["pending"] and st["wait"] else ""),
              "warn" if st["pending"] else "ok")
    return redirect(url_for("admin.players"))


@bp.post("/players/file/open")
@login_required
def players_file_open():
    path = player_file.linked_path()
    if path is None or not path.is_file():
        flash("The players file can't be found. Link it again.", "error")
    elif hasattr(os, "startfile"):
        try:
            os.startfile(str(path))           # noqa: S606 - the linked file, on this PC
        except OSError as e:
            flash(f"Couldn't open {path.name}: {e.strerror or e}", "error")
    elif sys.platform == "darwin":
        import subprocess
        try:
            subprocess.run(["open", str(path)], check=True, timeout=30)   # noqa: S603,S607 - opens it in Excel
        except (OSError, subprocess.SubprocessError) as e:
            flash(f"Couldn't open {path.name}: {e}", "error")
    else:
        flash(f"Open it yourself: {path}", "warn")
    return redirect(url_for("admin.players"))


@bp.get("/players/file/status")
@login_required
def players_file_status():
    try:
        player_file.sync()          # the scheduler does this too; this keeps it quick while you watch
    except Exception:
        current_app.logger.exception("players file sync failed")
        db.session.rollback()
    st = player_file.status()
    if st is None:
        return {"linked": False}
    return {"linked": True, "changes": st["changes"], "pending": st["pending"], "wait": st["wait"],
            "error": st["error"]}


def _player_from_form(form, errors: list[str]) -> dict:
    data = {
        "name": form.get("name", "").strip(),
        "instrument": normalize_instrument(form.get("instrument", "")),
        "email": form.get("email", "").strip().lower(),
        "home_zip": None,
        "address": " ".join(form.get("address", "").split()) or None,
        "core": form.get("core") == "on",
        "position": form.get("position") if form.get("position") in POSITIONS else "section",
    }
    if not data["name"]:
        errors.append("Name is required.")
    if not data["instrument"]:
        errors.append("Instrument is required.")
    if "@" not in data["email"]:
        errors.append("A valid email is required.")
    z = form.get("home_zip", "").strip()
    if not z and data["address"]:
        m = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", data["address"])     # the zip at the end of the address
        z = m.group(1) if m else ""
    if z:
        data["home_zip"] = normalize_zip(z)
        if not data["home_zip"]:
            errors.append("Home zip must be a 5-digit US zip code.")
    r = form.get("priority_rank", "").strip()
    if r:
        try:
            data["priority_rank"] = int(r)
            if data["priority_rank"] < 1:
                raise ValueError
        except ValueError:
            errors.append("Rank must be a whole number, 1 or more.")
    return data


def _make_room(p: Player) -> list[Player]:
    """p just took a rank someone else on its list has: move them (and anyone they then bump
    into) down one. Returns the players moved."""
    others = db.session.scalars(
        db.select(Player).where(Player.instrument_key == p.instrument_key, Player.id != p.id,
                                Player.priority_rank >= p.priority_rank)
        .order_by(Player.priority_rank, Player.id)).all()
    moved, cur = [], p.priority_rank
    for o in others:
        if o.priority_rank > cur:
            break                       # a gap: nobody further down needs to move
        o.priority_rank = cur + 1
        cur = o.priority_rank
        moved.append(o)
    return moved


def _moved_note(moved: list[Player]) -> str:
    if not moved:
        return ""
    names = ", ".join(o.name for o in moved[:4]) + (f" and {len(moved) - 4} more" if len(moved) > 4 else "")
    return f" Moved {names} down one to make room."


@bp.post("/players")
@login_required
def player_add():
    errors: list[str] = []
    data = _player_from_form(request.form, errors)
    if not errors and "priority_rank" not in data:
        cur = db.session.scalar(db.select(func.max(Player.priority_rank))
                                .where(Player.instrument_key == instrument_key(data["instrument"])))
        data["priority_rank"] = (cur or 0) + 1
    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("admin.players"))
    p = Player(**data)
    db.session.add(p)
    try:
        db.session.flush()
        moved = _make_room(p)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(f"{data['email']} is already on the {data['instrument']} list.", "error")
        return redirect(url_for("admin.players"))
    _players_changed()
    flash(f"Added {data['name']} ({data['instrument']} #{data['priority_rank']})." + _moved_note(moved)
          + " Upcoming concerts with open seats will pick them up on the next check.", "ok")
    return redirect(url_for("admin.players") + f"#i-{instrument_key(data['instrument'])}")


@bp.post("/players/<int:player_id>")
@login_required
def player_edit(player_id):
    p = db.get_or_404(Player, player_id)
    errors: list[str] = []
    data = _player_from_form(request.form, errors)
    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("admin.players"))
    old_place = (p.instrument_key, p.priority_rank)
    p.name, p.email, p.home_zip = data["name"], data["email"], data["home_zip"]
    p.address, p.core, p.position = data["address"], data["core"], data["position"]
    p.set_instrument(data["instrument"])
    if "priority_rank" in data:
        p.priority_rank = data["priority_rank"]
    p.active = request.form.get("active") == "on"
    try:
        db.session.flush()
        moved = _make_room(p) if (p.instrument_key, p.priority_rank) != old_place else []
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(f"{data['email']} is already on the {data['instrument']} list.", "error")
        return redirect(url_for("admin.players"))
    _players_changed()
    flash(f"Saved {p.name}." + _moved_note(moved), "ok")
    return redirect(url_for("admin.players") + f"#i-{p.instrument_key}")


@bp.post("/players/<int:player_id>/delete")
@login_required
def player_delete(player_id):
    p = db.get_or_404(Player, player_id)
    if db.session.scalar(db.select(func.count()).where(Invitation.player_id == p.id)):
        flash(f"{p.name} has invitation history, so they can't be deleted. Untick 'active' instead "
              "and they won't be invited again.", "error")
        return redirect(url_for("admin.players"))
    name = p.name
    db.session.delete(p)
    db.session.commit()
    _players_changed()
    flash(f"Deleted {name}.", "ok")
    return redirect(url_for("admin.players"))


@bp.post("/players/import")
@login_required
def player_import():
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose an Excel (.xlsx) or CSV file to import.", "error")
        return redirect(url_for("admin.players"))
    raw = f.read()
    name = f.filename.lower()
    if name.endswith(".xls"):
        flash("That's an old-style .xls file. In Excel, use File > Save As > Excel Workbook (.xlsx), "
              "then import the .xlsx.", "error")
        return redirect(url_for("admin.players"))
    if name.endswith((".xlsx", ".xlsm")) or raw[:2] == b"PK":
        report = excel.import_xlsx(raw)
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
        report = import_players(text)
    if report.created or report.updated:
        _players_changed()
    flash(f"Import: {report.created} added, {report.updated} updated.",
          "ok" if not report.errors else "warn")
    for e in report.errors[:20]:
        flash(e, "error")
    if len(report.errors) > 20:
        flash(f"...and {len(report.errors) - 20} more problems.", "error")
    return redirect(url_for("admin.players"))


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(data: bytes, filename: str):
    safe = "".join(ch if ch.isalnum() or ch in " -_." else "_" for ch in filename).strip() or "export.xlsx"
    return data, 200, {"Content-Type": XLSX, "Content-Disposition": f'attachment; filename="{safe}"',
                       "Cache-Control": "no-store"}


@bp.get("/players/template.xlsx")
@login_required
def player_template():
    """The players workbook, filled with the current players: fill it in, then link it."""
    return _xlsx(player_file.template_bytes(), "Players.xlsx")


@bp.get("/players/export.xlsx")
@login_required
def players_export():
    return _xlsx(excel.export_players(), f"Players {date.today():%Y-%m-%d}.xlsx")


@bp.get("/concerts/<int:concert_id>/export.xlsx")
@login_required
def concert_export(concert_id):
    c = db.get_or_404(Concert, concert_id)
    return _xlsx(excel.export_concert(c), f"{c.name} {c.date:%Y-%m-%d}.xlsx")


@bp.get("/payroll.xlsx")
@login_required
def payroll_export():
    def d(name):
        try:
            return date.fromisoformat(request.args.get(name, ""))
        except ValueError:
            return None
    start, end = d("from"), d("to")
    label = f"{start or 'start'} to {end or 'end'}" if (start or end) else f"all {date.today():%Y-%m-%d}"
    return _xlsx(excel.export_payroll(start, end), f"Payroll {label}.xlsx")


# --------------------------------------------------------------------------- answers by hand

@bp.post("/invitations/<int:inv_id>/mark")
@login_required
def invitation_mark(inv_id):
    """Record an answer you got some other way (phone, text, in person)."""
    inv = db.get_or_404(Invitation, inv_id)
    action = request.form.get("action")
    if action not in ("accept", "decline"):
        abort(400)
    result = invites.respond(inv.token, accept=(action == "accept"))
    msg = {
        "accepted": f"{inv.player.name} marked as accepted. A confirmation email was sent.",
        "declined": f"{inv.player.name} marked as declined. The next player was invited.",
        "expired": f"{inv.player.name}'s invitation had already expired; the spot moved on.",
    }.get(result.outcome, f"{inv.player.name}: {result.outcome.replace('_', ' ')}.")
    flash(msg, "ok" if result.outcome in ("accepted", "declined") else "warn")
    return redirect(url_for("admin.concert", concert_id=inv.concert_id) + f"#slot-{inv.slot_id}")


# --------------------------------------------------------------------------- inbox

@bp.get("/inbox")
@login_required
def inbox():
    review = db.session.scalars(db.select(InboxItem).where(InboxItem.state == "review")
                                .order_by(InboxItem.received_at)).all()
    recent = db.session.scalars(db.select(InboxItem).where(InboxItem.state != "review")
                                .order_by(InboxItem.received_at.desc()).limit(100)).all()
    return render_template("admin/inbox.html", review=review, recent=recent,
                           enabled=replies.inbox_enabled(),
                           last_check=settings_mod.get_state("INBOX_LAST_CHECK"),
                           last_error=settings_mod.get_state("INBOX_LAST_ERROR"))


@bp.post("/inbox/check")
@login_required
def inbox_check():
    if not replies.inbox_enabled():
        flash("Reading replies needs Gmail set up on the Settings page.", "error")
        return redirect(url_for("admin.inbox"))
    try:
        stats = replies.check_inbox()
    except EmailError as e:
        flash(f"Couldn't read the inbox: {e}", "error")
        return redirect(url_for("admin.inbox"))
    invites.retry_unsent()
    invites.expire_overdue()
    flash(f"Inbox checked: {stats['read']} new repl{'y' if stats['read'] == 1 else 'ies'}, "
          f"{stats.get('applied', 0)} applied, {stats.get('review', 0)} need you.", "ok")
    return redirect(request.form.get("next") or url_for("admin.inbox"))


@bp.post("/inbox/<int:item_id>")
@login_required
def inbox_resolve(item_id):
    item = db.get_or_404(InboxItem, item_id)
    action = request.form.get("action")
    if action not in ("accept", "decline", "dismiss"):
        abort(400)
    outcome = replies.resolve(item, action)
    flash(f"Done: {outcome.replace('_', ' ')}.", "ok")
    return redirect(url_for("admin.inbox"))


# --------------------------------------------------------------------------- settings

TIMEZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix",
             "America/Los_Angeles", "America/Anchorage", "Pacific/Honolulu"]


@bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings_page():
    cfg = current_app.config
    if request.method == "POST":
        f = request.form
        errors = []
        values = {
            "ORG_NAME": f.get("ORG_NAME", "").strip() or "The Orchestra",
            "SENDER_NAME": f.get("SENDER_NAME", "").strip(),
            "TIMEZONE": f.get("TIMEZONE", cfg["TIMEZONE"]),
            "EMAIL_BACKEND": f.get("EMAIL_BACKEND", "gmail"),
            "GMAIL_ADDRESS": f.get("GMAIL_ADDRESS", "").strip().lower(),
        }
        if values["TIMEZONE"] not in TIMEZONES:
            errors.append("Pick a time zone from the list.")
        if values["EMAIL_BACKEND"] not in ("gmail", "test") and values["EMAIL_BACKEND"] != cfg.get("EMAIL_BACKEND"):
            errors.append("Pick Gmail or Test mode.")
        try:
            rf = float(f.get("ROAD_FACTOR", "1.2"))
            if not 1.0 <= rf <= 2.0:
                raise ValueError
            values["ROAD_FACTOR"] = rf
        except ValueError:
            errors.append("Road factor must be a number between 1.0 and 2.0.")
        pw = f.get("GMAIL_APP_PASSWORD", "")
        if pw.strip():
            from ..gmail import clean_app_password
            cleaned = clean_app_password(pw)
            if len(cleaned) != 16 or not cleaned.isalpha():
                errors.append("A Gmail app password is 16 letters (Google shows it in 4 groups of 4). "
                              "Your normal Gmail password won't work here.")
            else:
                values["GMAIL_APP_PASSWORD"] = cleaned
        if f.get("forget_password"):
            values["GMAIL_APP_PASSWORD"] = ""
        if values["GMAIL_ADDRESS"] and "@" not in values["GMAIL_ADDRESS"]:
            errors.append("That Gmail address doesn't look right.")
        for key, label in (("MILEAGE_RATE", "Travel reimbursement per mile"), ("MILEAGE_MIN", "Minimum miles"),
                           ("DOUBLING_PAY", "Doubling"), ("TRIPLING_PAY", "Tripling"), ("CARTAGE_PAY", "Cartage")):
            values[key] = _num(_dec(f.get(key), label, errors))
        if f.get("MILEAGE_MAX", "").strip():
            mx = _dec(f.get("MILEAGE_MAX"), "Maximum miles", errors)
            values["MILEAGE_MAX"] = _num(mx)
            if mx and Decimal(values["MILEAGE_MIN"]) >= mx:
                errors.append("Maximum miles must be more than the minimum (or blank for no maximum).")
        else:
            values["MILEAGE_MAX"] = ""
        values["MILEAGE_MODE"] = "all" if f.get("MILEAGE_MODE") == "all" else "over"
        values["MILEAGE_ROUND_TRIP"] = "1" if f.get("MILEAGE_ROUND_TRIP") == "1" else "0"
        values["CARTAGE_INSTRUMENTS"] = ", ".join(s.strip() for s in f.get("CARTAGE_INSTRUMENTS", "").split(",")
                                                  if s.strip())
        gkey = f.get("GOOGLE_MAPS_KEY", "").strip()
        if gkey:
            if not re.fullmatch(r"[A-Za-z0-9_\-]{20,80}", gkey):
                errors.append("That doesn't look like a Google Maps API key (they start with AIza).")
            else:
                values["GOOGLE_MAPS_KEY"] = gkey
        if f.get("forget_google_key"):
            values["GOOGLE_MAPS_KEY"] = ""
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("admin.settings_page"))
        changed_account = values["GMAIL_ADDRESS"] != cfg.get("GMAIL_ADDRESS", "")
        changed_maps = "GOOGLE_MAPS_KEY" in values and values["GOOGLE_MAPS_KEY"] != cfg.get("GOOGLE_MAPS_KEY", "")
        settings_mod.save(current_app, values)
        if changed_maps:
            routing.forget()            # look every route up again with the other service
        settings_mod.save_contacts([
            {"name": r["contact_name"], "role": r["contact_role"], "email": r["contact_email"],
             "phone": r["contact_phone"]}
            for r in _rows(f, "contact_name", "contact_role", "contact_email", "contact_phone")])
        current_app.extensions["orchestra"].locator.road_factor = values["ROAD_FACTOR"]
        if changed_account:
            for k in ("INBOX_UIDVALIDITY", "INBOX_LAST_UID", "INBOX_LAST_ERROR"):
                settings_mod.set_state(k, "")
        flash("Settings saved.", "ok")
        return redirect(url_for("admin.settings_page"))
    pay = settings_mod.pay_settings()
    return render_template("admin/settings.html", cfg=cfg, timezones=TIMEZONES,
                           has_password=bool(cfg.get("GMAIL_APP_PASSWORD")),
                           contacts=settings_mod.contacts(), version=__version__,
                           pay={k: (_num(v) if isinstance(v, Decimal) else v) for k, v in pay.items()},
                           has_maps_key=bool(cfg.get("GOOGLE_MAPS_KEY")), routes=routing.status())


@bp.post("/settings/test-email")
@login_required
def settings_test_email():
    cfg = current_app.config
    to = request.form.get("to", "").strip() or cfg.get("GMAIL_ADDRESS", "")
    if "@" not in to:
        flash("Enter an address to send the test to.", "error")
        return redirect(url_for("admin.settings_page"))
    try:
        current_app.extensions["orchestra"].mailer.send(EmailMessage(
            to=to, subject=f"{cfg['ORG_NAME']}: test email",
            text="If you can read this, Orchestra Personnel can send email from this account."))
        db.session.commit()
    except EmailError as e:
        flash(f"Test email failed: {e}", "error")
        return redirect(url_for("admin.settings_page"))
    where = "the Test emails list" if cfg.get("EMAIL_BACKEND") == "test" else to
    flash(f"Test email sent to {where}.", "ok")
    if replies.inbox_enabled():
        try:
            current_app.extensions["orchestra"].inbox().fetch_new("", None, utcnow())
            flash("Reading the inbox works too.", "ok")
        except EmailError as e:
            flash(f"Sending works, but reading the inbox failed: {e}", "error")
    return redirect(url_for("admin.settings_page"))


@bp.get("/settings/backup")
@login_required
def settings_backup():
    """Download a consistent copy of the database (SQLite only)."""
    import sqlite3
    import tempfile
    from pathlib import Path
    url = db.engine.url
    if url.get_backend_name() != "sqlite" or not url.database:
        flash("Backups from here only work with the built-in database.", "error")
        return redirect(url_for("admin.settings_page"))
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "backup.db"
        src = sqlite3.connect(url.database)
        try:
            out = sqlite3.connect(dest)
            with out:
                src.backup(out)
            out.close()
        finally:
            src.close()
        data = dest.read_bytes()
    return data, 200, {"Content-Type": "application/octet-stream",
                       "Content-Disposition": f'attachment; filename="Orchestra backup {date.today():%Y-%m-%d}.db"',
                       "Cache-Control": "no-store"}


@bp.get("/test-emails")
@login_required
def test_emails():
    rows = db.session.scalars(db.select(TestEmail).order_by(TestEmail.id.desc()).limit(200)).all()
    return render_template("admin/test_emails.html", rows=rows)


@bp.get("/test-emails/<int:email_id>/view")
@login_required
def test_email_view(email_id):
    """The email as the player would see it (shown in a sandboxed frame: no scripts)."""
    row = db.get_or_404(TestEmail, email_id)
    if not row.html:
        abort(404)
    resp = current_app.response_class(row.html, mimetype="text/html")
    resp.headers["Content-Security-Policy"] = "sandbox allow-popups allow-popups-to-escape-sandbox; script-src 'none'"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@bp.post("/test-emails/clear")
@login_required
def test_emails_clear():
    db.session.execute(db.delete(TestEmail))
    db.session.commit()
    flash("Test emails cleared.", "ok")
    return redirect(url_for("admin.test_emails"))
