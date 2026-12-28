"""One filtered snapshot for the on-screen breakdown and the three-sheet report."""

from datetime import date
from io import BytesIO
from math import ceil

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from model import CLOSED, flag, parts
from reporting import _text, export

GROUPS = {
    "study": "Study",
    "grant": "Grant / award",
    "people": "Authors & contributors",
    "owner": "Responsible person",
    "group": "Team / group",
    "year": "Publication year",
    "created_by": "Added by",
    "stage": "Stage",
    "affiliation": "Affiliation",
    "kind": "Type",
}

COLUMNS = (
    "Group",
    "Total",
    "Active",
    "Overdue",
    "Due within 7 days",
    "Accepted or published",
    "Complete (%)",
    "Mean days to publication",
)


def _counts(rows, day):
    complete = active = late = soon = duration = dated = 0
    for row in rows:
        active += row.get("stage") not in CLOSED
        complete += row.get("stage") in ("Accepted", "Published")
        status = flag(row, day)
        late += status == "Overdue"
        soon += status in ("Due today", "Due soon")
        if row.get("started") and row.get("published"):
            elapsed = (
                date.fromisoformat(row["published"]) - date.fromisoformat(row["started"])
            ).days
            if elapsed >= 0:
                duration += elapsed
                dated += 1
    total = len(rows)
    return (
        total,
        active,
        late,
        soon,
        complete,
        round(100 * complete / total, 1) if total else None,
        round(duration / dated, 1) if dated else None,
    )


def summarize(rows, dimension, day):
    """Count a paper once per associated group. Input must already be filtered."""
    if dimension not in GROUPS:
        raise ValueError("Choose a supported report grouping.")
    groups = {}
    for pos, paper in enumerate(rows):
        identity = paper.get("id") or ("row", pos)
        for label in parts(paper, dimension) or ["Unassigned"]:
            groups.setdefault(label, {}).setdefault(identity, paper)
    return [
        dict(zip(COLUMNS, (label, *_counts(groups[label].values(), day))))
        for label in sorted(groups, key=lambda x: (x == "Unassigned", x.casefold(), x))
    ]


_TEAL = "075E5E"
_INK = "153F4C"
_WHITE = "FFFFFF"
_TINT = "EAF6F4"
_RED = "A1282E"


def _cell(
    sheet,
    row,
    col,
    value,
    *,
    span=1,
    bg=_WHITE,
    fg=_INK,
    bold=False,
    size=11,
    align="left",
):
    """Write literals only. A formula-like name or search term stays text."""
    if span > 1:
        sheet.merge_cells(start_row=row, end_row=row, start_column=col, end_column=col + span - 1)
    cell = sheet.cell(row, col)
    if isinstance(value, str):
        cell.value = _text(value)
        cell.data_type = "s"
    else:
        cell.value = value
    cell.font = Font(name="Calibri", size=size, color=fg, bold=bold)
    cell.fill = PatternFill("solid", fgColor=bg)
    cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True, indent=1)
    return cell


def _layout(sheet, widths, freeze, color):
    sheet.sheet_view.showGridLines = False
    sheet.sheet_view.zoomScale = 90
    sheet.freeze_panes = freeze
    sheet.sheet_properties.tabColor = color
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    for n, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(n)].width = width


def _height(value, chars):
    lines = sum(max(1, ceil(len(s) / chars)) for s in str(value or "").splitlines())
    return min(405, max(30, 16 * lines + 10))


def _summary(sheet, rows, data, label, day):
    _layout(sheet, [36, 11, 12, 13, 17, 21, 16, 23], "B7", _TEAL)
    sheet.print_title_rows = "1:6"
    _cell(
        sheet,
        1,
        1,
        f"Paper summary    /    {label}",
        span=4,
        fg=_WHITE,
        bg=_TEAL,
        bold=True,
        size=18,
    )
    _cell(
        sheet,
        1,
        5,
        f"(MIL)IMETER     /     {day:%B %d, %Y}     /     Miami",
        span=4,
        fg=_WHITE,
        bg=_TEAL,
        align="right",
        bold=True,
    )
    sheet.row_dimensions[1].height = 43
    sheet.row_dimensions[2].height = 7
    # These numbers come from papers directly. Group counts can overlap.
    total, active, late, _soon, complete, _, _ = _counts(rows, day)
    for pos, (title, value) in enumerate(
        [
            ("Matching papers", total),
            ("Active", active),
            ("Overdue", late),
            ("Accepted or published", complete),
        ]
    ):
        col = pos * 2 + 1
        bg = _TINT if pos % 2 == 0 else "F2F6F9"
        _cell(sheet, 3, col, title, span=2, bg=bg, bold=True)
        _cell(
            sheet,
            4,
            col,
            value,
            span=2,
            bg=bg,
            fg=_RED if pos == 2 and late else _TEAL,
            bold=True,
            size=18,
        )
    sheet.row_dimensions[3].height = 25
    sheet.row_dimensions[4].height = 30
    note = (
        "A paper can appear in several groups. See Papers for the filtered list and Filters for definitions."
        if data
        else "No papers matched the selected filters."
    )
    _cell(sheet, 5, 1, note, span=8, fg="416368")
    sheet.row_dimensions[5].height = 30
    for col, title in enumerate((label, *COLUMNS[1:]), 1):
        _cell(
            sheet,
            6,
            col,
            title,
            bg=_INK,
            fg=_WHITE,
            bold=True,
            align="right" if col > 1 else "left",
        )
    sheet.row_dimensions[6].height = 48
    for n, item in enumerate(data, 7):
        sheet.row_dimensions[n].height = _height(item["Group"], 29)
        for col, key in enumerate(COLUMNS, 1):
            value = item[key]
            color = _TEAL if col == 1 else _RED if col == 4 and value else _INK
            cell = _cell(
                sheet,
                n,
                col,
                value,
                bg=_WHITE if n % 2 else _TINT,
                fg=color,
                bold=col in (1, 2) or color == _RED,
                align="left" if col == 1 else "right",
            )
            if col == 7:
                cell.value = value / 100
                cell.number_format = "0.0%"
            elif col == 8:
                cell.number_format = "#,##0.0"
            elif col > 1:
                cell.number_format = "#,##0"
    sheet.auto_filter.ref = f"A6:H{6 + len(data)}"


