import json
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from emulator.profiles import Household, create_appliance
from emulator.user import SimulatedUser
from gateway.suggestions import EdgeScheduler
from scheduling.scheduler import Scheduler, SchedulingConfig, ShiftableAppliance, load_scheduling_config
from scheduling.tariff import Band, Tariff

CONFIG = Path(__file__).resolve().parent.parent / "config" / "scheduling.json"
MONDAY_17 = datetime(2026, 11, 23, 17, 0)     # forecast start; slot n = 17:00 + n x 15 min
WASHER = (368.0, 163.0, 40.0, 39.0, 30.0, 83.0)
DISHWASHER = (172.0, 475.0, 23.0, 23.0, 381.0, 4.0, 4.0, 2.0)


def tariff() -> Tariff:
    return Tariff.from_config([{"name": "night", "from": "23:00", "to": "07:00", "price_per_kwh": 0.7},
                               {"name": "day", "from": "07:00", "to": "17:00", "price_per_kwh": 1.1},
                               {"name": "peak", "from": "17:00", "to": "23:00", "price_per_kwh": 1.6}])


def config(*appliances, limit_w: float = 2500.0) -> SchedulingConfig:
    return SchedulingConfig("RON", tariff(), limit_w, list(appliances))


def expected_run(profile, slot: int, likelihood: float = 0.8) -> np.ndarray:
    forecast = np.zeros(96)
    forecast[slot:slot + len(profile)] = np.array(profile) * likelihood
    return forecast


class TariffTest(unittest.TestCase):
    def test_bands_including_the_one_over_midnight(self):
        prices = {clock: tariff().band_at(datetime(2026, 11, 23, *clock)).name
                  for clock in ((6, 59), (7, 0), (16, 59), (17, 0), (22, 59), (23, 0), (0, 30))}
        self.assertEqual(prices, {(6, 59): "night", (7, 0): "day", (16, 59): "day", (17, 0): "peak",
                                  (22, 59): "peak", (23, 0): "night", (0, 30): "night"})

    def test_cost_uses_the_price_of_each_slot(self):
        # 1 kWh in the last peak quarter-hour and 1 kWh in the first night one.
        self.assertAlmostEqual(tariff().cost(np.array([1000.0, 1000.0]), datetime(2026, 11, 23, 22, 45)), 2.3)

    def test_bands_must_cover_the_day_exactly_once(self):
        with self.assertRaises(ValueError):
            Tariff([Band("day", 7 * 60, 17 * 60, 1.0)])   # nothing covers the night


class ConfigTest(unittest.TestCase):
    def test_run_profiles_match_the_emulated_appliances(self):
        scheduling = load_scheduling_config(CONFIG)
        for appliance in scheduling.appliances:
            program = create_appliance(appliance.plug, appliance.plug, seed=1, household=Household(1))
            program_wh = sum(phase.watts * phase.minutes / 60 for phase in program.phases)
            with self.subTest(plug=appliance.plug):
                self.assertAlmostEqual(appliance.energy_wh, program_wh, delta=0.03 * program_wh)


