# Architecture

The service stores readings from AEMET's Antarctic stations in PostgreSQL and
serves them through an API. A separate program, the synchronizer, asks AEMET for
whatever is missing. The API only reads from PostgreSQL.

```
AEMET → synchronizer (1) → PostgreSQL → API (N replicas) → clients
```

Client traffic never reaches AEMET. If AEMET goes down, the API keeps answering
with the stored data.

## What we know about the source

Measured on 21 December 2026.

- The endpoint returns one row every 10 minutes per station, in UTC.
- Its metadata says it is updated yearly. The latest reading was from 13 March
  2026. The challenge says a few times per day, and the refresh policy follows
  the challenge.
- One month is the maximum range per call. It takes about 1 s.
- The limit is 40 connections per minute per user. Each download takes two
  requests: AEMET first answers with a temporary link to the data. We assume both
  count, so the cap is 20 downloads per minute.
- The stations with temperature, pressure and wind are `89064` (Juan Carlos I)
  and `89070` (Gabriel de Castilla).
- "No data" arrives as HTTP 200 with `estado` 404 in the body.
- Missing values arrive as the text `"NaN"`. We store them as null.
- Stored readings can change. AEMET has described data from its Antarctic
  campaigns as provisional.

## Time zones

Inside, every datetime is an instant in UTC. Madrid time decides where months,
days and hours begin.

| Rule | Where |
|---|---|
| Downloaded months run from midnight to midnight in Madrid | `aemet_antartida.py` |
| Datetimes that are not in UTC are rejected inside | `models.py` |
| The PostgreSQL session is in UTC, whatever the server's time zone | `store.py` |
| Input without an offset is Madrid time | `query.py` |
| Hours, days and months are grouped by Madrid time | `store.py` |
| Output is in Madrid time, with its offset | `api.py` |

## PostgreSQL

There are two tables, defined in `schema.sql`. All the queries are in `store.py`.

`observations` has one row per reading, without aggregation. Its key is
`provider`, `dataset`, `station_id` and `observed_at`, which is also the index
for reading one station between two dates. The `raw` column keeps the complete
AEMET row, so another field can be added without downloading the history again.

`coverage` has one row per station and month downloaded, with the time of the
last download and whether the month is complete. Only the synchronizer uses it,
to decide what to download. The code calls each of these periods a window,
because another source could use a different one.

A month is complete when it has one row for every 10 minutes. January has 4,464.
March has 4,458 and October 4,470 because of the clock changes.

### Saving a window

The readings and their `coverage` row are saved in the same transaction. If
anything fails, nothing from that window is saved.

| Reading | What happens |
|---|---|
| New | It is inserted |
| Same as the stored one | It is left alone |
| Different | It is replaced and the change is logged |
| Stored, but AEMET no longer sends it | It is kept and logged. We cannot tell whether AEMET withdrew it or the response was incomplete |

## Synchronizer

It makes one pass and exits. Something else has to schedule it: a loop in
`compose.yaml` locally, or a scheduled job in production.

```
sync.py → store.py             1. what has been downloaded
sync.py → aemet_antartida.py   2. given that, which windows are due
for each window:
  sync.py → aemet_antartida.py → AEMET      3. download and translate
  sync.py → store.py → PostgreSQL           4. save rows and coverage
```

A source names its dataset and implements two functions. `pending(coverage, now)` returns the windows
to download, without calling AEMET or PostgreSQL. `fetch(window)` downloads one.
`sync.py` handles the order, pacing, retries and logs, and does not know how long
a window is.

### What is due

History starts in January 2024. The most recent months go first, except on an
empty database, where January 2026 is loaded first because the explorer opens on
it.

| Month in Madrid | Downloaded again |
|---|---|
| Never downloaded | On the next pass |
| Current | Every 2 hours |
| Previous | Every 12 hours |
| Others that ended less than 90 days ago | Every day if incomplete, every 7 days if complete |
| Ended at least 90 days ago | Every 7 days if incomplete, every 30 days if complete |

Intervals are counted in two-hour cycles that start at even hours in UTC. A month
saved at 10:00:30 UTC is due again at 12:00:00 UTC if it is the current one. Running the synchronizer twice in the
same cycle only repeats what failed.

### Crashes and overlapping passes

