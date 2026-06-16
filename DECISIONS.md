# Design Decisions — ShopStream CX Assistant

The team had stopped using the previous tool because it sometimes invented features, tiers, and policies and stated them with confidence, so they couldn't trust it. The goal here was the opposite: give reps grounded information they can check themselves, show how confident the tool is, and have it say "I don't know, here's what to check" when it isn't sure — in Priya's words, *"I'd rather see 'I don't know, here's what to check' than a polished hallucination."*

## a. Problems I identified and prioritized

**Information clarity and confidence.** Every answer is built only from real sources, and the tool shows how confident it is — marked Solid, Verify, or Escalate — instead of sounding sure about everything. It never uses a feature, tier, or policy that isn't real; a glossary check runs on every answer and blocks invented terms. When it isn't confident, it says so and elevates to a senior rep rather than guessing.

**Usability for reps.** Reps are busy and measured on SLAs, so the tool can't add work. They need to understand the screen at a glance and see the sources laid out clearly. The layout is three parts — the ticket and merchant information, the recommendation, and the sources behind it — so a rep can read it in a few seconds.

**A memory structure for each merchant.** Each merchant has its own record built from their history — their recent tickets, their notes, their tier, and their connected channels — and the tool looks at that merchant's own history first, before the wider knowledge base.

**Clear reasoning.** The reasoning and the context behind a recommendation are shown, not hidden. A rep can walk through the AI's reasoning themselves: read the short reasoning, see exactly which sources were used, open them, and reach their own conclusion. The tool also cross-checks — it shows how many other sources agree with the one it cited, so "cited" isn't mistaken for "confirmed."

**Correct terminology and matching the case study.** I checked the tool's labels and wording against the packet — the four tiers, the twelve categories, the channels, the internal contacts, and the statuses — so it uses the exact terms and doesn't introduce its own.

**Testing.** I made sure every kind of ticket behaves as intended: normal grounded answers, escalations, the different tiers (especially top-50), and the cases where the AI isn't sure — and that it relays "not sure, escalate" clearly. There is a test suite covering the trust logic and the five example tickets from the packet, and I also triaged real tickets by hand to confirm.

I left some things out on purpose to keep the MVP focused: auto-sending replies (a human always reviews), live merchant-account lookups (the dataset doesn't include them), multiple languages, the long-tail ticket categories, and a real Zendesk integration. These are noted as later work.

## b. How it learns, what it captures, and what it doesn't

The tool learns from how reps already work, without asking them to do anything extra. The signals are normal actions: Copy means the draft was used, Edit means it was useful but needed changes (and it measures how much was changed), and Elevate means the tool couldn't help enough. A rep can also add a short note to a merchant's record for next time. From this it tracks how often drafts are used versus escalated and how accurate it has been per category, and newly resolved tickets are added back into what it searches, so it improves where the team works most.

It deliberately does not capture ratings, thumbs, surveys, or any per-rep tracking, and there is no rep identity in the log. Reps would route around a tool that felt like it was grading them, and that would kill the signal it depends on.

## c. What it becomes over the next few months

As more tickets flow through and it gets more accurate, the tool builds a fuller database for each vendor — their complete history plus notes gathered from every angle. The merchant memory keeps updating each merchant's feed with those notes so it keeps learning about that account. Once a vendor's record is complete enough, the tool can assign a dedicated agent to that vendor — a vendor-specific agent a rep can call up that already knows the account. The aim is for it to become something the analysts can rely on day to day.
