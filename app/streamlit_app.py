"""
ShopStream CX Assistant — Streamlit presentation layer.

This is the ONLY hand-built file in the UI. All the real logic (classify -> retrieve ->
redact -> generate -> guard -> confidence) lives in src/ and is already tested; here we
only *render* the result dict that src.pipeline.handle_ticket() returns.

Guiding principle (read this before editing anything): this is a TRUST engine, not an
answer engine. Every design choice below exists to make grounding, citations, confidence
and refusal feel effortless to a skeptical, time-pressured rep — and to feel like HELP,
not surveillance. Concretely that means:
  - the confidence band (SOLID/VERIFY/ESCALATE) is the loudest thing on screen;
  - a 30-second "why this band" audit is one click away (reasons + raw signals);
  - every source is shown with its real id + similarity + staleness — evidence, not vibes;
  - a refusal (ESCALATE) is presented as a useful "here's what to check", never a dead end;
  - the only feedback we collect is BEHAVIORAL (copy / edit / escalate) — no ratings, no
    stars, no per-rep tracking. The buttons are normal workflow, not a survey.

Maintainer note (a non-engineer owns this file): the functions in the first section have
NO Streamlit calls on purpose, so they can be imported and unit-/smoke-tested headlessly.
Everything that touches `st.*` lives under main() at the bottom.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# --------------------------------------------------------------------------- #
# Make `src` importable whether Streamlit is launched from the repo root or not,
# and load a local .env (the .env.example documents that the app reads it) so a
# user who fills in ANTHROPIC_API_KEY gets live drafts without extra setup.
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
# (success/warning/error), keeping color semantics consistent everywhere.
BAND_STYLE = {
    "SOLID": {"emoji": "🟢", "label": "SOLID", "box": "success",
              "blurb": "Strong, agreeing, in-scope grounding — safe to send after a glance."},
    "VERIFY": {"emoji": "🟡", "label": "VERIFY", "box": "warning",
               "blurb": "Plausible but check it against the sources before sending."},
    "ESCALATE": {"emoji": "🔴", "label": "ESCALATE", "box": "error",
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
    grounded-sounding reply. By construction it never emits a forbidden term, so it
    exercises the real grounding/citation/escalation paths honestly — the offline demo
    behaves like the tested contract, not a mock that papers over it.
    """

    # First [kb:...] or [ticket:...] id the pipeline embedded in the user prompt.
    _CITE_RE = re.compile(r"\[(kb|ticket):([^\]]+)\]")

    def generate(self, *, system: str, user: str, max_tokens: int = 1024) -> str:
        m = self._CITE_RE.search(user)
        cite = f"{m.group(1)}:{m.group(2)}" if m else "field:merchant_tier"
        body = (
            "Based on the similar past tickets and KB article provided, here is a grounded "
            f"next step for the merchant. [{cite}]"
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
        return {"live": True, "label": f"🔌 Live drafts ({model})"}
    return {
        "live": False,
        "label": "📴 Offline demo mode — set ANTHROPIC_API_KEY for live drafts",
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


def sales_channels() -> list[str]:
    """The valid sales channels for the optional selector.

    Sourced from glossary.json (the single source of truth) — config.py doesn't expose
    them. Degrades to a sensible default if the glossary can't be read.
    """
    try:
        with open(config.GLOSSARY_PATH, encoding="utf-8") as f:
            chans = json.load(f).get("sales_channels")
        if chans:
            return list(chans)
    except Exception:
        pass
    return ["D2C", "Amazon", "Walmart", "Target+", "Wholesale"]


def fmt_score(score) -> str:
    """Format a cosine similarity for the UI: a percentage plus the raw 2dp value."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "—"
    return f"{s:.0%} ({s:.2f})"


def redaction_caption(redaction: dict) -> str:
    """One-line PII-scrub note for the trust story (handles the zero case explicitly)."""
    count = (redaction or {}).get("count", 0)
    if not count:
        return "🔒 No PII detected in this text — nothing needed scrubbing before the API call."
    summary = (redaction or {}).get("summary", {}) or {}
    breakdown = ", ".join(f"{n}× {t}" for t, n in summary.items()) if summary else ""
    noun = "item" if count == 1 else "items"
    tail = f" ({breakdown})" if breakdown else ""
    return f"🔒 Scrubbed {count} PII {noun}{tail} before the API call."


# =========================================================================== #
# SECTION 2 — Streamlit UI. Everything below may use st.*; it only runs under main().
# =========================================================================== #
def _cached_resources():
    """Build the @st.cache_resource / @st.cache_data wrappers ONCE per session.

    Defined inside main() scope (called from main) so importing this module for tests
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

        # Return a plain list of dicts: cheap to cache and all the selector needs.
        df = load_tickets()
        cols = ["ticket_id", "merchant_tier", "sales_channel", "conversation_text",
                "resolution_category"]
        return df[cols].to_dict("records")

    @st.cache_data(show_spinner=False)
    def cached_examples():
        return load_eval_examples()

    return cached_index, cached_tickets, cached_examples


def _chip(label: str, *, kind: str = "neutral") -> str:
    """Render a small inline 'chip' (tag) via HTML, since st.badge isn't on all versions.

    `kind` tints citations vs. stale warnings vs. neutral metadata.
    """
    palette = {
        "neutral": ("rgba(127,127,127,.14)", "inherit", "rgba(127,127,127,.35)"),
        "cite": ("rgba(56,132,255,.16)", "#2f6fed", "rgba(56,132,255,.40)"),
        "stale": ("rgba(240,173,78,.20)", "#9a6700", "rgba(240,173,78,.55)"),
        "ok": ("rgba(46,160,67,.16)", "#1a7f37", "rgba(46,160,67,.40)"),
        "bad": ("rgba(218,54,51,.16)", "#b3261e", "rgba(218,54,51,.40)"),
    }
    bg, fg, border = palette.get(kind, palette["neutral"])
    return (
        f"<span style='display:inline-block;padding:2px 9px;margin:2px 4px 2px 0;"
        f"border-radius:999px;font-size:0.78rem;font-weight:600;background:{bg};"
        f"color:{fg};border:1px solid {border};white-space:nowrap'>{label}</span>"
    )


def _render_band_header(st, result: dict) -> None:
    """The single loudest element: the confidence badge + category + classifier margin."""
    band = result.get("band", "ESCALATE")
    style = band_style(band)
    margin = float(result.get("classification", {}).get("margin", 0.0))
    category = result.get("category", "—")

    box = getattr(st, style["box"])  # st.success / st.warning / st.error -> colored container
    with box(""):
        st.markdown(
            f"<div style='font-size:1.9rem;font-weight:800;line-height:1.1'>"
            f"{style['emoji']} {style['label']}</div>"
            f"<div style='margin-top:.35rem;font-size:1.02rem'>"
            f"<code>{category}</code> · margin {margin:.2f}</div>"
            f"<div style='margin-top:.25rem;opacity:.85'>{style['blurb']}</div>",
            unsafe_allow_html=True,
        )


def _render_why_band(st, result: dict) -> None:
    """The 30-second audit: human-readable reasons + the raw signals that drove the band."""
    signals = result.get("signals", {}) or {}
    reasons = result.get("confidence_reasons", []) or []
    with st.expander("🔎 Why this band? (reasons + signals — the 30-second audit)"):
        if reasons:
            st.markdown("**Reasons**")
            for r in reasons:
                st.markdown(f"- {r}")
        # The headline signals the team lead scans first; the rest are in the table below.
        c1, c2, c3 = st.columns(3)
        c1.metric("top_sim", f"{signals.get('top_sim', 0):.2f}",
                  help="Cosine of the single best-matching source. Drives grounding strength.")
        c2.metric("mean_sim", f"{signals.get('mean_sim', 0):.2f}",
                  help="Mean similarity of the top-k tickets — breadth of corroboration.")
        c3.metric("agreement", f"{signals.get('agreement', 0):.0%}",
                  help="Fraction of retrieved tickets that share the chosen category.")
        st.caption("Full signal vector (bands derive from these signals, never from the "
                   "model's self-reported confidence):")
        st.json(signals, expanded=False)


def _render_citations(st, citations: list[str]) -> None:
    """Citation chips from result['citations'] — the inline grounding for the draft."""
    if not citations:
        return
    chips = "".join(_chip(c, kind="cite") for c in citations)
    st.markdown("**Citations** " + chips, unsafe_allow_html=True)


def _render_draft_or_checklist(st, result: dict) -> None:
    """The draft (copyable) OR, for an escalation, the 'what to check' list + callout."""
    if result.get("mode") == "draft" and not result.get("body_withheld"):
        st.markdown("**Suggested reply** — copy/paste, then make it yours:")
        # A code block gives a one-click copy button for free.
        st.code(result.get("body", ""), language=None)
        _render_citations(st, result.get("citations", []))
    else:
        # Escalation / refusal: lead with the callout, then the grounded leads.
        target = result.get("escalate_target") or "the right team"
        reason = result.get("escalate_reason") or "Not enough grounded context to answer confidently."
        st.error(f"**⤴️ Escalate to: {target}**\n\n{reason}")
        checklist = result.get("whats_to_check", []) or []
        if checklist:
            st.markdown("**What to check in the meantime** (grounded, sourced leads):")
            for item in checklist:
                st.markdown(f"- {item}")
        if result.get("body_withheld"):
            st.caption("⚠️ A drafted reply was generated but WITHHELD — it repeatedly "
                       "referenced a forbidden/nonexistent term. The model is never the "
                       "last line of defense.")


def _render_sources(st, sources: dict) -> None:
    """The heart of 'source-grounded > confident-sounding': one card per evidence item."""
    kb = (sources or {}).get("kb", []) or []
    tickets = (sources or {}).get("tickets", []) or []
    n = len(kb) + len(tickets)
    with st.expander(f"📚 Sources used — {n} item(s) (the evidence behind this answer)",
                     expanded=False):
        if not n:
            st.caption("No sources retrieved. With nothing to ground on, the confidence "
                       "layer is responsible for refusing.")
            return

        if kb:
            st.markdown("**Knowledge base**")
            for k in kb:
                stale = bool(k.get("stale"))
                meta = _chip(f"sim {fmt_score(k.get('score'))}")
                meta += _chip(f"updated {k.get('last_updated') or '?'}")
                if stale:
                    meta += _chip("⚠️ STALE — verify", kind="stale")
                st.markdown(
                    f"<div style='padding:.5rem .7rem;margin:.3rem 0;border:1px solid "
                    f"rgba(127,127,127,.25);border-radius:8px'>"
                    f"<code>{k.get('id')}</code> — <strong>{k.get('title','')}</strong>"
                    f"<div style='margin-top:.3rem'>{meta}</div></div>",
                    unsafe_allow_html=True,
                )
                excerpt = (k.get("excerpt") or "").strip()
                if excerpt:
                    st.caption(excerpt[:300] + ("…" if len(excerpt) > 300 else ""))

        if tickets:
            st.markdown("**Similar past tickets**")
            for t in tickets:
                meta = _chip(f"sim {fmt_score(t.get('score'))}")
                meta += _chip(t.get("category") or "—")
                meta += _chip(f"tier {t.get('tier') or '?'}")
                if t.get("escalated"):
                    meta += _chip("was escalated", kind="stale")
                st.markdown(
                    f"<div style='padding:.5rem .7rem;margin:.3rem 0;border:1px solid "
                    f"rgba(127,127,127,.25);border-radius:8px'>"
                    f"<code>{t.get('id')}</code>"
                    f"<div style='margin-top:.3rem'>{meta}</div></div>",
                    unsafe_allow_html=True,
                )
                res = (t.get("resolution") or "").strip()
                if res:
                    st.caption("Resolved by: " + res[:240] + ("…" if len(res) > 240 else ""))


def _render_feedback_buttons(st, result: dict, ticket_id: str | None) -> None:
    """Workflow actions that double as PASSIVE, anonymous signals.

    Framed as normal workflow (copy / edited / escalated) — never ratings or stars. We
    log the behavioral event the rep was going to produce anyway. No rep identity is
    captured (see src/feedback.py).
    """
    from src import feedback

    st.markdown("---")
    st.markdown("**Next step** — pick what you actually did (this is the only feedback we collect):")
    c1, c2, c3 = st.columns(3)

    if c1.button("📋 Used the draft", use_container_width=True,
                 disabled=result.get("mode") != "draft",
                 help="You're sending it roughly as-is."):
        feedback.log_interaction(result=result, action="used_draft", ticket_id=ticket_id)
        st.toast("Logged: used draft", icon="📋")

    if c2.button("✏️ I edited this", use_container_width=True,
                 disabled=result.get("mode") != "draft",
                 help="Useful but imperfect — paste your final text and we learn from the diff."):
        st.session_state["show_edit_box"] = True

    if c3.button("⤴️ Escalated", use_container_width=True,
                 help="We couldn't help enough — this flags a weak category / stale KB."):
        feedback.log_interaction(result=result, action="escalated", ticket_id=ticket_id)
        st.toast("Logged: escalated", icon="⤴️")

    # The edit box only appears after "I edited this" is clicked; submitting logs the diff.
    if st.session_state.get("show_edit_box"):
        with st.form("edit_form", clear_on_submit=False):
            final_text = st.text_area(
                "Your final reply (what you actually sent):",
                value=result.get("draft_body", ""), height=160,
            )
            if st.form_submit_button("Save my edit"):
                feedback.log_interaction(
                    result=result, action="edited_then_sent",
                    final_text=final_text, ticket_id=ticket_id,
                )
                st.session_state["show_edit_box"] = False
                st.toast("Logged: edited then sent", icon="✏️")

    st.caption("Signals are anonymous and behavioral — no ratings, no stars, no per-rep "
               "tracking. We only record copy / edit / escalate.")


def _assistant_tab(st, cached_index, cached_tickets) -> None:
    """The day-to-day rep workflow: paste a ticket -> one-glance trust verdict."""
    tickets = cached_tickets()
    channels = sales_channels()

    st.subheader("Draft a grounded reply")

    # --- Convenience: load a REAL ticket from the corpus to populate the form. -------
    options = ["— none (type your own below) —"] + [
        f"{t['ticket_id']} · {t['resolution_category']} · {t['merchant_tier']}"
        for t in tickets
    ]
    picked = st.selectbox(
        "Load a real ticket (optional)", options, index=0,
        help="Pulls a past ticket from the corpus into the fields below so you can demo fast.",
    )
    if picked != options[0]:
        chosen = tickets[options.index(picked) - 1]
        # Only repopulate when the selection changes, so the rep can edit freely after.
        if st.session_state.get("_loaded_ticket") != chosen["ticket_id"]:
            st.session_state["ticket_text"] = chosen["conversation_text"]
            st.session_state["merchant_tier"] = chosen["merchant_tier"]
            sc = chosen.get("sales_channel")
            st.session_state["sales_channel"] = sc if sc in channels else "(any)"
            st.session_state["_loaded_ticket"] = chosen["ticket_id"]

    # --- Inputs ----------------------------------------------------------------------
    st.text_area("Merchant ticket", key="ticket_text", height=170,
                 placeholder="Paste the merchant's message / conversation here…")
    col_a, col_b, col_c = st.columns([2, 1.3, 1.3])
    merchant_name = col_a.text_input("Merchant name (optional)", key="merchant_name")
    tier_opts = ["(unknown)"] + list(config.KNOWN_TIERS)
    tier = col_b.selectbox("Merchant tier", tier_opts, key="merchant_tier_sel",
                           index=tier_opts.index(st.session_state.get("merchant_tier", "(unknown)"))
                           if st.session_state.get("merchant_tier", "(unknown)") in tier_opts else 0)
    chan_opts = ["(any)"] + list(channels)
    channel = col_c.selectbox("Sales channel (optional)", chan_opts, key="sales_channel_sel",
                              index=chan_opts.index(st.session_state.get("sales_channel", "(any)"))
                              if st.session_state.get("sales_channel", "(any)") in chan_opts else 0)

    analyze = st.button("Analyze ticket", type="primary", use_container_width=True)

    if analyze:
        text = (st.session_state.get("ticket_text") or "").strip()
        if not text:
            st.warning("Paste a ticket (or load one above) first.")
            return
        from src.pipeline import handle_ticket

        merchant_tier = None if tier == "(unknown)" else tier
        sales_channel = None if channel == "(any)" else channel
        with st.spinner("Classifying, retrieving sources, and drafting…"):
            result = handle_ticket(
                text, merchant_tier=merchant_tier, merchant_name=merchant_name or None,
                sales_channel=sales_channel, llm=get_llm(), index=cached_index(),
            )
        # Stash so the feedback buttons (which trigger reruns) keep the same result.
        st.session_state["last_result"] = result
        st.session_state["last_ticket_id"] = st.session_state.get("_loaded_ticket")
        st.session_state["show_edit_box"] = False

    # Render the last analysis (persists across the button-driven reruns).
    result = st.session_state.get("last_result")
    if not result:
        st.info("Paste a ticket and hit **Analyze ticket**. You'll get a confidence verdict, "
                "a grounded draft (or an escalation), and the exact sources behind it.")
        return

    st.markdown("---")
    _render_band_header(st, result)                                  # 1) loud confidence badge
    _render_why_band(st, result)                                     # 2) 30-second audit
    _render_draft_or_checklist(st, result)                           # 3) draft / checklist + cites
    st.caption(redaction_caption(result.get("redaction", {})))       # 4) PII scrub note
    _render_sources(st, result.get("sources", {}))                   # 5) evidence cards
    _render_feedback_buttons(st, result, st.session_state.get("last_ticket_id"))  # 6) passive signals


def _eval_tab(st, cached_index, cached_examples) -> None:
    """Old tool vs. this tool on the 5 known bad-suggestion cases — the trust proof."""
    st.subheader("Baseline: old tool vs. this tool")
    st.caption("The 5 real bad-suggestion cases the previous tool failed on. We run each "
               "through the full pipeline and show, side by side, what changed.")

    if not st.button("Run the 5 baseline examples", type="primary"):
        return

    examples = cached_examples()
    index = cached_index()
    llm = get_llm()

    # Run all examples first so we can show the headline X/5 before the detail cards.
    runs = []
    with st.spinner("Running the 5 examples through the pipeline…"):
        for ex in examples:
            runs.append((ex, run_eval_example(ex, llm=llm, index=index)))

    n_pass = sum(1 for _, r in runs if r["passed"])
    (st.success if n_pass == len(runs) else st.warning)(
        f"**{n_pass}/{len(runs)} examples pass** all checks."
    )

    for ex, run in runs:
        result = run["result"]
        st.markdown("---")
        st.markdown(f"### {ex.get('title', ex['id'])}")
        st.caption(f"{ex.get('merchant','?')} · {ex.get('tier','?')} · "
                   f"{', '.join(ex.get('sales_channels', []))}")

        left, right = st.columns(2)
        with left:
            st.markdown("**❌ Old tool**")
            st.error(ex.get("old_tool_answer", ""))
        with right:
            st.markdown("**✅ This tool**")
            style = band_style(result.get("band", "ESCALATE"))
            st.markdown(f"{style['emoji']} **{style['label']}** · "
                        f"`{result.get('category','—')}`")
            if result.get("mode") == "draft" and not result.get("body_withheld"):
                st.code(result.get("body", ""), language=None)
                if result.get("citations"):
                    st.markdown("".join(_chip(c, kind="cite") for c in result["citations"]),
                                unsafe_allow_html=True)
            else:
                tgt = result.get("escalate_target") or "the right team"
                st.warning(f"⤴️ Escalates to **{tgt}**")
                for item in (result.get("whats_to_check") or [])[:4]:
                    st.markdown(f"- {item}")

        # PASS/FAIL row.
        cols = st.columns(len(run["checks"]))
        for col, (name, ok) in zip(cols, run["checks"].items()):
            col.markdown(_chip(("✅ " if ok else "❌ ") + name, kind="ok" if ok else "bad"),
                         unsafe_allow_html=True)
        st.markdown(("**✅ Example passes**" if run["passed"] else "**❌ Example fails**"))
        st.caption(f"Why the old answer was bad: {ex.get('why_bad','')}")


def main() -> None:
    """Compose the two-tab app. All Streamlit state/rendering is reached only from here."""
    import streamlit as st

    st.set_page_config(page_title="ShopStream CX Assistant", page_icon="🛟", layout="wide")
    cached_index, cached_tickets, cached_examples = _cached_resources()

    st.title("🛟 ShopStream CX Assistant")
    st.markdown("A grounded drafting aid for the CX team — **a trust engine, not an answer "
                "engine.** Every reply is cited to real sources, scored for confidence, and "
                "will refuse (with a checklist) rather than guess.")

    # Backend banner: makes it obvious whether drafts are live or the offline demo stub.
    mode = llm_mode()
    (st.info if mode["live"] else st.warning)(mode["label"])

    tab_assistant, tab_eval = st.tabs(["🧑‍💻 Assistant", "📊 Eval"])
    with tab_assistant:
        _assistant_tab(st, cached_index, cached_tickets)
    with tab_eval:
        _eval_tab(st, cached_index, cached_examples)


# --------------------------------------------------------------------------- #
# `streamlit run` executes this file as "__main__"; the smoke test imports it
# WITHOUT running main(), so the slow index build / st.* calls never fire on import.
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    main()