The list of pending windows lives in memory. If the process dies, the next pass
computes it again from `coverage`.

The synchronizer takes a PostgreSQL advisory lock when it starts. If another pass
holds it, it logs that and exits. It saves over the connection that holds the
lock, so losing the lock also means it cannot save. This needs a direct
connection, without PgBouncer in transaction mode.

### AEMET failures

A failure never deletes or overwrites stored data.

| Failure | What it does |
|---|---|
| Timeout, network error, 5xx or invalid JSON | Tries up to four times with increasing, randomized waits |
| 429 | Waits a minute before calling AEMET again |
| Three windows in a row unavailable or rate limited | Ends the pass |
| 401 or 403 | Logs a critical error and ends the pass: the key is not valid |
| Any other unexpected response | Logs it and continues with the next window |

If any window fails, the pass exits with code 1. The next pass asks for it again.

## API

The [README](../README.md) describes the parameters and the interactive
documentation shows the response.

| File | Its job |
|---|---|
| `api.py` | Talk to the client: parameters, errors and JSON |
| `query.py` | Decide whether the request is valid and convert its dates to UTC |
| `store.py` | Read and aggregate |

`api.py` contains no SQL and `store.py` knows nothing about HTTP. The API does
not import the code that calls AEMET.

Some behaviour that is easy to miss:

- `start` is included and `end` is not, so consecutive ranges do not repeat rows.
- A datetime without an offset that happens twice or never because of a clock
  change gets a `422` asking for the offset.
- A `+` that was not encoded in the URL arrives as a space. It is accepted.
- `start` cannot be before January 2024. There is no maximum range.
- If the range cuts a bucket, its mean only uses the requested part. The label is
  still the start of the bucket.
- Future buckets are left out. Past buckets without values are returned with
  nulls.
- The response does not say whether a month is still to be downloaded. Until the
  first load ends, those readings count as missing in `coverage`.

Aggregation is done in PostgreSQL. For the monthly means of a year it returns 12
rows, and the API does not load 52,000 into memory.

### Coverage

A mean can come from very few readings, so each one comes with its sample count
and coverage. `expected_samples` counts the ten-minute instants in the part of the
bucket that was requested and has elapsed. A 23-hour day has 138 and a 25-hour
day has 150. `coverage` is the percentage of them that have a value.

## Logs and health checks

Both programs write JSON lines to standard output. The AEMET key is never logged.

- **Request:** `request_id`, parameters, status, duration and rows. The client
  gets the same identifier in `X-Request-ID`. Successful health checks are not
  logged.
- **Pass:** windows pending, saved and failed.
- **Download:** station, month, attempt, duration, rows and error.
- **Correction:** how many stored readings AEMET changed or stopped sending, with
  an example.

`/health/live` says that the process is alive. `/health/ready` also checks
PostgreSQL. Neither checks AEMET, because the API works without it.

A stopped synchronizer cannot report itself. Detecting missed passes needs an
alert outside it.

## Tests

The tests use a real PostgreSQL, set to Tokyo time so that any dependency on the
server's time zone shows up. AEMET responses are simulated, and the current time
is passed in as a parameter.

## How it grows

| If this grows | What we do |
|---|---|
| Traffic | More API replicas |
| Stations in this dataset | An entry in `datasets.py`, and its name and colour in the front end |
| Fields, such as humidity | A new column filled from `raw`, plus changes in the queries and the response |
| Sources that measure the same | Another implementation of the two functions, and a parameter in the API to choose the dataset |
| Sources that measure something else | Their own table and endpoint, as well as the two functions |
| Volume | Partition `observations` by date |

## Decisions

| Option | Why we rejected it |
|---|---|
| Ask AEMET during the client's request | It ties the response to AEMET and requires coordinating the rate limit across replicas |
| Job queue | There is only one consumer and the list of pending windows can be computed again |
| SQLite | It is a local file, hard to share between API replicas |
| Cache in the API | PostgreSQL is already our copy of AEMET. Worth another look if aggregation turns out to be slow when measured |
| Synchronizer with its own scheduler | A program that exits is easier to test, and any scheduler can run it |
| Azure Functions for the synchronizer | It requires adapting the code. A container job uses the same image as the API |

What we give up: only the configured stations and dates are available, and the
first load takes a few minutes.
