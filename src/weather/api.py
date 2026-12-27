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

from weather import config, logs, store
from weather.datasets import AEMET_ANTARTIDA
from weather.query import Aggregation, Field, InvalidQuery, parse_query

logger = logging.getLogger(__name__)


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

    datetime: AwareDatetime
    temperature: float | None = None
    pressure: float | None = None
    wind_speed: float | None = None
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
    station: str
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
        "/observations",
        # Leaves out the fields that were not requested, but not the null ones.
        response_model_exclude_unset=True,
        responses={503: {"description": "PostgreSQL is unavailable"}},
    )
    def observations(
        request: Request,
        station: Annotated[
            list[str], Query(description="Identifiers: 89064 or 89070. Repeatable.")
        ],
        start: Annotated[
            str, Query(description="Included. Madrid time if it has no offset.")
        ],
        end: Annotated[
            str, Query(description="Not included. Madrid time if it has no offset.")
        ],
        fields: Annotated[
            list[Field],
            Query(
                default_factory=list,
                description="All of them by default. Repeatable.",
            ),
        ],
        aggregation: Aggregation = Aggregation.NONE,
    ) -> Observations:
        query = parse_query(
            station_ids=station,
            start=start,
            end=end,
            aggregation=aggregation,
            fields=fields,
        )
        now = clock()
        with pool.connection() as conn:
            stations = store.read(conn, AEMET_ANTARTIDA, query, now)

        request.state.log = {"rows": sum(len(s.points) for s in stations)}
        return Observations(
            aggregation=aggregation,
            results=[_station_result(s) for s in stations],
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


def _station_result(station: store.StationData) -> StationResult:
    return StationResult(
        station_id=station.station_id,
        station=AEMET_ANTARTIDA.stations[station.station_id],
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
    means = {
        field: None if value is None else round(value, config.MEAN_DECIMALS)
        for field, value in point.values.items()
    }
    assert point.expected_samples is not None
    return Row(
        datetime=datetime_,
        **means,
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
    return {name: query.getlist(name) for name in query}


def main() -> None:
    logs.configure()
    app = create_app(os.environ["DATABASE_URL"])
    # Without its own log configuration, uvicorn uses ours.
    uvicorn.run(
        app, host="0.0.0.0", port=config.API_PORT, log_config=None, access_log=False
    )


if __name__ == "__main__":
    main()
