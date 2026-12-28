from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")


def eastern_timestamp(value: Any) -> str:
    """Display full upload or download-request date, clock time, and ET zone."""
    if not value:
        return "Not recorded"
    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            stamp = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return "Unavailable"
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    local = stamp.astimezone(EASTERN)
    return f"{local:%b} {local.day}, {local:%Y} at {local:%I:%M:%S %p %Z}"
