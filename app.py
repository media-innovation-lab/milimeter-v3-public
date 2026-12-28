"""(MIL)IMETER V3. Manuscript & Publication Hub for Streamlit Community Cloud."""

from collections import Counter
from datetime import date, timedelta
from html import escape
from pathlib import Path
import logging
import os

import pandas as pd
import streamlit as st

st.set_page_config(
    page_title="(MIL)IMETER · Manuscript & Publication Hub",
    page_icon=":material/library_books:",
    layout="wide",
)
from access import access, clear_access, guarded_download
from file_audit import eastern_timestamp
from model import (
    ACTIONS,
    PRIORITIES,
    CLOSED,
    DATES,
    FIELDS,
    KINDS,
    STAGES,
    flag,
    today,
    parts,
    select,
    prepare,
    identity,
    open_dates,
    valid_link,
)
from registry import EXTS
from reporting import LABELS, export, template
from ingest import parse_file
from multi_search import (
    browser_alternatives,
    CHOICES,
    search_many,
    merge_results,
    merge_review,
    scholar_link,
)
from scholar_citations import from_scholar, from_titles
from visitors import recent_visitors, visit_history
from study_reports import GROUPS, report_xlsx, summarize
from reminder_ui import describe_schedule, editor_schedule, review_schedules, save_note, computer_editor
from desktop_panel import show_panel, show_personal, saved_settings
import people

s = st.session_state
ROOT = Path(__file__).resolve().parent


def h(v):
    return escape(str(v), quote=True)


def dt(d):
    return date.fromisoformat(d).strftime("%b %d, %Y").replace(" 0", " ") if d else "—"


def section(t):
    st.html(f'<div class="mil-section">{h(t)}</div>')


def empty(t, body):
    st.html(f'<div class="mil-blank"><b>{h(t)}</b>{h(body)}</div>')


def fail(exc):
    if isinstance(exc, ValueError):
        st.error(str(exc))
    else:
        logging.error("V3 operation failed (%s)", type(exc).__name__)
        st.error(
            "Could not confirm this operation. Refresh to check the latest saved data before retrying. Contact your coordinator if this continues."
        )


def route(page="Tracker", **data):
    if s.get("page", "Tracker") in ("Tracker", "Reports") and page not in ("Tracker", "Reports"):
        s.kept_filters = {k: s[k] for k in s if k.startswith("ft_")}
    s.page = page
    s.update(data)
    if page == "Tracker":
        for k in (
            "draft",
            "reviewed",
            "raw_file",
            "warnings",
            "detail",
            "prepared",
            "editor",
            "origin",
            "results",
            "preview_file",
        ):
            s.pop(k, None)
    st.rerun()


def reset_filters():
    s.pop("kept_filters", None)
    for k in list(s):
        if k.startswith("ft_") or k == "pager":
            del s[k]


def home(message):
    reset_filters()
    s.message = message
    route()


def header():
    st.html("<style>" + (ROOT / "style.css").read_text(encoding="utf-8") + "</style>")
    st.html("""<div class="mil-header">
    <svg viewBox="0 0 54 54" width="52" height="52" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
    <rect width="54" height="54" rx="15" fill="#075C59"/>
    <path fill="none" d="M11 16L25 21V40L11 35ZM43 16L29 21V40L43 35Z" stroke="#fff" stroke-width="2.4" stroke-linejoin="round"/>
    <path d="M17 21V29M21 23V28M35 23V30M39 21V27" stroke="#8CDACC" stroke-width="2.1" stroke-linecap="round"/>
    <circle cx="27" cy="13" r="3.5" fill="#FFAE62"/></svg>
    <div><div class="mil-logo"><span>(MIL)</span>IMETER</div>
    <div class="mil-sub">Manuscript &amp; Publication Hub</div></div>
    <div class="mil-mark">MIL &nbsp; / &nbsp; TSCS <b>V3</b></div></div>""")


def nav(mode):
    c = st.columns([4.25, 1.15, 1.45, 1.15], vertical_alignment="center")
    c[0].html(
        f'<div class="mil-person"><b>{h(s.actor)}</b> <span> &nbsp;·&nbsp; {mode}</span></div>'
    )
    if c[1].button(
        "Refresh", icon=":material/refresh:", width="stretch", help="Refresh the shared tracker"
    ):
        s.pop("prepared", None)
    if c[2].button("Change name", icon=":material/person:", width="stretch",
                   help="Correct your name in the current session. Use Sign out to switch users."):
        approval = s["_approval"]
        s.clear()
        s["_approval"] = approval
        st.rerun()
    c[3].button("Sign out", icon=":material/logout:", width="stretch", on_click=clear_access)
    if msg := s.pop("message", None):
        st.success(msg)
    if s.get("page", "Tracker") != "Tracker":
        if st.button("Back to tracker", icon=":material/arrow_back:"):
            route()
        return
    buttons = [
        ("Add paper", "add", "Edit"),
        ("Import", "upload_file", "Import"),
        ("Find publications", "travel_explore", "Discover"),
        ("File library", "folder_open", "Files"),
        ("Reports", "bar_chart", "Reports"),
    ]
    cols = st.columns([1.1, 1, 1.55, 1.18, 1.05])
    for c, (label, icon, page) in zip(cols, buttons):
        if c.button(
            label,
            icon=f":material/{icon}:",
            type="primary" if page == "Edit" else "secondary",
            width="stretch",
        ):
            route(page, editor=None)


