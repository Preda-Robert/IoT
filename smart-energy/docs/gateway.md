# Gateway: the edge program (`gateway/`)

The gateway runs in the house, on the Raspberry Pi next to the house broker. It is the **edge layer**: it reads
the plugs' raw Tasmota messages, checks them, condenses them, translates them into the format the cloud
expects, and checks commands coming back from the cloud. It also answers REST requests from inside the house.
The broker's bridge (see [edge-and-cloud.md](edge-and-cloud.md)) carries what the gateway publishes to the
cloud.

| File | Purpose |
|---|---|
| `__init__.py` | Package docstring: the gateway's role. |
| `processing.py` | Everything the gateway does with a message, with no MQTT code: checking, aggregating, translating, state for the REST API. Easy to test. |
| `api.py` | The REST API (FastAPI). |
| `__main__.py` | Connects `processing.py` to MQTT, runs the REST server, publishes traffic counters. |
| `requirements.txt` | paho-mqtt (from the project's `requirements.txt`), FastAPI, uvicorn. |
| `Dockerfile` | The gateway image; see [edge-and-cloud.md](edge-and-cloud.md). |

**Topics in and out**

| The gateway receives (house broker) | It publishes (house broker) |
|---|---|
| `tele/<plug>/SENSOR` every 10 s | `upstream/plugs/<plug>/energy`, one summary per minute |
| `tele/<plug>/STATE` every 10 s | `upstream/plugs/<plug>/relay` when the relay changes, and once per minute with the summary (retained) |
| `tele/<plug>/LWT` `Online` / `Offline` | `upstream/plugs/<plug>/status` `online` / `offline` (retained) |
| `downstream/plugs/<plug>/power/set` (from the cloud) | `cmnd/<plug>/POWER`, if the command is valid |
| — | `upstream/gateway/stats` every minute: its own traffic counters |

---

## `processing.py`: what the gateway does with each message

**Constants**

| Name | Value | Meaning |
|---|---|---|
| `MAX_PLUG_WATTS` | 3680 | 16 A × 230 V, the most a household socket can deliver; above it a reading is broken. |
| `VOLTAGE_RANGE` | 180–260 V | Outside it the reading is broken, not the grid. |
| `COMMANDS` | `ON`, `OFF`, `TOGGLE` | The commands the cloud may send to a plug. |
| `HISTORY_S` | 24 h | How many per-minute summaries are kept in memory for the REST API. |

**Data classes**

| Class | Fields | Meaning |
|---|---|---|
| `Message` | `topic`, `payload`, `retain` | One message the gateway wants published. `processing.py` only returns these; `__main__.py` publishes them. |
| `EnergyReading` | `time`, `power`, `voltage`, `current`, `factor`, `today`, `yesterday`, `total` | One parsed `tele/<plug>/SENSOR` message. |
| `PlugState` | `aggregator`, `history`, `latest`, `relay_on`, `online` | Everything the gateway remembers about one plug: its minute aggregator, the last 24 h of summaries (a `deque` of `(window end, summary)`), the last accepted reading, relay and online state. |

**`parse_sensor(payload)`**: turns Tasmota `SENSOR` JSON into an `EnergyReading`. Raises `ValueError` if the
JSON is broken, a field is missing or not a number, or `Time` has no UTC offset (times without an offset are
ambiguous).

**`check_reading(reading, previous_time)`**: returns why a reading must be dropped, or `None` if it is fine:
power outside 0–3680 W, voltage outside 180–260 V, or a time not later than the plug's previous reading
(duplicate or out of order).

**`WindowAggregator(window_s)`**: summarises one plug's readings per window (60 s by default). Windows follow
the readings' timestamps, not the gateway's clock, so a burst of old readings (a backfill, a plug that
reconnects) is summarised correctly too.
- `add(reading)`: puts the reading into its window (window start = time rounded down to a multiple of
  `window_s`). When a reading from a *later* window arrives, the previous window is finished: it returns that
  window's summary and starts the new one. Otherwise returns `None`.
- `_summarise()`: the summary of the finished window: `Time` (window end), mean `power`, `power_max`, mean
  `voltage`, `current` and `factor`, the last reading's `today`, `yesterday` and `total` counters, and
  `samples` (how many readings it contains, normally 6).

**`TrafficStats`** (dataclass): counters of what came in from the plugs (`messages_in`, `bytes_in`) and what
went out towards the cloud (`messages_out`, `bytes_out`), plus `dropped` readings.
- `take()`: returns the counters since the last call and resets them.

**`Gateway(window_s=60, log=print)`**: the gateway's logic and state. It is used from two threads, the MQTT
client's (`handle`) and the REST server's, so every public method holds a lock.

Public methods:
- `handle(topic, payload)`: one incoming MQTT message -> the list of `Message`s to publish.
- `take_stats()`: `TrafficStats.take()` under the lock.
- `list_plugs()`: for `GET /plugs`: every plug heard from, with `online`, relay `on` and `last_seen`.
- `latest(plug)`: for `GET /plugs/{plug}/latest`: the last accepted 10-second reading plus relay state;
  `LookupError` if the plug is unknown or has sent no reading yet.
- `history(plug, start=None, end=None)`: for `GET /plugs/{plug}/history`: the summaries whose window ends in
  `[start, end)`, oldest first; `LookupError` for an unknown plug.
- `command(plug, value)`: for `POST /plugs/{plug}/power`: the `cmnd/<plug>/POWER` message, after the same
  checks as cloud commands.

Internal methods:
- `_handle(topic, payload)`: routes by topic. `tele/<plug>/<kind>` goes to `_handle_telemetry` and is counted
  in the traffic statistics (in, and everything it produces out). `downstream/plugs/<plug>/power/set` goes
  through `_command`; a refused command is logged. Anything else is ignored.
- `_handle_telemetry(plug, kind, payload)`: creates the plug's `PlugState` the first time it is heard from,
  then: `SENSOR` -> `_on_sensor`, `STATE` -> `_on_state`, `LWT` -> records online/offline and translates it to
  `upstream/plugs/<plug>/status` with a lower-case payload (retained).
- `_on_sensor(plug, state, payload)`: parses and checks the reading (bad ones go to `_drop`), stores it as the
  plug's latest, and feeds it to the aggregator. When a minute is finished, it stores the summary in the
  24 h history and returns it as `upstream/plugs/<plug>/energy`, plus the current relay state, so the cloud
  always has a recent relay value even if the relay never changes.
- `_on_state(plug, state, payload)`: reads `POWER` from a `STATE` message; publishes
  `upstream/plugs/<plug>/relay` `{"Time", "on": 1|0}` only if the state changed (Tasmota repeats it every
  10 s). A broken payload is dropped.
- `_command(plug, value)`: the protection for commands: the plug must be known and the value must be `ON`,
  `OFF` or `TOGGLE` (case-insensitive). Raises `LookupError` / `ValueError` otherwise; returns the
  `cmnd/<plug>/POWER` message if valid.
- `_known(plug)`: the plug's state, or `LookupError` if it was never heard from.
- `_drop(plug, reason)`: counts and logs a dropped reading; returns no messages.
- `_relay_message(plug, time, relay_on)`: builds the retained `upstream/plugs/<plug>/relay` message.

---

## `api.py`: the REST API

Lets anyone in the house read the plugs and switch them through the gateway, even while the cloud is
unreachable. Interactive documentation is at `http://<gateway>:8000/docs`.

**`PowerCommand`** (pydantic model): the body of `POST /plugs/{plug}/power`: `{"state": "OFF"}`.

**`create_app(gateway, publish)`**: builds the FastAPI app. `publish` is the function that sends a `Message`
over MQTT (given by `__main__.py`). Routes:

| Route | Function | Answer |
|---|---|---|
| `GET /plugs` | `list_plugs` | `gateway.list_plugs()` |
| `GET /plugs/{plug}/latest` | `latest` | `gateway.latest(plug)`; 404 if unknown or no reading yet |
| `GET /plugs/{plug}/history?from=&to=` | `history` | `gateway.history(...)`; both times optional; 404 for an unknown plug |
| `POST /plugs/{plug}/power` | `power` | checks with `gateway.command`, publishes, answers 202 `{"plug", "command"}`; 404 unknown plug, 400 invalid value, 422 missing `state` |

`202 Accepted` means the command was sent to the plug; its new state shows up in `/latest` with the next
telemetry.

**`local_time(time)`**: a time given without UTC offset (e.g. `from=2026-12-03T08:00`) is taken as the
gateway's local time; times with an offset are left as they are.

---

## `__main__.py`: the gateway program (`python -m gateway`)

| Name | What it does |
|---|---|
| `READY_FILE` | `/tmp/gateway-ready`, created once the gateway is subscribed. Docker's health check waits for it, so the emulator starts only after the gateway listens. |
| `SUBSCRIPTIONS` | `tele/+/SENSOR` and `tele/+/STATE` (QoS 0), `tele/+/LWT` and `downstream/plugs/+/power/set` (QoS 1). |
| `parse_broker(text)` | `HOST[:PORT]` -> `(host, port)`, port 1883 by default. |
| `connect_with_retry(client, host, port, timeout_s=60)` | Connects, retrying every 2 s while the broker starts. |
| `main(argv)` | See below. |

`main` does, in order:
1. Reads the options `--mqtt` (default `localhost:1883`), `--window` (60 s), `--stats-interval` (60 s),
   `--http-port` (8000).
2. Creates the `Gateway` (logging to stderr) and one MQTT client, `edge-gateway`.
3. `on_connect`: subscribes to `SUBSCRIPTIONS` and creates `READY_FILE`; subscribing in the callback means it
   re-subscribes after a reconnect.
4. `publish(message)`: publishes a `Message` with QoS 1 and its retain flag.
5. `on_message`: passes every incoming message to `gateway.handle` and publishes what it returns.
6. Connects and starts the MQTT network thread.
7. `report_stats` thread: every `--stats-interval` seconds publishes the traffic counters, with the time, on
   `upstream/gateway/stats`.
8. Runs the REST server (uvicorn) in the main thread until Ctrl+C or `docker stop` (uvicorn handles both
   signals), then stops the statistics thread and disconnects from MQTT.
