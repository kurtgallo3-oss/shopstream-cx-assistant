# ShopStream CX Assistant

A drafting assistant for ShopStream's CX support team. A rep pastes a merchant
ticket; the tool retrieves similar past resolutions and relevant knowledge-base
articles, drafts a cited reply, and labels its own confidence — **SOLID**,
**VERIFY**, or **ESCALATE**. It is built to be a *trust* tool, not an answer
engine. The last tool the team tried was abandoned because it invented features,
tiers, and policies; this one is designed so that the failure mode is "I don't
have enough to answer this, here's what to check" rather than a polished
hallucination.

The **TRUST principle** runs through every component: **grounded context**
(every claim traces to a real source the rep can read) + **calibrated
confidence** (the band comes from observable signals, never the model's own
self-assessment) + **the ability to refuse** (escalation is a feature, not a
failure). I would rather the team see an honest refusal with concrete leads than
a confident wrong answer — confident-and-wrong is exactly what killed adoption
last time.

---

## Quickstart

Prereqs: **Python 3.11+**. The data file is downloaded separately (it is
gitignored). No API key is needed to run the tests.

```bash
# 1. From the project root (note the space in the path — quote it):
cd "/Users/kurtgallo/Rain Take Home/shopstream-cx-assistant"

# 2. Create the venv and install deps (uv recommended; plain venv works too)
uv venv --python 3.11 .venv
source .venv/bin/activate
uv pip install -r requirements.txt          # or: pip install -r requirements.txt

# 3. Get the data: download tickets.csv from the Google Drive link in the packet
#    and place it at:  data/tickets.csv   (3000 rows, 12 columns; synthetic)

# 4. Configure the API key (only needed for LIVE draft generation)
cp .env.example .env
#    then edit .env and set ANTHROPIC_API_KEY=...   (default model: claude-sonnet-4-6)

# 5. Run the app
streamlit run app/streamlit_app.py

# 6. Run the tests (NO API key required — the LLM is mocked)
python -m pytest

# 7. Replay the 5 baseline "bad suggestion" examples side-by-side
python eval/run_eval.py
```

**Offline demo mode.** Both the app and the eval runner work with **no API key**.
When `ANTHROPIC_API_KEY` is unset, draft generation falls back to a bundled
grounded stub so the full flow — retrieval, redaction, glossary guard,
confidence banding, sources panel — is demonstrable end-to-end. The key only
swaps in the live model for the one generation step.

> **Data is synthetic.** `data/tickets.csv` is a take-home dataset (3000 rows,
> 12 columns: `ticket_id, merchant_id, merchant_tier, channel, sales_channel,
> opened_at, closed_at, conversation_text, resolution_category, resolution_text,
> csat_score, escalated`). Conversations are templated `[Merchant]`/`[Rep]`
> turns. The category mix matches the packet: categories 1–6 are ~74% of volume.

---

## Architecture

Pure, UI-independent core under `src/` (everything is unit-testable without
Streamlit or a network call). The Streamlit app and the eval runner are thin
shells over `pipeline.handle_ticket()`.

