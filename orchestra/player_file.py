"""The live players file: an Excel workbook kept in step with the Players page, both ways.

You link a file once (usually the downloaded template). From then on:
  - a change made in the app (add, edit, delete, import) is written to the file;
  - a change saved in Excel is read into the app within a few seconds (the
    scheduler polls the file; opening the Players page checks it too).

Rows are matched to players by the ID column the app fills in (or, for rows
without one, by instrument + email). Reading is a three-way merge against the
file as it was last read or written ("base"), so only what was actually changed
in the file is applied: a change made in the app while Excel had the file open
isn't undone when Excel saves its older copy of the other rows.

While Excel has the file open, app changes wait ("pending") and are written as soon as the
file is closed. Windows refuses to replace an open file; on a Mac nothing stops it, so the
app checks for the "~$" lock file Excel keeps next to an open workbook.
Extra columns you add (Phone, Notes...) are kept with their player's row.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import settings
from .clock import utcnow
from .csv_import import EMAIL_RE, _cell, header_key
from .extensions import db
from .geo import normalize_zip
from .models import POSITIONS, Invitation, Player, instrument_key, normalize_instrument, parse_position

log = logging.getLogger(__name__)

HEADERS = ["Instrument", "Rank", "Name", "Email", "Home zip", "Active", "ID", "Address", "Core", "Position"]
KEYS = ["instrument", "priority_rank", "name", "email", "home_zip", "active", "id", "address", "core", "position"]
FIELDS = ("name", "instrument", "email", "priority_rank", "home_zip", "active", "address", "core", "position")
# Added in 1.6: a file made before then doesn't have these columns. A missing column changes nothing
# (it's added the next time the app writes the file).
NEWER = ("address", "core", "position")
EXTENSIONS = (".xlsx", ".xlsm")

HEADER_FILL = PatternFill("solid", fgColor="2C4A6E")
HEADER_FONT = Font(bold=True, color="FFFFFF")
ID_FONT = Font(color="999999")

# settings-table keys
K_PATH = "PLAYERS_FILE"
K_BASE = "PLAYERS_FILE_BASE"        # {player id: fields} as the file had them when last read/written
K_STAMP = "PLAYERS_FILE_STAMP"      # mtime_ns:size when last read/written
K_HASH = "PLAYERS_FILE_HASH"        # sha256 of the bytes last read/written
K_PENDING = "PLAYERS_FILE_PENDING"  # "1": the app has changes the file doesn't have yet
K_WAIT = "PLAYERS_FILE_WAIT"        # why they're waiting (e.g. open in Excel)
K_ERROR = "PLAYERS_FILE_ERROR"      # a problem that stops syncing (file missing, header gone)
K_SYNCED = "PLAYERS_FILE_SYNCED"    # ISO time of the last successful read or write
K_REPORT = "PLAYERS_FILE_REPORT"    # JSON: what the last read changed
K_CHANGES = "PLAYERS_FILE_CHANGES"  # counter, bumped when a read changes players (pages reload)
ALL_KEYS = (K_PATH, K_BASE, K_STAMP, K_HASH, K_PENDING, K_WAIT, K_ERROR, K_SYNCED, K_REPORT, K_CHANGES)

_lock = threading.RLock()


class FileProblem(Exception):
    pass


# --------------------------------------------------------------------------- small helpers

def _get(key: str) -> str:
    return settings.get_state(key, "")


def _put(**values) -> None:
    """Set several state keys in one commit."""
    from .models import AppSetting
    for key, value in values.items():
        row = db.session.get(AppSetting, key)
        value = "" if value is None else str(value)
        if row is None:
            db.session.add(AppSetting(key=key, value=value))
        else:
            row.value = value
    db.session.commit()


def _stamp(st: os.stat_result) -> str:
    return f"{st.st_mtime_ns}:{st.st_size}"


def _fields(p: Player) -> dict:
    return {"name": p.name, "instrument": p.instrument, "email": p.email,
            "priority_rank": p.priority_rank, "home_zip": p.home_zip, "active": bool(p.active),
            "address": p.address or None, "core": bool(p.core), "position": p.position or "section"}


def _ordered_players() -> list[Player]:
    from .views.admin import score_order
    ps = db.session.scalars(db.select(Player)).all()
    return sorted(ps, key=lambda p: (score_order(p.instrument), p.priority_rank, p.id))


def _load_base() -> dict[int, dict] | None:
    raw = _get(K_BASE)
    if not raw:
        return None
    try:
        return {int(k): v for k, v in json.loads(raw).items()}
    except (ValueError, AttributeError):
        return None


def linked_path() -> Path | None:
    p = _get(K_PATH)
    return Path(p) if p else None


def _lock_file(path: Path) -> Path:
    return path.with_name("~$" + path.name)


# --------------------------------------------------------------------------- reading

@dataclass
class Row:
    line: int
    id: int | None
    fields: dict | None          # None when the row has a problem
    problem: str = ""
    key: tuple | None = None     # (instrument key, email), for rows without a usable ID


def _find_table(wb):
    """(sheet, header row number, [field key per column]) of the first sheet with a players table."""
    for ws in wb.worksheets:
        for idx, row in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True), start=1):
            keys = [header_key(c) if c is not None else None for c in row]
            if {"name", "instrument", "email"} <= set(keys):
                return ws, idx, keys
    return None, None, None


def _row(line: int, rec: dict) -> Row:
    rid = None
    if rec.get("id"):
        try:
            rid = int(float(rec["id"]))
        except ValueError:
            pass
    name = rec.get("name", "")
    inst = normalize_instrument(rec.get("instrument", ""))
    email = rec.get("email", "").strip().lower()
    key = (instrument_key(inst), email) if inst and email else None

    def bad(msg):
        return Row(line, rid, None, msg, key)

    if not (name and inst and email):
        return bad("name, instrument and email are all needed")
    if not EMAIL_RE.match(email):
        return bad(f"'{email}' doesn't look like an email address")
    rank = None
    if rec.get("priority_rank"):
        try:
            rank = int(float(rec["priority_rank"]))
        except ValueError:
            return bad(f"rank '{rec['priority_rank']}' isn't a number")
        if rank < 1:
            return bad("rank must be 1 or more")
    z = None
    if rec.get("home_zip"):
        z = normalize_zip(rec["home_zip"])
        if not z:
            return bad(f"zip '{rec['home_zip']}' isn't a 5-digit US zip code")
    active = rec.get("active", "").lower() not in ("0", "no", "false", "n", "inactive")
    fields = {"name": name, "instrument": inst, "email": email, "priority_rank": rank, "home_zip": z,
              "active": active}
    if "address" in rec:
        fields["address"] = " ".join(rec["address"].split()) or None
    if "core" in rec:
        fields["core"] = rec["core"].lower() not in ("0", "no", "false", "n", "")
    if "position" in rec:
        pos = parse_position(rec["position"])
        if pos is None:
            return bad(f"position '{rec['position']}' isn't Section, Principal, Associate concertmaster "
                       "or Concertmaster")
        fields["position"] = pos
    return Row(line, rid, fields, key=key)


def read_rows(data: bytes) -> list[Row]:
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise FileProblem(f"Couldn't open it as an Excel workbook ({type(e).__name__}).") from e
    try:
        ws, hdr, keys = _find_table(wb)
        if ws is None:
            raise FileProblem("Couldn't find the header row (Name, Instrument and Email columns) "
                              "in the first 15 rows of any sheet.")
        rows = []
        for line, values in enumerate(ws.iter_rows(min_row=hdr + 1, values_only=True), start=hdr + 1):
            rec: dict[str, str] = {}
            for k, v in zip(keys, values):
                if k and k not in rec:
                    rec[k] = _cell(v)
            if any(rec.values()):
                rows.append(_row(line, rec))
        return rows
    finally:
        wb.close()


# --------------------------------------------------------------------------- merging the file into the app

@dataclass
class Report:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.removed or self.deactivated)

    def summary(self) -> str:
        parts = [f"{len(v)} {w}" for v, w in ((self.added, "added"), (self.updated, "updated"),
                                              (self.removed, "removed"), (self.deactivated, "set inactive")) if v]
        return ", ".join(parts) or "no changes"

    def lines(self) -> list[str]:
        out = []
        for names, what in ((self.added, "Added"), (self.updated, "Updated"), (self.removed, "Removed")):
            if names:
                out.append(f"{what}: {', '.join(names[:12])}" + (f" and {len(names) - 12} more" if len(names) > 12 else ""))
        for n in self.deactivated:
            out.append(f"{n} was deleted from the file but has invitation history, so they're kept "
                       "as inactive (Active = No) instead.")
        return out + self.problems


def _current(p: Player, f: str):
    """A player's value as the file would show it (players from before 1.6 have core/position blank)."""
    v = getattr(p, f)
    if f == "core":
        return bool(v)
    if f == "position":
        return v or "section"
    if f == "address":
        return v or None
    return v


