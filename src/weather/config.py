"""Settings that can be tuned without touching the code that uses them."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# The time zone of our users. Their hours, days and months follow it. Inside,
# every datetime is in UTC.
LOCAL_TIME_ZONE = ZoneInfo("Europe/Madrid")

# Antarctic data is loaded from this month onwards.
AEMET_ANTARTIDA_FIRST_MONTH = datetime(2024, 1, 1, tzinfo=LOCAL_TIME_ZONE)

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

# The longest range a client can ask for, in days. It limits the size of the
# response: about 4,500 rows per station without aggregation, 8,800 with hourly.
MAX_DAYS_WITHOUT_AGGREGATION = 31
MAX_DAYS_HOURLY = 366
MAX_DAYS_DAILY_OR_MONTHLY = 3660

# The API.
API_PORT = 8000
MEAN_DECIMALS = 2  # the source gives one

# Each replica of the API opens up to this many connections to Postgres. A
# request that gets none in time is answered with an error.
MAX_DATABASE_CONNECTIONS = 10
DATABASE_TIMEOUT_SECONDS = 5

# What we tell clients to wait when we cannot answer. The first load of the
# history takes about five minutes.
RETRY_AFTER_SECONDS = 60
