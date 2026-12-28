"""Read only the citations a user selects and supplies. No remote lookups or writes."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

from ingest import HEADER, RESTRICTED, _csv_delimiter, _decode, _key, parse_file

# The Scholar library export labels its journal column "Publication".
_SCHOLAR_COLUMNS = {
    "publication": "journal",
    "publication name": "journal",
    "venue": "journal",
    "booktitle": "journal",
    "book title": "journal",
    "author names": "authors",
    "article url": "url",
    "article link": "url",
    "scholar url": "url",
    "google scholar url": "url",
    "articleurl": "url",
    "paper url": "url",
    "source link": "url",
    "publication year": "year",
}
_FIELDS = (
    "title",
    "authors",
    "lead",
    "journal",
    "year",
    "published",
    "doi",
    "url",
    "pmid",
    "abstract",
    "keywords",
    "affiliation",
    "grant",
    "study",
)
_BIB = re.compile(r"(?im)^[ \t]*@[a-z]+\s*[{(]")
_RIS = re.compile(r"(?im)^[ \t]*TY\s*-\s*\w+")
_SUFFIXES = {".bib", ".bibtex", ".ris", ".csv"}
_REVIEW = (
    "Verify the publication status and proposed lead author before saving. "
    "The first listed author may not be the lead."
)


def _clean(value):
    return " ".join(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value or "")).split())


def _names(raw, *, comma_list=False):
    # Preserve 'Family, Given' forms, including compound surnames and initials.
    authors = []
    for author in re.split(r"[;|\r\n]|(?<=\s)(?:and|&)(?=\s)", raw, flags=re.IGNORECASE):
        name = re.sub(r" *, *", ", ", _clean(author)).strip(", ")
        if not name or name.casefold() in {"others", "et al.", "et al", "...", "…"}:
            continue
        # Also accept comma-separated lists of complete natural-order names.
        chunks = name.split(", ")
        if (
            comma_list
            and len(chunks) > 1
            and all(len(p.split()) > 1 for p in chunks)
            and not any(
                re.match(r"^(?:de|del|van|von|da|dos|la|le)\s", p, re.IGNORECASE) for p in chunks
            )
            and not any(all(len(word.rstrip(".")) == 1 for word in p.split()) for p in chunks)
        ):
            authors.extend(chunks)
        else:
            authors.append(name)
    return authors


def _safe_link(value):
    if not value or re.search(r'[\s\x00-\x1f<>"\\]', value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None:
            _ = parsed.port  # Reject malformed port numbers.
            return value
    except ValueError:
        pass
    return ""


def _candidate(data, warnings):
    row = {k: _clean(data.get(k)) for k in _FIELDS}
    title = row["title"]
    if not title or not any(c.isalnum() for c in title):
        warnings.append("Skipped an entry without a usable title.")
        return None
    raw_authors = data.get("authors") or ""
    names = _names(raw_authors, comma_list="source" not in data and ";" not in raw_authors)
    row["authors"] = "; ".join(names)
    row["lead"] = row["lead"] or next(iter(names), "")
    row.update(kind="Publication", stage="Published", source="Google Scholar")
    year = re.match(r"^([12]\d{3})(?:$|[ /.-])", row["year"])
    if row["year"] and not year:
        warnings.append("An unrecognized year was left blank.")
    row["year"] = year[1] if year else ""
    if row["pmid"] and not row["pmid"].isdigit():
        warnings.append("An invalid PubMed identifier was left blank.")
        row["pmid"] = ""
    if row["published"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["published"]):
        if not row["year"] and re.fullmatch(r"[12]\d{3}", row["published"]):
            row["year"] = row["published"]
        else:
            warnings.append("An unrecognized publication date was left blank.")
        row["published"] = ""
    url = _safe_link(row["url"])
    if row["url"] and not url:
        warnings.append("Removed an invalid citation link.")
    doi = re.sub(r"^doi\s*:\s*", "", row["doi"], flags=re.IGNORECASE)
    doi_url = re.compile(r"^https?://(?:dx\.)?doi\.org/", flags=re.IGNORECASE)
    if doi_url.match(doi or url):
        doi = unquote(urlsplit(doi or url).path.lstrip("/"))
    if doi and not re.fullmatch(r'10\.\d{4,9}/[^\s<>"\\]+', doi):
        warnings.append("An invalid DOI was left blank. Check the original citation.")
        doi = ""
    row["doi"] = doi
    if not url:
        url = (
            "https://doi.org/" + quote(doi, safe="/")
            if doi
            else "https://scholar.google.com/scholar?" + urlencode({"q": '"' + title + '"'})
        )
    row["url"] = url
    return row


def _library_csv(text, warnings):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_csv_delimiter(text), strict=True)
    keys = [_key(col) for col in next(reader, [])]
    if RESTRICTED.intersection(keys):
        raise ValueError("Use publication-only exports.")
    fields = [_SCHOLAR_COLUMNS.get(k, HEADER.get(k)) for k in keys]
    if "title" not in fields:
        warnings.append("No Title column. Choose a Google Scholar library CSV export.")
        return []
    results = []
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        if len(cells) > len(fields) and any(cells[len(fields) :]):
            warnings.append("Skipped a CSV row with more values than headers. Check CSV quoting.")
            continue
        row = {}
        for key, value in zip(fields, cells):
            if key in _FIELDS and value.strip():
                if key == "authors" and key in row:
                    row[key] += "; " + value.strip()
                else:
                    row.setdefault(key, value.strip())
        results.append(row)
    return results


def _parse(text, suffix, warnings):
    text = text.lstrip("\ufeff \t\n\r")
    if not text:
        warnings.append("An empty citation input was skipped.")
        return []
    if suffix == ".csv":
        return _library_csv(text, warnings)
    bib, ris = bool(_BIB.search(text)), bool(_RIS.search(text))
    if bib and ris:
        # Pasted blocks may have different formats. Only explicit record markers count.
        results = []
        for block in re.split(r"(?im)(?=^[ \t]*(?:@[a-z]+\s*[{(]|TY\s*-\s*\w+))", text):
            if block.strip():
                results.extend(_parse(block, "", warnings))
        return results
    if not (bib or ris):
        warnings.append("Paste BibTeX or RIS citations. Use the title entry option for plain titles.")
        return []
    if ris:
        text = re.sub(r"(?im)^[ \t]*([a-z][a-z0-9])[ \t]*-[ \t]*", lambda m: m[1].upper() + "  - ", text)
    else:
        text = re.sub(r"(?m)^[ \t]+@", "@", text)
    rows, notices = parse_file("scholar.ris" if ris else "scholar.bib", text.encode("utf-8"))
    warnings.extend(w for w in notices if not w.startswith("Citations default to"))
    count = len((_RIS if ris else _BIB).findall(text))
    if count > len(rows):
        warnings.append("Some entries could not be read. Check the citation syntax and titles.")
    return rows


def _finish(rows, warnings):
    if rows:
        warnings.append(_REVIEW)
    elif not warnings:
        warnings.append("Provide at least one citation or title for review.")
    return rows, list(dict.fromkeys(warnings))


def from_scholar(pasted: str, files: list[tuple[str, bytes]]) -> tuple[list[dict], list[str]]:
    """Parse pasted BibTeX or RIS and selected Scholar exports into unsaved candidates."""
    rows, warnings = [], []
    inputs = []
    if (pasted or "").strip():
        inputs.append(("Pasted text", "", pasted))
    for i, (name, data) in enumerate(files or [], start=1):
        suffix = Path(name).suffix.lower()
        if suffix not in _SUFFIXES:
            warnings.append(f"File {i}: choose a .bib, .bibtex, .ris or .csv export.")
            continue
        inputs.append((f"File {i}", suffix, data))
    for label, suffix, content in inputs:
        notes = []
        try:
            text = _decode(content) if isinstance(content, bytes) else content
            for data in _parse(text, suffix, notes):
                row = _candidate(data, notes)
                if row:
                    rows.append(row)
        except (ValueError, csv.Error, RecursionError):
            notes.append("Could not read the export. Check the format and text encoding.")
        warnings.extend(f"{label}: {message}" for message in dict.fromkeys(notes))
    return _finish(rows, warnings)


def from_titles(text: str) -> tuple[list[dict], list[str]]:
    """Explicit manual mode. Each nonblank line is one title. Never infer authors or dates."""
    rows, warnings = [], []
    if _BIB.search(text) or _RIS.search(text):
        return [], ["Use the citation input for BibTeX or RIS records."]
    for title in text.splitlines():
        if not title.strip():
            continue
        row = _candidate({"title": title}, warnings)
        if row:
            rows.append(row)
    return _finish(rows, warnings)
