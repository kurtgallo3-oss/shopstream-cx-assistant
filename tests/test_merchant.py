"""Merchant memory, senior notes, magnitude rules, clarify question, and measured accuracy.
LLM is mocked; embeddings run locally."""
import json
import pytest

from src import merchant
from src import feedback
from src import pipeline
from src.pipeline import handle_ticket, _magnitude_flags, _clarify_question
from src.retrieve import get_index


@pytest.fixture(scope="module")
def index():
    return get_index()


class Fake:
    """Deterministic LLM: cites the first source id it sees, no forbidden terms."""
    def generate(self, *, system, user, max_tokens=1024):
        import re
        m = re.search(r"\[(note|mem|ticket|kb|field):([^\]]+)\]", user)
        c = f"{m.group(1)}:{m.group(2)}" if m else "field:merchant_tier"
        return json.dumps({"mode": "draft", "body": f"Grounded reply. [{c}]", "citations": [c],
                           "whats_to_check": [], "tier_conditional": False, "confirm_tier_first": False})


# --- merchant profile store ---------------------------------------------------
def test_profile_built_from_corpus():
    p = merchant.get_profile("M-74880")
    assert p and p["n_tickets"] >= 4
    assert p["tier"] in ("Starter", "Growth", "Enterprise", "Top-50")
    assert p["channels"] and p["learnings"]


def test_unknown_merchant_is_graceful():
    assert merchant.get_profile(None) is None
    assert merchant.get_profile("M-does-not-exist") is None
    assert merchant.relevant_history(None, "anything") == []


def test_relevant_history_queries_their_own_tickets():
    hist = merchant.relevant_history("M-74880", "My invoice is higher than last month, why?", k=3)
    assert hist and all("id" in h and "score" in h for h in hist)
    # their own most-similar ticket should be billing-ish and a strong match
    assert hist[0]["score"] > 0.5


# --- senior-rep notes ---------------------------------------------------------
def test_senior_notes_tagged_by_category():
    notes = merchant.senior_notes_for("inventory_sync_error")
    assert any(n["id"] == "sn-amazon-suppressed-sku" for n in notes)
    assert merchant.senior_notes_for("account_access_sso") == []  # none seeded -> empty


# --- magnitude rules ----------------------------------------------------------
def test_finance_threshold_flag():
    flags = _magnitude_flags("ShopStream shows $12,639 but Amazon paid $92,104.16. Gap?",
                             "payment_reconciliation_discrepancy", is_top50=False)
    assert any(f["rule"] == "finance_review" for f in flags)


def test_small_amount_no_flag():
    flags = _magnitude_flags("We're $42 short on the deposit.", "payment_reconciliation_discrepancy", is_top50=False)
    assert flags == []


def test_top50_recon_flag():
    flags = _magnitude_flags("Reconciliation is off by $2,000.", "payment_reconciliation_discrepancy", is_top50=True)
    assert any(f["rule"] == "top50_recon" for f in flags)


def test_magnitude_ignores_non_financial_category():
    flags = _magnitude_flags("Order worth $9,000 routed to the wrong place.", "order_routing_issue", is_top50=False)
    assert flags == []


# --- clarify question (no assuming) -------------------------------------------
def test_clarify_asks_for_tier_when_unknown():
    q = _clarify_question(tier_conditional=True, tier_known=False, margin=0.2,
                          category="order_routing_issue", band="VERIFY")
    assert q and "tier" in q.lower()


def test_no_clarify_when_solid():
    assert _clarify_question(True, False, 0.2, "order_routing_issue", "SOLID") is None


# --- measured accuracy --------------------------------------------------------
def test_accuracy_by_category():
    events = [
        {"action": "used_draft", "category": "billing_question"},
        {"action": "edited_then_sent", "category": "billing_question"},
        {"action": "escalated", "category": "billing_question"},
        {"action": "viewed", "category": "billing_question"},   # ignored
    ]
    acc = feedback.accuracy_by_category(events)
    assert acc["billing_question"]["n"] == 3
    assert acc["billing_question"]["accuracy"] == round(2 / 3, 2)


# --- end-to-end: merchant-scoped retrieval + magnitude downgrade --------------
def test_handle_ticket_with_merchant_memory(index):
    r = handle_ticket(
        "Amazon paid us $92,104.16 last week. ShopStream is showing $12,639.12 expected. Where's the gap?",
        merchant_id="M-31161", llm=Fake(), index=index,
    )
    assert r["merchant_memory"] and r["merchant_memory"]["n_tickets"] > 0
    assert r["merchant_history"]                                  # their own history was queried
    assert r["merchant_tier"] == r["merchant_memory"]["tier"]     # tier known from memory, not assumed
    assert any(f["rule"] == "finance_review" for f in r["threshold_flags"])
    assert r["band"] != "SOLID"                                  # big money -> not auto-confident


def test_handle_ticket_without_merchant_is_graceful(index):
    r = handle_ticket("How do I issue a partial refund on a Walmart order?",
                      merchant_tier="Starter", llm=Fake(), index=index)
    assert r["merchant_memory"] is None and r["merchant_history"] == []
    assert r["band"] in ("SOLID", "VERIFY", "ESCALATE")
