"""Schedule suggestions on the gateway: after every forecast, the cheapest start for each appliance that can wait.

    upstream/suggestions/<plug> (retained)
        {"Time", "plug", "currency", "usual_start", "start", "cost_usual", "cost", "saving"}
        or {"Time", "plug", "currency", "start": null} when there is nothing to suggest

The household reads them on the house broker (in the simulation: the simulated user, emulator/user.py);
the bridge forwards them to the cloud. GET /suggestions serves the same.
"""

from __future__ import annotations

import json
from datetime import datetime

import numpy as np

from scheduling.scheduler import Scheduler, SchedulingConfig

from .processing import Message


class EdgeScheduler:
    def __init__(self, config: SchedulingConfig, log=print):
        self.config = config
        self.scheduler = Scheduler(config)
        self.log = log
        self.latest: dict[str, dict] = {}

    def update(self, forecast: dict) -> list[Message]:
        """The suggestion messages for a forecast as EdgeForecaster.latest holds it."""
        start = datetime.fromisoformat(forecast["Time"])
        energy = {plug: np.array(values) for plug, values in forecast["energy_wh"].items()}
        messages = []
        for plug, suggestion in self.scheduler.suggest(start, energy).items():
            payload = {"Time": forecast["Time"], "plug": plug, "currency": self.config.currency}
            payload.update(suggestion.to_dict() if suggestion else {"start": None})
            self.latest[plug] = payload
            messages.append(Message(f"upstream/suggestions/{plug}", json.dumps(payload), retain=True))
            if suggestion:
                self.log(f"suggest {plug} at {suggestion.start:%H:%M} instead of {suggestion.usual_start:%H:%M}: "
                         f"saves {suggestion.saving:.2f} {self.config.currency}")
        return messages
