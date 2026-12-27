"""Every Reviewer Desk warehouse query run as real SQL against a Postgres fixture database.

Needs SCROONER_TEST_DATABASE_URL (the same variable the repo's CI sets for its Postgres 16 service). The test creates a
throwaway database next to it, builds the minimal pipeline tables the desk reads (column names as in the pipeline
migrations 0114/0118/0122/0130/0132/0140), loads a tiny company, runs each query and drops the database.
"""
import os
import uuid
from datetime import date
from decimal import Decimal

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import sql  # noqa: E402

from review.filing_view import build_filing_view, load_filing_view, pick_filing  # noqa: E402
from review.warehouse import Warehouse, WarehouseUnavailable  # noqa: E402

BASE_URL = os.getenv("SCROONER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="SCROONER_TEST_DATABASE_URL not set (CI Postgres service)")

SCHEMA = """
create schema core; create schema analytics; create schema fsn;
create table core.company (id bigint primary key, cik text, company_name text, display_name text, primary_ticker text,
    fiscal_year_end text, sector text);
create table core.concept (id bigint primary key, taxonomy text, tag text);
create table core.unit (id bigint primary key, unit_name text);
create table core.period (id bigint primary key, company_id bigint, start_date date, end_date date, period_type text,
    fiscal_year int, fiscal_period text);
create table core.filing (id bigint primary key, company_id bigint, accession_number text unique, form text);
create table core.fact (id bigint primary key, company_id bigint, concept_id bigint, unit_id bigint, period_id bigint,
    filing_id bigint, value numeric, is_authoritative boolean);
create table analytics.canonical_concept (id bigint primary key, name text, statement text);
create table analytics.statement_line (id bigint primary key, statement text, display_order int, display_label text,
    canonical_concept_id bigint);
create table analytics.cell_display_state (company_id bigint, data_point text, period_end date, grain text, display text,
    hide_class text, evidence_accession text, evidence text, r_page text, resolver_version text, run_id text,
    updated_at timestamptz default now(), badge text, value numeric, canonical_fact_id bigint,
    primary key (company_id, data_point, period_end, grain));
create table analytics.cell_proof (id bigint primary key, company_id bigint, data_point_name text, period_grain text,
    period_start date, period_end date, basis text, shown_value numeric, shown_tag text, shown_accession text,
    position_value numeric, position_tag text, position_accession text, position_source text, fsn_set text, fsn_stmt text,
    fsn_line int, fsn_label text, fsn_calc_parent text, position_is_expected_line boolean, face_value numeric,
    face_report text, face_label text, face_scale numeric, checks jsonb default '{}', verdict text, reason_code text,
    reason_text text, rule_id text, detector_version text, proved_at timestamptz);
create table analytics.display_cell_certificate (id bigint primary key, company_id bigint, data_point text, period_end date,
    grain text, evidence text, result text, certified_at timestamptz, approver text, invalidated_at timestamptz,
    invalidated_reason text);
create table analytics.company_tag_map (id bigint primary key, company_id bigint, taxonomy text, tag text, stmt text,
    decision text, canonical_concept_id bigint, parent_concept_id bigint, sign smallint default 1, components text[],
    serve_note text, reason_class text, reason text, era_from date, era_to date, rule_id text, decided_by text);
create table fsn.filing (id bigint primary key, accession text unique, company_id bigint, cik text, form text, period date,
    fy int, fp text, filed date, accepted timestamptz, amendment boolean default false, fsn_set text);
create table fsn.report (filing_id bigint, report int, rfile text, menucat text, shortname text, longname text,
    primary key (filing_id, report));
create table fsn.tag (id bigint primary key, tag text, version text, custom boolean, abstract boolean, datatype text,
    iord text, crdr text, tlabel text);
create table fsn.dim (id bigint primary key, dimh text unique);
create table fsn.line (id bigint primary key, filing_id bigint, report int, line int, stmt text, inpth boolean,
    tag_id bigint, plabel text, negating boolean);
create table fsn.value (id bigint primary key, filing_id bigint, company_id bigint, tag_id bigint, ddate date, qtrs smallint,
    uom text, dim_id bigint, iprx smallint default 0, coreg text default '', value numeric, dcml smallint);
create table fsn.calc_arc (filing_id bigint, grp int, arc int, parent_tag_id bigint, child_tag_id bigint, weight smallint);
"""

ACC = "0000320193-25-000079"
FY = date(2025, 9, 27)  # real period end (SEC API, served cells)
PRIOR = date(2024, 9, 28)
FSN_FY = date(2025, 9, 30)  # FSN ddate: the same period rounded to the month end
FSN_PRIOR = date(2024, 9, 30)

DATA = f"""
insert into core.company values (3, '0000320193', 'Apple Inc.', null, 'AAPL', '0927', 'Tech'), (9, '0000019617', 'JPMorgan', null, 'JPM', '1231', 'Bank');
insert into analytics.canonical_concept values (1, 'revenue', 'income_statement'), (2, 'accounts_payable', 'balance_sheet'),
    (3, 'cost_of_revenue', 'income_statement');
insert into analytics.statement_line values (1, 'income_statement', 10, 'Revenue', 1);
insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, evidence_accession, r_page, hide_class) values
    (3, 'revenue', '{FY}', 'FY', 'SHOWN_VALUE', '{ACC}', 'R4.htm', null),
    (3, 'accounts_payable', '{FY}', 'I', 'SHOWN_VALUE', '{ACC}', 'R2.htm', null),
    (3, 'cost_of_revenue', '{FY}', 'FY', 'HIDDEN_YEAR', '{ACC}', null, 'pre_filing'),
    (9, 'revenue', '{FY}', 'FY', 'OPEN', null, null, null);
insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class, evidence) values
    (9, 'cost_of_revenue', '{FY}', 'FY', 'HIDDEN_ROW', 'non_usd_reporting',
     'Reporting currency not yet verified: a non-USD fact sits beside USD figures'),
    (9, 'accounts_payable', '{FY}', 'I', 'HIDDEN_ROW', 'non_usd_reporting',
     'Reported in a non-USD currency (V1 serves USD only): CAD');
insert into analytics.cell_proof (id, company_id, data_point_name, period_grain, period_start, period_end, basis, shown_value,
    shown_tag, shown_accession, position_value, position_tag, position_accession, fsn_stmt, fsn_line, fsn_label, verdict, rule_id,
    detector_version, proved_at, checks) values
    (10, 3, 'revenue', 'FY', '2024-09-29', '{FY}', 'latest', 416161000000.12, 'Revenues', '{ACC}', 416161000000.12, 'Revenues', '{ACC}', 'IS', 1, 'Net sales', 'PROVEN', 'proof.cell_proof@1', 'v1', '2026-11-01', '{{"unit_scale": {{"dcml": -6, "uom": "USD", "status": "pass"}}}}'),
    (11, 3, 'revenue_resolved', 'FY', '2024-09-29', '{FY}', 'latest', 1, 'X', '{ACC}', 1, 'X', '{ACC}', 'IS', 1, 'x', 'UNCHECKED', 'proof.cell_proof@1', 'v1', '2026-12-01', '{{}}'),
    (12, 3, 'accounts_payable_resolved', 'I', '{FY}', '{FY}', 'latest', 69860000000, 'AccountsPayableCurrent', '{ACC}', 69860000000, 'AccountsPayableCurrent', '{ACC}', 'BS', 2, 'Accounts payable', 'PROVEN', 'proof.cell_proof@1', 'v1', '2026-11-01', '{{}}');
insert into analytics.display_cell_certificate values (1, 3, 'revenue', '{FY}', 'FY', 'drawn', 'MATCH', '2026-11-20', 'ritwik', null, null);
insert into analytics.company_tag_map (id, company_id, taxonomy, tag, stmt, decision, canonical_concept_id, era_from, rule_id, decided_by) values
    (1, 3, 'us-gaap', 'Revenues', 'IS', 'concept', 1, '2010-01-01', 'company_tag_map.select@1', 'agent'),
    (2, 3, 'us-gaap', 'AccountsPayableCurrent', 'BS', 'concept', 2, '2010-01-01', 'company_tag_map.select@1', 'agent'),
    (3, 3, 'us-gaap', 'OtherAssetsCurrent', 'BS', 'excluded', null, '2010-01-01', 'company_tag_map.select@1', 'agent');
insert into fsn.filing values (100, '{ACC}', 3, '0000320193', '10-K', '{FY}', 2025, 'FY', '2025-10-31', '2025-10-31', false, '2025m10'),
    (101, '0000320193-25-000073', 3, '0000320193', '10-Q', '2025-06-28', 2025, 'Q3', '2025-08-01', '2025-08-01', false, '2025q3');
insert into fsn.report values (100, 2, 'H', 'S', 'BALANCE SHEETS', null), (100, 4, 'H', 'S', 'STATEMENTS OF OPERATIONS', null), (100, 9, 'H', 'N', 'Notes', null);
insert into fsn.tag values (1, 'Revenues', 'us-gaap/2025', false, false, 'monetary', 'D', 'C', 'Revenues'),
    (2, 'AccountsPayableCurrent', 'us-gaap/2025', false, false, 'monetary', 'I', 'C', 'AP'),
    (3, 'OtherAssetsCurrent', 'us-gaap/2025', false, false, 'monetary', 'I', 'D', 'Other'),
    (4, 'AaplCustomThing', '{ACC}', true, false, 'monetary', 'I', 'D', 'Custom'),
    (5, 'LiabilitiesCurrent', 'us-gaap/2025', false, false, 'monetary', 'I', 'C', 'LC'),
    (6, 'LiabilitiesAbstract', 'us-gaap/2025', false, true, null, null, null, 'Liabilities');
insert into fsn.dim values (1, '0x00000000'), (2, '0xabc');
insert into fsn.line values (1, 100, 4, 1, 'IS', false, 1, 'Net sales', false),
    (2, 100, 2, 1, 'BS', false, 3, 'Other current assets', false),
    (3, 100, 2, 2, 'BS', false, 6, 'Liabilities:', false),
    (4, 100, 2, 3, 'BS', false, 2, 'Accounts payable', false),
    (5, 100, 2, 4, 'BS', false, 4, 'Vendor non-trade payables', false),
    (6, 100, 2, 5, 'BS', false, 5, 'Total current liabilities', false),
    (7, 100, 9, 1, 'BS', false, 1, 'not a statement report', false);
insert into fsn.value (id, filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, dcml) values
    (1, 100, 3, 1, '{FSN_FY}', 4, 'USD', 1, 416161000000.12, -6),
    (2, 100, 3, 1, '{FSN_PRIOR}', 4, 'USD', 1, 391035000000, -6),
    (3, 100, 3, 1, '{FSN_FY}', 4, 'USD', 2, 5, -6),
    (4, 100, 3, 2, '{FSN_FY}', 0, 'USD', 1, 69860000000, -6),
    (5, 100, 3, 3, '{FSN_FY}', 0, 'USD', 1, 14585000000, -6),
    (6, 100, 3, 4, '{FSN_FY}', 0, 'USD', 1, 12000000000, -6),
    (7, 100, 3, 5, '{FSN_FY}', 0, 'USD', 1, 165631000000, -6);
insert into fsn.calc_arc values (100, 1, 1, 5, 2, 1), (100, 1, 2, 5, 4, 1);
insert into core.concept values (1, 'us-gaap', 'Revenues'), (2, 'us-gaap', 'AccountsPayableCurrent');
insert into core.unit values (1, 'usd');
insert into core.period values (1, 3, '2024-09-29', '{FY}', 'duration', 2025, 'FY'), (2, 3, '{FY}', '{FY}', 'instant', 2025, 'FY');
insert into core.filing values (1, 3, '{ACC}', '10-K');
insert into core.fact values (1, 3, 1, 1, 1, 1, 416161000000.12, true), (2, 3, 2, 1, 2, 1, 69000000000, true);
"""


@pytest.fixture(scope="module")
def wh():
    name = f"review_desk_fixture_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(BASE_URL, autocommit=True)
    admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    url = psycopg.conninfo.make_conninfo(BASE_URL, dbname=name)
    conn = psycopg.connect(url, autocommit=True)
    try:
        conn.execute(SCHEMA)
        conn.execute(DATA)
        yield Warehouse(connection=conn, timeout_ms=10_000)
    finally:
        conn.close()
        admin.execute(sql.SQL("drop database {}").format(sql.Identifier(name)))
        admin.close()


def test_queries_run_read_only(wh):
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        wh.rows("insert into core.unit values (99, 'x')")


def test_search_and_served_companies(wh):
    assert [r["ticker"] for r in wh.search_companies("aapl")] == ["AAPL"]
    hit = wh.search_companies("320193")[0]
    assert hit["company_id"] == 3 and hit["served"] and hit["has_fsn"]
    jpm = wh.search_companies("JPMorgan")[0]
    assert not jpm["served"] and not jpm["has_fsn"]
    served = wh.served_companies()
    assert [(r["ticker"], r["served_cells"], r["is_cells"], r["bs_cells"]) for r in served] == [("AAPL", 2, 1, 1)]
    assert wh.certified_companies().keys() == {3}
    assert [r["ticker"] for r in wh.served_companies(company_ids={3})] == ["AAPL"]
    assert wh.served_companies(company_ids=[999]) == []
    assert wh.served_companies(company_ids=[]) == []


def test_statement_timeout_becomes_warehouse_unavailable(wh):
    fast = Warehouse(connection=wh._connection, timeout_ms=1000)  # own instance: the fixture is shared
    with pytest.raises(WarehouseUnavailable, match="took too long"):
        fast.rows("select pg_sleep(2)")
    assert wh.rows("select 1 as one") == [{"one": 1}]  # the connection is usable after the cancelled batch


def test_company_cells_take_the_exact_name_proof_and_keep_decimal(wh):
    cells = {(c["data_point"], c["grain"]): c for c in wh.company_cells(3)}
    revenue = cells[("revenue", "FY")]
    assert revenue["proof_id"] == 10 and revenue["shown_value"] == Decimal("416161000000.12")
    assert isinstance(revenue["shown_value"], Decimal)
    assert revenue["display_label"] == "Revenue" and revenue["statement"] == "income_statement"
    assert cells[("accounts_payable", "I")]["proof_id"] == 12  # only a _resolved proof exists
    assert cells[("cost_of_revenue", "FY")]["proof_id"] is None and cells[("cost_of_revenue", "FY")]["display"] == "HIDDEN_YEAR"


def test_cell_detail_certificate_and_neighbours(wh):
    cell = wh.cell(3, "revenue", "FY", FY)
    assert cell["ticker"] == "AAPL" and cell["pipeline_verdict"] == "PROVEN" and cell["checks"]["unit_scale"]["dcml"] == -6
    assert wh.cell_certificate(3, "revenue", "FY", FY)["evidence"] == "drawn"
    n = wh.statement_neighbours(ACC, "BS", 3, "AccountsPayableCurrent", FY, "I", window=2)
    assert n["report"]["number"] == 2 and n["report"]["r_page"] == "R2.htm"
    assert [(r["line"], r["is_anchor"]) for r in n["lines"]] == [(1, False), (2, False), (3, True), (4, False), (5, False)]
    assert n["lines"][2]["value"] == Decimal("69860000000")


def test_filing_view_three_layers(wh):
    filings = wh.company_filings(3)
    assert [f["form"] for f in filings] == ["10-K", "10-Q"]
    lines = wh.filing_statement_lines(100)
    assert {line["report"] for line in lines} == {2, 4}  # notes report (menucat N) excluded
    values = wh.filing_values(100, sorted({line["tag_id"] for line in lines}))
    assert all(v["value"] != 5 for v in values)  # dimensional value excluded
    view = build_filing_view(company=wh.company(3), filing=filings[0], lines=lines, values=values,
                             calc_arcs=wh.filing_calc_parents(100), sec_facts=wh.sec_filing_facts(3, ACC),
                             tag_map=wh.company_tag_map(3), cells=wh.company_cells(3))
    assert view["counts"] == {"total": 5, "mapped": 2, "excluded": 1, "unmapped": 2, "proposed": 0, "headings": 1, "reviewed": 0,
                              "structure_hidden": 0}
    bs = next(s for s in view["statements"] if s["stmt"] == "BS")
    ap = next(r for r in bs["rows"] if r["tag"] == "AccountsPayableCurrent")
    assert ap["status"] == "mapped" and ap["data_points"] == ["accounts_payable"] and ap["calc_parent"] == "LiabilitiesCurrent"
    assert ap["depth"] == 1
    assert ap["cells"][0]["sec_state"] == "differs"  # SEC API 69.0bn vs filing 69.86bn
    assert ap["cells"][0]["served"]["shown_value"] == Decimal("69860000000") and ap["cells"][0]["served_matches"]
    custom = next(r for r in bs["rows"] if r["tag"] == "AaplCustomThing")
    assert custom["status"] == "unmapped" and custom["custom"]
    is_ = next(s for s in view["statements"] if s["stmt"] == "IS")
    assert [c["label"] for c in is_["columns"]] == [f"FY to {FSN_FY.isoformat()}", f"FY to {FSN_PRIOR.isoformat()}"]
    assert is_["rows"][0]["cells"][0]["sec_state"] == "match"
    assert view["links"]["index"].endswith("/320193/000032019325000079/0000320193-25-000079-index.htm")


def test_sampling_population(wh):
    pop = wh.served_population()
    assert {(r["data_point"], r["pipeline_verdict"]) for r in pop} == {("revenue", "PROVEN"), ("accounts_payable", "PROVEN")}
    assert wh.served_population(statements=["balance_sheet"])[0]["data_point"] == "accounts_payable"
    assert wh.served_population(company_ids=[9]) == []
    assert {r["data_point"] for r in wh.data_point_catalog()} == {"revenue", "accounts_payable", "cost_of_revenue"}


def test_revenue_sanity_resolved_proof_serves_the_revenue_cell(wh):
    """The pipeline names some revenue proofs `revenue_sanity_resolved` (analytics.shown_cell maps them to revenue)."""
    wh._connection.execute("set default_transaction_read_only = off")
    with wh._connection.transaction():
        wh._connection.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display) values (3, 'revenue', %s, 'FY', 'SHOWN_VALUE')",
            [PRIOR])
        wh._connection.execute(
            "insert into analytics.cell_proof (id, company_id, data_point_name, period_grain, period_start, period_end, basis, shown_value, verdict, rule_id, detector_version, proved_at) "
            "values (20, 3, 'revenue_sanity_resolved', 'FY', '2023-10-01', %s, 'latest', 391035000000, 'PROVEN', 'proof.cell_proof@1', 'v1', now())",
            [PRIOR])
    try:
        cells = {(c["data_point"], c["period_end"]): c for c in wh.company_cells(3)}
        assert cells[("revenue", PRIOR)]["proof_id"] == 20
        assert cells[("revenue", FY)]["proof_id"] == 10  # the exact-name proof still wins where it exists
        assert wh.cell(3, "revenue", "FY", PRIOR)["proof_id"] == 20
        assert {r["period_end"]: r["pipeline_verdict"] for r in wh.served_population() if r["data_point"] == "revenue"}[PRIOR] == "PROVEN"
    finally:
        with wh._connection.transaction():
            wh._connection.execute("delete from analytics.cell_proof where id = 20")
            wh._connection.execute("delete from analytics.cell_display_state where company_id = 3 and data_point = 'revenue' and period_end = %s", [PRIOR])


