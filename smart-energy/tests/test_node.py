import random
import unittest
from datetime import datetime, timedelta

from emulator.node import Reading, RelayChange, SmartPlugNode
from emulator.profiles import ConstantAppliance
from emulator.sensor import MeteringChip
from emulator.simulation import Simulation
from emulator.sinks import Sink

START = datetime(2026, 11, 16, 0, 0)


def make_node(watts: float = 1000.0, relay_on: bool = True, report_interval_s: float = 10.0,
              start: datetime = START) -> SmartPlugNode:
    chip = MeteringChip(random.Random(1), gain_error_limit=0.0)
    return SmartPlugNode("heater", ConstantAppliance("heater", watts), chip, start,
                         report_interval_s=report_interval_s, relay_on=relay_on)


class RecordingSink(Sink):
    def __init__(self):
        self.readings: list[Reading] = []
        self.changes: list[RelayChange] = []

    def on_reading(self, reading):
        self.readings.append(reading)

    def on_relay_change(self, change):
        self.changes.append(change)


def run(node: SmartPlugNode, seconds: float) -> RecordingSink:
    sink = RecordingSink()
    Simulation([node], START, sample_interval_s=1.0, speed=0.0, sinks=[sink]).run(seconds)
    return sink


class NodeTests(unittest.TestCase):
    def test_one_hour_at_1kw_is_1kwh(self):
        node = make_node(1000.0)
        run(node, 3600)
        self.assertAlmostEqual(node.energy.total_kwh, 1.0, delta=0.005)
        self.assertAlmostEqual(node.true_energy_kwh, 1.0, places=9)

    def test_relay_off_draws_nothing(self):
        node = make_node(1000.0, relay_on=False)
        sink = run(node, 600)
        self.assertEqual(node.energy.total_kwh, 0.0)
        self.assertTrue(all(reading.power == 0.0 for reading in sink.readings))
        self.assertFalse(node.led.is_lit)

    def test_reports_once_per_telemetry_period(self):
        sink = run(make_node(report_interval_s=10.0), 600)
        self.assertEqual(len(sink.readings), 60)
        gaps = {later.time - earlier.time for earlier, later in zip(sink.readings, sink.readings[1:])}
        self.assertEqual(gaps, {timedelta(seconds=10)})

    def test_power_commands(self):
        node = make_node()
        sink = RecordingSink()
        simulation = Simulation([node], START, sinks=[sink])
        for value in ("OFF", "OFF", "TOGGLE"):
            simulation.submit_power("heater", value)
        simulation.run(2)
        self.assertTrue(node.relay.is_on)
        self.assertEqual([change.power_payload for change in sink.changes], ["OFF", "ON"])

    def test_unknown_plug_or_command_is_rejected(self):
        simulation = Simulation([make_node()], START)
        with self.assertRaises(ValueError):
            simulation.submit_power("toaster", "ON")
        with self.assertRaises(ValueError):
            simulation.submit_power("heater", "explode")

    def test_midnight_rolls_today_into_yesterday(self):
        late = datetime(2026, 11, 16, 23, 0)
        node = make_node(1000.0, start=late)
        simulation = Simulation([node], late)
        simulation.run(2 * 3600)
        self.assertAlmostEqual(node.energy.yesterday_kwh, 1.0, delta=0.01)
        self.assertAlmostEqual(node.energy.today_kwh, 1.0, delta=0.01)

    def test_sensor_payload_has_tasmota_shape(self):
        reading = run(make_node(), 10).readings[0]
        payload = reading.sensor_payload()
        self.assertEqual(reading.sensor_topic, "tele/heater/SENSOR")
        # Local time with UTC offset (Tasmota SetOption52), so the cloud can store it unambiguously.
        self.assertEqual(datetime.fromisoformat(payload["Time"]),
                         datetime(2026, 11, 16, 0, 0, 10).astimezone())
        self.assertEqual(set(payload["ENERGY"]), {
            "Total", "Yesterday", "Today", "Power", "Factor", "Voltage", "Current"})
        self.assertNotIn("true_power", str(payload))

    def test_state_payload_reports_relay(self):
        node = make_node()
        sink = RecordingSink()
        simulation = Simulation([node], START, sinks=[sink])
        simulation.submit_power("heater", "OFF")
        simulation.run(10)
        reading = sink.readings[-1]
        self.assertEqual(reading.state_topic, "tele/heater/STATE")
        self.assertEqual(reading.state_payload()["POWER"], "OFF")

    def test_tasmota_power_payloads(self):
        node = make_node()
        simulation = Simulation([node], START)
        simulation.submit_power("heater", " off\n")
        simulation.run(1)
        self.assertFalse(node.relay.is_on)
        simulation.submit_power("heater", "2")
        simulation.run(1)
        self.assertTrue(node.relay.is_on)
        with self.assertRaises(ValueError):
            simulation.submit_power("heater", "bogus")

    def test_sink_added_after_construction_receives_messages(self):
        # Regression: an empty sink list used to be replaced, so a sink appended later
        # (how the MQTT sink is added) never received anything.
        sinks = []
        simulation = Simulation([make_node()], START, sinks=sinks)
        sink = RecordingSink()
        sinks.append(sink)
        simulation.run(10)
        self.assertEqual(len(sink.readings), 1)


if __name__ == "__main__":
    unittest.main()
