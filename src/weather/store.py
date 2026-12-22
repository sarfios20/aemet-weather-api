"""All the queries to Postgres."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from psycopg import Connection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from weather.datasets import Dataset
from weather.models import Coverage, Observation, Window

# Any number works, as long as nothing else in this database uses it.
SYNC_LOCK_ID = 1


class InvalidObservations(Exception):
    """The measurements do not fit the window they were downloaded for."""


@dataclass(frozen=True)
class Change:
    """A stored measurement that the source has corrected."""

    before: Observation
    after: Observation


@dataclass(frozen=True)
class SaveResult:
    """What saving a window did, so that the caller can log it."""

    inserted: int
    changed: Sequence[Change]
    missing: Sequence[Observation]  # stored, but no longer sent by the source


def connect(database_url: str) -> Connection:
    """Open a connection that returns every datetime in UTC.

    It is in autocommit mode: each statement is saved on its own, except inside
    `conn.transaction()`.
    """
    return Connection.connect(database_url, autocommit=True, options="-c timezone=UTC")


def try_sync_lock(conn: Connection) -> bool:
    """Take the lock that only one synchronizer can hold. False if it is taken.

    It is held until `conn` closes, so save over the same connection: if it
    drops, the lock is lost and nothing more can be saved.
    """
    row = conn.execute("SELECT pg_try_advisory_lock(%s)", (SYNC_LOCK_ID,)).fetchone()
    return row[0]


def read_coverage(conn: Connection, dataset: Dataset) -> list[Coverage]:
    """Return every window of the dataset that has been downloaded."""
    rows = conn.execute(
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


def save_window(
    conn: Connection,
    coverage: Coverage,
    observations: Sequence[Observation],
) -> SaveResult:
    """Save everything the source sent for a window, and its coverage row.

    Either everything is saved or nothing is. Measurements that the source no
    longer sends are kept. `observations` may be empty. Raises
    InvalidObservations if a datetime is repeated or outside the window. `conn`
    must come from `connect`, and only one process can be saving at a time.
    """
    window = coverage.window
    _validate_observations(window, observations)
    with conn.transaction():
        stored = _read_observations(conn, window)
        new = [o for o in observations if o.observed_at not in stored]
        changed = [
            Change(before=stored[o.observed_at], after=o)
            for o in observations
            if o.observed_at in stored and stored[o.observed_at] != o
        ]
        sent = {o.observed_at for o in observations}
        missing = [o for o in stored.values() if o.observed_at not in sent]

        _write_observations(conn, window, new + [c.after for c in changed])
        _write_coverage(conn, coverage)
    return SaveResult(inserted=len(new), changed=changed, missing=missing)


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
