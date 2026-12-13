import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from forecasting.features import HISTORY, HORIZON
from gateway.forecast import EdgeForecaster
from gateway.processing import Gateway
from gateway.quarter_hours import QuarterHours
from tests.test_gateway import sensor_payload

ZONE = timezone(timedelta(hours=2))
MIDNIGHT = datetime(2026, 11, 23, tzinfo=ZONE)


def filled(days: float, plugs=("fridge", "kettle"), end: datetime = MIDNIGHT) -> QuarterHours:
    """10 Wh per plug in every quarter-hour of the `days` days before `end`, added in time order."""
    quarter_hours = QuarterHours()
    for slot in range(int(days * 96), 0, -1):
        for plug in plugs:
            quarter_hours.add(plug, end - timedelta(minutes=15 * slot), 10.0)
    return quarter_hours


class StubModel:
    plugs = ["fridge", "kettle"]

    def __init__(self):
        self.calls = []

    def forecast(self, history, start):
        self.calls.append((history, start))
        return np.full((HORIZON, len(self.plugs)), 2.0)


class QuarterHoursTest(unittest.TestCase):
    def test_minutes_add_up_per_quarter_hour(self):
        quarter_hours = QuarterHours()
        for minute in range(30):
            quarter_hours.add("fridge", MIDNIGHT + timedelta(minutes=minute), 1.5)
        history = quarter_hours.history(["fridge"], MIDNIGHT + timedelta(minutes=30))
        self.assertIsNone(history)   # half an hour is not 7 days

        quarter_hours = filled(7)
        history = quarter_hours.history(["fridge", "kettle", "tv"], MIDNIGHT)
        self.assertEqual(history.shape, (HISTORY, 3))
        self.assertTrue(np.all(history[:, :2] == 10.0))
        self.assertTrue(np.all(history[:, 2] == 0.0))   # a plug never heard of counts as 0 Wh

    def test_needs_seven_full_days_up_to_the_start(self):
        self.assertIsNone(filled(6.9).history(["fridge"], MIDNIGHT))
        self.assertIsNone(filled(7).history(["fridge"], MIDNIGHT + timedelta(hours=1)))   # last hour missing
        self.assertAlmostEqual(filled(7).days(), 7.0)

    def test_keeps_only_eight_days(self):
        quarter_hours = filled(10)
        self.assertAlmostEqual(quarter_hours.days(), 8.0, places=1)

    def test_replayed_minutes_are_not_counted_twice(self):
        quarter_hours = filled(7)
        before = quarter_hours.history(["fridge"], MIDNIGHT)
        for slot in range(7 * 96, 0, -1):   # the same week again, e.g. the emulator's backfill after a restart
            quarter_hours.add("fridge", MIDNIGHT - timedelta(minutes=15 * slot), 10.0)
        np.testing.assert_array_equal(quarter_hours.history(["fridge"], MIDNIGHT), before)

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            filled(7).save(path)
            loaded = QuarterHours.load(path)
            missing = QuarterHours.load(Path(folder) / "missing.json")
        np.testing.assert_array_equal(loaded.history(["fridge"], MIDNIGHT), filled(7).history(["fridge"], MIDNIGHT))
        self.assertEqual(missing.days(), 0.0)
        loaded.add("fridge", MIDNIGHT - timedelta(minutes=15), 10.0)   # a replay after loading is ignored too
        self.assertEqual(loaded.history(["fridge"], MIDNIGHT)[-1, 0], 10.0)


class GatewayFeedsQuarterHoursTest(unittest.TestCase):
    def test_each_minute_summary_adds_its_energy(self):
        gateway = Gateway(window_s=60, log=lambda text: None, quarter_hours=filled(7, end=MIDNIGHT))
        # 120 W for two minutes; the second minute's summary is published when the third minute starts.
        for second in range(0, 130, 10):
            gateway.handle("tele/fridge/SENSOR", sensor_payload(MIDNIGHT + timedelta(seconds=second), power=120.0))
        history = gateway.forecast_history(["fridge"], MIDNIGHT + timedelta(minutes=15))
        self.assertIsNotNone(history)
        self.assertAlmostEqual(history[-1, 0], 2 * 120.0 * 60 / 3600)   # 4 Wh in the 00:00-00:15 slot


class EdgeForecasterTest(unittest.TestCase):
    def setUp(self):
        self.log = []

    def test_waits_for_seven_days_of_history(self):
        gateway = Gateway(log=self.log.append, quarter_hours=filled(3))
        forecaster = EdgeForecaster(gateway, StubModel(), log=self.log.append)
        self.assertIsNone(forecaster.run_if_due(MIDNIGHT + timedelta(minutes=2)))
        self.assertIsNone(forecaster.run_if_due(MIDNIGHT + timedelta(minutes=3)))
        self.assertEqual(len(self.log), 1)   # said once per hour, not every check
        self.assertIsNone(forecaster.latest)

    def test_forecasts_once_per_hour(self):
        model = StubModel()
        with tempfile.TemporaryDirectory() as folder:
            history_file = Path(folder) / "history.json"
            gateway = Gateway(log=self.log.append, quarter_hours=filled(7))
            forecaster = EdgeForecaster(gateway, model, history_file, log=self.log.append)
            self.assertIsNone(forecaster.run_if_due(MIDNIGHT))   # the hour's last minute may still come in
            message = forecaster.run_if_due(MIDNIGHT + timedelta(minutes=1))
            self.assertIsNone(forecaster.run_if_due(MIDNIGHT + timedelta(minutes=30)))
            saved = history_file.exists()

        self.assertEqual((message.topic, message.retain), ("upstream/forecast", True))
        payload = json.loads(message.payload)
        self.assertEqual(payload["Time"], "2026-11-23T00:00:00+02:00")
        self.assertEqual(payload["slot_minutes"], 15)
        self.assertEqual(payload["energy_wh"]["kettle"], [2.0] * HORIZON)
        self.assertEqual(forecaster.latest, payload)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(model.calls[0][0].shape, (HISTORY, 2))
        self.assertTrue(saved)

    def test_a_new_hour_gets_a_new_forecast(self):
        quarter_hours = filled(7 + 1 / 24, end=MIDNIGHT + timedelta(hours=1))
        forecaster = EdgeForecaster(Gateway(log=self.log.append, quarter_hours=quarter_hours), StubModel(),
                                    log=self.log.append)
        self.assertIsNotNone(forecaster.run_if_due(MIDNIGHT + timedelta(minutes=1)))
        self.assertIsNotNone(forecaster.run_if_due(MIDNIGHT + timedelta(hours=1, minutes=1)))


if __name__ == "__main__":
    unittest.main()
