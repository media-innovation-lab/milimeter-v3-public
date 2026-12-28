"""User-initiated publication searches. Nothing here writes to the registry.

A result is a candidate only. The first byline is a proposed lead, and
publication status (especially for preprints) must be reviewed before saving.
"""

from __future__ import annotations

import html
import json
import os
import re
from datetime import date, datetime
from time import monotonic
from urllib.parse import quote, urlencode
from xml.etree import ElementTree as ET

import requests

SOURCES = ["PubMed", "Europe PMC", "Crossref", "OpenAlex", "PubMed RSS"]
_PUB = "https://pubmed.ncbi.nlm.nih.gov/"
_ENTREZ = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
_ALEX = "https://api.openalex.org/"
_RSS = _PUB + "rss/search/"


class _Issue(Exception):
    """Only explicit, local messages are safe to display to the user."""


def scholar_url(query: str) -> str:
    return "https://scholar.google.com/scholar?" + urlencode({"q": query.strip()})


def _get(url, params=None, *, xml=False):
    # Only called with a fixed endpoint or a validated PubMed RSS path.
    # Never follow redirects or expose a URL (which may include an API key).
    started = monotonic()
    with requests.Session() as s:
        s.trust_env = False  # Never attach credentials from .netrc.
        with s.get(
            url,
            params=params,
            headers={"User-Agent": "MILIMETER/3.0 (manual publication review)"},
            stream=True,
            timeout=(4, 12),
            allow_redirects=False,
        ) as r:
            if r.status_code == 429:
                raise _Issue("Search limit reached. Try again later or choose another index.")
            if r.status_code in (401, 403) and url.startswith(_ALEX):
                raise _Issue(
                    "OpenAlex denied access. Check the server's OPENALEX_API_KEY or use another index."
                )
            if r.status_code != 200:
                raise _Issue(f"Index returned HTTP {r.status_code}. Try another search or index.")
            payload = bytearray()
            for chunk in r.iter_content(65536):
                payload.extend(chunk)
                if len(payload) > 8_000_000 or monotonic() - started > 20:
                    raise _Issue("Response too large or slow. Narrow the search.")
    if not xml:
        return json.loads(payload)
    text = payload.decode("utf-8-sig")
    if "\x00" in text or re.search(r"<!\s*(?:ENTITY|DOCTYPE)", text, re.I):
        raise _Issue("Unsupported RSS document.")
    return ET.fromstring(text)


def _clean(value):
    if isinstance(value, list):
        value = next(iter(value), "")
    s = html.unescape(str(value or ""))
    s = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", s, flags=re.I | re.S)
    return " ".join(re.sub(r"</?[A-Za-z][^<>]*>", " ", s).split())


def _joined(values):
    return "; ".join(dict.fromkeys(x for x in map(_clean, values) if x))


def _doi(value):
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", str(value or "").strip(), flags=re.I)
    return value if re.fullmatch(r"10\.[0-9]{4,9}/[^\s<>\x00-\x1f]+", value) else ""


def _orcid(value):
    compact = re.sub(r"^https?://orcid\.org/", "", value, flags=re.I).replace("-", "").upper()
    if re.fullmatch(r"[0-9]{15}[0-9X]", compact):
        total = 0
        for digit in compact[:-1]:
            total = (total + int(digit)) * 2
        if "0123456789X"[(12 - total % 11) % 11] == compact[-1]:
            return "-".join(compact[i : i + 4] for i in range(0, 16, 4))
    raise _Issue("Check the ORCID iD, including its final check digit.")


def _row(
    source,
    title,
    authors,
    *,
    journal="",
    year="",
    published="",
    doi="",
    pmid="",
    abstract="",
    keywords=(),
    affiliation=(),
    grant=(),
    url="",
):
    doi = _doi(doi)
    pmid = str(pmid or "").rstrip("/").rsplit("/", 1)[-1]
    pmid = pmid if re.fullmatch(r"[0-9]{1,12}", pmid) else ""
    if pmid:
        url = _PUB + pmid + "/"
    elif doi:
        url = "https://doi.org/" + quote(doi, safe="/")
    elif not re.fullmatch(
        r"https://(?:openalex\.org/W\d+|europepmc\.org/article/\w+/[\w.-]+)", str(url)
    ):
        url = ""
    authors = _joined(authors)
    published = _clean(published)
    year_match = re.search(r"\b[1-2]\d{3}\b", str(year or published))
    stamp = ""
    for fmt in ("%Y-%m-%d", "%Y %b %d"):
        try:
            stamp = datetime.strptime(published, fmt).date().isoformat()
            break
        except ValueError:
            pass
    return {
        "title": _clean(title),
        "kind": "Publication",
        "stage": "Published",
        "authors": authors,
        "lead": authors.partition(";")[0],
        "journal": _clean(journal),
        "study": "",
        "affiliation": _joined(affiliation),
        "grant": _joined(grant),
        "published": stamp,
        "year": year_match[0] if year_match else "",
        "doi": doi,
        "pmid": pmid,
        "url": url,
        "keywords": _joined(keywords),
        "abstract": _clean(abstract),
        "source": source,
    }


