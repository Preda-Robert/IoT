"""Model of the energy-metering IC inside a smart plug.

Plugs such as the Sonoff POW or Gosund SP111 measure power with a BL0937 /
HLW8012-style chip. The model reproduces what matters for the data pipeline:
grid voltage that drifts over the day, a per-device calibration (gain) error,
measurement noise, the chip's low-power dead band and the derived current
and apparent power.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime

from .profiles import Load

SECONDS_PER_DAY = 86_400
EVENING_PEAK_HOUR = 19.0


@dataclass(frozen=True)
class Measurement:
    voltage: float
    current: float
    active_power: float
    apparent_power: float
    power_factor: float


class MeteringChip:
    def __init__(self, rng: random.Random, nominal_voltage: float = 230.0, voltage_drift: float = 4.0,
                 voltage_noise: float = 0.5, gain_error_limit: float = 0.01,
                 noise_floor_watts: float = 0.3, relative_noise: float = 0.004,
                 dead_band_watts: float = 0.5):
        self.rng = rng
        self.nominal_voltage = nominal_voltage
        self.voltage_drift = voltage_drift
        self.voltage_noise = voltage_noise
        self.noise_floor_watts = noise_floor_watts
        self.relative_noise = relative_noise
        self.dead_band_watts = dead_band_watts
        # Every physical chip is calibrated slightly differently.
        self.power_gain = 1.0 + rng.uniform(-gain_error_limit, gain_error_limit)
        self.voltage_gain = 1.0 + rng.uniform(-0.005, 0.005)

    def grid_voltage(self, moment: datetime) -> float:
        """Mains voltage: sags around the evening peak, rises overnight."""
        seconds = moment.hour * 3600 + moment.minute * 60 + moment.second
        angle = 2.0 * math.pi * (seconds / SECONDS_PER_DAY - EVENING_PEAK_HOUR / 24.0)
        return self.nominal_voltage - self.voltage_drift * math.cos(angle) + self.rng.gauss(0.0, self.voltage_noise)

    def measure(self, moment: datetime, load: Load) -> Measurement:
        voltage = self.grid_voltage(moment) * self.voltage_gain
        active = 0.0
        if load.watts > 0.0:
            noise = self.noise_floor_watts + self.relative_noise * load.watts
            active = load.watts * self.power_gain + self.rng.gauss(0.0, noise)
        if active < self.dead_band_watts:
            return Measurement(voltage, 0.0, 0.0, 0.0, 0.0)
        power_factor = min(max(load.power_factor, 0.05), 1.0)
        apparent = active / power_factor
        return Measurement(voltage, apparent / voltage, active, apparent, power_factor)
