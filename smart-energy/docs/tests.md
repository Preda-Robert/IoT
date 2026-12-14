# Tests (`tests/`)

Run from `smart-energy/`:

```bash
python -m unittest -v
```

Only the standard library's `unittest` is used. The gateway tests need the gateway's packages
(`pip install -r gateway/requirements.txt`). No broker or Docker is needed: `processing.py` is tested
without MQTT, and the REST API is tested against a real HTTP server started inside the test.

| File | What it covers |
|---|---|
| `test_profiles.py` | appliance models (`emulator/profiles.py`) |
| `test_sensor_gpio.py` | metering chip and GPIO (`sensor.py`, `gpio.py`) |
| `test_node.py` | plug firmware, simulation clock, sinks (`node.py`, `simulation.py`, `sinks.py`) |
| `test_config.py` | config loading (`config.py`, `config/plugs.json`) |
| `test_command_line.py` | command-line parsing (`emulator/__main__.py`) |
| `test_gateway.py` | gateway logic (`gateway/processing.py`) |
| `test_gateway_api.py` | REST API over HTTP (`gateway/api.py`) |
| `__init__.py` | makes `tests` a package, so the gateway API tests can reuse helpers from `test_gateway.py` |

## `test_profiles.py`

| Test | Proves |
|---|---|
| `test_same_seed_replays_same_day` | two appliances with the same seed produce the same day |
| `test_fridge_daily_energy_is_realistic` | a fridge uses 0.4–1.5 kWh a day |
| `test_kettle_boils_at_full_power` | the kettle reaches more than 2 kW during a day |
| `test_washing_machine_runs_more_on_weekends` | over 20 weeks there are more runs per weekend day than per weekday |
| `test_heater_phase_is_resistive` | the washing machine's heating phase draws > 1.5 kW at power factor 1.0 |
| `test_new_devices_daily_energy_is_realistic` | PC, laptop charger, phone charger and air fryer stay within realistic daily energy ranges over a week |
| `test_air_fryer_thermostat_switches_the_element` | during a run the air fryer's element switches on and off at least 20 times |
| `test_unknown_appliance_is_rejected` | an unknown appliance kind raises `ValueError` |

## `test_sensor_gpio.py`

| Test | Proves |
|---|---|
| `test_measured_power_is_close_to_true_power` | the chip measures 1 kW within its calibration error |
| `test_no_load_reads_zero` | no load: zero power and current, but a plausible voltage |
| `test_tiny_load_falls_in_dead_band` | a load below 0.5 W reads as zero |
| `test_electrical_quantities_are_consistent` | apparent power = voltage × current, active = apparent × power factor |
| `test_relay_drives_its_pin` | the relay is active high |
| `test_active_low_led_inverts_the_level` | the LED lights when its pin is LOW |

## `test_node.py`

Uses `make_node()`, a plug with a constant 1 kW load and a chip without calibration error, and
`RecordingSink`, a sink that collects the messages it receives.

| Test | Proves |
|---|---|
| `test_one_hour_at_1kw_is_1kwh` | the energy counter integrates correctly |
| `test_relay_off_draws_nothing` | with the relay off, no power and no energy are measured |
| `test_reports_once_per_telemetry_period` | one reading per 10 s telemetry period |
| `test_power_commands` | `OFF`, `OFF`, `TOGGLE` leave the relay on and produce exactly two `stat/<plug>/POWER` messages (`OFF`, `ON`): repeating a state sends nothing |
| `test_unknown_plug_or_command_is_rejected` | `Simulation.submit_power` refuses unknown plugs and values |
| `test_midnight_rolls_today_into_yesterday` | at midnight Today becomes Yesterday |
| `test_sensor_payload_has_tasmota_shape` | the SENSOR payload has Tasmota's fields and a time with UTC offset |
| `test_state_payload_reports_relay` | the STATE payload carries the relay state |
| `test_tasmota_power_payloads` | `" off\n"` (lower case, surrounding spaces) switches off and `2` toggles; anything else is refused |
| `test_sink_added_after_construction_receives_messages` | a sink added to the simulation's list later (as the MQTT sink is) still receives messages; guards against an earlier bug |

## `test_config.py`

| Test | Proves |
|---|---|
| `test_default_config_builds_all_plugs` | `config/plugs.json` builds the nine plugs, in order |
| `test_plug_names_must_be_topic_safe_and_unique` | names with `/` and duplicate names are refused |

## `test_command_line.py`

| Test | Proves |
|---|---|
| `test_durations` | `90`, `90m`, `1.5h`, `2d` are parsed; nonsense is refused |
| `test_broker_addresses` | `localhost` -> port 1883, `mosquitto:8883` -> port 8883; bad addresses are refused |
| `test_start_times` | `now` and ISO times are accepted; nonsense is refused |

## `test_gateway.py`

Helpers: `sensor_payload(time, power, voltage, today)` and `state_payload(time, relay_on)` build Tasmota
messages; times are at UTC+02:00.

| Test | Proves |
|---|---|
| `test_summary_is_published_when_the_next_window_starts` | a minute's summary comes out when the next minute's first reading arrives, with mean and max power |
| `test_counters_come_from_the_last_reading_of_the_window` | the energy counters are the window's last values, not averages |
| `test_accepts_a_normal_reading` | a normal reading passes `check_reading` |
| `test_rejects_out_of_range_values` | power above 3680 W or below 0, and voltage 0, are refused |
| `test_rejects_duplicates_and_old_readings` | a reading not newer than the previous one is refused |
| `test_parse_rejects_malformed_payloads` | broken JSON, missing fields and times without UTC offset are refused |
| `test_six_readings_become_one_energy_summary` | six 10-second readings give one `upstream/plugs/<plug>/energy` message |
| `test_bad_readings_are_dropped_and_counted` | duplicates, out-of-range and garbage readings are counted as dropped and logged |
| `test_relay_is_published_on_change_only` | the relay state goes up only when it changes, retained |
| `test_relay_is_repeated_with_every_energy_summary` | the relay state accompanies each minute summary |
| `test_last_will_is_translated_and_retained` | `Offline` becomes a retained `offline` on `upstream/plugs/<plug>/status` |
| `test_commands_for_known_plugs_are_forwarded` | `off` for a known plug becomes `cmnd/<plug>/POWER` `OFF` |
| `test_invalid_commands_are_refused` | unknown values and unknown plugs are refused and logged |
| `test_history_keeps_only_the_last_24_hours` | the REST history keeps 24 h of summaries |
| `test_stats_show_the_traffic_reduction` | 12 readings in, 1 summary out; bytes in > 5 × bytes out; counters reset after `take()` |

## `test_gateway_api.py`

Starts the real REST app on a free local port (uvicorn in a background thread) with a gateway that has received
three minutes of kettle readings, and calls it over HTTP with `urllib` (bypassing any proxy).

| Test | Proves |
|---|---|
| `test_list_plugs` | `GET /plugs` lists the kettle with online, relay and last-seen time |
| `test_latest_reading` | `GET /plugs/kettle/latest` returns the last reading and relay state |
| `test_unknown_plug_is_404` | unknown plugs give 404 on `/latest` and `/history` |
| `test_history_returns_the_finished_minutes` | `/history` returns the two finished minutes |
| `test_history_time_range` | `from` / `to` filter correctly, with `Z` and with `+02:00` |
| `test_power_command_is_published` | `POST /plugs/kettle/power {"state": "off"}` answers 202 and publishes `cmnd/kettle/POWER OFF` |
| `test_bad_power_commands_are_refused` | invalid value -> 400, unknown plug -> 404, missing field -> 422; nothing is published |