def metrics(rows):
    day = today()
    alerts = Counter(flag(p, day) for p in rows)
    stats = [
        ("Papers & abstracts", len(rows), ""),
        ("In progress", sum(p["stage"] not in CLOSED for p in rows), ""),
        ("Due within 7 days", alerts["Due soon"] + alerts["Due today"], "soon"),
        ("Overdue", alerts["Overdue"], "late"),
        ("Published", sum(p["stage"] == "Published" for p in rows), ""),
    ]
    items = "".join(
        f'<div class="metric {style if v else ""}"><span>{label}</span><strong>{v:,}</strong></div>'
        for label, v, style in stats
    )
    st.html(f'<div class="summary">{items}</div>')


def filters(rows, description=None):
    for k, value in s.pop("kept_filters", {}).items():
        if k not in s:
            s[k] = value
    a, b, c = st.columns([2.7, 1.2, 0.85], vertical_alignment="bottom")
    query = a.text_input(
        "Search tracker", placeholder="Title, keyword, author, DOI, study or grant", key="ft_query"
    )
    scope = b.selectbox(
        "Collection",
        ["All", "Current", "Active", *KINDS, "Archived"],
        key="ft_scope",
        help="All includes archived work. Current excludes archived papers. Active also excludes published, accepted and on-hold work.",
    )
    c.button("Reset", icon=":material/filter_alt_off:", on_click=reset_filters, width="stretch")
    chosen = {}
    with st.expander("Filters  ·  People, groups, studies, grants and dates", expanded=False):
        options = [
            ("people", "Authors & contributors"),
            ("group", "Team / group"),
            ("study", "Study"),
            ("grant", "Grant / award"),
            ("affiliation", "Affiliation"),
            ("stage", "Stage"),
            ("kind", "Type"),
            ("year", "Publication year"),
            ("created_by", "Added by"),
        ]
        cs = st.columns(3)
        for n, (k, label) in enumerate(options):
            vals = sorted({v for p in rows for v in parts(p, k)}, key=str.casefold)
            widget = "ft_" + k
            if widget in s and any(x not in vals for x in s[widget]):
                s[widget] = [x for x in s[widget] if x in vals]
            chosen[k] = cs[n % 3].multiselect(label, vals, key="ft_" + k)
        a, b = st.columns(2)
        person = a.text_input(
            "Name variant or ORCID",
            key="ft_person",
            help="Name matches may include initials. Confirm authorship in the paper.",
        )
        alert = b.selectbox(
            "Earliest open deadline",
            ["", "Overdue", "Due today", "Due soon", "Upcoming"],
            format_func=lambda x: x or "All",
            key="ft_flag",
        )
        periods = {
            "Any date": "Any date",
            "open": "Open deadlines",
            "due": "Paper due date",
            "feedback_due": "Expected feedback",
            "feedback_received": "Feedback returned",
            "started": "Start date",
            "submitted": "Submission date",
            "published": "Publication date",
            "grant": "Grant period overlaps",
        }
        a, b, c = st.columns(3)
        period = a.selectbox("Date to filter", list(periods), format_func=periods.get, key="ft_when")
        start = b.date_input("From", value=None, format="MM/DD/YYYY", key="ft_from")
        end = c.date_input("Through", value=None, format="MM/DD/YYYY", key="ft_to")
        quick = st.checkbox("Next 90 days of open deadlines", key="ft_90")
        if quick:
            period, start, end = "open", today(), today() + timedelta(days=89)
        if (start or end) and period == "Any date":
            period = "open"
            st.caption("This range applies to open paper and feedback deadlines.")
        if period == "published":
            st.caption("Year-only publication dates match anywhere in the selected calendar years.")
        st.caption(
            "Selections within a filter match any selected value. Different filters apply together."
        )
    if start and end and start > end:
        st.error("The end of the range must follow the start.")
        return []
    if description is not None:
        description["Collection"] = scope
        if query.strip():
            description["Search"] = query.strip()
        for k, label in options:
            if chosen[k]:
                description[label] = "; ".join(chosen[k])
        if person.strip():
            description["Name variant or ORCID"] = person.strip()
        if alert:
            description["Earliest open deadline"] = alert
        if period != "Any date":
            description["Date to filter"] = periods[period]
        if quick:
            description["Next 90 days of open deadlines"] = "Yes"
        if start:
            description["From"] = start.isoformat()
        if end:
            description["Through"] = end.isoformat()
    return list(select(rows, query, chosen, person, scope, period, start, end, alert))


