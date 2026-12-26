"""X262. Two real filings whose wrong values were served, run through the tag-map write path on a migrated database.

4075 (CIK 1647822): the FY2019 10-K 0001683168-20-003249 prints no revenue line ('we did not earn any revenues');
'Total operating expenses' 200,994 was served as revenue of FY2018.
5773 (CIK 1416090): the FY2020 10-K 0001493152-21-008929 prints 'Total Current Liabilities' 31,560,781 at 2019-12-31
over lines that add to 31,510,781; it is the latest print (the 10-Q/As of 2021-04-30 only repeat 31,570,781)."""

from __future__ import annotations

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common.print_rules import (
    INCOME_ELEMENTS,
    authoritative_print,
    income_citation,
    revenue_from_expense,
    ties_balance_identity,
    total_fails_footing,
)
from scrooner_pipeline.mapper import company_tag_map as ctm

FIXTURES = Path(__file__).parents[1] / "fixtures/x262"
sys.path.insert(0, str(Path(__file__).parents[3] / "data-team/tags/line_map/tools"))


@pytest.fixture(autouse=True)
def _no_committed_resolver_rows(monkeypatch, tmp_path):
    # the committed resolver files are not these tests' input (and are archived to Storage)
    monkeypatch.setenv("SCROONER_STRUCTURAL_RESOLVER", str(tmp_path))


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def _one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


