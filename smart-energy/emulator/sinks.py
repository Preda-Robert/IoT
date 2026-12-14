"""Where node messages go: the console, a CSV file, or an MQTT broker."""

from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path
from typing import Callable, TextIO

from .node import Reading, RelayChange


class Sink:
    def on_reading(self, reading: Reading) -> None:
        pass

    def on_relay_change(self, change: RelayChange) -> None:
        pass

    def close(self) -> None:
        pass


class ConsoleSink(Sink):
    def __init__(self, stream: TextIO):
        self.stream = stream

    def on_reading(self, reading: Reading) -> None:
        relay = "ON " if reading.relay_on else "OFF"
        print(f"{reading.time:%Y-%m-%d %H:%M:%S}  {reading.plug:<16} {relay} "
              f"{reading.power:7.1f} W  {reading.voltage:5.1f} V  {reading.current:6.3f} A  "
              f"pf {reading.power_factor:4.2f}  today {reading.today_kwh:6.3f} kWh",
              file=self.stream)

    def on_relay_change(self, change: RelayChange) -> None:
        print(f"{change.time:%Y-%m-%d %H:%M:%S}  {change.plug:<16} relay -> {change.power_payload}",
              file=self.stream)


class CsvSink(Sink):
    """Flat table for analysis; includes the ground-truth power the plug never publishes."""

    COLUMNS = ["time", "plug", "relay_on", "voltage", "current", "power", "power_factor",
               "today_kwh", "total_kwh", "true_power"]

    def __init__(self, path: Path):
        self._file = path.open("w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._file)
        self._writer.writerow(self.COLUMNS)

    def on_reading(self, reading: Reading) -> None:
        self._writer.writerow([
            reading.time.isoformat(timespec="seconds"), reading.plug, int(reading.relay_on),
            f"{reading.voltage:.2f}", f"{reading.current:.4f}", f"{reading.power:.2f}",
            f"{reading.power_factor:.3f}", f"{reading.today_kwh:.5f}", f"{reading.total_kwh:.5f}",
            f"{reading.true_power:.2f}",
        ])

    def close(self) -> None:
        self._file.close()


def connect_with_retry(client, host: str, port: int, timeout_s: float) -> None:
    """The broker may still be starting (e.g. docker compose up), so keep trying for a while."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            client.connect(host, port, keepalive=30)
            return
        except OSError as error:
            if time.monotonic() > deadline:
                raise ConnectionError(f"cannot reach MQTT broker {host}:{port}: {error}") from error
            time.sleep(2.0)


class MqttSink(Sink):
    """Publishes like Tasmota plugs, with one MQTT client (own client id and last will) per plug.

    tele/<plug>/SENSOR and tele/<plug>/STATE every telemetry period, stat/<plug>/POWER
    (retained) on relay changes, tele/<plug>/LWT Online/Offline (retained). Payloads
    arriving on cmnd/<plug>/POWER are handed to on_command(plug, payload); with on_suggestion,
    the gateway's upstream/suggestions/<plug> messages go to on_suggestion(plug, payload)
    (the simulated user reading its app).
    """

    def __init__(self, host: str, port: int, plugs: list[str],
                 on_command: Callable[[str, str], None] | None = None, connect_timeout_s: float = 60.0,
                 on_suggestion: Callable[[str, str], None] | None = None):
        import paho.mqtt.client as mqtt  # only needed when publishing, keeps local runs dependency-free

        self.on_command = on_command
        self.on_suggestion = on_suggestion
        self._clients = {}
        for plug in plugs:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"plug-{plug}")
            client.will_set(f"tele/{plug}/LWT", "Offline", qos=1, retain=True)
            client.on_connect = self._make_on_connect(plug)
            client.on_message = self._make_on_message(plug)
            connect_with_retry(client, host, port, connect_timeout_s)
            client.loop_start()
            self._clients[plug] = client

    def _make_on_connect(self, plug: str):
        def on_connect(client, userdata, flags, reason_code, properties):
            if reason_code.is_failure:
                print(f"{plug}: MQTT connection refused: {reason_code}", file=sys.stderr)
                return
            # Subscribing here re-subscribes automatically after a reconnect.
            client.publish(f"tele/{plug}/LWT", "Online", qos=1, retain=True)
            client.subscribe(f"cmnd/{plug}/POWER", qos=1)
            if self.on_suggestion is not None:
                client.subscribe(f"upstream/suggestions/{plug}", qos=1)
        return on_connect

    def _make_on_message(self, plug: str):
        def on_message(client, userdata, message):
            payload = message.payload.decode("utf-8", errors="replace")
            if message.topic.startswith("upstream/suggestions/"):
                if self.on_suggestion is not None:
                    self.on_suggestion(plug, payload)
            elif self.on_command is not None:
                self.on_command(plug, payload)
        return on_message

    def on_reading(self, reading: Reading) -> None:
        client = self._clients[reading.plug]
        client.publish(reading.sensor_topic, json.dumps(reading.sensor_payload()), qos=0)
        client.publish(reading.state_topic, json.dumps(reading.state_payload()), qos=0)

    def on_relay_change(self, change: RelayChange) -> None:
        self._clients[change.plug].publish(change.power_topic, change.power_payload, qos=1, retain=True)

    def close(self) -> None:
        for plug, client in self._clients.items():
            client.publish(f"tele/{plug}/LWT", "Offline", qos=1, retain=True).wait_for_publish(5.0)
            client.disconnect()
            client.loop_stop()
