# Design Decisions

A short defense of what I built, what I cut, and where it goes. The through-line:
the previous tool was abandoned not because its answers were low-quality on
average, but because a handful of confident, wrong answers destroyed trust. So I
optimized for trust, not answer coverage.

---

## a. Dimensions, priorities, and cuts

I read the problem as having six dimensions and ranked them deliberately.

**1. Trust over answer-quality (the top priority).** The binding constraint isn't
"be right more often" — it's "never be confidently wrong, especially in ways a
junior rep would ship." So the architecture is built around three guarantees:
(a) every claim is grounded in a real, rep-visible source; (b) the confidence
band is computed from **observable signals**, never the model's self-report —
because a model that hallucinates a feature also confidently rates itself sure;
and (c) the tool can **refuse**. A refusal with a grounded checklist ("here's what
to check") is a *success* state, not a failure. The whole `confidence.py` /
`glossary_guard.py` layer exists to make refusal the default whenever grounding is
thin.

Two v2 judgment calls extend the same trust posture. **Merchant memory** — when a
ticket carries a `merchant_id`, the tool reads that account's profile (built from
the corpus) so the tier and integration are *known* rather than assumed, and it
queries the merchant's **own** past tickets first (`[mem:…]` sources) before the
global corpus. Assuming a tier was a direct path to the old tool's
tier-conditional mistakes; reading it removes that class of error, and answering
from a merchant's own history is both more relevant and more defensible. I kept
*live* account state out (see the cuts below) — the profile is derived from
tickets we already have, not a new data feed. **Magnitude rules** — retrieval
matches on similarity, but money has thresholds similarity is blind to (a recon
ticket reads the same at $40 or $80k). So `config.MAGNITUDE` encodes the packet's
dollar rules and applies them *after* the signal-based band: a gap ≥ $5K
downgrades SOLID→VERIFY and loops Finance; a top-50 reconciliation ≥ $1K forces
ESCALATE. It is a small amount of deterministic policy guarding a failure the
similarity math cannot see on its own.

**2. The wedge.** I scoped the MVP to categories 1–6 (~74% of volume), which are
both high-frequency and high-ground-truth. Grounding the wedge well beats
grounding all twelve poorly. Out-of-wedge tickets are still classified and
retrieved for, but biased toward VERIFY/ESCALATE — present, never pretended-at.

**3. Near-zero rep effort.** The persona's team is busy and abandons anything that
costs more than a few seconds, and adoption dies the moment a tool feels like
surveillance. So the learning loop is **purely passive behavioral logging** (copy
/ edit / escalate) — no ratings, no surveys, no rep identity. (Detail in §b.)

**4. Top-50 protection.** The 50 highest-value merchants are sacred: a 1-hour SLA
and Priya is personally on the hook. The kill criterion is a false-confidence rate
on top-50 above 2%/week. So the top-50 guard is intentionally aggressive — any
top-50 ticket that touches settlement/payout/reconciliation, has any near-miss on
a forbidden term or tier claim, or is anything less than clearly SOLID, escalates
straight to Priya. For these accounts, an unnecessary escalation is cheap; a
confident wrong answer is not.

