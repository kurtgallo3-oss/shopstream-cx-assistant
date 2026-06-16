---
id: kb-amazon-spapi-token-rotation
title: Amazon SP-API Token Rotation
category: channel_integration_broken
last_updated: 2025-12-01
stale: false
source_section: "7.1"
---

The single most common cause of "Amazon channel just broke overnight" tickets.

## Symptoms
- Webhooks for Amazon channel stop firing (`order.placed`, `order.fulfilled`)
- Inventory sync between ShopStream and Amazon Seller Central diverges (Amazon shows stale data)
- Channel connector status in Admin Panel shows "Disconnected" or "401 Unauthorized" for Amazon
- Other channels (D2C, Walmart, Target+) work fine

## Root cause
Amazon SP-API access tokens rotate on a schedule the merchant configures in their Seller Central
account. Merchants often forget about this, especially if they set it up months ago. When the token
rotates, ShopStream's stored credentials become invalid until the merchant re-pairs the connection.

## Resolution path
1. Confirm symptom: open the merchant's Channel Connector page in Admin Panel. If Amazon shows
   "Disconnected" or auth error, this is almost certainly the cause.
2. Direct the merchant to: Amazon Seller Central → Settings → API Integrations → ShopStream →
   "Reconnect" or "Re-authorize".
3. Re-pairing typically takes <5 minutes. Webhooks resume firing immediately; inventory sync
   resumes on the next sync cycle (typically <5 min).
4. If re-pairing fails on Amazon's side, the merchant needs to delete the old integration in Seller
   Central, then re-add ShopStream as a new authorized application. Rare but happens.

## What this is NOT
- This is NOT a ShopStream-side webhook pause. There is no "channel error rate" auto-pause feature
  for webhooks. There is no tier-conditional behavior here.
- If the symptom is "Amazon webhooks AND Walmart webhooks both stopped," the cause is unlikely to be
  SP-API token rotation (that only affects Amazon). Check both channels' connector status and treat
  them as separate auth issues.

## When to escalate
- If re-pairing in Seller Central completes successfully but webhooks still don't resume after 15
  minutes → escalate to Engineering (could be a ShopStream-side webhook subscription issue).
- If the merchant insists they did NOT change anything and the rotation date doesn't match recent
  activity → confirm with Engineering before assuming user error.
- Top-50 merchants experiencing this: escalate to Priya in parallel with the merchant-side fix.
