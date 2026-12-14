# Emulator: the simulated smart plugs (`emulator/`)

The emulator plays the **perception layer**: nine smart plugs, each with an appliance plugged in. Each plug
behaves like a Sonoff/POW-class plug running Tasmota firmware: it measures power with a metering chip, drives a
relay and a status LED, counts energy, and publishes Tasmota MQTT messages. Only the Python standard library is
needed, plus `paho-mqtt` when publishing to a broker.

```
profiles.py   what the appliance draws right now (true watts)     "the physics"
sensor.py     what the metering chip measures from that            "the hardware"
gpio.py       relay and LED pins                                    "the hardware"
node.py       one plug's firmware: sample, count, report            "the firmware"
simulation.py the clock that ticks every plug                       "time"
sinks.py      where the messages go: console, CSV, MQTT             "the network"
config.py     config/plugs.json -> list of plugs
__main__.py   command line: python -m emulator ...
```

| File | Purpose |
|---|---|
| `__init__.py` | Package docstring only: what a node models. |
| `profiles.py` | Appliance models: the true power drawn at any moment. |
| `sensor.py` | The BL0937/HLW8012-style metering chip. |
| `gpio.py` | Output pins, relay, status LED. |
| `node.py` | One plug's firmware, its messages and energy counters. |
| `simulation.py` | Simulated clock driving all plugs; queue for on/off commands. |
| `sinks.py` | Outputs: console, CSV file, MQTT broker. |
| `config.py` | Reads `config/plugs.json`, builds the plugs. |
| `__main__.py` | Command-line entry point. |

---

## `profiles.py`: appliance models

An appliance answers one question: *what load is it drawing at this moment?* That is the ground truth the
metering chip then measures.

**Constants and helpers**

| Name | What it is |
|---|---|
| `DAY_CACHE_SIZE = 8` | How many planned days an appliance keeps in memory; older plans are dropped and re-planned if needed. |
| `Load(watts, power_factor=1.0)` | Frozen dataclass: the true load at one moment. |
| `NO_LOAD` | `Load(0.0, 1.0)`: what a plug sees when its relay is off. |
| `day_random(seed, name, day)` | A `random.Random` seeded with `"<seed>:<name>:<date>"`. The same appliance on the same day always gets the same random numbers, so a day's plan can be rebuilt at any time. |

**`Appliance`**: base class. `__init__(name)` stores the name; `load_at(moment)` must be implemented by
subclasses and returns a `Load`.

**`ConstantAppliance(name, watts, power_factor=1.0)`**: always draws the same load. Used for calibration runs and
tests; in the config it is `"appliance": "constant"` with a `"watts"` option.
- `load_at(moment)`: returns the fixed `Load`.

**`Phase`** (frozen dataclass): one step of an appliance program, e.g. *heat water* or *spin*.
`name`, `watts`, `minutes`, `power_factor`, `watts_jitter` (relative noise on the power for every sample,
default 3 %), `minutes_jitter` (relative variation of the duration from run to run, default 15 %).

**`UsageWindow`** (frozen dataclass): a time of day at which the household tends to start an appliance:
`hour` (e.g. 18.5 = 18:30), `spread_hours` (standard deviation of the start time), `probability` (chance of
a start on a weekday), `weekend_probability` (on Saturday/Sunday; `None` = same as weekdays).
- `probability_on(weekend)`: the probability for that kind of day.

**`ScheduledPhase`** (frozen dataclass): a phase placed in time: `start`, `end`, `phase`.

**`ProgramAppliance(name, phases, windows, seed, standby_watts=0.0, standby_power_factor=0.5)`**: runs a fixed
program (a list of phases) when a usage window "fires". Used for the washing machine, dishwasher, kettle, TV,
PC, chargers and air fryer.
- `load_at(moment)`: looks through today's plan and yesterday's (a run started late yesterday can still be
  going after midnight). Inside a phase it returns the phase's watts with random jitter
  (`gauss(0, watts_jitter)`, never negative) and the phase's power factor; otherwise the standby load.