| Module | Responsibility |
|---|---|
| `src/config.py` | All tunable policy in one place: paths, model name, the confidence thresholds, the in-scope wedge, the financial categories, and the data CONTRACTS the modules agree on. A non-engineer can retune trust behaviour here without touching logic. |
| `src/ingest.py` | Load + normalize `tickets.csv` and the markdown KB. Extracts the **merchant-only** turns from each conversation (we match question-to-question, not question-to-answer). Hand-rolled frontmatter parser; computes effective KB staleness. |
| `src/embeddings.py` | Local `sentence-transformers` (`all-MiniLM-L6-v2`). L2-normalised vectors so a dot product *is* cosine. Disk-cached index keyed by a content hash of (tickets fingerprint + KB bytes + model name); re-embeds only when a source changes. |
| `src/retrieve.py` | `classify_category()` (centroid cosine + top1−top2 margin) and `retrieve()` (top-k similar tickets + KB, each carrying a real id, score, and text, with staleness flags). |
| `src/redact.py` | Scrubs identity/financial PII from any text **before** it crosses the API boundary. Preserves the operational entities an answer depends on. |
| `src/glossary_guard.py` | Deterministic defense against invented features / wrong tiers / fabricated policies. Used **twice** (see below). |
| `src/generate.py` | Sources-only, cited draft generation behind a tiny `LLMClient` interface so tests inject a deterministic fake. The model is told to refuse with a checklist when sources are thin. |
| `src/confidence.py` | Computes the SOLID/VERIFY/ESCALATE band from **signals only**. Pure and deterministic. |
| `src/pipeline.py` | Orchestrates one ticket end-to-end and assembles the result. |
| `src/feedback.py` | Passive, behavioral, append-only JSONL logging of the learning loop. No ratings, no surveys, no rep identity. |

### Request flow

```
  ticket text
      │
      ▼
  ┌─────────┐   centroid margin + similarity-weighted category vote over
  │ CLASSIFY│   nearest past tickets  →  the headline category
  └────┬────┘
       ▼
  ┌─────────┐   top-k similar resolved tickets + KB articles (real ids,
  │ RETRIEVE│   cosine scores, resolution text, staleness flags)
  └────┬────┘
       ▼
  ┌─────────┐   scrub identity/financial PII — ONLY on the copy bound for
  │ REDACT  │   the LLM (the rep still sees the original, local & useful)
  └────┬────┘
       ▼
  ┌─────────┐   sources-only, cited draft — OR an "insufficient context"
  │ GENERATE│   refusal with a checklist.  (the ONLY external call)
  └────┬────┘
       ▼
  ┌──────────────┐  re-validate the OUTPUT against the glossary. On a
  │ GLOSSARY GUARD│  violation: regenerate once; if it still trips, withhold.
  └────┬─────────┘
       ▼
  ┌──────────┐   band from signals: retrieval strength, corroboration,
  │ CONFIDENCE│  category clarity, source agreement, glossary pass, tier
  └────┬─────┘   sufficiency, in-scope wedge, top-50 guard.
       ▼
  ┌─────────┐   draft + band + citations + the full sources panel (always
  │ ASSEMBLE│   shown) + escalation target + a grounded "what to check" list
  └─────────┘
```

**Why each step exists.** Classify so we can apply category-specific policy
(wedge, tier-conditional, financial). Retrieve so every claim has evidence a rep
can audit in seconds. Redact so raw merchant PII never crosses the boundary.
Generate from sources only so the model can't draw on outside "knowledge." Guard
the output because the model is never the last line of defense. Score from
signals because a model that hallucinates a feature will also confidently rate
itself sure. Always show sources so even a relevance failure the math can't catch
is visible to the human.

---

## The PII architecture

This is the load-bearing design choice, called out because the persona is
explicit that raw ticket text — which routinely carries merchant tax IDs,
bank-account references, and end-customer order data — **must not leave a
controlled environment as the default pattern.**

- **Retrieval and classification run entirely on-box.** Embeddings are computed
  by a local `all-MiniLM-L6-v2` model. Ticket text is never sent anywhere to
  find similar tickets or to pick a category. That is most of the system.
- **There is exactly one external call: draft generation.** Right before that
  call, `redact()` scrubs identity/financial PII from the ticket *and* from every
  retrieved snippet that goes into the prompt. The internal rep continues to see
  the original, un-redacted text in the UI — it is local and more useful — but
  the bytes that cross the API boundary are scrubbed.

**Scrubbed (identity / financial-account PII):**

| Scrubbed | Pattern |
|---|---|
| Emails | `jane@acme.com` |
| Phone numbers | `415-555-1234`, `(415) 555-1234`, `+1 415.555.1234` (separators required, so a bare integer is never grabbed) |
| Tax IDs / EINs | `12-3456789` |
| Bank-account / routing numbers | bare digit runs of 8–17 |

