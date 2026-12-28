# Antarctic weather API

Historical weather observations from the Juan Carlos I and Gabriel de Castilla stations in Antarctica, provided by [AEMET OpenData](https://opendata.aemet.es/centrodedescargas/inicio).

The project includes a FastAPI service, a PostgreSQL database, a synchronizer and a small TypeScript frontend.

## Run locally

You need Docker Compose and an [AEMET OpenData API key](https://opendata.aemet.es/centrodedescargas/inicio). Register for the key with a personal email address, because AEMET has blocked corporate ones.

1. Copy `.env.example` to `.env` with `cp -n .env.example .env`.
2. Set `AEMET_API_KEY` in `.env`.
3. Run `docker compose up`.

Open the [weather explorer](http://localhost:3000) or the [interactive API documentation](http://localhost:8000/docs).

The first download starts with January 2026 for both stations, the month shown in the explorer. The remaining history loads in the background, back to January 2024.

On my machine, the first chart appeared after about 22 seconds with Docker's build cache available. Downloading the full history took about five minutes. Both depend on AEMET's response times.

Follow the download with `docker compose logs -f sync`. A successful pass ends with `pass finished` and `"ok": true`. If the key is missing or wrong, correct `.env` and run `docker compose up -d sync`.

`docker compose down` stops the services and preserves the database.

The latest reading AEMET had when I checked on 21 December 2026 was from 13 March 2026. Its metadata describes this dataset as updated yearly, so more recent ranges have no values.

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
| `fields` | Repeat to select `temperature` (°C), `pressure` (hPa) or `wind_speed` (m/s). Omit to receive all three. |

Datetimes look like `2026-01-31T00:00:00` and start in January 2024. Without an offset they use Europe/Madrid. Explicit offsets are honoured, and required for a local time that a clock change repeats or skips. Encode `+` as `%2B` in URLs.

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

Each run makes one pass and exits. Docker Compose runs one at start-up and, after each pass, waits until the next even hour in UTC. To retry pending downloads without waiting, run `docker compose exec sync python -m weather.sync`.

The synchronizer retries temporary failures, pauses on rate limits and logs each committed window. Whatever still fails is left for the next pass.

[The architecture notes](docs/architecture.md) explain the design and the options I rejected.

## Deployment

I have only run the project with Docker Compose. On Azure I would use:

| Component | Service |
|---|---|
| API | Container Apps, with several replicas |
| Synchronizer | Container Apps scheduled job, `0 */2 * * *` in UTC |
| Database | Azure Database for PostgreSQL |
| Frontend | Container Apps, after changing the resolver and API address in `nginx.conf` |
| Logs | Azure Monitor |

The API and the synchronizer share an image and only the command changes. The scheduled job replaces the loop in `compose.yaml`, with no changes to the Python code.

## Not implemented

- Authentication and a request limit per client. Both are needed before exposing the API outside a private network.
- Alerts. The first two would be for repeated 5xx responses and for two cycles without a successful pass.
- Pagination. A raw query over the full history returns every row in one response.
- Station names read from `nombre`. They are fixed in `datasets.py` with the values AEMET sends today.
- Schema migrations. `schema.sql` only runs on an empty database.
- Continuous integration and frontend tests.

## Development

The backend uses Python 3.13+, FastAPI and psycopg with plain SQL.

With uv installed, start PostgreSQL using `docker compose up -d --wait postgres`. Run `uv run pytest` and `uv run ruff check .`.

The tests recreate a dedicated `weather_test` database and simulate AEMET responses. They require no API key.

For frontend development, start the API and load the data with `docker compose up -d --wait api sync`. With Node.js 24, from `frontend/`, run `npm ci` and `npm run dev`. Run `npm run build` to check types and build the frontend.
