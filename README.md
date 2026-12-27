# Antarctic weather API

Query ten-minute measurements and hourly, daily or monthly means from AEMET's
Juan Carlos I (89064) and Gabriel de Castilla (89070) stations. The API reads
PostgreSQL. A separate command downloads data from January 2024 onwards.

## Run locally

Use Python 3.13 or newer, uv and Docker Compose. Create a local environment file
and fill in `AEMET_API_KEY` with your AEMET OpenData key. Keep it private.

```sh
cp -n .env.example .env
uv sync --frozen
docker compose up -d --wait
```

Once the key is set, load the data and start the API.

```sh
uv run --env-file .env python -m weather.sync
uv run --env-file .env python -m weather.api
```

Open [the interactive API documentation](http://localhost:8000/docs) or request
hourly temperatures and wind speeds for one day.

```sh
curl -G http://localhost:8000/observations \
  -d station=89064 -d fields=temperature -d fields=wind_speed \
  -d start=2025-01-01T00:00:00 -d end=2025-01-02T00:00:00 -d aggregation=hourly
```

Repeat `station` to compare stations. Omit `fields` to include pressure too.
The start is inclusive and the end exclusive. Dates without an offset use
Europe/Madrid. Encode a positive offset as `%2B` in a URL.

## Read the results

Each station has its own `data` and `not_loaded`. A typical hourly row looks like this.

```json
{
  "datetime": "2025-01-01T10:00:00+01:00",
  "temperature": 4.5,
  "wind_speed": null,
  "samples": {"temperature": 5, "wind_speed": 0},
  "expected_samples": 6,
  "coverage": {"temperature": 83.33, "wind_speed": 0.0}
}
```

Five valid temperatures out of six expected readings give 83.33% coverage.
Wind was unknown for the whole hour. The mean ignores missing values.
Coverage counts ten-minute timestamps in the requested part of each interval
before the current instant. It is null if no samples were expected.
With `aggregation=none` (the default), only actual rows are returned, without
sample counts or percentages.

Check `not_loaded` for periods still awaiting a successful download. They count
towards expected samples. An empty list means the periods were queried, even
if AEMET supplied no readings. Partial results return HTTP 200. If the entire
elapsed range is pending for every station or PostgreSQL is unavailable, the
API returns 503 with `Retry-After` in seconds. Correct invalid requests on 422.

## Refresh the data

Each invocation of `weather.sync` runs once and exits. Compose starts only
PostgreSQL. To refresh automatically, schedule the command every two hours on
a UTC scheduler. For example, with cron on a UTC host, adapt both paths.

```cron
0 */2 * * * cd /path/to/aemet-weather-api && /path/to/uv run --frozen --env-file .env python -m weather.sync
```

The current Madrid month is due every two hours and the previous month every
twelve. Older windows follow the [refresh table](docs/architecture.md#antarctica).
Check JSON logs for `window failed` errors and `station synchronization delayed`
warnings. An external scheduler must detect missing runs.

## Test

With the local PostgreSQL container running, use `uv run pytest` and
`uv run ruff check .`. Tests recreate the dedicated `weather_test` database
on localhost and simulate AEMET responses. They need no API key.
