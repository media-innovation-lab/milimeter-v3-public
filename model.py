"""Shared rules for form entry, reviewed imports, filtering and deadline metrics."""

from datetime import date, datetime
import hashlib
import re
import unicodedata
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from duplicate_guard import canonical_doi, normalized_text
from desktop import validate_request
from ingest import LABELS, STAGES, KINDS, DATE_FIELDS
from reminders import address, clean_choice

FIELDS = tuple(
    dict.fromkeys(
        (
            *LABELS,
            "source",
            "priority",
            "next_step",
            "action_state",
            "deadline_done",
            "reminders",
            "grant_start",
            "grant_end",
            "deadline_type",
            "owner",
            "senior",
        )
    )
)
DATES = tuple(dict.fromkeys((*DATE_FIELDS, "grant_start", "grant_end")))
CLOSED = {"Accepted", "Published", "Archived", "On hold"}
PRIORITIES = ["Low", "Medium", "High", "Urgent"]
ACTIONS = ["Not started", "In progress", "Waiting for feedback", "Blocked", "Complete"]


def today():
    return datetime.now(ZoneInfo("America/New_York")).date()


def actor_name(name):
    s = " ".join(str(name or "").split())
    if not (2 <= len(s) <= 100) or not any(c.isalpha() for c in s) or any(c in s for c in "<>{}[]/\\#"):
        raise ValueError("Enter your name to continue.")
    return s


def valid_link(url):
    try:
        u = urlparse(url)
        return (
            u.scheme in ("https", "http")
            and bool(u.hostname)
            and not u.username
            and not re.search(r'[\s<>\\"]', url)
        )
    except ValueError:
        return False


def prepare(obj):
    row = {key: str(obj.get(key) or "").strip() for key in FIELDS}
    for k, v in row.items():
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", v):
            raise ValueError(f"Remove control characters from {k}.")
        if len(v) > (1500 if k == "title" else 32000):
            raise ValueError(f"Shorten {k} before saving. Keep the full document as an attachment.")
    if not normalized_text(row["title"]):
        raise ValueError("Enter the paper title.")
    row["kind"] = row["kind"] or "Manuscript"
    row["stage"] = row["stage"] or ("Published" if row["kind"] == "Publication" else "Concept")
    if row["kind"] not in KINDS or row["stage"] not in STAGES:
        raise ValueError("Select a valid type and stage.")
    row["priority"] = row["priority"] or "Medium"
    row["action_state"] = row["action_state"] or "Not started"
    if row["priority"] not in PRIORITIES or row["action_state"] not in ACTIONS:
        raise ValueError("Choose a priority and action status from the list.")
    for key in DATES:
        if row[key]:
            try:
                row[key] = date.fromisoformat(row[key]).isoformat()
            except ValueError:
                raise ValueError(f"Check {key.replace('_', ' ')}. Use YYYY-MM-DD.") from None
            if not 1000 <= int(row[key][:4]) <= 2999:
                raise ValueError("Use a date between the years 1000 and 2999.")
    for a, b in (("grant_start", "grant_end"), ("started", "published")):
        if row[a] and row[b] and row[a] > row[b]:
            raise ValueError(f"Check the order of {a.replace('_', ' ')} and {b.replace('_', ' ')}.")
    if row["published"]:
        row["year"] = row["published"][:4]
    if row["year"] and not re.fullmatch(r"[12][0-9]{3}", row["year"]):
        raise ValueError("Use a four-digit year.")
    row["doi"] = canonical_doi(row["doi"])
    if row["doi"] and not re.fullmatch(r"10\.\d{4,9}/\S+", row["doi"]):
        raise ValueError("Check the DOI or leave it blank.")
    if row["pmid"] and not re.fullmatch("[0-9]+", row["pmid"]):
        raise ValueError("PMID must contain only digits.")
    if row["url"] and not valid_link(row["url"]):
        raise ValueError("Use a full http or https publication URL.")
    if row["email"] and not address(row["email"]):
        raise ValueError("Check the lead author's email address.")
    if row["reminders"] == "yes" and not (row["lead"] and row["email"]):
        raise ValueError("Enter the lead author's name and email for reminders.")
    for k in ("reminders", "deadline_done"):
        row[k] = "yes" if row[k] == "yes" else "no"
    # This option only comes from a deliberate editor action. Keep it out of
    # FIELDS, the public report schema and automatic spreadsheet mapping.
    choice = clean_choice(obj.get("uploader_reminder"))
    if choice:
        for key in choice["targets"]:
            if not row[key]:
                name = "Due date" if key == "due" else "Feedback due"
                raise ValueError(f"Enter {name} or remove that deadline from email reminders.")
        row["uploader_reminder"] = choice
    if "desktop_request" in obj:
        row["desktop_request"] = validate_request(row, obj["desktop_request"])
    row["source"] = row["source"] or "Manual"
    return row