NOTE_ROWS = f"""
insert into analytics.canonical_concept values (4, 'amortization_of_intangibles', 'income_statement');
insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, evidence_accession, r_page) values
    (3, 'amortization_of_intangibles', '{FY}', 'FY', 'SHOWN_VALUE', '{ACC}', 'R9.htm'),
    (3, 'amortization_of_intangibles', '{PRIOR}', 'FY', 'SHOWN_VALUE', '{ACC}', 'R77.htm'),
    (3, 'amortization_of_intangibles', '2023-09-30', 'FY', 'SHOWN_VALUE', '0000320193-23-000106', 'R9.htm');
insert into analytics.cell_proof (id, company_id, data_point_name, period_grain, period_start, period_end, basis, shown_value,
    shown_tag, shown_accession, verdict, rule_id, detector_version, proved_at) values
    (30, 3, 'amortization_of_intangibles', 'FY', '2024-09-29', '{FY}', 'latest', 1000000000, 'AmortizationOfIntangibleAssets', '{ACC}', 'PROVEN', 'r', 'v1', now());
insert into fsn.tag values (7, 'IntangibleAssetsTable', 'aapl', true, true, null, null, null, 'T'),
    (8, 'FiniteLivedIntangibleAssetsByMajorClassAxis', 'us-gaap/2025', false, true, null, null, null, 'A'),
    (9, 'TechnologyBasedIntangibleAssetsMember', 'us-gaap/2025', false, true, null, null, null, 'M'),
    (10, 'AmortizationOfIntangibleAssets', 'us-gaap/2025', false, false, 'monetary', 'D', 'D', 'Amortization'),
    (11, 'FiniteLivedIntangibleAssetsLineItems', 'us-gaap/2025', false, true, null, null, null, 'L'),
    (12, 'IntangibleAssetsAbstract', 'us-gaap/2025', false, true, null, null, null, 'Intangibles');
insert into fsn.line values (8, 100, 9, 2, 'UN', false, 7, 'Intangible Assets [Table]', false),
    (9, 100, 9, 3, 'UN', false, 8, 'Finite-Lived Intangible Assets by Major Class [Axis]', false),
    (10, 100, 9, 4, 'UN', false, 9, 'Technology [Member]', false),
    (11, 100, 9, 5, 'UN', false, 11, 'Finite-Lived Intangible Assets [Line Items]', false),
    (12, 100, 9, 6, 'UN', false, 12, 'Intangible assets:', false),
    (13, 100, 9, 7, 'UN', false, 10, 'Amortization expense', false);
insert into fsn.value (id, filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, dcml) values
    (20, 100, 3, 10, '{FSN_FY}', 4, 'USD', 1, 1000000000, -6),
    (21, 100, 3, 10, '{FSN_PRIOR}', 4, 'USD', 1, 900000000, -6),
    (22, 100, 3, 10, '{FSN_FY}', 4, 'USD', 2, 7, -6);
"""
NOTE_CLEANUP = """
delete from analytics.canonical_concept where id = 4;
delete from analytics.cell_display_state where data_point = 'amortization_of_intangibles';
delete from analytics.cell_proof where id = 30;
delete from fsn.tag where id between 7 and 12;
delete from fsn.line where id between 8 and 13;
delete from fsn.value where id between 20 and 22;
"""


