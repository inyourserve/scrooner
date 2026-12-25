"""The literals of audit 2026-12-25 row 31 are data now: the listed companies behave as before, and a company given the
same rule row is handled by the same code path."""

from decimal import Decimal

import pytest
from scrooner_pipeline.common import company_rules
from scrooner_pipeline.company_master import history, market_price, sector_bucket
from scrooner_pipeline.mapper import quick_ratio_evidence
from scrooner_pipeline.normalizer import facts

FINANCIALS = [
    "0000849145",
    "0001141391",
    "0001408198",
    "0001633917",
    "0001101433",
    "0001662991",
    "0001192323",
    "0001403161",
    "0001365135",
]
MOCK = {
    "0000019617": "210",
    "0000320187": "75",
    "0000320193": "220",
    "0000789019": "430",
    "0000895728": "45",
    "0001046179": "190",
    "0001287750": "21",
    "0001512673": "75",
    "0001652044": "175",
    "0001713445": "110",
}


def test_listed_companies_are_unchanged():
    assert facts.FACT_EXTRACTION_EXCLUDED_CIKS == {"0001046179", "0000895728"}
    for cik in FINANCIALS:
        assert sector_bucket.classify_sector("7389", cik) == (
            "Financials",
            "sic_7389_financials_override",
        )
    assert set(sector_bucket.SECTOR_OVERRIDES) == set(FINANCIALS)
    assert market_price.MOCK_BASE_PRICE == {c: Decimal(v) for c, v in MOCK.items()}
    assert history.CONFIRMED_TICKER_PROXY_CIKS == {"0001512673"}
    assert list(quick_ratio_evidence.CONTRACT_ASSET_NOTE_READ) == ["0000029989"]
    assert (
        "0000029989-17-000004"
        in quick_ratio_evidence.CONTRACT_ASSET_NOTE_READ["0000029989"]
    )
    keep = company_rules.rows("total_debt_fixes.keep_prior_row_on_difference")
    assert [r["value"] for r in keep.values()] == ["MSFT"]


def test_a_company_without_a_row_is_unaffected():
    assert sector_bucket.classify_sector("7389", "0000000001")[0] == "Other"
    assert (
        market_price.generate_mock_prices("0000000001", market_price.date(2026, 1, 5))
        == []
    )


def test_a_new_sector_row_is_applied_by_the_same_path(monkeypatch):
    row = {"value": "Financials", "reason": "test_override"}
    monkeypatch.setitem(sector_bucket.SECTOR_OVERRIDES, "0000000001", row)
    assert sector_bucket.classify_sector("7389", "0000000001") == (
        "Financials",
        "test_override",
    )


def test_a_new_exclusion_row_is_applied_by_the_same_path(monkeypatch):
    monkeypatch.setattr(
        facts, "FACT_EXTRACTION_EXCLUDED_CIKS", frozenset({"0000000001"})
    )

    class Storage:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(facts, "SupabaseStorageClient", Storage)
    monkeypatch.setattr(
        facts, "normalize_facts_for_cik", lambda *a, **k: pytest.fail("extracted")
    )
    result = facts.normalize_facts(None, {"0000000001"})
    assert result["excluded"] == ["0000000001"]
