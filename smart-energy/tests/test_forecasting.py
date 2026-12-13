import importlib.util
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np

from forecasting.dataset import EnergyHistory, output_starts, simulate, split_days, windows
from forecasting.evaluate import errors, same_time_last_week, same_time_yesterday, typical_day, typical_days
from forecasting.features import (HISTORY, HISTORY_DAYS, HORIZON, SLOTS_PER_DAY, STEPS, Scales, feature_count,
                                  input_features)

MODELS = Path(__file__).resolve().parent.parent / "forecasting" / "models"
FRIDAY = datetime(2026, 11, 20)
WEEK = 1 + 4                        # first daily-total column of the plug
HOUSEHOLD_WEEK = WEEK + HISTORY_DAYS
PLUG = HOUSEHOLD_WEEK + HISTORY_DAYS


def unit_scales(plug_count: int) -> Scales:
    return Scales(np.ones(plug_count), np.ones(plug_count), 1.0)


class FeaturesTest(unittest.TestCase):
    def test_shape_and_plug_identity(self):
        features = input_features(np.zeros((HISTORY, 9)), FRIDAY, plug_index=2, scales=unit_scales(9))
        self.assertEqual(features.shape, (STEPS, feature_count(9)))
        self.assertTrue(np.all(features[:, PLUG + 2] == 1.0))
        self.assertEqual(features[:, PLUG:].sum(), STEPS)

    def test_last_24_hours_in_detail_and_7_daily_totals(self):
        # Plug 0 uses `day index` Wh in every slot of that day; plug 1 uses 1 Wh per slot.
        history = np.stack([np.repeat(np.arange(7.0), SLOTS_PER_DAY), np.ones(HISTORY)], axis=1)
        features = input_features(history, FRIDAY, 0, unit_scales(2))
        np.testing.assert_array_equal(features[:, 0], 6.0)                       # yesterday, slot by slot
        np.testing.assert_array_equal(features[0, WEEK:WEEK + 7], np.arange(7.0) * SLOTS_PER_DAY)
        np.testing.assert_array_equal(features[0, HOUSEHOLD_WEEK:HOUSEHOLD_WEEK + 7],
                                      (np.arange(7.0) + 1) * SLOTS_PER_DAY)

    def test_weekend_flags_follow_each_slot(self):
        # Forecast from Friday noon: output slots run into Saturday, input slots are Thursday/Friday.
        features = input_features(np.zeros((HISTORY, 1)), FRIDAY.replace(hour=12), 0, unit_scales(1))
        self.assertTrue(np.all(features[:, 3] == 0))
        self.assertTrue(np.all(features[:48, 4] == 0))
        self.assertTrue(np.all(features[48:, 4] == 1))
        sunday = input_features(np.zeros((HISTORY, 1)), datetime(2026, 11, 22), 0, unit_scales(1))
        self.assertTrue(np.all(sunday[:, 3:5] == 1))

    def test_time_of_day(self):
        features = input_features(np.zeros((HISTORY, 1)), FRIDAY.replace(hour=6), 0, unit_scales(1))
        self.assertAlmostEqual(features[0, 1], 1.0, places=5)   # sin at 06:00
        self.assertAlmostEqual(features[0, 2], 0.0, places=5)   # cos at 06:00

    def test_history_must_be_7_days(self):
        with self.assertRaises(ValueError):
            input_features(np.zeros((HISTORY - 1, 1)), FRIDAY, 0, unit_scales(1))

    def test_scales_come_from_training_data(self):
        energy = np.zeros((2 * SLOTS_PER_DAY, 2))
        energy[5] = [40.0, 2.0]
        energy[100] = [10.0, 2.0]
        scales = Scales.fit(energy)
        np.testing.assert_array_equal(scales.slot_wh, [40.0, 2.0])
        np.testing.assert_array_equal(scales.daily_wh, [25.0, 2.0])
        self.assertEqual(scales.household_daily_wh, 27.0)


