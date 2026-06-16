"""Confidence engine: bands derived from SIGNALS, never the model's self-report.
Pure/deterministic — no embeddings, no LLM."""
from src.confidence import assess

GUARD_OK = {"ok": True, "violations": [], "tier_warnings": []}


def _ret(ticket_specs, kb=None):
    """ticket_specs: list of (score, category). kb: list of dicts with 'score'."""
    return {
        "tickets": [{"id": f"T-{i}", "score": s, "category": c} for i, (s, c) in enumerate(ticket_specs)],
        "kb": kb or [],
    }


def _assess(**kw):
    base = dict(category="inventory_sync_error", margin=0.2, merchant_tier="Growth",
                tier_conditional=False, guard=GUARD_OK)
    base.update(kw)
    return assess(**base)


def test_weak_retrieval_escalates():
    out = _assess(retrieval=_ret([(0.20, "inventory_sync_error"), (0.18, "inventory_sync_error")]))
    assert out["band"] == "ESCALATE"


def test_conflicting_sources_not_solid():
    # Strong similarities but the top sources disagree on category -> can't be SOLID.
    r = _ret([(0.70, "inventory_sync_error"), (0.69, "order_routing_issue"),
              (0.67, "billing_question"), (0.65, "channel_integration_broken")])
    out = _assess(retrieval=r)
    assert out["band"] != "SOLID"


def test_top50_not_solid_escalates():
    # Moderate retrieval (below SOLID floor) + top-50 -> escalate per protocol.
    r = _ret([(0.50, "inventory_sync_error"), (0.48, "inventory_sync_error"), (0.47, "inventory_sync_error")])
    out = _assess(retrieval=r, merchant_tier="Top-50")
    assert out["band"] == "ESCALATE"


def test_top50_financial_escalates_even_if_strong():
    # Top-50 + financial category escalates even with strong, agreeing retrieval.
    r = _ret([(0.85, "payment_reconciliation_discrepancy")] * 4)
    out = _assess(retrieval=r, category="payment_reconciliation_discrepancy", merchant_tier="Top-50")
    assert out["band"] == "ESCALATE"


def test_tier_conditional_unknown_tier_not_solid():
    r = _ret([(0.85, "order_routing_issue")] * 4)
    out = _assess(retrieval=r, category="order_routing_issue", merchant_tier=None, tier_conditional=True)
    assert out["band"] != "SOLID"
    assert any("tier" in reason.lower() for reason in out["reasons"])


def test_glossary_violation_escalates():
    bad = {"ok": False, "violations": [{"term": "Tier 3 routing rule"}], "tier_warnings": []}
    out = _assess(retrieval=_ret([(0.9, "inventory_sync_error")] * 4), guard=bad)
    assert out["band"] == "ESCALATE"


def test_out_of_scope_not_solid():
    # webhook_delivery_failure is outside the MVP wedge -> at most VERIFY.
    r = _ret([(0.85, "webhook_delivery_failure")] * 4)
    out = _assess(retrieval=r, category="webhook_delivery_failure")
    assert out["band"] != "SOLID"


def test_clean_strong_in_scope_is_solid():
    r = _ret([(0.80, "inventory_sync_error"), (0.78, "inventory_sync_error"),
              (0.76, "inventory_sync_error"), (0.74, "inventory_sync_error")],
             kb=[{"id": "kb-x", "score": 0.70, "stale": False}])
    out = _assess(retrieval=r)
    assert out["band"] == "SOLID"


def test_ambiguous_margin_not_solid():
    r = _ret([(0.80, "inventory_sync_error")] * 4)
    out = _assess(retrieval=r, margin=0.01)  # below ambiguous_margin
    assert out["band"] != "SOLID"
