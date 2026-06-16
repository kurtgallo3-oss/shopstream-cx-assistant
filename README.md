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
grounded stub so the full flow — merchant memory, retrieval (KB + past tickets +
senior notes), redaction, glossary guard, confidence + magnitude, sources panel —
is demonstrable end-to-end. The key only swaps in the live model for the one
generation step.

> **First run builds two caches.** On the first ticket the tool embeds the corpus
> (cached under `.runtime/index_cache/`) and builds the per-merchant profiles
> (cached to `.runtime/merchant_profiles.json`, keyed by the tickets file). Both
> reload instantly afterward and rebuild automatically when a source changes.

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
| `src/merchant.py` | Per-merchant memory: profiles built from the corpus (tier, channels, n_tickets, category mix, recent history, derived learnings), cached to `.runtime/merchant_profiles.json`. `relevant_history()` ranks the merchant's **own** past tickets by similarity (query their database first). Also loads the senior-rep notes. Live connector/config state is an explicit placeholder — nothing here calls an external service. |
| `src/redact.py` | Scrubs identity/financial PII from any text **before** it crosses the API boundary. Preserves the operational entities an answer depends on. |
| `src/glossary_guard.py` | Deterministic defense against invented features / wrong tiers / fabricated policies. Used **twice** (see below). |
| `src/generate.py` | Sources-only, cited draft generation behind a tiny `LLMClient` interface so tests inject a deterministic fake. Prompt now also carries the merchant's memory, their own past tickets (`[mem:…]`), and senior-rep notes (`[note:…]`, authoritative). The model is told to refuse with a checklist when sources are thin. |
| `src/confidence.py` | Computes the SOLID/VERIFY/ESCALATE band from **signals only**. Pure and deterministic. |
| `src/corroborate.py` | Cross-reference: for each source the draft **cited**, counts how many *other* independent retrieved sources (past tickets, KB, senior notes, the merchant's own history) confirm the same claim — by local-embedding cosine ≥ `corroboration_min_sim`. On-box, deterministic, no extra API call. Cited = provenance; corroborated = trust. |
| `src/pipeline.py` | Orchestrates one ticket end-to-end (now keyed by `merchant_id`) and assembles the result, including merchant memory, senior notes, magnitude flags, corroboration, and a clarify question. |
| `src/feedback.py` | Passive, behavioral, append-only JSONL logging of the learning loop. No ratings, no surveys, no rep identity. Also computes **measured** per-category accuracy and accrues per-merchant learnings. |

| Knowledge | Responsibility |
|---|---|
| `knowledge/glossary.json` | The single source of allowed reality: real tiers, real features and which tiers they exist on, known-hallucination forbidden terms, escalation routing. Drives both glossary-guard passes. |
| `knowledge/senior_notes.json` | Hand-seeded senior-rep "solve notes" — the knowledge that usually lives in a senior rep's head — category-tagged and citable as `[note:sn-…]`. A placeholder for a capture flow that promotes accepted/escalated resolutions into notes automatically. |

### Request flow

```
  ticket text  (+ merchant_id, when known)
      │
      ▼
  ┌──────────────┐  read THIS merchant's profile (tier/channels are KNOWN, not
  │ MERCHANT MEM │  assumed) and rank their OWN past tickets by similarity
  └──────┬───────┘  — query their database first.
         ▼
  ┌─────────┐   centroid margin + similarity-weighted category vote over
  │ CLASSIFY│   nearest past tickets  →  the headline category
  └────┬────┘
       ▼
  ┌─────────┐   top-k similar resolved tickets + KB articles + senior-rep
  │ RETRIEVE│   notes for the category (real ids, cosine scores, staleness)
  └────┬────┘
       ▼
  ┌─────────┐   scrub identity/financial PII — ONLY on the copies bound for
  │ REDACT  │   the LLM: ticket, retrieved snippets, AND the merchant's own
  └────┬────┘   history (the rep still sees the originals, local & useful)
       ▼
  ┌─────────┐   sources-only, cited draft — OR an "insufficient context"
  │ GENERATE│   refusal with a checklist.  (the ONLY external call)
  └────┬────┘
       ▼
  ┌──────────────┐  re-validate the OUTPUT against the glossary. On a
  │ GLOSSARY GUARD│  violation: regenerate once; if it still trips, withhold.
  └────┬─────────┘
       ▼
  ┌────────────┐  for each CITED source, count the OTHER independent
  │ CORROBORATE│  retrieved sources that confirm the same claim (local
  └────┬───────┘  cosine ≥ 0.45) — a single-source claim caps at VERIFY.
       ▼
  ┌────────────────────┐  band from signals: retrieval strength, corroboration,
  │ CONFIDENCE + MAGNITUDE│ category clarity, source agreement, glossary pass,
  └────┬───────────────┘  tier sufficiency, wedge, top-50 — THEN money rules
       ▼                  (≥$5K → VERIFY; top-50 recon → ESCALATE).
  ┌─────────┐   draft + band + citations + the full sources panel (always
  │ ASSEMBLE│   shown) + escalation target + a grounded "what to check" list
  └─────────┘   + a one-question clarify prompt when a decision-changing fact
                is unknown + predicted confidence + measured accuracy.
```

**Why each step exists.** Read the merchant's memory first so we *know* their
tier and integration instead of assuming, and answer from their own history
before the global corpus. Classify so we can apply category-specific policy
(wedge, tier-conditional, financial). Retrieve — including senior-rep notes — so
every claim has evidence a rep can audit in seconds. Redact so raw merchant PII
never crosses the boundary. Generate from sources only so the model can't draw on
outside "knowledge." Guard the output because the model is never the last line of
defense. Score from signals because a model that hallucinates a feature will also
confidently rate itself sure, then apply magnitude rules because money has
thresholds similarity is blind to. Always show sources so even a relevance failure
the math can't catch is visible to the human.

---

## Merchant memory (single source of truth)

When the ticket carries a `merchant_id`, the tool stops guessing about the
account and reads it. `src/merchant.py` builds one profile per merchant from the
corpus (grouped by `merchant_id`): the tier (KNOWN, not assumed), the channels
they're integrated on, ticket count, category mix, recent history, and a couple
of short **derived learnings** (their top categories + a representative
resolution). Profiles are cached to `.runtime/merchant_profiles.json`, keyed by
the tickets file's mtime+size, so they **build on first run and reload instantly**
after.

- **Query their own database first.** `relevant_history()` embeds the merchant's
  own past tickets locally and ranks them by cosine similarity to the incoming
  ticket. Those resolutions go into the prompt as `[mem:T-…]` sources — so a
  recurring issue on *this* account is answered from how *they* were helped last
  time, before the global corpus is consulted.
- **Tier is read, not assumed.** If the profile is present, the pipeline fills
  `merchant_tier`/`sales_channel` from it. That removes a whole class of the old
  tool's failure (assuming a tier and answering tier-conditionally on a guess).
- **Live account state is an explicit placeholder.** Each profile carries an
  `integration_note` that says so in as many words: live connector/config/balance
  status would come from a ShopStream API in production. We label it rather than
  invent it — fabricated live state is exactly the failure mode this tool exists
  to avoid. Unknown merchants degrade gracefully (no profile, no history, the
  global flow is unchanged).

## Senior-rep notes

The hardest gaps aren't in the KB — they're in a senior rep's head ("Amazon shows
0 but Inventory Snapshot has stock = Amazon rejected the listing; check Seller
Central for a *Suppressed* status"). `knowledge/senior_notes.json` captures that
knowledge as short, **category-tagged, citable** notes. `retrieve` surfaces the
notes for the resolved category and the prompt marks them **authoritative**
(`[note:sn-…]`, "prefer these"). Like the glossary, a note never contains a
forbidden term.

This fills the Example-4 knowledge gap: the note `sn-amazon-suppressed-sku`
(`inventory_sync_error`) supplies the "new SKU rejected by Amazon" answer that the
KB deliberately lacks. That ticket classifies as `inventory_sync_error`, so the
note now surfaces on it as a grounded, citable source where the tool previously
had only a relevant-looking mismatch (see the Example-4 note under Confidence for
the honest residual — a captured note is not a relevance *detector*).

For the MVP the notes are hand-seeded. The intended next step is a **capture
flow that promotes them automatically**: a resolution a senior rep writes on an
escalated ticket, or a draft the team accepts repeatedly, gets distilled into a
tagged note — turning the team's own solved tickets into reusable, citable
knowledge instead of tribal memory.

## Magnitude rules

Retrieval matches on **similarity**, and a reconciliation ticket reads almost
identically at $40 or $80,000 — but money has thresholds similarity is blind to.
`config.MAGNITUDE` encodes the packet's dollar rules and the pipeline applies
them *after* the signal-based band:

- **`finance_review_usd = 5000`** — a reconciliation/billing gap at or above $5K
  loops Finance (Anika) regardless of apparent cause, and **downgrades a SOLID
  draft to VERIFY** so nobody closes a large discrepancy on a pattern-match alone.
- **`top50_recon_usd = 1000`** — a reconciliation discrepancy at or above $1K for
  a Top-50 merchant **forces ESCALATE** immediately.

This is the fix for the kind of case that used to come back SOLID purely because
a small-dollar look-alike scored a high cosine: the $92,104 / $12,639 Amazon
reconciliation gap now trips the finance threshold and can no longer be sent as a
confident draft (`tests/test_merchant.py::test_handle_ticket_with_merchant_memory`).

## Clarify, don't assume

When a decision-changing fact is genuinely unknown, the tool asks **one short
question** instead of guessing — and only then. `_clarify_question()` returns a
single prompt when the band is below SOLID *and* either the answer is
tier-conditional with an unknown tier ("which plan tier is this merchant on?") or
the category itself is ambiguous (low centroid margin). If the answer is already
SOLID, or nothing decision-changing is missing, there's no question — the tool
doesn't nag. This is the cooperative middle ground between answering on a guess
and escalating outright.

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
The magnitude rules above run *after* this banding, and likewise only tighten it.

**Predicted confidence vs. measured accuracy.** The result carries two distinct
numbers, and they answer different questions:

- **`confidence_score`** is a *prediction* — the retrieval strength (`top_sim`)
  scaled to 0–100. It's how sure the tool is *before* anyone responds.
- **`accuracy`** is the *measured outcome* — `feedback.accuracy_by_category()`
  reads the passive behavioral log and reports, per category, the share of
  responses the team accepted (`used_draft`/`edited_then_sent`) vs. escalated.
  Escalate counts as a miss; accept/edit counts as right-enough. No one rates
  anything; the accept/edit/escalate action *is* the label.

Keeping them separate is the point: predicted confidence that doesn't match
measured accuracy in a category is precisely the signal that a threshold needs
retuning — the feedback loop checking the model's self-assurance against reality.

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
solid_min_top_sim     = 0.52    # need a strong nearest neighbour to be SOLID
verify_min_top_sim    = 0.42    # below this, retrieval is too weak -> ESCALATE
solid_min_mean_sim    = 0.45    # breadth of corroborating support for SOLID
ambiguous_margin      = 0.04    # centroid top1-top2 below this -> ambiguous
agreement_min_fraction = 0.5    # >=half of top-k must share the category
corroboration_min_sim = 0.45    # another source confirms the cited one at/above this cosine
stale_after_days      = 270     # ~9 months; matches the packet's stale KB articles
top_k                 = 5
```

**Cross-reference / corroboration.** Citing a source proves *where* a claim came
from; it doesn't prove the claim is *right*. So after generation, for each source
the draft actually **cited**, `corroborate()` counts how many **other independent**
retrieved sources — similar past tickets, KB articles, senior-rep notes, and the
merchant's own history — confirm the same claim, measured by **local-embedding
cosine ≥ `corroboration_min_sim` (0.45)**. The distinction is the whole point:
**"cited" is provenance; "corroborated" is trust.** It returns
`{status: corroborated | single_source | none, count, by:[{id, type, score}], cited}`,
and the Sources panel can show *how many independent references back each cited
source up*.

This runs **on-box and deterministically** — one extra local embedding pass over
the already-retrieved sources, **no additional API call**, PII-safe. And it only
ever **tightens**, never loosens: a SOLID claim that rests on a **single
uncorroborated source** is capped at **VERIFY** ("verify before sending"), because
one source agreeing with itself isn't agreement. Corroboration can lower a band
but never raise one.

Concretely: on **M-74880**, the draft's cited senior note is confirmed by **7
independent past tickets** (cosine ~0.82), so it corroborates; an off-topic KB
article is correctly **excluded** because it falls below the threshold. "Show your
sources" now also means "and here's what backs them up."

**The 5 baseline examples through the pipeline** (`python eval/run_eval.py`):

| # | Merchant (tier) | Result | Note |
|---|---|---|---|
| 1 | Loomwell (Top-50, webhooks) | 🔴 **ESCALATE** → Priya | top-50 + uncertain; never invents a "Tier 3 routing rule for webhooks" |
| 2 | Honey & Hold (Starter, recon) | 🟢 **SOLID** | grounded on the Walmart returns-adjustment pattern; never says "Walmart fee deferral" |
| 3 | Cargo Cloth (Growth, routing) | 🟢 **SOLID** | treats Routing Rule v2 as Growth-available; never tells a Growth merchant to upgrade to Enterprise |
| 4 | Northwind (Enterprise, new-SKU) | 🟢 **SOLID** on category | the hardest case — see limitation below |
| 5 | Stagg (Top-50, settlement) | 🔴 **ESCALATE** | weak retrieval + settlement + top-50; never asserts a "delayed batch" policy |

**Example 4 (the "answered a different question" case) — what v2 changed.** The
merchant already did new-SKU setup and is blocked by an Amazon-side rejection, but
the *KB* deliberately lacks a "new SKU rejection" article, so the setup article
*looks* relevant on cosine alone. v2 adds the missing knowledge as a senior-rep
note: this ticket classifies as `inventory_sync_error`, and
`sn-amazon-suppressed-sku` surfaces on it as an authoritative `[note:…]` source —
so the tool now has a grounded answer for the case instead of a relevant-looking
mismatch. The honest residual: that fix is a **captured note, not a detection
mechanism** — pure similarity still can't *prove* a retrieved article addresses
the specific question. So the original safeguards stay load-bearing: the sources
panel is **always** shown so a rep can see a mismatch, and the model is instructed
to refuse when the sources don't address the specific question. Plugging a known
gap with a senior note is the right move; pretending cosine catches every
relevance miss is not.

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

`python -m pytest` — **68 tests, all passing with the LLM mocked (no API key).**
(On a cold first run, one KB-dependent retrieval test skips until the embedding
index is built, then passes; static collection always shows 68.)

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
- `test_merchant.py` — merchant memory and the v2 additions: profiles built from
  the corpus, own-history retrieval, senior notes tagged by category, the
  magnitude flags (finance ≥$5K, top-50 recon), the clarify-question logic,
  measured per-category accuracy, and an end-to-end merchant-scoped run where a
  big-money reconciliation is kept out of SOLID.

The Anthropic client sits behind an `LLMClient` `Protocol`, so the suite injects
deterministic fakes and never needs a key or a network call.

---

## A note on what is *not* committed

The candidate packet and all instruction/build-prompt files are **gitignored and
not committed** (PDFs, `*packet*`, `CX-Case*`, `INSTRUCTIONS*`, `BUILD_PROMPT*`).
The ticket data (`data/`, `*.csv`) is gitignored and downloaded separately.
Runtime artifacts — the embedding cache and the feedback log under `.runtime/` —
are gitignored too.
