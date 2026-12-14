# Code documentation

What every file in `smart-energy/` is for and what each class and function does. For how to run the system,
see the [project README](../README.md); for the plan, [MILESTONES.md](../../MILESTONES.md).

| Document | Component | Runs where |
|---|---|---|
| [emulator.md](emulator.md) | `emulator/`, `config/plugs.json`: the simulated smart plugs | in the house (one ESP32-class plug per appliance) |
| [gateway.md](gateway.md) | `gateway/`: checks, aggregates and translates the plugs' messages; REST API | in the house (Raspberry Pi) |
| [edge-and-cloud.md](edge-and-cloud.md) | `edge/` and `cloud/`: brokers, bridge, Telegraf, InfluxDB, Grafana; Dockerfiles | house (edge) and server (cloud) |
| [tests.md](tests.md) | `tests/`: what each test proves | developer machine |

## How the parts fit together

```
 emulator/ (9 plugs)        edge/ + gateway/ (house)                         cloud/ (server)
 appliance -> metering  ->  house broker -> gateway -> house broker -> bridge -> cloud broker -> Telegraf
 chip -> firmware           tele/...       checks,     upstream/...                home/house1/...      |
 (node.py)                                 per minute                                                InfluxDB
      ^                                                                                                 |
      +--------- cmnd/<plug>/POWER <-- gateway checks <-- downstream/... <-- home/house1/.../power/set  Grafana
```

1. **Perception (emulator):** each plug computes what its appliance draws (`profiles.py`), measures it like a
   real metering chip (`sensor.py`), counts energy and every 10 s publishes Tasmota-format MQTT messages
   (`node.py`, `sinks.py`).
2. **Network:** MQTT. The plugs only talk to the house broker.
3. **Edge (gateway):** drops bad readings, turns six 10-second readings into one summary per minute, sends the
   relay state only on change, translates topics, checks commands coming from the cloud (`processing.py`),
   and answers REST requests in the house (`api.py`). The house broker's bridge carries the gateway's
   messages to the cloud and queues them while the cloud is unreachable.
4. **Application (cloud):** Telegraf writes the MQTT messages into InfluxDB; Grafana shows them.

## Reading order

For someone new to the code: `emulator/profiles.py` -> `sensor.py` -> `gpio.py` -> `node.py` ->
`simulation.py` -> `sinks.py` -> `config.py` -> `emulator/__main__.py`, then `gateway/processing.py` ->
`api.py` -> `gateway/__main__.py`, then the configuration files.

## Conventions used in the code

- **Time.** Simulated time is a naive local `datetime`; messages carry local time with its UTC offset
  (`2026-11-16T07:00:10+02:00`), as Tasmota does with SetOption52. The gateway and the cloud work with these
  offset-aware times.
- **Randomness** is always seeded (`random.Random("<seed>:<name>:...")`), so the same config replays the same
  household, and each appliance or chip has its own independent random stream.
- **Units.** Power in W, energy counters in kWh (as Tasmota), voltage in V, current in A.