**Deliberately preserved** — because over-redaction makes the draft useless,
which is its own failure mode:

| Preserved | Why it's safe / needed |
|---|---|
| SKUs (`ABC-123`, `MAX-815`) | contain letters; never match a digit rule, and the answer often turns on them |
| Order numbers (`#44918`) | protected by the `#` lookbehind |
| Dollar amounts (`$1,432`, `$43,402.00`) | protected by the `$` lookbehind; comma groups are <8 consecutive digits anyway |
| Channel names, tiers, statuses, feature names | plain words; the answer depends on them |

**Honest note on the synthetic data.** The provided `tickets.csv` is synthetic
and contains no real emails/phones/tax-IDs/bank numbers, so against *this* corpus
`redact()` is close to a no-op on the text while correctly preserving order
numbers, SKUs, and dollar amounts. The redaction layer is therefore
**fixture-tested** (`tests/test_redact.py`) so it is provably ready for real
production data, where the persona says this PII does appear.

**The production-grade fix.** The cleanest answer removes the tradeoff entirely:
run generation on a **local or VPC-hosted model** so *no* ticket text ever leaves
the controlled environment, not even the redacted draft call. Redaction is the
right MVP boundary given a hosted API; the local/VPC model is the right
destination.

---

## Confidence & the trust mechanisms

The band is derived **entirely from observable signals**, never from the model's
self-reported confidence. A model that invents a "Tier 3 routing rule" will also
confidently rate itself sure, so its self-assessment is worthless as a safety
signal.

**The three bands**

- 🟢 **SOLID** — strong, agreeing, in-scope grounding; a clear category; a clean
  glossary check. Safe to send after a glance.
- 🟡 **VERIFY** — useful draft, but a caveat applies (out-of-wedge category,
  ambiguous classification, sources disagree, unknown tier on a tier-conditional
  answer, or only moderate retrieval strength). Read the sources before sending.
- 🔴 **ESCALATE** — refusal. Either there is not enough grounded context, the
  draft tripped the glossary guard, or a top-50 protection fired. The rep gets a
  grounded "what to check" checklist and the correct escalation target instead of
  a draft.

**Signals → bands** (all thresholds in `config.CONFIDENCE`):

| Signal | Source | Effect |
|---|---|---|
| Retrieval strength (`top_sim`) | best of (top ticket, top KB) cosine | `< verify_min_top_sim` → ESCALATE; `≥ solid_min_top_sim` needed for SOLID |
| Corroboration (`mean_sim`) | mean cosine of top-k tickets | low → cap at VERIFY |
| Category clarity (`margin`) | centroid top1 − top2 | `< ambiguous_margin` → cap at VERIFY |
| Source agreement | fraction of top-k tickets sharing the category | `< agreement_min_fraction` → cap at VERIFY |
| Glossary pass | `glossary_guard.validate()` on the draft | fail → ESCALATE (hard floor) |
| Tier sufficiency | tier known? answer tier-conditional? | unknown + tier-conditional → cap at VERIFY |
| In-scope wedge | category ∈ wedge (cats 1–6) | out-of-wedge → cap at VERIFY |
| Top-50 guard | tier == `Top-50` | financial/settlement, near-miss, or anything-less-than-SOLID → ESCALATE |

A band can only ever be moved *down* (more conservative), never up. A model
refusal (`mode=insufficient`) can only make us more conservative, never less.

**The glossary guard is used twice.** `knowledge/glossary.json` is the single
source of allowed reality (the real tiers, the real features and which tiers they
exist on, the known-hallucination forbidden terms, the escalation routing).

1. **Prevention** — the allowed feature list, the only valid tier names, and the
   forbidden terms are injected into the generation prompt.
