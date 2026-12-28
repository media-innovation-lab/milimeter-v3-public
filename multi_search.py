"""Fan out a public query and reconcile candidates for human review.

Each provider runs at most one job. A Google Scholar selection is a place
for manually imported citations. No service is queried on Scholar's behalf.
"""

from __future__ import annotations

import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from urllib.parse import unquote, urlencode

import discovery
from duplicate_guard import canonical_doi, normalized_text

CHOICES = ["PubMed", "Google Scholar", "Europe PMC", "Crossref", "OpenAlex", "PubMed RSS"]
_FEED = re.compile(
    r"(https://pubmed\.ncbi\.nlm\.nih\.gov/rss/search/[A-Za-z0-9_=-]+/?)"
    r"(?:\?[^#\s]*)?"
)


def _feed_in_query(query: str) -> bool:
    return "/rss/search/" in unquote(query).casefold()


def scholar_link(query: str, mode: str = "Keywords") -> str:
    """Build a user-clickable URL only. Preserve keyword phrases and operators."""
    q = query.strip()
    if _feed_in_query(q):
        q = ""
    elif mode == "Author":
        names = dict.fromkeys(n.replace('"', "").strip() for n in re.split(r"[;\n]", q))
        q = " OR ".join(f'author:"{name}"' for name in names if name)
    elif mode in ("DOI", "ORCID"):
        if mode == "DOI":
            q = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", q, flags=re.IGNORECASE)
        else:
            q = re.sub(r"^https?://(?:www\.)?orcid\.org/", "", q, flags=re.IGNORECASE).rstrip("/")
        q = q.strip('" ')
        q = f'"{q}"' if q else ""
    return discovery.scholar_url(q)


def browser_alternatives(groups, query, mode, rss_url=""):
    """Offer direct searches in selected indexes when an API returns no matches."""
    term = query.strip()
    if (
        not term
        or len(term) > 500
        or _feed_in_query(term)
        or (rss_url.strip() and rss_url.strip() in term)
    ):
        return {}
    pubmed = europe = term
    if mode == "Author":
        names = [discovery._byline(n.strip()) for n in term.split(";") if n.strip()]
        if not names:
            return {}
        pubmed = " OR ".join(f"{n}[au]" for n in names)
        europe = " OR ".join(f'AUTH:"{n}"' for n in names)
    elif mode == "DOI":
        code = discovery._doi(term)
        if not code:
            return {}
        pubmed, europe = f'"{code}"[aid]', f'DOI:"{code}"'
    elif mode == "ORCID":
        try:
            code = discovery._orcid(term)
        except discovery._Issue:
            return {}
        pubmed, europe = f"orcid {code}[auid]", f'AUTHORID:"{code}"'
    links = {
        "PubMed": "https://pubmed.ncbi.nlm.nih.gov/?" + urlencode({"term": pubmed}),
        "Europe PMC": "https://europepmc.org/search?" + urlencode({"query": europe}),
    }
    return {name: links[name] for name, rows in groups.items() if not rows and name in links}


def search_many(
    sources: list[str], query: str, mode: str = "Keywords", *, rss_url: str = "", limit: int = 20
) -> tuple[dict[str, list[dict]], dict[str, list[str]]]:
    """Return one result list and one warning list per selected provider, in request order."""
    groups = {s: [] for s in sources if s in CHOICES}
    q = query.strip()
    feed = rss_url.strip()
    # RSS is a saved feed, not a keyword index. Ignore an unused feed field
    # when searching other providers, including when every source is selected.
    if not feed and len(groups) > 1:
        groups.pop("PubMed RSS", None)
    warnings = {s: [] for s in groups}
    limit = max(1, min(int(limit), 30))
    jobs = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for source in groups:
            if source == "Google Scholar":
                continue
            if source == "PubMed RSS":
                match = _FEED.fullmatch(feed)
                if len(feed) > 4096 or not match:
                    warnings[source] = [
                        "Feed skipped. Use an HTTPS link from PubMed’s Create RSS command."
                    ]
                    continue
                # Drop tracking and limit parameters. The adapter sets its own limit.
                term, kind = match[1], "Keywords"
            elif _feed_in_query(q) or (feed and "://" in feed and feed in q):
                warnings[source] = [
                    "Move the RSS link to the feed field and enter a separate search term."
                ]
                continue
            elif not q:
                warnings[source] = ["Enter a search term for this index."]
                continue
            else:
                term, kind = q, mode
            jobs[source] = pool.submit(discovery.search, source, term, limit=limit, mode=kind)
        for source, job in jobs.items():
            if job.exception() is not None:
                # Provider exceptions can contain private URLs or keys.
                warnings[source] = [f"{source} was unavailable. Retry this index later."]
                continue
            rows, issues = job.result()
            groups[source], warnings[source] = rows[:limit], list(issues)
    return groups, warnings


