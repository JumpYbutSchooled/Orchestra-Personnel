from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from .geo import ZipLocator
from .models import Concert, Player

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Compensation:
    base_pay: Decimal
    miles: Decimal | None          # one-way estimate; None if a zip is unknown
    paid_miles: Decimal            # miles beyond the threshold
    mileage_pay: Decimal
    total: Decimal

    @property
    def distance_known(self) -> bool:
        return self.miles is not None


def compensation(concert: Concert, player: Player, locator: ZipLocator) -> Compensation:
    """base_pay + mileage_rate * max(0, distance - mileage_threshold)."""
    base = Decimal(concert.base_pay or 0).quantize(CENT)
    raw = locator.distance_miles(player.home_zip, concert.venue_zip)
    if raw is None:
        return Compensation(base, None, Decimal("0"), Decimal("0.00"), base)
    miles = Decimal(str(round(raw, 1)))
    threshold = Decimal(concert.mileage_threshold or 0)
    paid = max(Decimal("0"), miles - threshold)
    mileage_pay = (Decimal(concert.mileage_rate or 0) * paid).quantize(CENT, ROUND_HALF_UP)
    return Compensation(base, miles, paid, mileage_pay, base + mileage_pay)
