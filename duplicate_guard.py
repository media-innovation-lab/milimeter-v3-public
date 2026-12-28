"""V2 Unicode title keys and DOI normalization retained for the isolated V3 registry."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def normalized_text(value: Any) -> str:
    """Unicode-aware text identity, ignoring punctuation, accents and spacing."""
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in text if ch.isalnum() and not unicodedata.combining(ch))


def canonical_doi(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", text, flags=re.I)
    return text.strip(" \t.,;<>\"'").casefold()
