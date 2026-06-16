"""
Confidence engine — the heart of the trust design.

The band (SOLID / VERIFY / ESCALATE) is derived ENTIRELY from observable SIGNALS, never
from the model's own self-reported confidence (a model that hallucinates a "Tier 3
routing rule" will also confidently rate itself sure). Signals:

  - retrieval strength   : the best grounding match — max(best past ticket, best KB).
                           Weak best match => not enough grounded context => ESCALATE.
  - corroboration        : mean similarity of the top-k tickets (breadth of support).
  - category clarity     : the centroid classifier's margin (top1 - top2). A small
                           margin means the ticket sits between categories => ambiguous.
  - source agreement     : do the top retrieved tickets actually share the chosen
                           category? Disagreement => can't be SOLID.
  - glossary pass        : did the generated draft clear the glossary guard? A forbidden
                           term is disqualifying — the draft can't be trusted at all.
  - tier sufficiency     : if the answer is tier-conditional and the tier is unknown,
                           cap at VERIFY and tell the rep to confirm tier first.
  - in-scope wedge       : out-of-wedge categories were deliberately not grounded; bias
                           them toward VERIFY even when retrieval looks okay.
  - top-50 guard         : top-50 merchants are sacred. If a top-50 ticket isn't clearly
                           SOLID, OR is financial/settlement, OR has any near-miss on a
                           forbidden term / tier claim => force ESCALATE.

Refusal (ESCALATE) is a FEATURE: "I don't know, here's what to check" beats a polished
hallucination. All thresholds live in config.CONFIDENCE so the policy is tunable in one
place without touching this logic.
"""
from __future__ import annotations

from .config import (
    CONFIDENCE,
    IN_SCOPE_CATEGORIES,
    FINANCIAL_CATEGORIES,
    KNOWN_TIERS,
    TOP_50_TIER,
)

# Band ordering: a lower rank is MORE conservative. _cap() can only move a band down.
_RANK = {"ESCALATE": 0, "VERIFY": 1, "SOLID": 2}

# Tiny epsilon so a similarity that lands exactly on a SOLID threshold isn't dropped to
# VERIFY by floating-point noise (e.g. mean == 0.45 arriving as 0.4499999...).
_EPS = 1e-9


