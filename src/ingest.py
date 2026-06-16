"""
Ingestion layer: load the raw ticket CSV and the markdown KB into clean,
predictable Python objects the rest of the system can rely on.

Two design notes worth knowing if you are maintaining this:

1. We embed the MERCHANT's words, not the whole conversation. A new incoming
   ticket is a merchant *question*, so for ticket-to-ticket matching we compare
   "merchant question" against "merchant question". Including the rep's
   resolution in the embedded text would leak answers into the match signal and
   make similarity look better than it really is. `merchant_text` is that
   merchant-only slice; we fall back to the full conversation if no speaker
   markers are found so we never embed an empty string.

2. We parse YAML frontmatter by hand (no PyYAML dependency). The frontmatter in
   these KB files is simple `key: value` lines, which is all we support — that
   is deliberate and sufficient for this corpus.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from .config import KB_DIR, TICKETS_CSV, CONFIDENCE

# Speaker tags we recognise in conversation_text. The corpus uses [Merchant] and
# [Rep]; [Agent] is included because the spec mentions it and it is harmless to
# support a synonym for the support side.
_SPEAKER_RE = re.compile(r"\[(Merchant|Rep|Agent)\]\s*", re.IGNORECASE)
_MERCHANT_TAG = "merchant"


def extract_merchant_text(conversation_text: str) -> str:
    """Return only the merchant's turns from a conversation, joined by newlines.

    Splits on the [Merchant]/[Rep]/[Agent] speaker tags and keeps the text that
    follows a [Merchant] tag. If the string has no recognisable speaker markers
    (or is empty/NaN), we fall back to returning the whole thing so callers
    always get usable text to embed.
    """
    if not isinstance(conversation_text, str) or not conversation_text.strip():
        return ""

    # Find every speaker tag and the span of text that belongs to it.
    matches = list(_SPEAKER_RE.finditer(conversation_text))
    if not matches:
        # No markers at all -> embed the raw conversation rather than nothing.
        return conversation_text.strip()

    merchant_chunks: list[str] = []
    for i, m in enumerate(matches):
        speaker = m.group(1).lower()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(conversation_text)
        chunk = conversation_text[start:end].strip()
        if speaker == _MERCHANT_TAG and chunk:
            merchant_chunks.append(chunk)

    if not merchant_chunks:
        # Markers existed but none were merchant turns -> fall back to full text.
        return conversation_text.strip()
    return "\n".join(merchant_chunks)


def load_tickets() -> pd.DataFrame:
    """Load tickets.csv into a typed DataFrame with a derived `merchant_text`.

    Coercions:
      - opened_at / closed_at  -> datetime (NaT if unparseable)
      - escalated              -> bool ("true"/"false" strings, also tolerant of
                                  actual bools that pandas may have already cast)
      - csat_score             -> float, NaN when blank
    """
    df = pd.read_csv(TICKETS_CSV, dtype={"ticket_id": str, "merchant_id": str})

    # Timestamps. ISO-8601 like "2025-11-25T11:21"; errors="coerce" -> NaT.
    df["opened_at"] = pd.to_datetime(df["opened_at"], errors="coerce")
    df["closed_at"] = pd.to_datetime(df["closed_at"], errors="coerce")

    # escalated may arrive as the strings "true"/"false" or as real booleans
    # depending on how pandas sniffed the column. Normalise to a clean bool.
    df["escalated"] = (
        df["escalated"]
        .astype(str)
        .str.strip()
        .str.lower()
        .map({"true": True, "false": False})
        .fillna(False)
        .astype(bool)
    )

    # csat: numeric, blanks -> NaN (kept as float so NaN is representable).
    df["csat_score"] = pd.to_numeric(df["csat_score"], errors="coerce")

    # The load-bearing derived column: merchant-only text used for embedding.
    df["merchant_text"] = df["conversation_text"].apply(extract_merchant_text)

    return df


# ---------------------------------------------------------------------------
# Knowledge base (markdown + tiny hand-rolled frontmatter parser)
# ---------------------------------------------------------------------------

def _parse_frontmatter(raw: str) -> tuple[dict, str]:
    """Split a markdown file into (frontmatter_dict, body).

    Supports the simple `--- key: value ---` block at the top of each KB file.
    Anything not matching `key: value` inside the block is ignored. If there is
    no frontmatter block, returns ({}, raw).
    """
    text = raw.lstrip("﻿")  # drop a BOM if present
    if not text.startswith("---"):
        return {}, raw

    # Frontmatter is the content between the first two `---` fence lines.
    lines = text.splitlines()
    # lines[0] is the opening "---"; find the closing fence.
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return {}, raw  # malformed (no closing fence) -> treat as all body.

    meta: dict = {}
    for line in lines[1:end_idx]:
        if not line.strip() or ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip()] = _coerce_scalar(value.strip())

    body = "\n".join(lines[end_idx + 1:]).strip()
    return meta, body


def _coerce_scalar(value: str):
    """Turn a frontmatter string value into bool/None/str.

    Handles: quotes, `null`/`~`/empty -> None, `true`/`false` -> bool.
    Dates are left as strings (the contract returns last_updated as a str).
    """
    v = value.strip().strip('"').strip("'").strip()
    if v == "" or v.lower() in {"null", "none", "~"}:
        return None
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return v


def _parse_iso_date(value) -> date | None:
    """Best-effort parse of a frontmatter date string to a date object."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        # Accept full ISO datetimes too, then take the date part.
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def _is_stale(explicit_flag, last_updated: str | None) -> bool:
    """Effective staleness = explicit `stale: true` OR last_updated too old.

    "Too old" is older than CONFIDENCE['stale_after_days'] relative to today.
    A missing/unparseable date does NOT by itself mark an article stale (we only
    trust the explicit flag in that case), so authors are not penalised for an
    undated draft.
    """
    if explicit_flag is True:
        return True
    d = _parse_iso_date(last_updated)
    if d is None:
        return False
    age_days = (datetime.now(timezone.utc).date() - d).days
    return age_days > CONFIDENCE["stale_after_days"]


def load_kb() -> list[dict]:
    """Parse every knowledge/kb/*.md file into a list of dicts.

    Each dict: {id, title, category, last_updated, stale(bool), source_section,
    path, body}. `stale` is the EFFECTIVE staleness (explicit flag OR old date).

    Degrades gracefully: if the KB dir is missing or empty (these files are
    authored by a parallel process and may not exist yet), returns [].
    """
    if not KB_DIR.exists():
        return []

    articles: list[dict] = []
    for path in sorted(KB_DIR.glob("*.md")):
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue  # unreadable file -> skip rather than crash the index build.
        meta, body = _parse_frontmatter(raw)

        last_updated = meta.get("last_updated")
        if last_updated is not None:
            last_updated = str(last_updated)

        articles.append(
            {
                # Fall back to the filename stem if no explicit id in frontmatter.
                "id": meta.get("id") or path.stem,
                "title": meta.get("title") or path.stem,
                "category": meta.get("category"),  # may be None per spec
                "last_updated": last_updated,
                "stale": _is_stale(meta.get("stale"), last_updated),
                "source_section": meta.get("source_section"),
                "path": str(path),
                "body": body,
            }
        )
    return articles
