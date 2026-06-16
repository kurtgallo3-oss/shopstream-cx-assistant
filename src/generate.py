"""
Draft generation — sources-only, cited, and willing to refuse.

The model is given ONLY: the (redacted) ticket, the (redacted) retrieved snippets each
tagged with an id, and the glossary's allowed + forbidden lists. Its system instruction
forces it to:
  - answer ONLY from the provided sources,
  - cite every claim inline as [ticket:<id>], [kb:<id>], or [field:<name>],
  - return INSUFFICIENT_CONTEXT with a short "what to check" list when sources are thin
    or conflict, instead of guessing,
  - never name a feature / rule / tier that isn't in the allowed list,
  - for tier-conditional answers, require a known tier or say "confirm tier first".

The Anthropic client is wrapped behind the tiny LLMClient interface so tests inject a
deterministic fake — no live API calls in the suite. This module produces a draft; the
PIPELINE re-validates it with the glossary guard and decides the final band — the model
is never the last line of defense.
"""
from __future__ import annotations

import json
import re
from typing import Protocol

from . import config


# --------------------------------------------------------------------------- #
# LLM client interface + the real Anthropic implementation.
# --------------------------------------------------------------------------- #
class LLMClient(Protocol):
    def generate(self, *, system: str, user: str, max_tokens: int = 1024) -> str: ...


