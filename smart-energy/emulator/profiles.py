"""Synthetic appliance load profiles.

An appliance answers one question: what load is it drawing at a given moment?
That is the ground truth the plug's metering chip measures.

Most appliances follow daily habits (a dice roll per usage window and day). The Household
carries state from one day to the next: trips away, the laundry basket, the dishwasher.
All randomness is seeded, so a configuration always replays the same household.
"""

from __future__ import annotations

import bisect
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

DAY_CACHE_SIZE = 8


@dataclass(frozen=True)
class Load:
    watts: float
    power_factor: float = 1.0


NO_LOAD = Load(0.0, 1.0)


def day_random(seed: int, name: str, day: date) -> random.Random:
    return random.Random(f"{seed}:{name}:{day.isoformat()}")


class Appliance:
    """Something plugged into a smart plug."""

    def __init__(self, name: str):
        self.name = name

    def load_at(self, moment: datetime) -> Load:
        raise NotImplementedError


class ConstantAppliance(Appliance):
    """Fixed load; handy for calibration runs and tests."""

    def __init__(self, name: str, watts: float, power_factor: float = 1.0):
        super().__init__(name)
        self._load = Load(watts, power_factor)

    def load_at(self, moment: datetime) -> Load:
        return self._load


@dataclass(frozen=True)
class Phase:
    """One step of an appliance program, e.g. 'heat water' or 'spin'."""

    name: str
    watts: float
    minutes: float
    power_factor: float = 1.0
    watts_jitter: float = 0.03    # relative noise on the power, per sample
    minutes_jitter: float = 0.15  # relative variation of the duration, per run


@dataclass(frozen=True)
class UsageWindow:
    """A time of day at which the household tends to start the appliance."""

    hour: float
    spread_hours: float
    probability: float
    weekend_probability: float | None = None

    def probability_on(self, weekend: bool) -> float:
        if weekend and self.weekend_probability is not None:
            return self.weekend_probability
        return self.probability


@dataclass(frozen=True)
class HouseholdDay:
    away: bool                            # nobody home all day
    laundry_hours: tuple[float, ...]      # washing machine starts
    dishwasher_hours: tuple[float, ...]   # dishwasher starts


class Household:
    """What carries over from one day to the next, so that yesterday says something about today.

    - Trips: mostly start on a Saturday and last a few days; nobody uses anything while away.
    - Laundry piles up while someone is home (plus the suitcase after a trip) and is washed when the
      basket is full: on weekdays in the evening, at weekends sooner, in the morning, two loads if needed.
    - The dishwasher fills with every day's meals (more at weekends) and runs in the evening when full.

    Days are computed in order from EPOCH and kept, so a date always gives the same result.
    """

    EPOCH = date(2020, 1, 6)
    TRIP_START_SATURDAY = 0.12
    TRIP_START_OTHER_DAY = 0.02
    STAY_AWAY = 0.6
    LAUNDRY_LOAD = 3.0  # baskets are in "days of laundry": one load holds about 3

    def __init__(self, seed: int):
        self.seed = seed
        self._days: list[HouseholdDay] = []
        self._away = False
        self._laundry = 0.0
        self._dishes = 0.0

    def day(self, day: date) -> HouseholdDay:
        index = (day - self.EPOCH).days
        if index < 0:
            raise ValueError(f"the household is simulated from {self.EPOCH} on, not {day}")
        while len(self._days) <= index:
            self._days.append(self._next_day(self.EPOCH + timedelta(days=len(self._days))))
        return self._days[index]

    def _next_day(self, day: date) -> HouseholdDay:
        rng = day_random(self.seed, "household", day)
        weekend = day.weekday() >= 5
        was_away = self._away
        if was_away:
            self._away = rng.random() < self.STAY_AWAY
        else:
            start_chance = self.TRIP_START_SATURDAY if day.weekday() == 5 else self.TRIP_START_OTHER_DAY
            self._away = rng.random() < start_chance
        if self._away:
            return HouseholdDay(True, (), ())

        self._laundry += max(0.3, rng.gauss(1.3, 0.3)) + (1.5 if was_away else 0.0)
        laundry: list[float] = []
        if self._laundry >= (2.5 if weekend else 3.5):
            loads = 2 if weekend and self._laundry >= 2 * self.LAUNDRY_LOAD else 1
            first = rng.gauss(9.5, 1.0) if weekend else rng.gauss(18.5, 0.75)
            laundry = [first + 2.5 * load for load in range(loads)]
            self._laundry = max(0.0, self._laundry - loads * self.LAUNDRY_LOAD)

        self._dishes += max(0.1, rng.gauss(0.8, 0.15) if weekend else rng.gauss(0.55, 0.12))
        dishes: list[float] = []
        if self._dishes >= 1.0:
            dishes = [rng.gauss(20.75, 0.6)]
            self._dishes -= 1.0
        return HouseholdDay(False, tuple(laundry), tuple(dishes))


