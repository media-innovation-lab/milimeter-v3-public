"""Check Miami deadlines every 15 minutes. Default runs are read-only, with no SMTP."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import smtplib
import ssl
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from email.message import EmailMessage
from zoneinfo import ZoneInfo

PAUSED = {"archived", "on hold"}
CLOSED = PAUSED | {"accepted", "published"}
LEAD_TIME = time(9)
TARGETS = ("due", "feedback_due")
ADDRESS = re.compile(
    r"[a-zA-Z0-9_+%-]+(?:\.[a-zA-Z0-9_+%-]+)*@"
    r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}"
)


def address(value: str) -> str:
    """Only bare email addresses are valid, never lists, display names or headers."""
    if not isinstance(value, str) or len(value) > 254 or not ADDRESS.fullmatch(value):
        return ""
    return value.lower()


def clean_choice(choice) -> dict:
    """Validate a single optional uploader schedule independently of paper metadata."""
    if choice is None or choice == {}:
        return {}
    if not isinstance(choice, dict):
        raise ValueError("Review the email reminder settings.")  # noqa: TRY004
    raw = choice.get("email")
    email = address(raw.strip(" ") if isinstance(raw, str) else "")
    if not email:
        raise ValueError("Enter one valid reminder email address.")
    return {"email": email, **clean_timing(choice)}


def clean_timing(choice) -> dict:
    """Validate only the calendar settings. No address or email consent is implied."""
    if not isinstance(choice, dict):
        raise ValueError("Review the reminder schedule.")
    targets = choice.get("targets")
    if not isinstance(targets, list) or not targets or any(k not in TARGETS for k in targets):
        raise ValueError("Choose a paper deadline, a feedback deadline, or both.")
    offsets = choice.get("offsets", [])
    if not isinstance(offsets, list) or any(
        type(day) is not int or not -365 <= day <= 365 for day in offsets
    ):
        raise ValueError("Choose whole days within 365 days of the deadline.")
    weekly = choice.get("weekly", False)
    if not isinstance(weekly, bool) or not (offsets or weekly):
        raise ValueError("Choose at least one reminder day or weekly overdue reminders.")
    clock = choice.get("time")
    if not isinstance(clock, str) or not re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):(?:00|15|30|45)", clock
    ):
        raise ValueError("Choose a Miami time in 15-minute increments.")
    return {
        "targets": [key for key in TARGETS if key in targets],
        "offsets": sorted(set(offsets)),
        "weekly": weekly,
        "time": clock,
    }


@dataclass(frozen=True, repr=False)
class Notice:
    key: str
    recipient: str
    category: str
    deadline: date
    days: int  # Days since deadline, negative before.
    reference: str = ""
    also_reserve: str = ""

    def message(self, sender: str) -> EmailMessage:
        # Exclude untrusted paper text, confidential titles and team access links.
        if self.days < 0:
            timing = f"due in {-self.days} day" + ("s" if self.days != -1 else "")
        else:
            timing = "due today" if not self.days else "overdue"
        locate = (
            f"Enter {self.reference} in Search tracker to find this paper."
            if self.reference
            else "Filter by the due date to find the paper."
        )
        message = EmailMessage()
        message["From"] = sender
        message["To"] = self.recipient
        message["Subject"] = f"(MIL)IMETER | {self.category} {timing}"
        message.set_content(
            f"Your {self.category.lower()} is {timing}.\n"
            f"Due date: {self.deadline.isoformat()} (Miami time)\n\n"
            f"Open (MIL)IMETER using your team's saved link. {locate}\n"
            "Update the deadline or mark the work complete when appropriate.\n\n"
            "If this was assigned to you in error, contact the MIL coordinator."
        )
        return message


def due_notices(paper: dict, today: date, *, at: time | None = None):
    """Use Miami wall time, or show the entire day's schedule if no time is given."""

    def field(name):
        return str(paper.get(name) or "").strip()

    pid, stage = field("id"), field("stage").casefold()
    if not pid or stage in PAUSED:
        return
    lead_enabled = (
        bool(field("lead")) and field("reminders").casefold() == "yes" and stage not in CLOSED
    )
    try:
        option = clean_choice(paper.get("uploader_reminder"))
    except ValueError:
        # Bad historical data cannot authorize mail or disable other papers and leads.
        option = {}
    if not lead_enabled and not option:
        return
    recipient = address(paper.get("email") or "")
    reference = (
        pid[:8]
        if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", pid, re.IGNORECASE)
        else ""
    )
    now = at if at is not None else time.max
    for key, category, done in (
        ("due", "Paper deadline", field("deadline_done").casefold() == "yes"),
        ("feedback_due", "Feedback deadline", bool(field("feedback_received"))),
    ):
        if done or not field(key):
            continue
        try:
            deadline = date.fromisoformat(field(key))
        except ValueError:
            continue
        days = (today - deadline).days
        weekly = days > 0 and days % 7 == 0
        lead_day = lead_enabled and (days in (-7, 0, 1) or weekly)
        personal_day = (
            bool(option)
            and key in option["targets"]
            and (days in option["offsets"] or (weekly and option["weekly"]))
        )
        if not (lead_day or personal_day):
            continue

        # Preserve the old lead key exactly. Neither time nor recipient edits
        # may rearm an attempted delivery for this deadline and calendar day.
        identity = [pid, key, deadline.isoformat(), days]
        lead_key = hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()
        combined = lead_day and personal_day and recipient == option["email"]
        if lead_day and not combined and now >= LEAD_TIME:
            yield Notice(lead_key, recipient, category, deadline, days, reference)
        if personal_day and now >= time.fromisoformat(option["time"]):
            # An overlap uses the uploader's time and consumes both slots.
            personal_key = hashlib.sha256(
                json.dumps(identity + ["uploader"]).encode("utf-8")
            ).hexdigest()
            yield Notice(
                personal_key,
                option["email"],
                category,
                deadline,
                days,
                reference,
                lead_key if combined else "",
            )


