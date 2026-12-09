import random
import unittest
from datetime import datetime

from emulator.gpio import OutputPin, Relay, StatusLed
from emulator.profiles import NO_LOAD, Load
from emulator.sensor import MeteringChip

NOON = datetime(2026, 11, 16, 12, 0)


class MeteringChipTests(unittest.TestCase):
    def setUp(self):
        self.chip = MeteringChip(random.Random(1))

    def test_measured_power_is_close_to_true_power(self):
        samples = [self.chip.measure(NOON, Load(1000.0)).active_power for _ in range(500)]
        average = sum(samples) / len(samples)
        self.assertAlmostEqual(average, 1000.0, delta=15.0)  # gain error is at most 1 %

    def test_no_load_reads_zero(self):
        measurement = self.chip.measure(NOON, NO_LOAD)
        self.assertEqual(measurement.active_power, 0.0)
        self.assertEqual(measurement.current, 0.0)
        self.assertGreater(measurement.voltage, 210.0)

    def test_tiny_load_falls_in_dead_band(self):
        self.assertEqual(self.chip.measure(NOON, Load(0.1)).active_power, 0.0)

    def test_electrical_quantities_are_consistent(self):
        measurement = self.chip.measure(NOON, Load(500.0, power_factor=0.6))
        self.assertAlmostEqual(measurement.voltage * measurement.current, measurement.apparent_power, places=6)
        self.assertAlmostEqual(measurement.active_power / measurement.apparent_power, 0.6, places=6)


class GpioTests(unittest.TestCase):
    def test_relay_drives_its_pin(self):
        pin = OutputPin(12)
        relay = Relay(pin)
        relay.set(True)
        self.assertTrue(relay.is_on)
        self.assertTrue(pin.level)
        relay.set(False)
        self.assertFalse(pin.level)

    def test_active_low_led_inverts_the_level(self):
        pin = OutputPin(13)
        led = StatusLed(pin)
        led.set(True)
        self.assertTrue(led.is_lit)
        self.assertFalse(pin.level)


if __name__ == "__main__":
    unittest.main()
