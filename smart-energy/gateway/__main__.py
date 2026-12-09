"""Command line: python -m gateway [--mqtt HOST[:PORT]] [--window 60] [--http-port 8000]"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import paho.mqtt.client as mqtt
import uvicorn

from .api import create_app
from .processing import Gateway, Message

READY_FILE = Path("/tmp/gateway-ready")  # docker health check: subscribed and ready for the plugs
SUBSCRIPTIONS = [("tele/+/SENSOR", 0), ("tele/+/STATE", 0), ("tele/+/LWT", 1), ("downstream/plugs/+/power/set", 1)]


def parse_broker(text: str) -> tuple[str, int]:
    host, _, port = text.partition(":")
    if not host or (port and not port.isdigit()):
        raise argparse.ArgumentTypeError(f"invalid broker '{text}' (examples: localhost, mosquitto:1883)")
    return host, int(port or 1883)


def connect_with_retry(client: mqtt.Client, host: str, port: int, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            client.connect(host, port, keepalive=30)
            return
        except OSError as error:
            if time.monotonic() > deadline:
                raise ConnectionError(f"cannot reach MQTT broker {host}:{port}: {error}") from error
            time.sleep(2.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m gateway", description="Edge gateway between plugs and cloud.")
    parser.add_argument("--mqtt", type=parse_broker, default=("localhost", 1883), metavar="HOST[:PORT]",
                        help="local broker the plugs publish to (default: localhost:1883)")
    parser.add_argument("--window", type=int, default=60, help="seconds summarised into one upstream reading")
    parser.add_argument("--stats-interval", type=float, default=60.0, help="seconds between traffic reports")
    parser.add_argument("--http-port", type=int, default=8000, help="port of the REST API (default: 8000)")
    arguments = parser.parse_args(argv)

    gateway = Gateway(arguments.window, log=lambda text: print(text, file=sys.stderr, flush=True))
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="edge-gateway")

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"MQTT connection refused: {reason_code}", file=sys.stderr)
            return
        client.subscribe(SUBSCRIPTIONS)
        READY_FILE.touch()

    def publish(message: Message) -> None:
        client.publish(message.topic, message.payload, qos=1, retain=message.retain)

    def on_message(client, userdata, message):
        for outgoing in gateway.handle(message.topic, message.payload):
            publish(outgoing)

    client.on_connect = on_connect
    client.on_message = on_message
    host, port = arguments.mqtt
    connect_with_retry(client, host, port)
    client.loop_start()
    print(f"gateway on mqtt://{host}:{port}, {arguments.window} s windows, "
          f"REST API on http://0.0.0.0:{arguments.http_port}", flush=True)

    stop = threading.Event()

    def report_stats() -> None:
        while not stop.wait(arguments.stats_interval):
            stats = gateway.take_stats()
            stats["Time"] = datetime.now().astimezone().isoformat(timespec="seconds")
            client.publish("upstream/gateway/stats", json.dumps(stats), qos=1)

    threading.Thread(target=report_stats, daemon=True).start()
    # Runs until Ctrl+C or docker stop (uvicorn handles both signals).
    uvicorn.run(create_app(gateway, publish), host="0.0.0.0", port=arguments.http_port)
    stop.set()
    client.disconnect()
    client.loop_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
