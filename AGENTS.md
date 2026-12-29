# Repository Guidelines

This file provides guidance to AI coding agents working with code in this repository. It is the canonical instruction file for this directory.

Python scripts that poll IoT sensors and publish JSON to MQTT (with `retain=True`). Data stored in SQLite for delta calculations.

## Project Structure & Module Organization

- `get_awair.py`, `get_aqi.py`: one-shot collectors for Awair and PurpleAir.
- `get_pool.py`, `get_pollen.py`: one-shot collectors for pool and pollen data.
- `get_water.py`: one-shot collector for SJ Water usage (runs on the kitchen Pi).
- `rainforest_loop.py`: continuous collector for the Rainforest EAGLE-3.
- `weather.pl`: one-shot NWS forecast/warnings fetcher.
- `awair.sql`, `purple_air.sql`, `rainforest.sql`: SQLite schemas.
- `sensor.conf`: runtime config (not tracked — note: NOT `sensors.conf`).

## Schedules

| Script | Type | Schedule |
|--------|------|----------|
| `get_awair.py` | One-shot | cron */10m |
| `get_aqi.py` | One-shot | cron */10m |
| `get_pool.py` | One-shot | cron */5m |
| `get_pollen.py` | One-shot | cron 0 * * * * (hourly) |
| `get_water.py` | One-shot | cron 0 */4 * * * (every 4h) |
| `weather.pl` | One-shot | cron 1 * * * * (full run) and 6-59/5 * * * * (`--exclude-forecast`) |
| `rainforest_loop.py` | Continuous | systemd service |

## Build, Test, and Development Commands

- Run collectors directly: `python3 get_awair.py` or `python3 get_aqi.py <station_id>`.
- Run continuous loop: `python3 rainforest_loop.py`.
- Use `--nosave` and/or `--nomqtt` to test without side effects (supported by sensor scripts).

## Configuration (`sensor.conf`, gitignored)

```ini
[ALL]
base_dir = <dir>
db_file = %(base_dir)s/sensors.db
mqtt_host = <ip>

[AWAIR]
auth_token_api = <token>
location = <optional filter>

[POLLEN]
api_key = <google pollen api key>
latitude = <lat>
longitude = <lon>
heartbeat_url = <uptime kuma push url>

[RAINFOREST]
username = <Eagle Cloud ID>
password = <Eagle Install Code>
hardware_address = <from device_list>
eagle_ip = <local IP>

[SJWATER]
username = <sjwaterhub.com email>
password = <password — literal % is fine, read with get(..., raw=True), no %% escaping>
account_number = <account number from sjwaterhub.com>
heartbeat_url = <uptime kuma push url>
```

## Coding Style & Naming Conventions

- Python 3, 4-space indentation, snake_case for functions and modules.
- MQTT payloads are JSON published with `retain=True`; keep topic names stable and documented.
- Each script uses file locks in `/tmp/{name}.exists` to prevent multi-instance runs.

## MQTT Topics