def _byline(name):
    """'Jane A. Lee', 'Lee JA' and 'Lee, Jane A.' all map to 'Lee JA'."""
    if "," in name:
        family, given = name.split(",", 1)
    else:
        parts = name.split()
        if len(parts) < 2 or (parts[-1].isupper() and len(parts[-1]) <= 3):
            return name
        family, given = parts[-1], " ".join(parts[:-1])
    given = given.strip()
    initials = given if given.isupper() and len(given) <= 3 else "".join(w[0] for w in given.split())
    return (family.strip() + " " + initials[:2]).strip()


def _pubmed(q, mode, limit):
    term = {"DOI": f'"{q}"[aid]', "ORCID": f"orcid {q}[auid]", "Author": f"{_byline(q)}[au]"}.get(
        mode, q
    )
    args = {"db": "pubmed", "retmode": "json", "tool": "MILIMETER"}
    data = _get(_ENTREZ + "esearch.fcgi", dict(args, term=term, retmax=limit))
    found = data["esearchresult"]
    if found.get("errorlist"):
        raise _Issue("PubMed couldn't match the search terms. Check the spelling or identifier.")
    ids = found["idlist"][:limit]
    if not ids:
        return
    results = _get(_ENTREZ + "esummary.fcgi", dict(args, id=",".join(ids)))["result"]
    for pmid in ids:
        item = results.get(pmid) or {}
        doi = next(
            (v.get("value") for v in item.get("articleids") or [] if v.get("idtype") == "doi"), ""
        )
        yield _row(
            "PubMed",
            item.get("title"),
            [a.get("name") for a in item.get("authors") or []],
            pmid=pmid,
            doi=doi or item.get("elocationid"),
            published=item.get("pubdate") or item.get("epubdate"),
            journal=item.get("fulljournalname") or item.get("source"),
        )


def _europe(q, mode, limit):
    term = {"DOI": f'DOI:"{q}"', "ORCID": f'AUTHORID:"{q}"', "Author": f'AUTH:"{_byline(q)}"'}.get(
        mode, q
    )
    data = _get(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        {"query": term, "pageSize": limit, "format": "json", "resultType": "core"},
    )
    for p in data["resultList"]["result"][:limit]:
        byline = (p.get("authorList") or {}).get("author") or []
        names = [a.get("fullName") or a.get("collectiveName") for a in byline]
        journal = ((p.get("journalInfo") or {}).get("journal") or {}).get("title")
        yield _row(
            "Europe PMC",
            p.get("title"),
            names or (p.get("authorString") or "").split(", "),
            pmid=p.get("pmid") or (p.get("id") if p.get("source") == "MED" else ""),
            doi=p.get("doi"),
            published=p.get("firstPublicationDate"),
            year=p.get("pubYear"),
            journal=journal or p.get("journalTitle"),
            abstract=p.get("abstractText"),
            keywords=(p.get("keywordList") or {}).get("keyword") or [],
            grant=[g.get("grantId") for g in (p.get("grantsList") or {}).get("grant") or []],
            url=f"https://europepmc.org/article/{p.get('source', '')}/{p.get('id', '')}",
        )


def _crossref(q, mode, limit):
    params = {
        "DOI": {"filter": "doi:" + q},
        "ORCID": {"filter": "orcid:" + q},
        "Author": {"query.author": q},
    }.get(mode, {"query.bibliographic": q})
    data = _get("https://api.crossref.org/works", dict(params, rows=limit))
    for p in data["message"]["items"][:limit]:
        parts = ((p.get("published") or p.get("issued") or {}).get("date-parts") or [[]])[0]
        stamp = date(*parts).isoformat() if len(parts) == 3 else ""
        byline = p.get("author") or []
        names = [
            a.get("name") or " ".join(filter(None, [a.get("given"), a.get("family")])) for a in byline
        ]
        yield _row(
            "Crossref",
            p.get("title"),
            names,
            journal=p.get("container-title"),
            year=parts[0] if parts else "",
            published=stamp,
            doi=p.get("DOI"),
            abstract=p.get("abstract"),
            keywords=p.get("subject") or [],
            affiliation=[f.get("name") for a in byline for f in a.get("affiliation") or []],
            grant=[x for f in p.get("funder") or [] for x in f.get("award") or []],
        )