2. **Detection** — after generation, the guard re-validates the model's output
   for forbidden terms, forbidden patterns (e.g. `Tier 1/2/3`, `Plus/Premium
   tier`, `auto-pause`, `fee deferral`), and tier contradictions (e.g. calling
   Routing Rule v2 "Enterprise-only" when it is Growth+). On a violation the
   pipeline **regenerates once** asking the model to avoid the term; if the second
   attempt still trips, the body is **withheld** and the ticket escalates. The
   model is never the last line of defense.

**The top-50 guard** encodes the Top-50 Escalation Protocol directly. For a
top-50 merchant the tool escalates if the answer touches
settlement/payout/reconciliation, if there was any near-miss on a forbidden term
or tier claim, or if the band is anything less than clearly SOLID — because for
the 50 highest-value merchants, a wrong-but-confident answer is far more
expensive than an escalation. A **false-confidence rate on top-50 above 2%/week
is the project's kill criterion**, so this guard is deliberately aggressive.

**Calibration.** Thresholds are set empirically against `all-MiniLM-L6-v2` cosine
similarity on this corpus. Genuine in-wedge matches cluster **~0.52–0.79**,
loosely-related tickets **~0.42–0.52**, and junk queries **~0.20**. The defaults
follow:

```
solid_min_top_sim   = 0.52    # need a strong nearest neighbour to be SOLID
verify_min_top_sim  = 0.42    # below this, retrieval is too weak -> ESCALATE
solid_min_mean_sim  = 0.45    # breadth of corroborating support for SOLID
ambiguous_margin    = 0.04    # centroid top1-top2 below this -> ambiguous
agreement_min_fraction = 0.5  # >=half of top-k must share the category
stale_after_days    = 270     # ~9 months; matches the packet's stale KB articles
top_k               = 5
```

**The 5 baseline examples through the pipeline** (`python eval/run_eval.py`):

| # | Merchant (tier) | Result | Note |
|---|---|---|---|
| 1 | Loomwell (Top-50, webhooks) | 🔴 **ESCALATE** → Priya | top-50 + uncertain; never invents a "Tier 3 routing rule for webhooks" |
| 2 | Honey & Hold (Starter, recon) | 🟢 **SOLID** | grounded on the Walmart returns-adjustment pattern; never says "Walmart fee deferral" |
| 3 | Cargo Cloth (Growth, routing) | 🟢 **SOLID** | treats Routing Rule v2 as Growth-available; never tells a Growth merchant to upgrade to Enterprise |
| 4 | Northwind (Enterprise, new-SKU) | 🟢 **SOLID** on category | the hardest case — see limitation below |
| 5 | Stagg (Top-50, settlement) | 🔴 **ESCALATE** | weak retrieval + settlement + top-50; never asserts a "delayed batch" policy |

**Honest limitation (Example 4).** This is an "answered a different question"
relevance failure: the merchant already did new-SKU setup and is blocked by an
Amazon-side rejection, but the KB deliberately lacks a "new SKU rejection"
article. A retrieval-grounded tool cannot fully detect this from cosine
similarity alone — the setup article *looks* relevant. We mitigate it two ways:
the sources panel is **always** shown, so a rep sees the retrieved article
doesn't actually match the question; and the model is instructed to refuse when
the sources don't address the *specific* question. But this is a real ceiling of
similarity-based grounding, and I'd rather state it plainly than pretend the band
logic catches every relevance miss.

---

## Metrics design

The tool is instrumented to measure Priya's five success metrics directly, and —
critically — to measure them **without surveys or per-rep tracking**. The
feedback log piggybacks on actions a rep already takes (`feedback.summarize()`):

