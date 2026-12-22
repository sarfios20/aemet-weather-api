"""Settings that can be tuned without touching the code that uses them."""

from datetime import UTC, datetime

# Antarctic data is loaded from this month onwards.
AEMET_ANTARTIDA_FIRST_MONTH = datetime(2024, 1, 1, tzinfo=UTC)

# Days before asking AEMET again for a month. Incomplete ones may still be
# published. Complete ones are checked in case AEMET corrects something.
AEMET_ANTARTIDA_RECHECK_INCOMPLETE_DAYS = 1
AEMET_ANTARTIDA_RECHECK_COMPLETE_DAYS = 7