def test_cell_table_uses_the_note_table_the_r_page_points_to(wh):
    """A cell with no FSN position (served from a note page) shows that note table's lines, structure rows dropped,
    the served tag's line highlighted; a missing report or filing says so."""
    wh._connection.execute("set default_transaction_read_only = off")
    with wh._connection.transaction():
        wh._connection.execute(NOTE_ROWS)
    try:
        table = wh.cell_table(3, "amortization_of_intangibles", "FY", FY)
        assert table["status"] == "found" and table["source"] == "r_page" and table["report"]["number"] == 9
        assert [line["plabel"] for line in table["lines"]] == ["not a statement report", "Intangible assets:", "Amortization expense"]
        assert table["structure_hidden"] == 4
        anchor = [line for line in table["lines"] if line["is_anchor"]]
        assert [a["tag"] for a in anchor] == ["AmortizationOfIntangibleAssets"] and table["anchor_found"]
        assert [c["ddate"] for c in table["columns"]] == [FSN_FY, FSN_PRIOR] and table["columns"][0]["own"]
        assert anchor[0]["values"] == [Decimal("1000000000"), Decimal("900000000")]  # the dimensional 7 is not used
        assert anchor[0]["unit"] == "$ millions"
        assert wh.cell_page(3, "amortization_of_intangibles", "FY", FY)["table"] == table
        missing_report = wh.cell_table(3, "amortization_of_intangibles", "FY", PRIOR)
        assert missing_report["status"] == "no_report" and missing_report["r_page"] == "R77.htm" and not missing_report["lines"]
        assert wh.cell_table(3, "amortization_of_intangibles", "FY", date(2023, 9, 30))["status"] == "no_filing"
        # a cell with an FSN position: the statement face, anchored on the position line
        face = wh.cell_table(3, "revenue", "FY", FY)
        assert face["source"] == "position" and face["report"]["number"] == 4 and face["lines"][0]["is_anchor"]
        assert wh.cell_table(3, "nothing", "FY", FY) is None
    finally:
        with wh._connection.transaction():
            wh._connection.execute(NOTE_CLEANUP)


