"""
Retrieval layer: the public API the pipeline and UI call.

Three functions, all returning the exact dict shapes documented in config.py's
CONTRACTS block:

* get_index()        -> builds (or loads from cache) the Index of vectors+metadata
* classify_category()-> which of the 12 categories a query looks like, with margin
* retrieve()         -> the top-k most similar past tickets + KB articles

The trust story lives here: every ticket/KB item we return carries a real source
id, a real cosine score, and the resolution/excerpt text — so a rep can SEE the
evidence. We never invent a source; if nothing is similar, the scores are simply
low and the confidence layer (confidence.py) is responsible for refusing.

Math invariant: all stored vectors are unit-length (see embeddings.py), so
`query_vec @ matrix.T` yields cosine similarities directly.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import embeddings as emb
from .config import ALL_CATEGORIES, CONFIDENCE, INDEX_CACHE_DIR
from .ingest import load_kb, load_tickets


@dataclass
class Index:
    """Everything needed to classify and retrieve, held in memory.

    ticket_vecs:  (N, dim) unit vectors of each ticket's merchant_text
    ticket_meta:  list of N dicts (parallel to rows) with all contract fields
    kb_vecs:      (M, dim) unit vectors of each KB article body
    kb_meta:      list of M dicts with all contract fields
    centroids:    {category: unit vector} mean direction of each category
    """

    ticket_vecs: np.ndarray
    ticket_meta: list[dict]
    kb_vecs: np.ndarray
    kb_meta: list[dict]
    centroids: dict[str, np.ndarray]
    cache_key: str = ""
    # Cached (category_order, centroid_matrix) so classify doesn't rebuild it
    # on every call. Populated lazily.
    _cat_cache: tuple = field(default=None, repr=False, compare=False)

    def centroid_matrix(self) -> tuple[list[str], np.ndarray]:
        """Return (ordered category names, stacked centroid matrix).

        Order follows ALL_CATEGORIES (filtered to those that actually have a
        centroid), so output ordering is stable and predictable.
        """
        if self._cat_cache is None:
            cats = [c for c in ALL_CATEGORIES if c in self.centroids]
            mat = (
                np.vstack([self.centroids[c] for c in cats])
                if cats
                else np.zeros((0, self.ticket_vecs.shape[1]), dtype=np.float32)
            )
            self._cat_cache = (cats, mat)
        return self._cat_cache


# ---------------------------------------------------------------------------
# Index construction (build-or-load)
# ---------------------------------------------------------------------------

def _build_ticket_meta(df) -> list[dict]:
    """Project the ticket DataFrame into the list-of-dicts the contract needs.

    We keep BOTH `text` (the full conversation, useful to show a rep) and the
    embedded merchant_text isn't stored separately — `text` here is the full
    conversation_text so the rep sees the whole exchange, while matching used
    merchant_text. Timestamps are serialised to ISO strings (JSON-cacheable).
    """
    meta: list[dict] = []
    for row in df.itertuples(index=False):
        opened = getattr(row, "opened_at")
        opened_str = opened.isoformat() if opened is not None and not _is_nat(opened) else ""
        csat = getattr(row, "csat_score")
        meta.append(
            {
                "id": row.ticket_id,
                "category": row.resolution_category,
                "tier": row.merchant_tier,
                "sales_channel": row.sales_channel,
                "support_channel": row.channel,  # contract calls this support_channel
                "escalated": bool(row.escalated),
                "csat": None if csat is None or _is_nan(csat) else float(csat),
                # Full conversation so a rep sees context; matching used merchant_text.
                "text": row.conversation_text,
                "resolution": row.resolution_text,
                "opened_at": opened_str,
                # merchant_text kept transiently for embedding; dropped before caching.
                "_merchant_text": row.merchant_text,
            }
        )
    return meta


def _is_nat(value) -> bool:
    try:
        return bool(np.isnat(np.datetime64(value)))
    except (TypeError, ValueError):
        return value is None


def _is_nan(value) -> bool:
    try:
        return bool(np.isnan(value))
    except (TypeError, ValueError):
        return False


def _build_index() -> Index:
    """Embed all tickets + KB from source and compute centroids (the slow path)."""
    df = load_tickets()
    ticket_meta = _build_ticket_meta(df)

    # Embed the MERCHANT text (the question), not the full convo — see ingest.py.
    merchant_texts = [m.pop("_merchant_text") for m in ticket_meta]
    ticket_vecs = emb.embed_texts(merchant_texts)

    categories = [m["category"] for m in ticket_meta]
    centroids = emb.compute_category_centroids(ticket_vecs, categories)

    # KB: embed the body. Empty/missing KB -> (0, dim) array, handled downstream.
    kb_articles = load_kb()
    kb_meta = [
        {
            "id": a["id"],
            "title": a["title"],
            "category": a["category"],
            "last_updated": a["last_updated"],
            "stale": bool(a["stale"]),
            "path": a["path"],
            # excerpt: first ~300 chars of body for the UI; full body not stored.
            "excerpt": (a["body"] or "")[:300],
        }
        for a in kb_articles
    ]
    kb_bodies = [a["body"] or "" for a in kb_articles]
    kb_vecs = emb.embed_texts(kb_bodies)

    return Index(
        ticket_vecs=ticket_vecs,
        ticket_meta=ticket_meta,
        kb_vecs=kb_vecs,
        kb_meta=kb_meta,
        centroids=centroids,
    )


def get_index(force_rebuild: bool = False) -> Index:
    """Return the in-memory Index, loading from disk cache when valid.

    Flow:
      1. compute the cache key from the current sources (+ model).
      2. unless force_rebuild, try to load a cached index with that key.
      3. otherwise embed everything fresh and save it for next time.
    """
    cache_key = emb.compute_cache_key()

    if not force_rebuild:
        cached = emb.load_index(INDEX_CACHE_DIR, cache_key)
        if cached is not None:
            return Index(
                ticket_vecs=cached["ticket_vecs"],
                ticket_meta=cached["ticket_meta"],
                kb_vecs=cached["kb_vecs"],
                kb_meta=cached["kb_meta"],
                centroids=cached["centroids"],
                cache_key=cache_key,
            )

    index = _build_index()
    index.cache_key = cache_key
    # Persist for fast subsequent runs. Don't let a cache-write failure break
    # the live request — the index in memory is already valid.
    try:
        emb.save_index(
            INDEX_CACHE_DIR,
            cache_key,
            index.ticket_vecs,
            index.ticket_meta,
            index.kb_vecs,
            index.kb_meta,
            index.centroids,
        )
    except OSError:
        pass
    return index


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def classify_category(text: str, index: Index | None = None) -> dict:
    """Classify `text` into one of the 12 categories via centroid cosine.

    Returns (per CONTRACTS):
        {"category": str, "margin": float,
         "scores": {cat: cosine, ...}, "ranked": [(cat, score), ...]}
    margin = top1_score - top2_score. A small margin means the query sits
    between two categories and should be treated as ambiguous downstream.
    """
    if index is None:
        index = get_index()

    cats, mat = index.centroid_matrix()
    # Defensive: no centroids (e.g. empty corpus) -> empty but valid contract.
    if not cats:
        return {"category": "", "margin": 0.0, "scores": {}, "ranked": []}

    qvec = emb.embed_texts([text])[0]          # unit vector
    sims = mat @ qvec                            # cosine to each centroid
    scores = {cat: float(s) for cat, s in zip(cats, sims)}

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_cat, top_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = float(top_score - second_score)

    return {
        "category": top_cat,
        "margin": margin,
        "scores": scores,
        "ranked": ranked,
    }


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

def _topk_indices(sims: np.ndarray, k: int) -> np.ndarray:
    """Indices of the top-k values in `sims`, sorted by score descending.

    Uses argpartition for an O(N) shortlist then sorts only the shortlist —
    cheap even on the full 3000-ticket matrix.
    """
    n = sims.shape[0]
    if n == 0:
        return np.empty(0, dtype=int)
    k = min(k, n)
    part = np.argpartition(-sims, k - 1)[:k]
    return part[np.argsort(-sims[part])]


def retrieve(text: str, index: Index | None = None, k: int | None = None) -> dict:
    """Return the top-k most similar tickets and KB articles for `text`.

    Returns (per CONTRACTS): {"tickets": [...], "kb": [...]}, each list sorted
    by cosine score descending and length <= k. Ticket items carry the full set
    of contract keys (id, score, category, tier, sales_channel, support_channel,
    escalated, csat, text, resolution, opened_at); KB items carry (id, score,
    title, category, last_updated, stale, path, excerpt).

    KB list is empty when no KB articles have been authored yet.
    """
    if index is None:
        index = get_index()
    if k is None:
        k = CONFIDENCE["top_k"]

    qvec = emb.embed_texts([text])[0]  # unit vector -> dot product == cosine

    # --- tickets ---
    tickets: list[dict] = []
    if index.ticket_vecs.shape[0] > 0:
        tsims = index.ticket_vecs @ qvec
        for i in _topk_indices(tsims, k):
            m = index.ticket_meta[i]
            tickets.append(
                {
                    "id": m["id"],
                    "score": float(tsims[i]),
                    "category": m["category"],
                    "tier": m["tier"],
                    "sales_channel": m["sales_channel"],
                    "support_channel": m["support_channel"],
                    "escalated": bool(m["escalated"]),
                    "csat": m["csat"],
                    "text": m["text"],
                    "resolution": m["resolution"],
                    "opened_at": m["opened_at"],
                }
            )

    # --- kb (may be empty if files not authored yet) ---
    kb: list[dict] = []
    if index.kb_vecs.shape[0] > 0:
        ksims = index.kb_vecs @ qvec
        for i in _topk_indices(ksims, k):
            m = index.kb_meta[i]
            kb.append(
                {
                    "id": m["id"],
                    "score": float(ksims[i]),
                    "title": m["title"],
                    "category": m["category"],
                    "last_updated": m["last_updated"],
                    "stale": bool(m["stale"]),
                    "path": m["path"],
                    "excerpt": m["excerpt"],
                }
            )

    return {"tickets": tickets, "kb": kb}
