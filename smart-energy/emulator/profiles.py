"""Synthetic appliance load profiles.

An appliance answers one question: what load is it drawing at a given moment?
That is the ground truth the plug's metering chip measures. Randomness is
seeded per (seed, appliance, day), so a configuration always replays the same
household and any day can be generated independently of the others.
"""

from __future__ import annotations

import bisect
import random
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
class ScheduledPhase:
    start: datetime
    end: datetime
    phase: Phase


class ProgramAppliance(Appliance):
    """Runs a fixed program (a sequence of phases) a few times a day."""

    def __init__(self, name: str, phases: list[Phase], windows: list[UsageWindow], seed: int,
                 standby_watts: float = 0.0, standby_power_factor: float = 0.5):
        super().__init__(name)
        self.phases = phases
        self.windows = windows
        self.seed = seed
        self.standby = Load(standby_watts, standby_power_factor)
        self._noise = random.Random(f"{seed}:{name}:noise")
        self._day_cache: dict[date, list[ScheduledPhase]] = {}

    def load_at(self, moment: datetime) -> Load:
        # A run started late yesterday may still be going after midnight.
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

    def _plan_day(self, day: date) -> list[ScheduledPhase]:
        rng = day_random(self.seed, self.name, day)
        weekend = day.weekday() >= 5
        midnight = datetime.combine(day, time())
        starts = []
        for window in self.windows:
            # Draw both numbers every time so one window's outcome never shifts the others.
            roll = rng.random()
            hour = rng.gauss(window.hour, window.spread_hours)
            if roll < window.probability_on(weekend):
                starts.append(midnight + timedelta(hours=min(max(hour, 0.0), 23.99)))

        scheduled: list[ScheduledPhase] = []
        busy_until = midnight
        for start in sorted(starts):
            if start < busy_until:
                continue  # the appliance is still running the previous program
            for phase in self.phases:
                minutes = phase.minutes * max(0.3, 1.0 + rng.gauss(0.0, phase.minutes_jitter))
                end = start + timedelta(minutes=minutes)
                scheduled.append(ScheduledPhase(start, end, phase))
                start = end
            busy_until = start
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


def create_fridge(name: str, seed: int) -> Appliance:
    return CyclingAppliance(name, seed, on_watts=85.0, on_minutes=18.0, off_minutes=38.0,
                            startup_watts=260.0)


def create_washing_machine(name: str, seed: int) -> Appliance:
    phases = [
        Phase("fill", 15.0, 4.0, power_factor=0.5),
        Phase("heat", 2000.0, 15.0, power_factor=1.0),
        Phase("wash", 160.0, 40.0, power_factor=0.6, watts_jitter=0.3),
        Phase("rinse", 120.0, 20.0, power_factor=0.6, watts_jitter=0.3),
        Phase("spin", 450.0, 10.0, power_factor=0.7, watts_jitter=0.1),
    ]
    windows = [
        UsageWindow(hour=9.5, spread_hours=1.5, probability=0.10, weekend_probability=0.65),
        UsageWindow(hour=18.5, spread_hours=1.0, probability=0.30, weekend_probability=0.20),
    ]
    return ProgramAppliance(name, phases, windows, seed, standby_watts=1.5)


def create_dishwasher(name: str, seed: int) -> Appliance:
    phases = [
        Phase("prewash", 80.0, 10.0, power_factor=0.6),
        Phase("heat", 1900.0, 20.0, power_factor=1.0),
        Phase("wash", 90.0, 30.0, power_factor=0.6),
        Phase("rinse heat", 1900.0, 12.0, power_factor=1.0),
        Phase("dry", 15.0, 40.0, power_factor=0.5),
    ]
    windows = [
        UsageWindow(hour=14.0, spread_hours=1.0, probability=0.05, weekend_probability=0.35),
        UsageWindow(hour=20.75, spread_hours=0.75, probability=0.65, weekend_probability=0.55),
    ]
    return ProgramAppliance(name, phases, windows, seed, standby_watts=0.8)


def create_kettle(name: str, seed: int) -> Appliance:
    phases = [Phase("boil", 2200.0, 3.5, power_factor=1.0, watts_jitter=0.01, minutes_jitter=0.25)]
    windows = [
        UsageWindow(hour=7.0, spread_hours=0.5, probability=0.90, weekend_probability=0.40),
        UsageWindow(hour=9.5, spread_hours=0.75, probability=0.10, weekend_probability=0.80),
        UsageWindow(hour=13.0, spread_hours=0.75, probability=0.35, weekend_probability=0.50),
        UsageWindow(hour=16.5, spread_hours=0.75, probability=0.50),
        UsageWindow(hour=20.0, spread_hours=1.0, probability=0.60),
    ]
    return ProgramAppliance(name, phases, windows, seed)


def create_tv(name: str, seed: int) -> Appliance:
    phases = [Phase("on", 95.0, 180.0, power_factor=0.9, watts_jitter=0.08, minutes_jitter=0.3)]
    windows = [
        UsageWindow(hour=14.0, spread_hours=1.0, probability=0.05, weekend_probability=0.45),
        UsageWindow(hour=19.5, spread_hours=0.5, probability=0.85, weekend_probability=0.75),
    ]
    return ProgramAppliance(name, phases, windows, seed, standby_watts=0.8)


def create_pc(name: str, seed: int) -> Appliance:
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
    return ProgramAppliance(name, phases, windows, seed, standby_watts=2.0)


def create_laptop_charger(name: str, seed: int) -> Appliance:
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
    return ProgramAppliance(name, phases, windows, seed, standby_watts=0.3)


def create_phone_charger(name: str, seed: int) -> Appliance:
    """Phone fast charger: overnight, sometimes topped up at lunch."""
    phases = [
        Phase("fast charge", 18.0, 45.0, power_factor=0.5, watts_jitter=0.05),
        Phase("taper", 5.0, 45.0, power_factor=0.45, watts_jitter=0.1),
    ]
    windows = [
        UsageWindow(hour=13.0, spread_hours=1.0, probability=0.25, weekend_probability=0.35),
        UsageWindow(hour=23.0, spread_hours=0.75, probability=0.90),
    ]
    return ProgramAppliance(name, phases, windows, seed, standby_watts=0.1)


def create_air_fryer(name: str, seed: int) -> Appliance:
    """1500 W air fryer: preheats, then its thermostat switches the element on and off; the fan runs throughout."""
    phases = [Phase("preheat", 1500.0, 4.0, power_factor=1.0, watts_jitter=0.01)]
    for _ in range(12):
        phases.append(Phase("element on", 1450.0, 0.8, power_factor=1.0, watts_jitter=0.01, minutes_jitter=0.3))
        phases.append(Phase("element off", 45.0, 0.4, power_factor=0.6, minutes_jitter=0.3))
    windows = [
        UsageWindow(hour=12.75, spread_hours=0.5, probability=0.25, weekend_probability=0.50),
        UsageWindow(hour=18.75, spread_hours=0.75, probability=0.45),
    ]
    return ProgramAppliance(name, phases, windows, seed)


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


def create_appliance(kind: str, name: str, seed: int, **options) -> Appliance:
    if kind == "constant":
        return ConstantAppliance(name, float(options.get("watts", 100.0)),
                                 float(options.get("power_factor", 1.0)))
    try:
        factory = APPLIANCE_FACTORIES[kind]
    except KeyError:
        known = ", ".join(["constant", *APPLIANCE_FACTORIES])
        raise ValueError(f"unknown appliance '{kind}' (known: {known})") from None
    return factory(name, seed)
