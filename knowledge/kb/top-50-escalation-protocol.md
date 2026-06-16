---
id: kb-top-50-escalation-protocol
title: Top-50 Merchant Escalation Protocol
category: null
last_updated: 2026-01-15
stale: false
source_section: "7.3"
---

Top-50 merchants represent disproportionate revenue and reputational exposure. Different rules apply.

## SLA
- First response: <1 hour from ticket creation. No exceptions.
- Resolution or substantive update: <4 hours.
- "Pending Merchant" (waiting on info from them) does NOT pause the SLA clock.

## What triggers immediate escalation to Priya
- Any ticket from one of the 50 top-50 merchants flagged as "Open" or "In Progress" past the 1-hour SLA mark
- Any ticket where the merchant explicitly threatens to churn or escalate to leadership
- Any ticket touching settlement / payout / reconciliation for the top-50 list
- Any ticket where the rep is uncertain about the answer and the merchant tier is top-50

## Rules of thumb
- **When in doubt, escalate early.** Senior reps would much rather get a 5-min question that turns
  out to be nothing than learn about a top-50 issue 3 hours into the SLA window.
- **Never apply blanket policies without verification.** Top-50 merchants frequently have
  account-specific configurations and contracts. The default playbook may not apply.
- **Confirm tier before any tier-conditional response.** Look in Admin Panel → Account → Plan to
  verify; don't assume from context.
- **Document everything.** Every top-50 ticket gets a Slack thread in `#cx-top-50-active`.

## Communication style for top-50 merchants
- Lead with acknowledgement, not investigation. "We're on this — looking now."
- Set explicit next-update timing. "I'll have an update for you in the next 30 minutes."
- Never blame the merchant or the channel in writing. The public response is "let's get this fixed."
- CC Priya on outbound replies if the issue isn't fully resolved within the first reply.

## Common categories that should escalate immediately
- Settlement / payout delays (financial impact, time-sensitive)
- Anything affecting their ability to fulfill orders (revenue-affecting)
- API integration failures (technical depth often beyond rep level)
- Reconciliation discrepancies >$1K (Finance involvement likely needed)
