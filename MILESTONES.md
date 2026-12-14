# Smart Home Energy Optimization Assistant — Milestone Plan

Project 2.10 of *Practical IoT & Edge AI Projects* (2026–2027), built entirely with
**simulated devices**: no physical hardware is used anywhere in the chain.

```
Simulated smart plugs ──MQTT──► Mosquitto ──► Edge gateway (Python)
 (metering chip, relay,                         ingest → clean → resample
  LED per plug)                                 forecast → schedule → commands
                                                         │
                                       InfluxDB ◄────────┘──► Node-RED dashboard
```

| Week  | Lab topic                         | Milestone | Outcome                                             |
|-------|-----------------------------------|-----------|-----------------------------------------------------|
| 3     | Toolchains                        | —         | Team formed, topic chosen, repo + tooling ready     |
| 4     | Sensor acquisition, GPIO          | **M0**    | Proposal submitted                                  |
| 5     | Sensor acquisition, GPIO          | **M1**    | Simulated smart plug sensor node                    |
| 6–7   | MQTT and REST                     | **M2**    | Telemetry reaches the edge gateway via MQTT         |
| 8–9   | Edge processing, micro-pipelines  | **M3**    | Edge processing pipeline + first dashboard          |
| 10–11 | TinyML / TFLite inference         | **M4**    | Edge forecasting + schedule suggestions             |
| 12    | Security                          | **M5**    | TLS, per-device identity, ACLs                      |
| 13–14 | Final work                        | Final     | Experiments, report, presentation, demo             |

Team roles (4 people) used below:

- **A** — devices: plug emulator, household/user simulation, datasets
- **B** — AI: forecasting models, model compression, edge inference
- **C** — optimization: scheduler, tariffs, experiments and evaluation
- **D** — platform: broker, storage, dashboard, Docker, security, report integration

---

## M0 — Proposal (week 4)

**Goal:** get approval for project 2.10 with a fully simulated device layer.

Tasks
- Write the half-page proposal: problem, device → edge → dashboard chain, stack,
  and why simulation is used (and what it does / does not prove).
- Ask the instructor explicitly to confirm that simulated plugs are acceptable.
- Create the Git repository, agree on Python version, code style and branching.
- Pick the dataset: **REFIT** (20 UK houses, ~9 appliances each, ~8 s sampling) as the
  primary source, UK-DALE as backup.

Done when
- Proposal approved; instructor's answer on simulation is in writing.
- Repo exists with a README and the team can all run `python -m unittest`.

---

## M1 — Sensor node (week 5) ✅ implemented

**Goal:** a simulated smart plug that behaves like Tasmota firmware on a Sonoff/POW-class plug:
acquires power measurements and drives its GPIO.

Implemented in [`smart-energy/emulator`](smart-energy/emulator):

| Concern            | Implementation                                                                 |
|--------------------|--------------------------------------------------------------------------------|
| Load ground truth  | Synthetic appliance models (fridge, washing machine, dishwasher, kettle, TV, PC, laptop charger, phone charger, air fryer) seeded per day, with weekday/weekend habits |
| Sensor acquisition | BL0937/HLW8012-style metering chip model: grid voltage drift, per-device gain error, noise, dead band, current, power factor |
| GPIO               | Sonoff pinout: relay on GPIO12, status LED on GPIO13 (active low) |
| Firmware loop      | 1 s sampling, 10 s telemetry period with time-weighted averages, energy counters (Today / Yesterday / Total) with midnight rollover |
| Output             | Tasmota-format `tele/<plug>/SENSOR`, `tele/<plug>/STATE` and `stat/<plug>/POWER` messages, to MQTT, the console and/or a CSV file (CSV also holds ground truth for accuracy analysis) |
| Control            | Tasmota `cmnd/<plug>/POWER` (`ON` / `OFF` / `TOGGLE`) over MQTT |
| Time               | Simulated clock with speed factor (e.g. 1 day in 12 minutes at 120×) |

Done when
- `python -m emulator` runs 9 plugs and writes telemetry; `python -m unittest` passes.
- Relay off → 0 W and no energy counted; a POWER command switches the relay and emits a state message.