def _apply(p: Player, vals: dict, base: dict | None, by_key: dict, report: Report, line: int) -> None:
    """Copy the fields the file changed (all given ones when there's no base) onto p."""
    new = {}
    for f in FIELDS:
        if f not in vals:
            continue                    # the file has no such column (made before 1.6)
        v = vals[f]
        if base is None:
            if v is None:
                continue
        elif v == base.get(f) or (v is None and f == "priority_rank"):
            continue                    # the file didn't change this one
        if v != _current(p, f):
            new[f] = v
    if not new:
        return
    inst = new.get("instrument", p.instrument)
    email = new.get("email", p.email)
    key = (instrument_key(inst), email)
    old_key = (p.instrument_key, p.email)
    if key != old_key:
        other = by_key.get(key)
        if other is not None and other != p.id:
            report.problems.append(f"Row {line}: {email} is already on the {inst} list, so this row "
                                   "wasn't changed.")
            return
        by_key.pop(old_key, None)
        by_key[key] = p.id
    for f, v in new.items():
        if f == "instrument":
            p.set_instrument(v)
        else:
            setattr(p, f, v)
    report.updated.append(p.name)


def _merge(rows: list[Row], base: dict[int, dict] | None) -> tuple[Report, dict[int, dict]]:
    """Apply the file's rows to the database (not committed). Returns the report and the
    file's state as read (the next base, unless it's then rewritten)."""
    report = Report()
    players = {p.id: p for p in db.session.scalars(db.select(Player))}
    by_key = {(p.instrument_key, p.email): p.id for p in players.values()}
    if base and not rows:
        raise FileProblem("The players sheet in the file is empty, so nothing was changed. If you "
                          "really want to remove everyone, delete them on the Players page.")
    claimed: set[int] = set()
    as_read: dict[int, dict] = {}
    next_rank: dict[str, int] = {}

    for row in rows:
        pid = None
        if row.id in players and row.id not in claimed:
            pid = row.id
        elif row.key and by_key.get(row.key) not in claimed:
            pid = by_key.get(row.key)
        if row.problem:
            report.problems.append(f"Row {row.line}: {row.problem}, so "
                                   + ("it was put back the way it was." if pid else "it was left out."))
            if pid is not None:
                claimed.add(pid)
                if base and pid in base:
                    as_read[pid] = base[pid]
            continue
        vals = row.fields
        if pid is None:
            if base is not None and row.id is not None and row.id not in players and row.id in base:
                continue                # deleted in the app since the file last saw it
            key = instrument_key(vals["instrument"])
            rank = vals["priority_rank"]
            if rank is None:
                if key not in next_rank:
                    next_rank[key] = max([p.priority_rank for p in players.values()
                                          if p.instrument_key == key], default=0) + 1
                rank = next_rank[key]
                next_rank[key] += 1
            p = Player(name=vals["name"], instrument=vals["instrument"], email=vals["email"],
                       priority_rank=rank, home_zip=vals["home_zip"], active=vals["active"],
                       address=vals.get("address"), core=bool(vals.get("core")),
                       position=vals.get("position") or "section")
            db.session.add(p)
            db.session.flush()
            players[p.id] = p
            by_key[(p.instrument_key, p.email)] = p.id
            report.added.append(p.name)
            pid = p.id
        else:
            _apply(players[pid], vals, base.get(pid) if base is not None else None, by_key, report, row.line)
        claimed.add(pid)
        as_read[pid] = vals

    if base is not None:
        for pid in base:
            if pid in claimed or pid not in players:
                continue
            p = players[pid]            # its row was deleted from the file
            if db.session.scalar(db.select(db.func.count()).where(Invitation.player_id == pid)):
                if p.active:
                    p.active = False
                report.deactivated.append(p.name)
            else:
                db.session.delete(p)
                report.removed.append(p.name)
    db.session.flush()
    return report, as_read