| Topic | Purpose |
| --- | --- |
| `awair/{physical_location}/{location}/sensor` | Awair readings (temp, co2, humid, voc, dust, aqi) and hourly deltas. |
| `purpleair/sensor` | Current AQI values (EPA + LRAPA). |
| `purpleair/last_hour` | AQI delta (legacy, kept for compat). |
| `pool/sensor` | Pool status and temperature from Home Assistant (pool_temp, pool_pump, pool_heater, spa_heater, pool_light). |
| `pollen/sensor` | Tree/grass/weed pollen forecast from Google Pollen API (index, desc, in-season flags). |
| `rainforest/load` | Instantaneous kW demand (every 3s). |
| `rainforest/hourly` | 60-minute average kW (every 5min). |
| `rainforest/24h_compare` | Current vs 24h-ago (every 5min). |
| `rainforest/daily` | Daily kWh total (every 5min). |
| `rainforest/peak` | Peak kW today (every 5min). |
| `sjwater/daily` | Gallons, leak_gallons, unavailable_gallons, date, last_updated (most recent day with data). |
| `sjwater/hourly` | Gallons, leak_gallons, unavailable_gallons, date, hour, last_updated (latest interval, even when 0 gallons). |
| `homeassistant/sensor/sjwater_*_usage/config` and `homeassistant/sensor/sjwater_portal_last_updated/config` | Retained MQTT discovery configs published by `get_water.py`. |
| `weathergov/forecast` | NWS API 7-day forecast (replaces HTML scraping). |
| `weathergov/hourly` | NWS hourly forecast for small displays, refreshed hourly at :01. `checked_at` (UTC, last successful fetch) and `hours`: up to 36, starting with the current hour, each with `start` (ISO 8601 with offset), `temp` (°F), `precip_chance` (% or null), `wind` (mph, top of the range), `wind_dir`, `forecast`, `daytime`. Always under 7 KB, dropping the last hours if needed. If the NWS request fails, the last message stays, so readers should skip hours that are over. |
| `weathergov/warnings` | NWS active alerts for point 37.3228,-122.0566, refreshed on every `weather.pl` run (5 min): `title`, `desc` ("thru ..."), and ISO 8601 `start`/`end` (null if NWS gives none). `start` can be in the future. Test and cancelled alerts are left out. If the NWS request fails, the last list stays. |
| `weathergov/nws/alerts` and `weathergov/nws/forecast` | NWS's own records for readers that need more detail (the LED sign): `items` (alerts: `event`, `status`, `messageType`, `severity`, `headline`, `onset`, `effective`, `ends`, `expires`, without tests and cancellations; forecast: the 14 periods unchanged) and `checked_at`, the UTC time of the last successful fetch (alerts every 5 min, forecast hourly). A reader may ask NWS directly only when the topic is missing or `checked_at` is over 30 minutes (alerts) or 2 hours (forecast) old. |
| `homeassistant/sensor/weather_{warnings,forecast}_checked/config` | Retained MQTT discovery for HA `sensor.weather_warnings_checked` and `sensor.weather_forecast_checked` (from `checked_at`), published by `weather.pl`. The warnings sensor also carries the alert `items` as an attribute. |
| `weathergov/temptrend` | 7-day temp chart data (-3..+3 days): actual (weewx), forecast (NWS), normals (NCEI 1991-2020, station USW00023293), records (GHCND, min/max blended across airport USW00023293 1998-present + long-history COOP USC00047821 1893-2007), `precip_chance` (highest NWS chance of precipitation among the periods starting that day; null for past days or when NWS gives none). |

## Verification

```bash
# Verify NWS API forecast vs old HTML scraping (prints side-by-side, no MQTT publish)
cd /home/pi/sensors && perl weather.pl --verify-forecast

# Check temptrend topic after deploy
mosquitto_sub -h 10.0.110.85 -t weathergov/temptrend --retained-only -C 1
```

## SJ Water HA Notes

`get_water.py` runs on the kitchen Pi, not Lenovo, and publishes retained MQTT discovery for HA. Expected HA entities are `sensor.sj_water_smart_meter_daily_usage`, `sensor.sj_water_smart_meter_hourly_usage`, and `sensor.sj_water_smart_meter_portal_last_updated`. It requests a bounded 7-day hourly graph window from SJWaterHUB, then imports DB-backed long-term stats into HA as `sjwater:water_hourly`. If daily/hourly stay at `0.0` or the 24h chart is stuck, first check the portal timestamp sensor or the `last_updated` attribute; the portal API itself can lag. On 2026-07-10, direct `VXengage_GetHourlyGraph` calls for `2026-07-10` returned no July 10 labels and `LastUpdated` was still `2026-07-09T23:00:00-07:00`, so HA was accurately reflecting stale portal API data. Verify with `cd /home/pi/sensors && ./get_water.py --nomqtt --nosave --verbose` on kitchen and retained MQTT topics `sjwater/daily`, `sjwater/hourly`, and `homeassistant/sensor/sjwater_*/config`.

## Testing Guidelines

- No automated tests; validate with real devices and MQTT broker.
- Confirm SQLite tables exist by applying `*.sql` schemas before running collectors.

## Commit & Pull Request Guidelines

- Use short, imperative commit messages (“Fix config typo”, “Add Rainforest loop”).
- PRs should note new MQTT topics or schema changes and include sample payloads.

## Configuration & Ops Notes

- `sensor.conf` is required; new collectors are not operational until `ansible/playbooks/sensors-deploy.yml` manages their cron/systemd wiring and preflights any required `sensor.conf` keys on the `sensors` host.
- When adding a new sensor, add a schema file and document it in `README.md`.
- **MQTT changes**: coordinate with consumers (flp, inky, rainbow) before changing topic structure.

## Known Issues

- Cold start: last-hour delta calculations break on empty DB
- No config validation at startup
- `purpleair/last_hour` kept for backward compat but legacy
