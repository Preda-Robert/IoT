import argparse
import unittest

from emulator.__main__ import parse_broker, parse_duration, parse_start


class CommandLineTests(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(parse_duration("90"), 90)
        self.assertEqual(parse_duration("90m"), 5400)
        self.assertEqual(parse_duration("1.5h"), 5400)
        self.assertEqual(parse_duration("2d"), 172800)
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_duration("soon")

    def test_broker_addresses(self):
        self.assertEqual(parse_broker("localhost"), ("localhost", 1883))
        self.assertEqual(parse_broker("mosquitto:8883"), ("mosquitto", 8883))
        for bad in (":1883", "host:port"):
            with self.assertRaises(argparse.ArgumentTypeError):
                parse_broker(bad)

    def test_start_times(self):
        self.assertEqual(parse_start("now"), "now")
        self.assertEqual(parse_start("2026-11-16T06:00"), "2026-11-16T06:00")
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_start("yesterday")


if __name__ == "__main__":
    unittest.main()