def deadline_block(p):
    f = flag(p)
    color = "late-text" if f == "Overdue" else "soon-text" if f in ("Due today", "Due soon") else ""
    due = dt(p["due"]) + (" · done" if p["deadline_done"] == "yes" else "")
    feedback = (
        ("Returned " + dt(p["feedback_received"]))
        if p["feedback_received"]
        else ("Feedback " + dt(p["feedback_due"]))
    )
    label = (open_dates(p)[0][1] + " · " + f.lower()) if f else "No open deadline"
    st.html(f'<div class="period"><b class="{color}">{h(label)}</b><br/>Due {due}<br/>{feedback}</div>')


def tracker(rows, visitors):
    filtered = filters(rows)
    metrics(filtered)
    with st.container(key="paper_and_visitors"):
        left, right = st.columns([3, 1.13], gap="medium")
        with left:
            paper_list(rows, filtered)
        with right:
            if recent_visitors(visitors):
                route("Visits")


def paper_list(rows, filtered):
    a, b = st.columns([3, 1.3], vertical_alignment="bottom")
    with a:
        section(f"Tracker  ·  {len(filtered):,} of {len(rows):,}")
    order = b.selectbox(
        "Sort by", ["Deadline first", "Latest update", "Title A–Z"], label_visibility="collapsed"
    )
    if not filtered:
        if rows:
            empty("No matches", "Reset filters or select All to include archived work.")
        else:
            empty(
                "Ready for the first paper",
                "Choose Add paper, import a tracker or document, or search for a published article.",
            )
        return
    if order == "Deadline first":
        filtered.sort(key=lambda p: (open_dates(p) or [("9999-12-31", "")])[0])
    elif order == "Title A–Z":
        filtered.sort(key=lambda p: p["title"].casefold())
    with st.expander("Download filtered papers"):
        downloads(filtered)
    pages = (len(filtered) + 11) // 12
    if s.get("pager", 1) > pages:
        s.pop("pager", None)
    page = st.selectbox("Page", range(1, pages + 1), key="pager") if pages > 1 else 1
    for p in filtered[(page - 1) * 12 : page * 12]:
        with st.container(border=True):
            a, b, c = st.columns([3.4, 1.5, 0.78], vertical_alignment="center")
            who = p["owner"] or p["lead"] or "Unassigned"
            sub = "   ·   ".join(x for x in [p["study"], p["grant"], p["group"], who] if x)
            a.html(
                f'<span class="tag">{h(p["stage"])}</span><span class="subtag">{h(p["kind"])} &nbsp;·&nbsp; {p["file_count"]} {"file" if p["file_count"] == 1 else "files"}</span>'
                f'<div class="mil-paper">{h(p["title"])}</div><div class="mil-muted">{h(sub)}</div>'
            )
            with b:
                deadline_block(p)
            if c.button("Open", key="open_" + p["id"], width="stretch"):
                route("Paper", detail=p["id"])


