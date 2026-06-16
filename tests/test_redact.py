"""Redaction: scrub identity/financial PII, preserve the operational entities the answer
depends on. The synthetic corpus lacks real PII, so we test against fixtures (the layer is
built for production data, where the persona says tax IDs / bank refs / emails DO appear)."""
from src.redact import redact, redaction_summary


# --- SCRUBBED ------------------------------------------------------------------
def test_email_scrubbed():
    clean, m = redact("Reach the merchant at jane.doe@example.com for confirmation.")
    assert "jane.doe@example.com" not in clean
    assert "[EMAIL_1]" in clean and m["[EMAIL_1]"] == "jane.doe@example.com"


def test_taxid_scrubbed():
    clean, _ = redact("Their EIN on file is 12-3456789 per the W-9.")
    assert "12-3456789" not in clean


def test_bank_account_scrubbed():
    clean, _ = redact("Deposit to account 123456789012 routing 021000021.")
    assert "123456789012" not in clean and "021000021" not in clean


def test_phone_scrubbed():
    for raw in ["call 415-555-1234", "call (415) 555-1234", "call +1 415.555.1234"]:
        clean, _ = redact(raw)
        assert "555" not in clean, f"phone leaked in {raw!r}: {clean!r}"


# --- PRESERVED (over-redaction is its own failure mode) ------------------------
def test_sku_preserved():
    clean, _ = redact("SKU ABC-123 and MAX-815 oversold on Walmart.")
    assert "ABC-123" in clean and "MAX-815" in clean


def test_order_number_preserved():
    clean, _ = redact("Order #44918 routed to NJ instead of LA.")
    assert "#44918" in clean


def test_dollar_amount_preserved():
    clean, _ = redact("We're short $1,432 and they expected $43,402.00.")
    assert "$1,432" in clean and "$43,402.00" in clean


def test_channel_and_tier_preserved():
    clean, _ = redact("Walmart deposit for the Growth-tier merchant via Target+.")
    assert "Walmart" in clean and "Growth" in clean and "Target+" in clean


# --- map / summary -------------------------------------------------------------
def test_map_and_summary():
    clean, m = redact("email a@b.com, EIN 99-1234567, phone 212-555-0100")
    assert len(m) == 3
    summary = redaction_summary(m)
    assert summary.get("EMAIL") == 1 and summary.get("TAXID") == 1 and summary.get("PHONE") == 1


def test_empty_input():
    assert redact("") == ("", {})
