import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta

import uvicorn

from gateway.api import create_app
from gateway.forecast import EdgeForecaster
from gateway.processing import Gateway, Message
from tests.test_gateway import START, sensor_payload, state_payload
from tests.test_gateway_forecast import StubModel

# Talk to the test server directly, even if the machine has a proxy configured.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class GatewayApiTest(unittest.TestCase):
    """The REST API over real HTTP, with a gateway that received 3 minutes of kettle readings."""

    @classmethod
    def setUpClass(cls):
        cls.gateway = Gateway(window_s=60, log=lambda text: None)
        cls.gateway.handle("tele/kettle/LWT", b"Online")
        cls.gateway.handle("tele/kettle/STATE", state_payload(START, True))
        for second in range(0, 180, 10):
            cls.gateway.handle("tele/kettle/SENSOR", sensor_payload(START + timedelta(seconds=second)))

        cls.published = []
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        cls.base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        cls.forecaster = EdgeForecaster(cls.gateway, StubModel(), log=lambda text: None)
        config = uvicorn.Config(create_app(cls.gateway, cls.published.append, cls.forecaster), log_level="warning")
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, kwargs={"sockets": [listener]}, daemon=True)
        cls.thread.start()
        deadline = time.monotonic() + 10
        while not cls.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("test server did not start")
            time.sleep(0.01)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def setUp(self):
        self.published.clear()

    def request(self, path: str, body: dict | None = None) -> tuple[int, object]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with OPENER.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_list_plugs(self):
        status, plugs = self.request("/plugs")
        self.assertEqual(status, 200)
        self.assertEqual(plugs, [{"plug": "kettle", "online": True, "on": True,
                                  "last_seen": "2026-11-16T12:02:50+02:00"}])

    def test_latest_reading(self):
        status, reading = self.request("/plugs/kettle/latest")
        self.assertEqual(status, 200)
        self.assertEqual(reading["Time"], "2026-11-16T12:02:50+02:00")
        self.assertEqual(reading["power"], 100.0)
        self.assertTrue(reading["on"])

    def test_unknown_plug_is_404(self):
        self.assertEqual(self.request("/plugs/oven/latest")[0], 404)
        self.assertEqual(self.request("/plugs/oven/history")[0], 404)

    def test_history_returns_the_finished_minutes(self):
        status, summaries = self.request("/plugs/kettle/history")
        self.assertEqual(status, 200)
        self.assertEqual([summary["Time"] for summary in summaries],
                         ["2026-11-16T12:01:00+02:00", "2026-11-16T12:02:00+02:00"])

    def test_history_time_range(self):
        status, summaries = self.request("/plugs/kettle/history?from=2026-11-16T10:01:30Z")
        self.assertEqual([summary["Time"] for summary in summaries], ["2026-11-16T12:02:00+02:00"])
        status, summaries = self.request("/plugs/kettle/history?from=2026-11-16T12:00:00%2B02:00"
                                         "&to=2026-11-16T12:02:00%2B02:00")
        self.assertEqual([summary["Time"] for summary in summaries], ["2026-11-16T12:01:00+02:00"])

    def test_power_command_is_published(self):
        status, body = self.request("/plugs/kettle/power", {"state": "off"})
        self.assertEqual(status, 202)
        self.assertEqual(body, {"plug": "kettle", "command": "OFF"})
        self.assertEqual(self.published, [Message("cmnd/kettle/POWER", "OFF")])

    def test_bad_power_commands_are_refused(self):
        self.assertEqual(self.request("/plugs/kettle/power", {"state": "BLINK"})[0], 400)
        self.assertEqual(self.request("/plugs/oven/power", {"state": "ON"})[0], 404)
        self.assertEqual(self.request("/plugs/kettle/power", {})[0], 422)
        self.assertEqual(self.published, [])

    def test_forecast_needs_a_week_of_history(self):
        status, body = self.request("/forecast")
        self.assertEqual(status, 404)
        self.assertIn("needs 7 days of history", body["detail"])

    def test_suggestions_follow_the_first_forecast(self):
        status, body = self.request("/suggestions")
        self.assertEqual(status, 404)
        self.assertIn("first forecast", body["detail"])

    def test_forecast_is_served_once_made(self):
        self.forecaster.latest = {"Time": "2026-11-16T12:00:00+02:00", "slot_minutes": 15,
                                  "energy_wh": {"kettle": [1.0] * 96}}
        try:
            status, body = self.request("/forecast")
        finally:
            self.forecaster.latest = None
        self.assertEqual(status, 200)
        self.assertEqual(body["energy_wh"]["kettle"], [1.0] * 96)


if __name__ == "__main__":
    unittest.main()