To use recorded REFIT data later (M3/M4), add a second appliance type in `profiles.py` that replays
one power column of a REFIT CSV; the rest of the node does not change.

Evidence for the report: plot of one simulated day per appliance; table of measured vs
true daily energy per plug (the CLI prints it at the end of every run).

---

## M2 — Data reaches the gateway via MQTT (weeks 6–7)

**Goal:** plugs publish over MQTT; the edge gateway receives, stores and exposes the data.

Tasks
- **D:** `docker-compose.yml` with Mosquitto 2.x, InfluxDB 2.7, Node-RED 4.x
  (pinned image tags). Persistent volumes, health checks.
- **A:** add an `MqttSink` to the emulator (`paho-mqtt` 2.x): publish `tele/<plug>/SENSOR`
  (QoS 0), `stat/<plug>/POWER` (QoS 1, retained), LWT `tele/<plug>/LWT` = `Offline`;
  subscribe to `cmnd/<plug>/POWER` so the relay is remotely controllable.
  Run each plug as its own MQTT client (own client id) inside one emulator container.
- **D:** edge gateway service `edge/ingest`: subscribes to `tele/+/SENSOR`, validates the
  JSON schema, writes to InfluxDB (measurement `plug_power`, tag `plug`).
- **C:** REST API on the gateway (FastAPI): `GET /plugs`, `GET /plugs/{id}/latest`,
  `GET /plugs/{id}/history?from=&to=`, `POST /plugs/{id}/power` (publishes the MQTT command).
- **B:** download script for REFIT; pick 3–5 houses; exploratory notebook
  (daily/weekly patterns, which appliances are shiftable).
- Latency instrumentation: the emulator puts its wall-clock send time in each payload;
  the gateway logs receive time.

Done when
- `docker compose up` starts everything; telemetry from all plugs is visible in InfluxDB.
- A REST call switches a plug off and the change appears in telemetry.
- Measured: end-to-end latency (median / p95) and message rate at 5, 20 and 50 plugs.

**Status — MQTT path device → edge → cloud implemented** in [`smart-energy`](smart-energy) (see its README):
- Emulator publishes over MQTT (`--mqtt`): `tele/<plug>/SENSOR`, `tele/<plug>/STATE`, `stat/<plug>/POWER`
  (retained), `tele/<plug>/LWT`, one MQTT client per plug; obeys `cmnd/<plug>/POWER`.
- **Edge** (`smart-energy/edge`, `smart-energy/gateway`): house Mosquitto + Python gateway.
  The gateway validates readings (schema, 0–3680 W, 180–260 V, duplicates), aggregates 10 s → 1 min,
  translates Tasmota topics to `upstream/plugs/<plug>/{energy,relay,status}`, checks cloud commands
  (known plug, ON/OFF/TOGGLE only) and publishes its traffic counters. A Mosquitto **bridge** (QoS 1,
  persistent session) carries `upstream/#` to the cloud as `home/house1/#` and stores-and-forwards during
  outages; bridge notifications report the gateway online/offline.
- **Cloud** (`smart-energy/cloud`): Mosquitto → **Telegraf** (instead of a hand-written ingest service,
  QoS 1 persistent sessions) → InfluxDB → **Grafana** dashboard (live power, relay states, energy per plug,
  daily energy, voltage, gateway status, edge → cloud traffic, latest readings), all provisioned from files.
- Verified: 24 h backfill arrives complete (1440 one-minute rows per plug, no gap); a 90 s cloud outage
  leaves no gap; a cloud command switches the kettle and an invalid one is refused at the edge;
  the edge cuts upstream bytes about 5×.
- **REST API** on the gateway (FastAPI, `smart-energy/gateway/api.py`, port 8000): `GET /plugs`,
  `GET /plugs/{id}/latest`, `GET /plugs/{id}/history?from=&to=` (per-minute, last 24 h in memory),
  `POST /plugs/{id}/power`. Verified: a REST call switches the kettle off and `/latest` shows relay off
  and 0 W in the next telemetry; invalid commands get 400, unknown plugs 404. 51 unit tests.
- Still open: latency instrumentation and the 5/20/50-plug message-rate measurement.

---

