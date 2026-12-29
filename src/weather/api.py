"""The web API. It only reads from Postgres and never calls AEMET.

Run it with `python -m weather.api`. It needs DATABASE_URL.
"""

import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated

import psycopg
import uvicorn
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel
from pydantic import Field as ModelField

from weather import config, logs, store
from weather.datasets import AEMET_ANTARTIDA
from weather.query import Aggregation, Field, InvalidQuery, parse_query

logger = logging.getLogger(__name__)


STATION_NAME = ModelField(
    description="Name in the latest AEMET reading. Null until there is one."
)


class Station(BaseModel):
    station_id: str
    station: str | None = STATION_NAME


class Samples(BaseModel):
    """Number of non-null readings per requested field."""

    temperature: int | None = None
    pressure: int | None = None
    wind_speed: int | None = None


class SampleCoverage(BaseModel):
    """Percentage of expected readings with a value, null if none were expected."""

    temperature: float | None = None
    pressure: float | None = None
    wind_speed: float | None = None


class Row(BaseModel):
    """A measurement or a mean. Only the requested fields are present."""

    datetime: AwareDatetime = ModelField(
        description="Reading time or start of the interval in Europe/Madrid, with offset."
    )
    temperature: float | None = ModelField(None, description="Air temperature in °C.")
    pressure: float | None = ModelField(None, description="Air pressure in hPa.")
    wind_speed: float | None = ModelField(None, description="Wind speed in m/s.")
    samples: Samples | None = None
    expected_samples: int | None = None
    coverage: SampleCoverage | None = None


class Summary(BaseModel):
    """Sample counts and coverage over the elapsed part of the requested range."""

    expected_samples: int
    samples: Samples
    coverage: SampleCoverage


class StationResult(BaseModel):
    """latest_observed_at gives the last non-null time per requested field in the range."""

    station_id: str
    station: str | None = STATION_NAME
    latest_observed_at: dict[Field, AwareDatetime | None]
    summary: Summary
    data: list[Row]


class Observations(BaseModel):
    aggregation: Aggregation
    results: list[StationResult]


