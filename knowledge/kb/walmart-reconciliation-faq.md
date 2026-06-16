---
id: kb-walmart-reconciliation-faq
title: Walmart Reconciliation — FAQ
category: payment_reconciliation_discrepancy
last_updated: 2025-11-01
stale: false
source_section: "7.4"
---

For Walmart-specific reconciliation tickets. See also: returns-handling-overview (full KB only).

## Net deposit shows less than expected — where's the gap?
The three common causes, in rough order of frequency:

1. **Walmart commission and fulfillment fees** — taken before deposit. Cross-check with the Walmart
   Settlement Statement from the merchant's Seller Center.
2. **Returns adjustments on the same day** — if a return was processed during the deposit window,
   Walmart nets it from the deposit. ShopStream's reconciliation report shows this as a separate line
   item; the dashboard "Paid in full" indicator does NOT account for it. **This is the most common
   confusion.**
3. **Channel reserves** — Walmart holds a small reserve on new merchants for the first 90 days.
   Reserve releases show up as positive line items in subsequent deposits.

## Common merchant question pattern
> "Reconciliation report shows we're $X short on the Walmart deposit. Your dashboard says paid in
> full. Where's the gap?"

In ~80% of cases, the answer is (2) above: a returns adjustment for the same amount, processed in the
same deposit window. The Walmart Settlement Statement will show the return line; ShopStream's
reconciliation shows the gap.

## On the "Walmart fee deferral" myth
Some reps occasionally say Walmart defers promotional fees for 7 days. **This is not accurate.**
That's a Target+ behavior (their promotional rebate window). Walmart does not defer fees on the
ShopStream side.

## When to escalate
- If the merchant's gap can't be explained by the three causes above (rare).
- If the gap is >$5K → flag to Anika (Finance) regardless of cause, for verification.
- If the Walmart Settlement Statement and ShopStream reconciliation report disagree on more than 2
  line items (data integrity issue).
