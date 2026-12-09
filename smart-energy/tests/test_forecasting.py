import importlib.util
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np

from forecasting.dataset import EnergyHistory, output_starts, simulate, split_days, windows
from forecasting.evaluate import errors, same_time_last_week, same_time_yesterday, typical_day, typical_days
from forecasting.features import HORIZON, LOOKBACK, SLOTS_PER_DAY, feature_count, input_features

MODELS = Path(__file__).resolve().parent.parent / "forecasting" / "models"
FRIDAY = datetime(2026, 11, 20)


class FeaturesTest(unittest.TestCase):
    def test_shape_and_plug_identity(self):
        features = input_features(np.zeros(LOOKBACK), FRIDAY, plug_index=2, plug_count=9)
        self.assertEqual(features.shape, (LOOKBACK, feature_count(9)))
        self.assertTrue(np.all(features[:, 5 + 2] == 1.0))
        self.assertEqual(features[:, 5:].sum(), LOOKBACK)

    def test_weekend_flags_follow_each_slot(self):
        # Forecast from Friday noon: output slots run into Saturday, input slots are Thursday/Friday.
        features = input_features(np.zeros(LOOKBACK), FRIDAY.replace(hour=12), 0, 1)
        self.assertTrue(np.all(features[:, 3] == 0))
        self.assertTrue(np.all(features[:48, 4] == 0))
        self.assertTrue(np.all(features[48:, 4] == 1))
        sunday = input_features(np.zeros(LOOKBACK), datetime(2026, 11, 22), 0, 1)
        self.assertTrue(np.all(sunday[:, 3:5] == 1))

    def test_time_of_day(self):
        features = input_features(np.zeros(LOOKBACK), FRIDAY.replace(hour=6), 0, 1)
        self.assertAlmostEqual(features[0, 1], 1.0, places=5)   # sin at 06:00
        self.assertAlmostEqual(features[0, 2], 0.0, places=5)   # cos at 06:00

    def test_history_must_be_24_hours(self):
        with self.assertRaises(ValueError):
            input_features(np.zeros(LOOKBACK - 1), FRIDAY, 0, 1)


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

    def test_split_is_chronological(self):
        history = EnergyHistory(datetime(2026, 6, 1), ["a"], np.zeros((20 * SLOTS_PER_DAY, 1)))
        split = split_days(history, validation_days=4, test_days=3)
        self.assertEqual((split.train, split.validation, split.test), (range(1, 13), range(13, 17), range(17, 20)))

    def test_windows_pair_the_last_24_h_with_the_next_24_h(self):
        energy = np.arange(3.0 * SLOTS_PER_DAY).reshape(-1, 1)
        history = EnergyHistory(datetime(2026, 6, 1), ["a"], energy)
        scale = np.array([2.0])
        inputs, targets = windows(history, scale, output_starts(range(1, 3), every_slots=SLOTS_PER_DAY))
        self.assertEqual(inputs.shape, (2, LOOKBACK, feature_count(1)))
        np.testing.assert_allclose(inputs[0, :, 0] * 2.0, energy[:SLOTS_PER_DAY, 0])
        np.testing.assert_allclose(targets[0] * 2.0, energy[SLOTS_PER_DAY:2 * SLOTS_PER_DAY, 0])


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
            history = np.full(LOOKBACK, 20.0)
            forecast = forecaster.forecast("fridge", history, FRIDAY)
            with self.subTest(model=name):
                self.assertEqual(forecast.shape, (HORIZON,))
                self.assertTrue(np.all(forecast >= 0))
                # A fridge uses roughly 15-30 Wh per quarter-hour; the forecast should be in that range.
                self.assertGreater(forecast.mean(), 5)
                self.assertLess(forecast.mean(), 60)


if __name__ == "__main__":
    unittest.main()
