"""Portable calendar reminders. Generate a local file without invites or network access."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

_CATEGORIES = ("Paper deadline", "Feedback deadline", "Test reminder")


def _instant(seconds: int) -> datetime:
    if type(seconds) is not int:
        raise ValueError("A reminder needs a time in whole seconds.")
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    except OverflowError as exc:
        raise ValueError("The reminder time is outside the calendar range.") from exc


def _utc(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Use a timezone-aware calendar timestamp.")
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _event_fields(event: dict) -> tuple[str, datetime, str, str]:
    """Only these vetted fields may reach an exported file or lock-screen alert."""
    if not isinstance(event, dict):
        raise ValueError("Invalid reminder.")  # noqa: TRY004
    uid, ref = event.get("id"), event.get("ref")
    category, due = event.get("category"), event.get("due")
    if (
        not isinstance(uid, str)
        or not re.fullmatch("[0-9a-fA-F]{1,128}", uid)
        or not isinstance(ref, str)
        or not re.fullmatch("[0-9a-fA-F]{8}", ref)
        or category not in _CATEGORIES
        or not isinstance(due, str)
        or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", due)
    ):
        raise ValueError("Check the calendar reminder details.")
    date.fromisoformat(due)
    start = _instant(event.get("when"))
    if not 1000 <= start.year <= 9998:
        raise ValueError("The reminder time is outside the calendar range.")
    if category == "Test reminder":
        summary = "(MIL)IMETER - Test reminder"
        detail = "This is a test of calendar notifications. No action is needed."
    else:
        summary = f"(MIL)IMETER - {category} due {due} [{ref}]"
        detail = (
            f"{category} due {due} (Miami date). Open (MIL)IMETER and enter {ref} "
            "in Search tracker to see the current deadline. Imported reminders are a snapshot."
        )
    return uid.lower(), start, summary, detail


def _fold(line: str) -> str:
    # The restricted fields and fixed English templates are all ASCII, so every
    # character uses one UTF-8 octet. The continuation space counts toward 75.
    return line[:75] + "".join("\r\n " + line[i : i + 74] for i in range(75, len(line), 74))


def calendar_bytes(events: Iterable[dict], *, now: datetime | int | None = None) -> bytes:
    """Export precomputed occurrences as individual appointments, each with one alarm.

    Alarm timing comes only from the supplied Unix instants. The optional now
    argument controls the file timestamp, so re-exporting never shifts an alert.
    """
    if now is None:
        now = datetime.now(UTC)
    stamp = _utc(now if isinstance(now, datetime) else _instant(now))
    unique = {}
    for event in events:
        uid, start, summary, detail = _event_fields(event)
        fields = (start, summary, detail)
        if unique.setdefault(uid, fields) != fields:
            raise ValueError("Conflicting reminders share the same identifier.")
    if not unique:
        raise ValueError("No reminders to export.")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//MILIMETER//V3 Desktop Reminders//EN",
        "CALSCALE:GREGORIAN",
    ]
    for uid, (start, summary, detail) in sorted(unique.items(), key=lambda item: (item[1][0], item[0])):
        # Use a duration relative to DTSTART for Outlook's display alarm import.
        # Deliberately omit METHOD, ORGANIZER and ATTENDEE. This is no invitation.
        lines.extend(
            (
                "BEGIN:VEVENT",
                f"UID:milimeter-v3-{uid}",
                f"DTSTAMP:{stamp}",
                f"DTSTART:{_utc(start)}",
                f"DTEND:{_utc(start + timedelta(minutes=5))}",
                "TRANSP:TRANSPARENT",
                "X-MICROSOFT-CDO-BUSYSTATUS:FREE",
                "CLASS:PRIVATE",
                f"SUMMARY:{summary}",
                f"DESCRIPTION:{detail}",
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:PT0M",
                f"DESCRIPTION:{summary}",
                "END:VALARM",
                "END:VEVENT",
            )
        )
    lines.append("END:VCALENDAR")
    return ("\r\n".join(map(_fold, lines)) + "\r\n").encode("utf-8")
