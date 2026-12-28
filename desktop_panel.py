"""Tracker alerts and opt-in calendar downloads. Data stays out of notification text."""

from datetime import UTC, datetime

import streamlit as st

import access
from desktop import MIAMI, actor_key, events_for, schedule, test_event
from desktop_browser import render_alerts
from desktop_calendar import calendar_bytes
from reminder_ui import TARGET_LABELS, am_pm, day_label


def saved_settings(rows, ids, old):
    chosen = [pid for row, pid in zip(rows, ids) if row.get("desktop_request")]
    if chosen:
        st.session_state.desktop_focus = chosen
        return " Schedule saved. Open Computer reminders below to enable alerts or download your calendar file."
    if schedule(old, st.session_state.actor):
        return " Computer reminders turned off for your name. Remove any old copies from your calendar."
    return ""


def _display_when(event):
    dt = datetime.fromtimestamp(event["when"], tz=MIAMI)
    return f"{dt:%b %d, %Y} at {am_pm(dt.strftime('%H:%M'))} Miami time"


def show_personal(row, name):
    choice = schedule(row, name)
    if not choice:
        return
    with st.expander("Your computer reminders", expanded=True):
        days = [day_label(n) for n in choice["offsets"]]
        if choice["weekly"]:
            days.append("Weekly while overdue")
        st.text(
            " and ".join(TARGET_LABELS[k] for k in choice["targets"])
            + "  ·  "
            + am_pm(choice["time"])
            + " Miami time"
        )
        st.caption(", ".join(days))
        upcoming = events_for([row], name)
        if upcoming:
            st.caption("Next reminder • " + _display_when(upcoming[0]))
        else:
            st.caption("No upcoming reminders. Check your dates, completion status and stage.")
        st.caption(
            "To change or turn off alerts, edit this paper. Manage imported events in your calendar."
        )


def _test_file():
    return calendar_bytes([test_event()])


def _downloads(rows, actor, focus, now):
    st.markdown("**After closing the tracker**")
    st.caption(
        "Import the file in Outlook Calendar using Add calendar → Upload from file. "
        "Check that the event reminder is on and desktop notifications are allowed."
    )
    if rows:
        options = ["All my reminders", "Choose papers"]
        if focus:
            options.insert(0, "Just saved")
        if len(rows) > 1:
            mode = st.radio("Calendar export", options, horizontal=True, key="pc_calendar_scope")
        else:
            mode = "All my reminders"
        if mode == "Just saved":
            rows = [r for r in rows if r["id"] in focus]
        elif mode == "Choose papers":
            ids = [r["id"] for r in rows]
            labels = {r["id"]: f"{r['id'][:8]} · {r.get('title', '')[:105]}" for r in rows}
            chosen = st.multiselect(
                "Papers for calendar", ids, format_func=labels.get, key="pc_calendar_selected"
            )
            rows = [r for r in rows if r["id"] in chosen]
        upcoming = events_for(rows, actor, now=now)
        if upcoming:
            first = upcoming[0]
            st.caption(
                f"{len(upcoming):,} upcoming calendar alerts. First • {_display_when(first)}. "
                "Each event shows the deadline type, due date and a short paper reference."
            )
            st.download_button(
                "Download calendar reminders",
                data=access.guarded_download(lambda: calendar_bytes(upcoming)),
                file_name="MILIMETER-reminders.ics",
                mime="text/calendar",
                on_click="ignore",
                key="desktop_ics",
                type="primary",
                icon=":material/calendar_add_on:",
            )
            st.caption(
                "This is a copy. Remove old events after edits or completion. Weekly schedules include the next 52 repeats. Using both methods can show two alerts."
            )
        elif rows:
            st.info(
                "No future alerts. Select a later Miami time or review completed and paused deadlines."
            )
    else:
        st.caption("To schedule an alert, add or edit a paper and open Computer reminders (optional).")
    st.download_button(
        "Test calendar reminder",
        data=_test_file,
        file_name="MILIMETER-test.ics",
        mime="text/calendar",
        key="test_ics",
        on_click="ignore",
        help="Import now to test a reminder in about five minutes. No paper is created.",
    )
    st.caption(
        "Import the test file right away. The test reminder is set for about five minutes after download."
    )


def _panel(reg, name, mode, controls, has_settings, focus, first):
    s = st.session_state
    # Check the shared session before reading reminders on every timed refresh.
    if s.get("actor") != name:
        return
    if not access.signed_in():
        return
    scope = mode + "|" + actor_key(name)
    now = datetime.now(UTC)
    try:
        # Reuse dashboard rows on a full render. Fragment ticks recheck the database.
        rows = first.pop() if first else (reg.reminder_rows(name) if has_settings else [])
        events = events_for(rows, name, now=now, browser=True)
    except Exception:
        if controls:
            st.warning("Could not refresh computer reminders. Refresh the tracker to try again.")
        return
    if controls:
        with st.expander("Computer reminders", expanded=bool(focus), icon=":material/notifications:"):
            st.markdown("**While this tab stays open**")
            st.caption(
                "Enable once in each browser. Enter the same full name when you return. "
                "Anyone using that name on this browser can receive the same alerts."
            )
            render_alerts(events, scope)
            _downloads(rows, name, focus, now)
    else:
        render_alerts(events, scope, controls=False)


_refresh = st.fragment(run_every=60)(_panel)


def show_panel(reg, name, mode, controls, rows):
    s = st.session_state
    focus = s.pop("desktop_focus", []) if controls else []
    first = []
    if rows is not None:
        personal = [row for row in rows if schedule(row, name)]
        first.append(personal)
        s.pc_settings = bool(personal)
    active = s.get("pc_settings", False)
    if not (controls or active):
        return
    # No timer or background reads for users with no reminder schedules.
    render = _refresh if active else _panel
    render(reg, name, mode, controls, active, focus, first)
