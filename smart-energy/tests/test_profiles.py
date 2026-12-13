import unittest
from datetime import date, datetime, timedelta

from emulator.profiles import Household, create_appliance


def daily_kwh(appliance, day: date, step_s: int = 10) -> float:
    moment = datetime.combine(day, datetime.min.time())
    total = 0.0
    for _ in range(86_400 // step_s):
        total += appliance.load_at(moment).watts * step_s
        moment += timedelta(seconds=step_s)
    return total / 3_600_000


class ProfileTests(unittest.TestCase):
    def test_same_seed_replays_same_day(self):
        moments = [datetime(2026, 11, 16, hour, minute) for hour in range(24) for minute in (0, 30)]
        first = create_appliance("washing_machine", "washer", seed=7)
        second = create_appliance("washing_machine", "washer", seed=7)
        on_first = [first.load_at(moment).watts > 100 for moment in moments]
        on_second = [second.load_at(moment).watts > 100 for moment in moments]
        self.assertEqual(on_first, on_second)

    def test_fridge_daily_energy_is_realistic(self):
        fridge = create_appliance("fridge", "fridge", seed=1)
        kwh = daily_kwh(fridge, date(2026, 11, 16))
        self.assertGreater(kwh, 0.4)
        self.assertLess(kwh, 1.5)

    def test_kettle_boils_at_full_power(self):
        kettle = create_appliance("kettle", "kettle", seed=3)
        moment = datetime(2026, 11, 16)
        peak = 0.0
        for _ in range(8640):
            peak = max(peak, kettle.load_at(moment).watts)
            moment += timedelta(seconds=10)
        self.assertGreater(peak, 2000)

    def test_washing_machine_runs_more_on_weekends(self):
        washer = create_appliance("washing_machine", "washer", seed=11)
        weekday_runs = weekend_runs = weekdays = weekend_days = 0
        for offset in range(140):
            day = date(2026, 11, 16) + timedelta(days=offset)
            runs = sum(1 for scheduled in washer.phases_for_day(day) if scheduled.phase.name == "heat")
            if day.weekday() >= 5:
                weekend_runs += runs
                weekend_days += 1
            else:
                weekday_runs += runs
                weekdays += 1
        self.assertGreater(weekend_runs / weekend_days, weekday_runs / weekdays)

    def test_heater_phase_is_resistive(self):
        washer = create_appliance("washing_machine", "washer", seed=5)
        for offset in range(30):
            for scheduled in washer.phases_for_day(date(2026, 11, 16) + timedelta(days=offset)):
                if scheduled.phase.name == "heat":
                    load = washer.load_at(scheduled.start + timedelta(minutes=1))
                    self.assertEqual(load.power_factor, 1.0)
                    self.assertGreater(load.watts, 1500)
                    return
        self.fail("no washing machine run in 30 days")

    def test_new_devices_daily_energy_is_realistic(self):
        expected_kwh = {"pc": (0.1, 1.5), "laptop_charger": (0.05, 0.4),
                        "phone_charger": (0.005, 0.06), "air_fryer": (0.05, 0.6)}
        for kind, (low, high) in expected_kwh.items():
            appliance = create_appliance(kind, kind, seed=42)
            days = [date(2026, 11, 16) + timedelta(days=offset) for offset in range(7)]
            average = sum(daily_kwh(appliance, day, step_s=30) for day in days) / len(days)
            with self.subTest(kind=kind, kwh=round(average, 3)):
                self.assertGreater(average, low)
                self.assertLess(average, high)

    def test_air_fryer_thermostat_switches_the_element(self):
        fryer = create_appliance("air_fryer", "air_fryer", seed=2)
        for offset in range(30):
            phases = fryer.phases_for_day(date(2026, 11, 16) + timedelta(days=offset))
            if phases:
                run_start, run_end = phases[0].start, phases[24].end   # preheat + 12 on/off cycles
                break
        else:
            self.fail("no air fryer run in 30 days")
        heating = []
        moment = run_start
        while moment < run_end:
            heating.append(fryer.load_at(moment).watts > 1000)
            moment += timedelta(seconds=5)
        switches = sum(1 for before, after in zip(heating, heating[1:]) if before != after)
        self.assertGreaterEqual(switches, 20)

    def test_unknown_appliance_is_rejected(self):
        with self.assertRaises(ValueError):
            create_appliance("toaster", "toaster", seed=1)


class HouseholdTests(unittest.TestCase):
    DAYS = [date(2026, 1, 5) + timedelta(days=offset) for offset in range(365)]

    def test_same_seed_gives_the_same_household(self):
        day = date(2026, 6, 1)
        self.assertEqual(Household(3).day(day), Household(3).day(day))
        with self.assertRaises(ValueError):
            Household(3).day(Household.EPOCH - timedelta(days=1))

    def test_laundry_depends_on_the_previous_days(self):
        household = Household(42)
        days = [household.day(day) for day in self.DAYS]
        after_a_wash, after_three_days_without = [], []
        for index in range(3, len(days)):
            if days[index].away or any(day.away for day in days[index - 3:index]):
                continue
            washed = bool(days[index].laundry_hours)
            if days[index - 1].laundry_hours:
                after_a_wash.append(washed)
            elif not any(day.laundry_hours for day in days[index - 3:index]):
                after_three_days_without.append(washed)
        self.assertLess(sum(after_a_wash) / len(after_a_wash), 0.3)
        self.assertGreater(sum(after_three_days_without) / len(after_three_days_without), 0.7)

    def test_dishwasher_runs_a_few_times_a_week_when_someone_is_home(self):
        household = Household(42)
        days = [household.day(day) for day in self.DAYS]
        runs_per_week = sum(len(day.dishwasher_hours) for day in days) / 52
        self.assertGreater(runs_per_week, 3)
        self.assertLess(runs_per_week, 6)
        self.assertFalse(any(day.dishwasher_hours or day.laundry_hours for day in days if day.away))

    def test_only_the_fridge_runs_while_away(self):
        household = Household(42)
        away_day = next(day for day in self.DAYS if household.day(day).away)
        for kind in ("kettle", "tv", "pc", "laptop_charger", "phone_charger", "air_fryer", "washing_machine",
                     "dishwasher"):
            appliance = create_appliance(kind, kind, seed=42, household=household)
            with self.subTest(kind=kind):
                self.assertEqual(appliance.phases_for_day(away_day), [])
        fridge = create_appliance("fridge", "fridge", seed=42, household=household)
        self.assertGreater(daily_kwh(fridge, away_day), 0.4)


if __name__ == "__main__":
    unittest.main()
