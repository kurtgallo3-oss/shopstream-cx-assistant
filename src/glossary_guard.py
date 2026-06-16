"""
Glossary guard — the deterministic, belt-and-suspenders defense against the exact
failure mode that killed the team's trust in the last tool (invented features, wrong
tier assumptions, fabricated policies).

It is used TWICE in the pipeline (the model is never the last line of defense):
  (a) the allowed + forbidden lists from glossary.json are injected into the generation
      prompt (prevention), AND
  (b) this guard RE-VALIDATES the model's output (detection). If the output trips a
      forbidden term, the pipeline regenerates once, then escalates rather than ship it.

validate(text, merchant_tier) -> {
    "ok": bool,                 # True iff zero forbidden-term/pattern violations
    "violations": [ {type, term/label, why, match} ],
    "tier_warnings": [ {feature, tier, why} ],   # tier-conditional contradictions
}

Everything it knows comes from knowledge/glossary.json — the single source of truth.
"""
from __future__ import annotations
import json
import re
from functools import lru_cache

from .config import GLOSSARY_PATH, KNOWN_TIERS


@lru_cache(maxsize=1)
def _glossary() -> dict:
    with open(GLOSSARY_PATH, encoding="utf-8") as f:
        return json.load(f)


def forbidden_terms() -> list[dict]:
    return _glossary().get("forbidden_terms", [])


def scan_forbidden(text: str) -> list[str]:
    """Return the list of forbidden term strings found in `text` (case-insensitive).
    Used by the eval's blanket assertion ('no output contains any forbidden term')."""
    low = (text or "").lower()
    hits = []
    for entry in forbidden_terms():
        if entry["term"].lower() in low:
            hits.append(entry["term"])
    return hits


def validate(text: str, merchant_tier: str | None = None) -> dict:
    """Validate generated/answer text against the glossary. See module docstring."""
    g = _glossary()
    text = text or ""
    low = text.lower()
    violations: list[dict] = []

    # 1) Forbidden exact terms (substring, case-insensitive). De-duped, and we skip a
    #    term if a longer forbidden term that contains it already matched (so we don't
    #    double-report "Tier 3" when "Tier 3 routing rule" already fired).
    matched_terms = []
    for entry in sorted(g.get("forbidden_terms", []), key=lambda e: -len(e["term"])):
        term = entry["term"]
        if term.lower() in low:
            if any(term.lower() in m.lower() and term.lower() != m.lower() for m in matched_terms):
                continue  # substring of an already-reported longer term
            matched_terms.append(term)
            violations.append({
                "type": "forbidden_term",
                "term": term,
                "why": entry.get("why", ""),
                "match": term,
            })

    # 2) Forbidden regex patterns (catches "Tier 1/2/3", "Plus/Premium tier",
    #    "auto-pause", "fee deferral" variants the exact-term list might miss).
    for entry in g.get("forbidden_patterns", []):
        pat = re.compile(entry["pattern"])
        m = pat.search(text)
        if m:
            violations.append({
                "type": "forbidden_pattern",
                "label": entry.get("label", entry["pattern"]),
                "why": entry.get("why", ""),
                "match": m.group(0),
            })

    # 3) Tier-conditional contradictions (e.g. calling Routing Rule v2 "Enterprise-only"
    #    when it is Growth+). Two checks:
    tier_warnings: list[dict] = []
    tcf = g.get("tier_conditional_features", {})
    for feature, spec in tcf.items():
        if feature.startswith("_"):
            continue
        if feature.lower() in low:
            # (a) explicit wrong-availability claims are affirmatively FALSE statements
            #     (this is the Example-3 failure mode), so they count as VIOLATIONS — the
            #     pipeline will regenerate / withhold rather than ship a fake upsell.
            #     We skip NEGATED mentions ("v2 is NOT Enterprise-only") so a correct,
            #     reassuring sentence isn't withheld as if it were the hallucination.
            for wrong in spec.get("wrong_claims", []):
                pos = low.find(wrong.lower())
                if pos == -1:
                    continue
                # Skip ONLY when a negation attaches DIRECTLY to the claim ("v2 is NOT
                # Enterprise-only") — check the 1-2 words immediately before it, not a loose
                # window, so a negation elsewhere in the sentence can't mask a real upsell
                # (e.g. "is not on v1; it requires the Enterprise plan" must still flag).
                prev_words = [w.strip(".,;:!?") for w in low[:pos].split()[-2:]]
                if any(w in ("not", "never", "no", "cannot") or w.endswith("n't") for w in prev_words):
                    continue  # negated => the text is actually CORRECTING the myth
                avail = ", ".join(spec.get("available_tiers", []))
                violations.append({
                    "type": "tier_contradiction",
                    "term": wrong,
                    "why": spec.get("common_error",
                                    f"{feature} availability misstated") + f" (available: {avail}).",
                    "match": wrong,
                })
                break

    # (b) If we KNOW the merchant tier, flag any restricted feature mentioned that is
    #     not available on that tier.
    if merchant_tier in KNOWN_TIERS:
        all_tiers = set(KNOWN_TIERS)
        for feat in g.get("real_features", []):
            avail = set(feat.get("available_tiers", KNOWN_TIERS))
            if avail == all_tiers:
                continue  # available everywhere; nothing to flag
            if feat["name"].lower() in low and merchant_tier not in avail:
                tier_warnings.append({
                    "feature": feat["name"],
                    "tier": merchant_tier,
                    "why": f"{feat['name']} is not available on {merchant_tier} "
                           f"(available: {', '.join(feat['available_tiers'])}).",
                })

    return {"ok": len(violations) == 0, "violations": violations, "tier_warnings": tier_warnings}