# ---- batches: one pipeline, same rows as the one-query methods ---------------------------------------------------
def test_company_page_matches_the_single_query_methods(wh):
    for accession in (None, "0000320193-25-000073", "not-an-accession"):
        page = wh.company_page(3, accession)
        filings = wh.company_filings(3)
        assert page["filings"] == filings and page["company"] == wh.company(3)
        picked = pick_filing(filings, accession)
        assert page["picked"] == {"filing_id": picked["filing_id"], "accession": picked["accession"]}
        lines = wh.filing_statement_lines(picked["filing_id"])
        assert page["lines"] == lines
        assert page["values"] == wh.filing_values(picked["filing_id"], sorted({line["tag_id"] for line in lines}))
        assert page["calc_arcs"] == wh.filing_calc_parents(picked["filing_id"])
        assert page["sec_facts"] == wh.sec_filing_facts(3, picked["accession"])
        assert page["tag_map"] == wh.company_tag_map(3) and page["cells"] == wh.company_cells(3)
    assert wh.company_page(3)["values"]  # the 10-K has statement values
    assert wh.company_page(999)["company"] is None and wh.company_page(999)["picked"] is None
    parts = wh.filing_parts(3, 100)
    assert parts["picked"]["accession"] == ACC and parts["lines"] == wh.filing_statement_lines(100)


