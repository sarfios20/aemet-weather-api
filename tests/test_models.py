from datetime import UTC, datetime, timedelta, timezone

import pytest

from weather.models import Observation, Window

JANUARY = datetime(2026, 1, 1, tzinfo=UTC)
FEBRUARY = datetime(2026, 2, 1, tzinfo=UTC)
NOT_UTC = [
    pytest.param(datetime(2026, 1, 1), id="naive"),  # noqa: DTZ001
    pytest.param(
        datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=1))), id="+01:00"
    ),
]


def window(start: datetime, end: datetime) -> Window:
    return Window("aemet", "antartida", "89064", start, end)


@pytest.mark.parametrize("value", NOT_UTC)
def test_datetimes_that_are_not_utc_are_rejected(value: datetime) -> None:
    with pytest.raises(ValueError, match="start must be in UTC"):
        window(value, FEBRUARY)
    with pytest.raises(ValueError, match="end must be in UTC"):
        window(JANUARY, value)
    with pytest.raises(ValueError, match="observed_at must be in UTC"):
        Observation(value, temperature=1.0, pressure=990.0, wind_speed=5.0, raw={})


@pytest.mark.parametrize("end", [JANUARY, JANUARY - timedelta(days=1)])
def test_window_must_end_after_it_starts(end: datetime) -> None:
    with pytest.raises(ValueError, match="start must be before end"):
        window(JANUARY, end)
