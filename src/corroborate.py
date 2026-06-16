"""
Cross-reference / corroboration — does the rest of the evidence back up the source the
draft actually CITED?

"Cited" is provenance; "corroborated" is trust. After generation, we take each cited source
and count how many OTHER independent retrieved sources (similar past tickets, KB articles,
senior-rep notes, and the merchant's own history) say substantively the same thing — measured
by LOCAL embedding similarity (on-box, deterministic, no extra API call, PII-safe). The more
independent confirmations, the stronger the answer; a single-source claim is flagged so the rep
verifies before sending.

Returns:
  {
    "status": "corroborated" | "single_source" | "none",
    "count": int,                       # number of independent sources that confirm
    "by": [ {id, type, score}, ... ],   # the confirming sources, strongest first
    "cited": [ ids the draft cited ],
  }
"""
from __future__ import annotations

from .config import CONFIDENCE
from .embeddings import embed_texts


def _source_text_map(sources: dict, merchant_history: list | None, senior_notes: list | None) -> dict:
    """id (prefixed, e.g. 'ticket:T-100') -> (human_type, text) for every available source."""
    m: dict[str, tuple[str, str]] = {}
    for n in senior_notes or []:
        if n.get("id"):
            m[f"note:{n['id']}"] = ("senior note", n.get("note", ""))
    for t in (sources or {}).get("tickets", []) or []:
        m[f"ticket:{t['id']}"] = ("past ticket", f"{t.get('resolution', '')} {t.get('text', '')}".strip())
    for k in (sources or {}).get("kb", []) or []:
        m[f"kb:{k['id']}"] = ("KB article", f"{k.get('title', '')}: {k.get('excerpt', '')}")
    for h in merchant_history or []:
        m[f"mem:{h['id']}"] = ("merchant history", h.get("resolution", ""))
    return m


def corroborate(*, citations: list, sources: dict, merchant_history: list | None = None,
                senior_notes: list | None = None, threshold: float | None = None) -> dict:
    threshold = CONFIDENCE["corroboration_min_sim"] if threshold is None else threshold
    id_text = _source_text_map(sources, merchant_history, senior_notes)

    # Cited sources we can actually look up (skip [field:...] and any unknown id).
    cited = [c for c in (citations or []) if c in id_text]
    if not cited:
        return {"status": "none", "count": 0, "by": [], "cited": list(citations or [])}

    # Candidates = every OTHER source (a source can't corroborate itself).
    cited_set = set(citations or [])
    candidates = [cid for cid in id_text if cid not in cited_set]
    if not candidates:
        return {"status": "single_source", "count": 0, "by": [], "cited": cited}

    # One local embedding pass; vectors are L2-normalized so dot == cosine.
    texts = [id_text[c][1] for c in cited] + [id_text[c][1] for c in candidates]
    vecs = embed_texts(texts)
    cited_vecs, cand_vecs = vecs[:len(cited)], vecs[len(cited):]

    best: dict[str, float] = {}
    for cv in cited_vecs:
        sims = cand_vecs @ cv
        for j, s in enumerate(sims):
            cid = candidates[j]
            if s >= threshold and float(s) > best.get(cid, -1.0):
                best[cid] = float(s)

    by = sorted(
        ({"id": cid, "type": id_text[cid][0], "score": round(best[cid], 2)} for cid in best),
        key=lambda x: -x["score"],
    )
    return {"status": "corroborated" if by else "single_source", "count": len(by), "by": by, "cited": cited}
