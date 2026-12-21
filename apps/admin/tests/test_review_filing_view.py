"""build_filing_view without a database: FSN month-end dates vs real period ends, column choice, mapping status."""
from datetime import date
from decimal import Decimal

from review.filing_view import build_filing_view, month_end_key, pick_filing


def test_month_end_key_rounds_to_the_nearest_month_end():
    assert month_end_key(date(2026, 9, 26)) == date(2026, 9, 30)
    assert month_end_key(date(2024, 10, 1)) == date(2024, 9, 30)  # 52/53-week year ending just after the month
    assert month_end_key(date(2025, 12, 31)) == date(2025, 12, 31)
    assert month_end_key(date(2026, 1, 3)) == date(2025, 12, 31)


def _line(report, line, tag, tag_id, stmt="BS", abstract=False):
    return {"report": report, "shortname": "BALANCE SHEETS", "stmt": stmt, "line": line, "inpth": False, "plabel": tag,
            "negating": False, "tag_id": tag_id, "tag": tag, "custom": False, "abstract": abstract}


def test_real_period_end_after_month_end_matches_fsn_and_sparse_columns_drop():
    lines = [_line(2, 1, "AccountsPayableCurrent", 1), _line(2, 2, "LiabilitiesCurrent", 2), _line(2, 3, "StockholdersEquity", 3),
             _line(2, 4, "Heading", 4, abstract=True)]
    fsn_end = date(2024, 9, 30)
    values = [
        {"tag_id": 1, "ddate": fsn_end, "qtrs": 0, "uom": "USD", "value": Decimal("100"), "dcml": -6},
        {"tag_id": 2, "ddate": fsn_end, "qtrs": 0, "uom": "USD", "value": Decimal("300"), "dcml": -6},
        {"tag_id": 3, "ddate": fsn_end, "qtrs": 0, "uom": "USD", "value": Decimal("50"), "dcml": -6},
        {"tag_id": 1, "ddate": date(2023, 9, 30), "qtrs": 0, "uom": "USD", "value": Decimal("90"), "dcml": -6},
        {"tag_id": 2, "ddate": date(2023, 9, 30), "qtrs": 0, "uom": "USD", "value": Decimal("280"), "dcml": -6},
        # equity balance at an older date only one tag carries: must not become a balance sheet column
        {"tag_id": 3, "ddate": date(2021, 9, 30), "qtrs": 0, "uom": "USD", "value": Decimal("40"), "dcml": -6},
    ]
    real_end = date(2024, 10, 1)
    sec = [{"tag": "AccountsPayableCurrent", "start_date": None, "end_date": real_end, "period_type": "instant", "value": Decimal("100"), "is_authoritative": True},
           {"tag": "LiabilitiesCurrent", "start_date": None, "end_date": real_end, "period_type": "instant", "value": Decimal("301"), "is_authoritative": True}]
    tag_map = [{"tag": "AccountsPayableCurrent", "stmt": "BS", "decision": "concept", "data_point": "accounts_payable", "parent_data_point": None,
                "era_from": date(2010, 1, 1), "era_to": None},
               {"tag": "StockholdersEquity", "stmt": "BS", "decision": "excluded", "data_point": None, "parent_data_point": None,
                "era_from": date(2010, 1, 1), "era_to": None, "reason_class": "x"}]
    cells = [{"company_id": 1, "data_point": "accounts_payable", "grain": "I", "period_end": real_end, "shown_value": Decimal("100")}]
    view = build_filing_view(company={"cik": "1"}, filing={"accession": "0000000001-24-000001", "period": real_end}, lines=lines,
                             values=values, calc_arcs=[{"parent_tag": "LiabilitiesCurrent", "child_tag": "AccountsPayableCurrent"}],
                             sec_facts=sec, tag_map=tag_map, cells=cells)
    bs = view["statements"][0]
    assert [c["ddate"] for c in bs["columns"]] == [fsn_end, date(2023, 9, 30)]
    ap, lc, eq, heading = bs["rows"]
    assert ap["cells"][0]["sec_state"] == "match" and ap["cells"][0]["served"]["shown_value"] == Decimal("100") and ap["cells"][0]["served_matches"]
    assert lc["cells"][0]["sec_state"] == "differs" and lc["status"] == "unmapped"
    assert eq["status"] == "excluded" and heading["status"] == "heading" and ap["depth"] == 1
    assert view["counts"] == {"total": 3, "mapped": 1, "excluded": 1, "unmapped": 1, "proposed": 0, "headings": 1, "reviewed": 0}


def test_pick_filing_defaults_to_latest_annual():
    filings = [{"accession": "q", "form": "10-Q"}, {"accession": "k", "form": "10-K"}, {"accession": "k0", "form": "10-K"}]
    assert pick_filing(filings)["accession"] == "k"
    assert pick_filing(filings, "q")["accession"] == "q"
    assert pick_filing([]) is None
