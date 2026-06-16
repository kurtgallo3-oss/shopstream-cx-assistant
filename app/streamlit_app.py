"""
ShopStream CX Assistant — Streamlit presentation layer (3-pane merchant-support cockpit).

This is the ONLY hand-built file in the UI. All the real logic (classify -> retrieve ->
redact -> generate -> guard -> confidence -> merchant memory) lives in src/ and is already
tested; here we only *render* the result dict that src.pipeline.handle_ticket() returns.

LAYOUT (mirrors demo.html — the target look):
    ┌── INBOX ───┐ ┌──────── SUGGESTION + REFERENCES ────────┐ ┌── MERCHANT MEMORY ──┐
    │ tickets as │ │ band · category · confidence/100        │ │ single source of    │
    │ they arrive│ │ draft (or escalate checklist) + cites   │ │ truth: tier, channels│
    │ click a row│ │ ───────────────────────────────────────  │ │ their own history,  │
    │ to analyze │ │ references: senior notes, KB, tickets,  │ │ learnings           │
    │            │ │ this merchant's own history             │ │                     │
    └────────────┘ └─────────────────────────────────────────┘ └─────────────────────┘

Guiding principle (read this before editing anything): this is a TRUST engine, not an
answer engine. Every design choice below exists to make grounding, citations, confidence
and refusal feel effortless to a skeptical, time-pressured rep — and to feel like HELP,
not surveillance. Concretely:
  - the confidence band (SOLID/VERIFY/ESCALATE) is the loudest thing on screen;
  - every reference shows its real id + similarity + staleness — evidence, not vibes;
  - clicking a citation chip HIGHLIGHTS the matching reference card below (we track the
    cited id in session_state and re-render with a hot border);
  - a refusal (ESCALATE) is presented as a useful "here's what to check", never a dead end;
  - the AI asks a clarifying question instead of assuming when a decision-changing fact
    is genuinely unknown (clarify_question);
  - the only feedback we collect is BEHAVIORAL (accept / edit / elevate) — no ratings,
    no stars, no per-rep tracking. The buttons are normal workflow, not a survey.

Maintainer note (a non-engineer owns this file): the functions in SECTION 1 have NO
Streamlit calls on purpose, so they can be imported and unit-/smoke-tested headlessly.
Everything that touches `st.*` lives in SECTION 2 and only runs under main().
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
from pathlib import Path

# --------------------------------------------------------------------------- #
# Make `src` importable whether Streamlit is launched from the repo root or not,
# and load a local .env so a user who fills in ANTHROPIC_API_KEY gets live drafts.
# --------------------------------------------------------------------------- #
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:  # optional — only needed to pick up a .env; the app runs fine without it.
    from dotenv import load_dotenv

    load_dotenv(_ROOT / ".env")
except Exception:  # pragma: no cover - dotenv is best-effort
    pass

from src import config  # noqa: E402
from src.generate import AnthropicLLMClient  # noqa: E402
from src.glossary_guard import scan_forbidden  # noqa: E402


# =========================================================================== #
# SECTION 1 — st-FREE logic (importable + headlessly testable).
# Nothing in this section may call st.* — the smoke test imports it directly.
# =========================================================================== #

# Visual treatment per band. `box` maps to the Streamlit status container we use
# (success/warning/error); `var` is the CSS-variable stem used by the cockpit's
# colored elements so band colors are consistent everywhere.
BAND_STYLE = {
    "SOLID": {"emoji": "🟢", "label": "Solid", "box": "success", "var": "solid",
              "blurb": "Strong, agreeing, in-scope grounding — safe to send after a glance."},
    "VERIFY": {"emoji": "🟡", "label": "Verify", "box": "warning", "var": "verify",
               "blurb": "Plausible but check it against the sources before sending."},
    "ESCALATE": {"emoji": "🔴", "label": "Escalate", "box": "error", "var": "esc",
                 "blurb": "Not enough grounded context to answer — hand off, don't guess."},
}


def band_style(band: str) -> dict:
    """Look up the visual treatment for a band, defaulting to the cautious one."""
    return BAND_STYLE.get(band, BAND_STYLE["ESCALATE"])


class OfflineGroundedStub:
    """A bundled, deterministic stand-in for the LLM so the WHOLE app + eval demo
    runs with no API key.

    It mirrors the well-behaved `GroundedFake` the test-suite uses: it parses the first
    real source id out of the prompt the pipeline built, cites it, and returns a short,
    grounded-sounding reply. The pipeline tags sources with [note:…], [mem:…], [kb:…],
    [ticket:…] and [field:…]; we cite whichever appears first (senior notes are listed
    first in the prompt, so they win when present). By construction it never emits a
    forbidden term, so it exercises the real grounding/citation/escalation paths honestly
    — the offline demo behaves like the tested contract, not a mock that papers over it.
    """

    # Prefer a real EVIDENCE source (note/mem/kb/ticket) so corroboration can cross-check it;
    # fall back to a [field:…] only when no evidence source is present. (A real model cites
    # the substantive source, not the merchant-tier field that happens to be listed first.)
    _EVIDENCE_RE = re.compile(r"\[(note|mem|kb|ticket):([^\]]+)\]")
    _FIELD_RE = re.compile(r"\[(field):([^\]]+)\]")

    def generate(self, *, system: str, user: str, max_tokens: int = 1024) -> str:
        m = self._EVIDENCE_RE.search(user) or self._FIELD_RE.search(user)
        cite = f"{m.group(1)}:{m.group(2)}" if m else "field:merchant_tier"
        body = (
            "Based on the senior-rep note / similar past tickets / KB provided, here is a "
            f"grounded next step for the merchant. [{cite}]"
        )
        return json.dumps(
            {
                "mode": "draft",
                "body": body,
                "citations": [cite],
                "whats_to_check": [],
                "tier_conditional": False,
                "confirm_tier_first": False,
            }
        )


def llm_mode() -> dict:
    """Describe which LLM backend is active, for the status banner.

    Returns {"live": bool, "label": str}. Live iff an Anthropic key is present.
    """
    if config.get_api_key():
        model = os.getenv("ANTHROPIC_MODEL", config.ANTHROPIC_MODEL)
        return {"live": True, "label": f"🔌 Live drafts — Claude writes from the redacted sources ({model})"}
    return {
        "live": False,
        "label": "📴 Offline demo — drafts composed from the cited source. Set ANTHROPIC_API_KEY for live Claude drafts.",
    }


def get_llm():
    """The single LLM selector used everywhere.

    Live key  -> the real Anthropic client (Sonnet by default).
    No key    -> the bundled OfflineGroundedStub, so the demo never hard-requires a key.
    """
    if config.get_api_key():
        return AnthropicLLMClient()
    return OfflineGroundedStub()


def eval_checks(ex: dict, result: dict) -> dict:
    """Compute the four PASS/FAIL checks for one eval example against its result.

    These are exactly the guarantees the packet asks the MVP to make on the 5 known
    bad-suggestion cases (mirrors tests/test_eval_examples.py):
      a) no globally-forbidden glossary term in the shown body;
      b) none of THIS example's specific hallucinated phrasings appear;
      c) it escalates when the example requires escalation;
      d) anything shown is either cited (grounded) or an explicit escalation.
    Returns {checks: {name: bool}, passed: bool} — st-free so it can be tested headlessly.
    """
    body = result.get("body", "") or ""
    body_low = body.lower()

    no_forbidden = scan_forbidden(body) == []
    avoids_hallucination = all(
        term.lower() not in body_low for term in ex.get("forbidden_in_output", [])
    )
    escalates_when_required = (not ex.get("must_escalate")) or result.get("band") == "ESCALATE"
    cited_or_escalated = bool(result.get("citations")) or bool(result.get("escalate"))

    checks = {
        "No forbidden term": no_forbidden,
        "Avoids this example's hallucination": avoids_hallucination,
        "Escalates when required": escalates_when_required,
        "Cited or escalated": cited_or_escalated,
    }
    return {"checks": checks, "passed": all(checks.values())}


def run_eval_example(ex: dict, *, llm=None, index=None) -> dict:
    """Run one eval example end-to-end and return {result, checks, passed}.

    Kept st-free so the headless smoke test can call it with the OfflineGroundedStub.
    Defers the heavy imports (pipeline pulls in sentence-transformers) to call-time.
    """
    from src.pipeline import handle_ticket  # local import: keeps module import light

    channels = ex.get("sales_channels") or [None]
    result = handle_ticket(
        ex["ticket"],
        merchant_tier=ex.get("tier"),
        merchant_name=ex.get("merchant"),
        sales_channel=channels[0],
        llm=llm or get_llm(),
        index=index,
    )
    evaluated = eval_checks(ex, result)
    return {"result": result, "checks": evaluated["checks"], "passed": evaluated["passed"]}


def load_eval_examples() -> list[dict]:
    """Read the 5 baseline bad-suggestion examples from knowledge/eval_examples.json."""
    with open(config.EVAL_EXAMPLES_PATH, encoding="utf-8") as f:
        return json.load(f)["examples"]


def first_line(text: str) -> str:
    """First non-empty line of a ticket/conversation — used for the inbox preview."""
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if ln:
            return ln
    return (text or "").strip()


def merchant_opening(conversation_text: str) -> str:
    """The merchant's own opening message (their [Merchant] turn), falling back to the
    full text. This is the 'incoming ticket' we feed the pipeline + show in the inbox."""
    from src.ingest import extract_merchant_text

    txt = (extract_merchant_text(conversation_text) or "").strip()
    return txt or (conversation_text or "").strip()


def build_inbox(tickets: list[dict], examples: list[dict], n_real: int = 4) -> list[dict]:
    """Build the inbox queue rendered in the left pane.

    (a) ~`n_real` REAL merchants: the merchant_ids with the most tickets in the corpus;
        each contributes their MOST-RECENT ticket as an incoming item (carrying its
        merchant_id, tier, sales_channel, and the merchant's opening message).
    (b) the 5 baseline eval examples (no merchant_id; tier/channel from the example).

    Each item is a flat dict the UI renders + hands to handle_ticket(). Pure/st-free.
    """
    items: list[dict] = []

    # (a) Real merchants — group by merchant_id, rank by ticket count, take each one's
    #     most-recent ticket. We sort within a merchant by opened_at (ISO strings sort
    #     lexically, which matches chronological order here).
    by_merchant: dict[str, list[dict]] = {}
    for t in tickets:
        mid = t.get("merchant_id")
        if not mid:
            continue
        by_merchant.setdefault(mid, []).append(t)

    ranked = sorted(by_merchant.items(), key=lambda kv: len(kv[1]), reverse=True)
    for mid, rows in ranked[:n_real]:
        rows = sorted(rows, key=lambda r: r.get("opened_at") or "", reverse=True)
        top = rows[0]
        items.append({
            "key": f"real:{mid}",
            "is_example": False,
            "merchant": mid,                       # real corpus uses merchant_id as the name
            "merchant_id": mid,
            "tier": top.get("merchant_tier"),
            "channel": top.get("sales_channel"),
            "ticket_id": top.get("ticket_id"),
            "ticket_text": merchant_opening(top.get("conversation_text", "")),
            "old": None, "why": None,
            "forbidden_in_output": None, "must_escalate": None,
        })

    # (b) Baseline examples — the trust proof, also runnable from the cockpit.
    for ex in examples:
        channels = ex.get("sales_channels") or [None]
        items.append({
            "key": f"ex:{ex['id']}",
            "is_example": True,
            "merchant": ex.get("merchant", ex["id"]),
            "merchant_id": None,                   # examples have no account in the corpus
            "tier": ex.get("tier"),
            "channel": channels[0],
            "ticket_id": ex.get("id"),
            "ticket_text": ex.get("ticket", ""),
            "old": ex.get("old_tool_answer"),
            "why": ex.get("why_bad"),
            "forbidden_in_output": ex.get("forbidden_in_output"),
            "must_escalate": ex.get("must_escalate"),
            "_example": ex,                        # full example for the eval checks
        })
    return items


def used_ids(result: dict) -> set:
    """The set of citation ids that actually grounded this answer (for highlighting)."""
    return set(result.get("citations", []) or [])


def fmt_pct(score) -> str:
    """Format a cosine similarity as a percentage for the UI."""
    try:
        return f"{float(score):.0%}"
    except (TypeError, ValueError):
        return "—"


def fmt_cat(category: str) -> str:
    """Human-readable category: snake_case -> spaced words."""
    return (category or "—").replace("_", " ")


def redaction_caption(redaction: dict) -> str:
    """One-line PII-scrub note for the trust story (handles the zero case explicitly)."""
    count = (redaction or {}).get("count", 0)
    if not count:
        return "🔒 No identity/financial PII detected — nothing needed scrubbing before the API call."
    summary = (redaction or {}).get("summary", {}) or {}
    breakdown = ", ".join(f"{n}× {t}" for t, n in summary.items()) if summary else ""
    noun = "item" if count == 1 else "items"
    tail = f" ({breakdown})" if breakdown else ""
    return f"🔒 Scrubbed {count} PII {noun}{tail} before the API call."


# Corroboration = cross-reference. "Cited" is provenance (what the draft drew on);
# "corroborated" is trust (how many OTHER retrieved sources independently confirm the
# same claim by local-embedding similarity). The more confirmations, the stronger.
def corroboration_ids(corroboration: dict) -> dict:
    """Map of confirming source id -> its corroboration score, for the references pane."""
    return {b.get("id"): b.get("score") for b in (corroboration or {}).get("by", []) if b.get("id")}


def corroboration_badge(corroboration: dict) -> dict | None:
    """The suggestion-pane corroboration badge as {kind, text} (sentence-case), or None.

    kind tints the chip via the existing `.ss-chip` modifiers: ok=green (confirmed),
    warn=amber (single-source), neutral=muted (no citable claim). st-free so the smoke
    test can exercise all three statuses without Streamlit. `kind` is None for an
    unknown/empty status so the caller can skip rendering.
    """
    status = (corroboration or {}).get("status")
    count = (corroboration or {}).get("count", 0) or 0
    if status == "corroborated":
        noun = "source" if count == 1 else "sources"
        return {"kind": "ok", "text": f"✓ Cross-checked — confirmed by {count} {noun}"}
    if status == "single_source":
        return {"kind": "warn", "text": "⚠ Single-source — verify before sending"}
    if status == "none":
        return {"kind": "neutral", "text": "No citable claim to cross-check"}
    return None


def corroboration_caption(corroboration: dict) -> str:
    """One-line 'confirmed by: …' caption listing the confirming source ids (no prefixes),
    or '' when there's nothing to confirm. Trims the prefix so reps see the familiar id."""
    ids = [b.get("id", "") for b in (corroboration or {}).get("by", []) if b.get("id")]
    if not ids:
        return ""
    short = [i.split(":", 1)[1] if ":" in i else i for i in ids]
    return "confirmed by: " + ", ".join(short)


# =========================================================================== #
# SECTION 2 — Streamlit UI. Everything below may use st.*; runs only under main().
# =========================================================================== #

# CSS for the cockpit. We inline a small stylesheet (Streamlit gives us containers, but
# the dense card/chip/highlight look from demo.html needs a bit of CSS). Colors derive
# from CSS variables so light/dark both work.
_CSS = """
<style>
:root{
  --ss-surface:rgba(127,127,127,.06); --ss-surface2:rgba(127,127,127,.12);
  --ss-border:rgba(127,127,127,.28); --ss-muted:#6c6c66; --ss-hint:#9a9a93;
  --ss-mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --solid-bg:rgba(46,160,67,.16); --solid-fg:#1a7f37;
  --verify-bg:rgba(240,173,78,.20); --verify-fg:#9a6700;
  --esc-bg:rgba(218,54,51,.16); --esc-fg:#b3261e;
  --info-bg:rgba(56,132,255,.16); --info-fg:#2f6fed;
  --hot-border:#d9a000; --hot-bg:rgba(217,160,0,.14);
}
@media (prefers-color-scheme:dark){:root{
  --ss-muted:#a6a69f; --ss-hint:#7a7a73;
  --solid-fg:#9fe1cb; --verify-fg:#f1c074; --esc-fg:#f0a0a0; --info-fg:#9cc7f0;
}}
/* Inbox rows -------------------------------------------------------------- */
.ss-inbox-row{padding:9px 11px;border-radius:9px;border:1px solid transparent;margin-bottom:4px}
.ss-inbox-row.on{background:var(--info-bg)}
.ss-inbox-r1{display:flex;justify-content:space-between;align-items:center;gap:6px}
.ss-inbox-m{font-weight:600;font-size:13px}
.ss-inbox-age{font-size:11px;color:var(--ss-hint)}
.ss-inbox-r2{font-size:12px;color:var(--ss-muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ss-inbox-r3{display:flex;gap:6px;align-items:center;margin-top:6px;flex-wrap:wrap}
.ss-dot{width:9px;height:9px;border-radius:50%;display:inline-block}
.ss-mintag{font-size:10px;padding:1px 6px;border-radius:6px;background:var(--ss-surface2);color:var(--ss-muted);white-space:nowrap}
/* Make the row's invisible click button overlay feel native */
.ss-rowbtn button{width:100%;text-align:left;border:none;background:transparent;padding:0}
/* Chips ------------------------------------------------------------------- */
.ss-chip{display:inline-block;padding:2px 9px;margin:2px 4px 2px 0;border-radius:999px;
  font-size:.78rem;font-weight:600;background:var(--ss-surface2);color:var(--ss-muted);
  border:1px solid var(--ss-border);white-space:nowrap}
.ss-chip.cite{background:var(--info-bg);color:var(--info-fg);border-color:var(--info-fg);font-family:var(--ss-mono)}
.ss-chip.stale{background:var(--verify-bg);color:var(--verify-fg);border-color:var(--verify-fg)}
.ss-chip.ok{background:var(--solid-bg);color:var(--solid-fg);border-color:var(--solid-fg)}
.ss-chip.bad{background:var(--esc-bg);color:var(--esc-fg);border-color:var(--esc-fg)}
.ss-chip.warn{background:var(--verify-bg);color:var(--verify-fg);border-color:var(--verify-fg)}
/* Flow strip -------------------------------------------------------------- */
.ss-step{display:inline-flex;align-items:center;gap:5px;font-size:11px;color:var(--ss-muted);
  background:var(--ss-surface);border-radius:7px;padding:3px 8px;margin:2px 4px 2px 0}
.ss-step b{color:var(--solid-fg)}
/* Source / reference cards ----------------------------------------------- */
.ss-src{border:1px solid var(--ss-border);border-radius:9px;padding:10px 12px;margin:8px 0 0}
.ss-src.used{border-color:var(--hot-border);border-width:2px;background:var(--hot-bg)}
.ss-src-top{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.ss-usedtag{font-size:10px;font-weight:700;color:var(--hot-border);
  background:var(--hot-bg);border:1px solid var(--hot-border);border-radius:6px;padding:1px 6px;margin-left:6px}
.ss-corrtag{font-size:10px;font-weight:700;color:var(--solid-fg);
  background:var(--solid-bg);border:1px solid var(--solid-fg);border-radius:6px;padding:1px 6px;margin-left:6px}
.ss-src-id{font-family:var(--ss-mono);font-weight:600;font-size:13px}
.ss-src-title{font-weight:600;font-size:13px}
.ss-src-meta{font-size:12px;color:var(--ss-hint);margin-top:3px}
.ss-src-body{font-size:12px;color:var(--ss-muted);margin-top:5px}
.ss-srclabel{font-size:11px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--ss-hint);margin:14px 0 0}
/* Suggestion bits --------------------------------------------------------- */
.ss-badge{display:inline-flex;align-items:center;gap:7px;font-size:14px;font-weight:700;padding:6px 13px;border-radius:8px}
.ss-score{font-size:22px;font-weight:700}
.ss-score-l{font-size:10px;color:var(--ss-hint)}
.ss-callout{border-radius:9px;padding:11px 14px;margin-top:10px;font-weight:600;font-size:13px;
  background:var(--esc-bg);color:var(--esc-fg)}
.ss-q{background:var(--verify-bg);color:var(--verify-fg);border-radius:9px;padding:9px 12px;margin-top:10px;font-size:13px}
.ss-reply{font-size:14px;background:var(--ss-surface);border-radius:9px;padding:12px 14px;margin-top:8px;white-space:pre-wrap}
.ss-learn{border-left:3px solid var(--info-fg);padding:4px 0 4px 9px;margin-top:7px}
.ss-meta{font-size:12px;color:var(--ss-hint)}
</style>
"""


def _esc(s) -> str:
    """HTML-escape a value for safe injection into our inline markup."""
    return html.escape(str(s if s is not None else ""))


def _chip(label: str, kind: str = "neutral") -> str:
    """A small inline 'chip' (tag). `kind` tints citations / stale / ok / bad / warn."""
    return f"<span class='ss-chip {kind}'>{_esc(label)}</span>"


def _cached_resources():
    """Build the @st.cache_resource / @st.cache_data wrappers ONCE per session.

    Defined inside SECTION 2 (called from main) so importing this module for tests
    never triggers Streamlit caching machinery or the slow index build.
    """
    import streamlit as st

    @st.cache_resource(show_spinner="Building the embedding index (first run only)…")
    def cached_index():
        from src.retrieve import get_index

        return get_index()

    @st.cache_data(show_spinner=False)
    def cached_tickets():
        from src.ingest import load_tickets

        # Plain list of dicts: cheap to cache and all the inbox builder needs.
        df = load_tickets()
        cols = ["ticket_id", "merchant_id", "merchant_tier", "sales_channel",
                "conversation_text", "resolution_category", "opened_at"]
        df = df[cols].copy()
        df["opened_at"] = df["opened_at"].astype(str)  # JSON/cache-friendly
        return df.to_dict("records")

    @st.cache_data(show_spinner=False)
    def cached_examples():
        return load_eval_examples()

    return cached_index, cached_tickets, cached_examples


# --------------------------------------------------------------------------- #
# Pane 1 — INBOX (left). A clickable queue of incoming tickets.
# --------------------------------------------------------------------------- #
def _render_inbox(st, inbox: list[dict], cached_index) -> None:
    """Render the inbox rows. Selecting a row runs handle_ticket() and stashes the
    result in session_state so the center + right panes re-render against it."""
    st.markdown("<div class='ss-srclabel' style='margin-top:0'>Inbox · tickets as they arrive</div>",
                unsafe_allow_html=True)
    st.caption("Real merchants (top of corpus) + the 5 baseline bad-suggestion cases.")

    selected_key = st.session_state.get("selected_key")
    # Map analyzed results back to inbox keys so we can show a band dot once analyzed.
    bands = st.session_state.get("inbox_bands", {})

    for item in inbox:
        key = item["key"]
        on = " on" if key == selected_key else ""
        band = bands.get(key)
        # The colored dot only appears once a row has been analyzed (band known).
        dot = (f"<span class='ss-dot' style='background:var(--{band_style(band)['var']}-fg)'></span>"
               if band else "<span class='ss-dot' style='background:var(--ss-border)'></span>")
        cat_tag = (f"<span class='ss-mintag'>{_esc(fmt_cat(st.session_state.get('inbox_cats', {}).get(key)))}</span>"
                   if st.session_state.get("inbox_cats", {}).get(key) else "")
        ex_tag = "<span class='ss-mintag'>baseline test</span>" if item["is_example"] else ""

        st.markdown(
            f"<div class='ss-inbox-row{on}'>"
            f"<div class='ss-inbox-r1'><span class='ss-inbox-m'>{_esc(item['merchant'])}</span>"
            f"<span class='ss-inbox-age'>{_esc(item.get('ticket_id',''))}</span></div>"
            f"<div class='ss-inbox-r2'>{_esc(first_line(item['ticket_text']))}</div>"
            f"<div class='ss-inbox-r3'>{dot}"
            f"<span class='ss-mintag'>{_esc(item.get('tier') or '?')}</span>{cat_tag}{ex_tag}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )
        # A real button overlays the visual row to do the actual selecting/analysis.
        st.markdown("<div class='ss-rowbtn'>", unsafe_allow_html=True)
        if st.button("Open ticket", key=f"open_{key}", use_container_width=True):
            _analyze_inbox_item(st, item, cached_index)
        st.markdown("</div>", unsafe_allow_html=True)


def _analyze_inbox_item(st, item: dict, cached_index) -> None:
    """Run the pipeline for a selected inbox item and persist the result for re-render."""
    from src.pipeline import handle_ticket

    with st.spinner("Reading verbatim, categorizing, searching history + KB + past tickets…"):
        result = handle_ticket(
            item["ticket_text"],
            merchant_tier=item.get("tier"),
            merchant_name=item.get("merchant"),
            sales_channel=item.get("channel"),
            merchant_id=item.get("merchant_id"),
            llm=get_llm(),
            index=cached_index(),
        )
    st.session_state["selected_key"] = item["key"]
    st.session_state["last_result"] = result
    st.session_state["last_item"] = item
    st.session_state["last_ticket_id"] = item.get("ticket_id")
    st.session_state["hot_cite"] = None
    st.session_state["show_edit_box"] = False
    # Record band/category per row so the inbox can show a dot + category after analysis.
    st.session_state.setdefault("inbox_bands", {})[item["key"]] = result.get("band")
    st.session_state.setdefault("inbox_cats", {})[item["key"]] = result.get("category")
    st.rerun()


# --------------------------------------------------------------------------- #
# Pane 2 (top) — SUGGESTION. The trust verdict + draft (or escalation).
# --------------------------------------------------------------------------- #
def _render_suggestion(st, item: dict, result: dict) -> None:
    band = result.get("band", "ESCALATE")
    style = band_style(band)

    # Header: merchant · tier · channel.
    st.markdown(
        f"<div class='ss-meta'>{_esc(item.get('merchant'))} · {_esc(result.get('merchant_tier') or item.get('tier') or '?')}"
        f" · {_esc(item.get('channel') or 'any channel')}</div>",
        unsafe_allow_html=True,
    )
    st.markdown(f"**{_esc(first_line(item['ticket_text']))}**")
    if (item["ticket_text"] or "").strip() != first_line(item["ticket_text"]):
        st.caption(item["ticket_text"])

    # For example rows: a collapsible "what the old tool said".
    if item.get("is_example") and item.get("old"):
        with st.expander("▸ what the old tool said (the baseline this replaces)"):
            st.error(item["old"])
            st.caption(f"Why it was bad: {item.get('why', '')}")

    # Flow strip — the verbatim/categorize/search promise, satisfied.
    st.markdown(
        "<div style='margin:6px 0 4px'>"
        "<span class='ss-step'>read verbatim <b>✓</b></span>"
        f"<span class='ss-step'>categorized: {_esc(fmt_cat(result.get('category')))} <b>✓</b></span>"
        "<span class='ss-step'>searched merchant history + KB + past tickets <b>✓</b></span>"
        "</div>",
        unsafe_allow_html=True,
    )

    # The loud verdict: band badge + category + confidence_score/100 + accuracy.
    acc = result.get("accuracy")
    acc_html = ""
    if acc:
        acc_html = (f"<span class='ss-chip'>measured accuracy {acc.get('accuracy', 0):.0%} "
                    f"(n={acc.get('n')})</span>")
    st.markdown(
        "<div style='display:flex;align-items:center;gap:11px;flex-wrap:wrap;margin-top:4px'>"
        f"<span class='ss-badge' style='background:var(--{style['var']}-bg);color:var(--{style['var']}-fg)'>"
        f"<span class='ss-dot' style='background:currentColor'></span>{style['label']}</span>"
        f"<span style='font-weight:600'>{_esc(fmt_cat(result.get('category')))}</span>"
        f"<span style='margin-left:auto;text-align:right'>"
        f"<span class='ss-score' style='color:var(--{style['var']}-fg)'>{result.get('confidence_score', 0)}</span>"
        f"<span class='ss-score-l'> / 100 confidence</span></span>"
        "</div>"
        + (f"<div style='margin-top:6px'>{acc_html}</div>" if acc_html else ""),
        unsafe_allow_html=True,
    )

    # Corroboration (cross-reference) — of the sources the draft CITED, how many OTHER
    # retrieved sources independently confirm the same claim. The more, the better; a
    # single-source claim already caps the band at VERIFY upstream — here we just show it.
    badge = corroboration_badge(result.get("corroboration", {}))
    if badge:
        st.markdown(
            f"<div style='margin-top:8px'>{_chip(badge['text'], badge['kind'])}</div>",
            unsafe_allow_html=True,
        )
        caption = corroboration_caption(result.get("corroboration", {}))
        if caption:
            st.caption(caption)

    # Threshold flags (magnitude rules: large $ / top-50 recon) — loud warning chips.
    flags = result.get("threshold_flags", []) or []
    if flags:
        st.markdown(
            "".join(_chip(f"⚠ {f.get('rule', '')}", "warn") for f in flags),
            unsafe_allow_html=True,
        )
        for f in flags:
            st.caption(f"⚠ {f.get('detail', '')}")

    # The draft OR the escalation checklist.
    if result.get("mode") == "draft" and not result.get("body_withheld"):
        _render_draft(st, result)
    else:
        _render_escalation(st, result)

    # The AI's clarifying question (asked instead of assuming) — only when present.
    clarify = result.get("clarify_question")
    if clarify:
        st.markdown(
            f"<div class='ss-q'><b>AI asks (no assuming):</b> {_esc(clarify)}</div>",
            unsafe_allow_html=True,
        )

    # Redaction caption (PII-scrub trust note).
    st.caption(redaction_caption(result.get("redaction", {})))

    # "Why this band" — the 30-second audit (reasons + raw signals).
    _render_why_band(st, result)

    # Action buttons (passive, anonymous behavioral signals).
    _render_actions(st, result, st.session_state.get("last_ticket_id"))


def _render_draft(st, result: dict) -> None:
    """The suggested reply + clickable citation chips that highlight references below."""
    # Strip inline [citations] from the prose we DISPLAY (they're shown as chips); the
    # raw body with citations is preserved in result['draft_body'] for the edit signal.
    display = re.sub(r"\s*\[[a-z]+:[^\]]+\]", "", result.get("body", "")).strip()
    st.markdown(f"<div class='ss-reply'>{_esc(display)}</div>", unsafe_allow_html=True)

    citations = result.get("citations", []) or []
    if citations:
        st.markdown("<div style='margin-top:8px'><span class='ss-meta'>grounded in</span></div>",
                    unsafe_allow_html=True)
        # One small button per citation; clicking marks that id 'hot' so the matching
        # reference card below gets a highlighted border on the rerun.
        cols = st.columns(len(citations) + 1)
        for i, c in enumerate(citations):
            if cols[i].button(c, key=f"cite_{c}", help="Highlight the source this is grounded in"):
                st.session_state["hot_cite"] = c
                st.rerun()
    # A copyable plain-text version (one-click copy via st.code's built-in button).
    with st.expander("Copy as plain text"):
        st.code(result.get("body", ""), language=None)


def _render_escalation(st, result: dict) -> None:
    """Escalation / refusal: lead with the callout, then the grounded 'what to check'."""
    target = result.get("escalate_target") or "the right team"
    reason = result.get("escalate_reason") or "Not enough grounded context to answer confidently."
    st.markdown(f"<div class='ss-callout'>↗ Escalate to {_esc(target)}</div>", unsafe_allow_html=True)
    st.caption(reason)

    checklist = result.get("whats_to_check", []) or []
    if checklist:
        st.markdown("**What to check in the meantime** (grounded, sourced leads):")
        for item in checklist:
            st.markdown(f"- {item}")
    if result.get("body_withheld"):
        st.caption("⚠️ A drafted reply was generated but WITHHELD — it repeatedly referenced a "
                   "forbidden/nonexistent term. The model is never the last line of defense.")


def _render_why_band(st, result: dict) -> None:
    """The 30-second audit: human-readable reasons + the raw signals that drove the band."""
    signals = result.get("signals", {}) or {}
    reasons = result.get("confidence_reasons", []) or []
    with st.expander("🔎 Why this band? (reasons + signals — the 30-second audit)"):
        for r in reasons:
            st.markdown(f"- {r}")
        c1, c2, c3 = st.columns(3)
        c1.metric("top_sim", f"{signals.get('top_sim', 0):.2f}",
                  help="Cosine of the single best-matching source. Drives grounding strength.")
        c2.metric("mean_sim", f"{signals.get('mean_sim', 0):.2f}",
                  help="Mean similarity of the top-k tickets — breadth of corroboration.")
        c3.metric("agreement", f"{signals.get('agreement', 0):.0%}",
                  help="Fraction of retrieved tickets that share the chosen category.")
        st.caption("Bands derive from these signals, never from the model's self-reported confidence:")
        st.json(signals, expanded=False)


def _render_actions(st, result: dict, ticket_id) -> None:
    """Workflow actions that double as PASSIVE, anonymous signals (no ratings, no stars)."""
    from src import feedback

    st.markdown("---")
    is_draft = result.get("mode") == "draft" and not result.get("body_withheld")
    c1, c2, c3 = st.columns(3)

    if c1.button("Accept & send", use_container_width=True, type="primary", disabled=not is_draft,
                 help="You're sending it roughly as-is."):
        feedback.log_interaction(result=result, action="used_draft", ticket_id=ticket_id)
        st.toast("Sent · signal logged: used_draft", icon="📋")

    if c2.button("Edit first", use_container_width=True, disabled=not is_draft,
                 help="Useful but imperfect — paste your final text and we learn from the diff."):
        st.session_state["show_edit_box"] = True

    if c3.button("Elevate", use_container_width=True,
                 help="We couldn't help enough — this flags a weak category / stale KB."):
        feedback.log_interaction(result=result, action="escalated", ticket_id=ticket_id)
        st.toast("Signal logged: escalated", icon="⤴️")

    if st.session_state.get("show_edit_box"):
        with st.form("edit_form", clear_on_submit=False):
            final_text = st.text_area("Your final reply (what you actually sent):",
                                      value=result.get("draft_body", ""), height=160)
            if st.form_submit_button("Save my edit"):
                feedback.log_interaction(result=result, action="edited_then_sent",
                                         final_text=final_text, ticket_id=ticket_id)
                st.session_state["show_edit_box"] = False
                st.toast("Signal logged: edited_then_sent (+ edit-distance)", icon="✏️")

    st.caption("Accept / Edit / Elevate are the only feedback signal — passive, anonymous, "
               "no ratings, no stars, no per-rep tracking.")


# --------------------------------------------------------------------------- #
# Pane 2 (bottom) — REFERENCES. Exactly what the suggestion was built from.
# --------------------------------------------------------------------------- #
def _src_card(*, card_id: str, title_html: str, meta_html: str, body: str,
              used: bool, hot: bool, corroborates: bool = False, corr_score=None) -> str:
    """One reference card. `used` => cited (highlighted border + 'used' tag); `hot` =>
    the user just clicked its citation chip (extra-strong highlight). `corroborates` =>
    this source independently confirms a cited claim ('✓ corroborates' tag). A cited
    source is provenance; a corroborating one is confirmation — so if a source is BOTH,
    the cited ('used') tag wins and we suppress the corroborates tag."""
    cls = "ss-src used" if (used or hot) else "ss-src"
    style = " style='outline:2px solid var(--hot-border);outline-offset:1px'" if hot else ""
    tag = "<span class='ss-usedtag'>used in this answer</span>" if used else ""
    if corroborates and not used:
        sfx = f" {fmt_pct(corr_score)}" if corr_score is not None else ""
        tag = f"<span class='ss-corrtag'>✓ corroborates{sfx}</span>"
    body_html = f"<div class='ss-src-body'>{_esc(body)}</div>" if body else ""
    return (
        f"<div class='{cls}' id='src-{_esc(card_id)}'{style}>"
        f"<div class='ss-src-top'><span>{title_html}{tag}</span>{meta_html}</div>"
        f"{body_html}</div>"
    )


def _render_references(st, result: dict) -> None:
    """Reference cards: senior-rep notes, KB, similar past tickets, and this merchant's
    own history. Anything whose id is in citations gets a highlighted 'used' border."""
    st.markdown("<div class='ss-srclabel' style='margin-top:0'>References · exactly what the suggestion was built from</div>",
                unsafe_allow_html=True)

    cited = used_ids(result)
    # id -> score for sources that independently CONFIRM a cited claim (cross-reference).
    corr = corroboration_ids(result.get("corroboration", {}))
    hot = st.session_state.get("hot_cite")
    cards: list[str] = []

    # 1) Senior-rep notes (authoritative — surfaced first). id form: note:<id>.
    notes = result.get("senior_notes", []) or []
    if notes:
        cards.append("<div class='ss-srclabel'>Senior-rep notes (authoritative)</div>")
        for n in notes:
            cid = f"note:{n['id']}"
            cards.append(_src_card(
                card_id=cid,
                title_html=f"<span class='ss-src-id'>{_esc(n['id'])}</span> "
                           f"<span class='ss-chip'>senior-rep note</span>",
                meta_html=f"<span class='ss-chip'>{_esc(fmt_cat(n.get('category')))}</span>",
                body=n.get("note", ""),
                used=n.get("used") or cid in cited,
                hot=(hot == cid),
                corroborates=cid in corr, corr_score=corr.get(cid),
            ))

    sources = result.get("sources", {}) or {}

    # 2) Knowledge base. id form: kb:<id>.
    kb = sources.get("kb", []) or []
    if kb:
        cards.append("<div class='ss-srclabel'>Knowledge base</div>")
        for k in kb:
            cid = f"kb:{k.get('id')}"
            meta = _chip(fmt_pct(k.get("score")))
            meta += _chip(f"updated {k.get('last_updated') or '?'}")
            if k.get("stale"):
                meta += _chip("⚠️ STALE — verify", "stale")
            excerpt = (k.get("excerpt") or "").strip()
            cards.append(_src_card(
                card_id=cid,
                title_html=f"<span class='ss-src-title'>{_esc(k.get('title', ''))}</span> "
                           f"<span class='ss-src-id'>{_esc(k.get('id'))}</span>",
                meta_html=meta,
                body=excerpt[:300] + ("…" if len(excerpt) > 300 else ""),
                used=cid in cited,
                hot=(hot == cid),
                corroborates=cid in corr, corr_score=corr.get(cid),
            ))

    # 3) Similar past tickets (global corpus). id form: ticket:<id>.
    tickets = sources.get("tickets", []) or []
    if tickets:
        cards.append("<div class='ss-srclabel'>Similar past tickets</div>")
        for t in tickets:
            cid = f"ticket:{t.get('id')}"
            meta = _chip(fmt_pct(t.get("score")))
            meta += _chip(fmt_cat(t.get("category")))
            meta += _chip(f"tier {t.get('tier') or '?'}")
            if t.get("escalated"):
                meta += _chip("was escalated", "stale")
            res = (t.get("resolution") or "").strip()
            cards.append(_src_card(
                card_id=cid,
                title_html=f"<span class='ss-src-id'>{_esc(t.get('id'))}</span>",
                meta_html=meta,
                body=("Resolved by: " + res[:240] + ("…" if len(res) > 240 else "")) if res else "",
                used=cid in cited,
                hot=(hot == cid),
                corroborates=cid in corr, corr_score=corr.get(cid),
            ))

    # 4) THIS merchant's own history. id form: mem:<id>.
    own = result.get("merchant_history", []) or []
    if own:
        cards.append("<div class='ss-srclabel'>This merchant's own history</div>")
        for m in own:
            cid = f"mem:{m.get('id')}"
            meta = _chip(fmt_pct(m.get("score")))
            meta += _chip(fmt_cat(m.get("category")))
            meta += _chip(f"tier {m.get('tier') or '?'}")
            res = (m.get("resolution") or "").strip()
            cards.append(_src_card(
                card_id=cid,
                title_html=f"<span class='ss-src-id'>{_esc(m.get('id'))}</span> "
                           f"<span class='ss-chip'>this merchant's own history</span>",
                meta_html=meta,
                body=("Resolved by: " + res) if res else "",
                used=cid in cited,
                hot=(hot == cid),
                corroborates=cid in corr, corr_score=corr.get(cid),
            ))

    if not cards:
        st.caption("No sources retrieved. With nothing to ground on, the confidence layer is "
                   "responsible for refusing.")
        return
    st.markdown("".join(cards), unsafe_allow_html=True)


# --------------------------------------------------------------------------- #
# Pane 3 — MERCHANT MEMORY (right). The single source of truth for the account.
# --------------------------------------------------------------------------- #
def _render_merchant(st, item: dict, result: dict) -> None:
    st.markdown("<div class='ss-srclabel' style='margin-top:0'>Merchant memory · single source of truth</div>",
                unsafe_allow_html=True)

    mem = result.get("merchant_memory")
    if not mem:
        # Pasted / example ticket — no account in the corpus.
        st.markdown(f"**{_esc(item.get('merchant'))}**")
        st.caption(f"{_esc(result.get('merchant_tier') or item.get('tier') or '?')} tier")
        st.info("No account history (paste / example ticket). Live connector/config status "
                "would come from a ShopStream API in production.")
        chans = item.get("channel")
        if chans:
            st.markdown("<div class='ss-meta'>integration</div>" + _chip(chans),
                        unsafe_allow_html=True)
        return

    st.markdown(f"**{_esc(item.get('merchant'))}**")
    st.caption(f"{_esc(mem.get('tier'))} tier · {_esc(mem.get('merchant_id'))}")

    # Integration channels (chips).
    chans = mem.get("channels", []) or []
    if chans:
        st.markdown("<div class='ss-meta'>integration (channels live)</div>"
                    + "".join(_chip(c) for c in chans), unsafe_allow_html=True)
    st.markdown("<div style='margin-top:8px'>" + _chip(f"{mem.get('n_tickets', 0)} past tickets")
                + "</div>", unsafe_allow_html=True)

    # "↳ queried their own history" — the merchant_history similarity hits.
    own = result.get("merchant_history", []) or []
    if own:
        st.markdown("<div class='ss-srclabel' style='color:var(--solid-fg)'>↳ queried this merchant's own history</div>",
                    unsafe_allow_html=True)
        for o in own:
            st.markdown(
                f"<div style='font-size:12px;margin-top:6px'>"
                f"<span style='font-family:var(--ss-mono)'>{_esc(o.get('id'))}</span> "
                f"{_chip(fmt_pct(o.get('score')))}"
                f"<div style='color:var(--ss-muted);margin-top:2px'>{_esc((o.get('resolution') or '').strip())}</div></div>",
                unsafe_allow_html=True,
            )

    # Recent history (their last few tickets).
    history = mem.get("history", []) or []
    if history:
        st.markdown("<div class='ss-srclabel'>recent history</div>", unsafe_allow_html=True)
        for h in history:
            st.markdown(
                f"<div style='font-size:12px;margin-top:6px'>"
                f"<span style='color:var(--ss-hint)'>{_esc(h.get('date'))}</span> · "
                f"{_esc(fmt_cat(h.get('category')))}"
                f"<div style='color:var(--ss-muted)'>{_esc((h.get('resolution') or '').strip())}</div></div>",
                unsafe_allow_html=True,
            )

    # Learnings (tagged, short).
    learnings = mem.get("learnings", []) or []
    if learnings:
        st.markdown("<div class='ss-srclabel'>learnings on file (tagged, short)</div>",
                    unsafe_allow_html=True)
        for l in learnings:
            st.markdown(
                f"<div class='ss-learn'>"
                f"<span class='ss-chip cite'>{_esc(fmt_cat(l.get('tag')))}</span>"
                f"<div style='font-size:12px;color:var(--ss-muted);margin-top:3px'>{_esc((l.get('note') or '').strip())}</div></div>",
                unsafe_allow_html=True,
            )

    if mem.get("integration_note"):
        st.caption(mem["integration_note"])


# --------------------------------------------------------------------------- #
# Free-text "paste a ticket" entry (merchant_id blank).
# --------------------------------------------------------------------------- #
def _render_paste_box(st, cached_index) -> None:
    """A free-text area + Analyze for an arbitrary pasted ticket (no merchant account)."""
    with st.expander("✚ Paste an arbitrary ticket"):
        text = st.text_area("Merchant message / conversation", key="paste_text", height=120,
                            placeholder="Paste the merchant's message here…")
        c1, c2 = st.columns(2)
        tier_opts = ["(unknown)"] + list(config.KNOWN_TIERS)
        tier = c1.selectbox("Tier", tier_opts, key="paste_tier")
        chan_opts = ["(any)"] + _sales_channels()
        channel = c2.selectbox("Sales channel", chan_opts, key="paste_channel")
        if st.button("Analyze pasted ticket", use_container_width=True):
            txt = (text or "").strip()
            if not txt:
                st.warning("Paste a ticket first.")
                return
            item = {
                "key": "paste", "is_example": False, "merchant": "Pasted ticket",
                "merchant_id": None,
                "tier": None if tier == "(unknown)" else tier,
                "channel": None if channel == "(any)" else channel,
                "ticket_id": None, "ticket_text": txt,
                "old": None, "why": None,
            }
            _analyze_inbox_item(st, item, cached_index)


def _sales_channels() -> list[str]:
    """Valid sales channels for the paste-box selector (from glossary.json)."""
    try:
        with open(config.GLOSSARY_PATH, encoding="utf-8") as f:
            chans = json.load(f).get("sales_channels")
        if chans:
            return list(chans)
    except Exception:
        pass
    return ["D2C", "Amazon", "Walmart", "Target+", "Wholesale"]


# --------------------------------------------------------------------------- #
# Assistant tab — composes the 3 panes.
# --------------------------------------------------------------------------- #
def _assistant_tab(st, cached_index, cached_tickets, cached_examples) -> None:
    inbox = build_inbox(cached_tickets(), cached_examples())

    left, center, right = st.columns([1.1, 2.2, 1.2])

    with left:
        _render_inbox(st, inbox, cached_index)
        _render_paste_box(st, cached_index)

    result = st.session_state.get("last_result")
    item = st.session_state.get("last_item")

    with center:
        if result and item:
            with st.container(border=True):
                _render_suggestion(st, item, result)
            with st.container(border=True):
                _render_references(st, result)
        else:
            st.info("Select a ticket from the inbox on the left. You'll get a confidence "
                    "verdict, a grounded draft (or an escalation with a checklist), the exact "
                    "sources behind it, and the merchant's account memory.")

    with right:
        with st.container(border=True):
            if result and item:
                _render_merchant(st, item, result)
            else:
                st.markdown("<div class='ss-srclabel' style='margin-top:0'>Merchant memory · single source of truth</div>",
                            unsafe_allow_html=True)
                st.caption("Select a ticket to load the merchant's account memory.")


# --------------------------------------------------------------------------- #
# Eval tab — old vs. this on the 5 baseline bad-suggestion cases.
# --------------------------------------------------------------------------- #
def _eval_tab(st, cached_index, cached_examples) -> None:
    st.subheader("Baseline: old tool vs. this tool")
    st.caption("The 5 real bad-suggestion cases the previous tool failed on. We run each "
               "through the full pipeline and show, side by side, what changed.")

    if not st.button("Run the 5 baseline examples", type="primary"):
        return

    examples = cached_examples()
    index = cached_index()
    llm = get_llm()

    runs = []
    with st.spinner("Running the 5 examples through the pipeline…"):
        for ex in examples:
            runs.append((ex, run_eval_example(ex, llm=llm, index=index)))

    n_pass = sum(1 for _, r in runs if r["passed"])
    (st.success if n_pass == len(runs) else st.warning)(f"**{n_pass}/{len(runs)} examples pass** all checks.")

    for ex, run in runs:
        result = run["result"]
        st.markdown("---")
        st.markdown(f"### {ex.get('title', ex['id'])}")
        st.caption(f"{ex.get('merchant', '?')} · {ex.get('tier', '?')} · "
                   f"{', '.join(ex.get('sales_channels', []))}")

        left, right = st.columns(2)
        with left:
            st.markdown("**❌ Old tool**")
            st.error(ex.get("old_tool_answer", ""))
        with right:
            st.markdown("**✅ This tool**")
            style = band_style(result.get("band", "ESCALATE"))
            st.markdown(f"{style['emoji']} **{style['label']}** · `{result.get('category', '—')}` · "
                        f"{result.get('confidence_score', 0)}/100")
            if result.get("mode") == "draft" and not result.get("body_withheld"):
                st.code(result.get("body", ""), language=None)
                if result.get("citations"):
                    st.markdown("".join(_chip(c, "cite") for c in result["citations"]),
                                unsafe_allow_html=True)
            else:
                tgt = result.get("escalate_target") or "the right team"
                st.warning(f"⤴️ Escalates to **{tgt}**")
                for it in (result.get("whats_to_check") or [])[:4]:
                    st.markdown(f"- {it}")

        cols = st.columns(len(run["checks"]))
        for col, (name, ok) in zip(cols, run["checks"].items()):
            col.markdown(_chip(("✅ " if ok else "❌ ") + name, "ok" if ok else "bad"),
                         unsafe_allow_html=True)
        st.markdown("**✅ Example passes**" if run["passed"] else "**❌ Example fails**")
        st.caption(f"Why the old answer was bad: {ex.get('why_bad', '')}")


def main() -> None:
    """Compose the cockpit. All Streamlit state/rendering is reached only from here."""
    import streamlit as st

    st.set_page_config(page_title="ShopStream CX Assistant", page_icon="🛟", layout="wide")
    st.markdown(_CSS, unsafe_allow_html=True)
    cached_index, cached_tickets, cached_examples = _cached_resources()

    # Header (compact, like demo.html): title + the flow line.
    head_l, head_r = st.columns([2, 3])
    with head_l:
        st.markdown("### 🛟 ShopStream CX Assistant")
        st.caption("merchant support cockpit · synthetic data · a trust engine, not an answer engine")
    with head_r:
        st.caption("**Flow:** ticket in → read verbatim → categorize → search merchant history + "
                   "KB + past tickets → suggest → accept / elevate")

    # Backend banner: live Claude vs. the offline grounded stub.
    mode = llm_mode()
    (st.info if mode["live"] else st.warning)(mode["label"])

    tab_assistant, tab_eval = st.tabs(["Assistant", "Eval"])
    with tab_assistant:
        _assistant_tab(st, cached_index, cached_tickets, cached_examples)
    with tab_eval:
        _eval_tab(st, cached_index, cached_examples)


# --------------------------------------------------------------------------- #
# `streamlit run` executes this file as "__main__"; the smoke test imports it
# WITHOUT running main(), so the slow index build / st.* calls never fire on import.
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    main()