## M3 — Edge processing pipeline (weeks 8–9)

**Goal:** turn raw telemetry into clean, compact data at the edge, before storage/cloud.

Pipeline stages (`edge/pipeline`)
1. **Validation:** schema check, range check (0–3.6 kW per plug, 200–250 V), drop duplicates.
2. **Outlier handling:** Hampel filter (rolling median ± k·MAD) on power.
3. **Gap handling:** mark gaps > 2 telemetry periods; short gaps forward-filled, long ones left empty.
4. **Resampling:** 10 s → 1 min (live view) and 15 min (forecasting input), energy-preserving.
5. **Event detection:** appliance ON/OFF events and run durations (threshold + hysteresis),
   which become the "runs" the scheduler later moves.
6. **Downsampling for upstream:** only 15-min aggregates + events leave the edge.

Head start from M2: stage 1 (validation) and the 1-minute resampling already run in `smart-energy/gateway`,
and the gateway already reports bytes in vs. bytes out, so the bandwidth measurement only needs reading off.

Tasks
- **D:** Node-RED Dashboard 2.0 (`@flowfuse/node-red-dashboard`): live power per plug,
  daily energy, relay buttons. Export `flows.json` into the repo.
- **A:** inject faults into the emulator (spikes, dropouts, a stuck sensor) with ground truth,
  so pipeline accuracy can be measured.
- **C:** tariff model (time-of-use: night / day / peak) as a config file; daily cost per plug.
- **B:** build the forecasting dataset (15-min series, train/validation/test split by time).

Done when
- Pipeline runs continuously on the gateway; dashboard shows cleaned data.
- Measured: outlier detection precision/recall on injected faults; bandwidth reduction
  (bytes/day raw vs. upstream); pipeline processing latency per message.

---

## M4 — Edge inference (weeks 10–11)

**Goal:** forecast usage and suggest schedules locally on the gateway.

Forecasting (**B**)
- Baselines: "same time yesterday", "same time last week".
- Models: SARIMA (`statsmodels`), Prophet, small LSTM (Keras) on 15-min data, horizon 24 h.
- Convert the LSTM to **TFLite** (float32 and int8 post-training quantization) and run it with
  the TFLite interpreter in the edge container (limited to 1 CPU / 1 GB to mimic a Raspberry Pi 4).
- "Justified alternative": Prophet/SARIMA cannot run as TFLite — compare them anyway and argue
  which model is the best edge trade-off (accuracy vs. size vs. latency vs. RAM).

**Status — forecasting in progress** on branch `AI` in [`smart-energy/forecasting`](smart-energy/forecasting)
(see its README section). Data: the simulated household instead of REFIT.
- The emulator's household now has memory across days (laundry basket, dishwasher filling up, trips away), so
  yesterday says something about tomorrow; before, every day was drawn independently and no model could beat
  the average day.
- Done: 2 years of 15-minute data with a time split; baselines (same time yesterday / last week, typical day);
  LSTM (32 units, input = last 24 h in detail + daily totals of the last 7 days, output = next 24 h, one model
  for all plugs, exponential output with Poisson loss); TFLite float32 (51 KB) and int8-weights (24 KB),
  run with LiteRT at ~0.4 ms per plug.
- Result on 8 test weeks: the LSTM cuts the daily energy error of the washing machine by 26 % and of the
  dishwasher by 16 % against the typical day, equals it for habit-only appliances, and gains little per
  quarter-hour (the hour of a run stays uncertain). Full int8 quantization of the LSTM fails in TF 2.22.
- Runs on the gateway: it keeps 8 days of 15-minute energy per plug (saved across restarts), forecasts all plugs
  every hour with the int8 model (~3.4 ms for 9 plugs), publishes `upstream/forecast` (bridged to the cloud) and
  serves `GET /forecast`. The emulator backfills 8 days so a fresh stack forecasts right away.
- Scheduling (`smart-energy/scheduling`, gateway `suggestions.py`): time-of-use tariff (night / day / peak) and
  appliances that can wait (washing machine, dishwasher, laptop charger) in `config/scheduling.json`. After every
  forecast the gateway suggests the cheapest start within each appliance's allowed delay, keeping the expected
  household power under 2,500 W and counting runs it already moved; published on `upstream/suggestions/<plug>`
  and `GET /suggestions`.
