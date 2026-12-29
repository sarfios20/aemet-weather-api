import json
from collections.abc import Iterator
from datetime import UTC

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from samples import NOW, madrid, save

from weather import config, store
from weather.api import create_app
from weather.logs import JsonFormatter
from weather.store import SyncSession

DAY = {"start": "2026-01-01T00:00:00", "end": "2026-01-02T00:00:00"}


@pytest.fixture
def client(session: SyncSession, database_url: str) -> Iterator[TestClient]:
    with TestClient(create_app(database_url, clock=lambda: NOW)) as client:
        yield client


def test_every_listed_station_can_be_queried_without_measurements(
    client: TestClient,
) -> None:
    stations = client.get("/stations").json()
    ids = [s["station_id"] for s in stations]
    assert {"89064", "89070"} <= set(ids)

    response = client.get("/observations", params=DAY | {"station": ids})
    assert [
        {"station_id": s["station_id"], "station": s["station"]}
        for s in response.json()["results"]
    ] == stations


def test_station_names_are_the_latest_ones_aemet_sent(
    client: TestClient, session: SyncSession
) -> None:
    # Months are downloaded from the most recent to the oldest.
    save(session, "2026-02-01T00:00:00", "2026-02-01T01:00:00", name="New name")
    save(session, "2026-01-01T00:00:00", "2026-01-01T01:00:00", name="Old name")

    assert client.get("/stations").json() == [
        {"station_id": "89064", "station": "New name"},
        {"station_id": "89070", "station": None},
    ]
    response = client.get("/observations", params=DAY | {"station": ["89070", "89064"]})
    assert [r["station"] for r in response.json()["results"]] == [None, "New name"]


def test_the_example_of_the_challenge(client: TestClient, session: SyncSession) -> None:
    # The mean of 0, 1, 1, 1, 1, 1 is 5/6.
    save(
        session,
        "2026-10-25T02:00:00",
        "2026-10-25T03:00:00",
        lambda i: min(i, 1),
    )

    response = client.get(
        "/observations",
        params={
            "station": "89064",
            "start": "2026-10-25T02:00:00+02:00",
            "end": "2026-10-25T03:00:00+01:00",
            "aggregation": "hourly",
            "fields": ["temperature", "wind_speed"],
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "aggregation": "hourly",
        "results": [
            {
                "station_id": "89064",
                "station": "JCI Estacion meteorologica",
                "latest_observed_at": {
                    "temperature": "2026-10-25T02:50:00+01:00",
                    "wind_speed": None,
                },
                "summary": {
                    "expected_samples": 12,
                    "samples": {"temperature": 12, "wind_speed": 0},
                    "coverage": {"temperature": 100.0, "wind_speed": 0.0},
                },
                "data": [
                    {
                        "datetime": "2026-10-25T02:00:00+02:00",
                        "temperature": 5 / 6,
                        "wind_speed": None,
                        "samples": {"temperature": 6, "wind_speed": 0},
                        "expected_samples": 6,
                        "coverage": {"temperature": 100.0, "wind_speed": 0.0},
                    },
                    {
                        "datetime": "2026-10-25T02:00:00+01:00",
                        "temperature": 1.0,
                        "wind_speed": None,
                        "samples": {"temperature": 6, "wind_speed": 0},
                        "expected_samples": 6,
                        "coverage": {"temperature": 100.0, "wind_speed": 0.0},
                    },
                ],
            }
        ],
    }


def test_by_default_every_field_without_aggregation(
    client: TestClient, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"])

    response = client.get("/observations", params={"station": "89064"} | DAY)

    [result] = response.json()["results"]
    assert len(result["data"]) == 144
    assert result["latest_observed_at"] == {
        "temperature": "2026-01-01T23:50:00+01:00",
        "pressure": "2026-01-01T23:50:00+01:00",
        "wind_speed": None,
    }
    assert result["data"][0] == {
        "datetime": "2026-01-01T00:00:00+01:00",
        "temperature": 1.0,
        "pressure": 990.0,
        "wind_speed": None,
    }


def test_a_plus_that_is_not_encoded_is_accepted(
    client: TestClient, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"])

    response = client.get(
        "/observations?station=89064"
        "&start=2026-01-01T00:00:00+01:00&end=2026-01-01T00:10:00+01:00"
    )

    assert len(response.json()["results"][0]["data"]) == 1


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"station": "1234"}, "unknown station '1234'", id="station"),
        pytest.param({"start": "yesterday"}, "start must look like", id="date"),
        pytest.param(
            {"end": "2026-01-02T00:00:00+01:60"}, "end must look like", id="offset"
        ),
        pytest.param({"aggregation": "weekly"}, "'none', 'hourly'", id="aggregation"),
        pytest.param({"fields": "humidity"}, "'temperature'", id="field"),
        pytest.param({"station": []}, "Field required", id="no station"),
    ],
)
def test_bad_parameters_are_explained(
    client: TestClient, changes: dict[str, str], message: str
) -> None:
    response = client.get("/observations", params={"station": "89064"} | DAY | changes)

    assert response.status_code == 422
    assert message in response.json()["detail"][0]["msg"]