def allowlist(env) -> set[str]:
    raw = env.get("MILIMETER_REMINDER_TO", "").strip()
    if not raw:
        return set()
    approved = {address(s.strip()) for s in raw.split(",")}
    if "" in approved:
        raise ValueError("Invalid allowlist")
    return approved


def smtp_config(env) -> dict:
    if env.get("MILIMETER_REMINDERS_ENABLED") != "1":
        raise ValueError("Disabled")
    mode = env.get("MILIMETER_SMTP_TLS", "starttls")
    if mode not in {"starttls", "implicit"}:
        raise ValueError("TLS required")
    sender = address(env.get("MILIMETER_SMTP_FROM", ""))
    host = env["MILIMETER_SMTP_HOST"].strip()
    port = int(env.get("MILIMETER_SMTP_PORT", "587" if mode == "starttls" else "465"))
    user, secret = env["MILIMETER_SMTP_USER"], env["MILIMETER_SMTP_PASSWORD"]
    if not (host and user and secret and sender and 1 <= port <= 65535):
        raise ValueError("Incomplete settings")
    return {
        "sender": sender,
        "host": host,
        "port": port,
        "user": user,
        "secret": secret,
        "mode": mode,
    }


def connect(conf):
    tls = ssl.create_default_context()
    host, port = conf["host"], conf["port"]
    client = (
        smtplib.SMTP_SSL(host, port, timeout=20, context=tls)
        if conf["mode"] == "implicit"
        else smtplib.SMTP(host, port, timeout=20)
    )
    try:
        if conf["mode"] == "starttls":
            client.starttls(context=tls)
        client.login(conf["user"], conf["secret"])
        return client
    except Exception:
        client.close()
        raise


def run(reg, today, *, send=False, env=None, at: time | None = None) -> Counter:
    env = os.environ if env is None else env
    approved = allowlist(env)
    conf = smtp_config(env) if send else None
    if send and not approved:
        raise ValueError("Missing allowlist")
    counts = Counter()
    seen = set()
    recent = None
    client = None
    try:
        for paper in reg.papers():
            for notice in due_notices(paper, today, at=at):
                keys = (notice.key, notice.also_reserve) if notice.also_reserve else (notice.key,)
                if seen.intersection(keys):
                    continue
                seen.update(keys)
                counts["due"] += 1
                if notice.recipient not in approved:
                    counts["blocked"] += 1
                    continue
                counts["eligible"] += 1
                if not send:
                    continue
                # Avoid logging in to SMTP on every poll for already sent messages.
                # A stale snapshot is safe because the reservation is atomic.
                if recent is None:
                    recent = (
                        reg.attempted_since(today.isoformat())
                        if hasattr(reg, "attempted_since")
                        else set()
                    )
                if recent.intersection(keys):
                    counts["reserved"] += 1
                    continue
                # Unavailable SMTP must not consume a reservation. Reserve before
                # sending to avoid duplicates across concurrent workers or crashes.
                if client is None:
                    client = connect(conf)
                claimed = (
                    reg.reserve_group(keys)
                    if notice.also_reserve
                    else reg.reserve_notice(notice.key)
                )
                if not claimed:
                    counts["reserved"] += 1
                    continue
                try:
                    rejected = client.send_message(notice.message(conf["sender"]))
                    if rejected:
                        raise RuntimeError("Message refused")
                except Exception:  # noqa: BLE001 - all uncertain sends must remain reserved.
                    for key in keys:
                        reg.finish_notice(key, "failed")
                    counts["failed"] += 1
                    client.close()
                    client = None
                else:
                    for key in keys:
                        reg.finish_notice(key, "sent")
                    counts["sent"] += 1
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:  # noqa: BLE001 - best-effort SMTP shutdown.
                client.close()
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--send", action="store_true", help="Send approved notices if also enabled by admin."
    )
    options = parser.parse_args(argv)
    try:
        from registry import Registry

        if not os.environ.get("MILIMETER_DATABASE_URL"):
            raise ValueError("Missing shared registry")
        now = datetime.now(ZoneInfo("America/New_York"))
        today = now.date()
        counts = run(Registry.from_env(), today, send=options.send, at=now.time())
    except Exception:  # noqa: BLE001 - do not expose credentials or addresses to scheduler logs.
        # Raw SMTP/DB exceptions can contain recipients or secrets.
        print(
            "Job stopped. Check database, time zone, reminder settings and mail service. "
            "If sending was enabled, review reservations before retrying."
        )
        return 2
    labels = ("due", "eligible", "blocked", "reserved", "sent", "failed")
    print(
        today,
        "SEND" if options.send else "PREVIEW",
        " ".join(f"{key}={counts[key]}" for key in labels),
    )
    return int(bool(counts["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
