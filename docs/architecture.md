# Weather data service architecture

21 Dec 2026 · David Häggström Pérez-Flecha

The service stores measurements from AEMET's Antarctic stations in Postgres and
serves them through an API. A separate process, the synchronizer, queries AEMET
periodically and stores whatever is missing. The API only reads from Postgres.

```
AEMET → synchronizer (1) → Postgres → API (N replicas) → clients
```

Client traffic never reaches AEMET. If AEMET goes down, the API keeps answering
with the stored data.

We deliver one source, Antarctica. The design allows for more stations, other
AEMET datasets and other providers.

## What we know about the source

Measured on 2026-12-21. Details in `aemet-cadence.md`.

- The endpoint returns one row every 10 minutes per station, in UTC.
- AEMET updates it once a year, according to its documentation. The latest
  measurement is from 2026-03-13. The challenge says a few times per day.
- One month is the maximum range per call. It takes about 1 s.
- The limit is 40 connections per minute per user (AEMET OpenData FAQ,
  section 3.5). Each download takes two requests. We assume both count, so the
  cap is 20 downloads per minute.
- The stations with temperature, pressure and wind are `89064` (Juan Carlos I)
  and `89070` (Gabriel de Castilla). The endpoint's other two identifiers,
  `89064R` and `89064RA`, are for radiation.
- We do not treat the data as immutable. AEMET has described data from its
  Antarctic campaigns as provisional, and each row carries a quality flag.

## Time zones

Inside, every datetime is an instant in UTC. Madrid time decides where months,
days and hours begin.

```
AEMET (UTC) → Postgres (UTC) → grouped by Madrid time → response (Madrid, with offset)
client (Madrid or any offset) → UTC → lookup in Postgres
```

An instant exists only once in UTC. In Madrid time without an offset, 02:30 on 25
October 2026 is two different instants.

| Rule | Where |
|---|---|
| Downloaded months run from midnight to midnight in Madrid | `aemet_antartida.py` |
| Naive datetimes, or datetimes in another zone, are rejected inside | `models.py` |
| The Postgres session is in UTC, whatever the server's time zone | `store.py` |
| Input without an offset is Madrid time | `query.py` |
| Hours, days and months are grouped by Madrid time | `store.py` |

## Postgres

The synchronizer writes and the API reads. There are two tables, defined in
`schema.sql`. All the queries are in `store.py`.

| Table | Synchronizer | API |
|---|---|---|
| `observations` | Writes | Reads to compute the means |
| `coverage` | Reads what is due and records what is done | Reads whether anything is still to be loaded |

### `observations`

One row per measurement, at the finest granularity the source provides and
without aggregation.

| Column | Contents |
|---|---|
| `provider`, `dataset` | Where it comes from, for example `aemet` and `antartida` |
| `station_id` | The station's identifier at its provider |
| `observed_at` | Time of the measurement, in UTC |
| `temperature`, `pressure`, `wind_speed` | °C, hPa and m/s. Nullable |
| `raw` | The complete original row, as JSONB |

The key is `provider`, `dataset`, `station_id` and `observed_at`, and it is also
the index for reading one station between two dates. `raw` lets us add another
field without downloading the history again.

### `coverage`

The record of which months we have already downloaded from AEMET. The
synchronizer downloads month by month, because AEMET does not allow more than one
month per call. After each download it writes the row for that station and month.
Client requests never write here.

| Station | Start | End | Last queried | Complete |
|---|---|---|---|---|
| `89064` | 2026-02-01 00:00+01:00 | 2026-03-01 00:00+01:00 | 2026-12-22 07:00+01:00 | yes |
| `89064` | 2026-03-01 00:00+01:00 | 2026-04-01 00:00+02:00 | 2026-12-22 07:01+01:00 | no |

- There is one row per station and month. Months follow Madrid time and do not
  overlap. The table above is in Madrid time; Postgres stores the instants.
  Downloading a month again updates its row. The row and that month's
  measurements are saved in the same transaction.
- The measurements are not here. They are in `observations`, one row every 10
  minutes, so clients can request any range, not only whole months.
- `Complete` means that the month has ended and every row arrived. January is
  31 × 24 × 6 = 4,464 rows. March has one hour less because of DST, 4,458 rows,
  and October one hour more, 4,470.

The table also stores the provider and the dataset, as `observations` does.
Another source can use a different period instead of a month. The general name
for that period is a window.

It has two uses. The synchronizer reads it to decide which months to download.
The API reads it to warn the client when part of the requested range has not been
loaded yet. Without it, that gap would look like AEMET having no data.

### Saving a window

