"""Cross-reference / corroboration: do OTHER retrieved sources confirm the cited one?
Uses the real local embedding model (fast, on-box); no LLM."""
from src.corroborate import corroborate


def _srcs(tickets=None, kb=None):
    return {"tickets": tickets or [], "kb": kb or []}


def test_corroborated_when_another_source_agrees():
    sources = _srcs(tickets=[
        {"id": "T-1", "resolution": "Invoice rose because of a GMV tier transition mid-month plus the one-time platform fee.", "text": ""},
    ])
    senior = [{"id": "sn-bill", "note": "Invoice jumped vs last month = GMV tier transition mid-month plus the one-time platform fee."}]
    out = corroborate(citations=["note:sn-bill"], sources=sources, senior_notes=senior)
    assert out["status"] == "corroborated"
    assert out["count"] >= 1
    assert any(b["id"] == "ticket:T-1" for b in out["by"])


def test_single_source_when_others_are_unrelated():
    sources = _srcs(tickets=[
        {"id": "T-9", "resolution": "Re-paired the Amazon SP-API token after an overnight rotation; sync resumed.", "text": ""},
    ])
    senior = [{"id": "sn-bill", "note": "Invoice jumped = a GMV tier transition plus the one-time platform fee."}]
    out = corroborate(citations=["note:sn-bill"], sources=sources, senior_notes=senior)
    assert out["status"] == "single_source"
    assert out["count"] == 0


def test_none_when_only_a_field_is_cited():
    out = corroborate(citations=["field:merchant_tier"],
                      sources=_srcs(tickets=[{"id": "T-1", "resolution": "x", "text": ""}]))
    assert out["status"] == "none"


def test_single_source_when_no_other_sources_exist():
    senior = [{"id": "sn", "note": "the only source available"}]
    out = corroborate(citations=["note:sn"], sources=_srcs(), senior_notes=senior)
    assert out["status"] == "single_source"


def test_merchant_own_history_can_corroborate():
    claim = "GMV tier transition mid-month plus the one-time platform fee; no billing bug."
    senior = [{"id": "sn-bill", "note": claim}]
    hist = [{"id": "T-5", "resolution": claim}]   # the merchant's own ticket says the same thing
    out = corroborate(citations=["note:sn-bill"], sources=_srcs(), senior_notes=senior, merchant_history=hist)
    assert out["status"] == "corroborated"
    assert any(b["id"] == "mem:T-5" for b in out["by"])


def test_count_grows_with_more_confirmations():
    # More independent sources saying the same thing => higher count (the signal we surface).
    senior = [{"id": "sn-bill", "note": "Invoice jumped = a GMV tier transition plus the one-time platform fee."}]
    tickets = [{"id": f"T-{i}", "resolution": "GMV tier transition mid-month plus the one-time platform fee.", "text": ""} for i in range(4)]
    out = corroborate(citations=["note:sn-bill"], sources=_srcs(tickets=tickets), senior_notes=senior)
    assert out["count"] == 4