class AnthropicLLMClient:
    """Thin wrapper over the Anthropic Messages API. Key/model from the environment."""

    def __init__(self, model: str | None = None, api_key: str | None = None):
        self.model = model or config.ANTHROPIC_MODEL
        self.api_key = api_key or config.get_api_key()

    def generate(self, *, system: str, user: str, max_tokens: int = 1024) -> str:
        if not self.api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is not set. Set it in your environment / .env, "
                "or inject a fake LLMClient (the test suite does this)."
            )
        import anthropic  # imported lazily so tests/CI need neither the key nor a network call

        client = anthropic.Anthropic(api_key=self.api_key)
        resp = client.messages.create(
            model=self.model,
            system=system,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")


# --------------------------------------------------------------------------- #
# Prompt construction.
# --------------------------------------------------------------------------- #
def _allowed_features(glossary: dict) -> list[str]:
    return [f["name"] for f in glossary.get("real_features", [])]


def build_system_prompt(glossary: dict) -> str:
    allowed = _allowed_features(glossary)
    forbidden = [t["term"] for t in glossary.get("forbidden_terms", [])]
    tiers = glossary.get("tiers", {}).get("names", [])
    return f"""You are a drafting assistant for ShopStream's CX support team. Your job is to
help a human rep answer a merchant ticket. You are a TRUST tool, not an answer engine:
it is far better to say "I don't have enough to answer this — here's what to check" than
to sound confident and be wrong. A previous tool was abandoned because it invented
features and policies.

ABSOLUTE RULES:
1. Use ONLY the information in the SOURCES provided in the user message. Do not use
   outside knowledge about ShopStream. If the sources don't support a claim, don't make it.
2. Cite every factual claim inline using the source id. Valid sources:
   [ticket:T-100023] (similar past ticket), [kb:kb-...] (knowledge base),
   [note:sn-...] (senior-rep solve note — authoritative; prefer it when present),
   [mem:T-...] (THIS merchant's own past ticket), or [field:merchant_tier].
   A sentence with a claim and no citation is a bug.
3. NEVER mention any product feature, rule, policy, or tier name that is not in this
   ALLOWED list. If you are tempted to reference something not here, that is a sign you
   are hallucinating — refuse instead.
   ALLOWED features: {", ".join(allowed)}.
   The ONLY tier names that exist: {", ".join(tiers)}.
4. These terms are FORBIDDEN — they are known hallucinations and DO NOT EXIST. Never emit
   them: {", ".join(forbidden)}.
5. If the answer depends on the merchant's plan tier and the tier is unknown, do NOT guess
   — say the rep should confirm the tier first.
6. If the sources are insufficient, conflict, or don't actually address the merchant's
   specific question, return insufficient context with a short checklist — do not pad a
   thin answer to look complete.

Respond with ONLY a JSON object (no prose around it), with this exact shape:
{{
  "mode": "draft" | "insufficient",
  "body": "<the draft reply to the merchant (mode=draft) — concise, with inline [citations]; OR a one-line reason (mode=insufficient)>",
  "citations": ["<source ids you cited>"],
  "whats_to_check": ["<short checklist items for the rep — REQUIRED when mode=insufficient, else []>"],
  "tier_conditional": true | false,
  "confirm_tier_first": true | false
}}"""


def _format_sources(retrieval: dict, merchant_tier: str | None, sales_channel: str | None,
                    merchant_memory: dict | None = None, merchant_history: list | None = None,
                    senior_notes: list | None = None) -> str:
    lines: list[str] = []
    # Provided merchant fields are themselves citable sources ([field:...]).
    lines.append("MERCHANT FIELDS:")
    lines.append(f"  [field:merchant_tier] = {merchant_tier or 'UNKNOWN'}")
    if sales_channel:
        lines.append(f"  [field:sales_channel] = {sales_channel}")

    # This merchant's profile (their integration + history summary).
    if merchant_memory:
        lines.append("\nMERCHANT MEMORY (this account):")
        lines.append(f"  tier={merchant_memory.get('tier')}, channels={', '.join(merchant_memory.get('channels', []))}, "
                     f"past_tickets={merchant_memory.get('n_tickets')}")

    # Senior-rep notes are authoritative — surface them first.
    if senior_notes:
        lines.append("\nSENIOR-REP NOTES (authoritative; prefer these):")
        for n in senior_notes:
            lines.append(f"  [note:{n['id']}] {n.get('note', '').strip()}")

    # The merchant's OWN past tickets, queried from their history first.
    if merchant_history:
        lines.append("\nTHIS MERCHANT'S OWN PAST TICKETS:")
        for m in merchant_history:
            lines.append(f"  [mem:{m['id']}] (category={m.get('category')}, sim={m.get('score'):.2f})")
            lines.append(f"    Resolution: {(m.get('resolution') or '').strip()[:280]}")

    kb = retrieval.get("kb", []) or []
    if kb:
        lines.append("\nKNOWLEDGE BASE ARTICLES:")
        for k in kb:
            stale = "  ⚠️STALE — verify before relying on it" if k.get("stale") else ""
            lines.append(f"  [kb:{k['id']}] (last_updated {k.get('last_updated','?')}){stale}")
            lines.append(f"    {k['title']}: {k.get('excerpt','').strip()}")

    tickets = retrieval.get("tickets", []) or []
    if tickets:
        lines.append("\nSIMILAR PAST RESOLVED TICKETS:")
        for t in tickets:
            lines.append(
                f"  [ticket:{t['id']}] (category={t.get('category')}, tier={t.get('tier')}, "
                f"channel={t.get('sales_channel')}, sim={t.get('score'):.2f})"
            )
            lines.append(f"    Issue: {(t.get('text') or '').strip()[:280]}")
            lines.append(f"    Resolution: {(t.get('resolution') or '').strip()[:280]}")
    return "\n".join(lines)


def build_user_prompt(ticket_text: str, retrieval: dict, category: str,
                      merchant_tier: str | None, sales_channel: str | None,
                      merchant_memory: dict | None = None, merchant_history: list | None = None,
                      senior_notes: list | None = None) -> str:
    return (
        f"MERCHANT TICKET (predicted category: {category}):\n"
        f"\"\"\"\n{ticket_text.strip()}\n\"\"\"\n\n"
        f"SOURCES (cite these by id; do not invent anything beyond them):\n"
        f"{_format_sources(retrieval, merchant_tier, sales_channel, merchant_memory, merchant_history, senior_notes)}\n\n"
        f"Draft the reply now as the JSON object specified. Remember: cite every claim, "
        f"refuse if the sources don't actually address THIS merchant's question."
    )


# --------------------------------------------------------------------------- #
# Response parsing + orchestration.
# --------------------------------------------------------------------------- #
def parse_response(raw: str) -> dict:
    """Lenient JSON parse — extract the first {...} block and normalize keys."""
    text = (raw or "").strip()
    data = None
    try:
        data = json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:
                data = None
    if not isinstance(data, dict):
        # Fallback: treat the whole thing as a draft body. The guard still validates it.
        return {"mode": "draft", "body": text, "citations": [], "whats_to_check": [],
                "tier_conditional": False, "confirm_tier_first": False}
    return {
        "mode": data.get("mode", "draft"),
        "body": (data.get("body") or "").strip(),
        "citations": data.get("citations") or [],
        "whats_to_check": data.get("whats_to_check") or [],
        "tier_conditional": bool(data.get("tier_conditional", False)),
        "confirm_tier_first": bool(data.get("confirm_tier_first", False)),
    }


def generate_draft(
    *,
    ticket_text: str,
    retrieval: dict,
    category: str,
    glossary: dict,
    merchant_tier: str | None = None,
    sales_channel: str | None = None,
    merchant_memory: dict | None = None,
    merchant_history: list | None = None,
    senior_notes: list | None = None,
    llm: LLMClient | None = None,
    max_tokens: int = 1024,
    avoid_terms: list[str] | None = None,
) -> dict:
    """Produce a cited draft (or an insufficient-context refusal). LLM is injectable.

    `avoid_terms` is used by the pipeline's one regeneration attempt: if the first draft
    tripped a forbidden term, we re-ask the model to avoid it (and to refuse rather than
    use it). The glossary guard still re-validates the second attempt regardless."""
    client = llm or AnthropicLLMClient()
    system = build_system_prompt(glossary)
    user = build_user_prompt(ticket_text, retrieval, category, merchant_tier, sales_channel,
                             merchant_memory, merchant_history, senior_notes)
    if avoid_terms:
        user += (
            "\n\nIMPORTANT: a previous attempt used forbidden term(s): "
            + ", ".join(avoid_terms)
            + ". These DO NOT EXIST. Do NOT use them. If you cannot answer without them, "
            "return mode=insufficient with a checklist."
        )
    raw = client.generate(system=system, user=user, max_tokens=max_tokens)
    result = parse_response(raw)
    result["raw"] = raw
    return result