class _Db:
    def __init__(self, conn, cik: str):
        self.conn, self.cik = conn, cik
        self.co = _one(
            conn,
            "insert into core.company (cik, company_name) values (%s,%s) returning id",
            cik,
            cik,
        )
        self.raw = _one(
            conn,
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) "
            "values (%s,'u',%s,'p',200) returning id",
            cik,
            cik,
        )
        self.unit = _one(
            conn,
            "insert into core.unit (unit_name) values (%s) returning id",
            f"USD{cik}",
        )
        self.run = _one(
            conn,
            "insert into analytics.rule_run (rule_id, rule_version, mode, flag_name, flag_state) "
            "values ('tm.r@1',1,'dry_run','t','on') returning run_id",
        )

    def tag(self, tag):
        self.conn.execute(
            "insert into fsn.tag (tag, version) values (%s,'2020') on conflict do nothing",
            (tag,),
        )
        return _one(
            self.conn, "select id from fsn.tag where tag=%s and version='2020'", tag
        )

    def fsn_filing(self, accession, form, filed):
        return _one(
            self.conn,
            "insert into fsn.filing (accession, company_id, cik, form, filed, fsn_set) "
            "values (%s,%s,%s,%s,%s,'t') returning id",
            accession,
            self.co,
            self.cik,
            form,
            filed,
        )

    def value(self, fid, tag, ddate, qtrs, value, iprx=0):
        return _one(
            self.conn,
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx) "
            "values (%s,%s,%s,%s,%s,'USD',0,%s,%s) returning id",
            fid,
            self.co,
            self.tag(tag),
            ddate,
            qtrs,
            Decimal(value),
            iprx,
        )

    def face(self, fid, filing, stmt, columns, qtrs):
        """columns: {ddate: {line: value}}."""
        for report, line, tag, _v, label in filing["lines"]:
            self.conn.execute(
                "insert into fsn.line (filing_id, report, line, stmt, tag_id, plabel) values (%s,%s,%s,%s,%s,%s)",
                (fid, report, line, stmt, self.tag(tag), label),
            )
        for ddate, values in columns.items():
            for _r, line, tag, _v, _l in filing["lines"]:
                if values.get(line) is not None:
                    self.value(fid, tag, ddate, qtrs, values[line])
        for grp, arc, parent, child, weight in filing["calc"]:
            self.conn.execute(
                "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) "
                "values (%s,%s,%s,%s,%s,%s)",
                (fid, grp, arc, self.tag(parent), self.tag(child), weight),
            )

    def member_value(self, fid, tag, ddate, value):
        dim = _one(
            self.conn,
            "insert into fsn.dim (dimh, segments) values ('0x1','RelatedParty=Jv;') returning id",
        )
        self.conn.execute(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) "
            "values (%s,%s,%s,%s,0,'USD',%s,%s)",
            (fid, self.co, self.tag(tag), ddate, dim, Decimal(value)),
        )

    def fact(self, tag, start, end, value, accession, form, filed):
        ptype = "instant" if start == end else "duration"
        found = self.conn.execute(
            "select id from core.period where company_id=%s and start_date=%s and end_date=%s and period_type=%s",
            (self.co, start, end, ptype),
        ).fetchone()
        period = (
            found[0]
            if found
            else _one(
                self.conn,
                "insert into core.period (company_id, start_date, end_date, period_type) "
                "values (%s,%s,%s,%s) returning id",
                self.co,
                start,
                end,
                ptype,
            )
        )
        filing = self.conn.execute(
            "select id from core.filing where accession_number=%s", (accession,)
        ).fetchone()
        filing = (
            filing[0]
            if filing
            else _one(
                self.conn,
                "insert into core.filing (company_id, accession_number, form, filing_date) "
                "values (%s,%s,%s,%s) returning id",
                self.co,
                accession,
                form,
                filed,
            )
        )
        self.conn.execute(
            "insert into core.concept (taxonomy, tag) values ('us-gaap', %s) on conflict do nothing",
            (tag,),
        )
        concept = _one(
            self.conn,
            "select id from core.concept where taxonomy='us-gaap' and tag=%s",
            tag,
        )
        self.conn.execute(
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, raw_object_id) "
            "values (%s,%s,%s,%s,%s,%s,true,%s)",
            (
                self.co,
                concept,
                self.unit,
                period,
                filing,
                Decimal(value),
                self.raw,
            ),
        )
        return period

    def cited(self, concept, end):
        """(element, accession) of the facts the served cell cites."""
        return set(
            self.conn.execute(
                "select c.tag, fi.accession_number from analytics.canonical_fact cf "
                "join core.period p on p.id = cf.period_id join core.fact f on f.id = any(cf.source_fact_ids) "
                "join core.concept c on c.id = f.concept_id join core.filing fi on fi.id = f.filing_id "
                "where cf.company_id=%s and cf.canonical_concept_id=%s and p.end_date=%s "
                "and p.end_date - p.start_date > 300",
                (self.co, concept, end),
            ).fetchall()
        )

    def concept(self, name, statement):
        self.conn.execute(
            "insert into analytics.canonical_concept (name, statement, combination_mode) "
            "values (%s,%s,'first_match') on conflict do nothing",
            (name, statement),
        )
        return _one(
            self.conn,
            "select id from analytics.canonical_concept where name=%s",
            name,
        )

    def map_row(self, tag, stmt, concept, era=("2014-01-01", None)):
        self.conn.execute(
            "insert into analytics.company_tag_map (company_id, taxonomy, tag, stmt, decision, canonical_concept_id, "
            "sign, era_from, era_to, decided_by, rule_id) values (%s,'us-gaap',%s,%s,'concept',%s,1,%s,%s,'t','tm.r@1')",
            (self.co, tag, stmt, concept, *era),
        )

    def resolve(self, concept):
        ci = ctm.load_concept_info(self.conn)
        ctm.resolve_for_company(
            self.conn, self.co, {concept}, ci, run_id=str(self.run), commit=False
        )
        served = dict(
            self.conn.execute(
                "select p.end_date, f.value from analytics.canonical_fact f join core.period p on p.id = f.period_id "
                "where f.company_id=%s and f.canonical_concept_id=%s",
                (self.co, concept),
            ).fetchall()
        )
        reasons = dict(
            self.conn.execute(
                "select period_end, reason_code from analytics.cell_blank_reason where company_id=%s "
                "and data_point_name=(select name from analytics.canonical_concept where id=%s)",
                (self.co, concept),
            ).fetchall()
        )
        return served, reasons


@pytest.mark.integration
@pytest.mark.parametrize(
    "opex,accession,form",
    [
        # every HTML of the family prints total operating expenses 200,994 for FY2018
        ("200994", "0001683168-20-003757", "10-K/A"),
        # 217,227 is an XBRL-only figure of the FY2019 10-K for the same year
        ("217227", "0001683168-20-003249", "10-K"),
    ],
)
def test_4075_operating_expenses_are_never_served_as_revenue(
    isolated_database_url, opex, accession, form
):
    fx = _load("f4075.json")
    filing = fx["filing"]
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, fx["cik"])
        fid = db.fsn_filing(filing["accession"], "10-K", "2020-05-29")
        db.face(
            fid, filing, "IS", {"2018-05-31": {r[1]: r[3] for r in filing["lines"]}}, 4
        )
        db.fact(
            "OperatingExpenses", "2017-06-01", "2018-05-31", opex,
            accession, form, "2020-11-09",
        )  # fmt: skip
        # control: the same company's first revenue years are served (10-K 0001493152-23-034950)
        db.fact(
            "RevenueFromContractWithCustomerExcludingAssessedTax", "2022-06-01", "2023-05-31", "3723088",
            "0001493152-23-034950", "10-K", "2023-09-13",
        )  # fmt: skip
        rev = db.concept("revenue_sanity_resolved", "income_statement")
        db.map_row("OperatingExpenses", "IS", rev, ("2014-01-01", "2020-05-31"))
        db.map_row(
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "IS",
            rev,
            ("2020-06-01", None),
        )
        served, reasons = db.resolve(rev)
    assert served == {date(2023, 5, 31): Decimal("3723088")}
    assert reasons[date(2018, 5, 31)] == "no_revenue_line"


