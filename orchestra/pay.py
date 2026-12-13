"""What a player is paid for a concert.

    fee (by position: section / core section / principal / associate concertmaster / concertmaster)
  + mileage (rate x the miles paid, see _paid_miles)
  + doubling or tripling, + cartage (amounts from Settings)

Miles are driving miles from the player's home address when they've been looked up
(routing.py), otherwise the zip-code estimate.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from .geo import ZipLocator
from .models import Concert, Player

CENT = Decimal("0.01")
ZERO = Decimal("0")


@dataclass(frozen=True)
class Compensation:
    base_pay: Decimal              # the fee for this position
    miles: Decimal | None          # counted miles (one way, or there and back); None if unknown
    paid_miles: Decimal            # the miles mileage is paid for
    mileage_pay: Decimal
    total: Decimal
    position: str = "section"
    core: bool = False
    miles_source: str = ""         # driving | estimate | ""
    doubling: int = 0              # 0, 2 (doubling) or 3 (tripling)
    doubling_pay: Decimal = ZERO
    cartage: bool = False
    cartage_pay: Decimal = ZERO

    @property
    def distance_known(self) -> bool:
        return self.miles is not None

    @property
    def extras(self) -> Decimal:
        return self.doubling_pay + self.cartage_pay

    @property
    def position_label(self) -> str:
        from .models import POSITIONS
        label = POSITIONS.get(self.position, "Section")
        return "Section (core)" if self.position == "section" and self.core else label


def fee(concert: Concert, position: str, core: bool) -> Decimal:
    base = Decimal(concert.base_pay or 0)
    rate = {"cm": concert.pay_cm, "assoc_cm": concert.pay_assoc_cm, "principal": concert.pay_principal,
            "section": concert.pay_section_core if core else None}.get(position)
    return Decimal(rate if rate is not None else base).quantize(CENT)


def _paid_miles(miles: Decimal, concert: Concert, mode: str) -> Decimal:
    """Nothing under the minimum. Over it: the miles above the minimum (mode 'over') or all of
    them (mode 'all'), counting no more than the maximum."""
    low = Decimal(concert.mileage_threshold or 0)
    high = Decimal(concert.mileage_max) if concert.mileage_max else None
    if miles <= low:
        return ZERO
    counted = min(miles, high) if high is not None else miles
    return max(ZERO, counted - low) if mode == "over" else counted


def cartage_default(instrument: str, names: list[str]) -> bool:
    from . import instrumentation as instr
    key = " ".join((instrument or "").lower().split())
    canon = instr.canonical(key)
    for n in names:
        k = " ".join(n.lower().split())
        if k == key or (canon is not None and instr.canonical(k) == canon):
            return True
    return False


def compensation(concert: Concert, player: Player, locator: ZipLocator, *, position: str | None = None,
                 doubling: int | None = None, cartage: bool | None = None, instrument: str | None = None,
                 settings: dict | None = None) -> Compensation:
    from . import routing
    from .settings import pay_settings

    s = settings or pay_settings()
    core = bool(getattr(player, "core", False))
    pos = position or getattr(player, "position", None) or "section"
    base = fee(concert, pos, core)

    miles, source = routing.driving_miles(player, concert) if getattr(player, "address", None) else None, ""
    if miles is not None:
        source = "driving"
    else:
        raw = locator.distance_miles(getattr(player, "home_zip", None), concert.venue_zip)
        if raw is not None:
            miles, source = Decimal(str(round(raw, 1))), "estimate"
    paid = mileage_pay = ZERO
    if miles is not None:
        if s["MILEAGE_ROUND_TRIP"]:
            miles = miles * 2
        paid = _paid_miles(miles, concert, s["MILEAGE_MODE"])
        mileage_pay = (Decimal(concert.mileage_rate or 0) * paid).quantize(CENT, ROUND_HALF_UP)

    dbl = doubling if doubling in (2, 3) else 0
    dbl_pay = {2: s["DOUBLING_PAY"], 3: s["TRIPLING_PAY"]}.get(dbl, ZERO).quantize(CENT)
    inst = instrument or getattr(player, "instrument", "")
    cart = cartage if cartage is not None else cartage_default(inst, s["CARTAGE_INSTRUMENTS"])
    cart_pay = s["CARTAGE_PAY"].quantize(CENT) if cart else ZERO
    return Compensation(base, miles, paid, mileage_pay, base + mileage_pay + dbl_pay + cart_pay,
                        position=pos, core=core, miles_source=source, doubling=dbl, doubling_pay=dbl_pay,
                        cartage=cart, cartage_pay=cart_pay)


def for_invitation(inv, locator: ZipLocator, settings: dict | None = None) -> Compensation:
    """Pay for one invitation, with this concert's position, doubling and cartage choices."""
    return compensation(inv.concert, inv.player, locator, position=getattr(inv, "position", None),
                        doubling=getattr(inv, "doubling", None), cartage=getattr(inv, "cartage", None),
                        instrument=inv.slot.instrument, settings=settings)
