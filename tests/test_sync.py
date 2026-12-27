import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from psycopg import Connection, sql
from psycopg.errors import CheckViolation

from weather import config, store
from weather.datasets import Dataset
from weather.logs import JsonFormatter
from weather.models import Coverage, Download, Observation, Window
from weather.sources.aemet_antartida import AemetAntartida
from weather.sources.errors import (
    InvalidCredentials,
    RateLimited,
    SourceError,
    SourceUnavailable,
)
from weather.store import SyncSession
from weather.sync import main, run_pass

NOW = datetime(2026, 12, 22, 6, tzinfo=UTC)
WINDOWS = [
    Window(
        "test",
        "monthly",
        "1",
        datetime(2026, month, 1, tzinfo=UTC),
        datetime(2026, month + 1, 1, tzinfo=UTC),
    )
    for month in (5, 4, 3, 2, 1)
]


def download(window: Window, temperature: float = 1.0) -> Download:
    raw = {"temp": temperature}
    return Download([Observation(window.start, temperature, None, None, raw)], True)


class FakeSource:
    """Answers each window with the next item of its list, raising the errors.

    Windows without a list are downloaded at the first attempt.
    """

    dataset = Dataset("test", "monthly", timedelta(minutes=10), {"1": "Test station"})

    def __init__(self, answers: dict[Window, list[Download | Exception]]) -> None:
        self.answers = answers
        self.fetched: list[Window] = []

    def pending(self, coverage: Sequence[Coverage], now: datetime) -> list[Window]:
        covered = {c.window for c in coverage}
        return [w for w in WINDOWS if w not in covered]

    def fetch(self, window: Window) -> Download:
        self.fetched.append(window)
        if window not in self.answers:
            return download(window)
        answer = self.answers[window].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def run(session: SyncSession, source: FakeSource) -> tuple[bool, list[float]]:
    """Run a pass without waiting. Return its result and the waits it asked for."""
    waits: list[float] = []
    ok = run_pass(session, source, clock=lambda: NOW, sleep=waits.append)
    return ok, [w for w in waits if w != config.SECONDS_BETWEEN_DOWNLOADS]


def saved_windows(session: SyncSession) -> set[Window]:
    return {c.window for c in session.coverage(FakeSource.dataset)}


@pytest.mark.usefixtures("conn")
def test_after_a_crash_the_next_pass_continues(database_url: str) -> None:
    crashing = FakeSource({WINDOWS[2]: [RuntimeError("crash")]})
    with pytest.raises(RuntimeError), store.sync_session(database_url) as session:
        run(session, crashing)

    second = FakeSource({})
    with store.sync_session(database_url) as session:
        assert saved_windows(session) == set(WINDOWS[:2])
        ok, _ = run(session, second)
        assert saved_windows(session) == set(WINDOWS)

    assert ok
    assert second.fetched == WINDOWS[2:]


def test_only_committed_windows_are_logged_as_saved(
    conn: Connection, session: SyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="weather.sync")
    # The first window commits. The second downloads but fails to save.
    conn.execute(
        sql.SQL("ALTER TABLE coverage ADD CHECK (window_start <> {})").format(
            sql.Literal(WINDOWS[1].start)
        )
    )

    with pytest.raises(CheckViolation):
        run(session, FakeSource({}))

    [saved] = [r for r in caplog.records if r.getMessage() == "window saved"]
    assert saved.data["station_id"] == WINDOWS[0].station_id
    assert saved.data["window_start"] == WINDOWS[0].start.isoformat()


def test_temporary_failures_are_retried_with_longer_waits(session: SyncSession) -> None:
    down = SourceUnavailable("503")
    source = FakeSource({WINDOWS[0]: [down, down, down, download(WINDOWS[0])]})

    ok, waits = run(session, source)

    assert ok
    assert source.fetched.count(WINDOWS[0]) == 4
    # 5, 10 and 20 seconds, each 50% up or down.
    for wait, seconds in zip(waits, (5, 10, 20), strict=True):
        assert seconds * 0.5 <= wait <= seconds * 1.5