@pytest.mark.integration
@pytest.mark.parametrize("cited", ["31570781", "31560781"])
def test_5773_a_total_that_does_not_foot_is_held(isolated_database_url, cited):
    fx = _load("f5773.json")
    filing = fx["filing"]
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, fx["cik"])
        for accession, form, filed, value in fx["prints"]:
            fid = db.fsn_filing(accession, form, filed)
            if accession == filing["accession"]:
                current = {int(k): v for k, v in filing["current_year"].items()}
                db.face(
                    fid,
                    filing,
                    "BS",
                    {
                        fx["date"]: {r[1]: r[3] for r in filing["lines"]},
                        "2020-12-31": current,
                    },
                    0,
                )
            else:
                db.conn.execute(
                    "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s,2,20,'BS',%s)",
                    (fid, db.tag("LiabilitiesCurrent")),
                )
                db.value(fid, "LiabilitiesCurrent", fx["date"], 0, value)
        row = next(p for p in fx["prints"] if Decimal(p[3]) == Decimal(cited))
        db.fact(
            "LiabilitiesCurrent", fx["date"], fx["date"], cited, row[0], row[1], row[2]
        )
        db.fact(
            "LiabilitiesCurrent", "2020-12-31", "2020-12-31", "28987520",
            filing["accession"], "10-K", "2021-04-15",
        )  # fmt: skip
        cl = db.concept("current_liabilities_resolved", "balance_sheet")
        db.map_row("LiabilitiesCurrent", "BS", cl)
        served, reasons = db.resolve(cl)
    assert served == {date(2020, 12, 31): Decimal("28987520")}
    assert reasons[date(2019, 12, 31)] == "printed_total_fails_own_footing"


@pytest.mark.integration
def test_an_amount_printed_by_member_is_no_footing_evidence(isolated_database_url):
    """AMD 10-Q 0000002488-23-000076: total current liabilities 6,577; the undimensioned lines add to 6,224, the other
    353 is the joint venture payable the store holds only under a member; the calc network repeats one arc."""
    lines = [
        ("AccountsPayableCurrent", "2518000000"),
        ("AccruedLiabilitiesCurrent", "3167000000"),
        ("OtherLiabilitiesCurrent", "539000000"),
        ("LiabilitiesCurrent", "6577000000"),
    ]
    arcs = [tag for tag, _ in lines[:-1]] + ["OtherLiabilitiesCurrent"]
    filing = {
        "lines": [[4, n, tag, v, tag] for n, (tag, v) in enumerate(lines, 20)],
        "calc": [[1, n, "LiabilitiesCurrent", tag, 1] for n, tag in enumerate(arcs)],
    }
    accession = "0000002488-23-000076"
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000002488")
        fid = db.fsn_filing(accession, "10-Q", "2023-05-03")
        db.face(
            fid, filing, "BS", {"2023-03-31": {r[1]: r[3] for r in filing["lines"]}}, 0
        )
        db.member_value(fid, "OtherLiabilitiesCurrent", "2023-03-31", "353000000")
        db.fact(
            "LiabilitiesCurrent",
            "2023-04-01",
            "2023-04-01",
            "6577000000",
            accession,
            "10-Q",
            "2023-05-03",
        )
        cl = db.concept("current_liabilities_resolved", "balance_sheet")
        db.map_row("LiabilitiesCurrent", "BS", cl)
        served, reasons = db.resolve(cl)
    assert served == {date(2023, 4, 1): Decimal("6577000000")}
    assert not reasons