def test_a_station_without_measurements_keeps_its_own_result(
    client: TestClient, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"])

    response = client.get(
        "/observations",
        params={"station": ["89064", "89070"], "aggregation": "daily"} | DAY,
    )

    assert response.status_code == 200
    first, second = response.json()["results"]
    assert first["latest_observed_at"]["temperature"] == "2026-01-01T23:50:00+01:00"
    assert second["latest_observed_at"] == {
        "temperature": None,
        "pressure": None,
        "wind_speed": None,
    }
    assert first["summary"]["coverage"]["temperature"] == 100
    assert second["summary"]["coverage"]["temperature"] == 0
    assert first["data"][0]["coverage"]["temperature"] == 100
    assert second["data"][0]["coverage"]["temperature"] == 0
    assert (second["station_id"], second["station"]) == ("89070", None)


@pytest.mark.parametrize("aggregation", ["none", "daily"])
def test_empty_results_are_independent_of_sync_history(
    client: TestClient, conn: Connection, session: SyncSession, aggregation: str
) -> None:
    params = DAY | {
        "station": "89064",
        "aggregation": aggregation,
        "fields": "temperature",
    }
    response = client.get("/observations", params=params)
    assert response.status_code == 200
    [station] = response.json()["results"]
    assert station["latest_observed_at"] == {"temperature": None}
    assert station["summary"] == {
        "expected_samples": 144,
        "samples": {"temperature": 0},
        "coverage": {"temperature": 0},
    }
    if aggregation == "none":
        assert station["data"] == []
    else:
        [row] = station["data"]
        assert row["temperature"] is None
        assert row["samples"] == {"temperature": 0}
        assert row["expected_samples"] == 144
        assert row["coverage"] == {"temperature": 0}

    save(session, DAY["start"], DAY["end"])
    conn.execute("DELETE FROM observations")
    assert client.get("/observations", params=params).json() == response.json()
    conn.execute("DROP TABLE coverage")
    assert client.get("/observations", params=params).json() == response.json()


@pytest.mark.parametrize("aggregation", ["none", "hourly", "daily", "monthly"])
def test_last_valid_time_per_field_ignores_trailing_nulls(
    client: TestClient, session: SyncSession, aggregation: str
) -> None:
    save(session, DAY["start"], DAY["end"], lambda i: 0.0 if i == 2 else None)
    response = client.get(
        "/observations",
        params=DAY | {"station": "89064", "aggregation": aggregation},
    )
    [station] = response.json()["results"]
    assert station["latest_observed_at"] == {
        "temperature": "2026-01-01T00:20:00+01:00",
        "pressure": "2026-01-01T23:50:00+01:00",
        "wind_speed": None,
    }


def test_requesting_the_current_year_returns_elapsed_measurements(
    session: SyncSession, database_url: str
) -> None:
    save(session, DAY["start"], DAY["end"])
    now = madrid(DAY["end"]).astimezone(UTC)
    with TestClient(create_app(database_url, clock=lambda: now)) as client:
        response = client.get(
            "/observations",
            params={
                "station": "89064",
                "start": DAY["start"],
                "end": "2027-01-01T00:00:00",
            },
        )

    assert response.status_code == 200
    [station] = response.json()["results"]
    assert len(station["data"]) == 144
    assert station["summary"]["expected_samples"] == 144


def test_the_future_is_empty_but_not_an_error(client: TestClient) -> None:
    future = {"start": "2028-01-01T00:00:00", "end": "2028-01-02T00:00:00"}

    response = client.get("/observations", params={"station": "89064"} | future)

    assert response.status_code == 200
    assert response.json()["results"][0]["data"] == []


def test_without_postgres_it_is_alive_but_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "DATABASE_TIMEOUT_SECONDS", 0.1)
    nowhere = "postgresql://weather:secret@127.0.0.1:1/weather"
    with TestClient(create_app(nowhere)) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        response = client.get("/observations", params={"station": "89064"} | DAY)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "60"
    assert "secret" not in response.text


def test_it_recovers_when_postgres_closes_its_connections(
    client: TestClient, conn: Connection, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"])
    asked = {"station": "89064"} | DAY
    assert client.get("/observations", params=asked).status_code == 200
    conn.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = current_database() AND pid <> pg_backend_pid()"
    )

    assert client.get("/observations", params=asked).status_code == 200