- `phases_for_day(day)`: the day's plan, computed once and cached (at most `DAY_CACHE_SIZE` days).
- `_plan_day(day)`: builds the plan with `day_random`. For every usage window it always draws two numbers, a
  roll and a start hour, so one window's outcome never shifts the others; the window fires if the roll is below
  its probability, and the hour is clamped to 0–23.99. Starts are sorted; each start lays out all phases in
  sequence, each with its duration varied by `minutes_jitter` (at least 30 % of nominal). A start that falls
  while the previous run is still going is skipped.

**`CyclingAppliance(name, seed, on_watts, on_minutes, off_minutes, startup_watts, startup_seconds=3.0,
power_factor=0.65, idle_watts=1.0, daytime_off_factor=0.8, minutes_jitter=0.2)`**: a thermostat-driven
compressor (the fridge) that switches on and off all day.
- `load_at(moment)`: finds the current cycle with a binary search (`bisect`) over the day's start times. In
  the first `startup_seconds` of a cycle it returns the start-up surge, during the rest of the cycle
  `on_watts` ±3 %, between cycles the idle load (1 W, power factor 0.5).
- `cycles_for_day(day)`: the day's start and end times, cached like `phases_for_day`.
- `_plan_day(day)`: the first cycle starts at a random point within the first off period; then on and off
  periods alternate, each varied by `minutes_jitter`. Between 07:00 and 23:00 the off periods are 20 % shorter
  (`daytime_off_factor`), since door openings warm the fridge during the day.

**Factory functions**: one per appliance kind, `create_<kind>(name, seed) -> Appliance`:

| Function | Model | Program / behaviour | Usage windows (weekday / weekend chance) | Standby |
|---|---|---|---|---|
| `create_fridge` | `CyclingAppliance` | 85 W for ~18 min, off ~38 min, 260 W start-up surge | — | 1 W idle |
| `create_washing_machine` | `ProgramAppliance` | fill 15 W 4 min, heat 2000 W 15 min, wash 160 W 40 min, rinse 120 W 20 min, spin 450 W 10 min | 09:30 (10 % / 65 %), 18:30 (30 % / 20 %) | 1.5 W |
| `create_dishwasher` | `ProgramAppliance` | prewash 80 W 10 min, heat 1900 W 20 min, wash 90 W 30 min, rinse heat 1900 W 12 min, dry 15 W 40 min | 14:00 (5 % / 35 %), 20:45 (65 % / 55 %) | 0.8 W |
| `create_kettle` | `ProgramAppliance` | boil 2200 W 3.5 min | 07:00 (90 % / 40 %), 09:30 (10 % / 80 %), 13:00 (35 % / 50 %), 16:30 (50 %), 20:00 (60 %) | none |
| `create_tv` | `ProgramAppliance` | on 95 W for ~3 h | 14:00 (5 % / 45 %), 19:30 (85 % / 75 %) | 0.8 W |
| `create_pc` | `ProgramAppliance` | boot 120 W 2 min, use 110 W ±35 % for ~2.5 h | 09:00 (50 % / 5 %), 13:30 (45 % / 10 %), 20:30 (55 % / 70 %) | 2 W |
| `create_laptop_charger` | `ProgramAppliance` | charge 60 W 70 min, taper 20 W 40 min | 08:30 (40 % / 20 %), 15:00 (35 % / 40 %), 22:00 (60 %) | 0.3 W (below what the chip measures) |
| `create_phone_charger` | `ProgramAppliance` | fast charge 18 W 45 min, taper 5 W 45 min | 13:00 (25 % / 35 %), 23:00 (90 %) | 0.1 W |
| `create_air_fryer` | `ProgramAppliance` | preheat 1500 W 4 min, then 12 × (element on 1450 W 0.8 min, element off 45 W 0.4 min) | 12:45 (25 % / 50 %), 18:45 (45 %) | none |

