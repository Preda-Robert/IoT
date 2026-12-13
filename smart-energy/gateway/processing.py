"""What the gateway does with each message, independent of MQTT.

    tele/<plug>/SENSOR   -> check, aggregate -> upstream/plugs/<plug>/energy   (once per window)
    tele/<plug>/STATE    -> on change        -> upstream/plugs/<plug>/relay    (retained)
    tele/<plug>/LWT      -> translate        -> upstream/plugs/<plug>/status   (retained)
    downstream/plugs/<plug>/power/set -> check -> cmnd/<plug>/POWER

It also keeps each plug's latest reading and last 24 h of summaries for the REST API (api.py), and the
energy per 15 minutes of the last 8 days for the forecaster (forecast.py).
"""

from __future__ import annotations

import json
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .quarter_hours import QuarterHours

MAX_PLUG_WATTS = 3680.0         # 16 A x 230 V: the most a household socket can deliver
VOLTAGE_RANGE = (180.0, 260.0)  # outside this the reading is broken, not the grid
COMMANDS = ("ON", "OFF", "TOGGLE")
HISTORY_S = 24 * 3600           # summaries kept in memory for the REST API; long-term storage is the cloud's job


@dataclass(frozen=True)
class Message:
    topic: str
    payload: str
    retain: bool = False


@dataclass(frozen=True)
class EnergyReading:
    time: datetime
    power: float
    voltage: float
    current: float
    factor: float
    today: float
    yesterday: float
    total: float


def parse_sensor(payload: bytes) -> EnergyReading:
    """Tasmota tele/<plug>/SENSOR JSON -> EnergyReading; ValueError if it is malformed."""
    try:
        data = json.loads(payload)
        energy = data["ENERGY"]
        time = datetime.fromisoformat(data["Time"])
        if time.tzinfo is None:
            raise ValueError("Time has no UTC offset")
        return EnergyReading(time, float(energy["Power"]), float(energy["Voltage"]), float(energy["Current"]),
                             float(energy["Factor"]), float(energy["Today"]), float(energy["Yesterday"]),
                             float(energy["Total"]))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"malformed SENSOR payload: {error}") from None


def check_reading(reading: EnergyReading, previous_time: datetime | None) -> str | None:
    """Why a reading must be dropped, or None if it is fine."""
    if not 0.0 <= reading.power <= MAX_PLUG_WATTS:
        return f"power {reading.power:g} W out of range"
    if not VOLTAGE_RANGE[0] <= reading.voltage <= VOLTAGE_RANGE[1]:
        return f"voltage {reading.voltage:g} V out of range"
    if previous_time is not None and reading.time <= previous_time:
        return "duplicate or out of order"
    return None


class WindowAggregator:
    """Collects one plug's readings and summarises each window of window_s seconds.

    Windows follow the reading timestamps, not the wall clock, so a burst of old
    readings (a backfill, or a plug reconnecting) is summarised correctly too.
    """

    def __init__(self, window_s: int):
        self.window_s = window_s
        self._window_start: datetime | None = None
        self._readings: list[EnergyReading] = []

    def add(self, reading: EnergyReading) -> dict | None:
        """Returns the summary of the previous window once a reading from a later window arrives."""
        timestamp = reading.time.timestamp()
        start = datetime.fromtimestamp(timestamp - timestamp % self.window_s, tz=reading.time.tzinfo)
        summary = None
        if self._window_start is not None and start != self._window_start:
            summary = self._summarise()
            self._readings = []
        self._window_start = start
        self._readings.append(reading)
        return summary

    def _summarise(self) -> dict:
        readings = self._readings
        last = readings[-1]

        def mean(name: str) -> float:
            return sum(getattr(reading, name) for reading in readings) / len(readings)

        end = self._window_start + timedelta(seconds=self.window_s)
        return {
            "Time": end.isoformat(timespec="seconds"),
            "power": round(mean("power"), 1),
            "power_max": max(reading.power for reading in readings),
            "voltage": round(mean("voltage"), 1),
            "current": round(mean("current"), 3),
            "factor": round(mean("factor"), 2),
            "today": last.today,
            "yesterday": last.yesterday,
            "total": last.total,
            "samples": len(readings),
        }


@dataclass
class PlugState:
    aggregator: WindowAggregator
    history: deque[tuple[datetime, dict]]  # (window end, summary), oldest first
    latest: EnergyReading | None = None
    relay_on: bool | None = None
    online: bool | None = None


@dataclass
class TrafficStats:
    """Plug traffic into the gateway vs. traffic it sends towards the cloud."""

    messages_in: int = 0
    bytes_in: int = 0
    messages_out: int = 0
    bytes_out: int = 0
    dropped: int = 0

    def take(self) -> dict:
        """Counters since the last call, then reset."""
        counters = dict(vars(self))
        self.messages_in = self.bytes_in = self.messages_out = self.bytes_out = self.dropped = 0
        return counters