def test_requests_are_logged(
    client: TestClient, session: SyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="weather.api")
    save(session, DAY["start"], DAY["end"])

    response = client.get(
        "/observations", params={"station": "89064", "api_key": "secret"} | DAY
    )
    client.get("/health/live")

    [record] = [r for r in caplog.records if r.name == "weather.api"]
    line = json.loads(JsonFormatter().format(record))
    assert "secret" not in str(line)
    assert line["request_id"] == response.headers["X-Request-ID"]
    assert line["parameters"] == {
        "station": ["89064"],
        "start": [DAY["start"]],
        "end": [DAY["end"]],
    }
    assert (line["status"], line["rows"]) == (200, 144)


def test_an_unexpected_error_is_logged_and_hidden(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr(store, "read", fail)

    response = client.get("/observations", params={"station": "89064"} | DAY)

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal error"}
    [record] = [r for r in caplog.records if r.getMessage() == "request crashed"]
    assert record.data["request_id"] == response.headers["X-Request-ID"]
    assert "internal detail" in JsonFormatter().format(record)


def test_coverage_counts_valid_values_per_requested_field(
    client: TestClient, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"], lambda i: None if i == 1 else 0.0)
    response = client.get(
        "/observations",
        params=DAY
        | {
            "station": "89064",
            "aggregation": "hourly",
            "fields": ["temperature", "pressure"],
        },
    )
    first = response.json()["results"][0]["data"][0]
    assert first["temperature"] == 0
    assert first["expected_samples"] == 6
    assert first["coverage"] == {"temperature": 83.33, "pressure": 100}


def test_future_start_inside_the_current_month_returns_no_buckets(
    client: TestClient,
) -> None:
    response = client.get(
        "/observations",
        params={
            "start": "2027-01-02T00:00:00",
            "end": "2027-02-01T00:00:00",
            "station": "89064",
            "aggregation": "monthly",
        },
    )
    assert response.status_code == 200
    assert response.json()["results"][0]["data"] == []


def test_current_year_includes_the_open_month_and_keeps_empty_past_months(
    session: SyncSession, database_url: str
) -> None:
    save(session, DAY["start"], DAY["end"])
    now = madrid("2026-09-16T00:00:00").astimezone(UTC)
    with TestClient(create_app(database_url, clock=lambda: now)) as client:
        response = client.get(
            "/observations",
            params={
                "start": DAY["start"],
                "end": "2027-01-01T00:00:00",
                "station": "89064",
                "aggregation": "monthly",
            },
        )

    [station] = response.json()["results"]
    rows = station["data"]
    assert len(rows) == 9
    assert rows[1]["temperature"] is None
    assert rows[-1]["datetime"] == "2026-09-01T00:00:00+02:00"
    assert rows[-1]["expected_samples"] == 15 * 24 * 6


def test_empty_days_after_the_last_observation_preserve_its_time(
    client: TestClient, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"])
    response = client.get(
        "/observations",
        params={
            "station": "89064",
            "start": DAY["start"],
            "end": "2026-01-03T00:00:00",
            "aggregation": "daily",
        },
    )

    [station] = response.json()["results"]
    assert station["latest_observed_at"]["temperature"] == "2026-01-01T23:50:00+01:00"


def test_coverage_is_null_between_sampling_times(
    client: TestClient, session: SyncSession
) -> None:
    save(session, DAY["start"], DAY["end"])
    response = client.get(
        "/observations",
        params={
            "start": "2026-01-01T10:01:00",
            "end": "2026-01-01T10:09:00",
            "station": "89064",
            "aggregation": "hourly",
            "fields": "temperature",
        },
    )
    [row] = response.json()["results"][0]["data"]
    assert row["expected_samples"] == 0
    assert row["coverage"] == {"temperature": None}
    assert response.json()["results"][0]["summary"]["coverage"] == {"temperature": None}


@pytest.mark.parametrize("aggregation", ["none", "hourly", "daily", "monthly"])
def test_summary_counts_readings_across_unequal_intervals(
    client: TestClient, session: SyncSession, aggregation: str
) -> None:
    save(session, "2026-01-01T00:50:00", "2026-01-01T01:00:00", lambda _: 0.0)
    response = client.get(
        "/observations",
        params={
            "station": "89064",
            "start": "2026-01-01T00:43:00",
            "end": "2026-01-01T01:59:00",
            "fields": ["temperature", "wind_speed"],
            "aggregation": aggregation,
        },
    )
    [station] = response.json()["results"]
    assert station["summary"] == {
        "expected_samples": 7,
        "samples": {"temperature": 1, "wind_speed": 0},
        "coverage": {"temperature": 14.29, "wind_speed": 0.0},
    }