def downloads(rows):
    if not rows:
        return
    a, b = st.columns(2)
    # Generate files only on request. Capture the precise displayed row set.
    for col, fmt, mime in [
        (a, "csv", "text/csv"),
        (b, "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ]:
        col.download_button(
            f"{'Excel' if fmt == 'xlsx' else 'CSV'}  ·  {len(rows)} papers",
            data=guarded_download(lambda f=fmt: export(rows, f)),
            file_name=f"MILIMETER_V3_{today()}.{fmt}",
            mime=mime,
            icon=":material/download:",
            on_click="ignore",
            width="stretch",
        )


def reports(rows):
    st.subheader("Reports")
    criteria = {}
    selected = filters(rows, criteria)
    metrics(selected)
    if not criteria:  # Invalid date range has already been explained in the filter.
        return
    download_row = st.container()
    section("Workload and outcomes")
    dimension = st.selectbox(
        "Group by",
        ["study", *[k for k in GROUPS if k != "study"]],
        format_func=GROUPS.get,
        key="report_by",
    )
    day = today()
    with download_row:
        a, b = st.columns(2)
        a.download_button(
            "Download CSV",
            data=guarded_download(lambda: export(selected, "csv")),
            file_name=f"MILIMETER_papers_{day}.csv",
            mime="text/csv",
            on_click="ignore",
            width="stretch",
            icon=":material/download:",
        )
        b.download_button(
            "Download Excel report",
            data=guarded_download(lambda: report_xlsx(selected, dimension, criteria, day)),
            file_name=f"MILIMETER_by_{dimension}_{day}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            on_click="ignore",
            width="stretch",
            icon=":material/download:",
        )
        st.caption(
            f"{len(selected):,} matching {'paper' if len(selected) == 1 else 'papers'}. "
            f"Excel includes a summary by {GROUPS[dimension].lower()}, paper details and applied filters. "
            "CSV includes paper details."
        )
    if not selected:
        empty(
            "No matching papers",
            "Choose different filters or add a paper. Downloads will contain no paper rows.",
        )
        return
    data = summarize(selected, dimension, day)
    st.dataframe(data, hide_index=True, width="stretch")
    st.caption(
        "Completion counts accepted or published papers out of all matching papers. Papers with multiple contributors or grants count once per matching group. Duration uses only papers with both dates."
    )
    section("Publication stages")
    st.bar_chart(
        pd.Series(Counter(p["stage"] for p in selected), name="Papers"),
        horizontal=True,
        color="#00776e",
        height=270,
    )
    with st.expander("Recent activity for matching papers"):
        ids = {p["id"] for p in selected}
        history("report_history", paper_ids=ids)


def history(key, titles=None, **filters):
    size = 50
    events, count, page = reg.history_page(s.get(key, 1), size=size, **filters)
    if not events:
        st.caption("No activity recorded.")
        return
    if count > size:
        if key in s and s[key] != page:
            s[key] = page
        pages = (count + size - 1) // size
        st.number_input("History page", min_value=1, max_value=pages, step=1, key=key)
        st.caption(f"Page {page:,} of {pages:,} · {count:,} events, newest first")
    for e in events:
        changes = []
        if titles and e["paper_id"] in titles:
            changes.append(titles[e["paper_id"]])
        for k, val in e["detail"].items():
            value = " → ".join(str(x or "—") for x in val) if isinstance(val, list) else str(val)
            changes.append(f"{LABELS.get(k, k.title())} · {value}")
        st.html(
            f'<div class="mil-muted"><b>{h(e["event"])} · {h(e["actor"])}</b> &nbsp; {h(eastern_timestamp(e["at"]))}<br/>{h("  /  ".join(changes) or "Saved")}</div>'
        )


def docs_panel(docs, titles):
    if not docs:
        empty("No files yet", "Original uploads appear here after a paper is saved.")
        return
    st.caption(
        f"{len(docs):,} originals · {sum(d['size'] for d in docs) / 1048576:,.2f} MB before database overhead"
    )
    search_term = (
        st.text_input("Search filenames, uploaders or paper titles", key="lib_query").strip().casefold()
    )
    visible = [
        d
        for d in docs
        if search_term
        in " ".join([d["name"], d["creator"], *(titles.get(i, "") for i in d["papers"])]).casefold()
    ]
    if not visible:
        st.info("No matching files.")
        return
    options = {d["id"]: d for d in visible}

    labels = {
        i: f"{d['name']} · {d['creator']} · {eastern_timestamp(d['at'])}" for i, d in options.items()
    }
    duplicates = Counter(labels.values())

    def file_label(i):
        label = labels[i]
        return f"{label} · {i[:8]}" if duplicates[label] > 1 else label

    picked = st.selectbox("Original file or version", list(options), format_func=file_label)
    doc = options[picked]
    with st.container(border=True):
        st.html(
            f'<div class="mil-paper">{h(doc["name"])}</div><div class="mil-muted">Uploaded by {h(doc["creator"])} &nbsp;·&nbsp; {h(eastern_timestamp(doc["at"]))} &nbsp;·&nbsp; {doc["size"]:,} bytes</div>'
        )
        st.caption(f"Linked to {len(doc['papers'])} paper(s)")
        if len(doc["papers"]) > 10:
            st.dataframe(
                [{"Linked paper": titles.get(pid, "Linked paper")} for pid in doc["papers"]],
                hide_index=True,
                width="stretch",
            )
        else:
            for pid in doc["papers"]:
                st.text(titles.get(pid, "Linked paper"))
        ready = s.get("prepared")
        if not ready or ready[0] != picked:
            if st.button("Prepare original", icon=":material/download:", type="primary"):
                name, data = reg.download(picked, s.actor)
                s.prepared = (picked, name, data)
                st.rerun()
        else:
            st.download_button(
                "Download original",
                data=guarded_download(lambda: ready[2]),
                file_name=ready[1],
                mime="application/octet-stream",
                type="primary",
                on_click="ignore",
                icon=":material/download:",
            )
            st.caption("The saved file size and SHA-256 checksum match.")
        with st.expander("File history"):
            st.caption(
                "Preparing a file logs a request. The app cannot confirm that a browser completed the download."
            )
            history("file_history_" + picked, titles, doc=picked)


def paper(rows, preview):
    p = next((item for item in rows if item["id"] == s.detail), None)
    if not p:
        st.warning("This paper is unavailable. Refresh the tracker.")
        return
    st.html(f'<span class="tag">{h(p["stage"])}</span> {h(p["kind"])}<h2>{h(p["title"])}</h2>')
    st.html(
        f'<div class="mil-muted">Added by {h(p["created_by"])} · {h(eastern_timestamp(p["created_at"]))}<br>Last updated by {h(p["updated_by"])} · {h(eastern_timestamp(p["updated_at"]))} · Version {p["version"]}</div>'
    )
    if st.button("Edit paper or attach a file", type="primary", icon=":material/edit:"):
        route("Edit", editor=p)
    with st.container(border=True):
        a, b = st.columns([3, 2])
        with a:
            st.text("Lead author  ·  " + (p["lead"] or "Unassigned"))
            st.text("Responsible  ·  " + (p["owner"] or "Unassigned"))
            st.text(
                "Study  ·  " + (p["study"] or "—") + "       Grant / award  ·  " + (p["grant"] or "—")
            )
        with b:
            deadline_block(p)
    show_personal(p, s.actor)
    if email_ui:
        describe_schedule(p, preview=preview)
    for k in FIELDS:
        if (
            k
            in (
                "kind",
                "stage",
                "title",
                "lead",
                "owner",
                "study",
                "grant",
                "due",
                "deadline_done",
                "feedback_received",
                "source",
            )
            or not p[k]
        ):
            continue
        if k == "url" and valid_link(p[k]):
            st.link_button("Open publication", p[k])
        else:
            st.html(
                f'<div class="mil-muted" style="white-space:pre-wrap"><b>{h(LABELS.get(k, k))}</b> &nbsp; {h(p[k])}</div>'
            )
    st.text("Source  ·  " + p["source"])
    with st.expander("History and responsibility changes"):
        history("paper_history_" + p["id"], pid=p["id"])
    if p["file_count"]:
        section("Attached files")
        docs_panel(reg.documents(p["id"]), {x["id"]: x["title"] for x in rows})


def editor(preview):
    existing = s.get("editor")
    old = existing or {}
    st.subheader("Update paper" if existing else "Add a paper or abstract")
    st.caption(
        "Only the title is required. Use the Stage field to archive a paper or return it to the tracker."
    )
    form_id = "paper_" + old.get("id", "new") + "_" + str(old.get("version", ""))
    data = {}
    choices = {
        "stage": list(STAGES),
        "kind": list(KINDS),
        "priority": PRIORITIES,
        "action_state": ACTIONS,
    }

    def field(col, key, tip=None):
        label = LABELS.get(key, key)
        val = old.get(key, "")
        if key in choices:
            opts = choices[key]
            choice = val if val in opts else "Medium" if key == "priority" else opts[0]
            data[key] = col.selectbox(label, opts, index=opts.index(choice), help=tip)
        elif key in DATES:
            d = col.date_input(
                label,
                date.fromisoformat(val) if val else None,
                format="MM/DD/YYYY",
                min_value=date(1000, 1, 1),
                max_value=date(2999, 12, 31),
                help=tip,
            )
            data[key] = d.isoformat() if d else ""
        elif key in ("notes", "abstract", "authors", "contributors"):
            data[key] = col.text_area(label, val, height=100, help=tip)
        else:
            data[key] = col.text_input(label, val, help=tip)

    with st.form(form_id):
        data["title"] = st.text_area("Title *", old.get("title", ""), height=86, max_chars=1500)
        a, b, c = st.columns(3)
        field(a, "kind")
        field(
            b,
            "stage",
            "Choose Archived to remove a paper from Current without deleting it. Change the stage again to restore it.",
        )
        field(c, "priority")
        field(a, "lead")
        field(b, "owner", "The person responsible for the next step.")
        field(c, "group", "Separate multiple groups with semicolons.")
        field(a, "study")
        field(b, "grant", "Use semicolons for more than one grant.")
        field(
            c, "affiliation", "For example MIL or TSCS. Separate multiple affiliations with semicolons."
        )
        section("Deadlines and feedback")
        a, b, c = st.columns(3)
        field(a, "due")
        field(b, "feedback_due", "When feedback is expected.")
        field(c, "feedback_received", "The date feedback actually came back.")
        field(a, "deadline_type")
        field(b, "email")
        with c:
            data["deadline_done"] = (
                "yes"
                if st.checkbox("Paper deadline met", value=old.get("deadline_done") == "yes")
                else "no"
            )
            data["reminders"] = old.get("reminders", "no")
            if email_ui:
                data["reminders"] = (
                    "yes"
                    if st.checkbox(
                        "Request lead reminders",
                        value=old.get("reminders") == "yes",
                        help="For ongoing papers only. For published or accepted work, use Email reminders below.",
                    )
                    else "no"
                )
        if email_ui:
            data["uploader_reminder"] = editor_schedule(old, form_id, preview=preview)
        elif old.get("uploader_reminder") or old.get("reminders") == "yes":
            with st.expander("Previous email settings"):
                st.caption("Computer alerts are separate. This app does not send email.")
                if st.checkbox("Remove earlier email reminder requests for this paper"):
                    data["uploader_reminder"] = {}
                    data["reminders"] = "no"
        data["desktop_request"] = computer_editor(old, s.actor, "pc_" + form_id)
        with st.expander("People, responsibilities and grants"):
            a, b = st.columns(2)
            field(a, "authors", "Separate names with semicolons.")
            field(b, "contributors", "Enter one person per line, followed by | and their role.")
            field(a, "senior")
            field(b, "aliases", "Separate name variants with semicolons.")
            field(a, "orcid")
            field(b, "application", "Optional proposal or application number.")
            field(a, "grant_start")
            field(b, "grant_end")
            field(a, "next_step")
            field(b, "action_state")
        with st.expander("Publication details, milestones and notes"):
            a, b, c = st.columns(3)
            field(a, "started")
            field(b, "submitted")
            field(c, "published")
            field(a, "year")
            field(b, "journal")
            field(c, "impact")
            field(a, "doi")
            field(b, "pmid")
            field(c, "url")
            field(st, "keywords")
            field(st, "abstract")
            field(st, "notes")
        file = st.file_uploader(
            "Attach an original or a new version",
            type=list(EXTS),
            help="Optional. Use Import for automatic extraction.",
        )
        st.caption(
            "Approved papers and tracker files only. Never include participant data. Everyone in the workspace can download originals."
        )
        save = st.form_submit_button(
            "Save changes" if existing else "Save paper", type="primary", width="stretch"
        )
    if save:
        note = save_note([prepare(data)], preview=preview)
        if old.get("uploader_reminder") and data.get("uploader_reminder") == {}:
            note = " Uploader reminders turned off."
        ids = reg.save(
            [data], s.actor, editing=existing, original=(file.name, file.getvalue()) if file else None
        )
        note += saved_settings([data], ids, old)
        home(("Paper updated." if existing else "Paper added to the tracker.") + note)


def import_panel():
    st.subheader("Import papers")
    st.write(
        "Choose a document, a tracker or a citation export. Review the proposed rows before saving anything."
    )
    st.download_button(
        "Blank Excel template",
        template(),
        file_name="MILIMETER_import.xlsx",
        icon=":material/download:",
        on_click="ignore",
    )
    file = st.file_uploader(
        "Upload a source file", type=["csv", "xlsx", "pdf", "docx", "bib", "bibtex", "ris"]
    )
    st.caption(
        "Only share approved research materials. The entire original, including every worksheet and excluded row, will be available in the file library."
    )
    if file and st.button("Review import", type="primary"):
        src = (file.name, file.getvalue())
        try:
            with st.spinner("Reading metadata…"):
                rows, warnings = parse_file(*src)
        except Exception as exc:
            if isinstance(exc, ValueError):
                st.error(str(exc))
            else:
                st.error(
                    "This file could not be read. Check its format and remove password protection before importing."
                )
            return
        if not rows:
            for warn in warnings[:8]:
                st.text(warn)
            st.warning(
                "No paper titles could be extracted. For a scan, enter the title manually and attach the file."
            )
            if file.name.lower().endswith((".pdf", ".docx")):
                route(
                    "Review",
                    draft=[{"title": "", "source": file.name}],
                    raw_file=src,
                    warnings=warnings,
                )
            return
        route("Review", draft=rows, raw_file=src, warnings=warnings)


def fallback_links(links):
    if links:
        st.caption(
            "No results came back from these sources. You can also try the same search in your browser."
        )
        for name, link in links.items():
            st.link_button("Search directly in " + name, link)


def discovery():
    st.subheader("Find publications")
    st.caption(
        "Only send public search terms to outside services. Verify the author, publication status and identifiers before saving."
    )
    with st.expander("Search by a researcher’s name variants or ORCID"):
        with st.form("person"):
            f = st.text_input("Published name", s.get("profile", {}).get("name", ""))
            aliases = st.text_input(
                "Other published names",
                s.get("profile", {}).get("aliases", ""),
                help="Up to two additional names separated by semicolons.",
            )
            orcid = st.text_input("Researcher ORCID", s.get("profile", {}).get("orcid", ""))
            if st.form_submit_button("Use these search terms"):
                s.profile = people.profile(f, aliases, orcid)
                s.pub_text = s.profile["orcid"] or s.profile["author_query"]
                s.search_mode = "ORCID" if s.profile["orcid"] else "Author"
    a, b = st.columns(2)
    sources = a.multiselect(
        "Sources",
        CHOICES,
        default=["PubMed"],
        key="search_sources",
        placeholder="Choose one or more sources",
    )
    mode = b.selectbox("Search by", ["Keywords", "Author", "DOI", "ORCID"], key="search_mode")
    query = ""
    if sources != ["PubMed RSS"]:
        query = st.text_input("Search terms", key="pub_text").strip()
    feed = ""
    feed_only = sources == ["PubMed RSS"]
    if "PubMed RSS" in sources:
        feed = st.text_input(
            "Official PubMed RSS URL",
            key="search_feed",
            placeholder="Paste a saved PubMed feed"
            if feed_only
            else "Optional · Leave blank to skip the feed",
        ).strip()
        if feed_only:
            st.caption(
                "RSS reads a saved feed. For a regular author or keyword search, choose PubMed under Sources."
            )
    scholar = "Google Scholar" in sources
    if scholar:
        st.caption(
            "Google Scholar opens in a separate tab. Add its citations or titles on the review screen to see them alongside the other results."
        )
        if query:
            st.link_button("Open in Google Scholar", scholar_link(query, mode))
    ready = bool(sources) and bool(feed if feed_only else query)
    if st.button("Search publications", type="primary", disabled=not ready):
        with st.spinner("Searching selected sources…"):
            groups, issues = search_many(sources, query, mode, rss_url=feed, limit=20)
            rows = merge_results(groups)
        warnings = [f"{name} · {issue}" for name, notes in issues.items() for issue in notes]
        alternatives = browser_alternatives(groups, query, mode, feed)
        if rows or scholar:
            info = dict(
                counts={name: len(group) for name, group in groups.items()},
                alternatives=alternatives,
                scholar_url=scholar_link(query, mode) if scholar else "",
                batch=0,
            )
            route("Review", draft=rows, warnings=warnings, raw_file=None, results=info)
        for note in warnings:
            st.text(note)
        if alternatives:
            fallback_links(alternatives)
        elif not warnings:
            st.info("No results returned. Check the search terms or try another source.")


def scholar_panel(info):
    """Collect citations for this review only. Adding results never stores the uploaded file."""
    st.link_button("Open in Google Scholar", info["scholar_url"])
    batch = info["batch"]
    with st.expander("Add Google Scholar results", expanded=not s.draft):
        st.caption(
            "In Scholar, choose Cite → BibTeX under a result. Paste one or more citations below or upload an export. Only the paper details go into this review."
        )
        method = st.radio(
            "Add from Scholar",
            ["Citations", "Titles only"],
            horizontal=True,
            label_visibility="collapsed",
            key="gs_method",
        )
        if method == "Titles only":
            pasted = st.text_area("One title per line", key=f"gs_titles_{batch}")
            files = []
        else:
            pasted = st.text_area("Paste BibTeX or RIS", key=f"gs_text_{batch}")
            files = st.file_uploader(
                "Citation files or a Scholar library CSV",
                type=["bib", "bibtex", "ris", "csv"],
                accept_multiple_files=True,
                key=f"gs_files_{batch}",
            )
        if st.button("Add to results", disabled=not (pasted.strip() or files)):
            if method == "Titles only":
                extra, notes = from_titles(pasted)
            else:
                extra, notes = from_scholar(pasted, [(f.name, f.getvalue()) for f in files])
            if extra:
                s.warnings = list(dict.fromkeys(s.warnings + notes))
                return extra
            for note in notes:
                st.warning(note)
    return []


def add_scholar(extra, initial, edited, select_all):
    """Merge without re-querying providers or discarding edits already made in the grid."""
    info = s.results
    try:
        merged = merge_review(info["counts"], s.draft, initial, edited, extra, select_all)
    except ValueError as exc:
        st.warning(str(exc))
        return
    if any(s.get(f"{kind}_batch_{info['batch']}_request") for kind in ("pc", "schedule")):
        s.warnings.append(
            "The results changed. Select the papers and set reminders again before saving."
        )
    info["counts"]["Google Scholar"] += len(extra)
    info["batch"] += 1
    s.draft = merged
    st.rerun()


def review(existing, preview):
    st.subheader("Review before saving")
    st.caption(
        "Check each title and author. Edit cells directly. Uncheck a row to skip it, or check it again to restore it."
    )
    info = s.get("results")
    extra = []
    if info:
        counts = "   ·   ".join(f"{name} ({n})" for name, n in info["counts"].items())
        st.caption(f"{counts}   ·   {len(s.draft)} results after combining matches")
        fallback_links(info.get("alternatives"))
        if info["scholar_url"]:
            extra = scholar_panel(info)
        if not s.draft:
            if extra:
                add_scholar(extra, [], [], False)
            for note in s.warnings:
                st.text(note)
            st.info("Add results from Google Scholar above to review them here.")
            return
    if s.get("warnings"):
        with st.expander(f"Check {len(s.warnings)} import notes", expanded=True):
            for note in s.warnings[:40]:
                st.text(note)
    original = s.get("raw_file")
    if original:
        st.text("Original file  ·  " + original[0])
        st.caption(
            "Saving any row stores the complete original once, even when some rows are excluded. Leave out files containing sensitive data."
        )
    columns = [k for k in LABELS if k in FIELDS and k not in ("deadline_done", "reminders")]
    if info:
        columns.remove("source")
        columns.insert(columns.index("title") + 1, "source")
    seen = [set(), set(), set()]

    def duplicate(p):
        keys = identity(p)
        hit = any(key and key in seen[i] for i, key in enumerate(keys))
        for i, key in enumerate(keys):
            if key:
                seen[i].add(key)
        return hit

    for p in existing:
        duplicate(p)
    initial = []
    select_all = bool(original)
    if not original and len(s.draft) > 1:
        select_all = st.checkbox("Select all results without a duplicate warning")
    for p in s.draft:
        dupe = duplicate(p)
        values = {k: str(p.get(k) or "") for k in columns}
        values["kind"] = values["kind"] or "Manuscript"
        values["stage"] = values["stage"] or "Concept"
        checked = bool(select_all and not dupe)
        if info and "_checked" in p and p["_checked"][0] == select_all:
            checked = bool(p["_checked"][1] and not dupe)
        initial.append(
            {
                "include": checked,
                "check": "Check duplicate" if dupe else "",
                **values,
            }
        )
    if any(i["check"] for i in initial):
        st.warning(
            "Possible duplicates found. Compare their titles, DOIs and PMIDs before saving. Existing papers will never be overwritten by an import."
        )
    st.caption(
        "Dates use YYYY-MM-DD. Only checked rows will be added. Open a row below to read the full metadata."
    )
    opts = {
        "include": st.column_config.CheckboxColumn("Save", pinned=True, width="small"),
        "check": st.column_config.TextColumn("Check", width="small"),
        "title": st.column_config.TextColumn("Title", width="large", pinned=True),
        "kind": st.column_config.SelectboxColumn("Type", options=list(KINDS)),
        "stage": st.column_config.SelectboxColumn("Stage", options=list(STAGES)),
    }
    config = {**{k: LABELS[k] for k in columns}, **opts}
    if info:
        config["source"] = st.column_config.TextColumn("Source", width="medium")
    config["priority"] = st.column_config.SelectboxColumn("Priority", options=PRIORITIES)
    config["action_state"] = st.column_config.SelectboxColumn("Action status", options=ACTIONS)
    updated = st.data_editor(
        pd.DataFrame(initial),
        column_config=config,
        disabled=["source", "check"],
        hide_index=True,
        key="review_grid_" + str(select_all) + (f"_{info['batch']}" if info else ""),
        width="stretch",
        height=min(490, 80 + len(initial) * 38),
    )
    records = updated.fillna("").to_dict("records")
    if extra:
        add_scholar(extra, initial, records, select_all)
    selected = [p for p in records if p["include"]]
    with st.expander("Review a full paper"):
        i = st.selectbox(
            "Choose a row",
            range(len(records)),
            format_func=lambda i: f"{i + 1} · {records[i]['title'][:120]}",
        )
        p = records[i]
        for k in columns:
            if p[k]:
                st.text(f"{LABELS[k]}  ·  {p[k]}")
        if valid_link(p.get("url", "")):
            st.link_button("Open source", p["url"])
    batch = info["batch"] if info else "file"
    issue = review_schedules(records, f"pc_batch_{batch}", preview=preview, computer=True)
    if email_ui:
        email_issue = review_schedules(records, f"schedule_batch_{batch}", preview=preview)
        issue = issue or email_issue
    if issue:
        st.warning(issue)
    verified = st.checkbox(
        "I have reviewed the selected papers, their authors and any original file for team sharing.",
        key=f"verify_results_{info['batch']}" if info else None,
    )
    if st.button(
        f"Save selected ({len(selected)})",
        disabled=not selected or not verified or bool(issue),
        type="primary",
    ):
        clean = []
        for n, p in enumerate(records):
            if not p["include"]:
                continue
            try:
                clean.append(prepare(p))
            except ValueError as exc:
                st.error(f"Row {n + 1} · {exc}")
                return
        note = save_note(clean, preview=preview)
        with st.spinner("Saving papers and checking for duplicates…"):
            ids = reg.save(selected, s.actor, original=original)
        note += saved_settings(clean, ids, {})
        home(
            f"Saved {len(selected)} paper(s)" + (" and the original file." if original else ".") + note
        )


def main():
    global reg, email_ui
    email_ui = os.getenv("MILIMETER_EMAIL_UI") == "1"
    header()
    reg, mode = access()
    preview = False
    nav(mode)
    page = s.get("page", "Tracker")
    if page == "Edit":
        editor(preview)
    elif page == "Import":
        import_panel()
    elif page == "Discover":
        discovery()
    elif page == "Visits":
        visit_history(reg.visits())
    elif page == "Tracker":
        rows, visitors = reg.dashboard()
        tracker(rows, visitors)
    else:
        rows = reg.papers()
        if page == "Review":
            review(rows, preview)
        elif page == "Paper":
            paper(rows, preview)
        elif page == "Files":
            st.subheader("File library")
            docs_panel(reg.documents(), {p["id"]: p["title"] for p in rows})
        elif page == "Reports":
            reports(rows)
    show_panel(reg, s.actor, mode, page == "Tracker", rows if page == "Tracker" else None)
    st.divider()
    st.caption(
        "The Media and Innovation Lab  /  TSCS    ·    Times shown in Miami time    ·    Keep the team password and shared materials private."
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        fail(err)