def test_company_overview_and_cell_page_match_the_single_query_methods(wh):
    overview = wh.company_overview(3)
    assert overview == {"company": wh.company(3), "filings": wh.company_filings(3), "cells": wh.company_cells(3)}
    for data_point, grain, found in (("revenue", "FY", True), ("accounts_payable", "I", False)):
        # accounts_payable's proof points at BS line 2 with another tag: no anchor, the same empty answer both ways
        page = wh.cell_page(3, data_point, grain, FY)
        cell = wh.cell(3, data_point, grain, FY)
        assert page["cell"] == cell and page["certificate"] == wh.cell_certificate(3, data_point, grain, FY)
        expected = wh.statement_neighbours(cell["position_accession"] or cell["shown_accession"], cell["fsn_stmt"],
                                           cell["fsn_line"], cell["position_tag"], FY, grain)
        assert bool(expected["lines"]) is found and page["neighbours"] == expected
    assert wh.cell_page(3, "revenue", "FY", FY)["certificate"]["evidence"] == "drawn"
    assert wh.cell_page(3, "nothing", "FY", FY) is None


def test_load_filing_view_reads_one_pipeline(wh):
    data = load_filing_view(wh, 3, overlay=lambda accession: ({}, {}))
    assert data["filing"]["accession"] == ACC and data["view"]["counts"]["mapped"] == 2