Resistive phases (heating) have power factor 1.0; motors and electronics between 0.45 and 0.95.

**`APPLIANCE_FACTORIES`**: maps the config's `"appliance"` names to the factory functions.

**`create_appliance(kind, name, seed, **options)`**: builds an appliance from its kind. `"constant"` uses the
options `watts` and `power_factor`; an unknown kind raises `ValueError` listing the known ones.

---

## `sensor.py`: the metering chip

Plugs like the Sonoff POW measure power with a BL0937/HLW8012-style chip. The model reproduces what matters
for the data: a grid voltage that drifts over the day, a calibration error per device, measurement noise, a
dead band at very low power, and the derived current and apparent power.

| Name | What it is |
|---|---|
| `SECONDS_PER_DAY`, `EVENING_PEAK_HOUR = 19.0` | Constants for the daily voltage curve. |
| `Measurement` | Frozen dataclass: `voltage`, `current`, `active_power`, `apparent_power`, `power_factor`. |

**`MeteringChip(rng, nominal_voltage=230.0, voltage_drift=4.0, voltage_noise=0.5, gain_error_limit=0.01,
noise_floor_watts=0.3, relative_noise=0.004, dead_band_watts=0.5)`**: one physical chip. On creation it draws
its own calibration errors: power gain within ±1 %, voltage gain within ±0.5 %.
- `grid_voltage(moment)`: mains voltage: `230 - 4·cos(...)` over the day, lowest at the 19:00 evening peak
  (~226 V) and highest twelve hours later (~234 V), plus ±0.5 V noise.
- `measure(moment, load)`: what the chip reports for a true load: voltage × voltage gain; active power =
  watts × power gain + noise (0.3 W + 0.4 % of the load). Below the 0.5 W dead band it reports zero power and
  current, as real chips do. Otherwise power factor (clamped to 0.05–1), apparent power = active / power
  factor, current = apparent / voltage.

---

## `gpio.py`: relay and status LED

On a real plug the firmware drives pins with `digitalWrite()`; here a pin is a stored level.

| Class / method | What it does |
|---|---|
| `OutputPin(number)` | One GPIO output; `level` is `True` for HIGH. `write(level)` sets it. |
| `Relay(pin)` | Switches the socket; active high. `is_on` reads the pin, `set(on)` writes it. |
| `StatusLed(pin)` | Shows the relay state; wired active low, so LOW lights it. `is_lit` is `not pin.level`, `set(lit)` writes `not lit`. |

---

## `node.py`: one plug's firmware

Mirrors what Tasmota does on a Sonoff plug: sample the metering chip every tick, keep energy counters, and every
telemetry period publish averaged readings.

| Name | What it is |
|---|---|
| `RELAY_GPIO = 12`, `LED_GPIO = 13` | Sonoff Basic / S26 pinout, as used by Tasmota. |
| `WATT_SECONDS_PER_KWH` | 3,600,000: converts W·s to kWh. |
| `POWER_VALUES` | Accepted `cmnd/<plug>/POWER` payloads: `ON`/`1`, `OFF`/`0`, `TOGGLE`/`2`. |
| `tasmota_time(moment)` | Local time with UTC offset, e.g. `2026-11-16T07:00:10+02:00` (Tasmota with SetOption52). |