# --------------------------------------------------------------------------- writing the app into the file

def _style_header(ws, hdr: int, ncols: int) -> None:
    for c in range(1, ncols + 1):
        cell = ws.cell(hdr, c)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(vertical="center")


def _new_workbook() -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Players"
    ws.append(HEADERS)
    _style_header(ws, 1, len(HEADERS))
    ws.freeze_panes = "A2"
    for letter, w in zip("ABCDEFGHIJ", (18, 7, 26, 32, 10, 8, 7, 40, 8, 22)):
        ws.column_dimensions[letter].width = w
    ws["G1"].comment = Comment("Filled in by Orchestra Personnel. Leave it blank for new players, "
                               "and don't change it.", "Orchestra Personnel")
    dv = DataValidation(type="list", formula1='"Yes,No"', allow_blank=True)
    dv.add("F2:F5000")
    dv.add("I2:I5000")
    ws.add_data_validation(dv)
    dv = DataValidation(type="list", formula1='"' + ",".join(POSITIONS.values()) + '"', allow_blank=True)
    dv.add("J2:J5000")
    ws.add_data_validation(dv)
    help_ws = wb.create_sheet("How to use")
    for line in (
        "One row per player per instrument list. Name, Instrument and Email are required.",
        "Rank: 1 is asked first. Leave it blank to put a new player at the bottom of their list.",
        "Home zip: used for mileage pay. Active: No = kept on file but never invited.",
        "Address: the player's home street address, e.g. 123 Main St, Tuscaloosa, AL 35401. With it, mileage",
        "  uses real driving miles instead of an estimate from the zip code.",
        "Core: Yes for core members (they get core section pay). Position: Section, Principal,",
        "  Associate concertmaster or Concertmaster (blank = Section); each has its own pay on the concert.",
        "Two players with the same rank on one list: the one added first is asked first.",
        "ID: filled in by the app. Leave it blank for new players and don't change it.",
        "",
        "To make this file live: save it, then on the Players page click 'Link file...' and pick it.",
        "After that, changes go both ways: edit players in the app and this file is updated;",
        "edit the file in Excel and save, and the app picks it up within a few seconds.",
        "The app can't write to the file while it's open in Excel; its changes are saved here when you close it.",
        "You can add your own columns (Phone, Notes...); they stay with each player's row.",
    ):
        help_ws.append([line])
    help_ws.column_dimensions["A"].width = 110
    return wb


