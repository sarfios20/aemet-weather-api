from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg import Connection

from weather.models import Coverage, Observation, Window
from weather.store import Change, InvalidObservations, save_window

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
    conn: Connection,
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

    save_window(conn, Coverage(JANUARY, FIRST_QUERY, complete=False), first)
    result = save_window(conn, Coverage(JANUARY, SECOND_QUERY, complete=True), second)

    assert result.inserted == 1
    assert result.changed == [Change(before=first[1], after=second[1])]
    assert result.missing == [first[2]]
    assert stored_temperatures(conn) == [
        (same, None),
        (before, -1.5),
        (withdrawn, -2.0),
        (new, -3.0),
    ]
    assert stored_coverage(conn) == [(START, END, SECOND_QUERY, True)]


def test_an_empty_window_is_recorded_as_queried(conn: Connection) -> None:
    save_window(conn, Coverage(JANUARY, FIRST_QUERY, complete=False), [])

    assert stored_coverage(conn) == [(START, END, FIRST_QUERY, False)]


def test_the_first_measurement_of_the_next_month_is_not_missing(
    conn: Connection,
) -> None:
    midnight = [observation(END, -1.0)]
    save_window(conn, Coverage(FEBRUARY, FIRST_QUERY, complete=False), midnight)

    result = save_window(conn, Coverage(JANUARY, FIRST_QUERY, complete=False), [])

    assert result.missing == []


def test_no_measurement_is_saved_if_coverage_fails(conn: Connection) -> None:
    conn.execute("ALTER TABLE coverage ADD CONSTRAINT always_fails CHECK (false)")

    with pytest.raises(psycopg.errors.CheckViolation):
        save_window(
            conn,
            Coverage(JANUARY, FIRST_QUERY, complete=False),
            [observation(START, -1.0)],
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
    conn: Connection, observed_at: list[datetime], error: str
) -> None:
    observations = [observation(moment, -1.0) for moment in observed_at]

    with pytest.raises(InvalidObservations, match=error):
        save_window(conn, Coverage(JANUARY, FIRST_QUERY, complete=False), observations)
