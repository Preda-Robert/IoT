"""python metrics.py [minutes]: latency and memory of the running system (both docker compose stacks up).

Latency: the gateway sends a plug's minute summary when that plug's first reading of the next minute arrives.
This script times, on its own clock, that reading reaching the house broker and the summary reaching the cloud
broker: gateway processing + bridge to the cloud. Memory and CPU: `docker stats` of every container.
"""

import json
import statistics
import subprocess
import sys
import time
from datetime import datetime

import paho.mqtt.client as mqtt

HOUSE_BROKER = ("localhost", 1884)
CLOUD_BROKER = ("localhost", 1883)

first_reading = {}   # (plug, minute) -> when the plug's first reading of that minute arrived
latencies_ms = []


def minute_of(payload: bytes) -> int:
    return int(datetime.fromisoformat(json.loads(payload)["Time"]).timestamp()) // 60


def on_reading(client, userdata, message):
    key = (message.topic.split("/")[1], minute_of(message.payload))
    first_reading.setdefault(key, time.monotonic())


def on_summary(client, userdata, message):
    # The summary's Time is the end of its minute = the minute of the reading that triggered it.
    key = (message.topic.split("/")[3], minute_of(message.payload))
    if key in first_reading:
        latencies_ms.append(1000 * (time.monotonic() - first_reading[key]))


def subscribe(address, topic, callback) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_message = callback
    client.connect(*address)
    client.subscribe(topic)
    client.loop_start()
    return client


def main() -> int:
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 3
    clients = [subscribe(HOUSE_BROKER, "tele/+/SENSOR", on_reading),
               subscribe(CLOUD_BROKER, "home/+/plugs/+/energy", on_summary)]
    print(f"measuring latency for {minutes:g} minutes ...", flush=True)
    time.sleep(minutes * 60)
    for client in clients:
        client.loop_stop()

    if latencies_ms:
        ordered = sorted(latencies_ms)
        print(f"\nLatency, plug reading -> gateway -> bridge -> cloud broker ({len(ordered)} summaries):")
        print(f"  median {statistics.median(ordered):.1f} ms, 95th percentile "
              f"{ordered[int(0.95 * (len(ordered) - 1))]:.1f} ms, max {ordered[-1]:.1f} ms")
    else:
        print("\nno summaries seen: are both stacks running?")

    print("\nMemory and CPU per container:")
    stats = subprocess.run(["docker", "stats", "--no-stream", "--format",
                            "{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"], capture_output=True, text=True).stdout
    for line in sorted(stats.splitlines()):
        name, memory, cpu = line.split("\t")
        if name.startswith("smart-energy"):
            print(f"  {name:32} {memory.split(' / ')[0]:>10}  CPU {cpu}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
