"""Time-of-use electricity price: a price per kWh for each band of the day (e.g. night, day, peak)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

SLOT_MINUTES = 15


@dataclass(frozen=True)
class Band:
    name: str
    start_minute: int   # minutes after midnight
    end_minute: int     # may be smaller than start_minute: the band runs over midnight (e.g. 23:00-07:00)
    price_per_kwh: float

    def covers(self, minute: int) -> bool:
        if self.start_minute < self.end_minute:
            return self.start_minute <= minute < self.end_minute
        return minute >= self.start_minute or minute < self.end_minute


def minutes(clock: str) -> int:
    hours, _, mins = clock.partition(":")
    return int(hours) * 60 + int(mins)


class Tariff:
    def __init__(self, bands: list[Band]):
        self.bands = bands
        for minute in range(0, 24 * 60, SLOT_MINUTES):
            covering = [band.name for band in bands if band.covers(minute)]
            if len(covering) != 1:
                raise ValueError(f"tariff bands must cover every time of day exactly once; "
                                 f"{minute // 60:02d}:{minute % 60:02d} is in {covering or 'none'}")

    @classmethod
    def from_config(cls, bands: list[dict]) -> Tariff:
        """From config/scheduling.json: [{"name", "from": "HH:MM", "to": "HH:MM", "price_per_kwh"}, ...]."""
        return cls([Band(band["name"], minutes(band["from"]), minutes(band["to"]), float(band["price_per_kwh"]))
                    for band in bands])

    def band_at(self, moment: datetime) -> Band:
        minute = moment.hour * 60 + moment.minute
        return next(band for band in self.bands if band.covers(minute))

    def prices(self, start: datetime, slots: int) -> np.ndarray:
        """Price per kWh of each 15-minute slot from `start`."""
        return np.array([self.band_at(start + timedelta(minutes=SLOT_MINUTES * slot)).price_per_kwh
                         for slot in range(slots)])

    def cost(self, energy_wh: np.ndarray, start: datetime) -> float:
        """What energy per 15-minute slot from `start` costs."""
        energy_wh = np.asarray(energy_wh, dtype=float)
        return float(np.sum(energy_wh / 1000.0 * self.prices(start, len(energy_wh))))
