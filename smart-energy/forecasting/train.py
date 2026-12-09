"""python -m forecasting.train: simulated history -> LSTM -> TFLite -> comparison with the baselines.

Writes to forecasting/models/:
    forecaster_float32.tflite   the model the edge runs
    forecaster_int8.tflite      the same with int8 weights (dynamic-range quantization), half the size
    metadata.json                                       plug order and scales, needed to build the input
    results.json                                        test errors, model size and inference time
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from .dataset import EnergyHistory, output_starts, simulate, split_days, windows
from .evaluate import actual, errors, same_time_last_week, same_time_yesterday, typical_day, typical_days
from .features import HORIZON, LOOKBACK, SLOT_MINUTES, SLOTS_PER_DAY, feature_count
from .predictor import Forecaster

PROJECT = Path(__file__).resolve().parent.parent


def load_or_simulate(path: Path, config: Path, start: datetime, days: int) -> EnergyHistory:
    if path.exists():
        history = EnergyHistory.load(path)
        if history.start == start and history.days == days:
            print(f"using {path} ({days} days from {start:%Y-%m-%d})")
            return history
    print(f"simulating {days} days of the household from {start:%Y-%m-%d} ...")
    history = simulate(config, start, days)
    history.save(path)
    return history


def build_model(features: int, batch_size: int | None = None):
    import tensorflow as tf

    inputs = tf.keras.Input((LOOKBACK, features), batch_size=batch_size)
    hidden = tf.keras.layers.LSTM(32)(inputs)
    # Softplus keeps the energy positive without blocking learning: with a ReLU, rarely used appliances
    # (kettle, air fryer) got stuck at 0; a linear output went negative and clipping it biased totals up.
    outputs = tf.keras.layers.Dense(HORIZON, activation="softplus")(hidden)
    model = tf.keras.Model(inputs, outputs)
    model.compile(optimizer=tf.keras.optimizers.Adam(1e-3), loss="mse")
    return model


def to_tflite(model, features: int, int8_weights: bool = False) -> bytes:
    """TFLite flatbuffer of the trained model, optionally with its weights quantized to int8.

    Full integer quantization (int8 activations too) is not used: TensorFlow 2.22 crashes calibrating
    the LSTM loop, and unrolling the 96 steps to avoid that makes the model about 14x larger.
    """
    import tensorflow as tf

    # Same weights with a batch of one: what the edge runs.
    single = build_model(features, batch_size=1)
    single.set_weights(model.get_weights())
    converter = tf.lite.TFLiteConverter.from_keras_model(single)
    if int8_weights:
        converter.optimizations = [tf.lite.Optimize.DEFAULT]
    return converter.convert()


def tflite_forecasts(forecaster: Forecaster, history: EnergyHistory, starts: list[int]) -> tuple[np.ndarray, float]:
    """Forecasts (len(starts), HORIZON, plugs) and the mean time of one forecast in milliseconds."""
    forecasts = np.zeros((len(starts), HORIZON, len(history.plugs)))
    began = time.perf_counter()
    for row, start in enumerate(starts):
        for column, plug in enumerate(history.plugs):
            past = history.energy_wh[start - LOOKBACK:start, column]
            forecasts[row, :, column] = forecaster.forecast(plug, past, history.slot_time(start))
    elapsed_ms = 1000 * (time.perf_counter() - began) / (len(starts) * len(history.plugs))
    return forecasts, elapsed_ms


def print_results(results: dict, plugs: list[str]) -> None:
    print(f"\nTest set: day-ahead forecasts made at midnight, errors in Wh per 15-minute slot")
    print(f"{'model':25} {'total MAE':>10} {'total RMSE':>11} {'MAPE %':>8} {'day kWh err %':>14} {'size KB':>8} {'ms/forecast':>12}")
    for name, model in results.items():
        total = model["errors"]["total"]
        size = f"{model['size_bytes'] / 1024:.1f}" if "size_bytes" in model else "-"
        latency = f"{model['latency_ms']:.2f}" if "latency_ms" in model else "-"
        print(f"{name:25} {total['mae_wh']:10.1f} {total['rmse_wh']:11.1f} {total['mape_percent']:8.1f} "
              f"{total['daily_energy_error_percent']:14.1f} {size:>8} {latency:>12}")
    print(f"\nRMSE per plug (Wh per slot)")
    print(f"{'plug':16}" + "".join(f"{name:>25}" for name in results))
    for plug in plugs:
        print(f"{plug:16}" + "".join(f"{model['errors']['plugs'][plug]['rmse_wh']:25.1f}" for model in results.values()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m forecasting.train", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=PROJECT / "config" / "plugs.json")
    parser.add_argument("--start", type=datetime.fromisoformat, default=datetime(2026, 6, 1),
                        help="first simulated day (default 2026-06-01)")
    parser.add_argument("--days", type=int, default=182, help="days of history to simulate (default 182 = 26 weeks)")
    parser.add_argument("--validation-days", type=int, default=28)
    parser.add_argument("--test-days", type=int, default=28)
    parser.add_argument("--epochs", type=int, default=60, help="maximum; training stops when validation stops improving")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--data", type=Path, default=PROJECT / "data" / "history.npz")
    parser.add_argument("--output", type=Path, default=PROJECT / "forecasting" / "models")
    arguments = parser.parse_args(argv)

    import tensorflow as tf

    history = load_or_simulate(arguments.data, arguments.config, arguments.start, arguments.days)
    split = split_days(history, arguments.validation_days, arguments.test_days)
    plugs = history.plugs
    # Per-plug scale from the training period only, so nothing leaks from the test weeks.
    scale = np.maximum(history.energy_wh[:split.validation.start * SLOTS_PER_DAY].max(axis=0), 1.0)
    features = feature_count(len(plugs))

    train_x, train_y = windows(history, scale, output_starts(split.train, every_slots=4))
    validation_x, validation_y = windows(history, scale, output_starts(split.validation, every_slots=4))
    print(f"training on {len(train_x)} windows, validating on {len(validation_x)}")

    tf.keras.utils.set_random_seed(arguments.seed)
    model = build_model(features)
    stop = tf.keras.callbacks.EarlyStopping(monitor="val_loss", patience=6, restore_best_weights=True)
    model.fit(train_x, train_y, validation_data=(validation_x, validation_y), epochs=arguments.epochs,
              batch_size=256, callbacks=[stop], verbose=2)

    arguments.output.mkdir(parents=True, exist_ok=True)
    metadata_path = arguments.output / "metadata.json"
    metadata_path.write_text(json.dumps({"plugs": plugs, "scale_wh": scale.round(3).tolist(),
                                         "slot_minutes": SLOT_MINUTES, "lookback": LOOKBACK,
                                         "horizon": HORIZON}, indent=2) + "\n", encoding="utf-8")
    model_paths = {"lstm_tflite_float32": arguments.output / "forecaster_float32.tflite",
                   "lstm_tflite_int8_weights": arguments.output / "forecaster_int8.tflite"}
    model_paths["lstm_tflite_float32"].write_bytes(to_tflite(model, features))
    model_paths["lstm_tflite_int8_weights"].write_bytes(to_tflite(model, features, int8_weights=True))

    # Day-ahead forecasts at midnight on every test day.
    test_starts = output_starts(split.test, every_slots=SLOTS_PER_DAY)
    truth = actual(history.energy_wh, test_starts)
    profiles = typical_days(history, split.train)
    results = {
        "same_time_yesterday": {"forecasts": np.stack([same_time_yesterday(history.energy_wh, s) for s in test_starts])},
        "same_time_last_week": {"forecasts": np.stack([same_time_last_week(history.energy_wh, s) for s in test_starts])},
        "typical_day": {"forecasts": np.stack([typical_day(profiles, history, s) for s in test_starts])},
    }
    test_x, _ = windows(history, scale, test_starts)
    keras_scaled = model.predict(test_x, verbose=0).reshape(len(test_starts), len(plugs), HORIZON)
    results["lstm_keras"] = {"forecasts": keras_scaled.transpose(0, 2, 1) * scale}
    for name, path in model_paths.items():
        forecasts, latency_ms = tflite_forecasts(Forecaster(path, metadata_path), history, test_starts)
        results[name] = {"forecasts": forecasts, "size_bytes": path.stat().st_size, "latency_ms": latency_ms}

    for model_result in results.values():
        model_result["errors"] = errors(truth, model_result.pop("forecasts"), plugs)
    print_results(results, plugs)
    summary = {"data": {"start": f"{history.start:%Y-%m-%d}", "days": history.days,
                        "train_days": len(split.train), "validation_days": len(split.validation),
                        "test_days": len(split.test)},
               "models": results}
    (arguments.output / "results.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"\nmodels and results written to {arguments.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
