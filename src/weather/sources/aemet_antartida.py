"""AEMET's Antarctic stations: which months to download, and how."""

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from weather.config import (
    AEMET_ANTARTIDA_FIRST_MONTH,
    AEMET_ANTARTIDA_RECHECK_COMPLETE_DAYS,
    AEMET_ANTARTIDA_RECHECK_INCOMPLETE_DAYS,
    LOCAL_TIME_ZONE,
)
from weather.datasets import AEMET_ANTARTIDA
from weather.models import Coverage, Download, Observation, Window
from weather.sources.errors import (
    InvalidCredentials,
    RateLimited,
    SourceError,
    SourceUnavailable,
)

URL = (
    "https://opendata.aemet.es/opendata/api/antartida/datos"
    "/fechaini/{start}/fechafin/{end}/estacion/{station_id}"
)
TIME_BETWEEN_ROWS = timedelta(minutes=10)


class AemetAntartida:
    """The source. A window is one station and one calendar month in Madrid."""

    dataset = AEMET_ANTARTIDA

    def __init__(self, api_key: str, client: httpx.Client) -> None:
        self._api_key = api_key
        self._client = client

    def pending(self, coverage: Sequence[Coverage], now: datetime) -> list[Window]:
        """Return the months to download, most recent first. `now` must be in UTC."""
        covered = {c.window: c for c in coverage}
        return [w for w in _windows_until(now) if _is_due(covered.get(w), now)]

    def fetch(self, window: Window) -> Download:
        """Download a month. It takes two requests to AEMET.

        Raises one of the errors in `weather.sources.errors`.
        """
        # AEMET first answers with a temporary link, and the data is there.
        answer = self._get(_url(window), headers={"api_key": self._api_key})
        try:
            status, description = answer["estado"], answer["descripcion"]
            if status == 404:  # "no data", inside an HTTP 200
                return Download(observations=(), complete=False)
            _raise_for_status(status, description)
            rows = self._get(answer["datos"])
            if not isinstance(rows, list):
                raise TypeError(f"expected a list of rows, got {rows!r:.100}")
            observations = [_translate(row, window.station_id) for row in rows]
        except (KeyError, TypeError, ValueError) as error:
            raise SourceError(f"Unexpected AEMET response: {error!r}") from error

        # Rows only exist for the past, so a full month has also ended.
        expected_rows = (window.end - window.start) // TIME_BETWEEN_ROWS
        return Download(observations, complete=len(observations) == expected_rows)

    def _get(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        try:
            response = self._client.get(url, headers=headers)
        except httpx.TransportError as error:
            raise SourceUnavailable(f"AEMET did not answer: {error!r}") from error
        _raise_for_status(response.status_code, "HTTP error")
        try:
            # Not response.json(): it ignores the charset AEMET declares.
            return json.loads(response.text)
        except ValueError as error:
            raise SourceUnavailable("AEMET sent invalid JSON") from error


def _windows_until(now: datetime) -> Iterator[Window]:
    # Local midnight to local midnight, so a month with a clock change has one
    # hour more or less.
    local_now = now.astimezone(LOCAL_TIME_ZONE)
    start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = _next_month(start)
    while start >= AEMET_ANTARTIDA_FIRST_MONTH:
        for station_id in AEMET_ANTARTIDA.station_ids:
            yield Window(
                AEMET_ANTARTIDA.provider,
                AEMET_ANTARTIDA.name,
                station_id,
                start.astimezone(UTC),
                end.astimezone(UTC),
            )
        end = start
        start = (start - timedelta(days=1)).replace(day=1)


def _next_month(month_start: datetime) -> datetime:
    return (month_start + timedelta(days=31)).replace(day=1)


def _is_due(coverage: Coverage | None, now: datetime) -> bool:
    if coverage is None:
        return True
    # Whole days, not hours: the daily job may start a few seconds earlier than
    # the day before.
    days_since_query = (now.date() - coverage.last_queried_at.date()).days
    if coverage.complete:
        return days_since_query >= AEMET_ANTARTIDA_RECHECK_COMPLETE_DAYS
    return days_since_query >= AEMET_ANTARTIDA_RECHECK_INCOMPLETE_DAYS


def _url(window: Window) -> str:
    # AEMET includes the end of the range, and we do not.
    last_second = window.end - timedelta(seconds=1)
    return URL.format(
        start=f"{window.start:%Y-%m-%dT%H:%M:%SUTC}",
        end=f"{last_second:%Y-%m-%dT%H:%M:%SUTC}",
        station_id=window.station_id,
    )


def _raise_for_status(status: int, description: str) -> None:
    if status == 200:
        return
    message = f"AEMET answered {status}: {description}"
    if status in (401, 403):
        raise InvalidCredentials(message)
    if status == 429:
        raise RateLimited(message)
    if status >= 500:
        raise SourceUnavailable(message)
    raise SourceError(message)


def _translate(row: Mapping[str, Any], station_id: str) -> Observation:
    if row["identificacion"] != station_id:
        raise ValueError(f"asked for {station_id}, got {row['identificacion']}")
    return Observation(
        observed_at=datetime.fromisoformat(row["fhora"]),
        temperature=_number(row, "temp"),
        pressure=_number(row, "pres"),
        wind_speed=_number(row, "vel"),
        raw=row,
    )


def _number(row: Mapping[str, Any], field: str) -> float | None:
    value = row[field]
    if value == "NaN":  # how AEMET sends a missing value: as text
        return None
    if not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{field} is not a number: {value!r} at {row['fhora']}")
    return float(value)
