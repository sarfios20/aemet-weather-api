import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from weather.query import Aggregation, Field, InvalidQuery, Query, parse_query


def query(
    start: str = "2026-01-01T00:00:00",
    end: str = "2026-01-02T00:00:00",
    *,
    station_ids: tuple[str, ...] = ("89064",),
    aggregation: Aggregation = Aggregation.DAILY,
    fields: tuple[Field, ...] = (),
) -> Query:
    return parse_query(
        station_ids=station_ids,
        start=start,
        end=end,
        aggregation=aggregation,
        fields=fields,
    )


@pytest.fixture(params=["UTC", "Europe/Madrid", "Asia/Tokyo"])
def server_time_zone(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("server_time_zone")
@pytest.mark.parametrize(
    ("start", "expected"),
    [
        pytest.param("2026-01-01T00:00:00", (2025, 12, 31, 23), id="Madrid, winter"),
        pytest.param("2026-07-01T00:00:00", (2026, 6, 30, 22), id="Madrid, summer"),
        pytest.param("2026-07-01T00:00:00+05:00", (2026, 6, 30, 19), id="+05:00"),
        pytest.param("2026-07-01T00:00:00 05:00", (2026, 6, 30, 19), id="+ as a space"),
        pytest.param("2026-07-01T00:00:00Z", (2026, 7, 1, 0), id="UTC"),
    ],
)
def test_dates_are_converted_to_utc(start: str, expected: tuple[int, ...]) -> None:
    assert query(start, "2026-08-01T00:00:00").start == datetime(*expected, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "end", "utc_start", "utc_end", "hours"),
    [
        pytest.param(
            "2026-03-29T00:00:00",
            "2026-03-30T00:00:00",
            datetime(2026, 3, 28, 23, tzinfo=UTC),
            datetime(2026, 3, 29, 22, tzinfo=UTC),
            23,
            id="start of summer time",
        ),
        pytest.param(
            "2026-10-25T00:00:00",
            "2026-10-26T00:00:00",
            datetime(2026, 10, 24, 22, tzinfo=UTC),
            datetime(2026, 10, 25, 23, tzinfo=UTC),
            25,
            id="end of summer time",
        ),
    ],
)
def test_the_days_of_the_challenge_have_23_and_25_hours(
    start: str, end: str, utc_start: datetime, utc_end: datetime, hours: int
) -> None:
    day = query(start, end)

    assert (day.start, day.end) == (utc_start, utc_end)
    assert day.end - day.start == timedelta(hours=hours)


@pytest.mark.parametrize(
    "local_time",
    [
        pytest.param("2026-10-25T02:00:00", id="first repeated second"),
        pytest.param("2026-10-25T02:59:59", id="last repeated second"),
        pytest.param("2026-03-29T02:00:00", id="first skipped second"),
        pytest.param("2026-03-29T02:59:59", id="last skipped second"),
    ],
)
def test_a_time_that_happens_twice_or_never_needs_an_offset(local_time: str) -> None:
    with pytest.raises(InvalidQuery, match="add an offset"):
        query(local_time, "2026-12-01T00:00:00")


@pytest.mark.parametrize(
    ("start", "utc_hour"),
    [
        pytest.param("2026-10-25T02:00:00+02:00", 0, id="first 02:00"),
        pytest.param("2026-10-25T02:00:00+01:00", 1, id="second 02:00"),
        pytest.param("2026-10-25T03:00:00", 2, id="03:00 happens once"),
    ],
)
def test_the_repeated_hour_can_be_asked_for(start: str, utc_hour: int) -> None:
    result = query(start, "2026-10-26T00:00:00")

    assert result.start == datetime(2026, 10, 25, utc_hour, tzinfo=UTC)


def test_a_range_can_be_inside_the_repeated_hour() -> None:
    result = query("2026-10-25T02:30:00+02:00", "2026-10-25T02:10:00+01:00")

    assert result.end - result.start == timedelta(minutes=40)


@pytest.mark.parametrize(
    ("aggregation", "last_end", "too_late"),
    [
        # October has an hour more than 31 days of 24 hours.
        (Aggregation.NONE, "2026-11-01T00:00:00", "2026-11-01T00:00:01"),
        (Aggregation.HOURLY, "2027-10-02T00:00:00", "2027-10-02T00:00:01"),
        (Aggregation.DAILY, "2036-10-08T00:00:00", "2036-10-08T00:00:01"),
        (Aggregation.MONTHLY, "2036-10-08T00:00:00", "2036-10-08T00:00:01"),
    ],
)
def test_the_longest_range(
    aggregation: Aggregation, last_end: str, too_late: str
) -> None:
    query("2026-10-01T00:00:00", last_end, aggregation=aggregation)

    with pytest.raises(InvalidQuery, match="days at most"):
        query("2026-10-01T00:00:00", too_late, aggregation=aggregation)


def test_data_starts_with_2024_in_madrid() -> None:
    query("2024-01-01T00:00:00", "2024-01-02T00:00:00")

    with pytest.raises(InvalidQuery, match="no data before 2024-01-01T00:00:00"):
        query("2023-12-31T23:59:59", "2024-01-02T00:00:00")


@pytest.mark.parametrize(
    "text",
    [
        "yesterday",
        "2026-01-01",
        "2026-01-01 00:00:00",
        "2026-02-30T00:00:00",
        "1767225600",
        "0001-01-01T00:00:00+05:00",
    ],
)
def test_a_bad_date_is_the_clients_mistake(text: str) -> None:
    with pytest.raises(InvalidQuery, match="start"):
        query(text)


def test_start_must_be_before_end() -> None:
    with pytest.raises(InvalidQuery, match="start must be before end"):
        query("2026-01-02T00:00:00", "2026-01-02T00:00:00")


def test_an_unknown_station_lists_the_known_ones() -> None:
    with pytest.raises(InvalidQuery, match="'1234', use: 89064, 89070"):
        query(station_ids=("89064", "1234"))


def test_repeated_stations_and_fields_are_returned_once() -> None:
    result = query(
        station_ids=("89070", "89070"), fields=(Field.WIND_SPEED, Field.WIND_SPEED)
    )

    assert result.station_ids == ("89070",)
    assert result.fields == (Field.WIND_SPEED,)
    assert query().fields == (Field.TEMPERATURE, Field.PRESSURE, Field.WIND_SPEED)
