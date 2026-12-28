"""Convert uploaded publication metadata into editable proposals. No writes or network I/O."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from itertools import chain, islice
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

# Each key (including its human-readable spelling) also works as a column header.
LABELS = {
    "title": "paper|paper title|manuscript title|article title|abstract title|publication title|paper abstract title|title of manuscript|title of paper|manuscript abstract title",
    "kind": "type|paper type|document type|publication type|manuscript type|paper kind",
    "authors": "author|byline|coauthors|co authors|author list|all authors|author names|author s",
    "lead": "lead author|first author|primary author|lead first author|lead author name",
    "email": "lead email|lead author email|author email|email address|lead author email address",
    "affiliation": "affiliations|affiliation s|institution|lab",
    "study": "studies|study name|study project|project|project name|study s",
    "group": "team|team group|research group|workgroup|groups",
    "owner": "responsible person|assigned to|person responsible|assignee",
    "priority": "paper priority|priority level",
    "next_step": "next action|next steps",
    "action_state": "action status|next step status",
    "deadline_type": "deadline category|due date type",
    "grant_start": "grant start date|award start|award start date",
    "grant_end": "grant end date|award end|award end date",
    "grant": "grants|grant award|grant award number|grant award numbers|grant s|grant number|grant numbers|grant id|award|award number|award numbers|funding|funding source|grant award id",
    "application": "application number|proposal|application numbers|proposal number|proposal numbers|application proposal number|application proposal|application id|proposal id",
    "stage": "current status|pipeline stage|status|manuscript status|paper status|status stage",
    "started": "start date|date started|started date|manuscript started|manuscrip started",
    "submitted": "submission date|submitted date|date submitted|date of submission|confirmed submission",
    "published": "published date|publication date|date published|date of publication",
    "due": "target deadline|due date|deadline|target date|paper due date|submission deadline",
    "feedback_due": "feedback due date|feedback deadline|feedback return date|feedback expected|feedback expected date|feedback return due",
    "feedback_received": "feedback returned|feedback returned date|feedback received date|date feedback returned|date feedback received",
    "year": "publication year|year published|published year|pub year",
    "journal": "target journal|journal name|conference|journal conference|venue|publication venue",
    "doi": "digital object identifier|doi link",
    "pmid": "pubmed id|pubmed identifier",
    "url": "publication url|link|article url|article link|publication link|source url|source link",
    "keywords": "key words|tags|keywords tags|keyword|keyword s",
    "abstract": "abstract text|summary",
    "notes": "comments|remarks|notes comments",
    "contributors": "contributor roles|contributors roles|roles|contributors and roles",
    "orcid": "orcid id|lead orcid|lead author orcid",
    "aliases": "alternative names|alternate names|maiden names|also published as|author aliases|name variants",
    "impact": "impact factor|journal impact factor|jif",
    "senior": "senior author|faculty lead|pi|principal investigator",
}
STAGES = {
    "Concept": "idea|not started|planning|proposed",
    "Drafting": "draft|writing|in progress|working draft",
    "Internal review": "internal|pi review|faculty review",
    "Ready to submit": "ready for submission|ready",
    "Submitted": "submitted to journal",
    "Under review": "in review|external review|peer review|under peer review",
    "Revision": "revisions|revise and resubmit|revision requested|r r|revising|revision required",
    "Accepted": "in press|accepted for publication",
    "Published": "published online",
    "On hold": "paused|hold",
    "Archived": "archive|historical",
}
KINDS = {
    "Manuscript": "paper|article",
    "Abstract": "conference abstract|poster|abstracts",
    "Publication": "published paper|published article|publications",
}
DATE_FIELDS = (
    "started",
    "due",
    "feedback_due",
    "feedback_received",
    "submitted",
    "published",
    "grant_start",
    "grant_end",
)
RESTRICTED = {
    "patient id",
    "medical record number",
    "mrn",
    "ssn",
    "subject id",
    "participant id",
    "social security number",
    "date of birth",
    "dob",
    "patient name",
}
DOI = re.compile(r"\b10\.\d{4,9}/[^\s<>\"']+", re.I)


def _key(value):
    if value is None:
        return ""
    return re.sub("[^a-z0-9]+", " ", unicodedata.normalize("NFKC", str(value)).casefold()).strip()


def _index(labels):
    return {_key(word): key for key, synonyms in labels.items() for word in [key, *synonyms.split("|")]}


HEADER, STAGE, KIND = map(_index, (LABELS, STAGES, KINDS))


def _clean(value):
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value)).strip()


def _date(text, epoch):
    if epoch is not None and re.fullmatch(r"\d{5}(?:\.\d+)?", text):
        return from_excel(float(text), epoch).date().isoformat()
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _proposal(values, source, warnings, epoch=None):
    row = {k: _clean(values.get(k)) for k in LABELS}
    row["source"] = source
    authors = re.split(r"[;\n|]|(?<=\s)and(?=\s)", row["authors"], flags=re.I)
    row["authors"] = "; ".join(a.strip() for a in authors if a.strip())
    if row["doi"]:
        match = DOI.search(row["doi"])
        if match:
            row["doi"] = match[0].rstrip(".,;")
    publication_year_only = False
    for field in DATE_FIELDS:
        raw = row[field]
        if not raw:
            continue
        if field == "published" and re.fullmatch(r"(?:19|20)\d{2}", raw):
            row["year"] = row["year"] or raw
            row[field] = ""
            publication_year_only = True
            continue
        row[field] = _date(raw, epoch)
        if not row[field]:
            warnings.append(
                f"{source}: verify {field.replace('_', ' ')}. The original value is in Notes."
            )
            row["notes"] = (row["notes"] + f"\nSource {field.replace('_', ' ')}: {raw}").strip()
    row["year"] = row["year"] or row["published"][:4]
    for name, lookup in (("stage", STAGE), ("kind", KIND)):
        if name == "stage":
            default = "Published" if row["published"] or publication_year_only else "Concept"
        else:
            default = "Publication" if row["stage"] == "Published" else "Manuscript"
        raw = row[name]
        row[name] = lookup.get(_key(raw), default)
        if raw and _key(raw) not in lookup:
            warnings.append(f"{source}: verify {name}. Unrecognized value retained in Notes.")
            row["notes"] = (row["notes"] + f"\nSource {name}: {raw}").strip()
    return row


def _author_legend(cover):
    """Use only explicit and unambiguous legacy 'Author List: Full Name - AB' codes."""
    legend = {}
    for cells in cover:
        line = ", ".join(_clean(x) for x in cells if x)
        parts = re.split(r"author list\s*:", line, maxsplit=1, flags=re.I)
        if len(parts) == 1:
            continue
        text = re.split(r"grant numbers?\s*:", parts[1], maxsplit=1, flags=re.I)[0]
        for entry in re.split(r"[,;]", text):
            match = re.fullmatch(r"\s*(.{3,140}?)\s*[-–]\s*([a-zA-Z]{2,6})\s*", entry)
            if match:
                name, code = match[1].strip(), match[2].upper()
                legend[code] = name if legend.get(code, name) == name else None
    return legend


def _table(rows, source, warnings, epoch=None):
    rows = iter(rows)
    first = list(islice(rows, 50))
    best = None
    score = 0
    for index, line in enumerate(first):
        labels = [_key(cell) for cell in line]
        if RESTRICTED.intersection(labels):
            raise ValueError(
                "This appears to include participant identifiers. Upload a publication-only file."
            )
        fields = [HEADER.get(label) for label in labels]
        known = len(set(fields) - {None})
        if "title" in fields and known > score:
            best = index, fields, labels
            score = known
    if best is None:
        warnings.append(f"{source}: no Title column in the first 50 rows. Skipped this table.")
        return []
    index, fields, labels = best
    legend = _author_legend(first[:index])
    unknown = [label for label, field in zip(labels, fields) if label and not field]
    if unknown:
        warnings.append(
            f"{source}: {len(unknown)} unmapped column(s), including {', '.join(s[:35] for s in unknown[:3])}. Check the original."
        )
    inferred = (
        "Abstract"
        if "abstract title" in labels or _key(source.split(" / ")[-1]) in ("abstract", "abstracts")
        else ""
    )
    results, skipped = [], 0
    for pos, line in enumerate(chain(first[index + 1 :], rows), index + 2):
        if pos > 50000:
            raise ValueError("This tracker exceeds 50,000 rows. Split it into smaller trackers.")
        record = {}
        for name, cell in zip(fields, line):
            if not name or cell is None:
                continue
            value = _clean(cell)
            if value and value != record.get(name):
                record[name] = "; ".join(filter(None, [record.get(name), value]))
        if not record.get("title") or (
            _key(record["title"]) == labels[fields.index("title")] and [_key(c) for c in line] == labels
        ):
            skipped += bool(record)
            continue
        for field in ("lead", "senior", "authors"):
            if legend and record.get(field):
                names = [v.strip() for v in record[field].split(";")]
                record[field] = "; ".join(legend.get(n.upper()) or n for n in names)
        if not record.get("kind"):
            record["kind"] = inferred
        results.append(_proposal(record, f"{source} / row {pos}", warnings, epoch))
    if skipped:
        warnings.append(f"{source}: skipped {skipped} untitled rows or repeated headers.")
    if legend:
        warnings.append(f"{source}: verify names expanded from the author legend.")
    return results


def _validate_office(data):
    with ZipFile(io.BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > 5000 or sum(item.file_size for item in files) > 256 * 1024**2:
            raise ValueError("Expanded Office package is too large for safe metadata extraction.")
        for item in files:
            if item.file_size > max(1024**2, item.compress_size * 500) or item.flag_bits & 1:
                raise ValueError("Cannot parse encrypted or excessively compressed Office contents.")
            if item.filename.lower().endswith("vbaproject.bin"):
                raise ValueError("Save a macro-free copy before uploading.")


def _xlsx(data, filename, warnings):
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    out = []
    try:
        if {"database", "data dictionary", "dashboard"} <= {_key(s) for s in workbook.sheetnames}:
            raise ValueError("Upload a publication-only workbook, without participant data.")
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                warnings.append(
                    f"Skipped hidden worksheet {sheet.title}. Remove hidden data before sharing."
                )
                continue
            if (sheet.max_column or 0) > 1000:
                raise ValueError("Please remove extra columns and formatting beyond column 1000.")
            out.extend(_table(sheet.values, f"{filename} / {sheet.title}", warnings, workbook.epoch))
    finally:
        workbook.close()
    return out


def _document(lines, filename, warnings):
    lines = [line.strip() for line in lines if line.strip()]
    if not lines:
        warnings.append("No readable text. An image-only document needs OCR or manual entry.")
        return []
    values = {}
    abstract = False
    for line in lines[:400]:
        if _key(line) in {"references", "bibliography"}:
            break
        parts = re.split("[:：]", line, maxsplit=1)
        label = _key(parts[0])
        name = HEADER.get(label)
        if name and (len(parts) == 2 or name == "abstract"):
            abstract = name == "abstract"
            if len(parts) == 2 and parts[1].strip() and name not in values:
                values[name] = parts[1].strip()
                if label == "abstract title":
                    values.setdefault("kind", "Abstract")
            continue
        if label in {"introduction", "methods", "background", "discussion", "results"}:
            abstract = False
        if abstract and len(values.get("abstract", "")) < 12000:
            values["abstract"] = (values.get("abstract", "") + " " + line).strip()
        if not values.get("doi") and DOI.search(line):
            values["doi"] = DOI.search(line)[0]
    if not values.get("title"):
        for line in lines[:10]:
            if (
                10 <= len(line) <= 350
                and len(line.split()) >= 3
                and not DOI.search(line)
                and not (
                    HEADER.get(_key(line.split(":")[0]))
                    or "@" in line
                    or "university of" in line.casefold()
                )
            ):
                values["title"] = line
                warnings.append("Title suggested from a heading. Verify it against the original.")
                break
    if not values.get("title"):
        warnings.append("No reliable title detected. Enter the title before saving.")
    warnings.append("Only one paper is suggested from the document text. Verify authors, dates and DOI.")
    return [_proposal(values, filename, warnings)]


def _docx(data, filename, warnings):
    from docx import Document

    document = Document(io.BytesIO(data))
    lines = [line for p in document.paragraphs for line in p.text.splitlines()]
    result = []
    for n, table in enumerate(document.tables, 1):
        rows = [[c.text.strip() for c in r.cells] for r in table.rows]
        if not rows:
            continue
        if len(rows[0]) == 2 and HEADER.get(_key(rows[0][0])) and not HEADER.get(_key(rows[0][1])):
            lines.extend(f"{r[0].rstrip(':')}: {r[1]}" for r in rows if len(r) == 2)
        elif any(HEADER.get(_key(label)) == "title" for label in rows[0]):
            result.extend(_table(rows, f"{filename} / table {n}", warnings))
    return result or _document(lines, filename, warnings)


def _pdf(data, filename, warnings):
    from pypdf import PdfReader

    pdf = PdfReader(io.BytesIO(data), strict=False)
    if pdf.is_encrypted:
        raise ValueError("Upload a permitted, unlocked PDF for extraction.")
    lines = []
    if len(pdf.pages) > 12:
        warnings.append("Only the first 12 PDF pages were examined.")
    for page in pdf.pages[:12]:
        lines.extend((page.extract_text() or "").splitlines()[:250])
    return _document(lines, filename, warnings)


def _citations(text, filename, warnings, ris):
    if ris:
        import rispy

        entries = rispy.loads(text)
    else:
        import bibtexparser
        from bibtexparser.latexenc import latex_to_unicode

        entries = bibtexparser.loads(text).entries
    results = []
    for n, entry in enumerate(entries, 1):

        def get(*keys):
            for key in keys:
                value = entry.get(key)
                if value:
                    if isinstance(value, list):
                        return "; ".join(value)
                    return value if ris else latex_to_unicode(value)
            return ""

        title = get("title", "primary_title")
        if not title:
            warnings.append(f"Skipped citation {n}, which had no title.")
            continue
        year = re.search(r"\b(?:19|20)\d{2}", get("year", "publication_year", "date"))
        values = dict(
            title=title,
            authors=get("authors", "author", "first_authors"),
            journal=get("journal", "journal_name", "alternate_title3", "secondary_title", "booktitle"),
            doi=get("doi"),
            pmid=get("pmid"),
            year=year[0] if year else "",
            url=(entry.get("urls") or [""])[0] if ris else get("url"),
            abstract=get("abstract", "notes_abstract"),
            keywords=get("keywords"),
            kind="Publication",
            stage="Published",
        )
        results.append(_proposal(values, f"{filename} / citation {n}", warnings))
    warnings.append(
        "Citations default to Published. Check for preprints, conference abstracts and other exceptions."
    )
    return results


def _decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252")
    if "\0" in text:
        raise ValueError("Invalid text file. Export as UTF-8 and try again.")
    return text


def _csv_delimiter(text):
    # Header detection still works when a legend above it has a different width.
    sample = text[:65536]
    best = (0, ",")
    for separator in (",", ";", "\t"):
        rows = csv.reader(io.StringIO(sample), delimiter=separator)
        for line in islice(rows, 50):
            known = {HEADER.get(_key(cell)) for cell in line} - {None}
            if "title" in known and len(known) > best[0]:
                best = len(known), separator
    return best[1]


def parse_file(filename: str, data: bytes) -> tuple[list[dict[str, str]], list[str]]:
    """Extract proposals only. Review them before attaching the original or saving."""
    filename = Path(filename.replace("\\", "/")).name
    suffix = Path(filename).suffix.lower()
    warnings = []
    if not data:
        raise ValueError("This file is empty.")
    try:
        if suffix in {".xlsx", ".docx"}:
            _validate_office(data)
        if suffix == ".csv":
            text = _decode(data)
            table = csv.reader(
                io.StringIO(text, newline=""), delimiter=_csv_delimiter(text), strict=True
            )
            rows = _table(table, filename, warnings)
        elif suffix in {".xlsx", ".docx", ".pdf"}:
            rows = {".xlsx": _xlsx, ".docx": _docx, ".pdf": _pdf}[suffix](data, filename, warnings)
        elif suffix in {".bib", ".bibtex", ".ris"}:
            rows = _citations(_decode(data), filename, warnings, suffix == ".ris")
        else:
            raise ValueError("Use a CSV, XLSX, DOCX, text PDF, BibTeX or RIS file.")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Could not read this file. Check its format or export a fresh copy.") from exc
    if not rows:
        warnings.append("No papers were extracted.")
    if len(warnings) > 25:
        warnings = warnings[:25] + [
            f"{len(warnings) - 25} additional warnings. Review all imported fields."
        ]
    return rows, warnings
