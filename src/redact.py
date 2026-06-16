"""
PII redaction — runs on any ticket text BEFORE it is sent to the external LLM.

Why this exists (design rationale you can defend live):
  The persona states tickets routinely contain merchant tax IDs, bank-account
  references, and end-customer order data, and that raw ticket text must not leave a
  controlled environment as the default pattern. Retrieval/classification already run
  on a LOCAL embedding model (nothing leaves the box). The ONE place text crosses the
  boundary is the draft-generation call to Anthropic — so we scrub identity/financial
  PII right before that call.

What we SCRUB (identity / financial-account PII):
  - emails
  - phone numbers (formatted, e.g. 415-555-1234 / (415) 555-1234)
  - tax IDs / EINs (NN-NNNNNNN)
  - bank-account / routing-style numbers (bare digit runs of 8-17)

What we deliberately PRESERVE (the answer depends on these — over-redaction would make
the draft useless, which is its own failure mode):
  - SKUs            (e.g. ABC-123, MAX-815)  -> contain letters, never matched here
  - order numbers   (e.g. #44918)            -> protected by the '#' lookbehind
  - dollar amounts  (e.g. $1,432, $43,402)   -> protected by the '$' lookbehind; comma
                                                groups are <8 consecutive digits anyway
  - channel names, tiers, statuses, feature names -> plain words, never matched

NOTE ON THE SYNTHETIC DATASET: the provided tickets.csv (synthetic) does not actually
contain emails/phones/tax-IDs/bank numbers, so against this corpus redact() is close to
a no-op on the text while correctly preserving order #s / SKUs / $ amounts. The layer is
built and unit-tested against PII fixtures so it is ready for real production data — and,
as documented in the README, the production-grade fix is a local/VPC model that removes
the cross-boundary tradeoff entirely.

Returns (clean_text, redaction_map) where redaction_map maps each placeholder back to
the original value — so we can report how much was scrubbed (and could un-redact for the
rep's local display if ever needed).
"""
from __future__ import annotations
import re
from collections import defaultdict

# --- Patterns -------------------------------------------------------------------
# Ordered most-specific first so they don't fight each other (email/phone/EIN are
# matched and removed before the generic long-digit-run rule runs).

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# Phone REQUIRES separators (space/dot/dash) between groups, so it never grabs a bare
# integer, an order number, or a plain quantity. Optional leading +1 / 1.
_PHONE = re.compile(
    r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)"
)

# Tax ID / EIN: two digits, dash, seven digits. ISO dates (2025-11-25) don't match.
_TAXID = re.compile(r"(?<!\d)\d{2}-\d{7}(?!\d)")

# Bank account / routing-style: a bare run of 8-17 digits NOT immediately preceded by
# '$' (dollar amount), '#' (order number), or another digit. Catches account/routing
# numbers while leaving $amounts and #orders intact.
_BANK = re.compile(r"(?<![\$#\d])\d{8,17}(?!\d)")

# (label, compiled pattern) in scrub order.
_RULES = [
    ("EMAIL", _EMAIL),
    ("PHONE", _PHONE),
    ("TAXID", _TAXID),
    ("BANKACCT", _BANK),
]


def redact(text: str) -> tuple[str, dict[str, str]]:
    """Scrub identity/financial PII. Returns (clean_text, {placeholder: original})."""
    if not text:
        return text, {}

    redaction_map: dict[str, str] = {}
    counters: dict[str, int] = defaultdict(int)

    def _make_sub(label: str):
        def _repl(match: re.Match) -> str:
            value = match.group(0)
            # Reuse the same placeholder for an identical value (so [EMAIL_1] is stable
            # if the same address appears twice — keeps the redacted text readable).
            for ph, original in redaction_map.items():
                if original == value and ph.startswith(f"[{label}"):
                    return ph
            counters[label] += 1
            placeholder = f"[{label}_{counters[label]}]"
            redaction_map[placeholder] = value
            return placeholder
        return _repl

    for label, pattern in _RULES:
        text = pattern.sub(_make_sub(label), text)

    return text, redaction_map


def redaction_summary(redaction_map: dict[str, str]) -> dict[str, int]:
    """Count redactions by type (for the UI's 'scrubbed N items before sending' note)."""
    summary: dict[str, int] = defaultdict(int)
    for placeholder in redaction_map:
        label = placeholder.strip("[]").rsplit("_", 1)[0]
        summary[label] += 1
    return dict(summary)
