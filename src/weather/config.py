"""Settings that can be tuned without touching the code that uses them."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# The time zone of our users. Their hours, days and months follow it. Inside,
# every datetime is in UTC.
LOCAL_TIME_ZONE = ZoneInfo("Europe/Madrid")

# Antarctic data is loaded from this month onwards. AEMET has older readings: since
# February 1988 for Juan Carlos I and February 2005 for Gabriel de Castilla. An
# earlier month makes the first load longer. Keep the minimum dates in
# frontend/index.html in step.
AEMET_ANTARTIDA_FIRST_MONTH = datetime(2024, 1, 1, tzinfo=LOCAL_TIME_ZONE)

# On an empty database, load the month shown in the explorer and API examples first.
AEMET_ANTARTIDA_PREVIEW_MONTH = datetime(2026, 1, 1, tzinfo=LOCAL_TIME_ZONE)

# Run the job every two hours UTC. Keep refresh intervals in whole job cycles.
SYNC_CYCLE = timedelta(hours=2)
PREVIOUS_MONTH_REFRESH = timedelta(hours=12)
OLD_MONTH_AGE = timedelta(days=90)
RECENT_INCOMPLETE_REFRESH = timedelta(days=1)
RECENT_COMPLETE_REFRESH = timedelta(days=7)
OLD_INCOMPLETE_REFRESH = timedelta(days=7)
OLD_COMPLETE_REFRESH = timedelta(days=30)

# AEMET allows 40 requests per minute, and each download takes two.
SECONDS_BETWEEN_DOWNLOADS = 3
HTTP_TIMEOUT_SECONDS = 30

# A failed download is tried again after about 5, 10 and 20 seconds, or after a
# minute if the provider says we are calling too much.
DOWNLOAD_ATTEMPTS = 4
RETRY_BASE_SECONDS = 5
RATE_LIMIT_PAUSE_SECONDS = 60

# After this many windows in a row without an answer, the provider is down and
# the rest is left for the next pass.
MAX_UNAVAILABLE_IN_A_ROW = 3

# The API.
API_PORT = 8000

# Each replica of the API opens up to this many connections to Postgres. A
# request that gets none in time is answered with an error.
MAX_DATABASE_CONNECTIONS = 10
DATABASE_TIMEOUT_SECONDS = 5

# How long clients should wait before retrying when Postgres is unavailable.
RETRY_AFTER_SECONDS = 60
