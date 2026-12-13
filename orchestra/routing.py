"""Driving miles from a player's home address to a concert's venue.

Each route is looked up once and kept in the distance_cache table. Pay pages only ever read
the cache (fast, works offline); a background job (`refresh`, run by the scheduler) looks up
routes that aren't there yet. Until a route is known, pay uses the zip-code estimate.

Where the miles come from:
  - Google Maps (Routes API) when a Google Maps API key is saved in Settings;
  - otherwise free public services: the US Census geocoder turns each address into a map
    point, and OpenStreetMap's routing server (OSRM) measures the drive between them.
Either way, the addresses are sent to that service. Nothing else is.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from decimal import Decimal

from flask import current_app

from .clock import utcnow
from .extensions import db
from .models import Concert, DistanceCache, Player

log = logging.getLogger(__name__)

USER_AGENT = "OrchestraPersonnel/1.6 (desktop app; driving distances for mileage pay)"
METERS_PER_MILE = 1609.344
CENSUS = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
OSRM = "https://router.project-osrm.org/route/v1/driving/"
GOOGLE = "https://routes.googleapis.com/directions/v2:computeRoutes"
RETRY_FAILED_AFTER = timedelta(days=1)
PER_RUN = 25                     # routes looked up per background run, about 1 a second


class RouteError(Exception):
    pass


def clean(address: str | None) -> str:
    return " ".join((address or "").replace("\n", ", ").split())


def player_origin(player) -> str | None:
    """The player's home address, with the zip added if the address doesn't end with one."""
    addr = clean(getattr(player, "address", None))
    if not addr:
        return None
    z = getattr(player, "home_zip", None)
    if z and not re.search(r"\b\d{5}(?:-\d{4})?\s*$", addr):
        addr = f"{addr} {z}"
    return addr


def venue_destination(concert) -> str | None:
    addr = clean(getattr(concert, "venue_address", None))
    if not addr:
        return None
    z = getattr(concert, "venue_zip", None)
    if z and z not in addr:
        addr = f"{addr} {z}"
    return addr


def _key(s: str) -> str:
    return clean(s).lower()


def cached(origin: str | None, destination: str | None) -> DistanceCache | None:
    if not origin or not destination:
        return None
    return db.session.scalar(db.select(DistanceCache).where(
        DistanceCache.origin == _key(origin), DistanceCache.destination == _key(destination)))


def driving_miles(player, concert) -> Decimal | None:
    """One-way driving miles if they've been looked up, else None."""
    row = cached(player_origin(player), venue_destination(concert))
    return row.miles if row is not None and row.miles is not None else None


# --------------------------------------------------------------------------- the services

def _get_json(url: str, data: dict | None = None, headers: dict | None = None, timeout: float = 20.0):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT, **(headers or {})})
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:     # noqa: S310 - fixed https hosts
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8")).get("error", {})
            msg = detail.get("message") if isinstance(detail, dict) else str(detail)
        except Exception:
            msg = ""
        raise RouteError(f"{e.code} {msg or e.reason}".strip()) from e
    except (OSError, ValueError) as e:
        raise RouteError(f"couldn't reach the map service ({e})") from e


def geocode(address: str, fetch=_get_json) -> tuple[float, float]:
    """(lat, lon) of a US street address, from the Census geocoder."""
    q = urllib.parse.urlencode({"address": address, "benchmark": "Public_AR_Current", "format": "json"})
    res = fetch(f"{CENSUS}?{q}")
    matches = (res.get("result") or {}).get("addressMatches") or []
    if not matches:
        raise RouteError("address not found")
    c = matches[0]["coordinates"]
    return float(c["y"]), float(c["x"])


