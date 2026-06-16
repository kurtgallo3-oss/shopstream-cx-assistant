# Design Decisions — ShopStream CX Assistant

**The through-line.** The last tool wasn't abandoned for low *average* quality — it was abandoned because a handful of confident, fabricated answers (the "Tier 3 routing rule") destroyed trust. So I optimized this MVP for **trust, not answer coverage.** Every component ladders back to the bar Priya set: *"I'd rather see 'I don't know, here's what to check' than a polished hallucination."* Refusal is a feature, not a failure.

## a. Dimensions, priorities, and what I cut

I read the problem as six dimensions and ranked them deliberately.

**1. Trust over answer-quality (the binding constraint).** The goal isn't "be right more often" — it's "never be confidently wrong in a way a junior rep would ship." Four mechanisms enforce it:
- **Grounded-only generation.** The model answers strictly from retrieved sources (similar past tickets, KB, the merchant's own history, senior-rep notes) and cites every claim inline; if the sources don't fit the question, it returns *insufficient context* rather than padding an answer.
- **A deterministic glossary guard** — one source of allowed reality (real features, the four real tiers, the known-hallucination forbidden terms). Used twice: injected into the prompt *and* re-run on the model's output. A violation triggers one regeneration, then the draft is withheld and escalated. The model is never the last line of defense.
- **Signal-based confidence** (Solid / Verify / Escalate) computed from observable signals — retrieval strength, source agreement, category clarity, tier sufficiency, a top-50 guard — **never the model's self-report** (a model that invents a feature also rates itself sure).
- **Cross-reference corroboration + magnitude rules.** "Cited" is provenance; "corroborated" is trust — after drafting, the tool counts how many *other independent* sources confirm the cited one, and a single-source claim can't be Solid. And because money has thresholds similarity ignores, a reconciliation gap over $5K is flagged to Finance and can't be auto-confident.

**2. The wedge.** I scoped to the six high-frequency, high-ground-truth categories (~74% of volume). Out-of-wedge tickets are still classified and retrieved for, but biased toward Verify/Escalate. Grounding six categories well beats grounding twelve poorly.

**3. Near-zero rep effort.** The team is SLA-measured and ignores anything that adds friction, so the learning loop is *purely passive* (see b) — no forms, no ratings, no extra clicks.

**4. Top-50 protection.** The 50 largest merchants are sacred; the kill criterion is false-confidence >2%/week on them. So the top-50 guard is aggressive: anything touching settlement/payout/reconciliation, any near-miss on a forbidden term, or anything less than clearly Solid escalates straight to Priya.

**5. PII.** Raw tickets carry tax IDs and bank references. I resolved this *architecturally*: retrieval and classification run on a **local** embedding model — most of the system touches no external service — and the one external call (draft generation) gets identity/financial PII scrubbed first, including the merchant's own history. The clean production fix is a local/VPC generation model, which removes the tradeoff entirely.

**6. Merchant memory + no-eng-bandwidth simplicity.** Each merchant is a "single source of truth" built from their ticket history (tier, integration, recurring issues, learnings), and the tool **queries their own history first.** Senior-rep notes capture the knowledge that otherwise lives in a senior rep's head. Everything tunable lives in one config file; storage is append-only JSONL; the knowledge base is plain JSON/markdown — maintainable by an AI-ops person, not an engineering team.

**What I deliberately cut** (gold-plating is itself a failure signal): **auto-send** (human-in-loop forever); **live merchant-account state** (no such API exists in the data — memory is *derived* from history, and a live join is a documented next step, not invented); **multi-language** (English corpus); **the long tail** (six categories now, expand as grounding proves out); **a clever ML classifier** (a centroid + similarity-weighted nearest-neighbor vote is robust, debuggable, and its margin doubles as an ambiguity signal); and a **real Zendesk integration** (the inbox simulates ingestion).

The central tradeoff I accepted: the tool will sometimes hedge or escalate when it *could* have answered. That is the correct error to bias toward — far cheaper to recover from "escalates a little too often" than from a second round of "made something up, so we stopped trusting it."

## b. How it learns — what it captures, and what it refuses to

The signal is **passive and behavioral**, piggybacking on actions a rep already takes:
- **Copy** → `used_draft`; **"I edited this"** → `edited_then_sent`, plus an **edit-distance ratio** as a passive draft-quality proxy (how much the team had to fix tells us quality per category, with nobody rating anything); **Escalate** → `escalated`; no action → ignored.
- **Per-merchant learnings** — short, ticket-tagged notes a rep can add ("Add a note") that accrue on the account for the next person.
- From these, the tool reports **measured accuracy by category** (accept/edit = right enough, escalate = a miss) — distinct from *predicted* confidence — plus acceptance and escalation rates, with **no per-rep breakdown**.

**How it compounds.** Newly resolved tickets append to the corpus and re-index automatically (the cache is keyed by a content hash). Heavily-used drafts and senior-rep resolutions get promoted into verified resolutions and tagged notes. Escalation-*after*-use is the highest-value signal — it pinpoints weak categories and stale KB articles, turning the tool's own misses into a prioritized maintenance queue.

**What it deliberately does NOT capture, and why that's the point:** no star ratings, no thumbs, no "was this helpful?" surveys, and **no rep identity** in the log. Two reasons. First, friction — a rating prompt costs the seconds that kill adoption. Second, the moment a CX tool reads as *per-rep performance tracking*, reps route around it and the behavioral signal dies, taking the learning loop with it. The privacy boundary isn't a compliance checkbox — it's what keeps the signal honest and adoption alive. **A behavioral signal you actually get beats a satisfaction score you don't.**

## c. What it becomes over the next six months

The MVP is the seed of a system that compounds with use; every step ties back to Priya's five metrics and the kill criterion.
- **The corpus thickens** where the team works most → acceptance and Solid-rate rise → moves **acceptance rate** and **time-to-first-response**.
- **KB staleness gets fixed, not just flagged** — the escalation-after-use signal turns the two already-flagged stale articles (and their successors) into a ranked backlog → pushes **escalation rate** down.
- **Thresholds auto-tune.** Today the confidence and magnitude knobs are hand-calibrated; with a few weeks of behavioral data the false-confidence signal becomes a feedback loop that tunes them — defending the **>2%/week top-50 kill criterion** instead of waiting for a human to notice drift.
- **Senior-rep notes auto-promote** — accepted/escalated resolutions become category-tagged notes; per-merchant learnings accrue so the next rep starts ahead.
- **Corroboration deepens** into an LLM-judge / contradiction-detection layer (catch a source that's topically similar but actually *contradicts* the claim), and **uncertainty routes to a senior rep** distinctly from known specialist matters.
- **The wedge expands category-by-category** — earned by evidence (rising acceptance, low false-confidence, edit-ratios trending to 1.0), never assumed — growing toward **adoption breadth**.
- **The PII tradeoff disappears** with a local/VPC generation model, and the assistant **meets reps where they already are** via a Zendesk-native surface — the final, zero-extra-effort unlock.

The arc is consistent throughout: earn trust on a narrow, well-grounded wedge; instrument it so the team's normal work quietly teaches it; expand only as the evidence permits. **Trust first, coverage second — because last time it was the reverse, and the tool died.**
