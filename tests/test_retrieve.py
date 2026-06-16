"""
Tests for the retrieval layer.

These run against the REAL local embedding model (all-MiniLM-L6-v2) and the real
3000-ticket corpus — that's intentional and fast enough because everything is
on-box. The index is built once per module (session-ish) via a module-scoped
fixture so we pay the embedding cost a single time.

The KB-specific assertion is written to SKIP (not fail) when no KB articles have
been authored yet, because the kb/*.md files land via a parallel process. The
suite therefore stays green whether or not the KB has arrived.
"""
import pytest

from src.config import CONFIDENCE
from src.ingest import extract_merchant_text, load_kb
from src.retrieve import classify_category, get_index, retrieve

# Representative queries phrased as a NEW merchant would phrase them.
INVENTORY_QUERY = (
    "Amazon shows my SKU as out of stock but ShopStream says 240 units in stock"
)
AMAZON_BROKEN_QUERY = (
    "My Amazon webhooks stopped firing overnight, Seller Central shows 401"
)

# Contract keys every ticket item must expose (config.py CONTRACTS block).
REQUIRED_TICKET_KEYS = {
    "id", "score", "category", "tier", "sales_channel", "support_channel",
    "escalated", "csat", "text", "resolution", "opened_at",
}
REQUIRED_KB_KEYS = {
    "id", "score", "title", "category", "last_updated", "stale", "path", "excerpt",
}


@pytest.fixture(scope="module")
def index():
    """Build (or load from cache) the index exactly once for the whole module."""
    return get_index()


# ---------------------------------------------------------------------------
# Ingestion helper (pure, no model needed)
# ---------------------------------------------------------------------------

def test_extract_merchant_text_keeps_only_merchant_turns():
    convo = (
        "[Merchant] Order didn't route to the right warehouse.\n"
        "[Rep] Looking into it.\n"
        "[Merchant] Thanks."
    )
    out = extract_merchant_text(convo)
    assert "Order didn't route" in out
    assert "Thanks" in out
    assert "Looking into it" not in out  # rep turn must be excluded


def test_extract_merchant_text_falls_back_when_no_markers():
    raw = "plain text with no speaker tags"
    assert extract_merchant_text(raw) == raw


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def test_classify_inventory_query(index):
    result = classify_category(INVENTORY_QUERY, index)
    assert result["category"] == "inventory_sync_error", result["ranked"][:3]
    # Contract shape sanity.
    assert set(result.keys()) == {"category", "margin", "scores", "ranked"}
    assert isinstance(result["margin"], float)
    assert isinstance(result["scores"], dict)
    assert result["ranked"][0][0] == result["category"]


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

def test_retrieve_inventory_returns_strong_ticket_with_contract_keys(index):
    out = retrieve(INVENTORY_QUERY, index)
    assert "tickets" in out and "kb" in out
    assert len(out["tickets"]) >= 1

    top = out["tickets"][0]
    # Top ticket should be clearly similar for an in-wedge inventory query.
    assert top["score"] > 0.4, f"top score too low: {top['score']:.3f}"

    # Every ticket item must satisfy the contract.
    for item in out["tickets"]:
        assert REQUIRED_TICKET_KEYS.issubset(item.keys())
        assert isinstance(item["escalated"], bool)
        assert item["csat"] is None or isinstance(item["csat"], float)
        assert isinstance(item["score"], float)

    # Sorted by score descending.
    scores = [t["score"] for t in out["tickets"]]
    assert scores == sorted(scores, reverse=True)


def test_retrieve_respects_k(index):
    out = retrieve(INVENTORY_QUERY, index, k=3)
    assert len(out["tickets"]) <= 3


def test_retrieve_amazon_spapi_kb(index):
    """SP-API token-rotation KB should surface for an Amazon-401 query.

    Skips gracefully if the KB hasn't been authored yet (parallel process).
    """
    if not load_kb():
        pytest.skip("KB articles not present yet — skipping KB retrieval assertion")

    out = retrieve(AMAZON_BROKEN_QUERY, index)
    assert out["kb"], "KB exists but retrieval returned no KB items"

    # All KB items must satisfy the contract.
    for item in out["kb"]:
        assert REQUIRED_KB_KEYS.issubset(item.keys())
        assert isinstance(item["stale"], bool)

    # The SP-API token rotation article should be among the retrieved KB.
    def is_spapi(item):
        return "spapi" in item["id"].lower() or "sp-api" in item["title"].lower()

    assert any(is_spapi(item) for item in out["kb"]), (
        "SP-API token rotation article not retrieved for an Amazon-401 query; "
        f"got: {[(i['id'], round(i['score'], 3)) for i in out['kb']]}"
    )


def test_kb_items_sorted_when_present(index):
    if not load_kb():
        pytest.skip("KB articles not present yet")
    out = retrieve(AMAZON_BROKEN_QUERY, index)
    scores = [k["score"] for k in out["kb"]]
    assert scores == sorted(scores, reverse=True)
