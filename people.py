"""Local researcher filters and session search inputs; no identity verification.

Prefer semicolons between names, and 'Family, Given' for complex surnames.
A name/initial or ORCID match is a search clue only. The app should never
infer authorship, uploader identity or permissions from these functions.
"""

from __future__ import annotations

import re
import unicodedata


def _fold(text):
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )


def _chunks(value):
    """Handle both bylines and profile lists. Keep commas inside reversed names."""
    if isinstance(value, (list, tuple)):
        for part in value:
            yield from _chunks(part)
        return
    for part in re.split(r"[;\r\n]+|\s+(?:and|&)\s+", str(value or ""), flags=re.I):
        person = part.partition("|")[0].strip()
        person = re.sub(
            r"^(?:(?:senior|lead|first|last|corresponding|co)[ -]?)?author\s*:\s*",
            "",
            person,
            flags=re.I,
        )
        person = re.sub(
            r"(?:,\s*|\s+)(?:Ph\.?D|M\.?D|M\.?P\.?H|MS|Jr|Sr|III|II)\.?(?=,|$)", "", person, flags=re.I
        )
        parts = [" ".join(p.split()) for p in person.split(",") if p.strip()]
        # "Jane Doe, José Cruz" is two people; "Doe, J." is one.
        # Unclear commas are preserved in pairs rather than splitting initials.
        i = 0
        while i < len(parts):
            name = parts[i]
            if i + 1 < len(parts):
                nxt = parts[i + 1]
                compound = re.match(r"^(de|del|da|dos|van|von|la|le) ", name, re.I)
                if (
                    len(name.split()) == 1
                    or len(nxt.split()) == 1
                    or compound
                    or all(len(x.strip(".")) == 1 for x in nxt.split())
                ):
                    name += ", " + nxt
                    i += 1
            yield name
            i += 1


def names(row: dict) -> list[str]:
    """Names in display order, including explicitly supplied publication aliases."""
    unique = {}
    for field in ("lead", "senior", "owner", "authors", "contributors", "aliases"):
        for name in _chunks(row.get(field)):
            unique.setdefault(unicodedata.normalize("NFKC", name).casefold(), name)
    return list(unique.values())


def _words(value):
    return re.findall(r"[^\W\d_]+", _fold(re.sub(r"['’\-]", "", value)))


def _parts(name):
    name = re.sub(r"^(?:dr|prof)\.?\s+", "", name, flags=re.I)
    if "," in name:
        family, given = name.split(",", 1)
    else:
        raw = name.split()
        if len(raw) < 2:
            return "".join(_words(name)), []
        # Recognize PubMed-style surname followed by one or more initials.
        cut = len(raw)
        while cut > 1:
            token = raw[cut - 1].replace(".", "")
            if len(token) == 1 or (token.isupper() and len(token) <= 3 and not name.isupper()):
                cut -= 1
            else:
                break
        if cut == len(raw):
            cut -= 1
            while cut > 1 and raw[cut - 1].casefold() in {"de", "del", "la", "dos", "da", "van", "von"}:
                cut -= 1
            family, given = " ".join(raw[cut:]), " ".join(raw[:cut])
        else:
            family, given = " ".join(raw[:cut]), " ".join(raw[cut:])
    given = given.strip()
    words = _words(given)
    if given.isupper() and len(words) == 1 and len(words[0]) <= 3:
        words = list(words[0])
    return "".join(_words(family)), words


def _name_match(person, query):
    words = _words(query)
    if not words:
        return False
    if len(words) == 1:
        return any(
            w == words[0] or (len(words[0]) >= 3 and w.startswith(words[0])) for w in _words(person)
        )
    family, given = _parts(person)
    target, first = _parts(query)
    if not family or family != target or not first or not given:
        return False
    return all(a == b or (a[0] == b[0] and min(len(a), len(b)) == 1) for a, b in zip(given, first))


def _identifier(text):
    value = re.sub(r"^https?://(?:www\.)?orcid\.org/", "", str(text or "").strip(), flags=re.I)
    return re.sub(r"[\s-]", "", value.rstrip("/")).upper()


def matches(row: dict, query: str) -> bool:
    """Filter by name, initials or a complete ORCID. An empty filter shows all."""
    query = str(query or "").strip()
    if not query:
        return True
    if any(c.isdigit() for c in query):
        needle = _identifier(query)
        return bool(re.fullmatch(r"[0-9]{15}[0-9X]", needle) and needle == _identifier(row.get("orcid")))
    return any(_name_match(name, query) for name in names(row))


def variants(full_name: str, aliases="") -> str:
    """Build an author search from the primary name and explicit alternatives."""
    return "; ".join(names({"lead": full_name, "aliases": aliases}))


def profile(full_name: str, aliases="", orcid: str = "") -> dict[str, str]:
    """Build a session-only search preference. Nothing is written to storage."""
    primary = " ".join(str(full_name or "").split())
    options = names({"lead": primary, "aliases": aliases})
    if not _words(primary) or not options:
        raise ValueError("Enter your publication name.")
    if len(options) > 3:
        raise ValueError("Use a primary name and up to two variants per search.")
    query = "; ".join(options)
    if len(query) > 500 or any(len(v) > 180 for v in options):
        raise ValueError("Shorten the names for the publication search.")
    canonical = ""
    if str(orcid or "").strip():
        code = _identifier(orcid)
        if not re.fullmatch(r"[0-9]{15}[0-9X]", code):
            raise ValueError("Enter a 16-character ORCID iD or leave it blank.")
        total = 0
        for digit in code[:-1]:
            total = (total + int(digit)) * 2
        if code[-1] != "0123456789X"[(12 - total % 11) % 11]:
            raise ValueError("Check the ORCID iD's final digit.")
        canonical = "-".join(code[i : i + 4] for i in range(0, 16, 4))
    return {
        "name": options[0],
        "aliases": "; ".join(options[1:]),
        "author_query": query,
        "orcid": canonical,
    }