class Habits:
    """Independent daily habits: each usage window is a dice roll per day; nothing while the household is away."""

    def __init__(self, windows: list[UsageWindow], household: Household):
        self.windows = windows
        self.household = household

    def start_hours(self, day: date, rng: random.Random) -> list[float]:
        weekend = day.weekday() >= 5
        hours = []
        for window in self.windows:
            # Draw both numbers every time so one window's outcome never shifts the others.
            roll = rng.random()
            hour = rng.gauss(window.hour, window.spread_hours)
            if roll < window.probability_on(weekend):
                hours.append(hour)
        return [] if self.household.day(day).away else hours


class HouseholdRuns:
    """Runs the household's state decides, e.g. the washing machine when the laundry basket is full."""

    def __init__(self, runs: Callable[[date], tuple[float, ...]]):
        self.runs = runs

    def start_hours(self, day: date, rng: random.Random) -> list[float]:
        return list(self.runs(day))


@dataclass(frozen=True)
class ScheduledPhase:
    start: datetime
    end: datetime
    phase: Phase


class ProgramAppliance(Appliance):
    """Runs a fixed program (a sequence of phases) whenever its schedule says to start.

    A planned run can be moved to a later start (delay_run), as with a delay-start button: the simulated user
    does that when following a suggestion (emulator/user.py).
    """

    def __init__(self, name: str, phases: list[Phase], schedule: Habits | HouseholdRuns, seed: int,
                 standby_watts: float = 0.0, standby_power_factor: float = 0.5):
        super().__init__(name)
        self.phases = phases
        self.schedule = schedule
        self.seed = seed
        self.standby = Load(standby_watts, standby_power_factor)
        self._noise = random.Random(f"{seed}:{name}:noise")
        self._day_cache: dict[date, list[ScheduledPhase]] = {}
        self._starts_cache: dict[date, list[datetime]] = {}
        self._delays: dict[datetime, datetime] = {}   # planned start -> new start

    def load_at(self, moment: datetime) -> Load:
        # A run started late yesterday (or delayed past midnight) may still be going.
        for day in (moment.date(), moment.date() - timedelta(days=1)):
            for scheduled in self.phases_for_day(day):
                if scheduled.start <= moment < scheduled.end:
                    phase = scheduled.phase
                    watts = phase.watts * (1.0 + self._noise.gauss(0.0, phase.watts_jitter))
                    return Load(max(watts, 0.0), phase.power_factor)
        return self.standby

    def phases_for_day(self, day: date) -> list[ScheduledPhase]:
        if day not in self._day_cache:
            if len(self._day_cache) >= DAY_CACHE_SIZE:
                self._day_cache.pop(next(iter(self._day_cache)))
            self._day_cache[day] = self._plan_day(day)
        return self._day_cache[day]

    def run_starts(self, day: date) -> list[datetime]:
        """When the household planned this day's runs, before any delay, in time order."""
        if day not in self._starts_cache:
            if len(self._starts_cache) >= DAY_CACHE_SIZE:
                self._starts_cache.pop(next(iter(self._starts_cache)))
            self._starts_cache[day] = self._planned_starts(day, day_random(self.seed, self.name, day))
        return self._starts_cache[day]

    def delay_run(self, planned_start: datetime, new_start: datetime) -> None:
        """Start the run planned at `planned_start` at `new_start` instead."""
        self._delays[planned_start] = new_start
        self._day_cache.pop(planned_start.date(), None)

    def _planned_starts(self, day: date, rng: random.Random) -> list[datetime]:
        midnight = datetime.combine(day, time())
        return sorted(midnight + timedelta(hours=min(max(hour, 0.0), 23.99))
                      for hour in self.schedule.start_hours(day, rng))

    def _plan_day(self, day: date) -> list[ScheduledPhase]:
        rng = day_random(self.seed, self.name, day)
        # Each planned run's phase durations are drawn first, so moving a run does not change how long it takes.
        runs = []
        for planned in self._planned_starts(day, rng):
            minutes = [phase.minutes * max(0.3, 1.0 + rng.gauss(0.0, phase.minutes_jitter)) for phase in self.phases]
            start = self._delays.get(planned, planned)
            runs.append((start, start != planned, minutes))

        scheduled: list[ScheduledPhase] = []
        busy_until = datetime.combine(day, time())
        previous_moved = False
        for start, moved, minutes in sorted(runs):
            if start < busy_until:
                if not (moved or previous_moved):
                    continue  # the appliance is still running the previous program
                start = busy_until  # a moved run is never dropped (nor the one it lands on): it waits its turn
            for phase, duration in zip(self.phases, minutes):
                end = start + timedelta(minutes=duration)
                scheduled.append(ScheduledPhase(start, end, phase))
                start = end
            busy_until = start
            previous_moved = moved
        return scheduled