def _fill(ws, hdr: int, col: dict[str, int], players: list[Player], extras: dict[int, dict[int, object]]) -> None:
    for i, p in enumerate(players):
        r = hdr + 1 + i
        vals = {"instrument": p.instrument, "priority_rank": p.priority_rank, "name": p.name, "email": p.email,
                "home_zip": p.home_zip or None, "active": "Yes" if p.active else "No", "id": p.id,
                "address": p.address or None, "core": "Yes" if p.core else "No",
                "position": POSITIONS.get(p.position or "section", "Section")}
        for k, v in vals.items():
            cell = ws.cell(r, col[k], v)
            if k == "home_zip":
                cell.number_format = "@"        # keep leading zeros
            elif k == "id":
                cell.font = ID_FONT
        for c, v in extras.get(p.id, {}).items():
            ws.cell(r, c, v)


def template_bytes() -> bytes:
    """A fresh players workbook, filled with the current players (empty if there are none)."""
    wb = _new_workbook()
    _fill(wb["Players"], 1, {k: i for i, k in enumerate(KEYS, start=1)}, _ordered_players(), {})
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _write(path: Path) -> bytes:
    """Rewrite the players table in `path` from the database, keeping everything else in the
    workbook (other sheets, formatting, extra columns). Returns the bytes written.
    Raises PermissionError while the file is open in Excel."""
    if sys.platform != "win32" and _lock_file(path).exists():
        raise PermissionError(f"{path.name} is open in Excel")        # Windows enforces this itself
    data = path.read_bytes()
    wb = load_workbook(io.BytesIO(data), keep_vba=path.suffix.lower() == ".xlsm")
    ws, hdr, keys = _find_table(wb)
    if ws is None:
        raise FileProblem("Couldn't find the header row (Name, Instrument and Email columns).")
    col: dict[str, int] = {}
    for i, k in enumerate(keys, start=1):
        if k in KEYS and k not in col:
            col[k] = i
    width = max(ws.max_column, len(keys))
    for k, h in zip(KEYS, HEADERS):
        if k not in col:                # e.g. a file of their own without Rank or ID columns
            width += 1
            col[k] = width
            cell = ws.cell(hdr, width, h)
            cell.fill, cell.font = HEADER_FILL, HEADER_FONT
    extra_cols = [c for c in range(1, width + 1) if c not in col.values()]

    players = _ordered_players()
    ids = {p.id for p in players}
    by_key = {(p.instrument_key, p.email): p.id for p in players}
    extras: dict[int, dict[int, object]] = {}   # player id -> {column: value} of columns we don't manage
    unfinished: list[list] = []                 # rows with a problem that aren't a player yet: keep as typed
    for r in range(hdr + 1, ws.max_row + 1):
        rec = {k: _cell(ws.cell(r, col[k]).value) for k in KEYS}
        if not any(rec.values()):
            continue
        row = _row(r, rec)
        pid = row.id if row.id in ids else (by_key.get(row.key) if row.key else None)
        if pid is None:
            if row.problem:
                unfinished.append([ws.cell(r, c).value for c in range(1, width + 1)])
            continue
        if extra_cols and pid not in extras:
            vals = {c: ws.cell(r, c).value for c in extra_cols}
            if any(v is not None for v in vals.values()):
                extras[pid] = vals

    if ws.max_row > hdr:
        ws.delete_rows(hdr + 1, ws.max_row - hdr)
    _fill(ws, hdr, col, players, extras)
    for i, values in enumerate(unfinished, start=hdr + 1 + len(players)):
        for c, v in enumerate(values, start=1):
            ws.cell(i, c, v)
    last = f"{get_column_letter(width)}{hdr + max(1, len(players) + len(unfinished))}"
    for t in ws.tables.values():
        t.ref = f"{t.ref.split(':')[0]}:{last}"
        if t.autoFilter is not None:
            t.autoFilter.ref = t.ref
    if ws.auto_filter.ref:
        ws.auto_filter.ref = f"{ws.auto_filter.ref.split(':')[0]}:{last}"

    buf = io.BytesIO()
    wb.save(buf)
    out = buf.getvalue()
    fd, tmp = tempfile.mkstemp(prefix=".~op-", suffix=path.suffix, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out)
        os.replace(tmp, path)           # PermissionError while Excel has the file open
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out


