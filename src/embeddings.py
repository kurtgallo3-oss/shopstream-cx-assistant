"""
Embedding layer: turn text into vectors, and build/cache the on-disk index.

Why this file is structured the way it is:

* The SentenceTransformer model is SLOW to load (~15s cold) but cheap to reuse.
  So we load it exactly once per process via a module-level singleton.

* All embeddings are L2-normalised. With unit vectors, a dot product *is* the
  cosine similarity, so downstream code can use fast matrix multiplies and read
  the result directly as cosine in [-1, 1]. This is the single most important
  invariant in the retrieval math — keep it.

* The index is cached to disk keyed by a content hash of the inputs (tickets
  file fingerprint + KB file contents + model name). Repeat runs load arrays
  from disk in well under a second; we only re-embed when a source actually
  changes. That satisfies the "<30s/draft, cache the index, rebuild only if
  source changes" requirement.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from .config import EMBEDDING_MODEL, INDEX_CACHE_DIR, KB_DIR, TICKETS_CSV

# ---------------------------------------------------------------------------
# Model singleton
# ---------------------------------------------------------------------------
_MODEL = None


def get_model():
    """Return the shared SentenceTransformer, loading it on first use.

    Import is done lazily inside the function so that simply importing this
    module (e.g. during test collection) does not pay the heavy import cost
    until an embedding is actually requested.
    """
    global _MODEL
    if _MODEL is None:
        from sentence_transformers import SentenceTransformer  # heavy import

        _MODEL = SentenceTransformer(EMBEDDING_MODEL)
    return _MODEL


def embed_texts(texts: list[str]) -> np.ndarray:
    """Embed a list of strings -> (N, dim) L2-normalised float32 array.

    normalize_embeddings=True makes every row a unit vector, so a later dot
    product equals cosine similarity. Empty input returns a correctly-shaped
    (0, dim) array so callers can vstack/concatenate without special-casing.
    """
    model = get_model()
    if not texts:
        dim = model.get_sentence_embedding_dimension()
        return np.zeros((0, dim), dtype=np.float32)
    vecs = model.encode(
        texts,
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=False,
        batch_size=64,
    )
    return np.asarray(vecs, dtype=np.float32)


# ---------------------------------------------------------------------------
# Cache key: a hash that changes iff the inputs that affect embeddings change.
# ---------------------------------------------------------------------------

def _file_fingerprint(path: Path) -> str:
    """Cheap, change-sensitive fingerprint for a large file.

    For tickets.csv (1.5MB) we avoid hashing the whole file every run by keying
    on (size, mtime_ns). If either changes the cache is rebuilt. This is the
    standard build-cache trick and is plenty for a single-machine tool.
    """
    try:
        st = path.stat()
        return f"{path.name}:{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return f"{path.name}:missing"


def _kb_fingerprint() -> str:
    """Hash of all KB file contents (sorted), so any edit/add/remove busts cache.

    KB files are small markdown, so hashing their bytes is fine and is more
    robust than mtime here (parallel authoring may rewrite files in place).
    """
    h = hashlib.sha256()
    if KB_DIR.exists():
        for p in sorted(KB_DIR.glob("*.md")):
            h.update(p.name.encode("utf-8"))
            try:
                h.update(p.read_bytes())
            except OSError:
                h.update(b"<unreadable>")
    return h.hexdigest()


def compute_cache_key() -> str:
    """Stable key over (tickets fingerprint, KB contents, model name)."""
    raw = "|".join(
        [
            _file_fingerprint(TICKETS_CSV),
            _kb_fingerprint(),
            EMBEDDING_MODEL,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Centroids
# ---------------------------------------------------------------------------

def compute_category_centroids(
    ticket_vecs: np.ndarray, categories: list[str]
) -> dict[str, np.ndarray]:
    """Per-category centroid = mean of that category's (already unit) ticket
    vectors, then re-normalised to unit length.

    Re-normalising matters: the mean of unit vectors is generally NOT unit, and
    we want the centroid to live on the same unit sphere so its dot product with
    a query is a clean cosine. Categories with no tickets are skipped.
    """
    centroids: dict[str, np.ndarray] = {}
    cats = np.asarray(categories)
    for cat in sorted(set(categories)):
        mask = cats == cat
        if not mask.any():
            continue
        mean = ticket_vecs[mask].mean(axis=0)
        norm = np.linalg.norm(mean)
        if norm > 0:
            mean = mean / norm
        centroids[cat] = mean.astype(np.float32)
    return centroids


# ---------------------------------------------------------------------------
# Disk cache I/O
# ---------------------------------------------------------------------------

def _cache_paths(cache_dir: Path) -> dict[str, Path]:
    return {
        "meta": cache_dir / "meta.json",
        "ticket_vecs": cache_dir / "ticket_vecs.npy",
        "kb_vecs": cache_dir / "kb_vecs.npy",
        "centroids": cache_dir / "centroids.npz",
        "ticket_meta": cache_dir / "ticket_meta.json",
        "kb_meta": cache_dir / "kb_meta.json",
    }


def save_index(
    cache_dir: Path,
    cache_key: str,
    ticket_vecs: np.ndarray,
    ticket_meta: list[dict],
    kb_vecs: np.ndarray,
    kb_meta: list[dict],
    centroids: dict[str, np.ndarray],
) -> None:
    """Persist all index arrays + metadata to INDEX_CACHE_DIR.

    Vectors go to .npy (fast binary), centroids to a single .npz, metadata to
    JSON (human-inspectable). meta.json carries the cache_key used for
    invalidation and is written LAST so a half-written cache is never treated
    as valid.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    paths = _cache_paths(cache_dir)

    np.save(paths["ticket_vecs"], ticket_vecs)
    np.save(paths["kb_vecs"], kb_vecs)
    # npz needs str keys; category names already are strings.
    np.savez(paths["centroids"], **centroids)
    paths["ticket_meta"].write_text(json.dumps(ticket_meta), encoding="utf-8")
    paths["kb_meta"].write_text(json.dumps(kb_meta), encoding="utf-8")
    # Written last == commit marker.
    paths["meta"].write_text(
        json.dumps({"cache_key": cache_key, "model": EMBEDDING_MODEL}),
        encoding="utf-8",
    )


def load_index(cache_dir: Path, cache_key: str):
    """Load a cached index iff it exists and its cache_key matches.

    Returns a dict of the arrays/metadata, or None if there is no valid cache
    for this key (missing files, key mismatch, or any read error -> rebuild).
    """
    paths = _cache_paths(cache_dir)
    if not paths["meta"].exists():
        return None
    try:
        meta = json.loads(paths["meta"].read_text(encoding="utf-8"))
        if meta.get("cache_key") != cache_key:
            return None  # source changed -> caller rebuilds.
        ticket_vecs = np.load(paths["ticket_vecs"])
        kb_vecs = np.load(paths["kb_vecs"])
        with np.load(paths["centroids"]) as npz:
            centroids = {k: npz[k].astype(np.float32) for k in npz.files}
        ticket_meta = json.loads(paths["ticket_meta"].read_text(encoding="utf-8"))
        kb_meta = json.loads(paths["kb_meta"].read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return None  # any corruption -> rebuild from source.

    return {
        "ticket_vecs": ticket_vecs,
        "ticket_meta": ticket_meta,
        "kb_vecs": kb_vecs,
        "kb_meta": kb_meta,
        "centroids": centroids,
        "cache_key": cache_key,
    }