- User simulation (`emulator/user.py`, `--accept p`): the household follows a suggestion with probability p and
  the run really moves. Offline experiment (`python -m scheduling.experiment`, 4 weeks, same household for
  every p): cost -6 % / -9 % / -15 % for p = 0.3 / 0.6 / 0.9 (shiftable appliances -40 % at p = 0.9), the month's
  highest quarter-hour does not rise at p >= 0.6, the average daily highest rises up to 7 %.
- Dashboard: Telegraf stores the forecast (latest and day-ahead) and the suggestions; a second Grafana dashboard,
  "Forecast & suggestions" (yesterday to tomorrow), shows actual vs. forecast, the forecast per plug and the
  current suggestions with their saving.
- Open: SARIMA / Prophet comparison, RAM and latency in a 1 CPU / 1 GB container, longer experiment runs for the
  report.

Scheduling (**C**)
- Shiftable loads: washing machine, dishwasher (optionally EV charger / water heater).
- Greedy scheduler first: move each predicted run into the cheapest feasible window
  (respecting user comfort windows, e.g. "finish before 07:00"); optionally a MILP with `PuLP`.
- Peak shaving: avoid forecast household peaks above a power limit.
- Suggestions published on MQTT (`edge/suggestions`) and shown on the dashboard; optional
  automatic mode sends `cmnd/<plug>/POWER`.

User simulation (**A**)
- Simulated user accepts each suggestion with probability *p* (0.3 / 0.6 / 0.9).

Done when
- Dashboard shows forecast vs. actual and today's suggestions with estimated savings.
- Measured: MAE / RMSE / MAPE per model vs. baselines; model size; inference latency and
  RAM on the limited edge container; cost and peak reduction vs. no suggestions for each *p*.

---

## M5 — Secured communication (week 12)

**Goal:** authenticated, encrypted device ↔ edge communication with per-device identity.

Tasks (**D**, with **A** for the emulator side)
- Private CA with `openssl`: CA cert, broker server cert, one client cert per plug
  (CN = plug id) — device identity = X.509 certificate.
- Mosquitto: listener 8883 with TLS 1.2+, `require_certificate true`,
  `use_identity_as_username true`, `allow_anonymous false`; plain 1883 disabled.
- ACLs: each plug may only publish `tele/<own id>/#`, `stat/<own id>/#` and subscribe
  `cmnd/<own id>/#`; the gateway has its own certificate and wider rights.
- REST API behind HTTPS with an API token; Node-RED admin protected with a password.
- Secrets kept out of Git (`.env`, generated certs in an ignored folder, script to regenerate).

Done when
- Negative tests pass: no cert → rejected; plug A cannot publish as plug B; plain-text port closed.
- Measured: TLS handshake time, latency and CPU overhead vs. M2 numbers.

---

## Final (weeks 13–14) — demo, report, presentation

- **Experiments:** run 4 simulated weeks per configuration (houses × acceptance rate × tariff);
  collect all tables and plots with one script.
- **Report (5–7 pages):** Introduction, System Architecture, Edge/AI Methodology,
  Implementation, Dataset/Measurements, Experiments and Results, Conclusion, References.
  State clearly what simulation proves and what it does not (e.g. real power draw of the edge device).
- **Presentation (5–7 min):** problem → architecture → live demo (plug toggled from dashboard,
  forecast, accepted suggestion) → results → limitations. Record the demo with OBS as a backup.
- **Reproducibility:** README with exact versions, `docker compose up`, one command per experiment.

## Risks

| Risk                                          | Mitigation                                               |
|-----------------------------------------------|----------------------------------------------------------|
| Instructor rejects simulated devices          | Ask at M0; fallback: port the node to ESP32 on Wokwi (PlatformIO) using the same topics |
| REFIT too large / slow to load                | Pre-convert chosen houses to Parquet / 1-min CSV once     |
| LSTM no better than baselines                 | Report it honestly; the comparison itself is a result     |
| Integration left to the end                   | Every milestone ends with a working `docker compose up`  |