**`Reading`** (frozen dataclass): one telemetry report, averaged over the telemetry period: `plug`, `time`,
`relay_on`, `voltage`, `current`, `power`, `power_factor`, `today_kwh`, `yesterday_kwh`, `total_kwh`, and
`true_power` (the simulation's ground truth, never published).
- `sensor_topic` / `sensor_payload()`: `tele/<plug>/SENSOR` and its Tasmota JSON
  `{"Time", "ENERGY": {"Total", "Yesterday", "Today", "Power", "Factor", "Voltage", "Current"}}`. Rounded like
  Tasmota: power and voltage to whole numbers, current to 3 decimals, factor to 2, kWh to 3.
- `state_topic` / `state_payload()`: `tele/<plug>/STATE` with `{"Time", "POWER": "ON"|"OFF"}` (Tasmota sends
  more fields; only the relay state is used).

**`RelayChange`** (frozen dataclass): `plug`, `time`, `relay_on`. `power_topic` is `stat/<plug>/POWER`,
`power_payload` is `ON` or `OFF`.

**`EnergyCounter(start)`**: Tasmota's Total / Today / Yesterday counters.
- `add(watts, seconds, now)`: adds `watts × seconds` as kWh to Total and Today. At the first sample of a new
  day, Today moves to Yesterday (or Yesterday becomes 0 if more than one day passed) and Today restarts at 0.

**`TelemetryWindow(start)`**: time-weighted sums of the samples in one telemetry period.
- `add(measurement, true_watts, seconds)`: adds each quantity × the sample's duration.
- `average(total)`: the sum divided by the window's seconds (0 for an empty window).

**`SmartPlugNode(name, appliance, chip, start, report_interval_s=10.0, relay_on=True)`**: one plug: relay on
GPIO 12, LED on GPIO 13, an energy counter, the current telemetry window, and a list of messages waiting to be
returned. It also adds up `true_energy_kwh` to compare with the measured energy.
- `set_relay(on, now)`: switches relay and LED; if the state really changed, queues a `RelayChange`.
- `command_power(value, now)`: handles a `cmnd/<plug>/POWER` payload (`ON`, `OFF`, `TOGGLE`, `1`, `0`, `2`,
  case-insensitive); anything else raises `ValueError`.
- `sample(now, seconds)`: one firmware tick covering the last `seconds`. Takes the appliance's load (or
  `NO_LOAD` if the relay is off), lets the chip measure it, adds the *measured* power to the energy counters
  and the true power to `true_energy_kwh`, and adds the sample to the window. When the window is a full
  telemetry period long, it queues a `Reading` and starts a new window. Returns the queued messages.
- `_make_reading(now)`: builds the `Reading` from the window's averages; power factor = average active /
  average apparent power.

---

## `simulation.py`: the clock

