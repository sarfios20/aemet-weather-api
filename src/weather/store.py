"""All the queries to Postgres."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from psycopg import Connection
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from weather import config
from weather.datasets import Dataset
from weather.models import Coverage, Download, Observation, Window
from weather.query import Aggregation, Field, Query

# Any number works, as long as nothing else in this database uses it.
SYNC_LOCK_ID = 1

CONNECTION_OPTIONS = {"autocommit": True, "options": "-c timezone=UTC"}

# For each aggregation, the unit that `date_trunc` cuts by and the time from one
# bucket to the next.
BUCKETS = {
    Aggregation.HOURLY: ("hour", "1 hour"),
    Aggregation.DAILY: ("day", "1 day"),
    Aggregation.MONTHLY: ("month", "1 month"),
}


class SyncAlreadyRunning(Exception):
    """Another synchronizer has the lock."""


class InvalidObservations(Exception):
    """The measurements do not fit the window they were downloaded for."""


@dataclass(frozen=True)
class Change:
    """A stored measurement that the source has corrected."""

    before: Observation
    after: Observation


@dataclass(frozen=True)
class SaveResult:
    """What the source corrected, so that the caller can log it."""

    changed: Sequence[Change]
    missing: Sequence[Observation]  # stored, but no longer sent by the source


@dataclass(frozen=True)
class Point:
    """One row of an answer: a measurement, or the means of a bucket."""

    starts_at: datetime  # in UTC
    values: Mapping[Field, float | None]
    samples: Mapping[Field, int] | None  # values behind each mean, if it is one
    expected_samples: int | None = None


@dataclass(frozen=True)
class StationData:
    station_id: str
    latest_observed_at: Mapping[Field, datetime | None]
    points: Sequence[Point]
    samples: Mapping[Field, int]
    expected_samples: int


def connect(database_url: str) -> Connection:
    """Open a connection that returns every datetime in UTC.

    It is in autocommit mode: each statement is saved on its own, except inside
    `conn.transaction()`.
    """
    return Connection.connect(database_url, **CONNECTION_OPTIONS)


def connection_pool(database_url: str) -> ConnectionPool:
    """Return connections like those of `connect`, shared between requests.

    Open it with `with`. It opens even if Postgres is down, and recovers when it
    comes back. Asking for a connection that is not available raises
    psycopg.OperationalError.
    """
    return ConnectionPool(
        database_url,
        kwargs=CONNECTION_OPTIONS,
        min_size=1,
        max_size=config.MAX_DATABASE_CONNECTIONS,
        timeout=config.DATABASE_TIMEOUT_SECONDS,
        # Connections that Postgres has closed are replaced before using them.
        check=ConnectionPool.check_connection,
        open=False,
    )


@contextmanager
def sync_session(database_url: str) -> Iterator["SyncSession"]:
    """Open the only session that can save, and close it at the end.

    Raises SyncAlreadyRunning if there is another one.
    """
    with connect(database_url) as conn:
        # Postgres releases the lock when the connection closes, even if the
        # process dies.
        [locked] = conn.execute(
            "SELECT pg_try_advisory_lock(%s)", (SYNC_LOCK_ID,)
        ).fetchone()
        if not locked:
            raise SyncAlreadyRunning
        yield SyncSession(conn)


class SyncSession:
    """What the synchronizer reads and saves. Get it from `sync_session`.

    It saves over the connection that holds the lock: if it drops, the lock is
    lost and nothing more can be saved.
    """

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def coverage(self, dataset: Dataset) -> list[Coverage]:
        """Return every window of the dataset that has been downloaded."""
        rows = self._conn.execute(
            """
            SELECT station_id, window_start, window_end, last_queried_at, complete
            FROM coverage
            WHERE provider = %s AND dataset = %s
            """,
            (dataset.provider, dataset.name),
        )
        return [
            Coverage(
                Window(dataset.provider, dataset.name, station_id, start, end),
                last_queried_at,
                complete,
            )
            for station_id, start, end, last_queried_at, complete in rows
        ]

    def save(
        self, window: Window, download: Download, queried_at: datetime
    ) -> SaveResult:
        """Save everything the source sent for a window, and its coverage row.

        Either everything is saved or nothing is. Measurements that the source no
        longer sends are kept. Raises InvalidObservations if a datetime is
        repeated or outside the window.
        """
        coverage = Coverage(window, queried_at, download.complete)
        observations = download.observations
        _validate_observations(window, observations)
        with self._conn.transaction():
            stored = _read_observations(self._conn, window)
            new = [o for o in observations if o.observed_at not in stored]
            changed = [
                Change(before=stored[o.observed_at], after=o)
                for o in observations
                if o.observed_at in stored and stored[o.observed_at] != o
            ]
            sent = {o.observed_at for o in observations}
            missing = [o for o in stored.values() if o.observed_at not in sent]

            _write_observations(self._conn, window, new + [c.after for c in changed])
            _write_coverage(self._conn, coverage)
        return SaveResult(changed=changed, missing=missing)


def _validate_observations(window: Window, observations: Sequence[Observation]) -> None:
    seen = set()
    for observation in observations:
        observed_at = observation.observed_at
        if not window.start <= observed_at < window.end:
            raise InvalidObservations(f"{observed_at} is outside {window}")
        if observed_at in seen:
            raise InvalidObservations(f"{observed_at} is repeated in {window}")
        seen.add(observed_at)


def _read_observations(conn: Connection, window: Window) -> dict[datetime, Observation]:
    with conn.cursor(row_factory=class_row(Observation)) as cursor:
        cursor.execute(
            """
            SELECT observed_at, temperature, pressure, wind_speed, raw
            FROM observations
            WHERE provider = %s AND dataset = %s AND station_id = %s
              AND observed_at >= %s AND observed_at < %s
            ORDER BY observed_at
            """,
            (
                window.provider,
                window.dataset,
                window.station_id,
                window.start,
                window.end,
            ),
        )
        return {observation.observed_at: observation for observation in cursor}


def _write_observations(
    conn: Connection, window: Window, observations: Sequence[Observation]
) -> None:
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO observations (
                provider, dataset, station_id, observed_at,
                temperature, pressure, wind_speed, raw
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (provider, dataset, station_id, observed_at) DO UPDATE SET
                temperature = excluded.temperature,
                pressure = excluded.pressure,
                wind_speed = excluded.wind_speed,
                raw = excluded.raw
            """,
            [
                (
                    window.provider,
                    window.dataset,
                    window.station_id,
                    o.observed_at,
                    o.temperature,
                    o.pressure,
                    o.wind_speed,
                    Jsonb(o.raw),
                )
                for o in observations
            ],
        )


