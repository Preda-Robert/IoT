"""The forecaster's input on the gateway: energy per plug per 15-minute slot over the last 8 days."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np

from forecasting.features import HISTORY, SLOT_MINUTES, SLOTS_PER_DAY

SLOT_S = SLOT_MINUTES * 60
KEEP_SLOTS = HISTORY + SLOTS_PER_DAY   # 8 days: the 7 the model needs, plus a day of slack


class QuarterHours:
    """Wh per plug per slot. Slots are counted in 15-minute steps since 1970 (UTC), which line up with the
    local quarter-hours, since time zones differ from UTC by whole hours."""

    def __init__(self, slots: dict[str, dict[int, float]] | None = None, newest: dict[str, int] | None = None):
        self._slots = slots or {}
        self._newest = newest or {}   # per plug: start of the newest minute counted, in seconds since 1970

    @staticmethod
    def slot_of(moment: datetime) -> int:
        return int(moment.timestamp()) // SLOT_S

    def add(self, plug: str, moment: datetime, wh: float) -> None:
        """Energy of the minute starting at `moment`. A plug's minutes arrive in order, so a minute that is not
        newer than the newest one counted is a replay and is ignored: e.g. the emulator's backfill after a
        restart sending days the gateway has already loaded from its history file."""
        second = int(moment.timestamp())
        previous = self._newest.get(plug)
        if previous is not None and second <= previous:
            return
        self._newest[plug] = second
        slot = second // SLOT_S
        slots = self._slots.setdefault(plug, {})
        if previous is None or slot > previous // SLOT_S:
            for old in [old for old in slots if old < slot - KEEP_SLOTS]:
                del slots[old]
        slots[slot] = slots.get(slot, 0.0) + wh

    def days(self) -> float:
        """How many days of history there are."""
        filled = [slot for slots in self._slots.values() for slot in slots]
        return (max(filled) - min(filled) + 1) / SLOTS_PER_DAY if filled else 0.0

    def history(self, plugs: list[str], start: datetime) -> np.ndarray | None:
        """(HISTORY, plugs) Wh of the 7 days before `start`, or None until that much is there.

        A plug that sent nothing in a slot (offline, or not plugged in yet) counts as 0 Wh there."""
        filled = [slot for slots in self._slots.values() for slot in slots]
        start_slot = self.slot_of(start)
        if not filled or min(filled) > start_slot - HISTORY or max(filled) < start_slot - 1:
            return None
        history = np.zeros((HISTORY, len(plugs)))
        for column, plug in enumerate(plugs):
            slots = self._slots.get(plug, {})
            for row in range(HISTORY):
                history[row, column] = slots.get(start_slot - HISTORY + row, 0.0)
        return history

    def save(self, path: Path) -> None:
        """Written to a temporary file first, so a crash never leaves half a file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "newest": self._newest,
            "slots": {plug: {str(slot): round(wh, 3) for slot, wh in slots.items()} for plug, slots in self._slots.items()},
        }), encoding="utf-8")
        temporary.replace(path)

    @classmethod
    def load(cls, path: Path) -> QuarterHours:
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls({plug: {int(slot): wh for slot, wh in slots.items()} for plug, slots in data["slots"].items()},
                   data["newest"])
