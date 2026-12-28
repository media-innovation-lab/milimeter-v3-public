"""Opt-in editor controls. Keep private reminder data out of the import grid."""

from datetime import date, time, timedelta

import streamlit as st

from model import today
from desktop import schedule
from reminders import clean_choice, clean_timing

TARGET_LABELS = {"due": "Paper deadline", "feedback_due": "Feedback deadline"}
# Start with common choices. Typing a number finds any other day within a year.
COMMON = (-30, -14, -7, -3, -2, -1, 0, 1, 3, 7, 14, 30)
DAYS = [*COMMON, *(n for n in range(-365, 366) if n not in COMMON)]
PANEL = "Email reminders (optional)"
COMPUTER = "Computer reminders (optional)"
TIMES = [f"{h:02}:{m:02}" for h in range(24) for m in range(0, 60, 15)]


def am_pm(value):
    return time.fromisoformat(value).strftime("%I:%M %p").lstrip("0")


def day_label(n):
    if not n:
        return "On the due date"
    unit = "day" if abs(n) == 1 else "days"
    return f"{abs(n)} {unit} " + ("before" if n < 0 else "after")


def _settings(key, old, *, preview, computer=False):
    """All manual controls are inside the existing form, so require no intermediate submit."""
    if computer:
        st.caption(
            "For your name only. Choose a future Miami time and check AM or PM. "
            "Paper and feedback dates are shared with the team."
        )
        clock = None
    else:
        st.caption(
            "One reminder schedule per paper, separate from the lead author. "
            "All team members can see and change the address. Use an approved address with permission."
        )
        a, b = st.columns([2, 1])
        email = a.text_input(
            "Reminder email",
            value=old.get("email", ""),
            max_chars=254,
            key=key + "_address",
            placeholder="name@example.org",
        )
        clock = b.time_input(
            "Time in Miami",
            value=time.fromisoformat(old.get("time", "09:00")),
            step=900,
            key=key + "_clock",
            help="Choose a time in 15-minute steps.",
        )
    a, b = st.columns([2, 3])
    targets = a.multiselect(
        "Deadlines",
        list(TARGET_LABELS),
        format_func=TARGET_LABELS.get,
        default=old.get("targets", ["due"]),
        key=key + "_targets",
    )
    offsets = b.multiselect(
        "Remind me",
        DAYS,
        format_func=day_label,
        default=old.get("offsets", [-7, 0]),
        key=key + "_days",
        help="Choose one or more days. Type a number for other intervals up to 365 days.",
    )
    if computer:
        a, b = st.columns([2, 3], vertical_alignment="bottom")
        clock = a.selectbox(
            "Time in Miami",
            TIMES,
            index=TIMES.index(old.get("time", "09:00")),
            format_func=am_pm,
            key=key + "_clock",
        )
        weekly = b.toggle(
            "Repeat weekly while overdue",
            value=old.get("weekly", False),
            key=key + "_weekly",
            help="The first weekly reminder is seven days late.",
        )
        st.caption(
            "After saving, use Computer reminders on the tracker to enable this browser or download a calendar file. No email is sent."
        )
        return {"time": clock, "targets": targets, "offsets": offsets, "weekly": weekly}
    weekly = st.toggle(
        "Repeat weekly while overdue",
        value=old.get("weekly", False),
        key=key + "_weekly",
        help="Starts seven days after the deadline. Mark the deadline met or feedback returned to stop.",
    )
    st.caption(
        "Local preview saves the request on this computer only. No email will be sent."
        if preview
        else "Delivery requires coordinator approval and a running email service. "
        "Archived and on-hold papers are paused."
    )
    return dict(
        email=email,
        time=clock.isoformat(timespec="minutes") if clock else "",
        targets=targets,
        offsets=offsets,
        weekly=weekly,
    )


def editor_schedule(old, key, *, preview):
    settings = old.get("uploader_reminder") or {}
    with st.expander(PANEL, expanded=bool(settings)):
        enabled = st.toggle("Send deadline reminders", value=bool(settings), key=key + "_request")
        st.caption(
            "Use Due date or Feedback due above, even for published articles. "
            "The publication date never sends a reminder."
        )
        choice = _settings(key, settings, preview=preview)
        return choice if enabled else {}


def computer_editor(old, name, key):
    prefs = schedule(old, name)
    with st.expander(COMPUTER, expanded=bool(prefs)):
        enabled = st.toggle("Remind me on this computer", value=bool(prefs), key=key + "_request")
        st.caption("Use Due date or Feedback due above, even for published articles.")
        choice = _settings(key, prefs, preview=False, computer=True)
        return choice if enabled else {}


