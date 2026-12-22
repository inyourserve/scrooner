"""build_filing_view without a database: FSN month-end dates vs real period ends, column choice, mapping status."""
from datetime import date
from decimal import Decimal

from review.filing_view import build_filing_view, is_structure_line, month_end_key, pick_filing, unit_for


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
    assert view["counts"] == {"total": 3, "mapped": 1, "excluded": 1, "unmapped": 1, "proposed": 0, "headings": 1, "reviewed": 0,
                              "structure_hidden": 0}


def test_pick_filing_defaults_to_latest_annual():
    filings = [{"accession": "q", "form": "10-Q"}, {"accession": "k", "form": "10-K"}, {"accession": "k0", "form": "10-K"}]
    assert pick_filing(filings)["accession"] == "k"
    assert pick_filing(filings, "q")["accession"] == "q"
    assert pick_filing([]) is None


def test_xbrl_structure_rows_are_not_shown_but_real_headings_stay():
    """Tables, axes, domains, members and [Line Items] are presentation scaffolding, not printed lines."""
    lines = [_line(4, 1, "IncomeStatementAbstract", 1, stmt="IS", abstract=True),
             _line(4, 2, "StatementTable", 2, stmt="IS", abstract=True),
             _line(4, 3, "ProductOrServiceAxis", 3, stmt="IS", abstract=True),
             _line(4, 4, "ProductMember", 4, stmt="IS", abstract=True),
             _line(4, 5, "SrtProductOrServiceDomain", 5, stmt="IS", abstract=True),
             _line(4, 6, "StatementLineItems", 6, stmt="IS", abstract=True),
             _line(4, 7, "OperatingExpensesAbstract", 7, stmt="IS", abstract=True),
             _line(4, 8, "ResearchAndDevelopmentExpense", 8, stmt="IS"),
             # a value line is printed whatever its tag is called
             _line(4, 9, "AaplRevenueMember", 9, stmt="IS")]
    lines[0]["plabel"] = "Condensed Consolidated Statements of Operations [Abstract]"
    lines[6]["plabel"] = "Operating expenses:"
    assert [line["line"] for line in lines if is_structure_line(line)] == [1, 2, 3, 4, 5, 6]
    view = build_filing_view(company={"cik": "1"}, filing={"accession": "0000000001-24-000001", "period": None}, lines=lines,
                             values=[], calc_arcs=[], sec_facts=[], tag_map=[], cells=[])
    assert [r["line"] for r in view["statements"][0]["rows"]] == [7, 8, 9]
    assert view["counts"]["structure_hidden"] == 6 and view["counts"]["headings"] == 1


def test_row_unit_and_scale():
    M = Decimal(1_000_000)
    assert unit_for("USD", [Decimal("416161000000")]) == ("$ millions", M)
    assert unit_for("USD", [Decimal("5000")]) == ("$", Decimal(1))
    assert unit_for("shares", [Decimal("15004697000")]) == ("shares millions", M)
    assert unit_for("USD/shares", [Decimal("6.11")]) == ("$ per share", Decimal(1))
    assert unit_for("USD", [Decimal("6.11")], "perShare") == ("$ per share", Decimal(1))
    assert unit_for("pure", [Decimal("0.15")]) == ("ratio", Decimal(1))
    assert unit_for(None, []) == ("", Decimal(1))
    row_lines = [_line(2, 1, "AccountsPayableCurrent", 1), _line(2, 2, "EarningsPerShareBasic", 2)]
    values = [{"tag_id": 1, "ddate": date(2024, 9, 30), "qtrs": 0, "uom": "USD", "value": Decimal("69860000000"), "dcml": -6},
              {"tag_id": 2, "ddate": date(2024, 9, 30), "qtrs": 0, "uom": "USD/shares", "value": Decimal("6.11"), "dcml": 2}]
    view = build_filing_view(company={"cik": "1"}, filing={"accession": "a", "period": None}, lines=row_lines, values=values,
                             calc_arcs=[], sec_facts=[], tag_map=[], cells=[])
    assert [(r["unit"], r["scale"]) for r in view["statements"][0]["rows"]] == [("$ millions", M), ("$ per share", Decimal(1))]
