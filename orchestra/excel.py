"""Excel (.xlsx) import and export."""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

from flask import current_app
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .clock import utcnow
from .csv_import import ImportReport, header_key, import_records
from .extensions import db
from .models import Concert, Invitation, InvitationStatus as S, Player
from .pay import for_invitation
from .settings import pay_settings

MONEY = '"$"#,##0.00'
HEADER_FILL = PatternFill("solid", fgColor="2C4A6E")
HEADER_FONT = Font(bold=True, color="FFFFFF")


# --------------------------------------------------------------------------- import

def import_xlsx(data: bytes) -> ImportReport:
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # zipfile.BadZipFile, InvalidFileException, KeyError...
        return ImportReport(errors=[f"Couldn't open that Excel file ({type(e).__name__}). "
                                    "Save it as .xlsx and try again."])
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            # The header is the first row (within the top 15) naming name/instrument/email;
            # this skips title rows above the table.
            for idx, row in enumerate(rows[:15]):
                keys = {header_key(c) for c in row if c is not None}
                if {"name", "instrument", "email"} <= keys:
                    header = [str(c).strip() if c is not None else f"_col{i}" for i, c in enumerate(row)]
                    records = (dict(zip(header, r)) for r in rows[idx + 1:])
                    report = import_records(header, records, first_line=idx + 2)
                    if len(wb.worksheets) > 1:
                        report.errors = [f"[{ws.title}] {e}" for e in report.errors]
                    return report
        return ImportReport(errors=["Couldn't find a header row with Name, Instrument and Email columns "
                                    "in the first 15 rows of any sheet."])
    finally:
        wb.close()


# --------------------------------------------------------------------------- helpers

def _sheet(wb: Workbook, title: str, headers: list[str], first: bool = False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title[:31]
    ws.append(headers)
    for cell in ws[1]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"
    return ws


def _finish(ws, money_cols: tuple[str, ...] = (), widths: dict[str, int] | None = None):
    headers = [c.value for c in ws[1]]
    for i, h in enumerate(headers, start=1):
        letter = get_column_letter(i)
        longest = max((len(str(c.value)) for c in ws[letter] if c.value is not None), default=8)
        ws.column_dimensions[letter].width = min(max(10, longest + 2), 60)
        if h in money_cols:
            for c in ws[letter][1:]:
                c.number_format = MONEY
    if widths:
        for letter, w in widths.items():
            ws.column_dimensions[letter].width = w
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions


def _local(dt):
    if dt is None:
        return None
    from datetime import timezone
    from zoneinfo import ZoneInfo
    return dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(current_app.config["TIMEZONE"])).replace(tzinfo=None)


