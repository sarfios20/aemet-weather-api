"""Made-up measurements, given in Madrid time."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from weather import store
from weather.config import LOCAL_TIME_ZONE
from weather.datasets import AEMET_ANTARTIDA
from weather.models import Download, Observation, Window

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
    name: str = "JCI Estacion meteorologica",
) -> None:
    """Save a window with a row every 10 minutes, between two Madrid times.

    `temperature` receives the number of the row, starting from 0.
    `name` is what AEMET calls the station in every row.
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
            window.start + timedelta(minutes=10 * i),
            temperature(i),
            990.0,
            None,
            {"nombre": name},
        )
        for i in range(rows)
    ]
    session.save(window, Download(observations, complete=True), NOW)
