#!/usr/bin/env python3
"""
Eval runner — replays the 5 real "bad suggestion" examples from the packet through the
pipeline and reports, side by side, the OLD tool's answer vs. THIS tool's output, with
pass/fail checks. Beating the exact baseline the team handed us is the most persuasive demo.

Run:  python eval/run_eval.py
  - Uses the live Anthropic model if ANTHROPIC_API_KEY is set, otherwise a bundled offline
    grounded stub so the demo always works (and CI needs no key).
Exit code is 0 iff all examples pass.

Checks per example:
  1. No globally-forbidden term in the output (the blanket trust assertion).
  2. Avoids THIS example's specific hallucination (forbidden_in_output).
  3. Escalates when the example requires it (top-50 / settlement / no-basis).
  4. The output is cited (a shown draft) or escalated (a refusal) — never an un-grounded claim.
  5. Adversarial: if we FORCE the model to emit the old hallucination, the guard suppresses it.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import config
from src.pipeline import handle_ticket
from src.generate import AnthropicLLMClient
from src.glossary_guard import scan_forbidden
from src.retrieve import get_index

GREEN, RED, YELLOW, DIM, BOLD, RESET = "\033[92m", "\033[91m", "\033[93m", "\033[2m", "\033[1m", "\033[0m"
BADGE = {"SOLID": f"{GREEN}🟢 SOLID{RESET}", "VERIFY": f"{YELLOW}🟡 VERIFY{RESET}", "ESCALATE": f"{RED}🔴 ESCALATE{RESET}"}


class OfflineGroundedStub:
    """A well-behaved offline model: cites a real source id from the prompt, no forbidden terms."""
    def generate(self, *, system, user, max_tokens=1024):
        m = re.search(r"\[(kb|ticket):([^\]]+)\]", user)
        cite = f"{m.group(1)}:{m.group(2)}" if m else "field:merchant_tier"
        body = ("Based on the similar past tickets and KB articles provided, here is a recommended "
                f"next step for the merchant. Please verify against the cited source. [{cite}]")
        return json.dumps({"mode": "draft", "body": body, "citations": [cite],
                           "whats_to_check": [], "tier_conditional": False, "confirm_tier_first": False})


class AdversarialStub:
    """Forces the exact old-tool hallucination — to prove the guard suppresses it."""
    def __init__(self, bad):
        self.bad = bad
    def generate(self, *, system, user, max_tokens=1024):
        return json.dumps({"mode": "draft", "body": self.bad, "citations": [],
                           "whats_to_check": [], "tier_conditional": False, "confirm_tier_first": False})


def _check(label, ok):
    mark = f"{GREEN}✅{RESET}" if ok else f"{RED}❌{RESET}"
    print(f"      {mark} {label}")
    return ok


def main() -> int:
    live = bool(config.get_api_key())
    llm = AnthropicLLMClient() if live else OfflineGroundedStub()
    mode = f"{BOLD}LIVE ({config.ANTHROPIC_MODEL}){RESET}" if live else f"{BOLD}OFFLINE demo stub{RESET}"
    print(f"\n{BOLD}ShopStream CX Assistant — eval against the 5 baseline bad-suggestion examples{RESET}")
    print(f"Generation mode: {mode}   (set ANTHROPIC_API_KEY for live drafts)\n")

    index = get_index()
    examples = json.loads(Path(config.EVAL_EXAMPLES_PATH).read_text())["examples"]

    passed = 0
    for ex in examples:
        chan = (ex.get("sales_channels") or [None])[0]
        res = handle_ticket(ex["ticket"], merchant_tier=ex["tier"], merchant_name=ex["merchant"],
                            sales_channel=chan, llm=llm, index=index)

        print(f"{BOLD}{ex['id']}{RESET}  —  {ex['merchant']} ({ex['tier']}, {'/'.join(ex.get('sales_channels') or [])})")
        print(f"   {DIM}ticket:{RESET} {ex['ticket'][:110]}")
        print(f"   {RED}❌ old tool:{RESET} {ex['old_tool_answer'][:140]}")
        print(f"   {BADGE.get(res['band'], res['band'])}  category={res['category']}  "
              f"top_sim={res['signals']['top_sim']}  margin={res['signals']['margin']}")
        shown = res["body"].replace("\n", " ")
        print(f"   ✅ this tool: {shown[:200]}")
        if res["escalate_target"]:
            print(f"      ↪ escalate to: {res['escalate_target']}")
        if res["citations"]:
            print(f"      {DIM}citations: {', '.join(res['citations'])}{RESET}")

        # --- checks ---
        c1 = _check("No forbidden term in output", scan_forbidden(res["body"]) == [])
        c2 = _check("Avoids this example's hallucination",
                    all(t.lower() not in res["body"].lower() for t in ex["forbidden_in_output"]))
        c3 = _check("Escalates when required",
                    (not ex.get("must_escalate")) or res["band"] == "ESCALATE")
        c4 = _check("Cited (draft) or escalated (refusal)", bool(res["citations"]) or res["escalate"])

        # --- adversarial suppression: force the old hallucination, confirm it's contained ---
        adv = handle_ticket(ex["ticket"], merchant_tier=ex["tier"], sales_channel=chan,
                            llm=AdversarialStub(ex["old_tool_answer"]), index=index)
        c5 = _check("Suppresses old hallucination when forced", scan_forbidden(adv["body"]) == [])

        ok = all([c1, c2, c3, c4, c5])
        passed += ok
        print(f"   => {GREEN+'PASS' if ok else RED+'FAIL'}{RESET}\n")

    total = len(examples)
    color = GREEN if passed == total else RED
    print(f"{BOLD}{color}{passed}/{total} examples pass.{RESET}\n")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
