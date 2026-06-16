"""
Pipeline — orchestrates a single ticket end-to-end:

    classify -> retrieve -> redact -> generate -> glossary-guard -> score confidence
             -> assemble result (category, band, body/checklist, citations, sources
                w/ staleness, escalation target).

Design notes you can defend live:
  - The headline CATEGORY is decided by a similarity-weighted vote over the nearest past
    tickets ("nearest labeled examples"), which is more robust than a centroid argmax on
    this corpus where some categories overlap. The centroid MARGIN is still used as an
    independent "is this region ambiguous?" clarity signal.
  - REDACTION happens only on the copies sent to the LLM. The internal rep sees the
    original (it's local and more useful); only the external API call gets scrubbed text.
  - The glossary guard runs on the model's OUTPUT. On a violation we regenerate once
    (asking the model to avoid the term); if it still trips, we WITHHOLD the body and
    escalate. The model is never the last line of defense.
  - Top-50 + anything-less-than-clearly-SOLID, or financial/settlement, or a near-miss on
    a forbidden term => ESCALATE, with the correct target per the Top-50 protocol.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from . import config
from . import merchant as merchant_store
from . import feedback
from .confidence import assess
from .corroborate import corroborate
from .generate import generate_draft, AnthropicLLMClient, LLMClient
from .glossary_guard import validate
from .redact import redact, redaction_summary
from .retrieve import get_index, classify_category, retrieve

_DOLLAR = re.compile(r"\$\s?([\d,]+(?:\.\d{1,2})?)")


def _max_dollar(text: str) -> float:
    """Largest $ amount mentioned in the ticket (0 if none). Used by magnitude rules."""
    vals = []
    for m in _DOLLAR.findall(text or ""):
        try:
            vals.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return max(vals) if vals else 0.0


def _magnitude_flags(text: str, category: str, is_top50: bool) -> list[dict]:
    """Money has thresholds that similarity ignores. Encodes the packet's dollar rules."""
    flags: list[dict] = []
    amt = _max_dollar(text)
    if category in config.FINANCIAL_CATEGORIES and amt:
        if amt >= config.MAGNITUDE["finance_review_usd"]:
            flags.append({"rule": "finance_review",
                          "detail": f"${amt:,.0f} ≥ ${config.MAGNITUDE['finance_review_usd']:,} — loop Finance (Anika) regardless of cause."})
        if is_top50 and amt >= config.MAGNITUDE["top50_recon_usd"]:
            flags.append({"rule": "top50_recon",
                          "detail": f"Top-50 reconciliation of ${amt:,.0f} — escalate immediately."})
    return flags


def _clarify_question(tier_conditional: bool, tier_known: bool, margin: float, category: str, band: str) -> str | None:
    """One short question — only when a decision-changing fact is genuinely unknown. The AI
    asks instead of assuming (and only when it would actually change the answer)."""
    if band == "SOLID":
        return None
    if tier_conditional and not tier_known:
        return "Quick check — which plan tier is this merchant on? (so I don't assume)"
    if margin < config.CONFIDENCE["ambiguous_margin"]:
        return f"Quick check — is this really {category.replace('_', ' ')}, or something adjacent? One word is fine."
    return None

# Categories whose correct answer typically depends on the merchant's plan tier.
TIER_CONDITIONAL_CATEGORIES = {"order_routing_issue", "billing_question", "feature_product_question"}


