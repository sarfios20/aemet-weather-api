from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg import Connection

from weather.models import Download, Observation, Window
from weather.store import Change, InvalidObservations, SyncSession

START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 2, 1, tzinfo=UTC)
JANUARY = Window("aemet", "antartida", "89064", START, END)
FEBRUARY = Window("aemet", "antartida", "89064", END, datetime(2026, 3, 1, tzinfo=UTC))
FIRST_QUERY = datetime(2026, 3, 1, 6, tzinfo=UTC)
SECOND_QUERY = FIRST_QUERY + timedelta(days=1)


def observation(observed_at: datetime, temperature: float | None) -> Observation:
    return Observation(
        observed_at,
        temperature,
        pressure=990.5,
        wind_speed=None,
        raw={"temp": temperature, "pres": 990.5},
    )


def stored_temperatures(conn: Connection) -> list[tuple]:
    return conn.execute(
        "SELECT observed_at, temperature FROM observations ORDER BY observed_at"
    ).fetchall()


def stored_coverage(conn: Connection) -> list[tuple]:
    return conn.execute(
        "SELECT window_start, window_end, last_queried_at, complete FROM coverage"
    ).fetchall()


def test_downloading_again_updates_what_changed_and_keeps_the_rest(
    conn: Connection, session: SyncSession
) -> None:
    same, before, withdrawn, new = (START + timedelta(minutes=10 * i) for i in range(4))
    first = [
        observation(same, None),
        observation(before, -1.0),
        observation(withdrawn, -2.0),
    ]
    second = [
        observation(same, None),
        observation(before, -1.5),
        observation(new, -3.0),
    ]

    session.save(JANUARY, Download(first, complete=False), FIRST_QUERY)
    result = session.save(JANUARY, Download(second, complete=True), SECOND_QUERY)

    assert result.changed == [Change(before=first[1], after=second[1])]
    assert result.missing == [first[2]]
    assert stored_temperatures(conn) == [
        (same, None),
        (before, -1.5),
        (withdrawn, -2.0),
        (new, -3.0),
    ]
    assert stored_coverage(conn) == [(START, END, SECOND_QUERY, True)]


def test_an_empty_window_is_recorded_as_queried(
    conn: Connection, session: SyncSession
) -> None:
    session.save(JANUARY, Download([], complete=False), FIRST_QUERY)

    assert stored_coverage(conn) == [(START, END, FIRST_QUERY, False)]


def test_the_first_measurement_of_the_next_month_is_not_missing(
    session: SyncSession,
) -> None:
    midnight = [observation(END, -1.0)]
    session.save(FEBRUARY, Download(midnight, complete=False), FIRST_QUERY)

    result = session.save(JANUARY, Download([], complete=False), FIRST_QUERY)

    assert result.missing == []


def test_no_measurement_is_saved_if_coverage_fails(
    conn: Connection, session: SyncSession
) -> None:
    conn.execute("ALTER TABLE coverage ADD CONSTRAINT always_fails CHECK (false)")

    with pytest.raises(psycopg.errors.CheckViolation):
        session.save(
            JANUARY, Download([observation(START, -1.0)], complete=False), FIRST_QUERY
        )

    assert stored_temperatures(conn) == []


@pytest.mark.parametrize(
    ("observed_at", "error"),
    [
        pytest.param([END], "outside", id="at the end of the window"),
        pytest.param([START, START], "repeated", id="repeated"),
    ],
)
def test_invalid_measurements_are_rejected(
    session: SyncSession, observed_at: list[datetime], error: str
) -> None:
    observations = [observation(moment, -1.0) for moment in observed_at]

    with pytest.raises(InvalidObservations, match=error):
        session.save(JANUARY, Download(observations, complete=False), FIRST_QUERY)
