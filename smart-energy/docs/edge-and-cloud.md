# Edge and cloud: configuration and containers (`edge/`, `cloud/`, Dockerfiles)

These parts contain no Python; they are configuration for ready-made programs: Mosquitto (MQTT broker),
Telegraf (moves MQTT messages into the database), InfluxDB (time-series database) and Grafana (dashboard).
Two Docker Compose projects keep the two places apart:

| Project | Folder | Stands for | Started with |
|---|---|---|---|
| `smart-energy-edge` | `edge/` | what runs in the house (Raspberry Pi) | `docker compose --profile simulator up -d --build` |
| `smart-energy-cloud` | `cloud/` | what runs on the server | `docker compose up -d` |

Start the cloud first; until it is reachable, the house broker queues everything for it.

---

## Container images (project root)

| File | What it is |
|---|---|
| `Dockerfile` | The **emulator** image: Python 3.13-slim + `requirements.txt` (paho-mqtt), `emulator/` and `config/`. Default command: publish to `mosquitto:1883`, start now, first backfill 24 h of history, then real time (`--speed 1`), no console output. |
| `gateway/Dockerfile` | The **gateway** image: Python 3.13-slim + `gateway/requirements.txt` (paho-mqtt, FastAPI, uvicorn) and `gateway/`. Default command: `--mqtt mosquitto:1883`. Its build context is the project root, so it can reuse `requirements.txt`. |
| `requirements.txt` | `paho-mqtt==2.1.0`, the only package the emulator needs, and only with `--mqtt`. |
| `.dockerignore` | Keeps `runs/`, `data/`, `cloud/`, `tests/` and caches out of image builds. |
| `.gitignore` | Keeps caches, run outputs, data files and the local `.env` files out of Git. |

---

## `edge/`: the house

### `edge/docker-compose.yml`

