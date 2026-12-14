"""Simulated clock that drives every plug node tick by tick."""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime, timedelta

from .node import POWER_VALUES, Reading, RelayChange, SmartPlugNode
from .sinks import Sink
from .user import SimulatedUser


class Simulation:
    """Advances simulated time in fixed sample steps.

    speed is simulated seconds per wall-clock second; 0 runs as fast as possible.
    Power commands may arrive from another thread (MQTT) and are applied on the next tick.
    An optional simulated user decides, before each tick, whether to delay runs that start in it.
    """

    def __init__(self, nodes: list[SmartPlugNode], start: datetime, sample_interval_s: float = 1.0,
                 speed: float = 0.0, sinks: list[Sink] | None = None, user: SimulatedUser | None = None):
        self.nodes = {node.name: node for node in nodes}
        self.now = start
        self.sample_interval_s = sample_interval_s
        self.speed = speed
        self.sinks = sinks if sinks is not None else []
        self.user = user
        self.stop_requested = threading.Event()
        self._commands: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()

    def submit_power(self, plug: str, value: str) -> None:
        """Queue a Tasmota cmnd/<plug>/POWER payload: ON, OFF, TOGGLE (or 1, 0, 2)."""
        if plug not in self.nodes:
            raise ValueError(f"unknown plug '{plug}' (known: {', '.join(self.nodes)})")
        if value.strip().upper() not in POWER_VALUES:
            raise ValueError(f"unsupported POWER value '{value}'")
        self._commands.put((plug, value))

    def run(self, duration_s: float | None = None) -> None:
        step = timedelta(seconds=self.sample_interval_s)
        end = self.now + timedelta(seconds=duration_s) if duration_s is not None else None
        wall_start = time.monotonic()
        ticks = 0
        while (end is None or self.now < end) and not self.stop_requested.is_set():
            previous = self.now
            self.now += step
            ticks += 1
            self._apply_commands()
            if self.user is not None:
                self.user.before_tick(previous, self.now)
            for node in self.nodes.values():
                for message in node.sample(self.now, self.sample_interval_s):
                    self._dispatch(message)
            if self.speed > 0:
                delay = wall_start + ticks * self.sample_interval_s / self.speed - time.monotonic()
                if delay > 0:
                    time.sleep(delay)

    def _apply_commands(self) -> None:
        while True:
            try:
                plug, value = self._commands.get_nowait()
            except queue.Empty:
                return
            self.nodes[plug].command_power(value, self.now)

    def _dispatch(self, message: Reading | RelayChange) -> None:
        for sink in self.sinks:
            if isinstance(message, Reading):
                sink.on_reading(message)
            else:
                sink.on_relay_change(message)