**5. PII.** Raw ticket text carries tax IDs, bank references, and customer data,
and must not leave a controlled environment by default. I resolved this
**architecturally**: retrieval and classification run on a **local** embedding
model, so the bulk of the system touches no external service. The single external
call is draft generation, and `redact()` scrubs identity/financial PII (emails,
phones, EINs, bank numbers) right before it — while deliberately preserving the
operational entities an answer needs (SKUs, order #s, $amounts), because
over-redaction is its own failure mode.

**6. No-eng-bandwidth simplicity.** The team has little engineering support, so
every tunable lives in one file (`config.CONFIDENCE`), storage is append-only
JSONL with zero migrations, the KB is plain markdown with frontmatter, and the
glossary is one JSON file that is the single source of truth. A non-engineer (or
Priya, when false-confidence drifts) can retune the entire trust policy by editing
constants — no logic changes.

**What I deliberately did NOT build** (gold-plating is a failure signal):
**auto-send** — a human is always in the loop; auto-send is how you ship a wrong
answer to a merchant and lose the team for good. **Live merchant-account state** —
the per-merchant memory is derived from tickets we already hold; I drew the line
at any *live* integration reading current plan/config/balances, which adds an
access surface and a stale-data failure mode for marginal MVP value. The profile
labels that live state an explicit placeholder, and the tool still asks the rep to
confirm tier when it isn't already known from the corpus. **Multi-language** — the
corpus is English; solving a problem the team doesn't have yet. **The long tail** — six categories, grounded
well, over twelve done poorly. **A clever ML classifier** — a centroid + a
similarity-weighted vote over nearest tickets is robust, debuggable, and good
enough; the margin doubles as a free "is this region ambiguous?" signal.

The central tradeoff I accepted: the tool will sometimes escalate or hedge when it
*could* have answered. That is the correct error to bias toward. It is far cheaper
to recover from "escalates a little too often" than from a second round of "made
something up, so we stopped using it."

---

## b. How it learns from team usage — and what it refuses to capture

The signal is **passive and behavioral**, piggybacking on actions a rep already
takes in the normal workflow (`feedback.py`, append-only JSONL):

- **Copy draft** → `used_draft` (taken as-is)
- **I edited this** → `edited_then_sent`, plus an **edit-distance ratio**
  (`difflib` 1.0 = identical, 0.0 = fully rewritten) as a passive **draft-quality
  proxy** — how much the team had to fix tells us draft quality per category
  without anyone rating anything
- **Escalated** → `escalated` (we couldn't help enough — a direct flag on a weak
  category or stale KB)
- **No action** → `wrote_own` / ignored

From these, `summarize()` computes exactly what Priya cares about — an acceptance
proxy, an escalation rate, and **which categories the escalations cluster in** —
with no per-rep breakdown.

**How it compounds.** Newly resolved tickets append to the corpus and re-index
(the cache key is a content hash, so a changed source rebuilds automatically).
Heavily-used drafts become candidates to promote to verified resolutions.
Escalation-*after*-use is the highest-value signal: it pinpoints categories where
grounding is weak or a KB article has gone stale — turning the tool's own misses
into a prioritized maintenance queue.

Three v2 additions deepen the loop without adding any new ask of the rep. First,
**measured accuracy** (`feedback.accuracy_by_category()`): the tool predicts a
confidence band, and the same accept/edit/escalate actions tell us the *outcome*
per category — accept/edit is right-enough, escalate is a miss. That gives Priya a
measured number to set against the predicted one; a gap between them is exactly
where a threshold needs retuning. Second, **per-merchant learnings**
(`log_learning()`/`learnings_for()`): short, ticket-tagged notes that accrue on an
account so the next rep starts ahead — separate from the interaction log, kept
short and tagged. Third, **senior-note promotion**: the senior-rep notes are
hand-seeded today, but the intended capture flow distills an accepted/escalated
resolution into a tagged, citable note automatically — promoting tribal knowledge
into grounded sources from the same signals we already collect. All three stay
**passive and identity-free**: still no ratings, no surveys, no rep field.

One more v2 piece closes the gap between *showing* a source and *trusting* it.
**Corroboration** (`corroborate.py`) turns citation into confirmation: for each
source the draft cited, it counts how many *other* independent retrieved sources
say the same thing (by local-embedding cosine, on-box, no extra API call), and
caps an otherwise-SOLID claim at VERIFY when nothing else backs the cited source
up. It is the deterministic backstop that makes "show your sources" also mean "and
here's what corroborates them" — cited is provenance, corroborated is trust. The
natural next step is an **LLM-judge or contradiction-detection layer** on top, to
catch sources that are *topically* similar but actually *disagree* — something
cosine alone can't see.

**What it deliberately does NOT capture, and why that boundary is the point:** no
star ratings, no thumbs, no "was this helpful?" surveys, and **no rep identity** —
the log has no user field. Two reasons. First, friction: a rating prompt costs the
few seconds that kill adoption. Second, and more important, the moment a CX tool
can be read as **per-rep performance tracking**, reps route around it and the
behavioral signal dies — taking the whole learning loop with it. The privacy
boundary isn't a compliance checkbox; it's what *keeps the signal honest and the
adoption alive*. A behavioral signal you actually get beats a satisfaction score
you don't.

---

## c. What this becomes over six months

The MVP is the seed of a system that compounds with use, and every step ties back
to Priya's five metrics and the kill criterion. Several items that were on this
list in v1 are now **partially in**: merchant-scoped retrieval (the tool queries a
merchant's own history first), senior-rep notes (citable, category-tagged), and
per-merchant memory all ship in this version — derived from the corpus, with no
live integration. What remains is the productionized arc below: turning those
seeds into live data, automatic promotion, and self-tuning thresholds.

- **The corpus compounds.** Every resolved ticket re-indexes, so retrieval gets
  denser exactly where the team works most. Acceptance and SOLID-rate rise as
  grounding thickens — directly moving **acceptance rate** and **time-to-first-
  response**.
- **KB staleness gets surfaced and fixed.** The corpus already ships two
  deliberately-stale articles (csv-export, Sept 2024; webhook-troubleshooting,
  Feb 2025) that the tool flags in the sources panel today. The
  escalation-after-use signal turns staleness into a ranked backlog, so the KB
  improves where it actually hurts — pushing **escalation rate** down.
- **Confidence thresholds auto-tune.** Today the `config.CONFIDENCE` knobs are
  hand-calibrated, but the tool already *measures* per-category accuracy from the
  passive loop alongside the predicted band — so the gap that should drive tuning
  is observable now. The next step closes the loop: a few weeks of behavioral data
  (especially escalated-after-used on top-50, and any predicted-vs-measured
  divergence) tunes the thresholds — and the magnitude dollar cutoffs —
  automatically, defending the **>2%/week kill criterion** instead of relying on a
  human to notice drift.
- **Senior knowledge gets captured automatically.** The senior-rep notes are
  hand-seeded for the MVP; the capture flow promotes them from the team's own work
  — an accepted draft or a resolution written on an escalated ticket becomes a
  short, category-tagged, citable note. Tribal knowledge stops walking out the door
  and starts grounding answers, which raises SOLID-rate on exactly the cases that
  used to force an escalation.
- **Merchant memory goes live.** Today the per-merchant profile is derived from
  the corpus and labels live account state a placeholder. The productionized
  version reads current plan/config/balances from a ShopStream API — guarded the
  same way (a known tier from a live source still beats a guess), with staleness
  flags so the tool never trusts a feed it can't date.
- **The wedge expands category-by-category.** As grounding proves out (rising
  acceptance, low false-confidence, edit-ratios trending toward 1.0 in a
  category), I promote the next category into the confident wedge. Expansion is
  earned by evidence, never assumed — which is how it stays trustworthy while
  growing toward **adoption breadth**.
- **The PII tradeoff disappears.** The clean endpoint is a **local/VPC-hosted
  generation model**, so no ticket text — not even the redacted draft call —
  leaves the controlled environment. Redaction is the right MVP boundary against a
  hosted API; the VPC model removes the boundary entirely.
- **It meets reps where they already are.** A **Zendesk-native surface** (the
  team's primary channel) makes the assistant zero-*extra*-effort — the draft and
  band appear inline on the ticket the rep already has open. This is honestly
  **cut from the MVP**: today the surface is a standalone Streamlit app, and a real
  Zendesk integration is a placeholder, not built. But it is the final unlock for
  adoption breadth, because the lowest-friction tool is the one you never have to
  leave your workflow to use.

The arc is consistent throughout: earn trust on a narrow, well-grounded wedge;
instrument it so the team's normal work quietly teaches it; expand only as the
evidence permits. Trust first, coverage second — because last time it was the
reverse, and the tool died.