def test_a_rate_limit_pauses_a_minute(session: SyncSession) -> None:
    source = FakeSource({WINDOWS[0]: [RateLimited("429"), download(WINDOWS[0])]})

    assert run(session, source) == (True, [60])


def test_a_rate_limit_also_pauses_before_the_next_window(session: SyncSession) -> None:
    source = FakeSource({WINDOWS[0]: [RateLimited("429")] * 4})

    assert run(session, source) == (False, [60, 60, 60, 60])


def test_a_window_that_fails_does_not_stop_the_rest(session: SyncSession) -> None:
    outside = download(WINDOWS[0])
    source = FakeSource({WINDOWS[1]: [SourceError("400")], WINDOWS[2]: [outside]})

    ok, waits = run(session, source)

    assert not ok
    assert waits == []  # neither is worth retrying
    assert saved_windows(session) == {WINDOWS[0], WINDOWS[3], WINDOWS[4]}


def test_an_invalid_key_stops_the_pass(session: SyncSession) -> None:
    source = FakeSource({WINDOWS[0]: [InvalidCredentials("401")]})

    ok, _ = run(session, source)

    assert not ok
    assert source.fetched == WINDOWS[:1]


def test_the_pass_stops_when_the_provider_is_down(session: SyncSession) -> None:
    source = FakeSource({w: [SourceUnavailable("503")] * 4 for w in WINDOWS})

    ok, _ = run(session, source)

    assert not ok
    assert set(source.fetched) == set(WINDOWS[:3])


def test_a_second_pass_exits_without_failing(
    session: SyncSession, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("AEMET_API_KEY", "unused")

    # `session` is the pass that is already running.
    with pytest.raises(SystemExit) as exited:
        main()

    assert exited.value.code == 0


def test_corrections_are_logged_with_an_example(
    conn: Connection, session: SyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    window = WINDOWS[0]
    session.save(window, download(window, 1.0), NOW)
    conn.execute("DELETE FROM coverage")

    run(session, FakeSource({window: [download(window, 2.0)]}))

    [record] = [r for r in caplog.records if r.getMessage() == "source changed rows"]
    line = json.loads(JsonFormatter().format(record))
    assert line["level"] == "WARNING"
    assert line["window_start"] == "2026-05-01T00:00:00+00:00"
    assert (line["rows"], line["before"], line["after"]) == (
        1,
        {"temp": 1.0},
        {"temp": 2.0},
    )


def test_only_failed_station_is_retried_in_the_same_cycle(session: SyncSession) -> None:
    calls = []

    def answer(request: httpx.Request) -> httpx.Response:
        station = request.url.path.split("/")[-1]
        calls.append(station)
        if len(calls) == 1:
            return httpx.Response(400)
        return httpx.Response(200, json={"estado": 404, "descripcion": "no data"})

    # First month in the dataset, so only two windows exist.
    now = datetime(2024, 1, 5, 12, 0, 30, tzinfo=UTC)
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        source = AemetAntartida("unused", client)

        def run_at(moment: datetime) -> bool:
            return run_pass(session, source, clock=lambda: moment, sleep=lambda _: None)

        assert not run_at(now)
        assert calls == ["89064", "89070"]
        assert run_at(now + timedelta(minutes=5))
        assert calls == ["89064", "89070", "89064"]
        assert run_at(now + timedelta(minutes=10))
        assert len(calls) == 3
        assert run_at(now.replace(hour=14, second=0))
        assert calls[3:] == ["89064", "89070"]


def test_empty_key_stops_sync_before_connecting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AEMET_API_KEY", "")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(SystemExit) as exited:
        main()

    assert exited.value.code == 1
    assert "Set AEMET_API_KEY" in caplog.text