def review_schedules(records, key, *, preview, computer=False):
    """Overlay this request on fresh editor records only. Return any blocking issue."""
    checked = [i for i, row in enumerate(records) if row["include"]]
    with st.expander(COMPUTER if computer else PANEL):
        if not checked:
            st.caption("Check Save beside at least one paper above to set reminders.")
            return ""
        if not st.toggle(
            "Remind me on this computer" if computer else "Send deadline reminders",
            key=key + "_request",
        ):
            st.caption("Optional for any paper, including articles already published online.")
            return ""
        targets = checked
        if len(records) > 1:
            mode = st.radio(
                "Apply reminders to",
                ["All checked papers", "Choose papers"],
                horizontal=True,
                key=key + "_scope",
            )
            if mode == "Choose papers":
                # Keep option positions stable when someone unchecks a grid row.
                # A subset must never silently become "all" or point to another paper.
                targets = st.multiselect(
                    "Papers for reminders",
                    range(len(records)),
                    key=key + "_papers",
                    format_func=lambda i: f"{i + 1} · {records[i]['title'][:120]}",
                    help="Choose only papers checked for saving in the table.",
                )
        st.caption("Share this schedule across the chosen papers. Edit each paper later to change it.")
        choice = _settings(key, {}, preview=preview, computer=computer)
        st.caption(
            "Dates below fill blanks only. Edit dates in the table above for individual papers. "
            "The publication date never counts as a deadline."
        )
        cols = st.columns(2)
        for col, name in zip(cols, choice["targets"]):
            missing = [i for i in targets if not records[i].get(name, "").strip()]
            label = "Due date" if name == "due" else "Feedback due"
            if not missing:
                col.caption(f"{label} will use the dates in the table.")
                continue
            value = col.date_input(
                label,
                value=None,
                min_value=date(1000, 1, 1),
                max_value=date(2999, 12, 31),
                format="MM/DD/YYYY",
                key=key + "_fill_" + name,
                help=f"Fills {len(missing)} blank date(s) on the papers chosen for reminders.",
            )
            if value:
                for i in missing:
                    records[i][name] = value.isoformat()
        if any(not records[i]["include"] for i in targets):
            return "A paper chosen for reminders is unchecked. Check Save in that row or remove it from the reminder list."
        if not targets:
            return "Choose at least one checked paper for reminders or turn reminders off."
        try:
            choice = clean_timing(choice) if computer else clean_choice(choice)
        except ValueError as exc:
            return str(exc)
        for i in targets:
            row = records[i]
            for field in choice["targets"]:
                if not row.get(field, "").strip():
                    return f"Row {i + 1} needs a date for {TARGET_LABELS[field].lower()} reminders."
            row["desktop_request" if computer else "uploader_reminder"] = choice
        st.caption(f"Reminders selected for {len(targets)} of {len(checked)} checked papers.")
        return ""


def next_dates(row, day):
    """Next calendar day for each requested deadline. No guesses about mail delivery."""
    setting = row.get("uploader_reminder")
    if not setting or row.get("stage") in ("On hold", "Archived"):
        return []
    upcoming = []
    for key in setting["targets"]:
        if (
            (key == "due" and row.get("deadline_done") == "yes")
            or (key == "feedback_due" and row.get("feedback_received"))
            or not row.get(key)
        ):
            continue
        deadline = date.fromisoformat(row[key])
        elapsed = (day - deadline).days
        offsets = [n for n in setting["offsets"] if n >= elapsed]
        if setting["weekly"]:
            offsets.append(max(1, (elapsed + 6) // 7) * 7)
        if offsets:
            upcoming.append((deadline + timedelta(days=min(offsets)), TARGET_LABELS[key]))
    return sorted(upcoming)


def describe_schedule(row, *, preview):
    choice = row.get("uploader_reminder")
    if not choice:
        return
    clock = time.fromisoformat(choice["time"]).strftime("%I:%M %p").lstrip("0")
    labels = [day_label(n) for n in choice["offsets"]]
    if choice["weekly"]:
        labels.append("Weekly while overdue")
    with st.expander("Email reminder request", expanded=True):
        st.text(f"{choice['email']}  ·  {clock} Miami time")
        st.caption(
            " and ".join(TARGET_LABELS[k] for k in choice["targets"]) + "  ·  " + ", ".join(labels)
        )
        upcoming = next_dates(row, today())
        if row.get("stage") in ("On hold", "Archived"):
            st.caption("Paused while this paper is on hold or archived.")
        elif not upcoming:
            st.caption("No remaining reminder dates. Review deadlines and timing to resume.")
        else:
            for day, label in upcoming:
                st.caption(f"{label}  ·  Next requested date including today  ·  {day:%b %d, %Y}")
        st.caption(
            "Local preview only. Email is off."
            if preview
            else "These are requested dates. Delivery depends on approval and the scheduled email service."
        )


def save_note(rows, *, preview):
    chosen = [row for row in rows if row.get("uploader_reminder")]
    if not chosen:
        return ""
    day = today()
    remaining = sum(bool(next_dates(row, day)) for row in chosen)
    note = f" Email reminders requested for {len(chosen)} paper" + ("." if len(chosen) == 1 else "s.")
    if remaining < len(chosen):
        note += f" {len(chosen) - remaining} paused or without remaining dates."
    if preview:
        return note + " Preview only. Email is off."
    return note + " Delivery requires approval and a running email service."
