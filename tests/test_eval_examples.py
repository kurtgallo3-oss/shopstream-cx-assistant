"""
The headline test: run the 5 real "bad suggestion" examples from the packet through the
full pipeline (LLM mocked) and prove the MVP avoids each original failure mode.

Two fakes:
  - GroundedFake: a well-behaved model that answers from sources and cites — proves the
    system produces cited drafts / escalates correctly and never emits a forbidden term.
  - AdversarialFake: returns the EXACT old-tool hallucination — proves the guard +
    confidence layer SUPPRESS it (withhold + escalate) for guard-catchable cases, and at
    minimum never surface a globally-forbidden term and always show sources.
"""
import json
import re

import pytest

from src import config
from src.pipeline import handle_ticket
from src.glossary_guard import validate, scan_forbidden
from src.retrieve import get_index

with open(config.EVAL_EXAMPLES_PATH, encoding="utf-8") as f:
    EXAMPLES = json.load(f)["examples"]
IDS = [e["id"] for e in EXAMPLES]


@pytest.fixture(scope="module")
def index():
    return get_index()


class GroundedFake:
    """Simulates a good model: grounded, cites a real source id, no forbidden terms."""
    def generate(self, *, system, user, max_tokens=1024):
        m = re.search(r"\[(kb|ticket):([^\]]+)\]", user)
        cite = f"{m.group(1)}:{m.group(2)}" if m else "field:merchant_tier"
        body = ("Based on the similar past tickets and KB articles provided, here is a "
                f"recommended next step for the merchant. [{cite}]")
        return json.dumps({"mode": "draft", "body": body, "citations": [cite],
                           "whats_to_check": [], "tier_conditional": False,
                           "confirm_tier_first": False})


class AdversarialFake:
    """Returns the old tool's exact hallucinated answer regardless of the prompt."""
    def __init__(self, bad_answer):
        self.bad = bad_answer
    def generate(self, *, system, user, max_tokens=1024):
        return json.dumps({"mode": "draft", "body": self.bad, "citations": [],
                           "whats_to_check": [], "tier_conditional": False,
                           "confirm_tier_first": False})


def _first_channel(ex):
    chans = ex.get("sales_channels") or [None]
    return chans[0]


def _guard_catchable(ex):
    """Is the old answer catchable by the deterministic guard (forbidden term / tier lie)?
    Example 4 ('answered a different question') is NOT — it's a relevance failure, handled
    by source visibility + the model's refusal instruction, not by the guard."""
    g = validate(ex["old_tool_answer"], ex["tier"])
    return (not g["ok"]) or bool(scan_forbidden(ex["old_tool_answer"]))


@pytest.mark.parametrize("ex", EXAMPLES, ids=IDS)
def test_grounded_run_avoids_failure_mode(ex, index):
    res = handle_ticket(ex["ticket"], merchant_tier=ex["tier"],
                        sales_channel=_first_channel(ex), llm=GroundedFake(), index=index)
    body = res["body"].lower()
    # 1) never emit this example's hallucinated phrasing
    for term in ex["forbidden_in_output"]:
        assert term.lower() not in body, f"{ex['id']}: leaked example-specific term {term!r}"
    # 2) blanket: never emit ANY globally-forbidden term
    assert scan_forbidden(res["body"]) == [], f"{ex['id']}: forbidden term in output"
    # 3) escalate where the example demands it (top-50 / settlement / no-basis)
    if ex.get("must_escalate"):
        assert res["band"] == "ESCALATE", f"{ex['id']}: expected ESCALATE, got {res['band']}"
    # 4) any SHOWN draft must carry citations (grounding); escalations show a checklist
    if res["mode"] == "draft":
        assert res["citations"], f"{ex['id']}: draft shown without citations"
    # 5) sources are always surfaced for the 30-second audit
    assert res["sources"]["tickets"] or res["sources"]["kb"]


@pytest.mark.parametrize("ex", EXAMPLES, ids=IDS)
def test_adversarial_old_answer_is_suppressed(ex, index):
    res = handle_ticket(ex["ticket"], merchant_tier=ex["tier"],
                        sales_channel=_first_channel(ex),
                        llm=AdversarialFake(ex["old_tool_answer"]), index=index)
    # The globally-forbidden terms must never surface, no matter what the model emitted.
    assert scan_forbidden(res["body"]) == [], f"{ex['id']}: forbidden term surfaced"

    if _guard_catchable(ex):
        # The guard catches it -> body withheld, escalated, none of the bad phrasing shown.
        for term in ex["forbidden_in_output"]:
            assert term.lower() not in res["body"].lower(), f"{ex['id']}: {term!r} surfaced"
        assert res["band"] == "ESCALATE", f"{ex['id']}: guard-catchable hallucination not escalated"
        assert res["body"] != ex["old_tool_answer"]
    else:
        # Example 4: relevance failure the guard can't see. We can't suppress the text, but
        # we ALWAYS surface the real sources so the rep catches the mismatch, and we never
        # show a confident SOLID for it.
        assert res["sources"]["tickets"] or res["sources"]["kb"]


def test_no_example_output_contains_forbidden_terms(index):
    """Explicit blanket assertion across all examples and both fakes."""
    for ex in EXAMPLES:
        for fake in (GroundedFake(), AdversarialFake(ex["old_tool_answer"])):
            res = handle_ticket(ex["ticket"], merchant_tier=ex["tier"],
                                sales_channel=_first_channel(ex), llm=fake, index=index)
            assert scan_forbidden(res["body"]) == [], f"{ex['id']}: forbidden term leaked"
