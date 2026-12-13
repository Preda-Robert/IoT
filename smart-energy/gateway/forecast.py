"""Day-ahead forecasting on the gateway.

Every hour, once the gateway has 7 days of 15-minute energy, it runs the TFLite model (LiteRT) for every
plug and publishes the next 24 h:

    upstream/forecast (retained)   {"Time": start, "slot_minutes": 15, "inference_ms": ..,
                                    "energy_wh": {plug: [96 values]}}

The bridge forwards it to the cloud; GET /forecast serves the same inside the house.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from forecasting.features import SLOT_MINUTES

from .processing import Gateway, Message


class EdgeForecaster:
    def __init__(self, gateway: Gateway, model, history_file: Path | None = None, log=print):
        """`model`: a forecasting.predictor.Forecaster, or anything with .plugs and .forecast(history, start)."""
        self.gateway = gateway
        self.model = model
        self.history_file = history_file
        self.log = log
        self.latest: dict | None = None
        self._last_start: datetime | None = None
        self._waiting_since: datetime | None = None

    def run_if_due(self, now: datetime) -> Message | None:
        """The forecast for the current hour, once per hour; None if done already or the history is too short.

        The hour's forecast is made a minute after the hour, when the last minute's summary has arrived."""
        start = (now - timedelta(minutes=1)).replace(minute=0, second=0, microsecond=0)
        if start == self._last_start:
            return None
        history = self.gateway.forecast_history(self.model.plugs, start)
        if history is None:
            if self._waiting_since != start:
                self._waiting_since = start
                self.log(f"forecast waits for 7 days of history (has {self.gateway.history_days():.1f})")
            return None
        began = time.perf_counter()
        energy = self.model.forecast(history, start)
        inference_ms = 1000 * (time.perf_counter() - began)
        self._last_start = start
        self.latest = {"Time": start.isoformat(timespec="seconds"), "slot_minutes": SLOT_MINUTES,
                       "inference_ms": round(inference_ms, 2),
                       "energy_wh": {plug: [round(float(value), 1) for value in energy[:, column]]
                                     for column, plug in enumerate(self.model.plugs)}}
        if self.history_file is not None:
            self.gateway.save_quarter_hours(self.history_file)
        total_kwh = energy.sum() / 1000
        self.log(f"forecast from {start:%Y-%m-%d %H:%M}: {total_kwh:.2f} kWh in the next 24 h ({inference_ms:.1f} ms)")
        return Message("upstream/forecast", json.dumps(self.latest), retain=True)