def _save(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _f(d: Decimal | None):
    return float(d) if d is not None else None


# --------------------------------------------------------------------------- exports

def export_players() -> bytes:
    from .views.admin import score_order
    wb = Workbook()
    ws = _sheet(wb, "Players", ["Instrument", "Rank", "Name", "Email", "Home zip", "Active", "Address", "Core",
                                "Position"], first=True)
    players = db.session.scalars(db.select(Player)).all()
    for p in sorted(players, key=lambda p: (score_order(p.instrument), p.priority_rank, p.id)):
        ws.append([p.instrument, p.priority_rank, p.name, p.email, p.home_zip or "", "Yes" if p.active else "No",
                   p.address or "", "Yes" if p.core else "No", p.position_label])
    for c in ws["E"][1:]:
        c.number_format = "@"          # keep leading zeros on zips
    _finish(ws)
    return _save(wb)


STATUS_LABEL = {S.ACCEPTED: "Accepted", S.PENDING: "Pending", S.DECLINED: "Declined", S.EXPIRED: "Expired / no reply"}
STATUS_ORDER = {S.ACCEPTED: 0, S.PENDING: 1, S.DECLINED: 2, S.EXPIRED: 3}


def export_concert(concert: Concert) -> bytes:
    from .views.admin import score_order
    locator = current_app.extensions["orchestra"].locator
    wb = Workbook()

    # Summary
    ws = _sheet(wb, "Summary", ["", ""], first=True)
    ws.delete_rows(1)
    rows = [
        ("Concert", concert.name), ("Date", concert.date), ("Venue zip", concert.venue_zip),
        ("Section pay", _f(concert.base_pay)), ("Mileage rate ($/mile)", _f(concert.mileage_rate)),
        ("Mileage: minimum miles", _f(concert.mileage_threshold)),
        ("Days to reply", concert.response_deadline_days),
        ("Repertoire", "\n".join(f"{i}. {p.label}" + (f"  [{p.instrumentation}]" if p.instrumentation else "")
                                 for i, p in enumerate(concert.pieces, 1)) or concert.repertoire or ""),
        ("Exported", _local(utcnow())),
        ("Venue", ", ".join(x for x in (concert.venue_name, concert.venue_address) if x)),
        ("Schedule", "\n".join(
            f"{s.day:%a %b} {s.day.day}  {s.kind_label}"
            + (f"  {s.start_time.strftime('%I:%M %p').lstrip('0')}" if s.start_time else "")
            + (f"-{s.end_time.strftime('%I:%M %p').lstrip('0')}" if s.end_time else "")
            + (f"  @ {s.place}" if s.place else "") + (f"  ({s.memo})" if s.memo else "")
            for s in concert.services)),
        ("Instrumentation", concert.instrumentation or ""),
    ]
    for r in rows:
        ws.append(list(r))
    for cell in ("B8", "B11"):
        ws[cell].alignment = Alignment(wrap_text=True, vertical="top")
    for c in ws["A"]:
        c.font = Font(bold=True)
    ws["B2"].number_format = "dddd, mmmm d, yyyy"
    ws["B4"].number_format = MONEY
    ws["B9"].number_format = "yyyy-mm-dd h:mm AM/PM"
    ws["B8"].alignment = Alignment(wrap_text=True, vertical="top")
    for label, v in (("Section pay, core members", concert.pay_section_core), ("Principal pay", concert.pay_principal),
                     ("Associate concertmaster pay", concert.pay_assoc_cm), ("Concertmaster pay", concert.pay_cm),
                     ("Mileage: maximum miles", concert.mileage_max)):
        if v is not None:
            ws.append([label, _f(v)])
            if "pay" in label:
                ws.cell(ws.max_row, 2).number_format = MONEY
    ws.append([])
    ws.append(["Instrument", "Needed", "Accepted", "Pending", "Still open"])
    hdr = ws.max_row
    for cell in ws[hdr]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
    invs = db.session.scalars(db.select(Invitation).where(Invitation.concert_id == concert.id)).all()
    for slot in sorted(concert.slots, key=lambda s: score_order(s.instrument)):
        mine = [i for i in invs if i.slot_id == slot.id]
        acc = sum(1 for i in mine if i.status == S.ACCEPTED)
        pen = sum(1 for i in mine if i.status == S.PENDING)
        ws.append([slot.instrument, slot.needed_count, acc, pen, max(0, slot.needed_count - acc - pen)])
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 50
    for col in "CDE":
        ws.column_dimensions[col].width = 12

    # Roster: everyone invited
    s = pay_settings()
    miles_head = "Miles (round trip)" if s["MILEAGE_ROUND_TRIP"] else "Miles (one way)"
    ws = _sheet(wb, "Roster", ["Instrument", "Status", "Rank", "Name", "Email", "Home zip", miles_head,
                               "Fee", "Mileage pay", "Total pay", "Invited", "Replied", "Reply due"])
    slot_name = {s.id: s.instrument for s in concert.slots}
    for inv in sorted(invs, key=lambda i: (score_order(slot_name[i.slot_id]), STATUS_ORDER[i.status],
                                           i.player.priority_rank)):
        pay = for_invitation(inv, locator, s)
        ws.append([slot_name[inv.slot_id], STATUS_LABEL[inv.status], inv.player.priority_rank, inv.player.name,
                   inv.player.email, inv.player.home_zip or "", _f(pay.miles), _f(pay.base_pay),
                   _f(pay.mileage_pay), _f(pay.total), _local(inv.sent_at), _local(inv.responded_at),
                   _local(inv.expires_at) if inv.status == S.PENDING else None])
    for col in "KLM":
        for c in ws[col][1:]:
            c.number_format = "yyyy-mm-dd h:mm AM/PM"
    _finish(ws, money_cols=("Fee", "Mileage pay", "Total pay"))

    # Payroll: accepted players only, with a total
    ws = _sheet(wb, "Payroll", PAYROLL_HEADERS(s))
    accepted = [i for i in invs if i.status == S.ACCEPTED]
    for inv in sorted(accepted, key=lambda i: (score_order(slot_name[i.slot_id]), i.player.priority_rank)):
        ws.append(_payroll_row(inv, for_invitation(inv, locator, s)))
    _payroll_total(ws, first_money="F", label_col=1)
    _finish(ws, money_cols=PAYROLL_MONEY)
    return _save(wb)


PAYROLL_MONEY = ("Fee", "Doubling", "Cartage", "Mileage pay", "Total pay")


def PAYROLL_HEADERS(s: dict) -> list[str]:          # noqa: N802 - reads like the constant it almost is
    miles = "Miles (round trip)" if s["MILEAGE_ROUND_TRIP"] else "Miles (one way)"
    return ["Name", "Email", "Instrument", "Position", miles, "Fee", "Doubling", "Cartage", "Mileage pay",
            "Total pay", "Miles from"]


def _payroll_row(inv, pay) -> list:
    dbl = {2: "Doubling", 3: "Tripling"}.get(pay.doubling)
    return [inv.player.name, inv.player.email, inv.slot.instrument, pay.position_label, _f(pay.miles),
            _f(pay.base_pay), _f(pay.doubling_pay) if dbl else None, _f(pay.cartage_pay) if pay.cartage else None,
            _f(pay.mileage_pay), _f(pay.total),
            {"driving": "Home address (driving)", "estimate": "Zip code (estimate)"}.get(pay.miles_source, "")]


def _payroll_total(ws, first_money: str, label_col: int) -> None:
    """A bold Total row summing the money columns (first_money and the four after it)."""
    if ws.max_row < 2:
        return
    n = ws.max_row
    start = ord(first_money) - ord("A")
    row = [None] * (start + 5)
    row[label_col - 1] = "Total"
    for i in range(5):
        col = chr(ord(first_money) + i)
        row[start + i] = f"=SUM({col}2:{col}{n})"
    ws.append(row)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)


