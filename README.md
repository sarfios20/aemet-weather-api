# Antarctic weather API

Historical weather observations from the Juan Carlos I and Gabriel de Castilla stations in Antarctica, provided by [AEMET OpenData](https://opendata.aemet.es/centrodedescargas/inicio).

The project includes a FastAPI service, a PostgreSQL database, a synchronizer and a small TypeScript frontend.

## Run locally

You need Docker Compose and an [AEMET OpenData API key](https://opendata.aemet.es/centrodedescargas/inicio). Register for the key with a personal email address, because AEMET has blocked corporate ones.

1. Copy `.env.example` to `.env` with `cp -n .env.example .env`.
2. Set `AEMET_API_KEY` in `.env`.
3. Run `docker compose up`.

Open the [weather explorer](http://localhost:3000) or the [interactive API documentation](http://localhost:8000/docs).

The first download starts with January 2026 for both stations, the month shown in the explorer. The remaining history loads in the background, back to January 2024. Until it finishes, months that have not been downloaded yet look the same as months without readings: null means and 0% coverage. Wait for `pass finished` before relying on older dates.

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

## Architecture

`AEMET → synchronizer → PostgreSQL → API → clients`

Client requests read PostgreSQL. Only the synchronizer contacts AEMET, so repeated queries generate no additional traffic to the provider. Stored observations remain available during an AEMET outage.

The synchronizer downloads one station and month at a time and saves each download in a transaction. It makes one pass and exits. Docker Compose runs a pass at start-up and another at every even hour in UTC. A PostgreSQL advisory lock prevents overlapping passes. If a pass dies halfway, the next one continues with the missing months.

AEMET can correct old readings, so months are downloaded again. The older the month, the longer the wait:

| Month | Downloaded again |
|---|---|
| Current | Every 2 hours |
| Previous | Every 12 hours |
| Ended less than 90 days ago | Every day if incomplete, every 7 days if complete |
| Older | Every 7 days if incomplete, every 30 days if complete |

AEMET allows 40 requests per minute and each download takes two, so the synchronizer waits three seconds before each one. It tries each download up to four times and pauses for a minute on a rate limit. After three months in a row without an answer it ends the pass. A failed download never deletes stored data.

Datetimes are stored in UTC. PostgreSQL groups them by Madrid hours, days and months, so the result does not depend on the server's time zone.

To retry pending downloads without waiting, run `docker compose exec sync python -m weather.sync`.

## Deploying to Azure

I have only run the project with Docker Compose. On Azure I would use:

| Component | Service |
|---|---|
| API | Container Apps, with at least two replicas |
| Synchronizer | Container Apps scheduled job, `0 */2 * * *` in UTC |
| Database | Azure Database for PostgreSQL |
| Frontend | Container Apps, after changing the resolver and API address in `nginx.conf` |
| Images | Azure Container Registry |
| AEMET key and database password | Key Vault, read with a managed identity |
| Logs and alerts | Azure Monitor |

Container Apps includes a load balancer that spreads requests across the API replicas and stops sending traffic to those that fail their readiness check. The API keeps no state between requests, so any replica can answer. Each replica opens up to 10 connections to PostgreSQL, which limits how many replicas to allow.

The API and the synchronizer share an image and only the command changes. The scheduled job replaces the loop in `compose.yaml`, with no changes to the Python code.

The synchronizer needs a direct connection to PostgreSQL. The advisory lock does not work through PgBouncer in transaction mode.

## CI/CD

I have not set up a pipeline. I would use GitHub Actions. Each push would run Ruff, the tests against a PostgreSQL container and the frontend build. The tests simulate AEMET, so CI needs no API key.

After those checks pass on `main`, a second job would build the images, push them to the registry and update the API, the scheduled job and the frontend.

## Observability

The API and the synchronizer write JSON logs to standard output.

- Each request logs its parameters, status, duration and number of rows. The client receives the same `request_id` in the `X-Request-ID` header.
- Each download logs the station, month, attempt, duration and number of rows.
- Each pass logs how many months were pending, saved and failed.
- When AEMET changes stored readings, the log says how many and shows one of them before and after.

`/health/live` checks the process and `/health/ready` also checks PostgreSQL. On Azure they would be the liveness and readiness probes.

I would start with three alerts:

- Repeated 5xx responses.
- Four hours without a `pass finished` with `"ok": true`. A stopped synchronizer cannot report itself.
- Any `invalid credentials`, because no download works until someone changes the key.

## Loading a longer history

The archive starts in January 2024 so that the project is quick to try. AEMET has readings from February 1988 for Juan Carlos I and February 2005 for Gabriel de Castilla.

I also tested it from January 2015:

| | From 2024 | From 2015 |
|---|---|---|
| Downloads | 72 | 288 |
| First load | 5 minutes | 20 minutes |
| Raw query, all dates and both stations | 22 MB | 110 MB |
| Peak API memory | 343 MB | 1.5 GB |

The start date is `AEMET_ANTARTIDA_FIRST_MONTH` in `config.py`, and the frontend has its own minimum date in `index.html`. Loading from 1988 would take about an hour, so on Azure I would run it once as a manual job with a longer timeout.

The API builds each response in memory. Before loading more years I would paginate raw queries or limit their range.

## Possible improvements

- Authentication and a request limit per client. Both are needed before exposing the API outside a private network.
- Schema migrations. `schema.sql` only runs on an empty database.
- Frontend tests. The build only checks types.

## Development

The backend uses Python 3.13+, FastAPI and psycopg with plain SQL.

With uv installed, start PostgreSQL using `docker compose up -d --wait postgres`. Run `uv run pytest` and `uv run ruff check .`.

The tests recreate a dedicated `weather_test` database and simulate AEMET responses. They require no API key.

For frontend development, start the API and load the data with `docker compose up -d --wait api sync`. With Node.js 24, from `frontend/`, run `npm ci` and `npm run dev`. Run `npm run build` to check types and build the frontend.
