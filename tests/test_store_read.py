from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from psycopg import Connection

from weather import store
from weather.config import LOCAL_TIME_ZONE
from weather.datasets import AEMET_ANTARTIDA
from weather.models import Download, Observation, Window
from weather.query import Aggregation, Field, Query, parse_query

NOW = datetime(2027, 1, 1, tzinfo=UTC)
STATION = "89064"


def madrid(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=LOCAL_TIME_ZONE)


def save(
    session: store.SyncSession,
    start: str,
    end: str,
    temperature: Callable[[int], float | None] = lambda i: 1.0,
    *,
    station_id: str = STATION,
) -> None:
    """Save a window with a row every 10 minutes, between two Madrid times.

    `temperature` receives the number of the row, starting from 0.
    """
    window = Window(
        AEMET_ANTARTIDA.provider,
        AEMET_ANTARTIDA.name,
        station_id,
        madrid(start).astimezone(UTC),
        madrid(end).astimezone(UTC),
    )
    rows = (window.end - window.start) // timedelta(minutes=10)
    observations = [
        Observation(
            window.start + timedelta(minutes=10 * i), temperature(i), 990.0, None, {}
        )
        for i in range(rows)
    ]
    session.save(window, Download(observations, complete=True), NOW)


def query(start: str, end: str, aggregation: str, *fields: Field) -> Query:
    return parse_query(
        station_ids=[STATION],
        start=start,
        end=end,
        aggregation=Aggregation(aggregation),
        fields=fields,
    )


def read(conn: Connection, asked: Query, now: datetime = NOW) -> store.StationData:
    """Read the only station of a query."""
    [data] = store.read(conn, AEMET_ANTARTIDA, asked, now)
    return data


def labels(data: store.StationData) -> list[str]:
    return [p.starts_at.astimezone(LOCAL_TIME_ZONE).isoformat() for p in data.points]


def temperatures(data: store.StationData) -> list[float | None]:
    return [p.values[Field.TEMPERATURE] for p in data.points]


def samples(data: store.StationData) -> list[int]:
    return [p.samples[Field.TEMPERATURE] for p in data.points]


