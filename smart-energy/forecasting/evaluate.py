"""Baselines and error metrics. Forecasts are arrays of shape (forecasts, HORIZON, plugs) in Wh per slot."""

from __future__ import annotations

import numpy as np

from .dataset import EnergyHistory
from .features import HORIZON, SLOTS_PER_DAY


def typical_days(history: EnergyHistory, days: range) -> np.ndarray:
    """Average energy per slot of weekdays [0] and weekend days [1] over the given days: (2, SLOTS_PER_DAY, plugs)."""
    by_day = history.energy_wh[days.start * SLOTS_PER_DAY:days.stop * SLOTS_PER_DAY].reshape(
        len(days), SLOTS_PER_DAY, -1)
    weekend = np.array([history.slot_time(day * SLOTS_PER_DAY).weekday() >= 5 for day in days])
    return np.stack([by_day[~weekend].mean(axis=0), by_day[weekend].mean(axis=0)])


def typical_day(profiles: np.ndarray, history: EnergyHistory, start: int) -> np.ndarray:
    """Forecast = the average weekday or weekend slot: the household's habits, ignoring the last 24 h."""
    slots = start + np.arange(HORIZON)
    weekend = np.array([history.slot_time(slot).weekday() >= 5 for slot in slots], dtype=int)
    return profiles[weekend, slots % SLOTS_PER_DAY]


def same_time_yesterday(energy_wh: np.ndarray, start: int) -> np.ndarray:
    return energy_wh[start - SLOTS_PER_DAY:start - SLOTS_PER_DAY + HORIZON]


def same_time_last_week(energy_wh: np.ndarray, start: int) -> np.ndarray:
    return energy_wh[start - 7 * SLOTS_PER_DAY:start - 7 * SLOTS_PER_DAY + HORIZON]


def actual(energy_wh: np.ndarray, starts: list[int]) -> np.ndarray:
    return np.stack([energy_wh[start:start + HORIZON] for start in starts])


def errors(actual_wh: np.ndarray, forecast_wh: np.ndarray, plugs: list[str]) -> dict:
    """Per plug and for the household total: MAE and RMSE per slot (when energy is used) and the error of
    the day's energy (how much is used, e.g. whether the washing machine runs at all). MAPE only for the
    total, which is never zero."""
    difference = forecast_wh - actual_wh
    daily_difference = difference.sum(axis=1)
    result = {"plugs": {plug: {"mae_wh": float(np.mean(np.abs(difference[..., index]))),
                               "rmse_wh": float(np.sqrt(np.mean(difference[..., index] ** 2))),
                               "daily_mae_wh": float(np.mean(np.abs(daily_difference[:, index])))}
                        for index, plug in enumerate(plugs)}}
    total_actual = actual_wh.sum(axis=-1)
    total_difference = difference.sum(axis=-1)
    result["total"] = {
        "mae_wh": float(np.mean(np.abs(total_difference))),
        "rmse_wh": float(np.sqrt(np.mean(total_difference ** 2))),
        "mape_percent": float(100 * np.mean(np.abs(total_difference) / total_actual)),
        "daily_energy_error_percent": float(100 * np.mean(
            np.abs(total_difference.sum(axis=-1)) / total_actual.sum(axis=-1))),
    }
    return result
