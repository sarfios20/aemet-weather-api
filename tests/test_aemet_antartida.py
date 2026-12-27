import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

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
MADRID = ZoneInfo("Europe/Madrid")


def madrid_month(month: int) -> Window:
    """A month of 2026, from local midnight to local midnight."""
    start = datetime(2026, month, 1, tzinfo=MADRID).astimezone(UTC)
    end = datetime(2026, month + 1, 1, tzinfo=MADRID).astimezone(UTC)
    return Window("aemet", "antartida", "89064", start, end)


JANUARY = madrid_month(1)
STALE = [Coverage(JANUARY, JANUARY.end, True)]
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


def test_first_load_prioritizes_the_explorer_month_only_once() -> None:
    api = sending([])
    windows = api.pending([], NOW)
    assert [(w.station_id, w.start) for w in windows[:2]] == [
        ("89064", JANUARY.start),
        ("89070", JANUARY.start),
    ]
    assert len(set(windows)) == len(windows) == 72
    refresh = api.pending(STALE, NOW)
    assert windows[2:] == [w for w in refresh if w.start != JANUARY.start]


def test_refresh_asks_for_every_due_month_most_recent_first() -> None:
    windows = sending([]).pending(STALE, NOW)

    assert len(windows) == 72  # 36 months, 2 stations
    # Midnight in Madrid is 23:00 UTC of the day before.
    december = (
        datetime(2026, 11, 30, 23, tzinfo=UTC),
        datetime(2026, 12, 31, 23, tzinfo=UTC),
    )
    assert [(w.station_id, w.start, w.end) for w in windows[:2]] == [
        ("89064", *december),
        ("89070", *december),
    ]
    assert windows[-1].start == datetime(2023, 12, 31, 23, tzinfo=UTC)
    assert windows[-1].end == datetime(2024, 1, 31, 23, tzinfo=UTC)


def test_months_have_no_gaps_or_overlaps_across_dst() -> None:
    windows = [w for w in sending([]).pending(STALE, NOW) if w.station_id == "89064"]

    for later, earlier in pairwise(windows):
        assert earlier.end == later.start


def test_a_new_month_starts_at_midnight_in_madrid() -> None:
    before = datetime(2026, 12, 31, 22, 59, tzinfo=UTC)
    after = datetime(2026, 12, 31, 23, 0, tzinfo=UTC)

    assert sending([]).pending(STALE, before)[0].end == after
    assert sending([]).pending(STALE, after)[0].start == after


@pytest.mark.parametrize(
    ("months_back", "complete", "hours"),
    [
        (0, False, 2),
        (1, False, 12),
        (1, True, 12),
        (2, False, 24),
        (2, True, 7 * 24),
        (11, False, 7 * 24),
        (11, True, 30 * 24),
    ],
)
def test_refresh_uses_utc_cycles(months_back: int, complete: bool, hours: int) -> None:
    api = sending([])
    window = api.pending(STALE, NOW)[months_back * 2]
    # Saving a little later last time must not skip this run.
    saved = NOW - timedelta(hours=hours) + timedelta(seconds=30)
    coverage = [Coverage(window, saved, complete)]
    assert window not in api.pending(coverage, NOW - timedelta(minutes=1))
    assert window in api.pending(coverage, NOW)


def test_age_is_measured_from_the_end_of_the_month() -> None:
    boundary = JANUARY.end + timedelta(days=90)
    coverage = [Coverage(JANUARY, boundary - timedelta(days=2), False)]
    api = sending([])
    assert JANUARY in api.pending(coverage, boundary - timedelta(seconds=1))
    assert JANUARY not in api.pending(coverage, boundary)


def test_december_switches_to_previous_month_at_madrid_midnight() -> None:
    api = sending([])
    december = api.pending(STALE, NOW)[0]
    coverage = [Coverage(december, december.end - timedelta(hours=3), False)]
    assert december in api.pending(coverage, december.end - timedelta(seconds=1))
    assert december not in api.pending(coverage, december.end)


def test_rows_are_translated() -> None:
    download = sending(ROWS).fetch(JANUARY)

    assert [
        (o.observed_at, o.temperature, o.pressure, o.wind_speed)
        for o in download.observations
    ] == [
        (datetime(2026, 1, 1, 0, 0, tzinfo=UTC), 1.1, 993.0, 3.6),
        (datetime(2026, 1, 1, 0, 10, tzinfo=UTC), 1.1, 993.0, 3.2),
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
        "/fechaini/2025-12-31T23:00:00UTC/fechafin/2026-01-31T22:59:59UTC/estacion/89064"
    )
    assert api.headers["api_key"] == "secret"
    assert "secret" not in str(api.url)
    assert "api_key" not in data.headers


@pytest.mark.parametrize(
    ("month", "expected_rows"),
    [
        pytest.param(1, 4464, id="January"),
        pytest.param(3, 4458, id="March, one hour less"),
        pytest.param(10, 4470, id="October, one hour more"),
    ],
)
def test_a_month_is_complete_when_every_row_arrives(
    month: int, expected_rows: int
) -> None:
    window = madrid_month(month)
    rows = [
        ROWS[0] | {"fhora": (window.start + timedelta(minutes=10 * i)).isoformat()}
        for i in range(expected_rows)
    ]

    assert sending(rows).fetch(window).complete
    assert not sending(rows[:-1]).fetch(window).complete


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


@pytest.mark.parametrize("time", ["00:01:00", "00:10:01", "00:10:00.000001"])
def test_off_grid_readings_are_rejected(time: str) -> None:
    timestamp = f"2026-01-01T{time}Z"
    with pytest.raises(SourceError, match="off the sampling grid") as error:
        sending([ROWS[0] | {"fhora": timestamp}]).fetch(JANUARY)
    assert timestamp in str(error.value)


@pytest.mark.parametrize("value", [True, False])
def test_booleans_are_not_measurements(value: bool) -> None:
    with pytest.raises(SourceError, match=f"vel is not a number: {value}"):
        sending([ROWS[0] | {"vel": value}]).fetch(JANUARY)