def _identifiers(row):
    doi = canonical_doi(row.get("doi"))
    pmid = str(row.get("pmid") or "").strip().rstrip("/")
    pmid = re.sub(r"^(?:https?://pubmed\.ncbi\.nlm\.nih\.gov/|pmid:\s*)", "", pmid, flags=re.IGNORECASE)
    return doi, pmid


def _title_year(rows):
    """Use complementary fields from one ID cluster only when sources agree."""
    titles, years = set(), set()
    for row in rows:
        title = normalized_text(row.get("title"))
        if title:
            titles.add(title)
        for value in (row.get("year"), str(row.get("published") or "")[:4]):
            year = str(value or "").strip()
            if re.fullmatch(r"[12][0-9]{3}", year):
                years.add(year)
    if len(titles) != 1 or len(years) != 1:
        return None
    title = next(iter(titles))
    return (title, next(iter(years))) if len(title) >= 18 else None


def merge_results(groups: dict[str, list[dict]]) -> list[dict]:
    """Interleave by rank, keeping first-supplied metadata and original source labels.

    A DOI-only hit and a PMID-only hit can be linked by a later row that
    supplies both. A conflicting identifier always blocks such a merge.
    """
    ranked = [
        (source, row)
        for rank in zip_longest(*groups.values())
        for source, row in zip(groups, rank)
        if row is not None
    ]
    ids = [_identifiers(row) for _, row in ranked]
    pmids, dois = defaultdict(set), defaultdict(set)
    for doi, pmid in ids:
        if doi and pmid:
            pmids[doi].add(pmid)
            dois[pmid].add(doi)

    # Extend a partial identifier only when the pairing is unambiguous.
    # A hit with neither identifier gets its own key pending title review.
    clusters = defaultdict(list)
    for i, (doi, pmid) in enumerate(ids):
        if doi and not pmid and len(pmids[doi]) == 1:
            pmid = next(iter(pmids[doi]))
        if pmid and not doi and len(dois[pmid]) == 1:
            doi = next(iter(dois[pmid]))
        clusters[(doi, pmid, None if doi or pmid else i)].append(i)

    # Strong identifiers take priority over a title. Use a single title
    # per cluster so a spelling variant cannot bridge two different papers.
    by_title = defaultdict(list)
    for key, indexes in clusters.items():
        title = _title_year(ranked[i][1] for i in indexes)
        if title:
            by_title[title].append(key)
    for keys in by_title.values():
        if len(keys) < 2 or any(len({k[n] for k in keys if k[n]}) > 1 for n in (0, 1)):
            continue
        for key in keys[1:]:
            clusters[keys[0]].extend(clusters.pop(key))

    merged = []
    for indexes in clusters.values():
        result, labels, previous = {}, set(), set()
        for i in sorted(indexes):
            source, row = ranked[i]
            labels.add(source)
            for field, value in row.items():
                if field == "_previous":
                    # One edited row may have been copied to several source groups.
                    if isinstance(value, int):
                        previous.add(value)
                    elif isinstance(value, tuple):
                        previous.update(value)
                    continue
                if field not in result or not str(result[field] or "").strip():
                    result[field] = value
        if previous:
            result["_previous"] = tuple(sorted(previous))
        result["_sources"] = tuple(s for s in groups if s in labels)
        result["source"] = " · ".join(result["_sources"])
        merged.append(result)
    return merged


def merge_review(sources, previous, initial, edited, extra, select_all):
    """Use corrected metadata when matching citations and preserve explicit reviewer changes."""
    groups = {name: [] for name in sources}
    changes = []
    for i, paper in enumerate(previous):
        delta = {
            k: v
            for k, v in edited[i].items()
            if k not in ("include", "check", "source") and v != initial[i].get(k)
        }
        changes.append(delta)
        candidate = {**paper, **delta, "_previous": i}
        for name in paper["_sources"]:
            groups[name].append(candidate)
    groups["Google Scholar"].extend(extra)
    merged = merge_results(groups)
    for row in merged:
        prior = row.pop("_previous", ())
        if not prior:
            continue
        overrides = {}
        for i in prior:
            for key, value in changes[i].items():
                if key in overrides and overrides[key] != value:
                    numbers = ", ".join(str(n + 1) for n in prior)
                    raise ValueError(
                        f"Rows {numbers} match the same citation but have conflicting edits in {key}. "
                        "Resolve the edits before adding these citations. No rows were changed."
                    )
                overrides[key] = value
        row.update(overrides)
        row["_checked"] = (select_all, all(edited[i]["include"] for i in prior))
    return merged
