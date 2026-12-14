"""The simulated household member who sees the gateway's suggestions and sometimes follows them.

When an appliance that can wait is about to start and there is a current suggestion for it, the user follows
it with probability `acceptance`: the run then starts at the suggested time instead (like pressing the
appliance's delay-start button). Otherwise it runs as planned.
"""

from __future__ import annotations

import json
import random
import threading
from datetime import datetime, timedelta

from .profiles import ProgramAppliance

MAX_DELAY = timedelta(hours=12)   # a suggestion further away than this is ignored


class SimulatedUser:
    def __init__(self, appliances: dict[str, ProgramAppliance], acceptance: float, seed: int, log=None):
        self.appliances = appliances
        self.log = log
        self.acceptance = acceptance
        self.offered = 0     # runs that started while a suggestion applied to them
        self.accepted = 0    # of those, the runs that were moved
        self._rng = random.Random(f"{seed}:user")
        self._suggestions: dict[str, datetime | None] = {}
        self._lock = threading.Lock()   # suggestions arrive on the MQTT thread

    def set_suggestion(self, plug: str, start: datetime | None) -> None:
        """The suggested start for a plug (simulated local time), or None for no suggestion."""
        with self._lock:
            self._suggestions[plug] = start

    def on_suggestion(self, plug: str, payload: str) -> None:
        """An upstream/suggestions/<plug> message from the gateway."""
        try:
            start = json.loads(payload).get("start")
            if start is not None:
                # The gateway sends local time with UTC offset; simulated time is local time without one.
                start = datetime.fromisoformat(start).astimezone().replace(tzinfo=None)
        except (ValueError, TypeError, AttributeError):
            return
        self.set_suggestion(plug, start)

    def before_tick(self, previous: datetime, now: datetime) -> None:
        """Called by the simulation before the plugs sample (previous, now]: decides about runs starting then."""
        with self._lock:
            suggestions = dict(self._suggestions)
        for plug, suggested in suggestions.items():
            appliance = self.appliances.get(plug)
            if suggested is None or appliance is None:
                continue
            for day in sorted({previous.date(), now.date()}):
                for planned in appliance.run_starts(day):
                    if previous < planned <= now and now < suggested <= planned + MAX_DELAY:
                        self.offered += 1
                        followed = self._rng.random() < self.acceptance
                        if followed:
                            appliance.delay_run(planned, suggested)
                            self.accepted += 1
                        if self.log is not None:
                            self.log(f"user: {plug} about to start at {planned:%H:%M}, suggestion {suggested:%H:%M}: "
                                     + ("followed" if followed else "ignored"))