def _filters(sheet, filters, label, day):
    _layout(sheet, [32, 94], "A3", _INK)
    _cell(
        sheet,
        1,
        1,
        "Filters and definitions",
        span=2,
        bg=_TEAL,
        fg=_WHITE,
        bold=True,
        size=17,
    )
    sheet.row_dimensions[1].height = 40
    sections = [
        (
            "Report settings",
            [
                ("Report date (Miami)", day.isoformat()),
                ("Group by", label),
                *filters.items(),
            ],
        ),
        (
            "How to read this report",
            [
                (
                    "Selection",
                    (
                        "Values within a filter match any selection. Different filters apply together. "
                        "Filtering the workbook after download does not recalculate this snapshot."
                    ),
                ),
                (
                    "Group totals",
                    (
                        "Each paper counts once in every group listed on it, including co-listed "
                        "groups. Unassigned means no group value was recorded. Group totals may overlap."
                    ),
                ),
                (
                    "Active",
                    "Excludes accepted, published, archived and on-hold papers.",
                ),
                (
                    "Overdue",
                    (
                        "The earliest open paper or feedback deadline falls before the report date. "
                        "Includes requested follow-ups on accepted and published papers."
                    ),
                ),
                (
                    "Due within 7 days",
                    (
                        "The earliest open deadline is today or up to seven calendar days ahead. "
                        "Includes requested follow-ups on accepted and published papers. Overdue papers count separately."
                    ),
                ),
                (
                    "Complete (%)",
                    "Accepted or published papers divided by all matching papers in the group.",
                ),
                (
                    "Mean days to publication",
                    (
                        "Average calendar days from start to publication for papers with "
                        "both dates. A blank means no date pairs were available."
                    ),
                ),
            ],
        ),
    ]
    n = 2
    for title, entries in sections:
        _cell(sheet, n, 1, title, span=2, bg=_INK, fg=_WHITE, bold=True)
        sheet.row_dimensions[n].height = 28
        for key, value in entries:
            text = _text(value)
            # Long multi-selections can exceed a single Excel cell or row.
            for offset in range(0, max(1, len(text)), 1500):
                n += 1
                piece = text[offset : offset + 1500]
                name = key if offset == 0 else "Continued"
                bg = _WHITE if n % 2 else _TINT
                _cell(sheet, n, 1, name, bg=bg, fg=_TEAL, bold=True)
                _cell(sheet, n, 2, piece, bg=bg)
                sheet.row_dimensions[n].height = max(_height(name, 25), _height(piece, 72))
        n += 1


def report_xlsx(rows, dimension, filters, day):
    """Return a self-contained, static report for the exact supplied selection."""
    rows = list(rows)
    data = summarize(rows, dimension, day)
    label = GROUPS[dimension]
    book = load_workbook(BytesIO(export(rows, "xlsx")))
    book.properties.title = f"(MIL)IMETER | {label} report | {day.isoformat()}"
    papers = book["Papers"]
    papers.print_title_rows = "1:1"
    papers.column_dimensions["A"].width = min(
        100,
        max(60, 12 + max((len(_text(p.get("title"))) for p in rows), default=0) // 18),
    )
    for index, paper in enumerate(rows, 2):
        height = _height(paper.get("title"), int(papers.column_dimensions["A"].width * 0.70))
        papers.row_dimensions[index].height = max(height, papers.row_dimensions[index].height or 0)
    _summary(book.create_sheet("Summary", 0), rows, data, label, day)
    _filters(book.create_sheet("Filters"), filters, label, day)
    book.active = 0
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