class SuggestTest(unittest.TestCase):
    def setUp(self):
        self.base = np.full(96, 100.0)   # everything else in the house: 400 W

    def test_evening_wash_moves_to_the_night_tariff(self):
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=12)
        result = Scheduler(config(washer)).suggest(MONDAY_17, {"washing_machine": expected_run(WASHER, 6), "rest": self.base})
        suggestion = result["washing_machine"]
        self.assertEqual(suggestion.usual_start, datetime(2026, 11, 23, 18, 30))
        self.assertEqual(suggestion.start, datetime(2026, 11, 23, 23, 0))
        self.assertAlmostEqual(suggestion.cost_usual, 0.723 * 1.6, places=3)
        self.assertAlmostEqual(suggestion.saving, 0.723 * (1.6 - 0.7), places=3)

    def test_no_suggestion_without_an_expected_run(self):
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=12)
        result = Scheduler(config(washer)).suggest(MONDAY_17, {"washing_machine": expected_run(WASHER, 6, 0.1),
                                                     "rest": self.base})
        self.assertIsNone(result["washing_machine"])

    def test_no_suggestion_if_the_delay_does_not_reach_a_cheaper_price(self):
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=1)
        result = Scheduler(config(washer)).suggest(MONDAY_17, {"washing_machine": expected_run(WASHER, 6), "rest": self.base})
        self.assertIsNone(result["washing_machine"])

    def test_power_limit_keeps_the_run_out_of_a_busy_hour(self):
        busy = self.base.copy()
        busy[24:28] = 500.0   # 23:00-00:00 the rest of the house is expected to draw 2 kW
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=12)
        result = Scheduler(config(washer)).suggest(MONDAY_17, {"washing_machine": expected_run(WASHER, 6), "rest": busy})
        self.assertGreaterEqual(result["washing_machine"].start, datetime(2026, 11, 24, 0, 0))

    def test_moved_runs_do_not_pile_up_into_a_new_peak(self):
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=12)
        dishwasher = ShiftableAppliance("dishwasher", DISHWASHER, max_delay_hours=11)
        forecast = {"washing_machine": expected_run(WASHER, 6), "dishwasher": expected_run(DISHWASHER, 15),
                    "rest": self.base}
        result = Scheduler(config(washer, dishwasher)).suggest(MONDAY_17, forecast)
        planned = self.base.copy()
        for appliance in (washer, dishwasher):
            slot = int((result[appliance.plug].start - MONDAY_17) / timedelta(minutes=15))
            planned[slot:slot + appliance.slots] += appliance.profile_wh
        self.assertLessEqual(planned.max() * 4, 2500.0)
        self.assertNotEqual(result["washing_machine"].start, result["dishwasher"].start)
        self.assertGreater(result["dishwasher"].saving, 0)

    def test_runs_suggested_in_an_earlier_hour_still_count(self):
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=12)
        dishwasher = ShiftableAppliance("dishwasher", DISHWASHER, max_delay_hours=11)
        scheduler = Scheduler(config(washer, dishwasher))
        # 17:00: only the washer is expected (at 18:30) -> moved to 23:00.
        first = scheduler.suggest(MONDAY_17, {"washing_machine": expected_run(WASHER, 6), "rest": self.base})
        self.assertEqual(first["washing_machine"].start, datetime(2026, 11, 23, 23, 0))
        # 20:00: the new forecast only expects the dishwasher; the washer's 23:00 run must still be avoided.
        later = MONDAY_17 + timedelta(hours=3)
        second = scheduler.suggest(later, {"dishwasher": expected_run(DISHWASHER, 3), "rest": self.base})
        planned = self.base.copy()
        planned[24:24 + len(WASHER)] += WASHER                       # washer from 23:00 (slot 24 from 17:00)
        slot = int((second["dishwasher"].start - MONDAY_17) / timedelta(minutes=15))
        planned[slot:slot + len(DISHWASHER)] += DISHWASHER
        self.assertLessEqual(planned.max() * 4, 2500.0)


def first_wash(washer):
    """A day with a planned washing-machine run, and that run's planned start."""
    day = date(2026, 11, 16)
    while not washer.run_starts(day):
        day += timedelta(days=1)
    return day, washer.run_starts(day)[0]


class DelayedRunTest(unittest.TestCase):
    def setUp(self):
        self.washer = create_appliance("washing_machine", "washing_machine", seed=42, household=Household(42))
        self.day, self.planned = first_wash(self.washer)

    def test_a_delayed_run_starts_later_and_takes_as_long(self):
        before = [phase for phase in self.washer.phases_for_day(self.day) if phase.start >= self.planned]
        self.washer.delay_run(self.planned, self.planned + timedelta(hours=4))
        after = [phase for phase in self.washer.phases_for_day(self.day) if phase.start >= self.planned]
        self.assertEqual(after[0].start, self.planned + timedelta(hours=4))
        self.assertEqual(after[-1].end - after[0].start, before[-1].end - before[0].start)
        self.assertLess(self.washer.load_at(self.planned + timedelta(minutes=10)).watts, 10)      # standby
        self.assertGreater(self.washer.load_at(after[1].start + timedelta(minutes=1)).watts, 1500)  # heating

    def test_a_run_moved_onto_another_run_drops_neither(self):
        day = date(2026, 11, 16)
        while len(self.washer.run_starts(day)) < 2:   # a day with two loads of laundry
            day += timedelta(days=1)
        first, second = self.washer.run_starts(day)[:2]
        runs_before = sum(phase.phase.name == "heat" for phase in self.washer.phases_for_day(day))
        self.washer.delay_run(first, second)          # lands exactly on the second load
        heats = [phase for phase in self.washer.phases_for_day(day) if phase.phase.name == "heat"]
        self.assertEqual(len(heats), runs_before)
        self.assertGreaterEqual(heats[1].start, heats[0].end)   # one after the other, not at the same time

    def test_the_delay_survives_the_plan_cache(self):
        self.washer.delay_run(self.planned, self.planned + timedelta(hours=4))
        for offset in range(1, 12):   # push the day out of the cache
            self.washer.phases_for_day(self.day + timedelta(days=offset))
        self.assertEqual(self.washer.phases_for_day(self.day)[0].start, self.planned + timedelta(hours=4))