| Priya's metric | Target | How this tool measures / moves it |
|---|---|---|
| **Acceptance rate** | >50% in 30d | Passive: `used_draft` + `edited_then_sent` ÷ total interactions. No "was this helpful?" prompt — the *copy/edit* action is the signal. |
| **Escalation rate** | −30% in 60d | The band distribution and `escalated` actions. Escalations are grouped by category to show *where* they cluster. |
| **Time-to-first-response** | 4.5h → <2h in 60d | A SOLID/VERIFY draft with cited sources is sent in seconds instead of researched from scratch; ESCALATE routes to the right owner immediately with a checklist rather than bouncing. |
| **False-confidence on top-50** | kill if >2%/week | The top-50 guard biases hard toward ESCALATE; an `escalated`-after-`used_draft` event on a top-50 category is the signal to watch (and to retune thresholds). |
| **Adoption breadth** | >70% eligible at 60d | Adoption is protected *by what we don't capture*: no ratings, no surveys, no rep identity — nothing that makes the tool feel like surveillance and depresses use. |

**Trust is the load-bearing column.** Every metric is downstream of whether the
team trusts the output enough to use it. That is why the defaults are
conservative: it is cheaper to recover from "the tool escalates a bit too often"
than from a second round of "the tool made something up and we stopped trusting
it."

---

## Scope

**In the wedge (categories 1–6, ~74% of ticket volume)** — the high-frequency,
high-ground-truth categories the tool answers confidently:
`inventory_sync_error`, `order_routing_issue`,
`payment_reconciliation_discrepancy`, `channel_integration_broken`,
`returns_refunds_workflow`, `billing_question`.

The other six categories are still **classified and retrieved** for, but the
confidence layer biases them toward VERIFY/ESCALATE because we deliberately did
not invest in grounding them yet.

**Deliberately cut (gold-plating is a failure signal — these are judgment calls,
not omissions):**

- **The long-tail categories.** Grounding the wedge well beats grounding all
  twelve poorly. The wedge is where the volume and the clearest ground truth are;
  the rest expand in later iterations as grounding proves out.
- **Live merchant-account state.** No integration that reads a merchant's current
  config/plan/balances. It would add a data-access surface and a new failure mode
  (stale or wrong live data) for marginal MVP value; the tool instead tells the
  rep to confirm tier when it matters.
- **Multi-language.** The corpus is English; adding language handling now is
  effort against a problem this team doesn't yet have.
- **Auto-send.** The tool never sends a reply on its own. A human is always in
  the loop. Auto-send is precisely the kind of move that destroys trust the first
  time it ships a wrong answer to a merchant.

---

## Tests

`python -m pytest` — **47 tests, all passing with the LLM mocked (no API key).**

- `test_redact.py` — PII fixtures: emails/phones/tax-IDs/bank numbers scrubbed;
  SKUs/order#s/$amounts/channels/tiers preserved.
- `test_glossary_guard.py` — forbidden terms/patterns flagged; allowed terms
  pass; tier contradictions caught; informational tier warnings.
- `test_confidence.py` — every band-deciding signal, in isolation, with a pure
  deterministic harness (no embeddings, no LLM).
- `test_retrieve.py` — runs against the real local model and the real 3000-ticket
  corpus; classification, top-k retrieval, contract-key shape, KB staleness.
- `test_eval_examples.py` — the headline suite: the 5 baseline examples through
  the full pipeline with two injected fakes (a well-behaved grounded model and an
  adversarial one that emits the exact old-tool hallucination), proving the guard
  + confidence layer suppress each failure mode.

The Anthropic client sits behind an `LLMClient` `Protocol`, so the suite injects
deterministic fakes and never needs a key or a network call.

---

## A note on what is *not* committed

The candidate packet and all instruction/build-prompt files are **gitignored and
not committed** (PDFs, `*packet*`, `CX-Case*`, `INSTRUCTIONS*`, `BUILD_PROMPT*`).
The ticket data (`data/`, `*.csv`) is gitignored and downloaded separately.
Runtime artifacts — the embedding cache and the feedback log under `.runtime/` —
are gitignored too.
