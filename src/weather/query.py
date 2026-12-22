"""What a client asks for: whether it is valid, and its dates in UTC."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from weather import config
from weather.datasets import AEMET_ANTARTIDA


class Aggregation(StrEnum):
    NONE = "none"
    HOURLY = "hourly"
    DAILY = "daily"
    MONTHLY = "monthly"


class Field(StrEnum):
    TEMPERATURE = "temperature"
    PRESSURE = "pressure"
    WIND_SPEED = "wind_speed"


MAX_DAYS = {
    Aggregation.NONE: config.MAX_DAYS_WITHOUT_AGGREGATION,
    Aggregation.HOURLY: config.MAX_DAYS_HOURLY,
    Aggregation.DAILY: config.MAX_DAYS_DAILY_OR_MONTHLY,
    Aggregation.MONTHLY: config.MAX_DAYS_DAILY_OR_MONTHLY,
}


class InvalidQuery(Exception):
    """The client asked for something we cannot answer. The message is for them."""


@dataclass(frozen=True)
class Query:
    """A valid request. Create it with `parse_query`."""

    station_ids: Sequence[str]
    start: datetime  # in UTC, included
    end: datetime  # in UTC, not included
    aggregation: Aggregation
    fields: Sequence[Field]


def parse_query(
    *,
    station_ids: Sequence[str],
    start: str,
    end: str,
    aggregation: Aggregation,
    fields: Sequence[Field],
) -> Query:
    """Check a request and convert its dates to UTC.

    `station_ids` must have at least one. Without `fields`, all of them are
    returned. Raises InvalidQuery.
    """
    for station_id in station_ids:
        if station_id not in AEMET_ANTARTIDA.station_ids:
            available = ", ".join(AEMET_ANTARTIDA.station_ids)
            raise InvalidQuery(f"unknown station {station_id!r}, use: {available}")

    local_start = _parse_local("start", start)
    local_end = _parse_local("end", end)
    _validate_range(local_start, local_end, aggregation)
    return Query(
        station_ids=tuple(dict.fromkeys(station_ids)),  # without repeated ones
        start=local_start.astimezone(UTC),
        end=local_end.astimezone(UTC),
        aggregation=aggregation,
        fields=tuple(f for f in Field if f in fields) or tuple(Field),
    )


def _parse_local(name: str, text: str) -> datetime:
    """Read an ISO 8601 datetime and return it in Madrid time."""
    # A "+" that is not encoded in a URL arrives as a space.
    text = text.replace(" ", "+")
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        value = None
    # fromisoformat also takes a date alone, or any character instead of the T.
    if value is None or "T" not in text:
        raise InvalidQuery(f"{name} must look like 2026-01-31T00:00:00, got {text!r}")

    if value.tzinfo is None:
        value = value.replace(tzinfo=config.LOCAL_TIME_ZONE)
        # `fold` chooses between the two offsets around a clock change. They only
        # differ if the time happens twice, or if it is skipped.
        if value.utcoffset() != value.replace(fold=1).utcoffset():
            raise InvalidQuery(
                f"{name} {text} happens twice or never in {config.LOCAL_TIME_ZONE}, "
                "because the clocks change: add an offset, such as +01:00"
            )
    try:
        return value.astimezone(UTC).astimezone(config.LOCAL_TIME_ZONE)
    except OverflowError:
        raise InvalidQuery(f"{name} is out of range: {text}") from None


def _validate_range(start: datetime, end: datetime, aggregation: Aggregation) -> None:
    """Check a range whose two ends are in Madrid time."""
    if start.astimezone(UTC) >= end.astimezone(UTC):
        raise InvalidQuery("start must be before end")
    first = config.AEMET_ANTARTIDA_FIRST_MONTH
    if start < first:
        raise InvalidQuery(f"there is no data before {first.isoformat()}")
    # Two datetimes in the same zone are subtracted by the clock on the wall, so
    # the whole of October is 31 days even though it has an extra hour.
    if end - start > timedelta(days=MAX_DAYS[aggregation]):
        raise InvalidQuery(
            f"with aggregation={aggregation} the range can have "
            f"{MAX_DAYS[aggregation]} days at most"
        )