class CyclingAppliance(Appliance):
    """Thermostat-driven compressor (fridge/freezer): on/off cycles all day."""

    def __init__(self, name: str, seed: int, on_watts: float, on_minutes: float, off_minutes: float,
                 startup_watts: float, startup_seconds: float = 3.0, power_factor: float = 0.65,
                 idle_watts: float = 1.0, daytime_off_factor: float = 0.8, minutes_jitter: float = 0.2):
        super().__init__(name)
        self.seed = seed
        self.on_watts = on_watts
        self.on_minutes = on_minutes
        self.off_minutes = off_minutes
        self.startup_watts = startup_watts
        self.startup_seconds = startup_seconds
        self.power_factor = power_factor
        self.idle = Load(idle_watts, 0.5)
        self.daytime_off_factor = daytime_off_factor
        self.minutes_jitter = minutes_jitter
        self._noise = random.Random(f"{seed}:{name}:noise")
        self._day_cache: dict[date, tuple[list[datetime], list[datetime]]] = {}

    def load_at(self, moment: datetime) -> Load:
        starts, ends = self.cycles_for_day(moment.date())
        index = bisect.bisect_right(starts, moment) - 1
        if index < 0 or moment >= ends[index]:
            return self.idle
        if (moment - starts[index]).total_seconds() < self.startup_seconds:
            return Load(self.startup_watts, self.power_factor)
        return Load(self.on_watts * (1.0 + self._noise.gauss(0.0, 0.03)), self.power_factor)

    def cycles_for_day(self, day: date) -> tuple[list[datetime], list[datetime]]:
        if day not in self._day_cache:
            if len(self._day_cache) >= DAY_CACHE_SIZE:
                self._day_cache.pop(next(iter(self._day_cache)))
            self._day_cache[day] = self._plan_day(day)
        return self._day_cache[day]

    def _plan_day(self, day: date) -> tuple[list[datetime], list[datetime]]:
        rng = day_random(self.seed, self.name, day)
        midnight = datetime.combine(day, time())
        next_midnight = midnight + timedelta(days=1)
        starts, ends = [], []
        moment = midnight + timedelta(minutes=rng.uniform(0.0, self.off_minutes))
        while moment < next_midnight:
            on = self.on_minutes * max(0.3, 1.0 + rng.gauss(0.0, self.minutes_jitter))
            off = self.off_minutes * max(0.3, 1.0 + rng.gauss(0.0, self.minutes_jitter))
            if 7 <= moment.hour < 23:
                off *= self.daytime_off_factor  # door openings warm the fridge during the day
            end = moment + timedelta(minutes=on)
            starts.append(moment)
            ends.append(end)
            moment = end + timedelta(minutes=off)
        return starts, ends