Everything happens in one transaction. If anything fails, nothing from that
window is saved, and anyone querying in the meantime sees either the old version
or the new one.

| Measurement | What happens |
|---|---|
| New | It is inserted |
| Same as the stored one | It is left alone |
| Different | It is replaced and the change is logged |
| We had it and AEMET no longer sends it | It is kept and logged. We cannot tell whether AEMET withdrew it or the response was incomplete |

Finally, the window is recorded in `coverage`.

## Synchronizer

It is the only component that calls AEMET and the only one that writes to
Postgres. It is a program that makes one pass and exits. In Azure a scheduled job
should start it every two hours UTC. Locally, run it manually or use cron.

### One pass

`sync.py` calls the others. The source and Postgres do not know about each other.

```
sync.py → store.py             1. what has been queried
sync.py → aemet_antartida.py   2. given that, which windows are due
for each window:
  sync.py → aemet_antartida.py → AEMET      3. download and translate
  sync.py → store.py → Postgres             4. save rows and coverage
```

Coverage is read once, at the start of the pass.

### Code

| File | Its job |
|---|---|
| `sync.py` | Run the pass: lock, order, pacing, retries and logs |
| `sources/aemet_antartida.py` | Know about AEMET: which windows are due, how to request them and how to translate them |
| `store.py` | Save to Postgres. It is the same file the API uses |

A source says which dataset it downloads and implements two functions:

- `pending(coverage, now)` returns the list of windows to download. It only
  computes: it calls neither AEMET nor Postgres.
- `fetch(window)` requests that window and returns the observations in our
  format, and whether the window is complete.

`sync.py` goes through the list without knowing whether the windows are months,
days or hours. The source decides the size of each chunk, how far back to go,
when a chunk is complete and how often to check it again.

### Antarctica

A window is one station and one calendar month in Madrid. We load from January 2024 onwards,
most recent first. The list of months is computed from that date to the current
month and compared with the coverage:

| Month | Queried again |
|---|---|
| Never queried | On the next pass |
| Current month in Madrid | Every 2 hours |
| Previous month in Madrid | Every 12 hours |
| Other months that ended less than 90 days ago | Every 24 hours if incomplete or empty, every 7 days if complete |
| Months that ended at least 90 days ago | Every 7 days if incomplete or empty, every 30 days if complete |

A month is complete if it has ended and has one row for every 10 minutes: January
has 4,464. AEMET accepts these months in one call, including October, which has an
extra hour. On the first load there is no coverage and every month is due.
The schedule follows the challenge's assumption of several publications a day.
The job runs at even UTC hours. Each successful download belongs to the two-hour
cycle in which it was saved. For example, a save at 10:00:30 is eligible again at
12:00:00 for the current month. An immediate retry skips successful windows.
The age threshold is measured from the end of the Madrid month in UTC.

AEMET sends missing values as the text `"NaN"`. They are stored as null.

Nothing is deleted when the interval expires: the API serves the stored data
until something new arrives. The intervals are configured per source.

### No queue

The list of pending windows lives in memory. Observations and their coverage are
saved in the same transaction. If the process dies halfway, on restart it
recomputes the list and carries on where it left off.

### Single instance

The synchronizer takes a Postgres advisory lock at startup. If another pass
already holds it, it logs that and exits without doing anything. It writes over
the same connection that holds the lock: if it loses the connection, it cannot
save. It needs a direct connection, without PgBouncer in transaction mode.

### AEMET failures

A failure never deletes or overwrites stored data.

| Failure | What it does |
|---|---|
| Timeout, network error, 5xx or invalid JSON | Retries with increasing, randomized waits. After several attempts it leaves the window for the next pass |
| 429 | Pauses all calls to that provider, then retries |
| Three windows in a row without an answer | Ends the pass with an error. The provider is down, and the next pass continues |
| Any other response we do not understand | Does not retry. Logs it and continues with the next window |
| 401 or 403 | Logs a critical error and exits with an error: the key is not valid. Azure retries it a limited number of times and then waits until the next scheduled run |
| "No data" (HTTP 200 with `estado` 404) | Not a failure. Saves the window as empty |

If any window fails, the pass exits with an error so that Azure retries it. The
retry only requests the windows that are still due.

## API

One FastAPI endpoint with `start`, `end`, `station`, `aggregation` and `fields`,
the parameters from the challenge. It reads from Postgres: it does not call AEMET
or write anything.

The origin of the data is stored in Postgres, but the API neither shows it nor
lets clients choose it. How to select the source once there is more than one is
still undecided.

### Request

