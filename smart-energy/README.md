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
│   ├── user.py           simulated household member who follows schedule suggestions with probability p
│   ├── sinks.py          where messages go: console, CSV file, MQTT broker
│   ├── config.py         config/plugs.json -> list of plug nodes
│   └── __main__.py       command line (python -m emulator ...)
├── gateway/              the edge gateway program (runs on the Raspberry Pi)
│   ├── processing.py     what it does with each message: check, aggregate, translate (no MQTT code)
│   ├── api.py            REST API: read the plugs and switch them from inside the house
│   ├── quarter_hours.py  energy per plug per 15 minutes over the last 8 days (the forecaster's input)
│   ├── forecast.py       runs the day-ahead forecast every hour
│   ├── suggestions.py    turns each forecast into schedule suggestions (scheduling/)
│   ├── __main__.py       MQTT loop + REST server around processing.py (python -m gateway ...)
│   ├── requirements.txt  paho-mqtt, FastAPI, uvicorn, LiteRT
│   └── Dockerfile
├── forecasting/          day-ahead energy forecast per plug (M4): LSTM -> TFLite
│   ├── features.py       model input from the household's last 7 days (shared by training and the edge)
│   ├── dataset.py        2 years of 15-minute history from the simulated household
│   ├── evaluate.py       baselines and error metrics
│   ├── predictor.py      runs the TFLite model with LiteRT (used by the gateway)
│   ├── train.py          python -m forecasting.train
│   ├── requirements.txt  TensorFlow (training only), LiteRT
│   └── models/           trained models, plug scales, test results
├── scheduling/           schedule suggestions for appliances that can wait (M4)
│   ├── tariff.py         time-of-use price
│   ├── scheduler.py      cheapest start per appliance from the forecast, under a power limit
│   └── experiment.py     python -m scheduling.experiment: cost and peak with and without suggestions
├── config/plugs.json     which plugs exist, simulation start, speed, seed
├── config/scheduling.json  tariff, power limit, appliances that can wait (and for how long)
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

The simulated household (`config/plugs.json`), averaged over 2 simulated years:

| Plug | How it draws power | Average per day | Peak | Role for the optimizer |
|---|---|---|---|---|
| `fridge` | compressor cycles all day | 0.74 kWh | 260 W | base load, runs no matter what |
| `washing_machine` | fill, heat 2 kW, wash, rinse, spin; runs when the laundry basket is full (~3 loads a week) | 0.34 kWh | 2.2 kW | shiftable: can start later |
| `dishwasher` | two 1.9 kW heating phases; runs in the evening when full (~4 times a week) | 0.64 kWh | 2.1 kW | shiftable: can start later |
| `kettle` | 2.2 kW for a few minutes | 0.30 kWh | 2.3 kW | short peak, not shiftable |
| `air_fryer` | 1.5 kW preheat, then thermostat switches the element on/off | 0.24 kWh | 1.5 kW | peak at mealtimes, not shiftable |
| `tv` | ~95 W in the evening, 0.8 W standby | 0.28 kWh | 130 W | fixed by habit; standby waste |
| `pc` | PC + monitor, 60–260 W while used, 2 W when off | 0.37 kWh | 260 W | fixed by habit; standby waste |
| `laptop_charger` | 60 W charging, tapering to 20 W | 0.11 kWh | 70 W | shiftable: charge when cheap |
| `phone_charger` | 18 W fast charge, tapering to 5 W | 0.02 kWh | 20 W | negligible: shows what is not worth optimizing |

Most appliances follow daily habits: each usage time is a chance per day (e.g. the kettle at 7:00 on 90 % of
weekdays). The `Household` in `profiles.py` adds what carries over from one day to the next, as in a real home:
- **Laundry** piles up while someone is home (plus the suitcase after a trip) and is washed when the basket is
  full: weekday evenings, or sooner and in the morning at weekends. After a wash yesterday the chance of a wash
  today is ~15 %; after three days without one it is ~100 %.
- **The dishwasher** fills with every day's meals (more at weekends) and runs in the evening when full.
- **Trips** mostly start on a Saturday and last a few days (~5 % of days away); nothing but the fridge runs.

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
| Process (AI) | forecasts every plug's next 24 h every hour, with the TFLite model (see "How the forecast works") |
| Optimize | after every forecast, suggests cheaper starts for the appliances that can wait (see "How the schedule suggestions work") |

| Gateway input (house broker) | Gateway output (house broker) |
|---|---|
| `tele/<plug>/SENSOR` every 10 s | `upstream/plugs/<plug>/energy` once per minute |
| `tele/<plug>/STATE` every 10 s | `upstream/plugs/<plug>/relay` on change (retained) |
| `tele/<plug>/LWT` `Online`/`Offline` | `upstream/plugs/<plug>/status` `online`/`offline` (retained) |
| `downstream/plugs/<plug>/power/set` | `cmnd/<plug>/POWER` |
| (every hour, from its 15-minute history) | `upstream/forecast` (retained) |
| (after every forecast) | `upstream/suggestions/<plug>` (retained); the household reads them on the house broker |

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
| `GET /forecast` | the latest forecast (as on `upstream/forecast`); 404 until there are 7 days of history |
| `GET /suggestions` | the latest suggestion per appliance that can wait (as on `upstream/suggestions/<plug>`) |

The per-minute history is the last 24 h, kept in memory: it starts empty when the gateway restarts (long-term
storage is the cloud's job). Times without a UTC offset, e.g. `from=2026-12-03T08:00`, are the house's local time; with an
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
   | `forecast` | `energy_wh` per plug per 15 min, at the quarter-hour it forecasts; tag `issued` = `hourly` (each forecast overwrites the future) or `midnight` (the day-ahead forecast, kept) | `home/<site>/forecast` |
   | `suggestion` | `active` (1/0), `saving`, `start`, `usual_start`, `currency` | `home/<site>/suggestions/<plug>` |

   The forecast and suggestion messages are read as text and split into points by a small Starlark script in
   `telegraf.conf` (one forecast message holds 96 values per plug, which the JSON parser cannot spread over time).

4. **Grafana** shows them on two linked dashboards:
   - **Smart Home Energy** (the home page, last 24 h): household power, energy today, plugs online, edge gateway
     online, stacked power per plug, relay timeline, energy per plug, daily energy (7 days), grid voltage,
     edge→cloud traffic and its reduction, latest readings.
   - **Forecast & suggestions** (yesterday to tomorrow, since the forecast lies in the future): actual household
     power against the day-ahead forecast (made at midnight) and the latest forecast; the forecast per plug for
     the next 24 h; the current schedule suggestions (usual start, suggested start, saving) and their total.

### How the forecast works (`forecasting/`)

Every forecast predicts one plug's energy for each quarter-hour of the next 24 h (96 values). One model serves
all plugs. Its input covers the last 7 days: the plug's last 24 h quarter-hour by quarter-hour, the daily energy
of the plug and of the whole household on each of the 7 days before (to see when the washing machine last ran,
or that the house has been empty), the time of day and which days are weekends.

1. **Data** (`dataset.py`): 2 years of the simulated household (the same 9 plugs the live system runs),
   integrated into 15-minute slots. Split by time: the first week is input only, then 87 weeks training,
   8 validation, 8 test. Patterns that span days need many examples: with 26 weeks (50 washes) the LSTM
   did not learn them.
2. **Model** (`train.py`): LSTM with 32 units -> 96 outputs, about 11,000 weights. The output is exponential
   with a Poisson loss, which suits energy that is never negative and mostly near zero; ReLU, linear and
   softplus outputs were tried and biased the forecasts (see the comment in `build_model`). Training stops
   when the validation error stops improving.
3. **Edge export**: converted to TFLite as float32 (51 KB) and with int8 weights (24 KB). `predictor.py`
   runs them with LiteRT, the TFLite runtime, single-threaded as on a Raspberry Pi core.
4. **Evaluation** on the 56 test days, one forecast per day at midnight, against three baselines:

   | Model | RMSE, household (Wh per 15 min) | Daily energy error, household | Washing machine, Wh/day | Dishwasher, Wh/day | Size | Time per plug |
   |---|---|---|---|---|---|---|
   | same time yesterday | 85.4 | 50.0 % | 486 | 819 | — | — |
   | same time last week | 81.7 | 61.8 % | 245 | 661 | — | — |
   | typical day (average weekday / weekend slot) | 58.7 | 46.7 % | 320 | 525 | — | — |
   | LSTM, TFLite float32 | 57.9 | 42.3 % | 236 | 439 | 51 KB | 0.37 ms |
   | LSTM, TFLite int8 weights | 58.0 | 41.6 % | 235 | 439 | 24 KB | 0.37 ms |

   The washing machine and dishwasher columns are the mean error of the day's energy. Full numbers per plug:
   `forecasting/models/results.json`.

What the numbers say:
- The LSTM beats the typical day where days depend on each other: the washing machine's daily energy error is
  26 % lower, the dishwasher's 16 %. For appliances driven only by daily habits (kettle, TV, fridge) it equals
  the typical day, which is the best possible there.
- Per quarter-hour the gain is small (RMSE 58.7 -> 57.9). Knowing that laundry is due today says *whether* the
  machine runs, not in *which* quarter-hour. A hand-made check on 26 weeks of data agrees: scaling the typical
  day by the chance of a run given the days since the last one improved the household RMSE by only ~2 %.
- The household's daily error is high for every model (> 40 %) because of trips: a day away uses a quarter of a
  normal day, and the first day of a trip cannot be foreseen.
- int8 weights halve the model at no loss in accuracy. Full int8 (activations too) is not used: TensorFlow 2.22
  crashes quantizing the LSTM loop, and unrolling the 96 steps to avoid that makes the model 612 KB.
- MAPE is in `results.json` but meaningless here: at night the household draws only a few Wh per slot, so
  small absolute errors become hundreds of percent.
- The patterns were designed by us, so the model learns what we put in. They follow ordinary household
  behaviour, but this is a limitation of a simulated evaluation; real data (e.g. REFIT) would test it.

**On the gateway** (`gateway/quarter_hours.py`, `gateway/forecast.py`), the model runs where the data is:
1. Every per-minute summary adds its energy (mean power x 60 s) to the plug's 15-minute slot. The gateway keeps
   8 days of slots and saves them in its Docker volume, so a restart does not wait a week for history again.
   Minutes that are not newer than the last one counted are ignored, so the emulator's backfill after a restart
   does not count the saved days twice.
2. A minute after every full hour, once 7 days of history are there, it runs the int8 model with LiteRT for all
   9 plugs (about 3.4 ms in total) and publishes the next 24 h, retained, on `upstream/forecast`:
   `{"Time": "2026-12-13T22:00:00+02:00", "slot_minutes": 15, "inference_ms": 3.36, "energy_wh": {"fridge": [96 values], ...}}`.
   The bridge forwards it to the cloud as `home/house1/forecast`; `GET /forecast` serves it in the house.
3. Hourly, not once a day, because the model was trained on forecasts starting at every hour, and a fresh
   forecast after a restart or a cloud outage is never more than an hour away.

Example from the running stack: on Sunday 13 Dec the household had washed on Saturday and Sunday, and the
22:00 forecast expected only 0.10 kWh from the washing machine in the next 24 h (average day: 0.34 kWh).

Retrain (about 15 minutes on a laptop CPU), from `smart-energy/`:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r gateway/requirements.txt -r forecasting/requirements.txt
.venv\Scripts\python -m forecasting.train
```

### How the schedule suggestions work (`scheduling/`, `gateway/suggestions.py`, `emulator/user.py`)

The second half of "forecast usage and suggest schedules locally": the gateway tells the household when to run
the appliances that can wait, so they use cheaper electricity without creating a new peak.

**Tariff** (`config/scheduling.json`; illustrative time-of-use prices):

| Band | Hours | Price |
|---|---|---|
| night | 23:00–07:00 | 0.70 RON/kWh |
| day | 07:00–17:00 | 1.10 RON/kWh |
| peak | 17:00–23:00 | 1.60 RON/kWh |

**Appliances that can wait** (same file): the washing machine (may start up to 12 h later), the dishwasher
(11 h) and the laptop charger (10 h), each with its energy per 15 minutes over one run. A test checks these
profiles against the emulated programs.

**Every hour, after the forecast** (`scheduler.py`), for each of them:
1. Is a run expected in the next 24 h? The forecast must hold at least 30 % of one run's energy; otherwise
   there is nothing to suggest.
2. When would it usually run? Where the forecast's energy over one run's duration is highest.
3. Every start from then until the allowed delay is priced. Starts that would push the expected household
   power over the **2,500 W limit** in any quarter-hour are left out. The expected power is the forecast of
   everything else plus the runs already suggested, which the scheduler remembers until they are over, also
   across hours. Otherwise the washing machine (moved at 18:00) and the dishwasher (moved at 21:00) would both
   be sent to 23:00 and make a new peak.
4. The cheapest allowed start, if it saves at least 0.01 RON, is published on `upstream/suggestions/<plug>`:
   `{"Time", "plug", "currency", "usual_start", "start", "cost_usual", "cost", "saving"}`, or `"start": null`.

**The simulated user** (`emulator/user.py`, `--accept P`): when a washing machine, dishwasher or laptop-charger
run is about to start and a suggestion for it is current (later than now, at most 12 h away), the user follows
it with probability *p*: the run starts at the suggested time instead, like pressing the delay-start button.
The emulator logs each decision. In docker compose the user follows 60 % of suggestions.

**Outcome** (`python -m scheduling.experiment`): the whole edge loop in one process (household, hourly
forecast with the TFLite model, scheduler, user), 4 weeks from 2027-01-04 (after the forecaster's training
data). The same household (same days, runs and trips) is replayed for every *p*:

| *p* (suggestions followed) | Cost | Saving | Energy at peak price | Highest 15-min power | Average daily highest | Runs moved |
|---|---|---|---|---|---|---|
| 0 | 107.65 RON | — | 41.9 kWh | 2,466 W | 1,341 W | 0 of 45 |
| 0.3 | 101.41 RON | 6.24 (−6 %) | 35.2 kWh | 2,589 W | 1,386 W | 17 of 46 |
| 0.6 | 97.52 RON | 10.13 (−9 %) | 31.0 kWh | 2,237 W | 1,424 W | 29 of 46 |
| 0.9 | 91.89 RON | 15.76 (−15 %) | 25.2 kWh | 2,237 W | 1,431 W | 39 of 45 |

What the numbers say:
- Following suggestions cuts the bill roughly in proportion to how often they are followed; for the three
  appliances that can wait, the cost falls by 40 % at *p* = 0.9 (39.76 -> 24.00 RON).
- The month's highest quarter-hour does not rise at *p* = 0.6 and 0.9 (it falls), thanks to the power limit.
  At *p* = 0.3 it rose once: the limit works on the forecast, which cannot foresee a random kettle boil.
- The average daily highest quarter-hour rises by up to 7 %, because moved heating runs gather in the cheap
  hours. A stricter limit would trade savings for flatter evenings.
- Energy stays the same (83.0 kWh), so the saving comes from timing, not from using less; at *p* = 0.9,
  0.4 kWh is missing, most likely a run moved past the end of the 4 weeks.
- 4 weeks are a short sample; `--weeks 8` (and other seeds) give firmer numbers for the report.

```powershell
.venv\Scripts\python -m scheduling.experiment            # about 40 s; writes scheduling/results.json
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
The plugs first backfill the last 8 days (so the gateway can forecast right away), then report every 10 s in real
time; the cloud gets one summary per plug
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
`edge/.env.example` to `edge/.env`. After editing a dashboard JSON in `cloud/grafana/dashboards/`, run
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
| `--accept 0.6` | chance that the simulated user follows a schedule suggestion from the gateway (needs `--mqtt`; default 0) |
| `--config FILE` | other plug setup (default `config/plugs.json`) |

| Gateway option | Meaning |
|---|---|
| `--mqtt HOST[:PORT]` | house broker (default `localhost:1883`) |
| `--window 60` | aggregation window in seconds |
| `--stats-interval 60` | how often to publish the traffic counters, in seconds |
| `--http-port 8000` | port of the REST API |
| `--model FILE` | TFLite forecasting model (default `forecasting/models/forecaster_int8.tflite`; `metadata.json` next to it) |
| `--history-file FILE` | keep the 15-minute history in this file across restarts (the container uses `/data/quarter_hours.json`) |

`config/plugs.json` lists the plugs. Appliance types: `fridge`, `washing_machine`, `dishwasher`, `kettle`,
`tv`, `pc`, `laptop_charger`, `phone_charger`, `air_fryer`, `constant` (`{"name": "heater", "appliance": "constant", "watts": 1000}`). Optional per plug: `"relay_on": false`.

## Metrics

`metrics.py` measures the running system (both stacks up), from `smart-energy/`:

```powershell
.venv\Scripts\python metrics.py 3      # measure for 3 minutes
```

Measured on a Windows laptop with Docker Desktop, 9 simulated plugs:

| Metric | Value |
|---|---|
| Latency, plug reading -> gateway -> bridge -> cloud broker | median 3.8 ms, 95th percentile 5.2 ms (27 summaries) |
| Forecast on the gateway, all 9 plugs (TFLite int8, LiteRT) | ~3.5 ms per hour |

| Container | Memory | CPU |
|---|---|---|
| edge: mosquitto (house broker) | 1.4 MiB | 0.03 % |
| edge: gateway (Python, FastAPI, LiteRT, model) | 161 MiB | 0.13 % |
| edge: emulator (the 9 simulated plugs) | 441 MiB | 0.04 % |
| cloud: mosquitto | 6.1 MiB | 0.02 % |
| cloud: telegraf | 31 MiB | 0.05 % |
| cloud: influxdb | 163 MiB | 0.17 % |
| cloud: grafana | 91 MiB | 0.83 % |

- The latency is that of the path itself. By design a reading reaches the cloud only inside its minute's
  summary, so its data arrives up to a minute later; the house sees every reading at once (REST API).
- The gateway fits easily on a Raspberry Pi (1 GB or more). The emulator stands in for nine separate plugs (on
  real hardware each runs on its own microcontroller), so its memory says nothing about a device.

## Test

```bash
python -m unittest -v
```

The test of the trained TFLite models needs LiteRT; without it (e.g. outside the `.venv`) it is skipped.
