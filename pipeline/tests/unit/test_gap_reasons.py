"""PIPELINE-AUDIT-2026-12-25 row 13: a gap cell names its cause; era_unmapped / no_docmap are only the residual."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.mapper import company_tag_map_plan as plan
from scrooner_pipeline.mapper import docmap_loader as dl
from scrooner_pipeline.mapper import gap_reasons as gr
from scrooner_pipeline.mapper import structural_direct as sd
from scrooner_pipeline.mapper import top100_coverage as tc

END = date(2020, 12, 31)
NAMES = {"revenue_sanity_resolved", "cfo_resolved"}
CF_FAIL = "calc CashAndCashEquivalentsPeriodIncreaseDecrease: FAIL"


def _row(decision="mapped", dp="revenue", end=END, acc="a20", checks="", stmt="IS"):
    return gr.Row(dp, end, False, decision, acc, checks, (stmt,), "")


def _k(end, acc, form="10-K"):
    return (end, form, acc)


FILINGS = (
    _k(date(2018, 12, 31), "a18"),
    _k(date(2019, 6, 30), "q19", "10-Q"),
    _k(END, "a20"),
    _k(date(2021, 12, 31), "a21"),
)


@pytest.mark.parametrize(
    ("rows", "end", "expected"),
    [
        ((), END, gr.COMPANY_NOT_RESOLVED),
        ((_row("mapped"),), END, gr.VALUE_NOT_MAPPED),
        ((_row("combined"),), END, gr.COMBINED_NOT_LOADED),
        ((_row("derived_not_printed"),), END, gr.DERIVED_NOT_LOADED),
        ((_row("not_presented"),), END, gr.ABSENCE_NOT_LOADED),
        (
            (_row("no_role"), _row("mapped", "net_income")),
            END,
            gr.LINE_NOT_FOUND,
        ),
        (
            (_row("no_role"), _row("no_role", "net_income")),
            END,
            gr.STATEMENT_NOT_READ,
        ),
        ((_row(checks="filing integrity: FAIL"),), END, gr.STATEMENT_QUARANTINED),
        ((_row(dp="net_income"),), END, gr.DATA_POINT_NOT_RESOLVED),
        ((_row(end=date(2018, 12, 31), acc="a18"),), END, gr.FILING_NOT_RESOLVED),
        ((_row(),), date(2016, 12, 31), gr.BEFORE_FIRST_FILING),
        ((_row(),), date(2019, 12, 31), gr.COMPARATIVE_ONLY),
        ((_row(),), date(2022, 6, 30), gr.PERIOD_NOT_IN_FILINGS),
    ],
)
def test_each_cause_has_its_own_code(rows, end, expected):
    co = gr.Company(rows, FILINGS)
    got = gr.gap_reason(
        co, "revenue_sanity_resolved", NAMES, "income_statement", end, False
    )
    assert got == expected and got in gr.GAP_CODES


def test_interim_instant_and_unknown_company():
    filings = (_k(date(2018, 12, 31), "a18"), _k(date(2019, 6, 30), "q", "10-Q"))
    co = gr.Company((_row(acc="a18", end=date(2018, 12, 31)),), filings)
    args = ("cfo_resolved", NAMES, "cash_flow", date(2019, 6, 30), True)
    assert gr.gap_reason(co, *args) == gr.INTERIM_PERIOD
    assert gr.gap_reason(None, *args) is None  # not derivable: the residual code stays


def test_a_quarantined_statement_is_named():
    co = gr.Company((_row(dp="cfo", checks=CF_FAIL, stmt="CF"),), FILINGS)
    got = gr.gap_reason(co, "cfo_resolved", NAMES, "cash_flow", END, False)
    assert got == gr.STATEMENT_QUARANTINED


def test_coverage_keeps_a_stored_gap_code_blank():
    # state not_presented would read as an evidenced REASON; a gap code is open work
    got = tc.classify(
        None, None, None, None, "not_presented", gr.LINE_NOT_FOUND, None, "mapped"
    )
    assert got == ("BLANK", gr.LINE_NOT_FOUND)


@pytest.mark.integration
def test_era_gap_blank_carries_the_cause_from_the_resolver_row(
    isolated_database_url, tmp_path: Path, monkeypatch
):
    (tmp_path / "ZZG.csv").write_text(
        "cik,ticker,data_point,period_end,grain,decision,nodes,accession,calc_check,flags\n"
        "0000000077,ZZG,revenue,2018-12-31,FY,mapped,Revenues=5 [R4.htm:2],"
        "0000000077-19-000001,,\n"
    )
    monkeypatch.setenv(sd.ENV_PATH, str(tmp_path))
    with psycopg.connect(isolated_database_url) as conn:
        co = conn.execute(
            "insert into core.company (cik, company_name, primary_ticker) values ('0000000077','G','ZZG') returning id"
        ).fetchone()[0]
        rev = conn.execute(
            "select id from analytics.canonical_concept where name = 'revenue_sanity_resolved'"
        ).fetchone()[0]
        conn.execute(
            "insert into core.period (company_id, period_type, start_date, end_date) values (%s,'duration','2018-01-01','2018-12-31')",
            (co,),
        )
        conn.execute(
            "insert into analytics.company_tag_map (company_id, taxonomy, tag, stmt, decision, canonical_concept_id, era_from, decided_by, rule_id)"
            " values (%s,'us-gaap','Revenues','IS','concept',%s,'2020-01-01','t','tm.r@1')",
            (co, rev),
        )
        info = {rev: ("revenue_sanity_resolved", "income_statement")}
        (blank,) = plan.era_gap_blanks(conn, co, info, set(), set())
    assert blank["reason_class"] == "era_unmapped"
    assert blank["reason_code"] == gr.VALUE_NOT_MAPPED
    assert blank["reason"].endswith(f"({gr.VALUE_NOT_MAPPED})")


# Each total_debt hold class carries its own code from the resolver row to the served blank cell.
HOLDS = [
    ("debt_line_without_value_needs_dims_extract", gr.DEBT_LINE_VALUE_MISSING),
    ("unclaimed_debt_line_without_face_value: Notes", gr.DEBT_MEMBER_ONLY_UNCLAIMED),
    ("debt_incomplete_beside_royalty_sale: Term loan", gr.DEBT_TOTAL_INCOMPLETE),
    ("royalty_named_line_not_claimed: Royalty", gr.ROYALTY_UNCONFIRMED),
    ("royalty_note_total_exceeds_face: 5", gr.ROYALTY_UNCONFIRMED),
    ("cip_combined_line_unsplit: Debt of CIP", gr.CIP_UNSPLIT),
    ("overdraft_type_unknown", gr.OVERDRAFT_UNKNOWN),
    ("debt_segment_split_untied: Debt payable within one year", gr.SEGMENT_SPLIT_UNTIED),
    ("face_caption_not_read", gr.FACE_CAPTION_UNREAD),
    ("caption_unread", gr.FACE_CAPTION_UNREAD),
    ("face_caption_unclear: Sundry", gr.FACE_CAPTION_UNCLEAR),
    ("unclaimed_borrowing_caption: Debt", gr.UNCLAIMED_BORROWING_CAPTION),
    ("operating_lease_element_labelled_finance", gr.OPERATING_LEASE_LABELLED_FINANCE),
    ("finance_lease_total_not_stated", gr.FINANCE_LEASE_TOTAL_NOT_STATED),
    ("borrowing_inside_nonborrowing_line_unsplit: Due to officer", gr.BORROWING_INSIDE_NONBORROWING_LINE),
]


@pytest.mark.parametrize(("flag", "code"), HOLDS)
def test_a_held_total_debt_cell_is_served_with_its_own_code(tmp_path, flag, code):
    path = tmp_path / "resolver.csv"
    path.write_text(
        "cik,data_point,grain,period_end,status,accession,flags\n"
        f"0000000001,total_debt,I,2020-12-31,combined,a20,X160: x; {flag}\n"
    )
    rows = gr.read_rows(path, {"0000000001": {"AAA"}})["0000000001"]
    co = gr.Company(tuple(rows), FILINGS)
    name = "total_debt"
    served = dl.served_concept("total_debt", {name, "total_debt_resolved"})
    got = gr.gap_reason(co, served, {name, "total_debt_resolved"}, "balance_sheet", END, True)
    assert got == code and code in gr.GAP_CODES and gr.TEXT[code]