**`Simulation(nodes, start, sample_interval_s=1.0, speed=0.0, sinks=None)`**: advances simulated time in fixed
steps and ticks every plug. `speed` is simulated seconds per real second: 1 = real time, 120 = a day in 12
minutes, 0 = as fast as possible. `stop_requested` is a `threading.Event` that ends the run (Ctrl+C,
`docker stop`). `sinks` is kept as the same list object, so a sink appended later (the MQTT sink) still
receives messages.
- `submit_power(plug, value)`: queues an on/off command. Safe to call from another thread (the MQTT client's);
  it is applied at the next tick. Raises `ValueError` for an unknown plug or value.
- `run(duration_s=None)`: the main loop. Each step: advance `now`, apply queued commands, call `sample()` on
  every node and pass the messages to the sinks. With `speed > 0` it sleeps so that tick *n* happens at
  `start + n × interval / speed` real seconds, which does not drift. Without a duration it runs until stopped.
- `_apply_commands()`: applies every queued command to its node.
- `_dispatch(message)`: hands a `Reading` to every sink's `on_reading`, a `RelayChange` to `on_relay_change`.

---

## `sinks.py`: where the messages go

**`Sink`**: base class with three no-op methods: `on_reading(reading)`, `on_relay_change(change)`, `close()`.

**`ConsoleSink(stream)`**: prints one line per reading (time, plug, relay, W, V, A, power factor, today's
kWh) and one per relay change.

**`CsvSink(path)`**: writes every reading as a CSV row, including `true_power`, for analysing the measurement
error. `COLUMNS` lists the header. `close()` closes the file.

**`connect_with_retry(client, host, port, timeout_s)`**: connects a paho client, retrying every 2 s until the
timeout, because the broker may still be starting (`docker compose up`). Raises `ConnectionError` after that.

**`MqttSink(host, port, plugs, on_command=None, connect_timeout_s=60.0)`**: publishes like real Tasmota plugs,
with **one MQTT client per plug** (client id `plug-<name>`), so each plug has its own connection and last will.
`paho.mqtt` is imported only here, so runs without `--mqtt` need no extra package.
- On creation: per plug, sets the last will `tele/<plug>/LWT` = `Offline` (retained, QoS 1), connects and
  starts the client's network thread.
- `_make_on_connect(plug)`: the connect callback. Publishes `tele/<plug>/LWT` = `Online` (retained) and
  subscribes to `cmnd/<plug>/POWER`; doing this on every connect re-subscribes after a reconnect.
- `_make_on_message(plug)`: the message callback; passes the command payload to `on_command(plug, payload)`.
- `on_reading(reading)`: publishes `tele/<plug>/SENSOR` and `tele/<plug>/STATE` (QoS 0).
- `on_relay_change(change)`: publishes `stat/<plug>/POWER` (QoS 1, retained).
- `close()`: publishes `Offline` on the LWT topic (waiting up to 5 s for it to go out), disconnects and stops
  every client.

---

## `config.py`: the plug setup

**`SimulationConfig`** (dataclass): `start`, `speed` (default 60), `sample_interval_s` (1), `report_interval_s`
(10), `seed` (42), `plugs` (list of dicts).

**`load_config(path)`**: reads the JSON file; at least one entry in `plugs` is required. Missing values get the
defaults above (`start` defaults to 2026-11-16 00:00).

**`build_nodes(config)`**: one `SmartPlugNode` per entry in `plugs`. Checks that every name is present, has no
`/`, `+` or `#` (it becomes part of MQTT topics) and is unique. The keys other than `name`, `appliance` and
`relay_on` are passed to `create_appliance` as options. Each plug gets its own metering chip seeded with
`"<seed>:<name>:chip"`, and starts with its relay on unless `"relay_on": false`.

**`config/plugs.json`**: the household: start 2026-11-16, speed 120, 1 s samples, 10 s telemetry, seed 42, and
the nine plugs `fridge`, `washing_machine`, `dishwasher`, `kettle`, `tv`, `pc`, `laptop_charger`,
`phone_charger`, `air_fryer` (each named after its appliance kind).

---

## `__main__.py`: command line (`python -m emulator`)

| Name | What it does |
|---|---|
| `DEFAULT_CONFIG` | `config/plugs.json` next to the package. |
| `DURATION_UNITS` | `s`, `m`, `h`, `d` in seconds. |
| `parse_duration(text)` | `"90m"`, `"6h"`, `"2d"` or plain seconds -> seconds; error for anything else. |
| `parse_start(text)` | Accepts `now` or an ISO date-time (e.g. `2026-11-16T06:00`). |
| `parse_broker(text)` | `HOST[:PORT]` -> `(host, port)`, port 1883 by default. |
| `parse_arguments(argv)` | Defines the options `--config`, `--duration`, `--speed`, `--start`, `--backfill`, `--mqtt`, `--csv`, `--quiet`. |
| `print_summary(simulation, stream)` | At the end: measured vs. true kWh per plug and the error in %. |
| `handle_mqtt_command(simulation, plug, payload)` | Callback for `cmnd/<plug>/POWER`: queues the command, or prints why it was ignored. |
| `run_simulation(simulation, arguments, live_speed)` | With `--backfill`: first simulates that much history as fast as possible; if the start is `now`, then catches up with the wall clock (the backfill itself took real time); then continues at the live speed. Finally runs for `--duration` (or until stopped). |
| `main(argv)` | Loads the config and applies `--start` (`now` = current time), `--backfill` (moves the start back) and `--speed`; sets up the console and CSV sinks; builds the simulation; adds the MQTT sink with the command callback; makes `SIGTERM` (`docker stop`) stop the run cleanly; runs; closes all sinks; prints the summary. |
