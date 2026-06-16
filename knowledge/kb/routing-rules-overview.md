---
id: kb-routing-rules-overview
title: Routing Rules — Overview
category: order_routing_issue
last_updated: 2025-10-01
stale: false
source_section: "7.6"
---

ShopStream has two routing rule versions in active use. Use the right one based on the merchant's
plan tier.

## Routing Rule v1 (2022 — legacy)
- Available to **all tiers** (Starter, Growth, Enterprise, Top-50)
- Tier-agnostic configuration
- Simple zone + inventory check: "if SKU is in stock in zone X, ship from zone X; else fall back to zone Y"
- Configure in: Admin Panel → Routing → Rules (v1)
- No priority overrides; no SLA targets; no cost optimization

## Routing Rule v2 (2025 — current)
- Available to **Growth tier and above** (Growth, Enterprise, Top-50)
- Supports:
  - Priority overrides (e.g., "FBA first when in-stock, 3PL fallback")
  - SLA targets (e.g., "always ship in <24hr for Top-50 orders")
  - Cost optimization (e.g., "minimize ship cost when SLA isn't tight")
- Configure in: Admin Panel → Settings → Routing → Rule Builder
- Starter-tier merchants are stuck on v1 by design — upgrade prompts shown in the UI but no forced migration

## Common confusion
- Reps sometimes assume v2 is Enterprise-only — **it's available on Growth.**
- Reps sometimes describe a "Tier 3" routing rule that doesn't exist — the four tiers are
  Starter/Growth/Enterprise/Top-50. **There is no Tier 3.**
- v1 and v2 cannot coexist on the same merchant account; switching is a one-way migration that
  requires CS involvement.

## When to escalate
- If a merchant's existing v1 rules need to migrate to v2 (one-way, requires CS).
- If a merchant on Growth wants a custom routing behavior that v2 doesn't natively support (some are
  eng tickets).
- If channel-specific routing behavior conflicts with what the rule should produce.