def identity(row):
    title = normalized_text(row.get("title", ""))
    if len(title) < 12:
        title += (
            "|"
            + normalized_text(row.get("study", ""))
            + "|"
            + normalized_text(row.get("kind") or "Manuscript")
        )

    def digest(s):
        return hashlib.sha256(s.encode()).hexdigest() if s else None

    return digest(title), digest(canonical_doi(row.get("doi", ""))), digest(row.get("pmid", ""))


def open_dates(p):
    if p.get("stage") in ("Archived", "On hold"):
        return []
    # A published article remains published even with follow-up work.
    # Old publications without an explicit request retain their original status.
    targets = {"due", "feedback_due"}
    if p.get("stage") in CLOSED:
        targets = set((p.get("uploader_reminder") or {}).get("targets", ()))
        for choice in (p.get("desktop_reminders") or {}).values():
            targets.update(choice["targets"])
    deadlines = []
    if "due" in targets and p.get("due") and p.get("deadline_done") != "yes":
        deadlines.append((p["due"], "Paper"))
    if "feedback_due" in targets and p.get("feedback_due") and not p.get("feedback_received"):
        deadlines.append((p["feedback_due"], "Feedback"))
    return sorted(deadlines)


def flag(p, day=None):
    day = day or today()
    dates = open_dates(p)
    if not dates:
        return ""
    diff = (date.fromisoformat(dates[0][0]) - day).days
    return (
        "Overdue" if diff < 0 else "Due today" if not diff else "Due soon" if diff <= 7 else "Upcoming"
    )


def fold(s):
    return "".join(
        c for c in unicodedata.normalize("NFKD", str(s).casefold()) if not unicodedata.combining(c)
    )


def parts(p, key):
    if key == "people":
        from people import names

        return names(p)
    return [v.strip() for v in re.split(r"[;\n]", str(p.get(key) or "")) if v.strip()]


def select(
    rows,
    query="",
    filters=None,
    person="",
    scope="All",
    period="Any date",
    start=None,
    end=None,
    alert="",
    day=None,
):
    from people import matches

    terms = fold(query).split()
    for p in rows:
        if scope == "Current" and p["stage"] == "Archived":
            continue
        if scope == "Archived" and p["stage"] != "Archived":
            continue
        if scope == "Active" and p["stage"] in CLOSED:
            continue
        if scope in KINDS and (p["kind"] != scope or p["stage"] == "Archived"):
            continue
        if terms:
            hay = fold(
                " ".join(
                    str(v or "")
                    for k, v in p.items()
                    if k not in {"uploader_reminder", "desktop_reminders", "desktop_request"}
                )
            )
            if not all(t in hay for t in terms):
                continue
        if person and not matches(p, person):
            continue
        if any(
            wanted and not set(parts(p, k)).intersection(wanted)
            for k, wanted in (filters or {}).items()
        ):
            continue
        if alert and flag(p, day) != alert:
            continue
        if period != "Any date":
            lo = start.isoformat() if start else "0000"
            hi = end.isoformat() if end else "9999-12-31"
            if period == "grant":
                if not (
                    p.get("grant_start")
                    and p.get("grant_end")
                    and p["grant_start"] <= hi
                    and p["grant_end"] >= lo
                ):
                    continue
            elif period == "published" and not p.get("published") and p.get("year"):
                if not lo[:4] <= p["year"] <= hi[:4]:
                    continue
            else:
                dates = [d for d, _ in open_dates(p)] if period == "open" else [p.get(period)]
                if not any(d and lo <= d <= hi for d in dates):
                    continue
        yield p