def create_fridge(name: str, seed: int, household: Household) -> Appliance:
    return CyclingAppliance(name, seed, on_watts=85.0, on_minutes=18.0, off_minutes=38.0,
                            startup_watts=260.0)


def create_washing_machine(name: str, seed: int, household: Household) -> Appliance:
    phases = [
        Phase("fill", 15.0, 4.0, power_factor=0.5),
        Phase("heat", 2000.0, 15.0, power_factor=1.0),
        Phase("wash", 160.0, 40.0, power_factor=0.6, watts_jitter=0.3),
        Phase("rinse", 120.0, 20.0, power_factor=0.6, watts_jitter=0.3),
        Phase("spin", 450.0, 10.0, power_factor=0.7, watts_jitter=0.1),
    ]
    # Runs when the laundry basket is full (see Household), not on a daily chance.
    schedule = HouseholdRuns(lambda day: household.day(day).laundry_hours)
    return ProgramAppliance(name, phases, schedule, seed, standby_watts=1.5)


def create_dishwasher(name: str, seed: int, household: Household) -> Appliance:
    phases = [
        Phase("prewash", 80.0, 10.0, power_factor=0.6),
        Phase("heat", 1900.0, 20.0, power_factor=1.0),
        Phase("wash", 90.0, 30.0, power_factor=0.6),
        Phase("rinse heat", 1900.0, 12.0, power_factor=1.0),
        Phase("dry", 15.0, 40.0, power_factor=0.5),
    ]
    # Runs when it is full (see Household).
    schedule = HouseholdRuns(lambda day: household.day(day).dishwasher_hours)
    return ProgramAppliance(name, phases, schedule, seed, standby_watts=0.8)


def create_kettle(name: str, seed: int, household: Household) -> Appliance:
    phases = [Phase("boil", 2200.0, 3.5, power_factor=1.0, watts_jitter=0.01, minutes_jitter=0.25)]
    windows = [
        UsageWindow(hour=7.0, spread_hours=0.5, probability=0.90, weekend_probability=0.40),
        UsageWindow(hour=9.5, spread_hours=0.75, probability=0.10, weekend_probability=0.80),
        UsageWindow(hour=13.0, spread_hours=0.75, probability=0.35, weekend_probability=0.50),
        UsageWindow(hour=16.5, spread_hours=0.75, probability=0.50),
        UsageWindow(hour=20.0, spread_hours=1.0, probability=0.60),
    ]
    return ProgramAppliance(name, phases, Habits(windows, household), seed)


def create_tv(name: str, seed: int, household: Household) -> Appliance:
    phases = [Phase("on", 95.0, 180.0, power_factor=0.9, watts_jitter=0.08, minutes_jitter=0.3)]
    windows = [
        UsageWindow(hour=14.0, spread_hours=1.0, probability=0.05, weekend_probability=0.45),
        UsageWindow(hour=19.5, spread_hours=0.5, probability=0.85, weekend_probability=0.75),
    ]
    return ProgramAppliance(name, phases, Habits(windows, household), seed, standby_watts=0.8)