def _cap(current: str, ceiling: str) -> str:
    """Return the more conservative (lower-rank) of the two bands."""
    return current if _RANK[current] <= _RANK[ceiling] else ceiling


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def assess(
    *,
    retrieval: dict,
    category: str,
    margin: float,
    merchant_tier: str | None,
    tier_conditional: bool,
    guard: dict,
    near_miss: bool = False,
    financial: bool | None = None,
) -> dict:
    """Compute the confidence band from signals. Pure & deterministic (unit-tested).

    Args:
        retrieval: the retrieve() result dict ({"tickets": [...], "kb": [...]}).
        category:  the chosen headline category for this ticket.
        margin:    centroid classifier margin (top1 - top2 cosine).
        merchant_tier: known tier string, or None if unknown.
        tier_conditional: True if the answer depends on the merchant's tier.
        guard:     the glossary_guard.validate() result for the generated draft.
        near_miss: True if the first-pass draft tripped a forbidden term (regenerated).

    Returns: {"band", "reasons": [...], "signals": {...}}.
    """
    cfg = CONFIDENCE
    tickets = retrieval.get("tickets", []) or []
    kb = retrieval.get("kb", []) or []

    top_ticket_sim = max((t["score"] for t in tickets), default=0.0)
    top_kb_sim = max((k["score"] for k in kb), default=0.0)
    # Grounding strength is the best match from EITHER source (a strong KB article
    # grounds an answer just as well as a near-duplicate past ticket — sometimes better).
    top_sim = max(top_ticket_sim, top_kb_sim)
    # Corroboration: breadth of supporting past tickets (fall back to KB if no tickets).
    mean_sim = _mean([t["score"] for t in tickets]) if tickets else top_kb_sim

    # Source agreement: fraction of retrieved tickets that share the chosen category.
    agreement = (
        sum(1 for t in tickets if t.get("category") == category) / len(tickets)
        if tickets else 0.0
    )

    in_scope = category in IN_SCOPE_CATEGORIES
    glossary_pass = bool(guard.get("ok", False))
    tier_warnings = guard.get("tier_warnings", []) or []
    tier_known = merchant_tier in KNOWN_TIERS
    is_top50 = merchant_tier == TOP_50_TIER
    # `financial` lets the pipeline flag settlement/payout/reconciliation TOPICS that
    # don't fall in a financial category (e.g. a "Settlement Report didn't arrive" ticket
    # classed as data_export). Falls back to the category check.
    is_financial = (category in FINANCIAL_CATEGORIES) if financial is None else bool(financial)

    band = "SOLID"
    reasons: list[str] = []

    def downgrade(ceiling: str, reason: str):
        nonlocal band
        before = band
        band = _cap(band, ceiling)
        if band != before or _RANK[ceiling] < _RANK["SOLID"]:
            reasons.append(reason)

    # --- Hard floors (force ESCALATE) ------------------------------------------
    if not glossary_pass:
        downgrade("ESCALATE", "Draft tripped the glossary guard (forbidden term) — cannot ship.")
    if top_sim < cfg["verify_min_top_sim"]:
        downgrade(
            "ESCALATE",
            f"Retrieval too weak (best match {top_sim:.2f} < {cfg['verify_min_top_sim']:.2f}) "
            "— not enough grounded context to answer.",
        )

    # --- Soft downgrades (cap at VERIFY) ---------------------------------------
    if not in_scope:
        downgrade("VERIFY", f"Category '{category}' is outside the MVP's grounded wedge — verify before sending.")
    if margin < cfg["ambiguous_margin"]:
        downgrade("VERIFY", f"Category is ambiguous (margin {margin:.3f} < {cfg['ambiguous_margin']}) — double-check the category.")
    if tickets and agreement < cfg["agreement_min_fraction"]:
        downgrade("VERIFY", f"Retrieved sources disagree on category (only {agreement:.0%} match) — verify.")
    if tier_conditional and not tier_known:
        downgrade("VERIFY", "Answer depends on the merchant's tier, which is unknown — confirm tier first.")
    if tier_warnings:
        downgrade("VERIFY", "Possible tier mismatch in the draft — verify tier-conditional claims.")
    if not (top_sim >= cfg["solid_min_top_sim"] - _EPS and mean_sim >= cfg["solid_min_mean_sim"] - _EPS):
        downgrade("VERIFY", f"Moderate retrieval strength (top {top_sim:.2f}, mean {mean_sim:.2f}) — verify the draft against sources.")

    # --- Top-50 guard (bias hard toward escalation) ----------------------------
    if is_top50:
        if is_financial:
            downgrade("ESCALATE", "Top-50 + financial/settlement category — escalate per the Top-50 protocol.")
        if near_miss or tier_warnings:
            downgrade("ESCALATE", "Top-50 + a near-miss on a forbidden term / tier claim — escalate (trust is sacred here).")
        if band != "SOLID":
            downgrade("ESCALATE", "Top-50 merchant and the answer isn't clearly SOLID — escalate per protocol.")

    signals = {
        "top_sim": round(top_sim, 3),
        "top_ticket_sim": round(top_ticket_sim, 3),
        "top_kb_sim": round(top_kb_sim, 3),
        "mean_sim": round(mean_sim, 3),
        "margin": round(margin, 3),
        "agreement": round(agreement, 3),
        "in_scope": in_scope,
        "glossary_pass": glossary_pass,
        "tier_known": tier_known,
        "is_top50": is_top50,
        "is_financial": is_financial,
        "tier_conditional": tier_conditional,
        "n_tickets": len(tickets),
        "n_kb": len(kb),
    }
    if not reasons:
        reasons.append("Strong, agreeing, in-scope grounding with a clear category and clean glossary check.")

    return {"band": band, "reasons": reasons, "signals": signals}