```
GET /observations
    ?station=89064
    &start=2025-10-26T01:00:00
    &end=2025-10-26T04:00:00
    &aggregation=hourly
    &fields=temperature&fields=wind_speed
```

- `start` is included and `end` is not, so two consecutive ranges do not repeat
  rows.
- `station` and `fields` are repeated to ask for several. Without `fields`, all
  three are returned.
- `aggregation` is `none` by default.

### Response

```json
{
  "aggregation": "hourly",
  "results": [
    {
      "station_id": "89064",
      "station": "JCI Estacion meteorologica",
      "data": [
        {
          "datetime": "2025-10-26T01:00:00+02:00",
          "temperature": -2.25,
          "wind_speed": 2.93,
          "samples": {"temperature": 6, "wind_speed": 6},
          "expected_samples": 6,
          "coverage": {"temperature": 100.0, "wind_speed": 100.0}
        }
      ],
      "not_loaded": []
    }
  ]
}
```

- `samples` says how many values each mean comes from. In July 2024 the mean of
  Gabriel de Castilla comes from 457 values out of 4,464. It is not present with
  `aggregation=none`.
- `expected_samples` counts ten-minute instants in the intersection of the bucket,
  the request and elapsed time. The end is exclusive. A 23-hour day has 138
  expected samples and a 25-hour day has 150.
- `coverage` gives 100 times the valid count divided by that expected count per
  requested field, rounded to two decimals. Zero valid values give 0% when
  samples were expected. A zero denominator gives null. Both new fields are
  omitted for raw measurements. Periods awaiting download still count towards
  the denominator.
- `not_loaded` lists the parts of the range that we have not downloaded yet.
- Means are rounded to two decimals. AEMET sends one.
- A bucket without values is returned with nulls. With `aggregation=none` no rows
  are made up.
- If the range cuts a bucket, its mean only uses the requested part. The label is
  still the start of the bucket.

### Steps

1. Validates the parameters. If anything is wrong, it responds `422`.
2. Converts the dates to UTC. Without an offset they are Madrid time.
3. Reads from Postgres and aggregates.
4. Responds with dates in Madrid time, with offset. If part of the range has not
   been loaded yet, it says which part.

| Case | Response |
|---|---|
| Unknown station | `422` with the available ones |
| More than 31 days with `none`, 366 with `hourly` or 3,660 with the rest | `422`: the response would be too large |
| `start` before 2024 in Madrid | `422` with the first available date |
| A datetime without an offset that happens twice or never because of DST | `422` asking for the offset |
| A `+` that arrives as a space because it was not encoded in the URL | It is accepted as a `+` |
| Part of the range is not loaded yet | `200` with what there is, and what is missing |
| None of the range is loaded yet | `503` with `Retry-After` |
| AEMET has no data in that range | `200` |
| Postgres does not respond | `503` with `Retry-After` |

### Code

```
client → api.py → query.py → store.py → Postgres
client ← api.py ←──────────── store.py ←
```

| File | Its job |
|---|---|
| `api.py` | Talk to the client: parameters, errors and JSON |
| `query.py` | Decide whether the request is valid and convert the dates to UTC |
| `store.py` | Talk to Postgres: read, aggregate and check coverage |
| `datasets.py` | The stations we have, with their names |
| `config.py` | Settings, such as the database connection or the maximum range |

`query.py` returns an immutable query that is already valid, and nothing
validates it again afterwards. `api.py` knows nothing about SQL and `store.py`
knows nothing about HTTP. The API does not import the code that calls AEMET.

### Aggregation

It is done in Postgres. For the monthly mean of a year, the database returns 12
rows and the API does not load 52,000 into memory.

Buckets follow Madrid time: a day can last 23, 24 or 25 hours, and the repeated
hour in October is two buckets with different offsets. The mean ignores nulls.
The result does not depend on the server's time zone.

## Deployment

Locally, Docker Compose starts Postgres. Run the synchronizer and API as shown
in the [README](../README.md). Proposed Azure setup follows.

| Component | Where |
|---|---|
| API | Container App with several replicas. A health check restarts any that fail |
| Synchronizer | Container Apps scheduled job, `0 */2 * * *` UTC |
| Postgres | Azure Database for PostgreSQL |
| Front end | A small website that only calls the API |
| Synthetic traffic | A separate program that calls the API like any other client |

The API and the synchronizer use the same Docker image. Only the start command
changes.

The job stops the pass if it exceeds the maximum time and retries it if it fails.
Repeating it does no harm, because it only requests what is missing. Retries do
not fix an invalid key or a long AEMET outage: those need an alert.

## Observability

