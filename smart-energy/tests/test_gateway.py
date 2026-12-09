import json
import unittest
from datetime import datetime, timedelta, timezone

from gateway.processing import Gateway, WindowAggregator, check_reading, parse_sensor

ZONE = timezone(timedelta(hours=2))
START = datetime(2026, 11, 16, 12, 0, 0, tzinfo=ZONE)


def sensor_payload(time: datetime, power: float = 100.0, voltage: float = 230.0, today: float = 1.0) -> bytes:
    return json.dumps({
        "Time": time.isoformat(timespec="seconds"),
        "ENERGY": {"Total": 10.0, "Yesterday": 2.0, "Today": today, "Power": power,
                   "Factor": 0.9, "Voltage": voltage, "Current": 0.48},
    }).encode()


def state_payload(time: datetime, relay_on: bool) -> bytes:
    return json.dumps({"Time": time.isoformat(timespec="seconds"), "POWER": "ON" if relay_on else "OFF"}).encode()


class WindowAggregatorTest(unittest.TestCase):
    def test_summary_is_published_when_the_next_window_starts(self):
        aggregator = WindowAggregator(60)
        summaries = [aggregator.add(parse_sensor(sensor_payload(START + timedelta(seconds=s), power=p)))
                     for s, p in ((0, 100), (10, 200), (50, 300))]
        self.assertEqual(summaries, [None, None, None])

        summary = aggregator.add(parse_sensor(sensor_payload(START + timedelta(seconds=60))))
        self.assertEqual(summary["Time"], "2026-11-16T12:01:00+02:00")
        self.assertEqual(summary["power"], 200.0)
        self.assertEqual(summary["power_max"], 300.0)
        self.assertEqual(summary["samples"], 3)

    def test_counters_come_from_the_last_reading_of_the_window(self):
        aggregator = WindowAggregator(60)
        aggregator.add(parse_sensor(sensor_payload(START, today=1.0)))
        aggregator.add(parse_sensor(sensor_payload(START + timedelta(seconds=30), today=1.5)))
        summary = aggregator.add(parse_sensor(sensor_payload(START + timedelta(seconds=60), today=2.0)))
        self.assertEqual(summary["today"], 1.5)


