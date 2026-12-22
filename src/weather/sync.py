"""The synchronizer: one pass that downloads what is missing and saves it.

Run it with `python -m weather.sync`. It needs DATABASE_URL and AEMET_API_KEY.
"""

import logging
import os
import random
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from psycopg import Connection

from weather import config, logs, store
from weather.datasets import Dataset
from weather.models import Coverage, Download, Window
from weather.sources.aemet_antartida import AemetAntartida
from weather.sources.errors import (
    InvalidCredentials,
    RateLimited,
    SourceError,
    SourceUnavailable,
)

logger = logging.getLogger(__name__)


class Source(Protocol):
    """What a source must have. The errors are in `weather.sources.errors`."""

    dataset: Dataset

    def pending(self, coverage: Sequence[Coverage], now: datetime) -> list[Window]: ...

    def fetch(self, window: Window) -> Download: ...


def run_pass(
    conn: Connection,
    source: Source,
    *,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
) -> bool:
    """Download and save every pending window. Return whether it all went well.

    `conn` must come from `store.connect`. If another pass is running, this one
    does nothing.
    """
    if not store.try_sync_lock(conn):
        logger.info("another pass is running")
        return True

    coverage = store.read_coverage(conn, source.dataset)
    pending = source.pending(coverage, clock())
    logger.info("pass started", extra={"data": {"pending": len(pending)}})

    saved = failed = unavailable_in_a_row = 0
    for window in pending:
        try:
            download = _fetch(source, window, sleep)
            result = store.save_window(
                conn,
                window,
                download.observations,
                queried_at=clock(),
                complete=download.complete,
            )
        except InvalidCredentials:
            logger.critical("invalid credentials", extra={"data": _fields(window)})
            failed += 1
            break
        # ValueError: the source sent measurements that do not fit the window.
        except (SourceError, ValueError) as error:
            logger.error(
                "window failed",
                extra={"data": _fields(window) | {"error": str(error)}},
            )
            failed += 1
            unavailable = isinstance(error, SourceUnavailable | RateLimited)
            unavailable_in_a_row = unavailable_in_a_row + 1 if unavailable else 0
            if unavailable_in_a_row == config.MAX_UNAVAILABLE_IN_A_ROW:
                logger.error("provider is down")
                break
        else:
            saved += 1
            unavailable_in_a_row = 0
            _log_corrections(window, result)

    logger.info(
        "pass finished",
        extra={
            "data": {
                "ok": failed == 0,
                "pending": len(pending),
                "saved": saved,
                "failed": failed,
            }
        },
    )
    return failed == 0


def _fetch(source: Source, window: Window, sleep: Callable[[float], None]) -> Download:
    """Download a window, retrying temporary failures."""
    for attempt in range(1, config.DOWNLOAD_ATTEMPTS + 1):
        sleep(config.SECONDS_BETWEEN_DOWNLOADS)
        fields = _fields(window) | {"attempt": attempt}
        started = time.monotonic()
        try:
            download = source.fetch(window)
        except (SourceUnavailable, RateLimited) as error:
            fields["seconds"] = round(time.monotonic() - started, 2)
            fields["error"] = str(error)
            logger.warning("download failed", extra={"data": fields})
            if isinstance(error, RateLimited):
                # Also after the last attempt: the next window calls it too.
                sleep(config.RATE_LIMIT_PAUSE_SECONDS)
            elif attempt < config.DOWNLOAD_ATTEMPTS:
                sleep(_backoff_seconds(attempt))
            if attempt == config.DOWNLOAD_ATTEMPTS:
                raise
        else:
            fields["seconds"] = round(time.monotonic() - started, 2)
            fields["rows"] = len(download.observations)
            fields["complete"] = download.complete
            logger.info("downloaded", extra={"data": fields})
            return download
    raise AssertionError("unreachable: the last attempt returns or raises")


def _backoff_seconds(attempt: int) -> float:
    return config.RETRY_BASE_SECONDS * 2 ** (attempt - 1) * random.uniform(0.5, 1.5)


def _log_corrections(window: Window, result: store.SaveResult) -> None:
    """Log what the source changed or withdrew: how many rows, and one example."""
    if result.changed:
        example = result.changed[0]
        fields = {
            "rows": len(result.changed),
            "before": example.before.raw,
            "after": example.after.raw,
        }
        logger.warning("source changed rows", extra={"data": _fields(window) | fields})
    if result.missing:
        fields = {"rows": len(result.missing), "example": result.missing[0].raw}
        logger.warning(
            "source no longer sends rows", extra={"data": _fields(window) | fields}
        )


def _fields(window: Window) -> dict[str, Any]:
    return {
        "provider": window.provider,
        "dataset": window.dataset,
        "station_id": window.station_id,
        "window_start": window.start.isoformat(),
    }


def main() -> None:
    logs.configure()
    try:
        with (
            httpx.Client(timeout=config.HTTP_TIMEOUT_SECONDS) as client,
            store.connect(os.environ["DATABASE_URL"]) as conn,
        ):
            source = AemetAntartida(os.environ["AEMET_API_KEY"], client)
            ok = run_pass(
                conn, source, clock=lambda: datetime.now(UTC), sleep=time.sleep
            )
    except Exception:
        logger.exception("pass crashed")
        ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
