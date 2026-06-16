---
id: kb-csv-export-options
title: CSV Export Options
category: data_export_reporting
last_updated: 2024-09-15
stale: true
source_section: "7.2"
---

> ⚠️ Internal note: This article hasn't been updated since Sept 2024. The export endpoint has gained
> query parameters since then; the team should consult Engineering for the current full set.

Merchants can export ticket and order data as CSV from the Admin Panel.

## Order exports
- **Where:** Admin Panel → Orders → Export
- **Format:** CSV with one row per order
- **Default columns:** `order_id`, `merchant_sku`, `channel`, `placed_at`, `fulfilled_at`,
  `status`, `gross`, `net`, `channel_fee`, `shopstream_fee`
- **Date range:** up to 90 days per export. For longer ranges, use the API.
- **Default status filter:** the export defaults to `status=fulfilled,shipped`. Cancelled and
  refunded orders are filtered out unless the merchant adds a status filter in the UI.

## Common merchant questions
- **"Cancelled orders missing from export"** — Most commonly the merchant exported with the default
  filter applied. They can add `Cancelled` to the status filter in the Export dialog and rerun.
  (Engineering may have added a URL parameter to override this — check with Sam if a merchant asks
  for an API-level override.)
- **"Date column showing wrong timezone"** — All timestamps in the export are in UTC. Merchants
  reporting "looks 5 hours off" are usually comparing to ET (UTC-5, or UTC-4 in DST).
- **"Some columns missing on a specific export"** — Columns may be empty if the order didn't have
  that data populated. E.g., `fulfilled_at` will be null for orders that haven't shipped yet.

## When to escalate
- If a merchant needs a custom export schema (e.g., includes Inventory Snapshot data alongside
  orders), escalate to Sam (Data Lead) — that's a one-off SQL pull, not a self-service feature.
- If the export endpoint returns an error or hangs, escalate to Engineering — the export pipeline
  has had intermittent issues during high-volume windows.