@pytest.mark.integration
def test_two_figures_of_one_element_in_a_column_are_no_footing_evidence(
    isolated_database_url,
):
    """Snap-on 10-K 0000091440-19-000003: the face prints inventories 638.8 at Dec 30 2017 and total current assets
    2,119.3; FSN also holds 659.7 dated Dec 31 2017 and rounds both to one column."""
    lines = [
        ("CashAndCashEquivalentsAtCarryingValue", "92000000"),
        ("AccountsReceivableNetCurrent", "675600000"),
        ("NotesAndLoansReceivableNetCurrent", "505400000"),
        ("ContractReceivableNetCurrent", "96800000"),
        ("InventoryNet", "659700000"),
        ("PrepaidExpenseAndOtherAssetsCurrent", "110700000"),
        ("AssetsCurrent", "2119300000"),
    ]
    filing = {
        "lines": [[4, n, tag, v, tag] for n, (tag, v) in enumerate(lines, 3)],
        "calc": [
            [1, n, "AssetsCurrent", tag, 1] for n, (tag, _) in enumerate(lines[:-1])
        ],
    }
    accession = "0000091440-19-000003"
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000091440")
        fid = db.fsn_filing(accession, "10-K", "2019-02-14")
        db.face(
            fid, filing, "BS", {"2017-12-31": {r[1]: r[3] for r in filing["lines"]}}, 0
        )
        db.value(fid, "InventoryNet", "2017-12-31", 0, "638800000", iprx=1)
        db.fact(
            "AssetsCurrent",
            "2017-12-30",
            "2017-12-30",
            "2119300000",
            accession,
            "10-K",
            "2019-02-14",
        )
        ca = db.concept("current_assets_resolved", "balance_sheet")
        db.map_row("AssetsCurrent", "BS", ca)
        served, reasons = db.resolve(ca)
    assert served == {date(2017, 12, 30): Decimal("2119300000")}
    assert not reasons


def _trust_5358(db):
    """CIK 5358's two year-to-date columns: 'operating expenses' and NetInvestmentIncome state one figure."""
    for tag in ("OperatingExpenses", "NetInvestmentIncome"):
        db.fact(
            tag, "2020-08-01", "2021-07-31", "46053", "0001753391-21-000010", "10-K", "2021-10-01"
        )  # fmt: skip
        db.fact(
            tag, "2020-08-01", "2021-04-30", "32439", "0001753391-22-000008", "10-Q", "2022-06-01"
        )  # fmt: skip


