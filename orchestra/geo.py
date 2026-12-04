"""Zip-code distance estimates.

Uses data/us_zips.csv (zip, lat, lon), built from the GeoNames postal-code
dump (CC BY 4.0, https://www.geonames.org). Distance is the great-circle
distance between zip centroids, multiplied by a configurable road factor
(driving is usually ~15-25% longer than a straight line).
"""
from __future__ import annotations

import csv
import math
import re
import threading
from pathlib import Path

EARTH_RADIUS_MILES = 3958.8
DEFAULT_ZIP_FILE = Path(__file__).resolve().parent.parent / "data" / "us_zips.csv"


def normalize_zip(value) -> str | None:
    """'2134' -> '02134' (Excel drops leading zeros), '30303-1234' -> '30303'."""
    if value is None:
        return None
    s = str(value).strip()
    m = re.match(r"^(\d{3,5})(?:[-\s]?\d{4})?$", s)
    if not m:
        return None
    return m.group(1).zfill(5)


def haversine_miles(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


class ZipLocator:
    def __init__(self, path: Path | str | None = None, road_factor: float = 1.0,
                 table: dict[str, tuple[float, float]] | None = None):
        self.path = Path(path) if path else DEFAULT_ZIP_FILE
        self.road_factor = road_factor
        self._table = table
        self._lock = threading.Lock()

    def _load(self) -> dict[str, tuple[float, float]]:
        if self._table is None:
            with self._lock:
                if self._table is None:
                    table = {}
                    with open(self.path, newline="", encoding="utf-8") as f:
                        for row in csv.DictReader(f):
                            table[row["zip"]] = (float(row["lat"]), float(row["lon"]))
                    self._table = table
        return self._table

    def coords(self, zip_code) -> tuple[float, float] | None:
        z = normalize_zip(zip_code)
        return self._load().get(z) if z else None

    def distance_miles(self, zip_a, zip_b) -> float | None:
        """One-way estimated driving distance, or None if either zip is unknown."""
        a, b = self.coords(zip_a), self.coords(zip_b)
        if a is None or b is None:
            return None
        return haversine_miles(*a, *b) * self.road_factor