| Service | What it does |
|---|---|
| `mosquitto` | The **house broker** (`eclipse-mosquitto:2.0.20`). Host port 1884 (1883 is the cloud broker's). Its data volume `mosquitto-data` keeps queued messages across restarts. `extra_hosts: host.docker.internal:host-gateway` lets it reach the cloud broker on the same machine, also on Linux. Health check: can a client read `$SYS/broker/uptime`. |
| `gateway` | Built from `gateway/Dockerfile`. REST API on host port 8000. `TZ` (default `Europe/Bucharest`) makes times without UTC offset in REST queries local to the house. Starts after the broker is healthy; it is healthy itself once `/tmp/gateway-ready` exists, i.e. once it is subscribed. |
| `emulator` | Built from the root `Dockerfile`; only with `--profile simulator`, so on a real Pi (with real plugs) it is simply not started. Starts only after the gateway is healthy, so the gateway does not miss the start of the backfill. `TZ` is the household's time zone. (The comment at the top of the file still says "5 simulated plugs"; there are 9.) |

All services restart automatically (`restart: unless-stopped`).

### `edge/mosquitto/mosquitto.conf`: house broker and bridge

| Setting | Meaning |
|---|---|
| `listener 1883`, `allow_anonymous true` | Plain MQTT without accounts, for now (TLS and accounts are milestone M5). |
| `persistence true`, `persistence_location` | Queued messages are written to disk. |
| `max_queued_messages 200000` | **Store and forward**: up to 200,000 messages for the cloud are kept while the link is down. |
| `log_type error / warning / notice` | What the broker logs. |
| `connection cloud` | Starts the **bridge**: the house's single outgoing connection to the cloud broker. |
| `address host.docker.internal:1883` | Where the cloud broker is (on a real Pi: the server's address). |
| `remote_clientid edge-house1` | The house's identity at the cloud broker. |
| `cleansession false` | Persistent session: messages for the house are kept by the cloud broker too while the bridge is down. |
| `restart_timeout 2 30` | Reconnect after 2 s, backing off to 30 s. |
| `notifications true`, `notification_topic home/house1/gateway/status` | The bridge publishes `1` on this topic while connected; its last will publishes `0` when the connection drops. The cloud sees whether the house is online. |
| `topic # out 1 upstream/ home/house1/` | Everything the gateway publishes under `upstream/` goes to the cloud as `home/house1/...` (QoS 1). The plugs' raw `tele/...` traffic stays in the house. |
| `topic plugs/+/power/set in 1 downstream/ home/house1/` | Commands from the cloud (`home/house1/plugs/<plug>/power/set`) come in as `downstream/plugs/<plug>/power/set`, where the gateway checks them. |

### `edge/.env.example`

`TZ=Europe/Bucharest`: the household's time zone. Copy to `edge/.env` to change it.

---

## `cloud/`: the server

### `cloud/docker-compose.yml`

| Service | What it does |
|---|---|
| `mosquitto` | The **cloud broker** (port 1883): the houses' bridges connect here; Telegraf subscribes. Data volume for queued messages; same health check as the house broker. |
| `influxdb` | **InfluxDB 2.7** (port 8086). On first start (`DOCKER_INFLUXDB_INIT_MODE: setup`) it creates the user, the organization `smart-energy`, the bucket `energy` with 30-day retention and the API token. Data and config are in volumes. Health check: `influx ping`. |
| `telegraf` | **Telegraf 1.33** with `telegraf/telegraf.conf`. Starts after the broker and InfluxDB are healthy; gets the token, organization and bucket from the environment. |
| `grafana` | **Grafana 11.5** (port 3000). Anonymous visitors may view (`Viewer`); the admin password comes from `GRAFANA_PASSWORD`. The smart-energy dashboard is the home page. Data source and dashboard are provisioned from files, so nothing has to be clicked together. |

Every value has a development default in the file; `cloud/.env` overrides them.

### `cloud/.env.example`

Template for `cloud/.env`: InfluxDB user, password, organization, bucket, retention and token, and the Grafana
admin password. The dashboard's queries use the bucket name `energy`; renaming the bucket means changing them.

### `cloud/mosquitto/mosquitto.conf`

| Setting | Meaning |
|---|---|
| `listener 1883`, `allow_anonymous true` | Plain MQTT for now (M5 replaces this with TLS on 8883 and per-site certificates). |
| `persistence true` | Queued messages survive a broker restart. |
| `max_queued_messages 200000` | Messages kept for Telegraf (persistent sessions) while it restarts. |
| `max_inflight_messages 1000` | How many messages a client may have unacknowledged. Telegraf acknowledges a message only after writing it to InfluxDB (every 5 s flush); with Mosquitto's default of 20, ingest would be limited to a few messages per second. |

### `cloud/telegraf/telegraf.conf`: MQTT -> InfluxDB

No ingest code was written; this file only maps topics and JSON fields to database measurements and fields.

`[agent]`: collect every 10 s, write every 5 s in batches of up to 5,000, buffer up to 500,000 metrics (enough
for a 24 h backfill burst), no host name tag. `[[outputs.influxdb_v2]]`: where to write (InfluxDB URL, token,
organization and bucket from the environment).

Five `[[inputs.mqtt_consumer]]` blocks, one per kind of topic. Each uses **QoS 1 with a persistent session**
and a fixed `client_id`, so the broker keeps messages while Telegraf is down. `topic_parsing` turns parts of
the topic into tags (`site`, `plug`).

| Topic | Measurement | Fields | How it is parsed |
|---|---|---|---|
| `home/+/plugs/+/energy` | `energy` | `power`, `power_max`, `voltage`, `current`, `factor`, `today`, `yesterday`, `total` (floats) | JSON (`json_v2`); timestamp from `Time` |
| `home/+/plugs/+/relay` | `relay` | `on` (integer 1/0) | JSON; timestamp from `Time` |
| `home/+/plugs/+/status` | `availability` | `online` (1/0) | plain text `online`/`offline`, converted by `[[processors.enum]]` |
| `home/+/gateway/stats` | `gateway` | `messages_in`, `bytes_in`, `messages_out`, `bytes_out`, `dropped` (integers) | JSON; timestamp from `Time` |
| `home/+/gateway/status` | `gateway_status` | `online` (1/0) | plain integer, field renamed from `value` by `[[processors.rename]]` |

The `Time` values carry their UTC offset, so the containers' own time zone does not matter.

### `cloud/grafana/provisioning/`

| File | What it does |
|---|---|
| `datasources/influxdb.yml` | Creates the InfluxDB data source (uid `influxdb`, Flux query language, organization, bucket and token from the environment) and makes it the default. |
| `dashboards/dashboards.yml` | Loads every dashboard JSON from `/etc/grafana/dashboards` (mounted from `cloud/grafana/dashboards/`). |

### `cloud/grafana/dashboards/smart-energy.json`: the dashboard

Dashboard `smart-energy`, last 24 h, refreshed every 10 s. Each panel is one Flux query on the bucket `energy`:

| Panel | Query in words |
|---|---|
| Household power now | last `power` of every plug in the past 5 min, summed |
| Energy today | last `today` counter of every plug since midnight, summed (kWh) |
| Plugs online | last `availability.online` of every plug, summed |
| Edge gateway | last `gateway_status.online`, shown as ONLINE / OFFLINE |
| Power per plug (stacked) | `power` per plug, averaged per pixel interval, stacked |
| Relay state | `relay.on` per plug as an on/off timeline |
| Energy today per plug | last `today` counter per plug, as bars |
| Daily energy per plug (last 7 days) | the highest `today` value of each day per plug (= that day's total), in the household's time zone |
| Grid voltage | `voltage` per plug (zero readings left out) |
| Edge -> cloud traffic | `bytes_in` (from the plugs) and `bytes_out` (to the cloud) of the gateway over time |
| Traffic reduction at the edge | total `bytes_in` / total `bytes_out` in the time range (how many times less data reaches the cloud) |
| Latest readings | table: the last power, voltage, current, power factor and energy counters of every plug |

After changing the JSON file, restart Grafana (`docker compose restart grafana` in `cloud/`).
