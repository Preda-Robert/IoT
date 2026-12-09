"""Model input for one forecast: a plug's energy over the last 24 h, plus calendar information.

The forecast covers the 96 quarter-hours after output_start. Input step i is the slot exactly
24 h before output slot i, so each step carries:

    energy of that slot yesterday (divided by the plug's scale)
    sin / cos of the time of day (the same for both slots)
    weekend flag of the input slot's day and of the output slot's day (e.g. Friday -> Saturday)
    one-hot plug identity (one model serves every plug)

Only numpy is needed, so the gateway can build the same input without TensorFlow.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

SLOT_MINUTES = 15
SLOTS_PER_DAY = 24 * 60 // SLOT_MINUTES   # 96
LOOKBACK = SLOTS_PER_DAY                  # input: the last 24 h
HORIZON = SLOTS_PER_DAY                   # output: the next 24 h
CALENDAR_FEATURES = 4                     # sin, cos, weekend (input day), weekend (output day)


def feature_count(plug_count: int) -> int:
    return 1 + CALENDAR_FEATURES + plug_count


def input_features(history_scaled: np.ndarray, output_start: datetime, plug_index: int,
                   plug_count: int) -> np.ndarray:
    """(LOOKBACK, feature_count) float32 array for one plug and one forecast."""
    if history_scaled.shape != (LOOKBACK,):
        raise ValueError(f"need {LOOKBACK} slots of history, got {history_scaled.shape}")
    minutes = (output_start.hour * 60 + output_start.minute + SLOT_MINUTES * np.arange(LOOKBACK)) % (24 * 60)
    angle = 2 * np.pi * minutes / (24 * 60)
    output_days = [(output_start + timedelta(minutes=SLOT_MINUTES * step)).weekday() for step in range(LOOKBACK)]
    output_weekend = np.array([day >= 5 for day in output_days], dtype=np.float32)
    input_weekend = np.array([(day - 1) % 7 >= 5 for day in output_days], dtype=np.float32)

    features = np.zeros((LOOKBACK, feature_count(plug_count)), dtype=np.float32)
    features[:, 0] = history_scaled
    features[:, 1] = np.sin(angle)
    features[:, 2] = np.cos(angle)
    features[:, 3] = input_weekend
    features[:, 4] = output_weekend
    features[:, 1 + CALENDAR_FEATURES + plug_index] = 1.0
    return features
