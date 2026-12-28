"""In-memory reports from the current filtered list. No database or account access."""

from __future__ import annotations

import csv
from datetime import date
import io
import math
import re
import unicodedata

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from ingest import DATE_FIELDS, KINDS, STAGES

# Public report schema and column order. Never serialize arbitrary keys from storage.
LABELS = {
    "title": "Title",
    "kind": "Type",
    "stage": "Stage",
    "lead": "Lead author",
    "study": "Study",
    "due": "Due date",
    "feedback_due": "Feedback due",
    "feedback_received": "Feedback returned",
    "owner": "Responsible person",
    "group": "Team / Group",
    "affiliation": "Affiliation",
    "priority": "Priority",
    "next_step": "Next step",
    "action_state": "Action status",
    "deadline_type": "Deadline type",
    "deadline_done": "Deadline completed",
    "started": "Start date",
    "submitted": "Submission date",
    "published": "Publication date",
    "year": "Year",
    "grant": "Grant / Award",
    "grant_start": "Grant start",
    "grant_end": "Grant end",
    "application": "Application / Proposal",
    "authors": "Authors",
    "senior": "Senior author",
    "contributors": "Contributor roles",
    "email": "Lead author email",
    "orcid": "ORCID",
    "aliases": "Author aliases",
    "journal": "Journal / Conference",
    "impact": "Impact factor",
    "doi": "DOI",
    "pmid": "PMID",
    "url": "Publication URL",
    "keywords": "Keywords",
    "abstract": "Abstract",
    "notes": "Notes",
    "reminders": "Lead author reminders",
    "file_count": "File count",
    "source": "Source",
    "created_by": "Created by",
    "created_at": "Created at",
    "updated_by": "Updated by",
    "updated_at": "Updated at",
    "id": "Paper ID",
    "version": "Version",
}
_TEMPLATE = (
    "title",
    "kind",
    "stage",
    "lead",
    "study",
    "due",
    "feedback_due",
    "feedback_received",
    "owner",
    "group",
    "affiliation",
    "grant",
    "application",
    "grant_start",
    "grant_end",
    "authors",
    "senior",
    "email",
    "contributors",
    "started",
    "submitted",
    "published",
    "year",
    "journal",
    "doi",
    "pmid",
    "url",
    "keywords",
    "notes",
)
_WIDTH = {
    "title": 48,
    "kind": 17,
    "stage": 22,
    "year": 11,
    "authors": 42,
    "contributors": 38,
    "next_step": 36,
    "email": 32,
    "journal": 32,
    "doi": 32,
    "url": 44,
    "keywords": 36,
    "abstract": 65,
    "notes": 46,
    "source": 38,
    "created_at": 32,
    "updated_at": 32,
    "id": 39,
    "file_count": 14,
    "version": 12,
    "study": 24,
    "grant": 28,
    "aliases": 28,
}
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, date):
        return value.isoformat()
    return _INVALID.sub("", str(value))


def _csv_cell(value):
    # Quoting alone does not stop spreadsheet applications from evaluating formulas.
    text = _text(value)
    start = unicodedata.normalize("NFKC", text).lstrip(" \t\r\n\ufeff\u200b").lstrip()
    if start.startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def _excel_value(cell, field, value):
    text = _text(value)
    if not text:
        return 1
    if field in DATE_FIELDS:
        try:
            cell.value = date.fromisoformat(text)
            cell.number_format = "yyyy-mm-dd"
            return 1
        except ValueError:
            pass
    if field in ("version", "file_count", "year") and re.fullmatch(r"(?:0|[1-9]\d{0,9})", text):
        cell.value = int(text)
        return 1
    # Assign real text, including leading equals signs and Excel error tokens.
    cell.value = text
    cell.data_type = "s"
    return sum(
        max(1, math.ceil(len(line) / max(8, _WIDTH.get(field, 23) - 4))) for line in text.splitlines()
    )