def create_app(
    database_url: str, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> FastAPI:
    pool = store.connection_pool(database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        with pool:
            yield

    app = FastAPI(
        title="Antarctic weather",
        description="Historical measurements from AEMET's Antarctic stations.",
        lifespan=lifespan,
    )
    app.middleware("http")(_log_request)
    app.add_exception_handler(InvalidQuery, _invalid_query)
    app.add_exception_handler(psycopg.OperationalError, _database_unavailable)

    @app.get(
        "/stations",
        summary="List available stations",
        responses={503: {"description": "PostgreSQL is unavailable"}},
    )
    def stations() -> list[Station]:
        """Use each station_id as a station parameter in GET /observations."""
        with pool.connection() as conn:
            names = store.station_names(conn, AEMET_ANTARTIDA)
        return [
            Station(station_id=station_id, station=name)
            for station_id, name in names.items()
        ]

    @app.get(
        "/observations",
        summary="Get ten-minute readings or mean values by station",
        # Leaves out the fields that were not requested, but not the null ones.
        response_model_exclude_unset=True,
        responses={503: {"description": "PostgreSQL is unavailable"}},
    )
    def observations(
        request: Request,
        station: Annotated[
            list[str],
            Query(
                description="89064 (Juan Carlos I) or 89070 (Gabriel de Castilla). Repeat for both.",
                openapi_examples={"Juan Carlos I": {"value": ["89064"]}},
            ),
        ],
        start: Annotated[
            str,
            Query(
                description="Inclusive. Madrid time unless an offset is given.",
                openapi_examples={"Start of January": {"value": "2026-01-01T00:00:00"}},
            ),
        ],
        end: Annotated[
            str,
            Query(
                description="Exclusive. Future periods are omitted.",
                openapi_examples={"Next midnight": {"value": "2026-01-02T00:00:00"}},
            ),
        ],
        fields: Annotated[
            list[Field],
            Query(
                default_factory=list,
                description="Repeat to select fields. Omit for temperature (°C), pressure (hPa) and wind speed (m/s).",
            ),
        ],
        aggregation: Annotated[
            Aggregation,
            Query(description="Choose none for the original ten-minute readings."),
        ] = Aggregation.NONE,
    ) -> Observations:
        """Dates start in January 2024. Use `YYYY-MM-DDTHH:MM:SS` in Madrid time
        or supply an offset. During the repeated hour in October, specify the offset.
        Encode a literal `+` in a URL as `%2B`.

        Means ignore missing values and retain database precision. An empty interval has null means.
        Each station's `summary` gives coverage over the elapsed range.
        Aggregated rows also show coverage per interval. A coverage of 0% means
        no valid readings. Null means no readings were expected.

        **Try a query**

        - [Ten-minute readings](/observations?station=89064&start=2026-01-01T00:00:00&end=2026-01-01T01:00:00)
        - [Compare daily wind speeds](/observations?station=89064&station=89070&start=2026-01-01T00:00:00&end=2026-01-08T00:00:00&fields=wind_speed&aggregation=daily)
        - [Both 02:00 hours in October](/observations?station=89064&start=2025-10-26T01:00:00&end=2025-10-26T04:00:00&aggregation=hourly)
        - [Missing wind readings in July](/observations?station=89070&start=2024-07-01T00:00:00&end=2024-08-01T00:00:00&fields=wind_speed&aggregation=monthly)
        - [Two years of monthly means](/observations?station=89064&start=2024-01-01T00:00:00&end=2026-01-01T00:00:00&aggregation=monthly)
        """
        query = parse_query(
            station_ids=station,
            start=start,
            end=end,
            aggregation=aggregation,
            fields=fields,
        )
        now = clock()
        with pool.connection() as conn:
            names = store.station_names(conn, AEMET_ANTARTIDA)
            stations = store.read(conn, AEMET_ANTARTIDA, query, now)

        request.state.log = {"rows": sum(len(s.points) for s in stations)}
        return Observations(
            aggregation=aggregation,
            results=[_station_result(s, names[s.station_id]) for s in stations],
        )

    # Not in a thread, as the others: it must answer even if they are all waiting
    # for Postgres.
    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        with pool.connection():  # the pool checks it before giving it
            return {"status": "ok"}

    return app


def _station_result(station: store.StationData, name: str | None) -> StationResult:
    return StationResult(
        station_id=station.station_id,
        station=name,
        latest_observed_at={
            field: _to_local(moment) if moment is not None else None
            for field, moment in station.latest_observed_at.items()
        },
        summary=Summary(
            expected_samples=station.expected_samples,
            samples=Samples(**station.samples),
            coverage=_coverage(station.samples, station.expected_samples),
        ),
        data=[_row(point) for point in station.points],
    )


def _coverage(samples: Mapping[Field, int], expected: int) -> SampleCoverage:
    return SampleCoverage(
        **{
            field: round(100 * count / expected, 2) if expected else None
            for field, count in samples.items()
        }
    )


def _row(point: store.Point) -> Row:
    datetime_ = _to_local(point.starts_at)
    if point.samples is None:
        return Row(datetime=datetime_, **point.values)
    assert point.expected_samples is not None
    return Row(
        datetime=datetime_,
        **point.values,
        samples=Samples(**point.samples),
        expected_samples=point.expected_samples,
        coverage=_coverage(point.samples, point.expected_samples),
    )


def _to_local(moment: datetime) -> datetime:
    return moment.astimezone(config.LOCAL_TIME_ZONE)


def _invalid_query(_: Request, error: InvalidQuery) -> JSONResponse:
    # The same shape as the errors that FastAPI finds by itself.
    detail = [{"type": "invalid_query", "loc": ["query"], "msg": str(error)}]
    return JSONResponse({"detail": detail}, status_code=422)


def _database_unavailable(_: Request, error: psycopg.OperationalError) -> JSONResponse:
    logger.error("database unavailable", extra={"data": {"error": str(error)}})
    return JSONResponse(
        {"detail": "The database is not available. Try again later."},
        status_code=503,
        headers={"Retry-After": str(config.RETRY_AFTER_SECONDS)},
    )


async def _log_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Log every request, and answer 500 if something unexpected fails."""
    request_id = str(uuid.uuid4())
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request crashed", extra={"data": {"request_id": request_id}})
        response = JSONResponse({"detail": "Internal error"}, status_code=500)
    response.headers["X-Request-ID"] = request_id

    # Azure calls the health checks every few seconds.
    if response.status_code != 200 or not request.url.path.startswith("/health/"):
        fields = {
            "request_id": request_id,
            "path": request.url.path,
            "parameters": _parameters(request),
            "status": response.status_code,
            "seconds": round(time.monotonic() - started, 3),
        }
        logger.info(
            "request", extra={"data": fields | getattr(request.state, "log", {})}
        )
    return response


def _parameters(request: Request) -> dict[str, Sequence[str]]:
    query = request.query_params
    # Clients may accidentally include credentials in other parameters.
    return {
        name: query.getlist(name)
        for name in ("station", "start", "end", "aggregation", "fields")
        if name in query
    }


def main() -> None:
    logs.configure()
    app = create_app(os.environ["DATABASE_URL"])
    # Without its own log configuration, uvicorn uses ours.
    uvicorn.run(
        app, host="0.0.0.0", port=config.API_PORT, log_config=None, access_log=False
    )


if __name__ == "__main__":
    main()
