"""Glossary guard: the deterministic defense against invented features / wrong tiers /
fabricated policies — the exact failure modes that killed trust in the old tool."""
from src.glossary_guard import validate, scan_forbidden


# --- forbidden terms / patterns flagged ----------------------------------------
def test_tier_3_routing_rule_flagged():
    out = validate("This is the Tier 3 routing rule for webhooks; it should self-clear.")
    assert out["ok"] is False
    assert any("Tier 3" in (v.get("term", "") + v.get("match", "")) for v in out["violations"])


def test_walmart_fee_deferral_flagged():
    out = validate("This is likely the Walmart fee deferral — withheld for 7 days.")
    assert out["ok"] is False


def test_auto_pause_sync_flagged():
    out = validate("We can auto-pause sync for that channel during the outage.")
    assert out["ok"] is False


def test_premium_tier_flagged():
    out = validate("You'll need to move to the Premium tier for that.")
    assert out["ok"] is False  # caught by the (plus|premium) (tier|plan) pattern


def test_numeric_tier_pattern_flagged():
    out = validate("Your Tier 2 plan includes this.")
    assert out["ok"] is False


# --- allowed terms pass --------------------------------------------------------
def test_allowed_terms_pass():
    out = validate(
        "Set this up with Routing Rule v2 in the Rule Builder, then watch the "
        "Webhook Dashboard. FBA returns settle on a T+3 schedule."
    )
    assert out["ok"] is True
    assert out["violations"] == []


# --- tier contradictions (Example 3 failure mode) ------------------------------
def test_v2_enterprise_only_is_violation():
    # Calling Routing Rule v2 "Enterprise-only" / "requires the Enterprise plan" is false
    # (it is Growth+). This must be a hard violation, not a soft note.
    out = validate("Routing Rule v2 requires the Enterprise plan; please upgrade.", merchant_tier="Growth")
    assert out["ok"] is False
    assert any(v.get("type") == "tier_contradiction" for v in out["violations"])


def test_v2_on_growth_is_fine():
    out = validate("Routing Rule v2 is available on your Growth tier — open the Rule Builder.", merchant_tier="Growth")
    assert out["ok"] is True
    assert out["tier_warnings"] == []


def test_negated_tier_claim_is_not_flagged():
    # A sentence that CORRECTS the myth ("v2 is NOT Enterprise-only") must not be withheld.
    out = validate("Routing Rule v2 is not Enterprise-only — it's available on Growth and above.", merchant_tier="Growth")
    assert out["ok"] is True


def test_negation_elsewhere_does_not_mask_upsell():
    # A negation attached to a DIFFERENT word must NOT excuse an asserted Enterprise upsell.
    out = validate("Routing Rule v2 is not on v1; it requires the Enterprise plan, so upgrade.", merchant_tier="Growth")
    assert out["ok"] is False
    out2 = validate("Routing Rule v2 is no longer free; upgrade to Enterprise to use it.", merchant_tier="Growth")
    assert out2["ok"] is False


def test_feature_unavailable_on_tier_warns():
    # Starter cannot use Routing Rule v2 -> informational tier warning (not a hard block).
    out = validate("You can do this with Routing Rule v2.", merchant_tier="Starter")
    assert any(w.get("feature") == "Routing Rule v2" for w in out["tier_warnings"])


# --- helper used by the eval blanket assertion ---------------------------------
def test_scan_forbidden_lists_hits():
    hits = scan_forbidden("the Walmart fee deferral myth and a delayed batch policy")
    assert "Walmart fee deferral" in hits and "delayed batch" in hits
    assert scan_forbidden("Routing Rule v2 and the Webhook Dashboard") == []
