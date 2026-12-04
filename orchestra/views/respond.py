"""Player-facing Accept / Decline pages. No login: the token in the link is the key.

The link in the email opens a confirmation page (GET), and only the button on
that page (POST) records the answer. Mail scanners and link previewers open
links automatically, so a GET must never accept or decline anything.
"""
from flask import Blueprint, abort, current_app, render_template

from .. import invites
from ..extensions import db
from ..models import Invitation, InvitationStatus as S
from ..pay import compensation

bp = Blueprint("respond", __name__, url_prefix="/r")


def _load(token: str) -> Invitation:
    inv = db.session.scalar(db.select(Invitation).where(Invitation.token == token))
    if inv is None:
        abort(404)
    return inv


def _ctx(inv: Invitation, **extra):
    return dict(
        inv=inv, concert=inv.concert, player=inv.player, slot=inv.slot,
        pay=compensation(inv.concert, inv.player, current_app.extensions["orchestra"].locator),
        org_name=current_app.config["ORG_NAME"], **extra,
    )


@bp.get("/<token>/<any(accept, decline):action>")
def confirm(token, action):
    inv = _load(token)
    expired = inv.status == S.EXPIRED or (
        inv.status == S.PENDING and inv.expires_at is not None and invites.utcnow() >= inv.expires_at)
    return render_template("respond/confirm.html", **_ctx(inv, action=action, expired=expired))


@bp.post("/<token>/<any(accept, decline):action>")
def submit(token, action):
    _load(token)
    result = invites.respond(token, accept=(action == "accept"))
    resp = render_template("respond/done.html", **_ctx(result.invitation, outcome=result.outcome))
    return resp, 200, {"Cache-Control": "no-store"}


@bp.after_request
def _no_index(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp
