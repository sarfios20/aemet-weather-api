# Antarctic weather API

Historical weather observations from the Juan Carlos I and Gabriel de Castilla stations in Antarctica, provided by [AEMET OpenData](https://opendata.aemet.es/centrodedescargas/inicio).

The project includes a FastAPI service, a PostgreSQL database, a synchronizer and a small TypeScript frontend.

## Run locally

You need Docker Compose and an AEMET OpenData API key.

1. Copy `.env.example` to `.env` with `cp -n .env.example .env`.
2. Set `AEMET_API_KEY` in `.env`.
3. Run `docker compose up`.

Open the [weather explorer](http://localhost:3000) or the [interactive API documentation](http://localhost:8000/docs).

The first download starts with January 2026 for both stations, the month shown in the explorer. The remaining history loads in the background, back to January 2024.

On my machine, the first chart appeared after about 22 seconds with Docker's build cache available. Downloading the full history took about five minutes. Both depend on AEMET's response times.

Follow the download with `docker compose logs -f sync`. A successful synchronizer exits with code 0. The API and frontend keep running.

`docker compose down` stops the services and preserves the database.

## Query the API

[Compare daily wind speeds in January 2026](http://localhost:8000/observations?station=89064&station=89070&start=2026-01-01T00:00:00&end=2026-02-01T00:00:00&aggregation=daily&fields=wind_speed).

`GET /stations` lists the available stations.

`GET /observations` accepts the following parameters.

| Parameter | Description |
|---|---|
| `station` | One or more station identifiers. Repeat for multiple stations. |
| `start` | Inclusive ISO 8601 datetime. |
| `end` | Exclusive ISO 8601 datetime. |
| `aggregation` | `none` (default), `hourly`, `daily` or `monthly`. |
| `fields` | Repeat to select temperature (°C), pressure (hPa) or wind speed (m/s). Omit to receive all three. |

Dates without an offset use Europe/Madrid. Explicit offsets are honoured. Encode `+` as `%2B` in URLs.

All output timestamps include the Madrid offset. Aggregations follow Madrid calendar boundaries. The repeated hour in October appears twice, with different offsets. Future intervals are omitted.

## Missing observations

In July 2024, Gabriel de Castilla recorded a mean wind speed of 8.27 m/s from 457 of 4,464 expected readings. Juan Carlos I recorded 3.93 m/s from all 4,464 readings.

The difference in coverage matters when comparing the two means.

Each station includes a `summary` with sample counts and coverage over the requested period, and `latest_observed_at` for each requested field.

Aggregated intervals also include their own sample counts and coverage. Means ignore missing values. An interval with no valid readings has a null mean.

Raw queries return the observations stored in the database.

A valid query with no observations returns `200`. Invalid parameters return `422`. If PostgreSQL is unavailable, the service returns `503` with a `Retry-After` header.

## How updates work

Client requests read PostgreSQL. Only the synchronizer contacts AEMET, so repeated queries generate no additional traffic to the provider. Stored observations remain available during an AEMET outage.

The synchronizer downloads one station and month at a time. Each download is saved in a transaction. A PostgreSQL advisory lock prevents overlapping runs.

Run `docker compose run --rm sync` to check for updates.

For regular updates, schedule that command every two hours in UTC. The current month is checked every two hours and the previous month every twelve. Older months are revisited less frequently to pick up corrections.

The synchronizer retries temporary failures, pauses on rate limits and logs each committed window. Detecting missed scheduled runs is left to external monitoring.

## Development

The backend uses Python 3.13+, FastAPI and psycopg with plain SQL.

With uv installed, start PostgreSQL using `docker compose up -d --wait postgres`. Run `uv run pytest` and `uv run ruff check .`.

The tests recreate a dedicated `weather_test` database and simulate AEMET responses. They require no API key.

For frontend development, start the API with `docker compose up -d --wait api`. From `frontend/`, run `npm ci` and `npm run dev`. Run `npm run build` to check types and build the frontend.
