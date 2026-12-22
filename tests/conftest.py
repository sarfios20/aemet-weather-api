from collections.abc import Iterator
from pathlib import Path

import pytest
from psycopg import Connection

from weather import store

# The Postgres from compose.yaml. Tests use their own database, so they never
# touch the data loaded for development.
SERVER = "postgresql://weather:weather@127.0.0.1:5432"
SCHEMA = Path(store.__file__).with_name("schema.sql")


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with store.connect(f"{SERVER}/weather") as admin:
        admin.execute("DROP DATABASE IF EXISTS weather_test")
        admin.execute("CREATE DATABASE weather_test")
        # Far from UTC and Madrid, so that depending on the server's zone shows up.
        admin.execute("ALTER DATABASE weather_test SET timezone TO 'Asia/Tokyo'")
        yield f"{SERVER}/weather_test"
        admin.execute("DROP DATABASE weather_test")


@pytest.fixture
def conn(database_url: str) -> Iterator[Connection]:
    """A connection to a database with the tables just created."""
    with store.connect(database_url) as conn:
        conn.execute("DROP TABLE IF EXISTS observations, coverage")
        conn.execute(SCHEMA.read_text())
        yield conn


@pytest.fixture
def session(conn: Connection, database_url: str) -> Iterator[store.SyncSession]:
    """What saves, next to the connection that checks what was saved."""
    with store.sync_session(database_url) as session:
        yield session
