"""python -m scheduling.experiment: what the suggestions change, for several acceptance rates.

The whole edge loop runs in one process, without MQTT, much faster than real time:
- the household is simulated from the appliances' true power every 10 s (as forecasting/dataset.py does);
- every hour, the forecaster (the TFLite model, run with LiteRT as on the gateway) predicts the next 24 h from
  the last 7 days, and the scheduler turns that into suggestions (scheduling/scheduler.py);
- the simulated user follows each suggestion with probability p (emulator/user.py).

The same household (same seed, so the same days, runs and trips) is replayed for every p; only the time at
which moved runs happen differs. The first week is only history for the forecaster and is not counted.

Prints a table and writes scheduling/results.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from emulator.config import build_nodes, load_config
from emulator.profiles import ProgramAppliance
from emulator.user import SimulatedUser
from forecasting.features import HISTORY, HISTORY_DAYS, SLOT_MINUTES, SLOTS_PER_DAY
from forecasting.predictor import Forecaster

from .scheduler import Scheduler, SchedulingConfig, load_scheduling_config

PROJECT = Path(__file__).resolve().parent.parent
SAMPLE_S = 10
SAMPLES_PER_SLOT = SLOT_MINUTES * 60 // SAMPLE_S
SLOTS_PER_HOUR = 60 // SLOT_MINUTES


def simulate(plugs_config: Path, scheduling: SchedulingConfig, model: Path, start: datetime, days: int,
             acceptance: float) -> tuple[np.ndarray, SimulatedUser]:
    """Energy (Wh per 15-minute slot, per plug) of HISTORY_DAYS + `days` days from `start`, and the user."""
    config = load_config(plugs_config)
    nodes = build_nodes(config)
    plugs = [node.name for node in nodes]
    forecaster = Forecaster(model, model.parent / "metadata.json")
    if forecaster.plugs != plugs:
        raise ValueError(f"the model was trained for {forecaster.plugs}, the config has {plugs}")
    user = SimulatedUser({node.name: node.appliance for node in nodes if isinstance(node.appliance, ProgramAppliance)},
                         acceptance, config.seed)
    scheduler = Scheduler(scheduling)

    energy = np.zeros(((HISTORY_DAYS + days) * SLOTS_PER_DAY, len(plugs)))
    moment = start
    for slot in range(len(energy)):
        if slot >= HISTORY and slot % SLOTS_PER_HOUR == 0:   # every hour, once 7 days of history exist
            forecast = forecaster.forecast(energy[slot - HISTORY:slot], moment)
            suggestions = scheduler.suggest(moment, {plug: forecast[:, column] for column, plug in enumerate(plugs)})
            for plug, suggestion in suggestions.items():
                user.set_suggestion(plug, suggestion.start if suggestion else None)
        for _ in range(SAMPLES_PER_SLOT):
            previous, moment = moment, moment + timedelta(seconds=SAMPLE_S)
            user.before_tick(previous, moment)
            for column, node in enumerate(nodes):
                # In Wh right away: the forecaster reads this array while the simulation is still running.
                energy[slot, column] += node.appliance.load_at(moment).watts * SAMPLE_S / 3600.0
    return energy, user


def outcome(energy_wh: np.ndarray, start: datetime, scheduling: SchedulingConfig, user: SimulatedUser,
            plugs: list[str]) -> dict:
    """Cost, energy per tariff band and peak power of the evaluated days (history week already removed)."""
    household = energy_wh.sum(axis=1)
    prices = scheduling.tariff.prices(start, len(household))
    bands = [scheduling.tariff.band_at(start + timedelta(minutes=SLOT_MINUTES * slot)).name
             for slot in range(len(household))]
    daily_max_w = household.reshape(-1, SLOTS_PER_DAY).max(axis=1) * SLOTS_PER_HOUR
    shiftable = [plugs.index(appliance.plug) for appliance in scheduling.appliances]
    return {
        "energy_kwh": round(float(household.sum() / 1000), 2),
        "cost": round(float(np.sum(household / 1000 * prices)), 2),
        "cost_of_shiftable_appliances": round(float(np.sum(energy_wh[:, shiftable].sum(axis=1) / 1000 * prices)), 2),
        "kwh_per_band": {band.name: round(float(sum(wh for wh, name in zip(household, bands) if name == band.name)
                                                / 1000), 2) for band in scheduling.tariff.bands},
        "max_15_min_power_w": round(float(household.max() * SLOTS_PER_HOUR)),
        "mean_daily_max_power_w": round(float(daily_max_w.mean())),
        "runs_offered": user.offered,
        "runs_moved": user.accepted,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scheduling.experiment", description=__doc__.splitlines()[0])
    parser.add_argument("--plugs", type=Path, default=PROJECT / "config" / "plugs.json")
    parser.add_argument("--scheduling", type=Path, default=PROJECT / "config" / "scheduling.json")
    parser.add_argument("--model", type=Path, default=PROJECT / "forecasting" / "models" / "forecaster_int8.tflite")
    parser.add_argument("--start", type=datetime.fromisoformat, default=datetime(2027, 1, 4),
                        help="first evaluated day (default 2027-01-04, after the forecaster's training data)")
    parser.add_argument("--weeks", type=int, default=4, help="evaluated weeks per acceptance rate (default 4)")
    parser.add_argument("--accept", type=float, nargs="+", default=[0.0, 0.3, 0.6, 0.9],
                        help="acceptance rates to compare (default 0 0.3 0.6 0.9)")
    parser.add_argument("--output", type=Path, default=PROJECT / "scheduling" / "results.json")
    arguments = parser.parse_args(argv)

    scheduling = load_scheduling_config(arguments.scheduling)
    plugs = [plug["name"] for plug in load_config(arguments.plugs).plugs]
    history_start = arguments.start - timedelta(days=HISTORY_DAYS)
    results = {}
    for acceptance in arguments.accept:
        print(f"simulating {arguments.weeks} weeks with p = {acceptance} ...", flush=True)
        energy, user = simulate(arguments.plugs, scheduling, arguments.model, history_start, 7 * arguments.weeks,
                                acceptance)
        results[str(acceptance)] = outcome(energy[HISTORY:], arguments.start, scheduling, user, plugs)

    baseline = results[str(arguments.accept[0])]
    currency = scheduling.currency
    print(f"\n{arguments.weeks} weeks from {arguments.start:%Y-%m-%d}; saving compared with p = {arguments.accept[0]}")
    band_names = [band.name for band in scheduling.tariff.bands]
    print(f"{'p':>4} {'kWh':>7} {'cost ' + currency:>10} {'saving':>8} {'shiftable ' + currency:>14} "
          + "".join(f"{name + ' kWh':>11}" for name in band_names)
          + f" {'max W':>7} {'daily max W':>12} {'moved/offered':>14}")
    for acceptance, result in results.items():
        saving = baseline["cost"] - result["cost"]
        print(f"{acceptance:>4} {result['energy_kwh']:7.1f} {result['cost']:10.2f} {saving:8.2f} "
              f"{result['cost_of_shiftable_appliances']:14.2f} "
              + "".join(f"{result['kwh_per_band'][name]:11.1f}" for name in band_names)
              + f" {result['max_15_min_power_w']:7d} {result['mean_daily_max_power_w']:12d} "
              f"{result['runs_moved']:>6}/{result['runs_offered']:<7}")
    arguments.output.write_text(json.dumps({"start": f"{arguments.start:%Y-%m-%d}", "weeks": arguments.weeks,
                                            "currency": currency, "results": results}, indent=2) + "\n",
                                encoding="utf-8", newline="\n")
    print(f"\nwritten to {arguments.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
