"""What a client asks for: whether it is valid, and its dates in UTC."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from weather import config
from weather.datasets import AEMET_ANTARTIDA

# fromisoformat accepts abbreviated times and normalizes offsets such as +01:60.
DATETIME_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
    r"(?:Z|[+-]\d{2}:[0-5]\d)?",
    re.ASCII,
)


class Aggregation(StrEnum):
    NONE = "none"
    HOURLY = "hourly"
    DAILY = "daily"
    MONTHLY = "monthly"


class Field(StrEnum):
    TEMPERATURE = "temperature"
    PRESSURE = "pressure"
    WIND_SPEED = "wind_speed"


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
    _validate_range(local_start, local_end)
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
        value = (
            datetime.fromisoformat(text) if DATETIME_PATTERN.fullmatch(text) else None
        )
    except ValueError:
        value = None
    if value is None:
        raise InvalidQuery(
            f"{name} must look like 2026-01-31T00:00:00, optionally followed by "
            f"Z or an offset such as +01:00, got {text!r}"
        )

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


def _validate_range(start: datetime, end: datetime) -> None:
    """Check a range whose two ends are in Madrid time."""
    if start.astimezone(UTC) >= end.astimezone(UTC):
        raise InvalidQuery("start must be before end")
    first = config.AEMET_ANTARTIDA_FIRST_MONTH
    if start < first:
        raise InvalidQuery(
            f"start cannot be before {first.isoformat()}, when this archive begins"
        )
