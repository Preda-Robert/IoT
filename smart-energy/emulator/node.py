"""Firmware-level model of one smart plug: relay, metering and telemetry.

Mirrors what Tasmota does on a Sonoff plug: sample the metering chip every
tick, keep energy counters, and every telemetry period publish averaged
readings as tele/<plug>/SENSOR and the relay state as tele/<plug>/STATE.
Relay changes are published as stat/<plug>/POWER.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .gpio import OutputPin, Relay, StatusLed
from .profiles import NO_LOAD, Appliance
from .sensor import Measurement, MeteringChip

# Sonoff Basic / S26 pinout as used by Tasmota.
RELAY_GPIO = 12
LED_GPIO = 13

WATT_SECONDS_PER_KWH = 3_600_000.0

# Accepted cmnd/<plug>/POWER payloads.
POWER_VALUES = {"ON": "on", "1": "on", "OFF": "off", "0": "off", "TOGGLE": "toggle", "2": "toggle"}


def tasmota_time(moment: datetime) -> str:
    """Local time with UTC offset, as Tasmota sends it with SetOption52 enabled."""
    return moment.astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class Reading:
    """One telemetry report, averaged over the telemetry period."""

    plug: str
    time: datetime
    relay_on: bool
    voltage: float
    current: float
    power: float
    power_factor: float
    today_kwh: float
    yesterday_kwh: float
    total_kwh: float
    true_power: float  # simulation ground truth, never part of the published payload

    @property
    def sensor_topic(self) -> str:
        return f"tele/{self.plug}/SENSOR"

    def sensor_payload(self) -> dict:
        """Tasmota tele/<plug>/SENSOR payload."""
        return {
            "Time": tasmota_time(self.time),
            "ENERGY": {
                "Total": round(self.total_kwh, 3),
                "Yesterday": round(self.yesterday_kwh, 3),
                "Today": round(self.today_kwh, 3),
                "Power": round(self.power),
                "Factor": round(self.power_factor, 2),
                "Voltage": round(self.voltage),
                "Current": round(self.current, 3),
            },
        }

    @property
    def state_topic(self) -> str:
        return f"tele/{self.plug}/STATE"

    def state_payload(self) -> dict:
        """Tasmota tele/<plug>/STATE payload, reduced to the relay state."""
        return {"Time": tasmota_time(self.time), "POWER": "ON" if self.relay_on else "OFF"}


@dataclass(frozen=True)
class RelayChange:
    plug: str
    time: datetime
    relay_on: bool

    @property
    def power_topic(self) -> str:
        return f"stat/{self.plug}/POWER"

    @property
    def power_payload(self) -> str:
        return "ON" if self.relay_on else "OFF"


class EnergyCounter:
    """Tasmota-style Total / Today / Yesterday counters with midnight rollover."""

    def __init__(self, start: datetime):
        self.total_kwh = 0.0
        self.today_kwh = 0.0
        self.yesterday_kwh = 0.0
        self._day = start.date()

    def add(self, watts: float, seconds: float, now: datetime) -> None:
        today = now.date()
        if today != self._day:
            self.yesterday_kwh = self.today_kwh if (today - self._day).days == 1 else 0.0
            self.today_kwh = 0.0
            self._day = today
        kwh = watts * seconds / WATT_SECONDS_PER_KWH
        self.total_kwh += kwh
        self.today_kwh += kwh


class TelemetryWindow:
    """Time-weighted sums of the samples taken during one telemetry period."""

    def __init__(self, start: datetime):
        self.start = start
        self.seconds = 0.0
        self.voltage = 0.0
        self.current = 0.0
        self.active = 0.0
        self.apparent = 0.0
        self.true_power = 0.0

    def add(self, measurement: Measurement, true_watts: float, seconds: float) -> None:
        self.seconds += seconds
        self.voltage += measurement.voltage * seconds
        self.current += measurement.current * seconds
        self.active += measurement.active_power * seconds
        self.apparent += measurement.apparent_power * seconds
        self.true_power += true_watts * seconds

    def average(self, total: float) -> float:
        return total / self.seconds if self.seconds else 0.0


class SmartPlugNode:
    def __init__(self, name: str, appliance: Appliance, chip: MeteringChip, start: datetime,
                 report_interval_s: float = 10.0, relay_on: bool = True):
        self.name = name
        self.appliance = appliance
        self.chip = chip
        self.report_interval = timedelta(seconds=report_interval_s)
        self.relay = Relay(OutputPin(RELAY_GPIO))
        self.led = StatusLed(OutputPin(LED_GPIO))
        self.energy = EnergyCounter(start)
        self.true_energy_kwh = 0.0
        self._window = TelemetryWindow(start)
        self._pending: list[Reading | RelayChange] = []
        self.relay.set(relay_on)
        self.led.set(relay_on)

    def set_relay(self, on: bool, now: datetime) -> None:
        if on == self.relay.is_on:
            return
        self.relay.set(on)
        self.led.set(on)
        self._pending.append(RelayChange(self.name, now, on))

    def command_power(self, value: str, now: datetime) -> None:
        """Equivalent of Tasmota cmnd/<plug>/POWER: ON, OFF or TOGGLE (or 1, 0, 2)."""
        action = POWER_VALUES.get(value.strip().upper())
        if action is None:
            raise ValueError(f"unsupported POWER value '{value}'")
        self.set_relay(not self.relay.is_on if action == "toggle" else action == "on", now)

    def sample(self, now: datetime, seconds: float) -> list[Reading | RelayChange]:
        """One firmware tick covering the last `seconds`; returns the messages to publish."""
        load = self.appliance.load_at(now) if self.relay.is_on else NO_LOAD
        measurement = self.chip.measure(now, load)
        self.energy.add(measurement.active_power, seconds, now)
        self.true_energy_kwh += load.watts * seconds / WATT_SECONDS_PER_KWH
        self._window.add(measurement, load.watts, seconds)

        if now - self._window.start >= self.report_interval:
            self._pending.append(self._make_reading(now))
            self._window = TelemetryWindow(now)

        messages, self._pending = self._pending, []
        return messages

    def _make_reading(self, now: datetime) -> Reading:
        window = self._window
        active = window.average(window.active)
        apparent = window.average(window.apparent)
        return Reading(
            plug=self.name,
            time=now,
            relay_on=self.relay.is_on,
            voltage=window.average(window.voltage),
            current=window.average(window.current),
            power=active,
            power_factor=active / apparent if apparent > 0.0 else 0.0,
            today_kwh=self.energy.today_kwh,
            yesterday_kwh=self.energy.yesterday_kwh,
            total_kwh=self.energy.total_kwh,
            true_power=window.average(window.true_power),
        )
