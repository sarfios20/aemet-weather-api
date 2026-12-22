"""The data that sources produce and the store saves."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class Window:
    """A period of one station that is downloaded and saved as a unit.

    `start` is included and `end` is not, so consecutive windows do not overlap.
    Both must be in UTC.
    """

    provider: str
    dataset: str
    station_id: str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        _require_utc("start", self.start)
        _require_utc("end", self.end)
        if self.start >= self.end:
            raise ValueError(f"start must be before end: {self.start} >= {self.end}")


@dataclass(frozen=True)
class Observation:
    """One measurement. The window it was downloaded in says which station it is from.

    `observed_at` must be in UTC. A value is None when the source did not send it.
    """

    observed_at: datetime
    temperature: float | None  # °C
    pressure: float | None  # hPa
    wind_speed: float | None  # m/s
    raw: Mapping[str, Any]  # the source's row, unmodified

    def __post_init__(self) -> None:
        _require_utc("observed_at", self.observed_at)


@dataclass(frozen=True)
class Download:
    """Everything a source sent for a window."""

    observations: Sequence[Observation]
    complete: bool  # the window has ended and every row arrived


@dataclass(frozen=True)
class Coverage:
    """When a window was last downloaded, and whether it was complete."""

    window: Window
    last_queried_at: datetime
    complete: bool

    def __post_init__(self) -> None:
        _require_utc("last_queried_at", self.last_queried_at)


def _require_utc(name: str, value: datetime) -> None:
    # A naive datetime has no offset (None), so it is rejected too. Python would
    # otherwise read it in the time zone of the server.
    if value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be in UTC: {value!r}")