def _write_coverage(conn: Connection, coverage: Coverage) -> None:
    window = coverage.window
    conn.execute(
        """
        INSERT INTO coverage (
            provider, dataset, station_id, window_start, window_end,
            last_queried_at, complete
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (provider, dataset, station_id, window_start) DO UPDATE SET
            window_end = excluded.window_end,
            last_queried_at = excluded.last_queried_at,
            complete = excluded.complete
        """,
        (
            window.provider,
            window.dataset,
            window.station_id,
            window.start,
            window.end,
            coverage.last_queried_at,
            coverage.complete,
        ),
    )


def station_names(conn: Connection, dataset: Dataset) -> dict[str, str | None]:
    """Return the name of every station in its latest stored row, by identifier.

    It is None until the station has a row.
    """
    rows = conn.execute(
        """
        SELECT station_id, (
            SELECT raw ->> %(name_field)s
            FROM observations
            WHERE provider = %(provider)s AND dataset = %(dataset)s
              AND observations.station_id = station.station_id
            ORDER BY observed_at DESC
            LIMIT 1
        )
        FROM unnest(%(station_ids)s::text[]) WITH ORDINALITY AS station (station_id, position)
        ORDER BY position
        """,
        {
            "name_field": dataset.station_name_field,
            "provider": dataset.provider,
            "dataset": dataset.name,
            "station_ids": list(dataset.station_ids),
        },
    )
    return dict(rows.fetchall())


def read(
    conn: Connection, dataset: Dataset, query: Query, now: datetime
) -> list[StationData]:
    """Return what a query asks for, station by station and in its order.

    Only the elapsed part of the range contributes points. `now` is UTC.
    """
    if query.start >= now:
        return [
            StationData(
                station_id,
                dict.fromkeys(query.fields),
                [],
                dict.fromkeys(query.fields, 0),
                0,
            )
            for station_id in query.station_ids
        ]
    if query.end > now:
        query = replace(query, end=now)
    read_station = (
        _read_measurements if query.aggregation == Aggregation.NONE else _read_means
    )
    return [
        read_station(conn, dataset, station_id, query)
        for station_id in query.station_ids
    ]


