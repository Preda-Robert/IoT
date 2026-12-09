# Smart Home Energy Optimization Assistant

IoT & Edge Computing project 2.10, built with simulated devices only.
See [../MILESTONES.md](../MILESTONES.md) for the full plan.

The layout follows the course's four-layer model: perception (plugs), network (MQTT), edge (gateway in the house),
application (cloud).

```
 PERCEPTION (emulator/)    EDGE (edge/, in the house)                    CLOUD (cloud/)

 ┌──────────────┐  tele/   ┌─────────────┐  bridge, QoS 1  ┌─────────────┐   ┌──────────┐   ┌──────────┐   ┌─────────┐
 │ 9 simulated  │─────────►│  Mosquitto  │════════════════►│  Mosquitto  │──►│ Telegraf │──►│ InfluxDB │──►│ Grafana │
 │ Tasmota      │◄─────────│   (house)   │◄════════════════│   (cloud)   │   └──────────┘   └──────────┘   └─────────┘
 │ plugs        │  cmnd/   └──┬───────▲──┘ store & forward └─────────────┘
 └──────────────┘    tele/,   │       │   upstream/,
                 downstream/  ▼       │   cmnd/
                           ┌────────────┐
                           │  gateway   │  check, aggregate per minute, translate
                           └────────────┘
```

## Project structure

```
smart-energy/
├── emulator/             the simulated plugs = the firmware of an ESP32 smart plug (Python)
│   ├── profiles.py       what each appliance draws over the day (the "ground truth")
│   ├── sensor.py         the plug's metering chip: turns true watts into noisy measurements
│   ├── gpio.py           relay and status LED pins
│   ├── node.py           one plug's firmware: sample, count energy, build Tasmota messages
│   ├── simulation.py     simulated clock that ticks all plugs; applies on/off commands
│   ├── sinks.py          where messages go: console, CSV file, MQTT broker
│   ├── config.py         config/plugs.json -> list of plug nodes
│   └── __main__.py       command line (python -m emulator ...)
├── gateway/              the edge gateway program (runs on the Raspberry Pi)
│   ├── processing.py     what it does with each message: check, aggregate, translate (no MQTT code)
│   ├── api.py            REST API: read the plugs and switch them from inside the house
│   ├── __main__.py       MQTT loop + REST server around processing.py (python -m gateway ...)
│   ├── requirements.txt  paho-mqtt, FastAPI, uvicorn
│   └── Dockerfile
├── forecasting/          day-ahead energy forecast per plug (M4): LSTM -> TFLite
│   ├── features.py       model input from a plug's last 24 h (shared by training and the edge)
│   ├── dataset.py        26 weeks of 15-minute history from the simulated household
│   ├── evaluate.py       baselines and error metrics
│   ├── predictor.py      runs the TFLite model with LiteRT (what the gateway will use)
│   ├── train.py          python -m forecasting.train
│   ├── requirements.txt  TensorFlow (training only), LiteRT
│   └── models/           trained models, plug scales, test results
├── config/plugs.json     which plugs exist, simulation start, speed, seed
├── tests/                unit tests (python -m unittest)
├── Dockerfile            image for the emulator
├── requirements.txt      paho-mqtt (emulator)
├── edge/                 everything that runs inside the house
│   ├── docker-compose.yml           house broker + gateway (+ emulator with --profile simulator)
│   └── mosquitto/mosquitto.conf     house broker, and the bridge to the cloud
└── cloud/                everything that runs in the cloud
    ├── docker-compose.yml           cloud broker, Telegraf, InfluxDB, Grafana
    ├── .env.example                 credential overrides
    ├── mosquitto/mosquitto.conf     cloud broker settings
    ├── telegraf/telegraf.conf       which MQTT topics go into which InfluxDB measurement
    └── grafana/
        ├── provisioning/            data source (InfluxDB) and dashboard loader
        └── dashboards/smart-energy.json   the dashboard
```

### How one plug works (`emulator/`)

Every simulated second, for each plug:

1. **Appliance** (`profiles.py`) says how many watts it draws right now, e.g. the kettle 2200 W while boiling.
   Habits differ on weekdays and weekends and are seeded, so the same config always gives the same household.
2. **Relay** (`gpio.py`): if the plug is switched off, the appliance gets no power.
3. **Metering chip** (`sensor.py`) measures it like a real BL0937/HLW8012: grid voltage drifting over the day,
   ±1 % calibration error, noise, and no reading below 0.5 W. It also derives current and power factor.