def _add_template_help(sheet, fields):
    hints = {
        "title": "Required. Enter one paper per row, starting in row 2.",
        "authors": "Separate names with semicolons. Preserve author order.",
        "grant": "Keep funding award numbers separate from proposal numbers.",
        "email": "Adding an address does not enable email reminders.",
        "contributors": "List names and their roles, separated by semicolons.",
    }
    for i, field in enumerate(fields, 1):
        col = get_column_letter(i)
        if field in DATE_FIELDS:
            sheet.column_dimensions[col].number_format = "yyyy-mm-dd"
            hints[field] = "Enter a date as YYYY-MM-DD or leave blank."
        if field in hints:
            sheet.cell(1, i).comment = Comment(hints[field], "(MIL)IMETER")
        if field in ("kind", "stage"):
            options = KINDS if field == "kind" else STAGES
            dv = DataValidation(
                type="list",
                formula1='"' + ",".join(options) + '"',
                allow_blank=True,
                showErrorMessage=True,
            )
            dv.errorTitle = "Choose an available value"
            dv.error = "Use the drop-down list or leave this cell blank."
            sheet.add_data_validation(dv)
            dv.add(f"{col}2:{col}50000")


def _workbook(rows, fields, *, blank=False):
    book = Workbook()
    book.properties.creator = "(MIL)IMETER"
    book.properties.title = "(MIL)IMETER | " + ("Paper import template" if blank else "Filtered papers")
    sheet = book.active
    sheet.title = "Papers"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B2"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.sheet_properties.tabColor = "087A74"
    sheet.row_dimensions[1].height = 35
    heading = Font(name="Calibri", bold=True, size=11, color="FFFFFF")
    head_align = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
    regular = Font(name="Calibri", size=11, color="173B41")
    emphasis = Font(name="Calibri", size=11, bold=True, color="005C57")
    body_align = Alignment(vertical="top", wrap_text=True, indent=1)
    stripes = [PatternFill("solid", fgColor=color) for color in ("EFF7F6", "FFFFFF")]
    # Preserve long abstracts beyond the Excel single-cell limit in adjacent columns.
    columns = []
    for field in fields:
        max_chars = max((len(_text(r.get(field))) for r in rows), default=0)
        for n in range(max(1, (max_chars + 32766) // 32767)):
            columns.append((field, n))
    for i, (field, n) in enumerate(columns, 1):
        label = LABELS[field] + (f" (part {n + 1})" if n else "")
        sheet.column_dimensions[get_column_letter(i)].width = _WIDTH.get(field, max(20, len(label) + 5))
        cell = sheet.cell(1, i, label)
        cell.font, cell.alignment = heading, head_align
        color = "075E5E" if i <= 8 else "153F4C"
        cell.fill = PatternFill("solid", fgColor=color)
    if blank:
        _add_template_help(sheet, fields)
    for pos, row in enumerate(rows, 2):
        lines = 1
        for col, (field, n) in enumerate(columns, 1):
            cell = sheet.cell(pos, col)
            text = _text(row.get(field))[n * 32767 : (n + 1) * 32767]
            lines = max(lines, _excel_value(cell, field, text))
            cell.font = emphasis if field == "title" else regular
            cell.alignment = body_align
            cell.fill = stripes[pos % 2]
        sheet.row_dimensions[pos].height = min(185, max(30, 16 * lines + 8))
    sheet.auto_filter.ref = sheet.dimensions
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def export(rows: list[dict], fmt: str) -> bytes:
    """Export only the supplied rows, in order, using the allowlisted report fields."""
    if fmt.lower() == "csv":
        out = io.StringIO(newline="")
        writer = csv.writer(out, quoting=csv.QUOTE_ALL)
        writer.writerow(LABELS.values())
        writer.writerows([_csv_cell(row.get(key)) for key in LABELS] for row in rows)
        return out.getvalue().encode("utf-8-sig")
    if fmt.lower() == "xlsx":
        return _workbook(rows, tuple(LABELS))
    raise ValueError("Choose CSV or XLSX.")


def template() -> bytes:
    """A header-only Excel tracker that can be populated and imported."""
    return _workbook([], _TEMPLATE, blank=True)