def test_a_failed_batch_rolls_back_and_the_connection_stays_usable(wh):
    with pytest.raises(psycopg.errors.DivisionByZero):
        wh.rows("select 1 / 0 as x limit 1")
    assert wh._connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        with wh.session():
            wh.company(3)
            wh.rows("insert into core.unit values (98, 'y')")
    assert wh._connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert wh.company(3)["ticker"] == "AAPL"


def test_timeout_and_read_only_are_set_inside_the_batch(wh):
    row = wh.rows("select current_setting('transaction_read_only') as ro, current_setting('statement_timeout') as t limit 1")[0]
    assert row == {"ro": "on", "t": "10s"}


def test_bulk_positions_pick_the_same_proof_as_company_cells(wh):
    from review import bulk

    positions = bulk.positions(wh, 3)
    cells = {(c["data_point"], c["grain"], c["period_end"]): c for c in wh.company_cells(3)}
    revenue = next(v for k, v in positions.items() if k[:2] == ("revenue", "FY"))
    assert revenue["position_value"] == Decimal("416161000000.12") and revenue["fsn_line"] == 1  # exact name beats _resolved
    payable = next(v for k, v in positions.items() if k[:2] == ("accounts_payable", "I"))
    assert payable["position_value"] == Decimal("69860000000")
    for key, pos in positions.items():
        assert pos["shown_value"] == cells[key]["shown_value"]