class SimulatedUserTest(unittest.TestCase):
    def setUp(self):
        self.washer = create_appliance("washing_machine", "washing_machine", seed=42, household=Household(42))
        self.day, self.planned = first_wash(self.washer)

    def start_of_run(self, user):
        user.before_tick(self.planned - timedelta(seconds=1), self.planned)
        return self.washer.phases_for_day(self.day)[0].start

    def test_follows_a_suggestion(self):
        user = SimulatedUser({"washing_machine": self.washer}, acceptance=1.0, seed=1)
        user.set_suggestion("washing_machine", self.planned + timedelta(hours=3))
        self.assertEqual(self.start_of_run(user), self.planned + timedelta(hours=3))
        self.assertEqual((user.offered, user.accepted), (1, 1))

    def test_never_follows_with_acceptance_zero(self):
        user = SimulatedUser({"washing_machine": self.washer}, acceptance=0.0, seed=1)
        user.set_suggestion("washing_machine", self.planned + timedelta(hours=3))
        self.assertEqual(self.start_of_run(user), self.planned)
        self.assertEqual((user.offered, user.accepted), (1, 0))

    def test_ignores_suggestions_in_the_past_or_too_far_ahead(self):
        user = SimulatedUser({"washing_machine": self.washer}, acceptance=1.0, seed=1)
        for suggested in (self.planned - timedelta(hours=1), self.planned + timedelta(hours=13), None):
            user.set_suggestion("washing_machine", suggested)
            self.assertEqual(self.start_of_run(user), self.planned)
        self.assertEqual(user.offered, 0)

    def test_reads_the_gateway_message(self):
        user = SimulatedUser({}, acceptance=1.0, seed=1)
        start = datetime(2026, 11, 23, 23, 0).astimezone()   # local time with UTC offset, as the gateway sends it
        user.on_suggestion("washing_machine", json.dumps({"start": start.isoformat()}))
        self.assertEqual(user._suggestions["washing_machine"], datetime(2026, 11, 23, 23, 0))
        user.on_suggestion("washing_machine", json.dumps({"start": None}))
        self.assertIsNone(user._suggestions["washing_machine"])


class EdgeSchedulerTest(unittest.TestCase):
    def test_publishes_a_retained_suggestion_per_appliance(self):
        start = MONDAY_17.replace(tzinfo=timezone(timedelta(hours=2)))
        forecast = {"Time": start.isoformat(), "slot_minutes": 15,
                    "energy_wh": {"washing_machine": list(expected_run(WASHER, 6)), "fridge": [100.0] * 96}}
        washer = ShiftableAppliance("washing_machine", WASHER, max_delay_hours=12)
        dishwasher = ShiftableAppliance("dishwasher", DISHWASHER, max_delay_hours=11)
        scheduler = EdgeScheduler(config(washer, dishwasher), log=lambda text: None)
        messages = {message.topic: message for message in scheduler.update(forecast)}
        self.assertEqual(set(messages), {"upstream/suggestions/washing_machine", "upstream/suggestions/dishwasher"})
        self.assertTrue(all(message.retain for message in messages.values()))
        washing = json.loads(messages["upstream/suggestions/washing_machine"].payload)
        self.assertEqual(washing["start"], "2026-11-23T23:00+02:00")
        self.assertEqual(washing["currency"], "RON")
        self.assertIsNone(json.loads(messages["upstream/suggestions/dishwasher"].payload)["start"])
        self.assertEqual(scheduler.latest["washing_machine"], washing)


if __name__ == "__main__":
    unittest.main()