def osm_miles(origin: str, destination: str, fetch=_get_json) -> Decimal:
    (lat1, lon1), (lat2, lon2) = geocode(origin, fetch), geocode(destination, fetch)
    res = fetch(f"{OSRM}{lon1:.6f},{lat1:.6f};{lon2:.6f},{lat2:.6f}?overview=false")
    if res.get("code") != "Ok" or not res.get("routes"):
        raise RouteError(f"no driving route found ({res.get('code')})")
    return Decimal(str(round(res["routes"][0]["distance"] / METERS_PER_MILE, 1)))


def google_miles(origin: str, destination: str, key: str, fetch=_get_json) -> Decimal:
    res = fetch(GOOGLE, {"origin": {"address": origin}, "destination": {"address": destination},
                         "travelMode": "DRIVE", "units": "IMPERIAL"},
                {"X-Goog-Api-Key": key, "X-Goog-FieldMask": "routes.distanceMeters"})
    routes = res.get("routes") or []
    if not routes or "distanceMeters" not in routes[0]:
        raise RouteError("Google found no driving route")
    return Decimal(str(round(routes[0]["distanceMeters"] / METERS_PER_MILE, 1)))


def look_up(origin: str, destination: str, fetch=_get_json) -> tuple[Decimal, str]:
    key = current_app.config.get("GOOGLE_MAPS_KEY", "")
    if key:
        return google_miles(origin, destination, key, fetch), "google"
    return osm_miles(origin, destination, fetch), "osm"


# --------------------------------------------------------------------------- keeping the cache filled

def wanted() -> list[tuple[str, str]]:
    """(home, venue) routes that pay needs: active players with an address, to the venue of every
    concert that hasn't happened yet."""
    from datetime import date
    venues = {d for c in db.session.scalars(db.select(Concert).where(Concert.date >= date.today()))
              if (d := venue_destination(c))}
    homes = {o for p in db.session.scalars(db.select(Player).where(Player.active.is_(True)))
             if (o := player_origin(p))}
    return sorted((o, v) for o in homes for v in venues)


def refresh(limit: int = PER_RUN, fetch=_get_json, pause: float = 1.0) -> dict:
    """Look up routes that aren't cached yet (and retry failed ones once a day). Commits."""
    now = utcnow()
    stats = {"looked_up": 0, "failed": 0}
    for origin, dest in wanted():
        if stats["looked_up"] + stats["failed"] >= limit:
            break
        row = cached(origin, dest)
        if row is not None and (row.miles is not None or now - row.updated_at < RETRY_FAILED_AFTER):
            continue
        if stats["looked_up"] + stats["failed"]:
            time.sleep(pause)            # be gentle with the free services
        if row is None:
            row = DistanceCache(origin=_key(origin), destination=_key(dest))
            db.session.add(row)
        try:
            row.miles, row.source = look_up(origin, dest, fetch)
            row.error = ""
            stats["looked_up"] += 1
        except RouteError as e:
            row.miles, row.error = None, str(e)[:500]
            stats["failed"] += 1
            log.info("driving miles for %s -> %s: %s", origin, dest, e)
        row.updated_at = now
        db.session.commit()
    return stats


def forget(origin_or_all: str | None = None) -> None:
    """Drop cached routes (all of them, e.g. after switching to Google), so they're looked up again."""
    q = db.delete(DistanceCache)
    if origin_or_all:
        q = q.where(DistanceCache.origin == _key(origin_or_all))
    db.session.execute(q)
    db.session.commit()


def status() -> dict:
    """For the Settings page: how many routes are known, and which addresses weren't found."""
    routes = wanted()
    known = failed = 0
    bad: list[str] = []
    for o, d in routes:
        row = cached(o, d)
        if row is None:
            continue
        if row.miles is not None:
            known += 1
        else:
            failed += 1
            if row.error and o not in bad:
                bad.append(o)
    return {"wanted": len(routes), "known": known, "failed": failed, "waiting": len(routes) - known - failed,
            "not_found": bad}


def run_job(app) -> None:
    """Scheduler entry point."""
    with app.app_context():
        try:
            refresh()
        except Exception:
            log.exception("driving distance lookup failed")
        finally:
            db.session.remove()
