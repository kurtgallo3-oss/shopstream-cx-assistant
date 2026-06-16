"""
Central configuration: paths, model names, and the confidence thresholds that
define the SOLID / VERIFY / ESCALATE bands.

Everything tunable lives here on purpose. A non-engineer (or an AI-ops person)
should be able to retune the trust behaviour of the whole system by editing this
one file — no need to touch logic. The thresholds below are the policy knobs Priya
would adjust if the false-confidence rate on top-50 merchants ever crept up.

This module also documents the data CONTRACTS that the retrieval layer produces and
that the pipeline consumes, so the modules compose cleanly. See CONTRACTS at bottom.
"""
from __future__ import annotations
import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths (all derived from this file's location — no hardcoded absolute paths)
# ---------------------------------------------------------------------------
SRC_DIR = Path(__file__).resolve().parent
ROOT = SRC_DIR.parent

DATA_DIR = ROOT / "data"
TICKETS_CSV = DATA_DIR / "tickets.csv"

KNOWLEDGE_DIR = ROOT / "knowledge"
GLOSSARY_PATH = KNOWLEDGE_DIR / "glossary.json"
KB_DIR = KNOWLEDGE_DIR / "kb"
EVAL_EXAMPLES_PATH = KNOWLEDGE_DIR / "eval_examples.json"

# Runtime artifacts (all gitignored). The embedding index is cached here so repeat
# runs are fast (the spec wants <30s/draft and cached indexes).
RUNTIME_DIR = ROOT / ".runtime"
INDEX_CACHE_DIR = RUNTIME_DIR / "index_cache"
FEEDBACK_LOG = RUNTIME_DIR / "feedback.jsonl"
MERCHANT_CACHE = RUNTIME_DIR / "merchant_profiles.json"   # per-merchant profiles (built from tickets)

# Senior-rep "solve notes" — knowledge that normally lives in a senior rep's head,
# captured as short, category-tagged notes. Seeded by hand for the MVP (placeholder for a
# capture flow that promotes accepted/escalated resolutions into notes over time).
SENIOR_NOTES_PATH = KNOWLEDGE_DIR / "senior_notes.json"

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
# Generation model: read from env, default to Sonnet. Haiku is the cheaper/faster
# alternative. NEVER hardcode the API key — it is read from the environment.
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
ANTHROPIC_MODEL_FAST = "claude-haiku-4-5-20251001"

def get_api_key() -> str | None:
    """Read the Anthropic key from the environment (never persisted in code)."""
    return os.getenv("ANTHROPIC_API_KEY")

# Embeddings run LOCALLY (sentence-transformers). This is the load-bearing choice
# for the PII constraint: ticket text is embedded on-box and never leaves the
# environment for retrieval/classification. Only redacted snippets go to the LLM.
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
EMBEDDING_DIM = 384

# ---------------------------------------------------------------------------
# Ticket taxonomy (from the packet). Categories 1-6 are ~74% of volume — the wedge.
# ---------------------------------------------------------------------------
ALL_CATEGORIES = [
    "inventory_sync_error",
    "order_routing_issue",
    "payment_reconciliation_discrepancy",
    "channel_integration_broken",
    "returns_refunds_workflow",
    "billing_question",
    "webhook_delivery_failure",
    "feature_product_question",
    "onboarding_question",
    "account_access_sso",
    "data_export_reporting",
    "bug_report",
]

# The MVP wedge: high-frequency, high-ground-truth categories we answer confidently.
# Out-of-wedge tickets are still classified, but bias toward VERIFY/ESCALATE because
# we deliberately did not invest in grounding them (documented cut in DECISIONS.md).
IN_SCOPE_CATEGORIES = {
    "inventory_sync_error",
    "order_routing_issue",
    "payment_reconciliation_discrepancy",
    "channel_integration_broken",
    "returns_refunds_workflow",
    "billing_question",
}

# Categories that touch money/settlement. For TOP-50 merchants these force ESCALATE
# regardless of retrieval strength — directly per the Top-50 Escalation Protocol
# ("any ticket touching settlement / payout / reconciliation for the top-50 list").
FINANCIAL_CATEGORIES = {
    "payment_reconciliation_discrepancy",
    "billing_question",
}

TOP_50_TIER = "Top-50"
KNOWN_TIERS = ["Starter", "Growth", "Enterprise", "Top-50"]

# ---------------------------------------------------------------------------
# Confidence policy — the heart of the trust design.
# Bands are derived from SIGNALS (retrieval strength, source agreement, glossary
# pass, category clarity, tier sufficiency, top-50 guard) — NEVER from the model's
# own self-reported confidence. See confidence.py for how these combine.
#
# Defaults are calibrated against all-MiniLM-L6-v2 cosine similarity on this corpus
# (see README "Calibration"). Cosine ~0.6+ = clearly-similar ticket, ~0.4-0.6 =
# loosely related, <0.4 = weak. Retune here if false-confidence drifts.
# ---------------------------------------------------------------------------
CONFIDENCE = {
    # Retrieval strength (cosine of the single best-matching source).
    # Calibrated empirically on this corpus with all-MiniLM-L6-v2: genuine in-wedge
    # matches cluster ~0.52-0.79, loosely-related ~0.42-0.52, junk queries ~0.20.
    "solid_min_top_sim": 0.52,    # need a strong nearest neighbour to be SOLID
    "verify_min_top_sim": 0.42,   # below this, retrieval is too weak -> ESCALATE
    # Mean similarity of the top-k corroborating sources (breadth of support).
    "solid_min_mean_sim": 0.45,
    # Classifier confidence: margin between best and 2nd-best category centroid.
    # A small margin means the ticket sits between categories -> ambiguous.
    "ambiguous_margin": 0.04,
    # How many sources to retrieve / show.
    "top_k": 5,
    # Source agreement: fraction of top-k tickets that must share the winning
    # category for the sources to "agree". Disagreement caps the band at VERIFY.
    "agreement_min_fraction": 0.5,
    # KB staleness: a source older than this is flagged stale in the UI and, if it
    # is the *only* support, prevents SOLID. (Articles carry explicit stale flags too.)
    "stale_after_days": 270,      # ~9 months; matches the packet's stale KB articles
    # Cross-reference / corroboration: another retrieved source confirms the cited one
    # when their local-embedding cosine is at least this. Calibrated so same-claim sources
    # confirm while off-topic neighbours don't. A SOLID claim must be corroborated.
    "corroboration_min_sim": 0.45,
}

BANDS = ("SOLID", "VERIFY", "ESCALATE")

# Magnitude rules — the tool matches on SIMILARITY, but money has thresholds that
# similarity ignores (a recon ticket looks the same at $40 or $80k). These encode the
# packet's dollar rules so a big-money ticket escalates even when retrieval is strong.
MAGNITUDE = {
    # Any reconciliation/billing gap above this loops Finance (Anika) regardless of cause.
    "finance_review_usd": 5000,
    # A reconciliation discrepancy above this for a top-50 merchant escalates immediately.
    "top50_recon_usd": 1000,
}

# Categories whose answer often depends on the merchant's plan tier (drives the
# one-question "confirm tier" clarify prompt when tier is unknown).
# (Also defined behaviourally in pipeline.TIER_CONDITIONAL_CATEGORIES.)

# Escalation routing targets (from the glossary's internal_contacts / escalation_rules).
# Resolved at runtime from glossary.json; this is the fallback if a category is unmapped.
DEFAULT_ESCALATION_TARGET = "Senior rep (#merchant-support)"

# ---------------------------------------------------------------------------
# CONTRACTS — the dict shapes the retrieval layer returns and the pipeline consumes.
# Documented here so retrieve.py, confidence.py, pipeline.py and the UI all agree.
#
# classify_category(text, index) -> {
#     "category": str,                  # best category
#     "margin": float,                  # top1_score - top2_score (centroid cosine)
#     "scores": {category: float, ...}, # cosine to every category centroid
#     "ranked": [(category, score), ...]# sorted desc
# }
#
# retrieve(text, index, k) -> {
#     "tickets": [ {
#         "id": str, "score": float, "category": str, "tier": str,
#         "sales_channel": str, "support_channel": str, "escalated": bool,
#         "csat": float|None, "text": str, "resolution": str, "opened_at": str,
#     }, ... ],            # sorted by score desc, len<=k
#     "kb": [ {
#         "id": str, "score": float, "title": str, "category": str|None,
#         "last_updated": str, "stale": bool, "path": str, "excerpt": str,
#     }, ... ],            # sorted by score desc
# }
#
# pipeline.handle_ticket(...) -> a RESULT dict, see pipeline.py for the full shape:
#     {category, band, mode, body, citations, sources, escalate_reason,
#      escalate_target, signals, classification, redaction}
# ---------------------------------------------------------------------------
