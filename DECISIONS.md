# Design Decisions — ShopStream CX Assistant

**The through-line.** The last tool wasn't abandoned for low *average* quality — a handful of confident, fabricated answers (the "Tier 3 routing rule") destroyed trust. So I optimized this MVP for **trust, not coverage.** Every component ladders back to Priya's bar: *"I'd rather see 'I don't know, here's what to check' than a polished hallucination."* Refusal is a feature.

## a. Dimensions, priorities, and what I cut

I read the problem as six dimensions, ranked deliberately.

**1. Trust over answer-quality (the binding constraint)** — not "be right more often" but "never be confidently wrong in a way a junior rep would ship." Four mechanisms:
- **Grounded-only generation** — answers strictly from retrieved sources (past tickets, KB, the merchant's own history, senior-rep notes), every claim cited inline; if the sources don't fit, it returns *insufficient context* instead of padding.
- **A deterministic glossary guard** — the one source of allowed reality (real features, the four real tiers, the known forbidden terms), used twice: injected into the prompt *and* re-run on the output. A violation regenerates once, then the draft is withheld and escalated. The model is never the last line of defense.
- **Signal-based confidence** (Solid / Verify / Escalate) from observable signals — retrieval strength, source agreement, category clarity, tier sufficiency, a top-50 guard — **never the model's self-report.**
- **Corroboration + magnitude rules** — "cited" is provenance, "corroborated" is trust, so the tool counts how many *other independent* sources confirm the cited one and a single-source claim can't be Solid; and because money has thresholds similarity ignores, a >$5K reconciliation gap is flagged to Finance and can't be auto-confident.

**2. The wedge** — scoped to the six high-frequency, high-ground-truth categories (~74% of volume). Out-of-wedge tickets are still classified and retrieved for, but biased to Verify/Escalate. Six grounded well beats twelve grounded poorly.

**3. Near-zero rep effort** — the team is SLA-measured and ignores friction, so the learning loop is *purely passive* (§b): no forms, no ratings, no extra clicks.

**4. Top-50 protection** — the 50 largest merchants are sacred (kill criterion: false-confidence >2%/week). The guard is aggressive: anything touching settlement/reconciliation, any near-miss on a forbidden term, or anything less than clearly Solid escalates straight to Priya.

**5. PII** — resolved *architecturally*: retrieval and classification run on a **local** embedding model (most of the system never calls out); the one external call, draft generation, gets identity/financial PII scrubbed first (including the merchant's own history). The production fix — a local/VPC generation model — removes the tradeoff entirely.

**6. Merchant memory + maintainability** — each merchant is a "single source of truth" built from their history (tier, integration, recurring issues, learnings), and the tool **queries their own history first**; senior-rep notes capture what otherwise lives in a senior rep's head. Every knob lives in one config file, storage is append-only JSONL, the KB is plain markdown — maintainable by an AI-ops person, not an eng team.

**What I deliberately cut** (gold-plating is a failure signal): **auto-send** (human-in-loop forever); **live merchant-account state** (no such API in the data — memory is *derived*, and a live join is a documented next step, not invented); **multi-language** (English corpus); **the long tail** (expand as grounding proves out); **a clever ML classifier** (a centroid + nearest-neighbor vote is robust, debuggable, and its margin doubles as an ambiguity signal); and a **real Zendesk integration** (the inbox simulates ingestion).

The central tradeoff: the tool will sometimes hedge or escalate when it *could* have answered. That's the correct error to bias toward — cheaper to recover from "escalates a bit too often" than from a second "made something up, so we stopped using it."

## b. How it learns — what it captures, and what it refuses to

**Passive, behavioral signals** piggybacking on what a rep already does:
- **Copy** → `used_draft`; **"I edited this"** → `edited_then_sent` + an **edit-distance ratio** (a draft-quality proxy — how much they fixed, with nobody rating anything); **Escalate** → `escalated`.
- **Per-merchant learnings** — short, ticket-tagged notes a rep can add for the next person.
- The tool reports **measured accuracy by category** (accept/edit = right enough, escalate = miss) — distinct from *predicted* confidence — plus acceptance/escalation rates, **with no per-rep breakdown**.

**How it compounds.** Resolved tickets append to the corpus and re-index automatically (cache keyed by content hash); heavily-used drafts and senior resolutions promote into verified resolutions and tagged notes; escalation-*after*-use pinpoints weak categories and stale KB — turning the tool's own misses into a prioritized maintenance queue.

**What it deliberately does NOT capture, and why that's the point:** no ratings, no surveys, and **no rep identity**. First, friction — a rating prompt costs the seconds that kill adoption. Second, the moment it reads as *per-rep performance tracking*, reps route around it and the signal dies. The privacy boundary keeps the signal honest and adoption alive. **A behavioral signal you actually get beats a satisfaction score you don't.**

## c. What it becomes over six months

Every step ties back to Priya's five metrics and the kill criterion.
- **The corpus thickens** where the team works most → acceptance and Solid-rate rise → moves **acceptance rate** and **time-to-first-response**.
- **KB staleness gets fixed, not just flagged** — escalation-after-use turns the stale articles into a ranked backlog → **escalation rate** down.
- **Thresholds auto-tune** from the false-confidence signal — defending the **>2%/week kill criterion** instead of waiting for a human to notice drift.
- **Senior-rep notes auto-promote** from accepted/escalated resolutions; per-merchant learnings accrue, so the next rep starts ahead.
- **Corroboration deepens** into an LLM-judge / contradiction layer, and **uncertainty routes to a senior rep** distinctly from known specialist matters.
- **The wedge expands category-by-category**, earned by evidence (rising acceptance, low false-confidence) — toward **adoption breadth**.
- **The PII tradeoff disappears** with a local/VPC model, and the assistant **meets reps where they are** via a Zendesk-native surface — the final, zero-extra-effort unlock.

The arc: earn trust on a narrow, well-grounded wedge; instrument it so the team's normal work quietly teaches it; expand only as evidence permits. **Trust first, coverage second — because last time it was the reverse, and the tool died.**