4. **Firmware** (`node.py`) adds the energy to the Today / Yesterday / Total counters and averages the samples.
   Every 10 s it emits one reading as Tasmota messages:
   - `tele/<plug>/SENSOR`: `{"Time": ..., "ENERGY": {"Power", "Voltage", "Current", "Factor", "Today", "Yesterday", "Total"}}`
   - `tele/<plug>/STATE`: `{"Time": ..., "POWER": "ON"}`
   - on a relay change: `stat/<plug>/POWER` = `ON` / `OFF`
5. **Sinks** (`sinks.py`) deliver those messages: MQTT (one client per plug, with an online/offline
   "last will" on `tele/<plug>/LWT`), the console, and/or a CSV file.

Commands come back the other way: a `cmnd/<plug>/POWER` message (`ON`, `OFF`, `TOGGLE`) switches the relay.

The simulated household (`config/plugs.json`), measured over 14 simulated days:

| Plug | How it draws power | Average per day | Peak | Role for the optimizer |
|---|---|---|---|---|
| `fridge` | compressor cycles all day | 0.74 kWh | 260 W | base load, runs no matter what |
| `washing_machine` | program: fill, heat 2 kW, wash, rinse, spin | 0.49 kWh | 2.2 kW | shiftable: can start later |
| `dishwasher` | program with two 1.9 kW heating phases | 0.72 kWh | 2.1 kW | shiftable: can start later |
| `kettle` | 2.2 kW for a few minutes | 0.30 kWh | 2.3 kW | short peak, not shiftable |
| `air_fryer` | 1.5 kW preheat, then thermostat switches the element on/off | 0.19 kWh | 1.5 kW | peak at mealtimes, not shiftable |
| `tv` | ~95 W in the evening, 0.8 W standby | 0.36 kWh | 130 W | fixed by habit; standby waste |
| `pc` | PC + monitor, 60–260 W while used, 2 W when off | 0.39 kWh | 260 W | fixed by habit; standby waste |
| `laptop_charger` | 60 W charging, tapering to 20 W | 0.13 kWh | 70 W | shiftable: charge when cheap |
| `phone_charger` | 18 W fast charge, tapering to 5 W | 0.02 kWh | 20 W | negligible: shows what is not worth optimizing |

### How the edge works (`edge/`, `gateway/`)

The plugs only talk to the **house broker**. The **gateway** subscribes to it and does the gateway jobs from the course:

| Job | What the gateway does |
|---|---|
| Filter / protect | drops malformed readings, power outside 0–3680 W, voltage outside 180–260 V, duplicates and out-of-order readings |
| Aggregate | turns the six 10-second readings of each minute into one summary (mean and max power, mean voltage/current/factor, last counters) |
| Translate | Tasmota topics and payloads → one neutral format: `upstream/plugs/<plug>/...`, lower-case JSON fields |
| Report change only | sends the relay state when it changes (and once per minute alongside the summary), not every 10 s |
| Protect (downstream) | forwards a cloud command to the plug only for a known plug and only `ON` / `OFF` / `TOGGLE` |
| Manage | publishes its own traffic counters every minute (`upstream/gateway/stats`) |

| Gateway input (house broker) | Gateway output (house broker) |
|---|---|
| `tele/<plug>/SENSOR` every 10 s | `upstream/plugs/<plug>/energy` once per minute |
| `tele/<plug>/STATE` every 10 s | `upstream/plugs/<plug>/relay` on change (retained) |
| `tele/<plug>/LWT` `Online`/`Offline` | `upstream/plugs/<plug>/status` `online`/`offline` (retained) |
| `downstream/plugs/<plug>/power/set` | `cmnd/<plug>/POWER` |

The **bridge** in `edge/mosquitto/mosquitto.conf` then connects the house broker to the cloud broker:
everything under `upstream/` goes out as `home/house1/...`, and `home/house1/plugs/+/power/set` comes in as
`downstream/plugs/+/power/set`. It uses QoS 1 and a persistent session, so while the cloud is unreachable the house
broker **stores** the summaries and **forwards** them on reconnect (tested: a 90 s cloud outage leaves no gap).
The bridge also publishes `home/house1/gateway/status` = `1`/`0`, so the cloud sees when the house goes offline.

Result: the cloud receives about **5× fewer bytes** than the plugs send (shown live on the dashboard).