Everything comes from the logs. The API and the synchronizer write JSON lines,
Azure Monitor collects them, and the dashboards and alerts are built on top.
Locally the logs are read directly.

| Question | What is measured | Alert |
|---|---|---|
| Is the API working? | Requests, errors and latency | Many 5xx errors for several minutes |
| Is the data up to date? | Last successful pass, windows downloaded and failed | Two cycles without a current-month refresh, or invalid credentials |
| Are we protecting AEMET? | Calls to AEMET and client requests, on the same chart | None |

When a pass starts, a current month with a previous success at least two
cycles ago emits a `station synchronization delayed` warning per affected
station. An empty successful response counts as a refresh. A stopped job cannot
write warnings. Detecting missing runs requires an external check of the logs.

What gets logged:

- JSON logs to standard output. The AEMET key never appears.
  - **Request:** `request_id`, parameters, status code, duration, rows returned
    and whether anything was still to be loaded. The client receives the same
    `request_id` in the `X-Request-ID` header. Health checks are only logged when
    they fail.
  - **Synchronizer pass:** start, end, whether it succeeded, windows pending,
    downloaded and failed.
  - **Download:** source, station, window, duration, attempt, rows and whether it
    is complete. If it fails, the error, which includes AEMET's status code.
  - **Correction:** if AEMET changes or stops sending measurements we already
    stored, one line per window with the number of rows and an example. For
    changes, with the old and new values.
- `/health/live`: the process is alive.
- `/health/ready`: Postgres responds. It does not check AEMET, because the API
  works without it.

## Tests

The current time is always passed in as a parameter.

| What | With what |
|---|---|
| The challenge's clock change examples, nulls and buckets | Real Postgres |
| The same result with the server in UTC, Madrid and Tokyo | Real Postgres |
| Which windows are pending | Pure function |
| AEMET translation and each type of failure | Simulated HTTP with recorded real responses |
| Crash halfway: no data without coverage and no coverage without data | Real Postgres |
| API requests while AEMET is down | Real API and Postgres |

The 2026 clock changes are tested with made-up data, because AEMET has none for
those dates. Automated tests never call the real AEMET.

## How it grows

| If this grows | What we do |
|---|---|
| Traffic | More API replicas |
| Stations in one source | Configuration |
| Fields of the same measurement, such as humidity | A new column, filled from `raw` without downloading again |
| Sources that measure the same | Another implementation of the two functions, and a parameter in the API to choose the dataset |
| Sources that measure something else, such as air quality | Their own table and endpoint, as well as the two functions |
| Providers | Their own key and limit. One synchronizer per provider if a single one cannot keep up |
| Volume | Partition the observations table by date |

Data is grouped by what it measures, not by who provides it. Sources that measure
the same share a table and an endpoint, and each one is translated to our names
and units when it is downloaded. Today the three fields are fixed in the table,
the queries and the API response, so a new field needs changes in all of them.

We have checked that two other AEMET sources fit the same interface:

| Source | Resolution | History | One window |
|---|---|---|---|
| Conventional | 1 h | Only the last 12 h | All stations, latest data |
| Daily climatology | 1 day | Decades | All stations, 15 days |

Daily climatology does not give the mean pressure, only the maximum and minimum.
There, `pressure` would be null.

Forecasts do not fit in the observations table. They have two dates, when they
were made and when they are for, and need another table.

## Decisions

| Option | Decision | Reason |
|---|---|---|
| Request missing data from AEMET during the client's request | Rejected | It ties the response to AEMET and requires coordinating the limit across replicas. It would make sense for a huge source that hardly anyone queries |
| Job queue with lease, heartbeat and fencing token | Rejected | There is only one consumer and the list is recomputed. It would be needed with several processes sharing downloads, or with jobs that cannot be derived from the data |
| SQLite | Rejected | It is a local file and does not support several replicas |
| Cache in the API | Rejected | Postgres is already our copy of AEMET. We will revisit this if aggregation turns out to be slow when measured |
| Always-on synchronizer that sleeps between passes | Rejected | We would have to tell whether it is sleeping or hung, and keep it running all day |
| Azure Functions for the synchronizer | Rejected | It requires adapting the code and a different local environment. The job uses the same image as the API |
| OpenTelemetry with Application Insights | Later | It gives near real-time metrics and traces, at the cost of more dependencies. It pays off with more services to follow, or with so much traffic that storing one line per request gets expensive |

What we give up: only data configured for loading is served, and on the first
start it takes a few minutes for the full history to be available.

## Open

- Front end and synthetic traffic: what they show and how they are built.
- Who can access the deployed API and whether there is a per-client limit.
