"""Model input for one forecast of one plug: the last 7 days of the household, plus calendar information.

The forecast covers the 96 quarter-hours after output_start. The LSTM reads 96 steps; step i is the slot
exactly 24 h before output slot i and carries:

    that slot's energy (divided by the plug's largest 15-minute energy)
    sin / cos of the time of day
    weekend flag of the input slot's day and of the output slot's day (e.g. Friday -> Saturday)
    the plug's energy on each of the last 7 days (divided by its average day)
    the household's energy on each of the last 7 days (divided by its average day)
    one-hot plug identity (one model serves every plug)

The daily totals are how the model sees the week: whether the washing machine ran on each day, whether
the house was empty. Feeding all 672 slots one by one would make the LSTM 7x slower for detail that does
not matter, since what counts is whether something ran on a day, not at which minute.

Only numpy is needed, so the gateway can build the same input without TensorFlow.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

SLOT_MINUTES = 15
SLOTS_PER_DAY = 24 * 60 // SLOT_MINUTES   # 96
HISTORY_DAYS = 7
HISTORY = HISTORY_DAYS * SLOTS_PER_DAY    # slots of history one forecast needs (672)
STEPS = SLOTS_PER_DAY                     # LSTM steps: the last 24 h in detail
HORIZON = SLOTS_PER_DAY                   # output: the next 24 h
CALENDAR_FEATURES = 4                     # sin, cos, weekend (input day), weekend (output day)


@dataclass(frozen=True)
class Scales:
    """Divisors that bring every plug's energy to a similar range, taken from the training data."""

    slot_wh: np.ndarray        # per plug: largest 15-minute energy
    daily_wh: np.ndarray       # per plug: average daily energy
    household_daily_wh: float  # average daily energy of the whole household

    @classmethod
    def fit(cls, energy_wh: np.ndarray) -> Scales:
        """From whole days of training data, shape (slots, plugs)."""
        days = energy_wh.reshape(-1, SLOTS_PER_DAY, energy_wh.shape[1]).sum(axis=1)
        return cls(np.maximum(energy_wh.max(axis=0), 1.0), np.maximum(days.mean(axis=0), 1.0),
                   float(days.sum(axis=1).mean()))


def feature_count(plug_count: int) -> int:
    return 1 + CALENDAR_FEATURES + 2 * HISTORY_DAYS + plug_count


def input_features(history_wh: np.ndarray, output_start: datetime, plug_index: int, scales: Scales) -> np.ndarray:
    """(STEPS, feature_count) float32 input from the last HISTORY slots of every plug, shape (HISTORY, plugs)."""
    plug_count = len(scales.slot_wh)
    if history_wh.shape != (HISTORY, plug_count):
        raise ValueError(f"need {HISTORY} slots of {plug_count} plugs, got {history_wh.shape}")
    minutes = (output_start.hour * 60 + output_start.minute + SLOT_MINUTES * np.arange(STEPS)) % (24 * 60)
    angle = 2 * np.pi * minutes / (24 * 60)
    output_days = [(output_start + timedelta(minutes=SLOT_MINUTES * step)).weekday() for step in range(STEPS)]
    daily = history_wh.reshape(HISTORY_DAYS, SLOTS_PER_DAY, plug_count).sum(axis=1)  # oldest day first

    features = np.zeros((STEPS, feature_count(plug_count)), dtype=np.float32)
    features[:, 0] = history_wh[-STEPS:, plug_index] / scales.slot_wh[plug_index]
    features[:, 1] = np.sin(angle)
    features[:, 2] = np.cos(angle)
    features[:, 3] = [(day - 1) % 7 >= 5 for day in output_days]
    features[:, 4] = [day >= 5 for day in output_days]
    week = 1 + CALENDAR_FEATURES
    features[:, week:week + HISTORY_DAYS] = daily[:, plug_index] / scales.daily_wh[plug_index]
    features[:, week + HISTORY_DAYS:week + 2 * HISTORY_DAYS] = daily.sum(axis=1) / scales.household_daily_wh
    features[:, week + 2 * HISTORY_DAYS + plug_index] = 1.0
    return features