def export_payroll(start: date | None = None, end: date | None = None) -> bytes:
    """Every accepted player across concerts (optionally within dates), plus totals per player."""
    locator = current_app.extensions["orchestra"].locator
    q = db.select(Concert).order_by(Concert.date)
    if start:
        q = q.where(Concert.date >= start)
    if end:
        q = q.where(Concert.date <= end)
    concerts = db.session.scalars(q).all()
    wb = Workbook()
    s = pay_settings()
    ws = _sheet(wb, "By concert", ["Date", "Concert"] + PAYROLL_HEADERS(s), first=True)
    per_player: dict[str, dict] = {}
    for c in concerts:
        if c.draft:
            continue
        invs = db.session.scalars(db.select(Invitation).where(Invitation.concert_id == c.id,
                                                              Invitation.status == S.ACCEPTED)).all()
        for inv in sorted(invs, key=lambda i: (i.slot.instrument, i.player.priority_rank)):
            pay = for_invitation(inv, locator, s)
            ws.append([c.date, c.name] + _payroll_row(inv, pay))
            agg = per_player.setdefault(inv.player.email, {"name": inv.player.name, "n": 0, "fee": Decimal(0),
                                                          "extras": Decimal(0), "mileage": Decimal(0)})
            agg["n"] += 1
            agg["fee"] += pay.base_pay
            agg["extras"] += pay.extras
            agg["mileage"] += pay.mileage_pay
    for c in ws["A"][1:]:
        c.number_format = "yyyy-mm-dd"
    _payroll_total(ws, first_money="H", label_col=2)
    _finish(ws, money_cols=PAYROLL_MONEY)

    ws = _sheet(wb, "By player", ["Name", "Email", "Concerts", "Fees", "Doubling and cartage", "Mileage pay",
                                  "Total pay"])
    for email, a in sorted(per_player.items(), key=lambda kv: kv[1]["name"].lower()):
        ws.append([a["name"], email, a["n"], _f(a["fee"]), _f(a["extras"]), _f(a["mileage"]),
                   _f(a["fee"] + a["extras"] + a["mileage"])])
    _finish(ws, money_cols=("Fees", "Doubling and cartage", "Mileage pay", "Total pay"))
    return _save(wb)
