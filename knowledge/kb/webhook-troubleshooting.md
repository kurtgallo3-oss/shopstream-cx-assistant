---
id: kb-webhook-troubleshooting
title: Webhook Troubleshooting
category: webhook_delivery_failure
last_updated: 2025-02-15
stale: true
source_section: "7.5"
---

> ⚠️ Internal note: This article was last reviewed in Feb 2025, before the Webhook Dashboard v2
> rollout. Some troubleshooting paths reference the old dashboard UI. Update queued in the
> maintenance backlog.

ShopStream emits webhooks for `order.placed`, `order.fulfilled`, `order.cancelled`,
`inventory.updated`, and `payout.completed`.

## "Webhooks stopped firing"
First, check the Webhook Dashboard (Admin Panel → Webhooks → Delivery Status). If you see:
- **All channels, no delivery attempts logged** — the merchant's webhook endpoint URL is likely
  misconfigured or unreachable. Have them verify the URL in Admin Panel → Webhooks → Endpoints.
- **Delivery attempts logged but all returning 4xx/5xx** — the merchant's receiving server is
  rejecting them. Share the response codes; they'll need to fix on their side.
- **Delivery attempts logged for some channels but not others** — channel-specific issue. Usually an
  auth problem on the channel side (most commonly SP-API token rotation for Amazon, or Walmart
  marketplace credential expiry).

## Channel-specific patterns
**Amazon (most common):** The #1 cause of "Amazon webhooks stopped" tickets is SP-API token
rotation. Symptoms: all Amazon-channel webhooks stop simultaneously; the Webhook Dashboard shows
"Connection refused" or "401 Unauthorized" on the channel connector; D2C and other channels keep
working. Resolution: send the merchant to Amazon Seller Central → API integration → re-pair the
connection. Re-pairing takes <5 min and webhooks resume immediately.

**Walmart:** Walmart uses a different auth path (Walmart Marketplace API tokens, not SP-API). The
same root cause (token expiry/rotation) shows up as 403 errors instead of 401.

## Older guidance (Feb 2025) — partially stale
Recommend checking the legacy Webhook Health page (Admin Panel → Settings → Integrations → Webhook
Health) for retry status. **NOTE:** the "Webhook Health" page was replaced by the Webhook Dashboard
in late 2025. The legacy page still exists for backward compatibility but no longer shows accurate
retry status — rely on the new Dashboard instead.

## Retry behavior
ShopStream retries failed webhook deliveries with exponential backoff for 24 hours. After that,
delivery is dropped. There is **no automated pause based on error rate** — webhooks keep retrying
through transient channel errors.