class Gateway:
    """Called from the MQTT thread (handle) and from the REST API threads, hence the lock."""

    def __init__(self, window_s: int = 60, log=print, quarter_hours: QuarterHours | None = None):
        self.window_s = window_s
        self.log = log
        self.stats = TrafficStats()
        self._plugs: dict[str, PlugState] = {}
        self._quarter_hours = quarter_hours or QuarterHours()
        self._lock = threading.Lock()

    def handle(self, topic: str, payload: bytes) -> list[Message]:
        """One incoming message -> the messages to publish."""
        with self._lock:
            return self._handle(topic, payload)

    def take_stats(self) -> dict:
        with self._lock:
            return self.stats.take()

    # Forecaster ------------------------------------------------------------------------------

    def forecast_history(self, plugs: list[str], start: datetime) -> np.ndarray | None:
        """Wh per 15 minutes of the 7 days before `start`, (slots, plugs); None until that much is there."""
        with self._lock:
            return self._quarter_hours.history(plugs, start)

    def history_days(self) -> float:
        with self._lock:
            return self._quarter_hours.days()

    def save_quarter_hours(self, path: Path) -> None:
        with self._lock:
            self._quarter_hours.save(path)

    # REST API --------------------------------------------------------------------------------

    def list_plugs(self) -> list[dict]:
        with self._lock:
            return [{"plug": name, "online": state.online, "on": state.relay_on,
                     "last_seen": state.latest.time.isoformat(timespec="seconds") if state.latest else None}
                    for name, state in sorted(self._plugs.items())]

    def latest(self, plug: str) -> dict:
        """The plug's last accepted 10-second reading; LookupError if there is none."""
        with self._lock:
            state = self._known(plug)
            reading = state.latest
            if reading is None:
                raise LookupError(f"no reading from '{plug}' yet")
            return {"Time": reading.time.isoformat(timespec="seconds"), "power": reading.power,
                    "voltage": reading.voltage, "current": reading.current, "factor": reading.factor,
                    "today": reading.today, "yesterday": reading.yesterday, "total": reading.total,
                    "on": state.relay_on}

    def history(self, plug: str, start: datetime | None = None, end: datetime | None = None) -> list[dict]:
        """Summaries whose window ends in [start, end), oldest first; LookupError for an unknown plug."""
        with self._lock:
            return [summary for time, summary in self._known(plug).history
                    if (start is None or time >= start) and (end is None or time < end)]

    def command(self, plug: str, value: str) -> Message:
        """The MQTT command that switches a plug; LookupError for an unknown plug, ValueError for a bad value."""
        with self._lock:
            return self._command(plug, value)

    # MQTT ------------------------------------------------------------------------------------

    def _handle(self, topic: str, payload: bytes) -> list[Message]:
        levels = topic.split("/")
        if len(levels) == 3 and levels[0] == "tele":
            self.stats.messages_in += 1
            self.stats.bytes_in += len(topic) + len(payload)
            outgoing = self._handle_telemetry(levels[1], levels[2], payload)
            for message in outgoing:
                self.stats.messages_out += 1
                self.stats.bytes_out += len(message.topic) + len(message.payload)
            return outgoing
        if len(levels) == 5 and levels[:2] == ["downstream", "plugs"] and levels[3:] == ["power", "set"]:
            try:
                return [self._command(levels[2], payload.decode("utf-8", errors="replace"))]
            except (LookupError, ValueError) as error:
                self.log(f"refused command: {error}")
        return []

    def _handle_telemetry(self, plug: str, kind: str, payload: bytes) -> list[Message]:
        state = self._plugs.get(plug)
        if state is None:
            state = self._plugs[plug] = PlugState(WindowAggregator(self.window_s),
                                                  deque(maxlen=HISTORY_S // self.window_s))
        if kind == "SENSOR":
            return self._on_sensor(plug, state, payload)
        if kind == "STATE":
            return self._on_state(plug, state, payload)
        if kind == "LWT":
            status = payload.decode("utf-8", errors="replace").strip().lower()
            state.online = status == "online"
            return [Message(f"upstream/plugs/{plug}/status", status, retain=True)]
        return []

    def _on_sensor(self, plug: str, state: PlugState, payload: bytes) -> list[Message]:
        try:
            reading = parse_sensor(payload)
        except ValueError as error:
            return self._drop(plug, str(error))
        problem = check_reading(reading, state.latest.time if state.latest else None)
        if problem:
            return self._drop(plug, problem)
        state.latest = reading
        summary = state.aggregator.add(reading)
        if summary is None:
            return []
        window_end = datetime.fromisoformat(summary["Time"])
        state.history.append((window_end, summary))
        self._quarter_hours.add(plug, window_end - timedelta(seconds=self.window_s),
                                summary["power"] * self.window_s / 3600.0)
        outgoing = [Message(f"upstream/plugs/{plug}/energy", json.dumps(summary))]
        if state.relay_on is not None:
            # Repeat the relay state once per window, so the cloud always has a recent value.
            outgoing.append(self._relay_message(plug, summary["Time"], state.relay_on))
        return outgoing

    def _on_state(self, plug: str, state: PlugState, payload: bytes) -> list[Message]:
        try:
            data = json.loads(payload)
            relay_on = data["POWER"] == "ON"
            time = data["Time"]
        except (KeyError, TypeError, ValueError):
            return self._drop(plug, "malformed STATE payload")
        if relay_on == state.relay_on:
            return []
        state.relay_on = relay_on
        return [self._relay_message(plug, time, relay_on)]

    def _command(self, plug: str, value: str) -> Message:
        value = value.strip().upper()
        if plug not in self._plugs:
            raise LookupError(f"unknown plug '{plug}'")
        if value not in COMMANDS:
            raise ValueError(f"invalid command '{value}' for {plug} (use {', '.join(COMMANDS)})")
        return Message(f"cmnd/{plug}/POWER", value)

    def _known(self, plug: str) -> PlugState:
        state = self._plugs.get(plug)
        if state is None:
            raise LookupError(f"unknown plug '{plug}'")
        return state

    def _drop(self, plug: str, reason: str) -> list[Message]:
        self.stats.dropped += 1
        self.log(f"dropped reading from {plug}: {reason}")
        return []

    @staticmethod
    def _relay_message(plug: str, time: str, relay_on: bool) -> Message:
        return Message(f"upstream/plugs/{plug}/relay", json.dumps({"Time": time, "on": int(relay_on)}), retain=True)
