"""
Per-merchant memory — the "single source of truth" for a merchant: their profile,
their ticket history, derived learnings, and a similarity search over THEIR OWN tickets.

This is what makes the tool able to "talk about their integration" and query the
merchant's own history first when it knows who the ticket is from. Profiles are built
from the ticket corpus (grouped by merchant_id) and cached; nothing here calls an external
service. Live connector/config state would come from a ShopStream API in production — we
label that as a placeholder rather than invent it.
"""
from __future__ import annotations

import collections
import json
from functools import lru_cache

import numpy as np

from . import config
from .ingest import load_tickets, extract_merchant_text


# --------------------------------------------------------------------------- #
# Senior-rep solve notes (knowledge that usually lives in a senior rep's head)
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def load_senior_notes() -> list[dict]:
    if not config.SENIOR_NOTES_PATH.exists():
        return []
    with open(config.SENIOR_NOTES_PATH, encoding="utf-8") as f:
        return json.load(f).get("notes", [])


def senior_notes_for(category: str, limit: int = 2) -> list[dict]:
    """Notes tagged with this category (most recently added first)."""
    notes = [n for n in load_senior_notes() if n.get("category") == category]
    notes.sort(key=lambda n: n.get("added", ""), reverse=True)
    return notes[:limit]


# --------------------------------------------------------------------------- #
# Merchant profiles (built from the corpus, cached)
# --------------------------------------------------------------------------- #
def _trim(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s[:n] + ("…" if len(s) > n else "")


def _build_profiles() -> dict:
    df = load_tickets()
    profiles: dict[str, dict] = {}
    for mid, g in df.groupby("merchant_id"):
        g = g.sort_values("opened_at", ascending=False)
        cats = collections.Counter(g["resolution_category"])
        tier = collections.Counter(g["merchant_tier"]).most_common(1)[0][0]
        channels = sorted(set(g["sales_channel"].dropna()))
        history = [
            {"ticket_id": r.ticket_id, "date": str(r.opened_at)[:10],
             "category": r.resolution_category, "resolution": _trim(r.resolution_text, 90)}
            for r in g.head(5).itertuples()
        ]
        # Learnings: top categories + a representative resolution, tagged + short.
        learnings = []
        for cat, _ in cats.most_common(2):
            rep = g[g["resolution_category"] == cat]["resolution_text"]
            rep = next((x for x in rep if isinstance(x, str) and x.strip()), "")
            learnings.append({"tag": cat, "note": _trim(rep, 90)})
        profiles[mid] = {
            "merchant_id": mid, "tier": tier, "channels": channels, "n_tickets": int(len(g)),
            "category_mix": cats.most_common(5), "history": history, "learnings": learnings,
            "integration_note": f"Active on {', '.join(channels)}; {tier} tier. "
                                f"(Live connector/config status would come from a ShopStream API — placeholder.)",
        }
    return profiles


@lru_cache(maxsize=1)
def _profiles_cached() -> dict:
    """Build or load the merchant profile map, cached to disk keyed by the tickets file."""
    try:
        stat = config.TICKETS_CSV.stat()
        key = f"{int(stat.st_mtime)}-{stat.st_size}"
    except FileNotFoundError:
        return {}
    if config.MERCHANT_CACHE.exists():
        try:
            blob = json.loads(config.MERCHANT_CACHE.read_text())
            if blob.get("_key") == key:
                return blob["profiles"]
        except Exception:
            pass
    profiles = _build_profiles()
    config.MERCHANT_CACHE.parent.mkdir(parents=True, exist_ok=True)
    config.MERCHANT_CACHE.write_text(json.dumps({"_key": key, "profiles": profiles}))
    return profiles


def get_profile(merchant_id: str | None) -> dict | None:
    if not merchant_id:
        return None
    return _profiles_cached().get(merchant_id)


def relevant_history(merchant_id: str | None, query_text: str, k: int = 3) -> list[dict]:
    """Rank THIS merchant's own past tickets by similarity to the incoming ticket —
    i.e. query the merchant's own database first. Returns [] if unknown/no history."""
    if not merchant_id or not query_text:
        return []
    df = load_tickets()
    own = df[df["merchant_id"] == merchant_id]
    if len(own) == 0:
        return []
    from .embeddings import embed_texts  # local import keeps module import cheap
    texts = [extract_merchant_text(t) or t for t in own["conversation_text"]]
    vecs = embed_texts(texts + [query_text])
    sims = vecs[:-1] @ vecs[-1]
    order = np.argsort(-sims)[:k]
    rows = own.reset_index(drop=True)
    out = []
    for i in order:
        r = rows.iloc[int(i)]
        out.append({
            "id": r["ticket_id"], "score": round(float(sims[int(i)]), 3),
            "category": r["resolution_category"], "tier": r["merchant_tier"],
            "resolution": _trim(r["resolution_text"], 130),
        })
    return out