# --------------------------------------------------------------------------- syncing

def _record_written(path: Path, out: bytes) -> None:
    snap = {p.id: _fields(p) for p in _ordered_players()}
    _put(**{K_BASE: json.dumps(snap), K_HASH: hashlib.sha256(out).hexdigest(),
            K_STAMP: _stamp(path.stat()), K_PENDING: "", K_WAIT: "", K_ERROR: "",
            K_SYNCED: utcnow().isoformat()})


def _try_write(path: Path) -> bool:
    try:
        out = _write(path)
    except PermissionError:
        msg = ("It's open in Excel. Close it there and the app will save its changes to it."
               if _lock_file(path).exists() else
               "The app isn't allowed to change it right now (is it open in another program, "
               "or read-only?). The app will keep trying.")
        _put(**{K_PENDING: "1", K_WAIT: msg})
        return False
    except FileProblem as e:
        _put(**{K_PENDING: "1", K_ERROR: str(e)})
        return False
    _record_written(path, out)
    return True


def sync(app_changed: bool = False, force: bool = False) -> Report | None:
    """Bring the app and the linked file into step. Call with app_changed=True after changing
    players in the app. Returns what reading the file changed (None if it wasn't read)."""
    with _lock:
        path = linked_path()
        if path is None:
            return None
        if app_changed and _get(K_PENDING) != "1":
            _put(**{K_PENDING: "1"})
        try:
            st = path.stat()
        except OSError:
            _put(**{K_ERROR: f"Can't find the file any more. Was it moved, renamed or deleted? "
                              f"Link it again from its new place."})
            return None
        if _get(K_ERROR).startswith("Can't find the file"):
            _put(**{K_ERROR: ""})

        report = None
        if force or _stamp(st) != _get(K_STAMP):
            try:
                data = path.read_bytes()
            except OSError as e:
                _put(**{K_WAIT: f"Couldn't read it ({e.strerror or e}); trying again shortly."})
                return None
            digest = hashlib.sha256(data).hexdigest()
            if force or digest != _get(K_HASH):
                try:
                    rows = read_rows(data)
                    report, as_read = _merge(rows, _load_base())
                    db.session.commit()
                except FileProblem as e:
                    db.session.rollback()
                    _put(**{K_ERROR: str(e), K_STAMP: _stamp(st), K_HASH: digest})
                    return None
                except Exception:
                    db.session.rollback()
                    raise
                state = {K_BASE: json.dumps(as_read), K_STAMP: _stamp(st), K_HASH: digest, K_ERROR: "",
                         K_SYNCED: utcnow().isoformat()}
                if report.changed or report.problems:
                    state[K_REPORT] = json.dumps({"at": utcnow().isoformat(), "summary": report.summary(),
                                                  "lines": report.lines(), "problems": len(report.problems)})
                elif '"problems": 0' not in (_get(K_REPORT) or '"problems": 0'):
                    state[K_REPORT] = ""        # the problems it listed are fixed
                if report.changed:
                    state[K_CHANGES] = int(_get(K_CHANGES) or 0) + 1
                _put(**state)
                # Rewrite it if it doesn't match the app exactly (new rows need IDs, rows deleted
                # in the app, sorting, a problem row put back, changes made here meanwhile).
                written = [(r.id, r.fields) for r in rows if r.fields or r.problem]
                wanted = [(p.id, _fields(p)) for p in _ordered_players()]
                if written != wanted:
                    _put(**{K_PENDING: "1"})
                log.info("players file read: %s", report.summary())
            else:
                _put(**{K_STAMP: _stamp(st)})
        if _get(K_PENDING) == "1" and not _get(K_ERROR):
            _try_write(path)
        return report