The gateway also has a **REST API** on port 8000 (FastAPI, interactive docs at http://localhost:8000/docs),
so the plugs can be read and switched from inside the house, also while the cloud is unreachable:

| Request | Answer |
|---|---|
| `GET /plugs` | every plug the gateway has heard from: `online`, relay `on`, `last_seen` |
| `GET /plugs/{plug}/latest` | last 10-second reading (same field names as the upstream summaries) and relay `on` |
| `GET /plugs/{plug}/history?from=&to=` | per-minute summaries whose minute ends in [from, to); both optional |
| `POST /plugs/{plug}/power` with `{"state": "OFF"}` | 202: command sent to the plug (`ON`, `OFF`, `TOGGLE`); 400 bad value; 404 unknown plug |

History is the last 24 h, kept in memory: it starts empty when the gateway restarts (long-term storage is
the cloud's job). Times without a UTC offset, e.g. `from=2026-12-03T08:00`, are the house's local time; with an
offset, write `+` as `%2B` in the URL or use `Z`.

### How the cloud works (`cloud/`)

1. **Mosquitto** receives the bridged messages from every house.
2. **Telegraf** subscribes to `home/+/...` and writes them to InfluxDB. No ingest code was written;
   `telegraf.conf` only maps JSON fields to database fields. QoS 1 with persistent sessions, so nothing is lost
   while Telegraf restarts.
3. **InfluxDB** stores them (tags `site` = house, `plug` = plug name):

   | Measurement | Fields | From topic |
   |---|---|---|
   | `energy` | `power`, `power_max`, `voltage`, `current`, `factor`, `today`, `yesterday`, `total` (one row per minute) | `home/<site>/plugs/<plug>/energy` |
   | `relay` | `on` (1/0) | `home/<site>/plugs/<plug>/relay` |
   | `availability` | `online` (1/0) | `home/<site>/plugs/<plug>/status` |
   | `gateway` | `messages_in`, `bytes_in`, `messages_out`, `bytes_out`, `dropped` | `home/<site>/gateway/stats` |
   | `gateway_status` | `online` (1/0) | `home/<site>/gateway/status` |

4. **Grafana** shows them: household power, energy today, plugs online, edge gateway online, stacked power per
   plug, relay timeline, energy per plug, daily energy (7 days), grid voltage, edge→cloud traffic and its
   reduction, latest readings.

### How the forecast works (`forecasting/`)

Every forecast predicts one plug's energy for each quarter-hour of the next 24 h (96 values), from its energy
over the last 24 h plus the time of day and whether each day is a weekend. One model serves all plugs.

1. **Data** (`dataset.py`): 26 weeks of the simulated household (the same 9 plugs the live system runs),
   integrated into 15-minute slots. Split by time: 20 weeks training, 4 validation, 4 test.
2. **Model** (`train.py`): LSTM with 32 units -> 96 outputs, about 9,000 weights. Trained with Keras;
   training stops when the validation error stops improving.
3. **Edge export**: converted to TFLite as float32 (45 KB) and with int8 weights (23 KB). `predictor.py`
   runs them with LiteRT, the TFLite runtime, single-threaded as on a Raspberry Pi core.
4. **Evaluation** on the 28 test days, one forecast per day at midnight, against three baselines:

   | Model | RMSE, household (Wh per 15 min) | Daily energy error | Size | Time per forecast |
   |---|---|---|---|---|
   | same time yesterday | 90.7 | 32.3 % | — | — |
   | same time last week | 91.1 | 37.5 % | — | — |
   | typical day (average weekday / weekend slot) | 64.8 | 26.8 % | — | — |
   | LSTM, TFLite float32 | 66.2 | 27.0 % | 45 KB | 0.35 ms |
   | LSTM, TFLite int8 weights | 66.1 | 27.3 % | 23 KB | 0.37 ms |

   Full numbers per plug: `forecasting/models/results.json`.

What the numbers say:
- The LSTM is about 27 % better than repeating yesterday or last week, for every plug.
- It is only as good as the typical day. The simulator draws each day's appliance use independently, so the last
  24 h tell nothing about tomorrow beyond the weekday/weekend habit: the LSTM learns exactly that habit, and
  nothing more is there to learn.
- int8 weights halve the model at no loss in accuracy. Full int8 (activations too) is not used: TensorFlow 2.22
  crashes quantizing the LSTM loop, and unrolling the 96 steps to avoid that makes the model 612 KB.
- MAPE is in `results.json` but meaningless here: at night the household draws only a few Wh per slot, so
  small absolute errors become hundreds of percent.

Retrain (about 4 minutes on a laptop CPU), from `smart-energy/`:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r gateway/requirements.txt -r forecasting/requirements.txt
.venv\Scripts\python -m forecasting.train
```

## Run it

Requirements: Docker Desktop with Compose v2. For running Python outside docker: Python 3.11+ and
`pip install -r gateway/requirements.txt` (the emulator alone only needs `requirements.txt`).

Start the cloud first, then the house. From `cloud/`:

```bash
docker compose up -d
```

From `edge/`:

```bash
docker compose --profile simulator up -d --build
```

Open **http://localhost:3000**. The dashboard is the home page and needs no login (admin: `admin` / `admin`).
The plugs first backfill the last 24 h, then report every 10 s in real time; the cloud gets one summary per plug
per minute.

| Stack | Service | Image | Port on the host |
|---|---|---|---|
| cloud | mosquitto | `eclipse-mosquitto:2.0.20` | 1883 (open, no TLS; secured in M5) |
| cloud | telegraf | `telegraf:1.33` | — |
| cloud | influxdb | `influxdb:2.7.11` | 8086 (UI: `admin` / `smart-energy`, bucket `energy`, 30-day retention) |
| cloud | grafana | `grafana/grafana:11.5.2` | 3000 |
| edge | mosquitto | `eclipse-mosquitto:2.0.20` | 1884 (house broker) |
| edge | gateway | built from `gateway/Dockerfile` | 8000 (REST API, docs at `/docs`) |
| edge | emulator | built from `Dockerfile` | — (only with `--profile simulator`) |

Switch a plug off locally through the gateway's REST API (PowerShell):

```powershell
Invoke-RestMethod -Method Post http://localhost:8000/plugs/kettle/power -ContentType application/json -Body '{"state": "OFF"}'
Invoke-RestMethod http://localhost:8000/plugs/kettle/latest | Format-List
```

or from the cloud (the gateway checks the command and passes it to the plug):

```bash
docker compose -f cloud/docker-compose.yml exec mosquitto mosquitto_pub -q 1 -t home/house1/plugs/kettle/power/set -m OFF
```

Watch what the plugs send and what the gateway makes of it (house broker):

```bash
docker compose -f edge/docker-compose.yml exec mosquitto mosquitto_sub -v -t 'tele/#' -t 'upstream/#'
```

Try the store-and-forward: `docker compose -f cloud/docker-compose.yml stop mosquitto`, wait a few minutes,
`... start mosquitto`. The dashboard shows the gateway offline for that time and then fills the gap.

Stop everything (add `-v` to also delete the stored data):

```bash
docker compose -f edge/docker-compose.yml --profile simulator down
docker compose -f cloud/docker-compose.yml down
```

Credentials can be changed by copying `cloud/.env.example` to `cloud/.env`; the household's time zone by copying
`edge/.env.example` to `edge/.env`. After editing `cloud/grafana/dashboards/smart-energy.json`, run
`docker compose restart grafana` in `cloud/`.

## Run the parts on the host

From `smart-energy/`:

```bash
python -m emulator --duration 1d --speed 0 --quiet --csv day.csv
```

simulates one day as fast as possible, writes every reading to `day.csv` (with the true power next to the
measured one) and prints measured vs. true energy per plug.

To use the house broker of the edge stack (port 1884) with the emulator or gateway running on the host,
e.g. while the `simulator` profile is not started:

```bash
python -m emulator --mqtt localhost:1884 --start now --backfill 6h --speed 1 --quiet
python -m gateway --mqtt localhost:1884        # only if the gateway container is stopped
```

| Emulator option | Meaning |
|---|---|
| `--duration 6h` | simulated time to run (`s`, `m`, `h`, `d`; plain number = seconds); default: until Ctrl+C |
| `--speed 120` | simulated seconds per real second; `1` = real time, `0` = as fast as possible (default from config: 120) |
| `--start 2026-11-16T06:00` | simulated start time, or `now` |
| `--backfill 24h` | first simulate this much history before the start time, as fast as possible |
| `--mqtt HOST[:PORT]` | publish to an MQTT broker |
| `--csv FILE` | write every reading to a CSV file |
| `--quiet` | do not print readings |
| `--config FILE` | other plug setup (default `config/plugs.json`) |

| Gateway option | Meaning |
|---|---|
| `--mqtt HOST[:PORT]` | house broker (default `localhost:1883`) |
| `--window 60` | aggregation window in seconds |
| `--stats-interval 60` | how often to publish the traffic counters, in seconds |
| `--http-port 8000` | port of the REST API |

`config/plugs.json` lists the plugs. Appliance types: `fridge`, `washing_machine`, `dishwasher`, `kettle`,
`tv`, `pc`, `laptop_charger`, `phone_charger`, `air_fryer`, `constant` (`{"name": "heater", "appliance": "constant", "watts": 1000}`). Optional per plug: `"relay_on": false`.

## Test

```bash
python -m unittest -v
```

The test of the trained TFLite models needs LiteRT; without it (e.g. outside the `.venv`) it is skipped.
