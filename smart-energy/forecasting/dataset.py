"""Forecasting dataset: energy per plug per 15-minute slot, from the simulated household.

The appliances' true power (emulator/profiles.py) is integrated every 10 s. The metering chip's
±1 % error is left out: it averages away over 15 minutes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .features import HISTORY, HISTORY_DAYS, HORIZON, SLOT_MINUTES, SLOTS_PER_DAY, Scales, input_features

SAMPLE_S = 10


@dataclass
class EnergyHistory:
    start: datetime         # midnight at the start of the first slot
    plugs: list[str]
    energy_wh: np.ndarray   # (slots, plugs)

    @property
    def days(self) -> int:
        return len(self.energy_wh) // SLOTS_PER_DAY

    def slot_time(self, slot: int) -> datetime:
        return self.start + timedelta(minutes=SLOT_MINUTES * int(slot))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, start=self.start.isoformat(), plugs=np.array(self.plugs), energy_wh=self.energy_wh)

    @classmethod
    def load(cls, path: Path) -> EnergyHistory:
        with np.load(path) as data:
            return cls(datetime.fromisoformat(str(data["start"])), [str(plug) for plug in data["plugs"]],
                       data["energy_wh"])


def simulate(config_path: Path, start: datetime, days: int) -> EnergyHistory:
    """Energy per slot of every plug in the emulator config, over `days` days from `start` (midnight)."""
    from emulator.config import build_nodes, load_config  # only needed to generate data

    nodes = build_nodes(load_config(config_path))
    samples_per_slot = SLOT_MINUTES * 60 // SAMPLE_S
    energy = np.zeros((days * SLOTS_PER_DAY, len(nodes)))
    moment = start
    for slot in range(len(energy)):
        for _ in range(samples_per_slot):
            for column, node in enumerate(nodes):
                energy[slot, column] += node.appliance.load_at(moment).watts
            moment += timedelta(seconds=SAMPLE_S)
    return EnergyHistory(start, [node.name for node in nodes], energy * SAMPLE_S / 3600.0)


@dataclass(frozen=True)
class Split:
    """Which days' forecasts are used for training, validation and testing (day indices)."""

    train: range
    validation: range
    test: range


def split_days(history: EnergyHistory, validation_days: int, test_days: int) -> Split:
    """Chronological split; the first week is input only, since a forecast needs the previous 7 days."""
    test_start = history.days - test_days
    validation_start = test_start - validation_days
    if validation_start <= HISTORY_DAYS:
        raise ValueError(f"{history.days} days are too few for {validation_days} + {test_days} held-out days")
    return Split(range(HISTORY_DAYS, validation_start), range(validation_start, test_start),
                 range(test_start, history.days))


def output_starts(days: range, every_slots: int) -> list[int]:
    """Slot indices at which forecasts start, within the given days."""
    return list(range(days.start * SLOTS_PER_DAY, days.stop * SLOTS_PER_DAY - HORIZON + 1, every_slots))


def windows(history: EnergyHistory, scales: Scales, starts: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """Model inputs (samples, STEPS, features) and targets (samples, HORIZON), scaled, for every plug."""
    inputs, targets = [], []
    for start in starts:
        past = history.energy_wh[start - HISTORY:start]
        output_start = history.slot_time(start)
        for plug in range(len(history.plugs)):
            inputs.append(input_features(past, output_start, plug, scales))
            targets.append(history.energy_wh[start:start + HORIZON, plug] / scales.slot_wh[plug])
    return np.stack(inputs), np.stack(targets).astype(np.float32)