def _openalex(q, mode, limit):
    key = os.environ.get("OPENALEX_API_KEY")
    auth = {"api_key": key} if key else {}
    if mode == "Author":
        name = " ".join(reversed(q.split(",", 1))).strip()
        profiles = _get(_ALEX + "authors", dict(auth, search=name, per_page=5))["results"]
        ids = [
            a["id"].split("/")[-1]
            for a in profiles
            if re.fullmatch(r"https://openalex.org/A\d+", a.get("id", ""))
        ]
        if not ids:
            return
        params = {"filter": "authorships.author.id:" + "|".join(ids)}
    else:
        params = {
            "DOI": {"filter": "doi:" + q},
            "ORCID": {"filter": "authorships.author.orcid:" + q},
        }.get(mode, {"search": q})
    data = _get(_ALEX + "works", dict(auth, **params, per_page=limit))
    for p in data["results"][:limit]:
        byline = p.get("authorships") or []
        names = [a.get("raw_author_name") or (a.get("author") or {}).get("display_name") for a in byline]
        venue = (p.get("primary_location") or {}).get("source") or {}
        index = p.get("abstract_inverted_index") or {}
        abstract = " ".join(word for _, word in sorted((i, w) for w, pos in index.items() for i in pos))
        yield _row(
            "OpenAlex",
            p.get("title") or p.get("display_name"),
            names,
            doi=p.get("doi"),
            pmid=(p.get("ids") or {}).get("pmid"),
            journal=venue.get("display_name"),
            published=p.get("publication_date"),
            year=p.get("publication_year"),
            url=p.get("id"),
            abstract=abstract,
            keywords=[x.get("display_name") for x in p.get("keywords") or []],
            affiliation=[i.get("display_name") for a in byline for i in a.get("institutions") or []],
        )


def _rss(q, mode, limit):
    # Reconstruct from a single path segment. No arbitrary hosts, redirects,
    # encoded paths, credentials, ports, or user-controlled URL parameters.
    m = re.fullmatch(re.escape(_RSS) + r"([A-Za-z0-9_=-]+)/?(?:\?[^#\s]*)?", q)
    if not m:
        raise _Issue("Paste an HTTPS feed URL generated by PubMed's Create RSS command.")
    root = _get(_RSS + m[1] + "/", {"limit": limit}, xml=True)
    for entry in root.findall("./channel/item")[:limit]:
        link = entry.findtext("link") or ""
        pmid = re.match(re.escape(_PUB) + r"(\d+)(?:/|$|\?)", link)
        if pmid:
            names = [a.text for a in entry.findall("{*}creator")] or [entry.findtext("author")]
            # RSS pubDate is the feed date and can differ from publication date.
            yield _row("PubMed RSS", entry.findtext("title"), names, pmid=pmid[1])


def search(
    source: str, query: str, limit: int = 10, *, mode: str = "Keywords"
) -> tuple[list[dict], list[str]]:
    """Search public metadata. Author names may be separated by semicolons."""
    providers = dict(zip(SOURCES, [_pubmed, _europe, _crossref, _openalex, _rss]))
    if source not in providers or mode not in ("Keywords", "Author", "DOI", "ORCID"):
        return [], ["Choose a supported index and search type."]
    limit = max(1, min(int(limit), 30))
    q = query.strip()
    if not q or len(q) > (4096 if source == "PubMed RSS" else 500):
        return [], ["Enter a search term or shorten the query."]
    if source == "PubMed RSS":
        mode = "Keywords"
    if mode == "DOI":
        q = _doi(q)
        if not q:
            return [], ["Enter a DOI beginning with 10. or a doi.org link."]
    if mode == "ORCID":
        try:
            q = _orcid(q)
        except _Issue as exc:
            return [], [str(exc)]
    queries = (
        list(dict.fromkeys(v.strip() for v in q.split(";") if v.strip())) if mode == "Author" else [q]
    )
    if not 1 <= len(queries) <= 3:
        return [], ["Enter one to three author names separated by semicolons."]
    batches, issues = [], []
    for term in queries:
        try:
            batches.append(list(providers[source](term, mode, limit)))
        except _Issue as exc:
            issues.append(str(exc))
            break
        except (
            requests.RequestException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            OverflowError,
            RecursionError,
            ET.ParseError,
        ):
            issues.append(
                f"{source} did not return usable data. Try again later or choose another index."
            )
            break
    rows, seen = [], set()
    # Interleave variants so a prolific name cannot crowd out other bylines.
    for i in range(limit):
        for batch in batches:
            if i >= len(batch) or len(rows) >= limit:
                continue
            item = batch[i]
            if not item["title"] or (mode == "DOI" and item["doi"].casefold() != q.casefold()):
                continue
            ids = {(k, item[k].casefold()) for k in ("doi", "pmid") if item[k]}
            ids = ids or {("title", item["title"].casefold(), item["year"], item["authors"])}
            if seen.isdisjoint(ids):
                rows.append(item)
                seen.update(ids)
    return rows, issues
