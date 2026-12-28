"""Computer reminder schedules. No address, sender, login or external calls."""

import hashlib
import unicodedata
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from reminders import clean_timing

MIAMI = ZoneInfo("America/New_York")
CATEGORIES = {"due": "Paper deadline", "feedback_due": "Feedback deadline"}
WEEKLY_EXPORT = 52


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def actor_key(name):
    # Like the visitor log, these are self-reported names, never proof of identity.
    label = unicodedata.normalize("NFC", " ".join(name.split())).casefold()
    if not label:
        raise ValueError("Enter your name before adding reminders.")
    return _digest("desktop-v1|" + label)


def schedule(row, name):
    return (row.get("desktop_reminders") or {}).get(actor_key(name), {})


def validate_request(row, raw):
    if raw == {}:
        return {}
    choice = clean_timing(raw)
    for key in choice["targets"]:
        if not row.get(key):
            label = "Due date" if key == "due" else "Feedback due"
            raise ValueError(f"Enter {label} or remove that deadline from computer reminders.")
    return choice


def apply_request(row, old, name):
    """Derive the map from the stored copy only. A caller can set just their own entry."""
    prefs = dict(old.get("desktop_reminders") or {})
    key = actor_key(name)
    previous = prefs.get(key)
    if "desktop_request" in row:
        choice = row.pop("desktop_request")
        if choice:
            prefs[key] = choice
        else:
            prefs.pop(key, None)
    if prefs:
        row["desktop_reminders"] = prefs
    current = prefs.get(key)
    if previous == current:
        return ""
    if not current:
        return "Turned off"
    return "Changed" if previous else "Requested"


def _instant(day, clock):
    """Earlier occurrence in the fall. Advance a missing spring time to the first valid minute."""
    local = datetime.combine(day, clock, tzinfo=MIAMI)
    while local.astimezone(UTC).astimezone(MIAMI) != local:
        local += timedelta(minutes=1)
    return int(local.timestamp())


def _offsets(choice, due, earliest):
    elapsed = (earliest.date() - due).days
    # Skip offsets too old to qualify before building dates. Explicit weekly
    # and day choices that coincide produce just one occurrence.
    values = {n for n in choice["offsets"] if n >= elapsed}
    if choice["weekly"]:
        first = 7 * max(1, (elapsed + 6) // 7)
        if (
            first == elapsed
            and _instant(earliest.date(), time.fromisoformat(choice["time"])) < earliest.timestamp()
        ):
            first += 7
        values.update(range(first, first + 7 * WEEKLY_EXPORT, 7))
    return sorted(values)


def events_for(rows, name, *, now=None, browser=False):
    """Private event payload with no contact details, access links or publication titles."""
    now = now or datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("Specify a timezone for the reminder clock.")
    now = now.astimezone(UTC)
    earliest = (now - timedelta(hours=1) if browser else now).astimezone(MIAMI)
    cutoff = now.timestamp() + 86400 if browser else None
    result = {}
    person = actor_key(name)
    for row in rows:
        prefs = (row.get("desktop_reminders") or {}).get(person)
        if not prefs or row.get("stage") in ("Archived", "On hold"):
            continue
        clock = time.fromisoformat(prefs["time"])
        for key in prefs["targets"]:
            if not row.get(key):
                continue
            if key == "due" and row.get("deadline_done") == "yes":
                continue
            if key == "feedback_due" and row.get("feedback_received"):
                continue
            day = date.fromisoformat(row[key])
            for delta in _offsets(prefs, day, earliest):
                when = _instant(day + timedelta(days=delta), clock)
                if cutoff is not None and when > cutoff:
                    break
                if when < earliest.timestamp():
                    continue
                uid = _digest(f"{person}|{row['id']}|{key}|{day}|{when}")
                result[uid] = {
                    "id": uid,
                    "when": when,
                    "category": CATEGORIES[key],
                    "due": day.isoformat(),
                    "ref": row["id"][:8],
                }
    return sorted(result.values(), key=lambda item: (item["when"], item["ref"], item["category"]))


def test_event(now=None):
    """Choose a future time at download, even when the page has been open all day."""
    now = now or datetime.now(UTC)
    trigger = (now.astimezone(UTC) + timedelta(minutes=6)).replace(second=0, microsecond=0)
    return {
        "id": _digest("test|" + trigger.isoformat()),
        "when": int(trigger.timestamp()),
        "category": "Test reminder",
        "ref": "00000000",
        "due": trigger.astimezone(MIAMI).date().isoformat(),
    }