def create_pc(name: str, seed: int, household: Household) -> Appliance:
    """Desktop PC and monitor: working from home on weekdays, gaming in the evening."""
    phases = [
        Phase("boot", 120.0, 2.0, power_factor=0.95),
        Phase("use", 110.0, 150.0, power_factor=0.95, watts_jitter=0.35, minutes_jitter=0.4),
    ]
    windows = [
        UsageWindow(hour=9.0, spread_hours=0.5, probability=0.50, weekend_probability=0.05),
        UsageWindow(hour=13.5, spread_hours=0.5, probability=0.45, weekend_probability=0.10),
        UsageWindow(hour=20.5, spread_hours=1.0, probability=0.55, weekend_probability=0.70),
    ]
    # Switched off, the PC and monitor still draw a little.
    return ProgramAppliance(name, phases, Habits(windows, household), seed, standby_watts=2.0)


def create_laptop_charger(name: str, seed: int, household: Household) -> Appliance:
    """65 W USB-C charger: full power until the battery is ~80 %, then tapering off."""
    phases = [
        Phase("charge", 60.0, 70.0, power_factor=0.55, watts_jitter=0.05),
        Phase("taper", 20.0, 40.0, power_factor=0.5, watts_jitter=0.1),
    ]
    windows = [
        UsageWindow(hour=8.5, spread_hours=0.5, probability=0.40, weekend_probability=0.20),
        UsageWindow(hour=15.0, spread_hours=1.0, probability=0.35, weekend_probability=0.40),
        UsageWindow(hour=22.0, spread_hours=0.75, probability=0.60),
    ]
    # An empty charger draws ~0.3 W, below what the plug can measure.
    return ProgramAppliance(name, phases, Habits(windows, household), seed, standby_watts=0.3)


def create_phone_charger(name: str, seed: int, household: Household) -> Appliance:
    """Phone fast charger: overnight, sometimes topped up at lunch."""
    phases = [
        Phase("fast charge", 18.0, 45.0, power_factor=0.5, watts_jitter=0.05),
        Phase("taper", 5.0, 45.0, power_factor=0.45, watts_jitter=0.1),
    ]
    windows = [
        UsageWindow(hour=13.0, spread_hours=1.0, probability=0.25, weekend_probability=0.35),
        UsageWindow(hour=23.0, spread_hours=0.75, probability=0.90),
    ]
    return ProgramAppliance(name, phases, Habits(windows, household), seed, standby_watts=0.1)


def create_air_fryer(name: str, seed: int, household: Household) -> Appliance:
    """1500 W air fryer: preheats, then its thermostat switches the element on and off; the fan runs throughout."""
    phases = [Phase("preheat", 1500.0, 4.0, power_factor=1.0, watts_jitter=0.01)]
    for _ in range(12):
        phases.append(Phase("element on", 1450.0, 0.8, power_factor=1.0, watts_jitter=0.01, minutes_jitter=0.3))
        phases.append(Phase("element off", 45.0, 0.4, power_factor=0.6, minutes_jitter=0.3))
    windows = [
        UsageWindow(hour=12.75, spread_hours=0.5, probability=0.25, weekend_probability=0.50),
        UsageWindow(hour=18.75, spread_hours=0.75, probability=0.45),
    ]
    return ProgramAppliance(name, phases, Habits(windows, household), seed)


APPLIANCE_FACTORIES = {
    "fridge": create_fridge,
    "washing_machine": create_washing_machine,
    "dishwasher": create_dishwasher,
    "kettle": create_kettle,
    "tv": create_tv,
    "pc": create_pc,
    "laptop_charger": create_laptop_charger,
    "phone_charger": create_phone_charger,
    "air_fryer": create_air_fryer,
}


def create_appliance(kind: str, name: str, seed: int, household: Household | None = None,
                     **options) -> Appliance:
    """One appliance; appliances of the same household should share one Household."""
    if kind == "constant":
        return ConstantAppliance(name, float(options.get("watts", 100.0)),
                                 float(options.get("power_factor", 1.0)))
    try:
        factory = APPLIANCE_FACTORIES[kind]
    except KeyError:
        known = ", ".join(["constant", *APPLIANCE_FACTORIES])
        raise ValueError(f"unknown appliance '{kind}' (known: {known})") from None
    return factory(name, seed, household or Household(seed))