class DatasetTest(unittest.TestCase):
    def config(self, folder: str) -> Path:
        path = Path(folder) / "plugs.json"
        path.write_text(json.dumps({"seed": 7, "plugs": [{"name": "fridge", "appliance": "fridge"},
                                                         {"name": "kettle", "appliance": "kettle"}]}))
        return path

    def test_simulated_history_is_realistic_and_repeatable(self):
        with tempfile.TemporaryDirectory() as folder:
            first = simulate(self.config(folder), datetime(2026, 11, 16), days=2)
            second = simulate(self.config(folder), datetime(2026, 11, 16), days=2)
        self.assertEqual(first.energy_wh.shape, (2 * SLOTS_PER_DAY, 2))
        self.assertEqual(first.plugs, ["fridge", "kettle"])
        np.testing.assert_array_equal(first.energy_wh, second.energy_wh)
        fridge_kwh_per_day = first.energy_wh[:, 0].sum() / 2 / 1000
        self.assertGreater(fridge_kwh_per_day, 0.4)
        self.assertLess(fridge_kwh_per_day, 1.5)

    def test_save_and_load(self):
        history = EnergyHistory(datetime(2026, 6, 1), ["a", "b"], np.arange(4.0 * SLOTS_PER_DAY).reshape(-1, 2))
        with tempfile.TemporaryDirectory() as folder:
            history.save(Path(folder) / "history.npz")
            loaded = EnergyHistory.load(Path(folder) / "history.npz")
        self.assertEqual((loaded.start, loaded.plugs), (history.start, history.plugs))
        np.testing.assert_array_equal(loaded.energy_wh, history.energy_wh)

    def test_split_is_chronological_and_skips_the_first_week(self):
        history = EnergyHistory(datetime(2026, 6, 1), ["a"], np.zeros((20 * SLOTS_PER_DAY, 1)))
        split = split_days(history, validation_days=4, test_days=3)
        self.assertEqual((split.train, split.validation, split.test), (range(7, 13), range(13, 17), range(17, 20)))

    def test_windows_pair_the_last_week_with_the_next_24_h(self):
        energy = np.arange(9.0 * SLOTS_PER_DAY).reshape(-1, 1)
        history = EnergyHistory(datetime(2026, 6, 1), ["a"], energy)
        scales = Scales(np.array([2.0]), np.array([1.0]), 1.0)
        inputs, targets = windows(history, scales, output_starts(range(7, 9), every_slots=SLOTS_PER_DAY))
        self.assertEqual(inputs.shape, (2, STEPS, feature_count(1)))
        np.testing.assert_allclose(inputs[0, :, 0] * 2.0, energy[6 * SLOTS_PER_DAY:7 * SLOTS_PER_DAY, 0])
        np.testing.assert_allclose(targets[0] * 2.0, energy[7 * SLOTS_PER_DAY:8 * SLOTS_PER_DAY, 0])
        self.assertEqual(inputs[0, 0, WEEK], energy[:SLOTS_PER_DAY, 0].sum())   # oldest of the 7 days


class EvaluateTest(unittest.TestCase):
    def test_baselines_repeat_the_past(self):
        energy = np.arange(8.0 * SLOTS_PER_DAY).reshape(-1, 1)
        start = 7 * SLOTS_PER_DAY
        np.testing.assert_array_equal(same_time_yesterday(energy, start), energy[6 * SLOTS_PER_DAY:start])
        np.testing.assert_array_equal(same_time_last_week(energy, start), energy[:SLOTS_PER_DAY])

    def test_typical_day_averages_weekdays_and_weekends_separately(self):
        # 2026-06-01 is a Monday: days 0-4 weekdays, 5-6 weekend. Energy per day = day index.
        energy = np.repeat(np.arange(14.0), SLOTS_PER_DAY).reshape(-1, 1)
        history = EnergyHistory(datetime(2026, 6, 1), ["a"], energy)
        profiles = typical_days(history, range(0, 7))
        self.assertTrue(np.all(profiles[0] == 2.0))   # mean of days 0-4
        self.assertTrue(np.all(profiles[1] == 5.5))   # mean of days 5-6
        friday_noon = 11 * SLOTS_PER_DAY + 48           # day 11 is a Friday
        forecast = typical_day(profiles, history, friday_noon)
        self.assertTrue(np.all(forecast[:48] == 2.0) and np.all(forecast[48:] == 5.5))

    def test_errors(self):
        actual = np.full((2, HORIZON, 2), 10.0)
        forecast = actual + np.array([1.0, -3.0])
        result = errors(actual, forecast, ["a", "b"])
        self.assertAlmostEqual(result["plugs"]["a"]["mae_wh"], 1.0)
        self.assertAlmostEqual(result["plugs"]["b"]["rmse_wh"], 3.0)
        self.assertAlmostEqual(result["total"]["mae_wh"], 2.0)          # +1 and -3 per slot
        self.assertAlmostEqual(result["total"]["mape_percent"], 10.0)   # 2 Wh of 20 Wh


@unittest.skipUnless(importlib.util.find_spec("ai_edge_litert") and (MODELS / "forecaster_int8.tflite").exists(),
                     "needs LiteRT (pip install ai-edge-litert) and a trained model (python -m forecasting.train)")
class PredictorTest(unittest.TestCase):
    def test_trained_models_forecast_the_next_24_hours(self):
        from forecasting.predictor import Forecaster

        for name in ("forecaster_float32.tflite", "forecaster_int8.tflite"):
            forecaster = Forecaster(MODELS / name, MODELS / "metadata.json")
            # A plausible week: every plug at its average daily energy, spread evenly.
            history = np.tile(forecaster.scales.daily_wh / SLOTS_PER_DAY, (HISTORY, 1))
            forecast = forecaster.forecast(history, FRIDAY)
            fridge = forecaster.plugs.index("fridge")
            with self.subTest(model=name):
                self.assertEqual(forecast.shape, (HORIZON, len(forecaster.plugs)))
                self.assertTrue(np.all(forecast >= 0))
                # A fridge uses roughly 0.7 kWh a day; the forecast day should be in that range.
                self.assertGreater(forecast[:, fridge].sum(), 400)
                self.assertLess(forecast[:, fridge].sum(), 1100)


if __name__ == "__main__":
    unittest.main()