def link(path_str: str) -> Report:
    """Make `path_str` the live players file and merge it in (nothing in the app is deleted)."""
    raw = (path_str or "").strip().strip('"').strip()
    if not raw:
        raise ValueError("Choose the players file to link.")
    path = Path(os.path.expandvars(raw)).expanduser()
    if path.suffix.lower() not in EXTENSIONS:
        raise ValueError("The players file needs to be an Excel workbook (.xlsx). In Excel use "
                         "File > Save As > Excel Workbook.")
    if not path.is_file():
        raise ValueError(f"There's no file at {path}.")
    try:
        read_rows(path.read_bytes())
    except FileProblem as e:
        raise ValueError(str(e)) from e
    except OSError as e:
        raise ValueError(f"Couldn't read {path.name}: {e.strerror or e}") from e
    with _lock:
        _put(**{K_PATH: str(path.resolve()), K_BASE: "", K_STAMP: "", K_HASH: "", K_PENDING: "1",
                K_WAIT: "", K_ERROR: "", K_REPORT: ""})
        report = sync(force=True)
    return report or Report()


def unlink() -> None:
    with _lock:
        _put(**{k: "" for k in ALL_KEYS if k != K_CHANGES})


def status() -> dict | None:
    path = linked_path()
    if path is None:
        return None
    try:
        report = json.loads(_get(K_REPORT) or "null")
        if report:
            report["at"] = datetime.fromisoformat(report["at"])
    except (ValueError, KeyError, TypeError):
        report = None
    synced = _get(K_SYNCED)
    return {
        "path": str(path), "name": path.name, "folder": str(path.parent),
        "pending": _get(K_PENDING) == "1", "wait": _get(K_WAIT), "error": _get(K_ERROR),
        "synced": datetime.fromisoformat(synced) if synced else None,
        "report": report, "changes": int(_get(K_CHANGES) or 0),
    }


def poll(app) -> None:
    """Scheduler job: pick up changes saved in Excel, and write waiting app changes."""
    with app.app_context():
        try:
            if linked_path() is not None:
                sync()
        except Exception:
            log.exception("players file sync failed")
        finally:
            db.session.remove()