class CheckReadingTest(unittest.TestCase):
    def test_accepts_a_normal_reading(self):
        self.assertIsNone(check_reading(parse_sensor(sensor_payload(START)), None))

    def test_rejects_out_of_range_values(self):
        self.assertIn("power", check_reading(parse_sensor(sensor_payload(START, power=5000)), None))
        self.assertIn("power", check_reading(parse_sensor(sensor_payload(START, power=-1)), None))
        self.assertIn("voltage", check_reading(parse_sensor(sensor_payload(START, voltage=0)), None))

    def test_rejects_duplicates_and_old_readings(self):
        reading = parse_sensor(sensor_payload(START))
        self.assertIsNotNone(check_reading(reading, START))
        self.assertIsNotNone(check_reading(reading, START + timedelta(seconds=10)))

    def test_parse_rejects_malformed_payloads(self):
        for payload in (b"not json", b"{}", b'{"Time": "2026-11-16T12:00:00", "ENERGY": {}}',
                        json.dumps({"Time": "2026-11-16T12:00:00", "ENERGY": json.loads(sensor_payload(START))["ENERGY"]}).encode()):
            with self.assertRaises(ValueError):
                parse_sensor(payload)


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.gateway = Gateway(window_s=60, log=self.log.append)

    def feed_minute(self, plug: str = "kettle", minute: int = 0):
        """Six readings 10 s apart inside one minute; returns all output messages."""
        outgoing = []
        for second in range(0, 60, 10):
            time = START + timedelta(minutes=minute, seconds=second)
            outgoing += self.gateway.handle(f"tele/{plug}/SENSOR", sensor_payload(time))
        return outgoing

    def test_six_readings_become_one_energy_summary(self):
        self.assertEqual(self.feed_minute(minute=0), [])
        outgoing = self.feed_minute(minute=1)
        self.assertEqual([message.topic for message in outgoing], ["upstream/plugs/kettle/energy"])
        self.assertEqual(json.loads(outgoing[0].payload)["samples"], 6)

    def test_bad_readings_are_dropped_and_counted(self):
        self.gateway.handle("tele/kettle/SENSOR", sensor_payload(START))
        self.gateway.handle("tele/kettle/SENSOR", sensor_payload(START))               # duplicate
        self.gateway.handle("tele/kettle/SENSOR", sensor_payload(START + timedelta(seconds=10), power=9999))
        self.gateway.handle("tele/kettle/SENSOR", b"garbage")
        self.assertEqual(self.gateway.stats.dropped, 3)
        self.assertEqual(len(self.log), 3)

    def test_relay_is_published_on_change_only(self):
        first = self.gateway.handle("tele/kettle/STATE", state_payload(START, True))
        same = self.gateway.handle("tele/kettle/STATE", state_payload(START + timedelta(seconds=10), True))
        changed = self.gateway.handle("tele/kettle/STATE", state_payload(START + timedelta(seconds=20), False))

        self.assertEqual(len(first), 1)
        self.assertEqual(json.loads(first[0].payload)["on"], 1)
        self.assertTrue(first[0].retain)
        self.assertEqual(same, [])
        self.assertEqual(json.loads(changed[0].payload)["on"], 0)

    def test_relay_is_repeated_with_every_energy_summary(self):
        self.gateway.handle("tele/kettle/STATE", state_payload(START, True))
        self.feed_minute(minute=0)
        outgoing = self.feed_minute(minute=1)
        self.assertEqual([message.topic for message in outgoing],
                         ["upstream/plugs/kettle/energy", "upstream/plugs/kettle/relay"])

    def test_last_will_is_translated_and_retained(self):
        [message] = self.gateway.handle("tele/kettle/LWT", b"Offline")
        self.assertEqual((message.topic, message.payload, message.retain),
                         ("upstream/plugs/kettle/status", "offline", True))

    def test_commands_for_known_plugs_are_forwarded(self):
        self.gateway.handle("tele/kettle/LWT", b"Online")
        [message] = self.gateway.handle("downstream/plugs/kettle/power/set", b"off")
        self.assertEqual((message.topic, message.payload), ("cmnd/kettle/POWER", "OFF"))

    def test_invalid_commands_are_refused(self):
        self.gateway.handle("tele/kettle/LWT", b"Online")
        self.assertEqual(self.gateway.handle("downstream/plugs/kettle/power/set", b"BLINK"), [])
        self.assertEqual(self.gateway.handle("downstream/plugs/oven/power/set", b"ON"), [])
        self.assertEqual(len(self.log), 2)

    def test_history_keeps_only_the_last_24_hours(self):
        gateway = Gateway(window_s=6 * 3600, log=self.log.append)   # 4 windows = 24 h
        for hours in range(0, 42, 6):                                 # 7 readings close 6 windows
            gateway.handle("tele/kettle/SENSOR", sensor_payload(START + timedelta(hours=hours)))
        self.assertEqual(len(gateway.history("kettle")), 4)
        # 6 h windows follow UTC (00/06/12/18 UTC = 02/08/14/20 at +02:00); the oldest two were discarded.
        self.assertEqual(gateway.history("kettle")[0]["Time"], "2026-11-17T02:00:00+02:00")

    def test_stats_show_the_traffic_reduction(self):
        self.feed_minute(minute=0)
        self.feed_minute(minute=1)
        stats = self.gateway.stats.take()
        self.assertEqual(stats["messages_in"], 12)
        self.assertEqual(stats["messages_out"], 1)
        self.assertGreater(stats["bytes_in"], 5 * stats["bytes_out"])
        self.assertEqual(self.gateway.stats.take()["messages_in"], 0)


if __name__ == "__main__":
    unittest.main()