@pytest.mark.integration
def test_an_income_element_with_the_same_figure_is_served_and_cited(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0005358000")
        _trust_5358(db)
        rev = db.concept("revenue_sanity_resolved", "income_statement")
        db.map_row("OperatingExpenses", "IS", rev)
        served, reasons = db.resolve(rev)
        cited = db.cited(rev, date(2021, 7, 31))
    assert served[date(2021, 7, 31)] == Decimal("46053")
    assert served[date(2021, 4, 30)] == Decimal("32439")
    assert cited == {("NetInvestmentIncome", "0001753391-21-000010")}
    assert not reasons


@pytest.mark.integration
def test_a_filed_total_revenue_that_differs_blocks_the_income_citation(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0005358000")
        _trust_5358(db)
        db.fact(
            "Revenues", "2020-08-01", "2021-07-31", "0", "0001753391-21-000010", "10-K", "2021-10-01"
        )  # fmt: skip
        rev = db.concept("revenue_sanity_resolved", "income_statement")
        db.map_row("OperatingExpenses", "IS", rev)
        served, reasons = db.resolve(rev)
    assert date(2021, 7, 31) not in served
    assert served[date(2021, 4, 30)] == Decimal("32439")
    assert reasons[date(2021, 7, 31)] == "no_revenue_line"


def test_income_citation_of_derived_quarters_and_other_elements():
    d = Decimal
    year = (d(46053), {"NetInvestmentIncome": (1, d(46053))})
    nine = (d(32439), {"NetInvestmentIncome": (2, d(32439))})
    assert income_citation(d(13614), [year, nine]) == [1, 2]
    # the income element must state the same difference, in every leg
    assert income_citation(d(13614), [year, (d(32439), {})]) is None
    other = (d(32439), {"NetInvestmentIncome": (2, d(32000))})
    assert income_citation(d(13614), [year, other]) is None
    # a disposal group's revenue is not the company's (CIK 3791)
    gone = (d(0), {})
    assert income_citation(d(0), [gone]) is None
    assert "DisposalGroupIncludingDiscontinuedOperationRevenue" not in INCOME_ELEMENTS


def test_footing_fails_only_when_neither_the_calc_nor_the_face_adds_up():
    d = Decimal
    values = [
        d(v) for v in (1415617, 2192346, 7608238, 211066, 6921216, 355980, 14221935)
    ]
    above = [("Line", v) for v in values]
    kids = [(d(1), v) for v in values[1:]]
    assert total_fails_footing(d(31560781), above, [kids])
    assert not total_fails_footing(d(31510781), above, [kids])
    # the filer's linkbase omits a line, the face adds up: not a failed print
    assert not total_fails_footing(d(31510781), above, [kids[:-1]])
    # one child is no evidence, and neither is a network with a child whose value is not held (JPM 2016 VIE table)
    assert not total_fails_footing(d(31560781), above, [[*kids, (d(1), None)]])
    assert not total_fails_footing(d(31560781), above, [kids[:1]])
    # 5773 total liabilities: the current subtotal is wrong, the grand total adds the lines themselves
    face = [
        *above[1:],
        ("LiabilitiesCurrent", d(31560781)),
        ("A", d(60000)),
        ("B", d(1566627)),
        ("C", d(513051)),
    ]
    parent = [
        [(d(1), d(31560781)), (d(1), d(60000)), (d(1), d(1566627)), (d(1), d(513051))]
    ]
    assert not total_fails_footing(d(33650459), face, parent)
    assert total_fails_footing(d(31560781), above, [kids])
    # AMD 10-K 0000002488-20-000008: the 2018-12-30 lease asset (228) lands in the 2018-12-31 column
    amd = [
        ("A", d(3540000000)),
        ("B", d(348000000)),
        ("Lease", d(228000000)),
        ("C", d(668000000)),
    ]
    assert not total_fails_footing(d(4556000000), amd, [[(d(1), v) for _, v in amd]])
    # Hilton 0001585689-20-000013: the loyalty line's value is not held, so the face cannot be added up
    hilton = [
        ("A", d(1549000000)),
        ("B", d(16000000)),
        ("C", d(350000000)),
        ("ContractWithCustomerLiabilityCurrent", None),
    ]
    parts = [[(d(1), v) for _, v in hilton[:3]]]
    assert not total_fails_footing(d(2615000000), hilton, parts)
    assert total_fails_footing(
        d(2615000000), [("LiabilitiesCurrentAbstract", None), *hilton[:3]], parts
    )
    # a second calc network (another role) is judged on its own, never added to the first
    assert not total_fails_footing(d(31510781), [], [kids, kids])


def test_a_grand_total_the_balance_identity_confirms_is_not_a_failed_print():
    d = Decimal
    # UHAL 10-K 0000004457-20-000027: total liabilities 8,891,105 = 12,994,322 - equity 4,103,217
    column = {
        "LiabilitiesAndStockholdersEquity": d(12994322000),
        "StockholdersEquity": d(4103217000),
    }
    assert ties_balance_identity("Liabilities", d(8891105000), column)
    assert not ties_balance_identity("Liabilities", d(9686570000), column)
    assert ties_balance_identity("Assets", d(12994322000), column)
    assert not ties_balance_identity("LiabilitiesCurrent", d(8891105000), column)


def test_an_amendment_that_only_repeats_does_not_become_the_latest_print():
    prints = [
        (date.fromisoformat(f), a, form, Decimal(v))
        for a, form, f, v in _load("f5773.json")["prints"]
    ]
    assert authoritative_print(prints) == "0001493152-21-008929"


def test_expense_elements_and_branches():
    arcs = {("OperatingExpenses", "ProfessionalFees"): Decimal(1)}
    assert revenue_from_expense("OperatingExpenses", {})
    assert revenue_from_expense("CostsAndExpenses", {})
    assert revenue_from_expense("ProfessionalFees", arcs)
    assert not revenue_from_expense("ProfessionalFees", {})
    for tag in (
        "Revenues",
        "InterestIncomeExpenseNet",
        "RevenueMineralSales",
        "RecoveriesOfPreviouslyIncurredCosts",
    ):
        assert not revenue_from_expense(tag, arcs)


def test_the_resolver_never_takes_an_expense_line_on_any_path():
    """The 4075 income statement with its operating loss tagged the way the OI path reads it: the one +1 child of
    OperatingIncomeLoss is 'Total operating expenses', which that path took as revenue."""
    import resolve

    lines = "IS|4|4|OperatingExpenses|0|0||Total operating expenses|217227~IS|4|5|OperatingIncomeLoss|0|0||Operating loss|-217227~IS|4|8|NetIncomeLoss|0|0||Net loss|-217227"
    calc = "1|OperatingIncomeLoss|OperatingExpenses|1~1|NetIncomeLoss|OperatingIncomeLoss|1"
    out, _ = resolve.resolve(dict(lines=lines, calc=calc))
    assert "revenue" not in out
