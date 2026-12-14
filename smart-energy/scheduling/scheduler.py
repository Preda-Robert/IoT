"""The cheapest start for each appliance that can wait, from the day-ahead forecast.

For each shiftable appliance (config/scheduling.json), in the order listed:
1. Is a run expected? The forecast of the next 24 h must contain at least 30 % of one run's energy;
   otherwise there is nothing to suggest (no nagging about laundry on a day without laundry).
2. When would it usually run? At the start where the forecast's energy over one run's duration is highest.
3. Where is it cheapest? Every 15-minute start from the usual one up to `max_delay_hours` later is priced with
   the tariff. A start is allowed only if the expected household power (the forecast of everything else, plus
   runs already moved by earlier suggestions) plus the run stays under `power_limit_w` in every slot, so
   moved runs do not pile up into a new peak (e.g. everything starting at 23:00).
4. If the cheapest allowed start saves money, it becomes the suggestion, and that run is counted at its new
   time, for the next appliance and in the following hours' plans (see Scheduler).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .tariff import SLOT_MINUTES, Tariff

RUN_LIKELY = 0.3            # share of one run's energy the forecast must hold before a run counts as expected
MINIMUM_SAVING = 0.01       # in currency units; smaller savings are not worth asking the user
SLOTS_PER_HOUR = 60 // SLOT_MINUTES


@dataclass(frozen=True)
class ShiftableAppliance:
    plug: str
    profile_wh: tuple[float, ...]   # energy of one run per 15-minute slot, from its start
    max_delay_hours: float          # how much later than usual the run may start

    @property
    def slots(self) -> int:
        return len(self.profile_wh)

    @property
    def energy_wh(self) -> float:
        return float(sum(self.profile_wh))


@dataclass(frozen=True)
class SchedulingConfig:
    currency: str
    tariff: Tariff
    power_limit_w: float
    appliances: list[ShiftableAppliance]


def load_scheduling_config(path: Path) -> SchedulingConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    appliances = [ShiftableAppliance(plug, tuple(float(wh) for wh in settings["profile_wh"]),
                                     float(settings["max_delay_hours"]))
                  for plug, settings in data["shiftable"].items()]
    return SchedulingConfig(data["currency"], Tariff.from_config(data["tariff"]), float(data["power_limit_w"]),
                            appliances)


@dataclass(frozen=True)
class Suggestion:
    plug: str
    usual_start: datetime
    start: datetime
    cost_usual: float
    cost: float

    @property
    def saving(self) -> float:
        return self.cost_usual - self.cost

    def to_dict(self) -> dict:
        return {"plug": self.plug, "usual_start": self.usual_start.isoformat(timespec="minutes"),
                "start": self.start.isoformat(timespec="minutes"), "cost_usual": round(self.cost_usual, 3),
                "cost": round(self.cost, 3), "saving": round(self.saving, 3)}


class Scheduler:
    """Suggests starts, and remembers the runs it has suggested until they are over.

    Every hour brings a new forecast that knows nothing about runs already moved (the forecast learns from
    what happened, not from what was suggested). So the scheduler itself keeps each suggested run and counts it
    at its new time when it plans the other appliances; otherwise the washing machine (moved at 18:00) and the
    dishwasher (moved at 21:00) would both be sent to 23:00 and make a new peak. It assumes the suggestion is
    followed; if not, the other appliance was only kept away from a slot that stayed free.
    """

    def __init__(self, config: SchedulingConfig):
        self.config = config
        self._appliances = {appliance.plug: appliance for appliance in config.appliances}
        self._suggested: dict[str, Suggestion] = {}

    def suggest(self, forecast_start: datetime, forecast_wh: dict[str, np.ndarray]) -> dict[str, Suggestion | None]:
        """A suggestion (or None) for every shiftable appliance, from the forecast that starts at `forecast_start`
        (Wh per 15-minute slot, per plug)."""
        config = self.config
        forecasts = {plug: np.asarray(values, dtype=float) for plug, values in forecast_wh.items()}
        horizon = len(next(iter(forecasts.values())))
        self._suggested = {plug: suggestion for plug, suggestion in self._suggested.items()
                           if self._end(suggestion) > forecast_start}

        def start_time(slot: int) -> datetime:
            return forecast_start + timedelta(minutes=SLOT_MINUTES * slot)

        def own_load(plug: str) -> np.ndarray:
            """What the plan counts for an appliance: its suggested run if there is one, else its forecast."""
            if plug in self._suggested:
                return self._placed(self._suggested[plug], forecast_start, horizon)
            return forecasts.get(plug, np.zeros(horizon))

        load = sum(forecasts.values()) + sum(own_load(plug) - forecasts.get(plug, np.zeros(horizon))
                                             for plug in self._suggested)
        limit_wh = config.power_limit_w * SLOT_MINUTES / 60.0
        suggestions: dict[str, Suggestion | None] = {}
        for appliance in config.appliances:
            expected = forecasts.get(appliance.plug, np.zeros(horizon))
            profile = np.array(appliance.profile_wh)
            runs = appliance.slots
            if expected.sum() < RUN_LIKELY * appliance.energy_wh or horizon < runs:
                suggestions[appliance.plug] = None
                continue
            usual = int(np.argmax([expected[slot:slot + runs].sum() for slot in range(horizon - runs + 1)]))
            others = load - own_load(appliance.plug)
            latest = min(usual + int(appliance.max_delay_hours * SLOTS_PER_HOUR), horizon - runs)
            usual_cost = config.tariff.cost(profile, start_time(usual))
            best, best_cost = None, None
            for slot in range(usual, latest + 1):
                if np.max(others[slot:slot + runs] + profile) > limit_wh:
                    continue
                cost = config.tariff.cost(profile, start_time(slot))
                if best_cost is None or cost < best_cost - 1e-9:
                    best, best_cost = slot, cost
            if best is None or best == usual or usual_cost - best_cost < MINIMUM_SAVING:
                suggestions[appliance.plug] = None
                continue
            suggestion = Suggestion(appliance.plug, start_time(usual), start_time(best), usual_cost, best_cost)
            suggestions[appliance.plug] = self._suggested[appliance.plug] = suggestion
            load = others + self._placed(suggestion, forecast_start, horizon)   # the run now counts at its new time
        return suggestions

    def _end(self, suggestion: Suggestion) -> datetime:
        return suggestion.start + timedelta(minutes=SLOT_MINUTES * self._appliances[suggestion.plug].slots)

    def _placed(self, suggestion: Suggestion, forecast_start: datetime, horizon: int) -> np.ndarray:
        """The suggested run's energy per slot of the forecast window (cut off where it lies outside)."""
        placed = np.zeros(horizon)
        offset = round((suggestion.start - forecast_start) / timedelta(minutes=SLOT_MINUTES))
        for index, wh in enumerate(self._appliances[suggestion.plug].profile_wh):
            if 0 <= offset + index < horizon:
                placed[offset + index] = wh
        return placed
