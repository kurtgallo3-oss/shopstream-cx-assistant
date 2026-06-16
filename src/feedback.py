"""
Passive feedback / learning-loop logging.

The load-bearing constraint (from the persona): the team is busy and will ignore anything
that costs more than a few seconds, and adoption dies if the tool feels like surveillance.
So the feedback signal is PURELY BEHAVIORAL and piggybacks on actions the rep already
takes in their normal workflow:

  - "Copy draft"   -> used_draft        (they took the draft as-is)
  - "I edited this" -> edited_then_sent  (draft was useful but imperfect; we also store an
                                          edit-distance ratio as a passive quality proxy)
  - "Escalated"    -> escalated         (we couldn't help enough — flags a weak category/KB)
  - (no action)    -> wrote_own / ignored

What we DELIBERATELY DO NOT capture (and the README says so plainly — that boundary is
the point): manual ratings / stars / thumbs, "was this helpful?" surveys, or any per-rep
performance tracking. There is no rep identity in the log.

How this compounds (documented in README/DECISIONS): newly resolved tickets append to the
corpus and re-index; heavily-used drafts can be promoted to verified resolutions;
escalation-after-use flags weak categories / stale KB. Storage is append-only JSONL —
zero schema migrations, human-readable, maintainable by a non-engineer.
"""
from __future__ import annotations

import difflib
import hashlib
import json
from datetime import datetime, timezone

from . import config

ACTIONS = {"used_draft", "edited_then_sent", "wrote_own", "escalated", "viewed"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ticket_key(text: str, ticket_id: str | None) -> str:
    if ticket_id:
        return ticket_id
    # Stable, non-identifying hash so we can group repeat views without storing raw text.
    return "h-" + hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:12]


def log_interaction(
    *,
    result: dict,
    action: str,
    final_text: str | None = None,
    sources_expanded: list[str] | None = None,
    ticket_id: str | None = None,
) -> dict:
    """Append one behavioral event to the JSONL log. Returns the record (for tests/UI)."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}; expected one of {sorted(ACTIONS)}")

    draft_body = result.get("draft_body") or result.get("body") or ""
    edit_ratio = None
    if action == "edited_then_sent" and final_text is not None and draft_body:
        # 1.0 = identical, 0.0 = completely rewritten. A passive draft-quality proxy.
        edit_ratio = round(difflib.SequenceMatcher(None, draft_body, final_text).ratio(), 3)

    src = result.get("sources", {})
    record = {
        "ts": _now_iso(),
        "ticket_key": _ticket_key(result.get("ticket_text", ""), ticket_id),
        "category": result.get("category"),
        "band": result.get("band"),
        "mode": result.get("mode"),
        "action": action,
        "escalate_target": result.get("escalate_target"),
        "sources_expanded": sources_expanded or [],
        "n_sources_shown": len(src.get("tickets", [])) + len(src.get("kb", [])),
        "top_sim": result.get("signals", {}).get("top_sim"),
        "draft_edit_ratio": edit_ratio,
        # NOTE: intentionally NO rep id, NO rating, NO free-text survey.
    }

    config.FEEDBACK_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(config.FEEDBACK_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return record


def load_events(path=None) -> list[dict]:
    path = path or config.FEEDBACK_LOG
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def summarize(events: list[dict] | None = None) -> dict:
    """Aggregate the signals Priya actually cares about — acceptance proxy, escalation
    rate, and where escalations cluster (weak categories). No per-rep breakdown."""
    events = events if events is not None else load_events()
    n = len(events)
    if n == 0:
        return {"n": 0}
    used = sum(1 for e in events if e["action"] in ("used_draft", "edited_then_sent"))
    escalated = sum(1 for e in events if e["action"] == "escalated")
    by_cat_escalation: dict[str, int] = {}
    for e in events:
        if e["action"] == "escalated":
            by_cat_escalation[e.get("category")] = by_cat_escalation.get(e.get("category"), 0) + 1
    return {
        "n": n,
        "acceptance_rate": round(used / n, 3),          # % of outputs the team actually used
        "escalation_rate": round(escalated / n, 3),
        "escalations_by_category": dict(sorted(by_cat_escalation.items(), key=lambda kv: -kv[1])),
    }