# ---- a hidden row is explained by its own reason, never by its hide_class (both currency reasons share one class) -----
UNVERIFIED = "Reporting currency not yet verified: a non-USD fact sits beside USD figures"
NON_USD = "Reported in a non-USD currency (V1 serves USD only): CAD"


def test_company_cells_page_shows_each_hidden_rows_own_reason(wh):
    from django.template.loader import render_to_string

    hidden = {c["data_point"]: c for c in wh.company_cells(9) if c["display"] == "HIDDEN_ROW"}
    for point, label, other in (("cost_of_revenue", UNVERIFIED, NON_USD), ("accounts_payable", NON_USD, UNVERIFIED)):
        html = render_to_string("review/company/cells.html", {"grid": [], "blank_cells": [hidden[point]], "company_id": 9})
        assert label in html and other not in html and "non usd reporting" not in html


def test_cell_page_shows_the_hidden_rows_own_reason(wh):
    from django.template.loader import render_to_string

    for point, grain, label, other in (("cost_of_revenue", "FY", UNVERIFIED, NON_USD),
                                       ("accounts_payable", "I", NON_USD, UNVERIFIED)):
        cell = wh.cell(9, point, grain, FY)
        html = render_to_string("review/cell.html", {"cell": cell, "served": False, "company_id": 9})
        assert label in html and other not in html and "non usd reporting" not in html

