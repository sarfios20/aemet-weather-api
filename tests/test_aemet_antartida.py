import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from weather.models import Coverage, Window
from weather.sources.aemet_antartida import AemetAntartida
from weather.sources.errors import (
    InvalidCredentials,
    RateLimited,
    SourceError,
    SourceUnavailable,
)

NOW = datetime(2026, 12, 22, 6, 0, 10, tzinfo=UTC)
START = datetime(2026, 1, 1, tzinfo=UTC)
JANUARY = Window("aemet", "antartida", "89064", START, datetime(2026, 2, 1, tzinfo=UTC))
# Recorded from AEMET on 2026-12-22: two normal rows and one without
# temperature or pressure.
ROWS = json.loads(
    Path(__file__).with_name("data").joinpath("aemet_antartida_89064.json").read_text()
)
DATA_URL = "https://opendata.aemet.es/opendata/sh/example"
LINK = {"descripcion": "exito", "estado": 200, "datos": DATA_URL}


def source(answer: Callable[[httpx.Request], httpx.Response]) -> AemetAntartida:
    """The source, with `answer` in place of AEMET."""
    client = httpx.Client(transport=httpx.MockTransport(answer))
    return AemetAntartida("secret", client)


def sending(rows: object) -> AemetAntartida:
    """The source, when AEMET sends the link and then these rows."""
    return source(
        lambda request: httpx.Response(
            200, json=rows if request.url == DATA_URL else LINK
        )
    )


def test_first_load_asks_for_every_month_most_recent_first() -> None:
    windows = sending([]).pending([], NOW)

    assert len(windows) == 72  # 36 months, 2 stations
    december = datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    assert [(w.station_id, w.start, w.end) for w in windows[:2]] == [
        ("89064", *december),
        ("89070", *december),
    ]
    assert windows[-1].start == datetime(2024, 1, 1, tzinfo=UTC)
    assert windows[-1].end == datetime(2024, 2, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("complete", "last_queried_at", "due"),
    [
        pytest.param(False, NOW - timedelta(hours=6), False, id="incomplete, today"),
        # Yesterday's job started 30 seconds later than today's.
        pytest.param(
            False,
            NOW - timedelta(days=1) + timedelta(seconds=30),
            True,
            id="incomplete, yesterday",
        ),
        pytest.param(True, NOW - timedelta(days=6), False, id="complete, 6 days"),
        pytest.param(True, NOW - timedelta(days=7), True, id="complete, 7 days"),
    ],
)
def test_when_a_month_is_asked_for_again(
    complete: bool, last_queried_at: datetime, due: bool
) -> None:
    coverage = [Coverage(JANUARY, last_queried_at, complete)]

    assert (JANUARY in sending([]).pending(coverage, NOW)) is due


def test_rows_are_translated() -> None:
    download = sending(ROWS).fetch(JANUARY)

    assert [
        (o.observed_at, o.temperature, o.pressure, o.wind_speed)
        for o in download.observations
    ] == [
        (START, 1.1, 993.0, 3.6),
        (START + timedelta(minutes=10), 1.1, 993.0, 3.2),
        (datetime(2026, 1, 15, 16, tzinfo=UTC), None, None, 2.5),
    ]
    assert [o.raw for o in download.observations] == ROWS
    assert not download.complete


def test_the_request_leaves_out_the_next_month_and_protects_the_key() -> None:
    requests = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=ROWS if request.url == DATA_URL else LINK)

    source(answer).fetch(JANUARY)

    api, data = requests
    assert api.url.path.endswith(
        "/fechaini/2026-01-01T00:00:00UTC/fechafin/2026-01-31T23:59:59UTC/estacion/89064"
    )
    assert api.headers["api_key"] == "secret"
    assert "secret" not in str(api.url)
    assert "api_key" not in data.headers


@pytest.mark.parametrize(("missing_rows", "complete"), [(0, True), (1, False)])
def test_a_month_is_complete_when_every_row_arrives(
    missing_rows: int, complete: bool
) -> None:
    rows = [
        ROWS[0] | {"fhora": (START + timedelta(minutes=10 * i)).isoformat()}
        for i in range(4464 - missing_rows)
    ]

    assert sending(rows).fetch(JANUARY).complete is complete


def test_no_data_is_an_empty_month() -> None:
    no_data = {
        "descripcion": "No hay datos que satisfagan esos criterios",
        "estado": 404,
    }

    download = source(lambda _: httpx.Response(200, json=no_data)).fetch(JANUARY)

    assert list(download.observations) == []
    assert not download.complete


def estado(status: int) -> httpx.Response:
    """An error inside an HTTP 200, as AEMET sends some of them."""
    return httpx.Response(200, json={"descripcion": "error", "estado": status})


@pytest.mark.parametrize(
    ("response", "error"),
    [
        pytest.param(httpx.Response(503), SourceUnavailable, id="503"),
        pytest.param(estado(500), SourceUnavailable, id="estado 500"),
        pytest.param(
            httpx.Response(200, text="<html>"), SourceUnavailable, id="not JSON"
        ),
        pytest.param(httpx.Response(429), RateLimited, id="429"),
        pytest.param(estado(429), RateLimited, id="estado 429"),
        pytest.param(httpx.Response(401), InvalidCredentials, id="401"),
        pytest.param(estado(400), SourceError, id="estado 400"),
        pytest.param(httpx.Response(200, json={}), SourceError, id="other JSON"),
    ],
)
def test_each_failure_has_its_error(
    response: httpx.Response, error: type[SourceError]
) -> None:
    with pytest.raises(SourceError) as raised:
        source(lambda _: response).fetch(JANUARY)

    assert raised.type is error


def test_a_timeout_is_temporary() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(SourceUnavailable):
        source(answer).fetch(JANUARY)


def test_data_that_is_not_a_list_is_not_an_empty_month() -> None:
    with pytest.raises(SourceError, match="expected a list"):
        sending({}).fetch(JANUARY)


def test_rows_from_another_station_are_rejected() -> None:
    with pytest.raises(SourceError, match="asked for 89064, got 89070"):
        sending([ROWS[0] | {"identificacion": "89070"}]).fetch(JANUARY)


def test_an_unknown_value_is_not_taken_as_missing() -> None:
    with pytest.raises(SourceError, match="temp is not a number: 'Ip'"):
        sending([ROWS[0] | {"temp": "Ip"}]).fetch(JANUARY)
