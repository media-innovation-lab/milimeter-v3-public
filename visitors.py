"""Workspace visits, shown only after a valid name submission."""

import csv
from datetime import datetime
from html import escape
from io import StringIO

import streamlit as st

from access import guarded_download
from file_audit import EASTERN
from reporting import _csv_cell


def local_time(instant):
    return datetime.fromisoformat(instant).astimezone(EASTERN)


def visit_card(item):
    name = item["actor"]
    local = local_time(item["at"])
    count = item["count"]
    display = f"{local:%b} {local.day}, {local:%Y} · {local:%I:%M %p %Z}"
    label = f"{count:,} visit" + ("s" if count != 1 else "")
    return (
        '<div class="mv-person">'
        f'<div class="mv-top"><strong>{escape(name)}</strong><span>{label}</span></div>'
        f'<div class="mv-when">{escape(display)}</div></div>'
    )


def recent_visitors(summaries):
    with st.container(border=True, key="recent_visitors"):
        rows = "".join(visit_card(item) for item in summaries)
        if not rows:
            rows = '<div class="mv-when">No visits recorded yet.</div>'
        st.html(
            '<div class="mv-heading">Recent visitors</div>'
            '<div class="mv-subtitle">Latest visit per name · Miami time</div>'
            f'<div class="mv-list" tabindex="0">{rows}</div>'
        )
        return st.button("View visit history", icon=":material/history:", width="stretch")


def visit_rows(visits, name="", start=None, end=None):
    result = []
    match = " ".join(name.split()).casefold()
    for visit in visits:
        local = local_time(visit["at"])
        if match not in visit["actor"].casefold():
            continue
        if (start and local.date() < start) or (end and local.date() > end):
            continue
        result.append(
            {
                "Name": visit["actor"],
                "Date": local.strftime("%Y-%m-%d"),
                "Time in Miami": local.strftime("%I:%M:%S %p %Z"),
            }
        )
    return result


def visit_csv(rows):
    out = StringIO(newline="")
    writer = csv.writer(out, quoting=csv.QUOTE_ALL)
    writer.writerow(["Name", "Date", "Time in Miami"])
    for row in rows:
        writer.writerow([_csv_cell(row[k]) for k in ("Name", "Date", "Time in Miami")])
    return out.getvalue().encode("utf-8-sig")


def visit_history(visits):
    st.subheader("Visit history")
    st.caption(
        "Each row shows when someone submitted a name to open the tracker. Names are self-reported. Times are local to Miami."
    )
    a, b, c = st.columns([2, 1, 1])
    name = a.text_input("Search by name", key="visit_name")
    start = b.date_input("From", value=None, format="MM/DD/YYYY", key="visit_from")
    end = c.date_input("Through", value=None, format="MM/DD/YYYY", key="visit_through")
    if start and end and start > end:
        st.warning("Choose an end date on or after the start date.")
        return
    rows = visit_rows(visits, name, start, end)
    if not rows:
        st.info("No visits match these filters.")
        return
    st.caption(f"Showing {len(rows):,} of {len(visits):,} visits, most recent first.")
    st.dataframe(rows, hide_index=True, width="stretch", key="visit_details")
    st.download_button(
        "Download visit history (CSV)",
        data=guarded_download(lambda: visit_csv(rows)),
        icon=":material/download:",
        file_name="MILIMETER_visits.csv",
        mime="text/csv",
        on_click="ignore",
    )