def _read_measurements(
    conn: Connection, dataset: Dataset, station_id: str, query: Query
) -> StationData:
    """Count valid readings as we collect the station's measurements in time order."""
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT observed_at, temperature, pressure, wind_speed
            FROM observations
            WHERE provider = %s AND dataset = %s AND station_id = %s
              AND observed_at >= %s AND observed_at < %s
            ORDER BY observed_at
            """,
            (dataset.provider, dataset.name, station_id, query.start, query.end),
        )
        points = []
        latest: dict[Field, datetime | None] = dict.fromkeys(query.fields)
        samples = dict.fromkeys(query.fields, 0)
        for row in cursor:
            values = {f: row[f] for f in query.fields}
            for field, value in values.items():
                if value is not None:
                    latest[field] = row["observed_at"]
                    samples[field] += 1
            points.append(Point(row["observed_at"], values, samples=None))

    # Round both UTC endpoints up to the sampling grid, as in _read_means.
    interval = dataset.sample_interval
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    start = query.start + (epoch - query.start) % interval
    end = query.end + (epoch - query.end) % interval
    return StationData(station_id, latest, points, samples, (end - start) // interval)


def _read_means(
    conn: Connection, dataset: Dataset, station_id: str, query: Query
) -> StationData:
    """Return Madrid buckets, total sample counts and the last valid time per field."""
    unit, step = BUCKETS[query.aggregation]
    with conn.cursor(row_factory=dict_row) as cursor:
        # The time zone is explicit in every function that cuts or adds time, so
        # days have 23 or 25 hours when the clocks change.
        cursor.execute(
            """
            WITH means AS (
                SELECT
                    date_trunc(%(unit)s, observed_at, %(zone)s) AS bucket,
                    max(observed_at) FILTER (WHERE temperature IS NOT NULL) AS latest_temperature,
                    max(observed_at) FILTER (WHERE pressure IS NOT NULL) AS latest_pressure,
                    max(observed_at) FILTER (WHERE wind_speed IS NOT NULL) AS latest_wind_speed,
                    avg(temperature) AS temperature,
                    avg(pressure) AS pressure,
                    avg(wind_speed) AS wind_speed,
                    count(temperature) AS temperature_samples,
                    count(pressure) AS pressure_samples,
                    count(wind_speed) AS wind_speed_samples
                FROM observations
                WHERE provider = %(provider)s AND dataset = %(dataset)s
                  AND station_id = %(station_id)s
                  AND observed_at >= %(start)s AND observed_at < %(end)s
                GROUP BY bucket
            )
            SELECT
                bucket,
                latest_temperature,
                latest_pressure,
                latest_wind_speed,
                -- Count grid instants in [start, end) using the next Madrid
                -- boundary. Rounding both ends up also handles partial buckets.
                greatest(0,
                    ceil(extract(epoch FROM
                        lead(bucket, 1, %(end)s) OVER (ORDER BY bucket)
                    ) / %(seconds)s)
                    - ceil(extract(epoch FROM greatest(bucket, %(start)s)) / %(seconds)s)
                )::int AS expected_samples,
                temperature,
                pressure,
                wind_speed,
                coalesce(temperature_samples, 0) AS temperature_samples,
                coalesce(pressure_samples, 0) AS pressure_samples,
                coalesce(wind_speed_samples, 0) AS wind_speed_samples
            FROM generate_series(
                date_trunc(%(unit)s, %(start)s, %(zone)s),
                %(end)s,
                %(step)s::interval,
                %(zone)s
            ) AS bucket
            LEFT JOIN means USING (bucket)
            WHERE bucket < %(end)s
            ORDER BY bucket
            """,
            {
                "unit": unit,
                "step": step,
                "zone": config.LOCAL_TIME_ZONE.key,
                "provider": dataset.provider,
                "dataset": dataset.name,
                "station_id": station_id,
                "start": query.start,
                "end": query.end,
                "seconds": int(dataset.sample_interval.total_seconds()),
            },
        )
        points = []
        samples = dict.fromkeys(query.fields, 0)
        expected = 0
        latest: dict[Field, datetime | None] = dict.fromkeys(query.fields)
        for row in cursor:
            expected += row["expected_samples"]
            for field in query.fields:
                samples[field] += row[f"{field}_samples"]
                if row[f"latest_{field}"] is not None:
                    latest[field] = row[f"latest_{field}"]
            points.append(
                Point(
                    row["bucket"],
                    {f: row[f] for f in query.fields},
                    expected_samples=row["expected_samples"],
                    samples={f: row[f"{f}_samples"] for f in query.fields},
                )
            )
        return StationData(station_id, latest, points, samples, expected)
