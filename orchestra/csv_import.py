"""Player CSV import.

Required columns: name, instrument, email. Optional: priority_rank (or rank),
home_zip (or zip), active, address, core, position. Headers are case-insensitive.

A row whose (instrument, email) already exists updates that player. If
priority_rank is blank, the player goes to the bottom of that instrument's
list, in file order.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from sqlalchemy import func

from .extensions import db
from .geo import normalize_zip
from .models import Player, instrument_key, normalize_instrument, parse_position

ALIASES = {
    "name": "name", "player": "name", "full name": "name",
    "instrument": "instrument", "section": "instrument",
    "email": "email", "e-mail": "email", "email address": "email",
    "priority_rank": "priority_rank", "rank": "priority_rank", "priority": "priority_rank",
    "home_zip": "home_zip", "home zip": "home_zip", "zip": "home_zip", "priority rank": "priority_rank", "zip code": "home_zip", "zipcode": "home_zip",
    "postal code": "home_zip",
    "active": "active",
    "address": "address", "home address": "address", "street address": "address", "street": "address",
    "core": "core", "core member": "core", "core?": "core",
    "position": "position", "chair": "position", "role": "position",
    "id": "id", "player id": "id",      # the live players file's own column (player_file.py)
}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NO_WORDS = ("0", "no", "false", "n", "inactive", "")


def yes(value: str) -> bool:
    return str(value or "").strip().lower() not in NO_WORDS


def _cell(v) -> str:
    """CSV gives strings; Excel gives numbers/bools too (zip 2134.0, rank 1.0, TRUE)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


@dataclass
class ImportReport:
    created: int = 0
    updated: int = 0
    errors: list[str] = field(default_factory=list)


def import_players(text: str) -> ImportReport:
    """Import from CSV text."""
    if text.startswith("﻿"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return ImportReport(errors=["The file is empty."])
    return import_records(reader.fieldnames, reader, first_line=2)


def header_key(name) -> str | None:
    return ALIASES.get(" ".join(str(name or "").replace("_", " ").split()).lower()) \
        or ALIASES.get(str(name or "").strip().lower())


def import_records(fieldnames, records, first_line: int = 2) -> ImportReport:
    """records: iterable of {header: value} dicts, in file order."""
    report = ImportReport()
    colmap = {f: header_key(f) for f in fieldnames}
    have = set(colmap.values())
    missing = {"name", "instrument", "email"} - have
    if missing:
        report.errors.append(f"Missing column(s): {', '.join(sorted(missing))}. "
                             f"Found: {', '.join(str(f) for f in fieldnames if f)}")
        return report
    reader = records

    next_rank: dict[str, int] = {}

    def bottom_rank(key: str) -> int:
        if key not in next_rank:
            cur = db.session.scalar(
                db.select(func.max(Player.priority_rank)).where(Player.instrument_key == key))
            next_rank[key] = (cur or 0) + 1
        r = next_rank[key]
        next_rank[key] += 1
        return r

    for lineno, raw in enumerate(reader, start=first_line):
        row = {colmap[k]: _cell(v) for k, v in raw.items() if k in colmap and colmap[k]}
        if not any(row.values()):
            continue
        name, inst, email = row.get("name", ""), normalize_instrument(row.get("instrument", "")), row.get("email", "").lower()
        if not name or not inst or not email:
            report.errors.append(f"Line {lineno}: name, instrument and email are all required.")
            continue
        if not EMAIL_RE.match(email):
            report.errors.append(f"Line {lineno}: '{email}' doesn't look like an email address.")
            continue
        rank_s = row.get("priority_rank", "")
        rank = None
        if rank_s:
            try:
                rank = int(float(rank_s))
            except ValueError:
                report.errors.append(f"Line {lineno}: rank '{rank_s}' isn't a number.")
                continue
        zip_s = row.get("home_zip", "")
        z = normalize_zip(zip_s) if zip_s else None
        if zip_s and not z:
            report.errors.append(f"Line {lineno}: zip '{zip_s}' isn't a US zip code (imported without it).")
        active = row.get("active", "").lower() not in ("0", "no", "false", "n", "inactive")
        position = None
        if row.get("position"):
            position = parse_position(row["position"])
            if position is None:
                report.errors.append(f"Line {lineno}: position '{row['position']}' isn't Section, Principal, "
                                     "Associate concertmaster or Concertmaster (imported without it).")
        address = " ".join(row.get("address", "").split()) or None
        core = yes(row["core"]) if "core" in row else None

        key = instrument_key(inst)
        player = db.session.scalar(
            db.select(Player).where(Player.instrument_key == key, Player.email == email))
        if player:
            player.name = name
            if rank is not None:
                player.priority_rank = rank
            if z:
                player.home_zip = z
            if "active" in row and row["active"]:
                player.active = active
            if address:
                player.address = address
            if core is not None:
                player.core = core
            if position:
                player.position = position
            report.updated += 1
        else:
            db.session.add(Player(name=name, instrument=inst, email=email,
                                  priority_rank=rank if rank is not None else bottom_rank(key),
                                  home_zip=z, active=active, address=address, core=bool(core),
                                  position=position or "section"))
            report.created += 1
        db.session.flush()
    db.session.commit()
    return report
