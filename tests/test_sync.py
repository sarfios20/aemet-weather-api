import json
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from psycopg import Connection

from weather import config, store
from weather.datasets import Dataset
from weather.logs import JsonFormatter
from weather.models import Coverage, Download, Observation, Window
from weather.sources.errors import (
    InvalidCredentials,
    RateLimited,
    SourceError,
    SourceUnavailable,
)
from weather.sync import run_pass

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

    dataset = Dataset("test", "monthly", ("1",))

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


def run(conn: Connection, source: FakeSource) -> tuple[bool, list[float]]:
    """Run a pass without waiting. Return its result and the waits it asked for."""
    waits: list[float] = []
    ok = run_pass(conn, source, clock=lambda: NOW, sleep=waits.append)
    return ok, [w for w in waits if w != config.SECONDS_BETWEEN_DOWNLOADS]


def saved_windows(conn: Connection) -> set[Window]:
    return {c.window for c in store.read_coverage(conn, FakeSource.dataset)}


def test_after_a_crash_the_next_pass_continues(
    conn: Connection, database_url: str
) -> None:
    crashing = FakeSource({WINDOWS[2]: [RuntimeError("crash")]})
    # Its own connection, which closes with the crash and releases the lock.
    with pytest.raises(RuntimeError), store.connect(database_url) as crashed:
        run(crashed, crashing)
    assert saved_windows(conn) == set(WINDOWS[:2])

    second = FakeSource({})
    ok, _ = run(conn, second)

    assert ok
    assert second.fetched == WINDOWS[2:]
    assert saved_windows(conn) == set(WINDOWS)


def test_temporary_failures_are_retried_with_longer_waits(conn: Connection) -> None:
    down = SourceUnavailable("503")
    source = FakeSource({WINDOWS[0]: [down, down, down, download(WINDOWS[0])]})

    ok, waits = run(conn, source)

    assert ok
    assert source.fetched.count(WINDOWS[0]) == 4
    # 5, 10 and 20 seconds, each 50% up or down.
    for wait, seconds in zip(waits, (5, 10, 20), strict=True):
        assert seconds * 0.5 <= wait <= seconds * 1.5


def test_a_rate_limit_pauses_a_minute(conn: Connection) -> None:
    source = FakeSource({WINDOWS[0]: [RateLimited("429"), download(WINDOWS[0])]})

    assert run(conn, source) == (True, [60])


def test_a_rate_limit_also_pauses_before_the_next_window(conn: Connection) -> None:
    source = FakeSource({WINDOWS[0]: [RateLimited("429")] * 4})

    assert run(conn, source) == (False, [60, 60, 60, 60])


def test_a_window_that_fails_does_not_stop_the_rest(conn: Connection) -> None:
    outside = download(WINDOWS[0])
    source = FakeSource({WINDOWS[1]: [SourceError("400")], WINDOWS[2]: [outside]})

    ok, waits = run(conn, source)

    assert not ok
    assert waits == []  # neither is worth retrying
    assert saved_windows(conn) == {WINDOWS[0], WINDOWS[3], WINDOWS[4]}


def test_an_invalid_key_stops_the_pass(conn: Connection) -> None:
    source = FakeSource({WINDOWS[0]: [InvalidCredentials("401")]})

    ok, _ = run(conn, source)

    assert not ok
    assert source.fetched == WINDOWS[:1]


def test_the_pass_stops_when_the_provider_is_down(conn: Connection) -> None:
    source = FakeSource({w: [SourceUnavailable("503")] * 4 for w in WINDOWS})

    ok, _ = run(conn, source)

    assert not ok
    assert set(source.fetched) == set(WINDOWS[:3])


def test_only_one_pass_runs_at_a_time(conn: Connection, database_url: str) -> None:
    source = FakeSource({})
    with store.connect(database_url) as other:
        assert store.try_sync_lock(other)
        run(conn, source)

    assert source.fetched == []


def test_corrections_are_logged_with_an_example(
    conn: Connection, caplog: pytest.LogCaptureFixture
) -> None:
    window = WINDOWS[0]
    store.save_window(
        conn, Coverage(window, NOW, complete=True), download(window, 1.0).observations
    )
    conn.execute("DELETE FROM coverage")

    run(conn, FakeSource({window: [download(window, 2.0)]}))

    [record] = [r for r in caplog.records if r.getMessage() == "source changed rows"]
    line = json.loads(JsonFormatter().format(record))
    assert line["level"] == "WARNING"
    assert line["window_start"] == "2026-05-01T00:00:00+00:00"
    assert (line["rows"], line["before"], line["after"]) == (
        1,
        {"temp": 1.0},
        {"temp": 2.0},
    )