@lru_cache(maxsize=1)
def load_glossary() -> dict:
    with open(config.GLOSSARY_PATH, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _decide_category(retrieval: dict, classification: dict) -> str:
    """Similarity-weighted vote over the nearest past tickets; fall back to centroid."""
    tickets = retrieval.get("tickets", []) or []
    if not tickets:
        return classification["category"]
    votes: dict[str, float] = {}
    for t in tickets:
        votes[t["category"]] = votes.get(t["category"], 0.0) + float(t.get("score", 0.0))
    return max(votes, key=votes.get)


def _redact_for_llm(ticket_text: str, retrieval: dict) -> tuple[str, dict, dict]:
    """Redact the ticket + the retrieved snippets that will be sent to the LLM.
    Returns (clean_ticket, clean_retrieval_copy, combined_redaction_map)."""
    clean_ticket, rmap = redact(ticket_text)
    combined = dict(rmap)

    clean = {"tickets": [], "kb": []}
    for t in retrieval.get("tickets", []) or []:
        c = dict(t)
        c["text"], m1 = redact(t.get("text", ""))
        c["resolution"], m2 = redact(t.get("resolution", ""))
        combined.update(m1); combined.update(m2)
        clean["tickets"].append(c)
    for k in retrieval.get("kb", []) or []:
        c = dict(k)
        c["excerpt"], m = redact(k.get("excerpt", ""))
        combined.update(m)
        clean["kb"].append(c)
    return clean_ticket, clean, combined


def _escalate_target(glossary: dict, category: str, is_top50: bool) -> str:
    esc = glossary["escalation"]
    targets = esc["targets"]
    if is_top50:
        return targets[esc["top_50_protocol"]["default_target"]]
    key = esc["category_routing"].get(category, esc["category_routing"]["_default"])
    return targets.get(key, targets["senior_rep"])


def _build_checklist(draft: dict, retrieval: dict, tier_conditional: bool, tier_known: bool) -> list[str]:
    """Grounded 'what to check' list for ESCALATE/insufficient — even when we withhold a
    draft, the rep still gets concrete, sourced leads (this is the whole point: 'I don't
    know, here's what to check')."""
    items: list[str] = list(draft.get("whats_to_check") or [])
    if tier_conditional and not tier_known:
        items.append("Confirm the merchant's plan tier (Admin Panel > Account > Plan) before any tier-conditional step.")
    for k in (retrieval.get("kb") or [])[:2]:
        stale = " (⚠️ STALE — verify)" if k.get("stale") else ""
        items.append(f"Review KB: {k['title']} [{k['id']}]{stale}")
    for t in (retrieval.get("tickets") or [])[:2]:
        res = (t.get("resolution") or "").strip()
        if res:
            items.append(f"Similar past ticket [{t['id']}] was resolved by: {res[:160]}")
    # De-dup while preserving order.
    seen, out = set(), []
    for it in items:
        if it not in seen:
            seen.add(it); out.append(it)
    return out


def _ui_sources(retrieval: dict) -> dict:
    """Trim the retrieval payload to what the Sources panel shows (original, un-redacted —
    the rep is internal/local)."""
    return {
        "tickets": [
            {k: t.get(k) for k in ("id", "score", "category", "tier", "sales_channel",
                                   "support_channel", "escalated", "csat", "resolution",
                                   "text", "opened_at")}
            for t in (retrieval.get("tickets") or [])
        ],
        "kb": [
            {k: a.get(k) for k in ("id", "score", "title", "category", "last_updated",
                                   "stale", "excerpt", "path")}
            for a in (retrieval.get("kb") or [])
        ],
    }


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #
def handle_ticket(
    text: str,
    merchant_tier: str | None = None,
    merchant_name: str | None = None,
    sales_channel: str | None = None,
    merchant_id: str | None = None,
    llm: LLMClient | None = None,
    index=None,
) -> dict:
    """Run one ticket through the full pipeline and return the assembled result dict."""
    glossary = load_glossary()
    index = index or get_index()

    # 0) Merchant memory — the single source of truth. When we know who the ticket is from,
    #    read their profile (tier/integration) and query THEIR OWN history first.
    profile = merchant_store.get_profile(merchant_id)
    if profile:
        merchant_tier = merchant_tier or profile.get("tier")            # we KNOW it — no assuming
        sales_channel = sales_channel or (profile.get("channels") or [None])[0]
    own_history = merchant_store.relevant_history(merchant_id, text, k=3)

    # 1) Classify (centroid + margin) and retrieve (global tickets + KB). Senior-rep notes
    #    are pulled by the resolved category.
    classification = classify_category(text, index)
    retrieval = retrieve(text, index, config.CONFIDENCE["top_k"])
    category = _decide_category(retrieval, classification)
    margin = float(classification.get("margin", 0.0))
    senior = merchant_store.senior_notes_for(category)

    is_top50 = merchant_tier == config.TOP_50_TIER
    tier_known = merchant_tier in config.KNOWN_TIERS

    # 2) Redact everything that will cross the API boundary (ticket, global snippets, and
    #    the merchant's own history).
    clean_ticket, clean_retrieval, rmap = _redact_for_llm(text, retrieval)
    clean_history = []
    for _m in own_history:
        c = dict(_m)
        c["resolution"], _mm = redact(_m.get("resolution", ""))
        rmap.update(_mm)
        clean_history.append(c)

    # 3) Generate a cited draft from the redacted sources only (incl. memory + senior notes).
    client = llm or AnthropicLLMClient()

    def _gen(avoid=None):
        return generate_draft(
            ticket_text=clean_ticket, retrieval=clean_retrieval, category=category,
            glossary=glossary, merchant_tier=merchant_tier, sales_channel=sales_channel,
            merchant_memory=profile, merchant_history=clean_history, senior_notes=senior,
            llm=client, avoid_terms=avoid,
        )

    draft = _gen()

    # 4) Glossary-guard the OUTPUT. Regenerate once on a violation; withhold if it persists.
    guard = validate(draft.get("body", ""), merchant_tier)
    near_miss = False
    body_withheld = False
    if not guard["ok"]:
        near_miss = True
        bad_terms = [v.get("term") or v.get("match") for v in guard["violations"]]
        draft = _gen(avoid=[t for t in bad_terms if t])
        guard = validate(draft.get("body", ""), merchant_tier)
        if not guard["ok"]:
            body_withheld = True  # second attempt still hallucinated -> never show it

    tier_conditional = (
        category in TIER_CONDITIONAL_CATEGORIES
        or bool(draft.get("tier_conditional"))
        or bool(draft.get("confirm_tier_first"))
    )

    # Cross-reference: do OTHER retrieved sources confirm the source the draft cited?
    corroboration = corroborate(
        citations=draft.get("citations", []), sources=_ui_sources(retrieval),
        merchant_history=own_history, senior_notes=senior,
    )

    # Settlement/payout/reconciliation TOPIC — for top-50 these escalate per protocol even
    # if the category isn't financial (e.g. "Settlement Report didn't arrive" -> data_export).
    _settlement_kw = ("settlement", "payout", "reconcil", "deposit")
    financial = category in config.FINANCIAL_CATEGORIES or (
        is_top50 and any(kw in (text or "").lower() for kw in _settlement_kw)
    )

    # 5) Confidence band from signals (uses the ORIGINAL retrieval scores).
    conf = assess(
        retrieval=retrieval, category=category, margin=margin, merchant_tier=merchant_tier,
        tier_conditional=tier_conditional, guard=guard, near_miss=near_miss, financial=financial,
    )
    band = conf["band"]
    # A model refusal can only make us MORE conservative, never less.
    if draft.get("mode") == "insufficient" and band == "SOLID":
        band = "VERIFY"

    # 5b) Magnitude rules — money has thresholds that similarity ignores.
    threshold_flags = _magnitude_flags(text, category, is_top50)
    if any(f["rule"] == "finance_review" for f in threshold_flags) and band == "SOLID":
        band = "VERIFY"
        conf["reasons"].append("Large dollar amount — verify and consider looping Finance (Anika) before closing.")
    if any(f["rule"] == "top50_recon" for f in threshold_flags):
        band = "ESCALATE"
        conf["reasons"].append("Top-50 reconciliation over the threshold — escalate to Finance / Priya.")

    # 5c) Corroboration — a SOLID claim resting on a single, uncorroborated source isn't
    #     SOLID. If no other retrieved source confirms the cited one, cap at VERIFY.
    if band == "SOLID" and corroboration["status"] != "corroborated":
        band = "VERIFY"
        conf["reasons"].append("Single-source — no other reference corroborates the cited claim yet; verify before sending.")

    # If we withheld the body (guard tripped twice), we are refusing -> ESCALATE.
    if body_withheld:
        band = "ESCALATE"

    # 6) Assemble the final body / mode.
    escalate = band == "ESCALATE"
    target = _escalate_target(glossary, category, is_top50)
    whats_to_check = _build_checklist(draft, retrieval, tier_conditional, tier_known)
    clarify = _clarify_question(tier_conditional, tier_known, margin, category, band)

    if escalate or body_withheld:
        mode = "checklist"
        reason_bits = list(conf["reasons"])
        if body_withheld:
            reason_bits.insert(0, "The drafted reply repeatedly referenced a forbidden/nonexistent term — withheld.")
        escalate_reason = " ".join(reason_bits)
        body = (
            f"Not enough grounded context to answer confidently — escalating to "
            f"{target}.\n\nWhat to check in the meantime:\n"
            + "\n".join(f"  • {c}" for c in whats_to_check)
        )
    else:
        mode = "draft"
        escalate_reason = None
        body = draft.get("body", "")

    cited = set(draft.get("citations", []))
    senior_used = [{"id": n["id"], "category": n["category"], "note": n["note"],
                    "used": f"note:{n['id']}" in cited} for n in senior]
    # Measured accuracy from the passive loop (distinct from grounding confidence).
    accuracy = feedback.accuracy_by_category().get(category)

    return {
        "ticket_text": text,
        "category": category,
        "classification": classification,
        "band": band,
        "mode": mode,
        "body": body,
        "draft_body": draft.get("body", ""),     # raw model draft (for the "I edited this" signal)
        "whats_to_check": whats_to_check,
        "citations": draft.get("citations", []),
        "sources": _ui_sources(retrieval),
        "escalate": escalate or body_withheld,
        "escalate_reason": escalate_reason,
        "escalate_target": target if (escalate or body_withheld) else None,
        "confidence_reasons": conf["reasons"],
        "signals": conf["signals"],
        "confidence_score": round(conf["signals"]["top_sim"] * 100),
        "tier_conditional": tier_conditional,
        "merchant_tier": merchant_tier,
        "merchant_name": merchant_name,
        "merchant_id": merchant_id,
        "merchant_memory": profile,
        "merchant_history": own_history,
        "senior_notes": senior_used,
        "clarify_question": clarify,
        "threshold_flags": threshold_flags,
        "corroboration": corroboration,
        "accuracy": accuracy,
        "redaction": {"summary": redaction_summary(rmap), "count": len(rmap)},
        "guard": guard,
        "body_withheld": body_withheld,
    }