@pytest.mark.parametrize("server_zone", ["UTC", "Europe/Madrid", "Asia/Tokyo"])
def test_the_repeated_hour_is_two_buckets(
    conn: Connection, session: store.SyncSession, server_zone: str
) -> None:
    conn.execute(f"SET timezone TO '{server_zone}'")
    # Rows 0 to 5 are the first hour, 6 to 11 the second one, and so on.
    save(session, "2026-10-25T01:00:00", "2026-10-25T04:00:00", lambda i: i // 6)

    data = read(conn, query("2026-10-25T01:00:00", "2026-10-25T04:00:00", "hourly"))

    assert labels(data) == [
        "2026-10-25T01:00:00+02:00",
        "2026-10-25T02:00:00+02:00",
        "2026-10-25T02:00:00+01:00",
        "2026-10-25T03:00:00+01:00",
    ]
    assert temperatures(data) == [0, 1, 2, 3]


def test_the_skipped_hour_has_no_bucket(
    conn: Connection, session: store.SyncSession
) -> None:
    save(session, "2026-03-29T01:00:00", "2026-03-29T04:00:00", lambda i: i // 6)

    data = read(conn, query("2026-03-29T01:00:00", "2026-03-29T04:00:00", "hourly"))

    assert labels(data) == ["2026-03-29T01:00:00+01:00", "2026-03-29T03:00:00+02:00"]
    assert temperatures(data) == [0, 1]


@pytest.mark.parametrize("server_zone", ["UTC", "Europe/Madrid", "Asia/Tokyo"])
@pytest.mark.parametrize(
    ("start", "end", "aggregation", "expected"),
    [
        pytest.param(
            "2026-03-28T00:00:00",
            "2026-03-31T00:00:00",
            "daily",
            {
                "2026-03-28T00:00:00+01:00": 24 * 6,
                "2026-03-29T00:00:00+01:00": 23 * 6,
                "2026-03-30T00:00:00+02:00": 24 * 6,
            },
            id="day of 23 hours",
        ),
        pytest.param(
            "2026-10-24T00:00:00",
            "2026-10-27T00:00:00",
            "daily",
            {
                "2026-10-24T00:00:00+02:00": 24 * 6,
                "2026-10-25T00:00:00+02:00": 25 * 6,
                "2026-10-26T00:00:00+01:00": 24 * 6,
            },
            id="day of 25 hours",
        ),
        pytest.param(
            "2026-09-01T00:00:00",
            "2026-12-01T00:00:00",
            "monthly",
            {
                "2026-09-01T00:00:00+02:00": 30 * 24 * 6,
                "2026-10-01T00:00:00+02:00": (31 * 24 + 1) * 6,
                "2026-11-01T00:00:00+01:00": 30 * 24 * 6,
            },
            id="month with an extra hour",
        ),
    ],
)
def test_days_and_months_follow_madrid(
    conn: Connection,
    session: store.SyncSession,
    server_zone: str,
    start: str,
    end: str,
    aggregation: str,
    expected: dict[str, int],
) -> None:
    conn.execute(f"SET timezone TO '{server_zone}'")
    save(session, start, end)

    data = read(conn, query(start, end, aggregation))

    assert dict(zip(labels(data), samples(data), strict=True)) == expected


def test_missing_values_do_not_count(
    conn: Connection, session: store.SyncSession
) -> None:
    # First hour: 3, then five missing values. Second hour: all missing.
    save(
        session,
        "2026-01-01T00:00:00",
        "2026-01-01T02:00:00",
        lambda i: 3.0 if i == 0 else None,
    )

    # The third hour has no rows at all.
    data = read(conn, query("2026-01-01T00:00:00", "2026-01-01T03:00:00", "hourly"))

    assert temperatures(data) == [3.0, None, None]
    assert samples(data) == [1, 0, 0]


def test_a_cut_day_only_uses_the_requested_part(
    conn: Connection, session: store.SyncSession
) -> None:
    save(session, "2026-01-01T00:00:00", "2026-01-02T00:00:00", lambda i: i // 72)

    data = read(conn, query("2026-01-01T12:00:00", "2026-01-01T18:00:00", "daily"))

    assert labels(data) == ["2026-01-01T00:00:00+01:00"]
    assert temperatures(data) == [1]
    assert samples(data) == [36]


def test_without_aggregation_rows_are_returned_as_they_are(
    conn: Connection, session: store.SyncSession
) -> None:
    save(session, "2026-01-01T00:00:00", "2026-01-01T01:00:00", lambda i: i)

    # `start` is included and `end` is not.
    data = read(
        conn,
        query("2026-01-01T00:10:00", "2026-01-01T00:30:00", "none", Field.TEMPERATURE),
    )

    assert data.points == [
        store.Point(
            datetime(2025, 12, 31, 23, 10, tzinfo=UTC), {Field.TEMPERATURE: 1.0}, None
        ),
        store.Point(
            datetime(2025, 12, 31, 23, 20, tzinfo=UTC), {Field.TEMPERATURE: 2.0}, None
        ),
    ]


@pytest.mark.parametrize("aggregation", ["none", "daily"])
def test_each_station_has_its_own_data(
    conn: Connection, session: store.SyncSession, aggregation: str
) -> None:
    day = ("2026-01-01T00:00:00", "2026-01-02T00:00:00")
    save(session, *day, lambda i: 1.0)
    save(session, *day, lambda i: 99.0, station_id="89070")
    asked = replace(query(*day, aggregation), station_ids=("89070", "89064"))

    second, first = store.read(conn, AEMET_ANTARTIDA, asked, NOW)

    assert (second.station_id, set(temperatures(second))) == ("89070", {99.0})
    assert (first.station_id, set(temperatures(first))) == ("89064", {1.0})


def test_what_was_never_downloaded_is_reported(
    conn: Connection, session: store.SyncSession
) -> None:
    save(session, "2026-02-01T00:00:00", "2026-03-01T00:00:00")
    save(session, "2026-04-01T00:00:00", "2026-05-01T00:00:00")

    asked = query("2026-01-15T00:00:00", "2026-06-01T00:00:00", "monthly")
    data = read(conn, asked, now=madrid("2026-05-10T00:00:00").astimezone(UTC))

    assert data.not_loaded == [
        store.Period(madrid("2026-01-15T00:00:00"), madrid("2026-02-01T00:00:00")),
        store.Period(madrid("2026-03-01T00:00:00"), madrid("2026-04-01T00:00:00")),
        # Until now: the future is not something we forgot to download.
        store.Period(madrid("2026-05-01T00:00:00"), madrid("2026-05-10T00:00:00")),
    ]


def test_an_empty_month_already_downloaded_is_not_reported(
    conn: Connection, session: store.SyncSession
) -> None:
    month = ("2026-06-01T00:00:00", "2026-07-01T00:00:00")
    save(session, *month)
    conn.execute("DELETE FROM observations")

    data = read(conn, query(*month, "monthly"))

    assert data.not_loaded == []
    assert temperatures(data) == [None]
