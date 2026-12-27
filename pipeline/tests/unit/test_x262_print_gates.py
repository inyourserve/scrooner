"""X262. Two real filings whose wrong values were served, run through the tag-map write path on a migrated database.

4075 (CIK 1647822): the FY2019 10-K 0001683168-20-003249 prints no revenue line ('we did not earn any revenues');
'Total operating expenses' 200,994 was served as revenue of FY2018.
5773 (CIK 1416090): the FY2020 10-K 0001493152-21-008929 prints 'Total Current Liabilities' 31,560,781 at 2019-12-31
over lines that add to 31,510,781; it is the latest print (the 10-Q/As of 2021-04-30 only repeat 31,570,781)."""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common.print_rules import (
    REVENUE_ELEMENTS,
    authoritative_print,
    period_signs,
    printed_revenue,
    revenue_from_expense,
    revenue_lines_of,
    ties_balance_identity,
    total_fails_footing,
)
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import derived_vintage
from scrooner_pipeline.mapper import print_gates
from scrooner_pipeline.mapper.print_gates import apply_print_gates
from scrooner_pipeline.proof.prove import Claim, Shown, prove_cell

FIXTURES = Path(__file__).parents[1] / "fixtures/x262"
sys.path.insert(0, str(Path(__file__).parents[3] / "data-team/tags/line_map/tools"))
import face_dash  # noqa: E402
import face_footing  # noqa: E402
import revenue_face_dash  # noqa: E402


_PRINTED_FAILS = print_gates._printed_fails


@pytest.fixture(autouse=True)
def _printed_page_does_not_add_up(monkeypatch):
    # these tests are about the XBRL screen; the ones about the printed page restore the committed readings
    monkeypatch.setattr(print_gates, "_printed_fails", lambda *a: True)


@pytest.fixture(autouse=True)
def _no_committed_resolver_rows(monkeypatch, tmp_path):
    # the committed resolver files are not these tests' input (and are archived to Storage)
    monkeypatch.setenv("SCROONER_STRUCTURAL_RESOLVER", str(tmp_path))
    monkeypatch.setattr(derived_vintage, "_source_path", lambda: tmp_path)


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
        if accession != filing["accession"]:
            cited = db.fsn_filing(accession, form, "2020-11-09")
            db.conn.execute(
                "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s,4,10,'IS',%s)",
                (cited, db.tag("OperatingExpenses")),
            )
            db.value(cited, "OperatingExpenses", "2018-05-31", 4, opex)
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
@pytest.mark.parametrize("liabilities,held", [("1436402", False), ("1555425", True)])
def test_a_current_total_that_is_all_the_liabilities_of_a_balanced_column_is_confirmed(
    isolated_database_url, liabilities, held
):
    """Good Gaming, XBRL-only 10-Q/A 0001493152-18-007323 at 2018-03-31: its R2 leaves out 'Notes Payable Related
    Party - ViaOne Services 740,351', yet current liabilities 1,436,402 = liabilities = 947,381 - (489,021) equity.
    The second case (liabilities another figure, as in its June 10-Q) stays held."""
    lines = [
        ("AccountsPayableAndAccruedLiabilitiesCurrent", "120508"),
        ("DerivativeLiabilitiesCurrent", "325693"),
        ("NotesPayableCurrent", "13440"),
        ("ConvertibleNotesPayableCurrent", "117910"),
        ("DueToRelatedPartiesCurrent", "118500"),
        ("LiabilitiesCurrent", "1436402"),
        ("Liabilities", liabilities),
    ]
    rows = [[2, n, tag, v, tag] for n, (tag, v) in enumerate(lines, 23)]
    accession = "0001493152-18-007323"
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0001454742")
        fid = db.fsn_filing(accession, "10-Q/A", "2018-05-16")
        calc = [
            [3, n, "LiabilitiesCurrent", tag, 1] for n, (tag, _) in enumerate(lines[:4])
        ]
        db.face(
            fid,
            {"lines": rows, "calc": calc},
            "BS",
            {"2018-03-31": {r[1]: r[3] for r in rows}},
            0,
        )
        db.value(fid, "LiabilitiesAndStockholdersEquity", "2018-03-31", 0, "947381")
        db.value(fid, "StockholdersEquity", "2018-03-31", 0, "-489021")
        db.fact(
            "LiabilitiesCurrent", "2018-03-31", "2018-03-31", "1436402", accession, "10-Q/A", "2018-05-16"
        )  # fmt: skip
        cl = db.concept("current_liabilities_resolved", "balance_sheet")
        db.map_row("LiabilitiesCurrent", "BS", cl)
        served, reasons = db.resolve(cl)
    if held:
        assert not served
        assert reasons[date(2018, 3, 31)] == "printed_total_fails_own_footing"
    else:
        assert served == {date(2018, 3, 31): Decimal("1436402")}
        assert not reasons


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


def _year(
    db, accession, element, expense, face, values=(), total=None, end="2020-02-29"
):
    """One filing's year: `element` states `expense` in core.fact; `face` are the elements of its income statement;
    `values` are the FSN values (tag, segments, value), segments '' for the face column."""
    fid = db.fsn_filing(accession, "10-K", "2020-06-01")
    for n, tag in enumerate(face, 10):
        tag, label = tag if isinstance(tag, tuple) else (tag, None)
        db.conn.execute(
            "insert into fsn.line (filing_id, report, line, stmt, tag_id, plabel) values (%s,4,%s,'IS',%s,%s)",
            (fid, n, db.tag(tag), label),
        )
    # the filing holds the expense element too, as every real one does
    for n, (tag, segments, stated) in enumerate([(element, "", expense), *values]):
        dim = 0
        if segments:
            dim = _one(
                db.conn,
                "insert into fsn.dim (dimh, segments) values (%s,%s) returning id",
                f"0x{n + 1}{db.co}",
                segments,
            )
        db.conn.execute(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) "
            "values (%s,%s,%s,%s,4,'USD',%s,%s)",
            (fid, db.co, db.tag(tag), end, dim, Decimal(stated)),
        )
    if total:  # the filer's calc adds the element into this expense total
        db.conn.execute(
            "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) "
            "values (%s,1,1,%s,%s,1)",
            (fid, db.tag(total), db.tag(element)),
        )
    start = date.fromisoformat(end).replace(day=28) - timedelta(days=364)
    db.fact(element, str(start), end, expense, accession, "10-K", "2020-06-01")


def _serve_from(db, expense):
    rev = db.concept("revenue_sanity_resolved", "income_statement")
    db.map_row(expense, "IS", rev)
    served, reasons = db.resolve(rev)
    return served, reasons, rev


def _cited_values(db, rev):
    """(element, segments, accession) of the fsn values the served cell cites."""
    return set(
        db.conn.execute(
            "select t.tag, coalesce(d.segments,''), x.accession from analytics.canonical_fact cf "
            "join fsn.value v on v.id = any(cf.source_value_ids) join fsn.tag t on t.id = v.tag_id "
            "join fsn.filing x on x.id = v.filing_id left join fsn.dim d on d.id = v.dim_id and v.dim_id <> 0 "
            "where cf.company_id=%s and cf.canonical_concept_id=%s",
            (db.co, rev),
        ).fetchall()
    )


_RFCC = "RevenueFromContractWithCustomerExcludingAssessedTax"
_SUBS = "ConsolidatedEntities=Subsidiaries;"
_CONT = "OperatingActivitiesSegment=SegmentContinuingOperations;"
# real filings, read 2026-12-27 (.runs/2026-12-26-x262-verify.md and the FSN store):
# (name, accession, expense element, expense, face, FSN values, served, cited)
_CASES = [
    # 10-K R4 'Total sales 36,997' (Revenues), also on the goods line (FILING-CHECKED)
    ("jubilant", "0001477932-20-002534", "CostOfGoodsAndServicesSold", "36997",
     ["CostOfGoodsAndServicesSold", "Revenues"], [("Revenues", "", "36997")], "36997", ("Revenues", "")),
    # R4 'Revenues $ 0', total operating expense (2,105) (FILING-CHECKED)
    ("vista_gold", "0000783324-19-000016", "OperatingExpenses", "2105000",
     [_RFCC, "CostOfGoodsAndServicesSold", "OperatingExpenses"], [(_RFCC, "", "0")], "0", (_RFCC, "")),
    # 'Net sales 1,553.5', cost of sales 942.3
    ("crane", "0001628280-23-035994", "CostOfGoodsAndServicesSold", "942300000",
     ["Revenues", "CostOfGoodsAndServicesSold"], [("Revenues", "", "1553500000")], "1553500000", ("Revenues", "")),
    # 'Rents and other single-family property revenues 339,563', total expenses 300,773
    ("amh", "0001562401-21-000139", "OperatingExpenses", "300773000",
     ["OperatingLeaseLeaseIncome", "OperatingExpenses"], [("OperatingLeaseLeaseIncome", "", "339563000")],
     "339563000", ("OperatingLeaseLeaseIncome", "")),
    # the whole face column sits under the one member the statement names
    ("vivid_seats", "0000950170-25-037612", "DepreciationAndAmortization", "44238000",
     ["SubsidiariesMember", "Revenues", "DepreciationAndAmortization", "OperatingCostsAndExpenses",
      "OperatingIncomeLoss"],
     [("OperatingCostsAndExpenses", _SUBS, "700000000"), ("OperatingIncomeLoss", _SUBS, "75586000"),
      ("Revenues", _SUBS, "775586000"), ("Revenues", "BusinessSegments=MarketPlace;" + _SUBS, "647891000")],
     "775586000", ("Revenues", _SUBS)),
    # 'Total revenues 4,997' in the continuing-operations column
    ("precigen", "0001356090-23-000017", "OperatingExpenses", "66000000",
     ["SegmentContinuingOperationsMember", "ProductMember", "ServiceMember", _RFCC, "OperatingExpenses",
      "OperatingIncomeLoss"],
     [(_RFCC, _CONT, "4997000"), (_RFCC, "ProductOrService=Service;", "4261000"),
      ("OperatingIncomeLoss", _CONT, "-61003000")], "4997000", (_RFCC, _CONT)),
]  # fmt: skip


@pytest.mark.integration
@pytest.mark.parametrize(
    "name,accession,element,expense,face,values,served_value,cited",
    _CASES,
    ids=[c[0] for c in _CASES],
)
def test_the_printed_revenue_line_serves_instead_of_the_expense(
    isolated_database_url,
    name,
    accession,
    element,
    expense,
    face,
    values,
    served_value,
    cited,
):
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000001")
        total = "OperatingCostsAndExpenses" if name == "vivid_seats" else None
        _year(db, accession, element, expense, face, values, total)
        served, reasons, rev = _serve_from(db, element)
        got = _cited_values(db, rev)
    assert served == {date(2020, 2, 29): Decimal(served_value)}, reasons
    assert got == {(*cited, accession)}
    assert not reasons


_HELD = [
    # VanEck Merk Gold: a grantor trust prints no revenue; NetInvestmentIncome is its net investment LOSS
    ("vaneck", "OperatingExpenses", "572240", ["OperatingExpenses", "NetInvestmentIncome"],
     [("NetInvestmentIncome", "", "572240")], "no_revenue_line"),
    # CIK 1753391: an empty REVENUE caption is not a printed 0, and it is not "no revenue line" either
    ("empty_caption", "OperatingExpenses", "46053", ["Revenues", "OperatingExpenses"], [], "revenue_line_unvalued"),
    # Meritage: homebuilding and financial services only under members, no printed total
    ("meritage", "OperatingExpenses", "104665000", ["RealEstateMember", "FinancialServiceMember", _RFCC, "OperatingExpenses"],
     [(_RFCC, "ProductOrService=RealEstate;", "1693738000"),
      (_RFCC, "ProductOrService=FinancialService;", "8311000")], "revenue_printed_not_resolved"),
    # AMH FY2021 10-K 0001562401-22-000039: revenue 1,303,882 printed only under a product member, three members
    ("amh_fy2021", "OperatingExpenses", "1147004000",
     ["RealEstateMember", "PropertyManagementMember", "OtherMember", "OperatingLeaseLeaseIncome", "OperatingExpenses"],
     [("OperatingLeaseLeaseIncome", "ProductOrService=RealEstate;", "1303882000")], "revenue_printed_not_resolved"),
    # Banner: one line of non-interest income under the only member on the face is not the statement total
    ("banner_line", "NoninterestExpense", "341371000",
     ["MortgageBankingMember", _RFCC, "NoninterestExpense"],
     [(_RFCC, "ProductOrService=MortgageBanking;", "21343000")], "revenue_printed_not_resolved"),
    # NVR: homebuilding revenue is a company element under a member
    ("nvr", "InterestExpense", "5918000", ["HomebuildingMember", ("HomeBuildingRevenue", "Revenues"), "InterestExpense"],
     [("HomeBuildingRevenue", "BusinessSegments=Homebuilding;", "941538000")], "revenue_printed_not_resolved"),
]  # fmt: skip


@pytest.mark.integration
@pytest.mark.parametrize(
    "name,element,expense,face,values,reason", _HELD, ids=[c[0] for c in _HELD]
)
def test_no_line_to_serve_holds_with_its_reason(
    isolated_database_url, name, element, expense, face, values, reason
):
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000001")
        _year(db, "0000000001-20-000001", element, expense, face, values)
        served, reasons, _ = _serve_from(db, element)
    assert not served
    assert reasons[date(2020, 2, 29)] == reason


def test_printed_revenue_of_a_bank_and_of_several_lines():
    d = Decimal

    def read(face, *values):
        return printed_revenue(
            [(t, "") for t in face], [(t, False, "", d(v), i) for t, v, i in values]
        )

    # two different revenue lines and no total: not resolved; with a total, the total
    goods = ("SalesRevenueGoodsNet", 70, 1)
    services = ("SalesRevenueServicesNet", 30, 2)
    two = ["SalesRevenueGoodsNet", "SalesRevenueServicesNet", "Revenues"]
    assert read(two, goods, services)[0] == "revenue_printed_not_resolved"
    assert read(two, goods, services, ("Revenues", 100, 3))[2] == d(100)
    # a zero beside a company revenue element that says otherwise is not the revenue
    zero = ("RevenueFromContractWithCustomerExcludingAssessedTax", 0, 1)
    face = [zero[0], "RentalRevenue"]
    assert (
        read(face, zero, ("RentalRevenue", 500, 2))[0] == "revenue_printed_not_resolved"
    )
    assert not {"NetInvestmentIncome", "InvestmentIncomeInterest"} & set(
        REVENUE_ELEMENTS
    )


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


def test_a_derived_quarter_takes_its_signs_from_the_periods():
    year, nine, six = (
        (date(2024, 12, 31), 4),
        (date(2024, 9, 30), 3),
        (date(2024, 6, 30), 2),
    )
    assert period_signs(1, [nine, year]) == [-1, 1]
    assert period_signs(1, [nine, six]) == [1, -1]
    assert period_signs(4, [year]) == [1]
    assert period_signs(1, [year, six]) is None  # two quarters are left, not one


# Banner 10-K 0000946673-19-000006 R4 (FILING-CHECKED by the verifier): net interest income 430,973, total non-interest
# income 84,008 (tagged OperatingIncomeLoss); 'Mortgage banking operations 21,343' under the one member on the face
_BANNER_FACE = [
    ("MortgageBankingMember", "Mortgage Banking [Member]"),
    ("InvestmentIncomeInterest", "Total interest income"),
    ("InterestIncomeExpenseNet", "Net interest income before provision for loan losses"),
    ("RevenueFromContractWithCustomerIncludingAssessedTax", "Mortgage banking operations"),
    ("OperatingIncomeLoss", "Total non-interest income"),
    ("NoninterestExpense", "Total non-interest expense"),
]  # fmt: skip


@pytest.mark.parametrize(
    "label,expected",
    [
        ("Total non-interest income", "514981000"),
        ("Total other operating income", "514981000"),
        ("Other", None),
    ],
)
def test_a_banks_revenue_is_found_by_the_place_and_name_of_its_lines(label, expected):
    d = Decimal
    face = [(t, label if t == "OperatingIncomeLoss" else n) for t, n in _BANNER_FACE]
    mortgage = "RevenueFromContractWithCustomerIncludingAssessedTax"
    values = [
        ("InterestIncomeExpenseNet", False, "", d("430973000"), 1),
        ("OperatingIncomeLoss", False, "", d("84008000"), 2),
        ("NoninterestExpense", False, "", d("341371000"), 3),
        (mortgage, True, "ProductOrService=MortgageBanking;", d("21343000"), 4),
    ]
    reason, _, value, ids = printed_revenue(face, values)
    if expected:
        assert (reason, value, ids) == ("", d(expected), [1, 2])
    else:  # the line is not identified: held, and not as "no revenue printed"
        assert reason == "revenue_printed_not_resolved"


@pytest.mark.integration
@pytest.mark.parametrize(
    "nine,year,cell,served",
    [
        # Precigen 0001356090-24-000026: total revenues 953 in Q3, 2,735 in the nine months (here as two YTD columns)
        ("2735000", "3688000", "0", "953000"),
        # a later column smaller than the earlier one is a restatement, never negative revenue
        ("3688000", "2735000", "0", None),
    ],
)
def test_a_derived_quarter_never_takes_its_sign_from_the_expense(
    isolated_database_url, nine, year, cell, served
):
    """Both expense legs are equal (goodwill impairment 1,630 less 1,630 = 0), so the value says nothing of the signs."""
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0001356090")
        ids = []
        for n, (end, quarters, revenue) in enumerate(
            [("2024-06-30", 2, nine), ("2024-09-30", 3, year)]
        ):
            accession = f"0001356090-24-00000{n}"
            fid = db.fsn_filing(accession, "10-Q", end)
            db.conn.execute(
                "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s,4,10,'IS',%s)",
                (fid, db.tag("Revenues")),
            )
            db.value(fid, "Revenues", end, quarters, revenue)
            db.conn.execute(
                "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) "
                "values (%s,1,1,%s,%s,1)",
                (fid, db.tag("OperatingExpenses"), db.tag("GoodwillImpairmentLoss")),
            )
            period = db.fact(
                "GoodwillImpairmentLoss",
                "2024-01-01",
                end,
                "1630000",
                accession,
                "10-Q",
                end,
            )
            ids.append(
                _one(
                    conn,
                    "select id from core.fact where period_id=%s and company_id=%s",
                    period,
                    db.co,
                )
            )
        rev = db.concept("revenue_sanity_resolved", "income_statement")
        cells = [
            dict(
                canonical_concept_id=rev,
                period_id=0,
                value=Decimal(cell),
                source_fact_ids=ids,
            )
        ]
        stats = {"held": [], "blanks": []}
        apply_print_gates(
            conn, db.co, cells, stats,
            {0: (date(2024, 7, 1), date(2024, 9, 30), "duration")},
            {rev: ("revenue_sanity_resolved", "income_statement")}, lambda *a: None, "r",
        )  # fmt: skip
    assert [c["value"] for c in cells] == ([Decimal(served)] if served else [])


def test_a_segment_column_that_adds_up_is_still_not_the_companys_revenue():
    """A segment's revenue less its cost equals its own gross profit; with two members on the face it is not the total."""
    seg = "BusinessSegments=Homebuilding;"
    face = [("HomebuildingMember", ""), ("FinancialServiceMember", ""), ("Revenues", "Revenues"),
            ("CostOfRevenue", ""), ("GrossProfit", "")]  # fmt: skip
    values = [
        ("Revenues", True, seg, Decimal(900), 1),
        ("CostOfRevenue", True, seg, Decimal(700), 2),
        ("GrossProfit", True, seg, Decimal(200), 3),
    ]
    assert printed_revenue(face, values)[0] == "revenue_printed_not_resolved"
    assert printed_revenue(face[:1] + face[2:], values)[2] == Decimal(900)


# X262 follow-up (.runs/2026-12-27-x262-preserve-verify.md): revenue lines filed with no value, each 10-K read
# 2026-12-27: (name, accession, fiscal year end, revenue element, total operating expenses)
_DASHED = [
    ("bnet", "0001079973-26-001301", "2026-06-30",
     "RevenueFromContractWithCustomerIncludingAssessedTax", "1328382"),
    ("mntr", "0001641172-25-001620", "2024-12-31", "Revenues", "780212"),
    ("petv", "0001477932-16-009141", "2015-03-31", "Revenues", "1201857"),
]  # fmt: skip


@pytest.mark.integration
@pytest.mark.parametrize(
    "name,accession,end,element,opex", _DASHED, ids=[c[0] for c in _DASHED]
)
@pytest.mark.parametrize("read", ["dash_read", "not_read", "member_value"])
def test_a_revenue_line_filed_with_no_value_is_0_only_on_a_printed_dash(
    isolated_database_url, monkeypatch, name, accession, end, element, opex, read
):
    if read == "not_read":
        monkeypatch.setattr(print_gates, "PRINTED_DASHES", [])
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000001")
        under = [(element, "ProductOrService=Service;", "5000")]
        _year(
            db, accession, "OperatingExpenses", opex, [element, "OperatingExpenses"],
            under if read == "member_value" else [], end=end,
        )  # fmt: skip
        served, reasons, _ = _serve_from(db, "OperatingExpenses")
        family = conn.execute(
            "select family from analytics.canonical_fact where company_id=%s", (db.co,)
        ).fetchall()
    day = date.fromisoformat(end)
    if read == "dash_read":
        assert served == {day: 0}, reasons
        assert family == [("company_tag_map:printed_zero",)]
    elif read == "not_read":
        assert not served
        assert reasons[day] == "revenue_line_unvalued"
    else:  # a figure under a member: the line is not a dash, whatever was recorded
        assert not served
        assert reasons[day] == "revenue_printed_not_resolved"


_OLLI = "OperatingLeaseLeaseIncome"
# AMH 10-Q 0001562401-21-000139 R4 and 10-K 0001562401-22-000039 R5 (FILING-CHECKED)
_AMH = [
    ("0001562401-21-000139", "10-Q", "2021-11-05", "2021-09-30", 3, "",
     {_OLLI: "965790000", "OperatingExpenses": "854693000", "GainLossOnSaleOfProperties": "36401000",
      "OtherOperatingIncomeExpenseNet": "1738000", "ProfitLoss": "149236000"}),
    ("0001562401-22-000039", "10-K", "2022-02-25", "2021-12-31", 4,
     "ProductOrService=RentFromSingleFamilyProperties;",
     {_OLLI: "1303882000", "OperatingExpenses": "1147004000", "GainLossOnSaleOfProperties": "49696000",
      "OtherOperatingIncomeExpenseNet": "3985000", "ProfitLoss": "210559000"}),
]  # fmt: skip


def _amh(conn, closes=True):
    """AMH 9M and FY 2021 as filed, the expense total as the cited core fact, and the Q4 period row."""
    db = _Db(conn, "0001562401")
    for n, (accession, form, filed, end, qtrs, segments, lines) in enumerate(_AMH):
        fid = db.fsn_filing(accession, form, filed)
        for line, (tag, value) in enumerate(lines.items(), 1):
            db.conn.execute(
                "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s,4,%s,'IS',%s)",
                (fid, line, db.tag(tag)),
            )
            dim = 0
            if tag == _OLLI and segments:
                dim = _one(
                    conn,
                    "insert into fsn.dim (dimh, segments) values (%s,%s) returning id",
                    f"0x{n}{db.co}",
                    segments,
                )
            if tag == "ProfitLoss" and not closes:
                value = "1"
            db.conn.execute(
                "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) "
                "values (%s,%s,%s,%s,%s,'USD',%s,%s)",
                (fid, db.co, db.tag(tag), end, qtrs, dim, Decimal(value)),
            )
        for arc, (tag, weight) in enumerate(
            [(_OLLI, 1), ("OperatingExpenses", -1), ("GainLossOnSaleOfProperties", 1),
             ("OtherOperatingIncomeExpenseNet", 1)], 1
        ):  # fmt: skip
            db.conn.execute(
                "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) "
                "values (%s,9,%s,%s,%s,%s)",
                (fid, arc, db.tag("ProfitLoss"), db.tag(tag), weight),
            )
        db.fact(
            "OperatingExpenses", "2021-01-01", end, lines["OperatingExpenses"],
            accession, form, filed,
        )  # fmt: skip
    conn.execute(
        "insert into core.period (company_id, start_date, end_date, period_type) "
        "values (%s,'2021-10-01','2021-12-31','duration')",
        (db.co,),
    )
    return db


@pytest.mark.integration
@pytest.mark.parametrize("closes", [True, False], ids=["closes", "does_not_close"])
def test_amh_q4_is_the_member_filed_total_line_less_nine_months(
    isolated_database_url, closes
):
    with psycopg.connect(isolated_database_url) as conn:
        db = _amh(conn, closes)
        _served, reasons, rev = _serve_from(db, "OperatingExpenses")
        got = _cited_values(db, rev)
        # a quarter that cites both expense facts takes the same line from each filing, member or whole column
        legs = [
            r[0]
            for r in conn.execute(
                "select id from core.fact where company_id=%s order by id", (db.co,)
            ).fetchall()
        ]
        derived = [
            dict(canonical_concept_id=rev, period_id=0, value=Decimal("292311000"), source_fact_ids=legs)
        ]  # fmt: skip
        apply_print_gates(
            conn, db.co, derived, {"held": [], "blanks": []},
            {0: (date(2021, 10, 1), date(2021, 12, 31), "duration")},
            {rev: ("revenue_sanity_resolved", "income_statement")}, lambda *a: "Q", "r",
        )  # fmt: skip
        cells = dict(
            conn.execute(
                "select p.start_date, f.value from analytics.canonical_fact f join core.period p on p.id = f.period_id "
                "where f.company_id=%s and f.canonical_concept_id=%s and p.end_date = '2021-12-31'",
                (db.co, rev),
            ).fetchall()
        )
    q4 = date(2021, 10, 1)
    if closes:
        # Q4 = FY 1,303,882 - 9M 965,790
        assert [c["value"] for c in derived] == [Decimal("338092000")]
        assert cells[q4] == Decimal("338092000"), (cells, reasons)
        assert cells[date(2021, 1, 1)] == Decimal("1303882000")
        assert got >= {
            (_OLLI, "ProductOrService=RentFromSingleFamilyProperties;", "0001562401-22-000039"),
            (_OLLI, "", "0001562401-21-000139"),
        }  # fmt: skip
    else:
        assert q4 not in cells and date(2021, 1, 1) not in cells
        assert reasons[date(2021, 12, 31)] == "revenue_printed_not_resolved"


def test_a_member_filed_revenue_line_is_never_proven():
    shown = Shown(
        company_id=1, data_point_name="revenue_sanity_resolved", period_grain="Q",
        period_start=date(2021, 10, 1), period_end=date(2021, 12, 31), value=Decimal("338092000"),
        tags=(_OLLI,), accession="0001562401-22-000039", source_fact_ids=(), is_derived=True,
        claim=Claim("concept", "IS", tags=(_OLLI,)), member_line=True,
    )  # fmt: skip
    proof = prove_cell(shown, None, None)
    assert proof.verdict == "UNCHECKED"
    assert proof.reason_text.startswith("derived: the revenue line is filed under")


@pytest.mark.integration
def test_a_half_year_cell_that_is_blanked_carries_its_reason(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000001")
        accession = "0000000001-20-000002"
        fid = db.fsn_filing(accession, "10-Q", "2020-08-01")
        db.conn.execute(
            "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s,4,10,'IS',%s)",
            (fid, db.tag("OperatingExpenses")),
        )
        db.value(fid, "OperatingExpenses", "2020-06-30", 2, "700")
        db.fact(
            "OperatingExpenses", "2020-01-01", "2020-06-30", "700", accession, "10-Q",
            "2020-08-01",
        )  # fmt: skip
        served, reasons, _ = _serve_from(db, "OperatingExpenses")
        grains = conn.execute(
            "select period_grain, reason_code from analytics.cell_blank_reason where company_id=%s",
            (db.co,),
        ).fetchall()
    assert not served
    assert grains == [("TP", "no_revenue_line")], reasons


def test_a_dash_is_no_zero_when_the_line_holds_a_figure_under_a_member():
    """A company element called 'Total revenue' with a figure under a member is not a blank line."""
    face = [("ServiceFees", "Total revenue")]
    values = [("ServiceFees", True, "ProductOrService=Service;", Decimal(5000), 1)]
    got = printed_revenue(face, values, dashed=frozenset({"ServiceFees"}))
    assert got[:3] == ("revenue_printed_not_resolved", (), None)


@pytest.mark.integration
@pytest.mark.parametrize(
    "own_print,q4",
    [("1303882000", "338092000"), ("1300000000", None)],
    ids=["year_is_the_own_print", "year_was_restated"],
)
def test_the_q4_hold_judges_the_year_the_print_gate_serves(
    isolated_database_url, monkeypatch, own_print, q4
):
    """Order pin: print gates, then the restated-Q4 hold. The first gate pass is switched off so that the pass after the
    authority gate is the one that turns the year from the expense total (1,147,004) into the printed revenue."""
    real, calls = ctm.apply_print_gates, []

    def second_pass_only(*args):
        calls.append(1)
        if len(calls) > 1:
            real(*args)

    monkeypatch.setattr(ctm, "apply_print_gates", second_pass_only)
    restated = {("revenue", date(2021, 12, 31)): Decimal(own_print)}
    monkeypatch.setattr(
        derived_vintage, "load", lambda cik: derived_vintage.Source(restated=restated)
    )
    with psycopg.connect(isolated_database_url) as conn:
        db = _amh(conn)
        _served, _reasons, rev = _serve_from(db, "OperatingExpenses")
        cells = dict(
            conn.execute(
                "select p.start_date, f.value from analytics.canonical_fact f join core.period p on p.id = f.period_id "
                "where f.company_id=%s and f.canonical_concept_id=%s and p.end_date = '2021-12-31'",
                (db.co, rev),
            ).fetchall()
        )
        blanks = conn.execute(
            "select period_grain, reason_code from analytics.cell_blank_reason where company_id=%s "
            "and period_start = '2021-10-01'",
            (db.co,),
        ).fetchall()
    assert len(calls) == 2
    assert cells[date(2021, 1, 1)] == Decimal("1303882000")
    if q4:
        assert cells[date(2021, 10, 1)] == Decimal(q4) and not blanks
    else:
        assert date(2021, 10, 1) not in cells
        assert blanks == [("Q", "mixed_vintage_inputs")]


def _page(*rows):
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table>{body}</table>"


_ANCHORS = [
    dict(lb="Total operating expenses", value="1328382", result=False),
    dict(lb="Loss from operations", value="-1328382", result=True),
    dict(lb="Interest expense", value="632387", result=False),
    dict(lb="Net loss", value="-1958180", result=True),
]
_FACE_REST = (
    ["Total operating expenses", "1,328,382", "1,500,000"],
    ["Loss from operations", "(1,328,382", ")", "(1,500,000", ")"],
    ["Interest expense", "632,387", "700,000"],
    ["Net loss", "(1,958,180", ")", "(2,200,000", ")"],
)


@pytest.mark.parametrize(
    "revenue,rest,dashed",
    [
        (["Revenue", "$", "—", "$", "—"], _FACE_REST, True),
        (["Revenue", "—", "5,000"], _FACE_REST, True),  # dash in this period only
        (["Revenue", "5,000", "—"], _FACE_REST, False),  # dash in the other column
        (["Revenue", "", ""], _FACE_REST, False),  # an empty cell is not a dash
        (["Revenue", "—", "—"], _FACE_REST[:1], False),  # one line: not the face
        # a short discussion table that prints two of the face's lines is not the face
        (["Revenue", "—", "—"], _FACE_REST[:2], False),
    ],
)
def test_the_dash_is_read_in_the_periods_column_of_the_face(revenue, rest, dashed):
    anchors = _ANCHORS + [dict(lb="Other income", value="2500", result=False)]
    got = revenue_face_dash.evidence(_page(revenue, *rest), {"lb": "Revenue"}, anchors)
    assert bool(got) is dashed, got


_EXP = [
    ("SellingAndMarketingExpense", "Sales and marketing"),
    ("ResearchAndDevelopmentExpense", "R&D"),
]


def test_a_gain_or_loss_element_is_no_revenue_line_whatever_its_name_says():
    """AQB FY2024 10-K 0001603978-26-000029 R4: 'Asset impairment, net' is tagged GainLossOnSalesOfAssets..."""
    face = [
        ("CostsAndExpensesAbstract", "Costs and expenses"),
        *_EXP,
        ("GainLossOnSalesOfAssetsAndAssetImpairmentCharges", "Asset impairment, net"),
        ("CostsAndExpenses", "Total costs and expenses"),
    ]
    values = [
        (
            "GainLossOnSalesOfAssetsAndAssetImpairmentCharges",
            False,
            "",
            Decimal(-190732),
            1,
        )
    ]
    assert printed_revenue(face, values)[0] == "no_revenue_line"
    assert revenue_lines_of(face) == []


def test_a_revenue_line_is_found_by_caption_and_place_not_by_element_name():
    face = [
        ("RevenuesAbstract", "Revenues:"),
        ("RentalIncomeNet", "Rental income"),  # under the revenue header
        ("GainLossOnSaleOfThings", "Net result of disposals"),
        ("DisposalThing", "Gain on disposal"),
        ("CostsAndExpensesAbstract", "Costs and expenses"),
        (
            "SalesforceThing",
            "Field support",
        ),  # a name that says sales, a caption that does not
        ("OperatingIncomeLoss", "Operating loss"),
        (
            "SublicenseRevenue",
            "Total revenue share of joint venture",
        ),  # below the result
    ]
    assert revenue_lines_of(face) == ["RentalIncomeNet"]


# ABEO FY2024 10-K 0001493152-25-010978: 'License and other revenues $ -'; the total is filed empty, a member holds 0
_ABEO = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "License and other revenues",
)
_MEMBER = "ProductOrService=License;TypeOfArrangement=Sublicense;"


@pytest.mark.parametrize(
    "member,dashed,reason,value",
    [
        ("0", True, "", Decimal(0)),
        ("0", False, "revenue_line_unvalued", None),
        ("5000", True, "revenue_printed_not_resolved", None),
    ],
)
def test_a_member_row_of_zero_is_no_member_value(member, dashed, reason, value):
    values = [(_ABEO[0], True, _MEMBER, Decimal(member), 1)]
    got = printed_revenue(
        [_ABEO], values, dashed=frozenset({_ABEO[0]} if dashed else ())
    )
    assert (got[0], got[2]) == (reason, value)
    assert print_gates.PRINTED_DASHES  # the ABEO filing is in the committed evidence
    assert (
        "0001493152-25-010978",
        date(2024, 12, 31),
        4,
        _ABEO[0],
    ) in print_gates.PRINTED_DASHES


def test_the_nvno_dash_is_read_over_the_empty_total_cell():
    """NVNO FY2020 10-K 0001493152-21-007526: 'Royalty income $- / $31,243', 'Total Revenues [blank] / 31,243'."""
    anchors = [
        dict(lb="Selling, general and administrative", value="4882877", result=False),
        dict(lb="Loss from Operations", value="-9000000", result=True),
    ]
    rest = (
        ["Selling, general and administrative", "4,882,877", "4,000,000"],
        ["Loss from Operations", "(9,000,000", ")", "(8,000,000", ")"],
    )

    def read(member_row, total=("31,243",)):
        page = _page(["Revenues:"], member_row, ["Total Revenues", "", *total], *rest)
        return revenue_face_dash.evidence(page, {"lb": "Total Revenues"}, anchors)

    assert read(["Royalty income", "$-", "$31,243"])
    assert read(["Royalty income", "$ -", "31,243"])
    assert read(["Royalty income", "nil", "31,243"])
    assert (
        read(["Royalty income", "31,243", "$-"]) is None
    )  # the dash is the other year's
    assert (
        read(["Royalty income", "500", "31,243"]) is None
    )  # a figure in the period, not a dash
    assert read(["Royalty income", "-", "31,243"], total=("99,999",)) is None
    assert revenue_face_dash.evidence(
        _page(["Revenues:"], ["Royalty income", "$-", "31,243"], *rest),
        {"lb": "Royalty income"},
        anchors,
    )


@pytest.mark.parametrize(
    "token", ["—", "–", "-", "$ -", "$-", "nil", "Nil", "−", "$ —"]
)
def test_every_printed_nil_form_is_a_dash(token):
    assert face_dash.DASH.match(token)


@pytest.mark.parametrize("token", ["", "$", "0", "1-2", "n/a", "nil-rate"])
def test_what_is_not_a_printed_nil(token):
    assert not face_dash.DASH.match(token)


# Verify 3 (.runs/2026-12-27-x262-preserve-verify-3.md), filings read 2026-12-27


@pytest.mark.integration
def test_5773_is_held_only_on_the_printed_page(isolated_database_url, monkeypatch):
    """Real reading of 0001493152-21-008929: the face does not add up. With no reading, the XBRL screen holds nothing."""
    monkeypatch.setattr(print_gates, "_printed_fails", _PRINTED_FAILS)
    test_5773_a_total_that_does_not_foot_is_held(isolated_database_url, "31560781")


@pytest.mark.integration
def test_the_xbrl_screen_alone_holds_nothing(isolated_database_url, monkeypatch):
    monkeypatch.setattr(print_gates, "_printed_fails", _PRINTED_FAILS)
    monkeypatch.setattr(print_gates, "FACE_FAILURES", [])
    with pytest.raises(AssertionError, match="31560781"):
        test_5773_a_total_that_does_not_foot_is_held(isolated_database_url, "31560781")


def _balance(header, rows, total_label, total):
    return _page([header], *rows, [total_label, total, "1"])


@pytest.mark.parametrize(
    "tag,header,label,total,figures",
    [
        # HRB 0001838862-21-000028: the XBRL swaps the income-tax-receivable columns
        ("AssetsCurrent", "Current assets:", "Total current assets", "3,086,736",
         ["2,661,914", "211,106", "133,197", "28,477", "52,042"]),
        # CPK 0001628280-21-003104: the calc tree leaves cash out
        ("AssetsCurrent", "Current Assets", "Total current assets", "134,826",
         ["6,985", "50,899", "(1,337)", "20,846", "5,824", "6,067", "5,144", "3,541", "20,050", "13,928", "—", "2,879"]),
        # MSM 0001003078-15-000017: the revolver is tagged 313,000 and printed 288,000
        ("LiabilitiesCurrent", "Current Liabilities:", "Total current liabilities", "512,437",
         ["288,000", "26,338", "117,276", "80,823"]),
    ],
    ids=["hrb", "cpk", "msm"],
)  # fmt: skip
def test_a_printed_balance_sheet_that_adds_up_is_not_a_failed_print(
    tag, header, label, total, figures
):
    value = int(total.replace(",", "")) * 1000
    rows = [[f"Line {n}", f, "1"] for n, f in enumerate(figures)]
    page = _balance(header, rows, label, total)
    assert face_footing.verdict(page, tag, label, value)[0] == "foots"
    short = _balance(header, rows[1:], label, total)  # a line is missing
    assert face_footing.verdict(short, tag, label, value)[0] == "fails"
    assert face_footing.verdict(short, tag, "Another total", value)[0] == "unreadable"
    blank_cell = _balance(
        header, [["Line x", "5"], *rows[1:]], label, total
    )  # which column is blank is not known
    assert face_footing.verdict(blank_cell, tag, label, value)[0] == "unreadable"
    for acc in ("0001838862-21-000028", "0001628280-21-003104", "0001003078-15-000017"):
        assert not any(a == acc for a, *_ in print_gates.FACE_FAILURES)


def test_a_printed_subtotal_is_not_counted_twice():
    rows = [["Cash", "10", "1"], ["Gross receivables", "7", "1"], ["Allowance", "(2)", "1"],
            ["Receivables, net", "5", "1"], ["Other", "3", "1"]]  # fmt: skip
    page = _balance("Current assets:", rows, "Total current assets", "18")
    assert (
        face_footing.verdict(page, "AssetsCurrent", "Total current assets", 18)[0]
        == "foots"
    )


# NGNE FY2019 10-K 0001193125-20-071545: 'Revenue (Note 9) $ —'; the XBRL holds only a contract's minimum and maximum
_NGNE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenue (Note 9)")


def test_a_contract_term_under_a_range_member_is_no_figure_of_the_statement():
    values = [(_NGNE[0], True, "Range=Minimum;", Decimal(100000000), 1),
              (_NGNE[0], True, "Range=Maximum;", Decimal(1000000000), 2)]  # fmt: skip
    assert printed_revenue([_NGNE], values)[0] == "revenue_line_unvalued"
    got = printed_revenue([_NGNE], values, dashed=frozenset({_NGNE[0]}))
    assert (got[0], got[2]) == ("", Decimal(0))
    assert (
        "0001193125-20-071545",
        date(2019, 12, 31),
        4,
        _NGNE[0],
    ) in print_gates.PRINTED_DASHES


def test_a_filed_zero_on_a_companys_revenue_line_is_served():
    """PPCB FY June 2016 0001144204-16-125808 R4: 'Revenue $ 0' filed on RoyaltyRevenue."""
    face = [("RoyaltyRevenue", "Revenue")]
    got = printed_revenue(face, [("RoyaltyRevenue", False, "", Decimal(0), 7)])
    assert got == ("", (("RoyaltyRevenue", ""),), Decimal(0), [7])
    other = face + [("GrantRevenue", "Grant revenue")]
    zero = [("RoyaltyRevenue", False, "", Decimal(0), 7)]
    assert printed_revenue(other, zero)[0] == "revenue_line_unvalued"


def test_the_dash_is_read_from_the_revenue_row_not_a_later_row_of_the_same_caption():
    """IOR FY2021 0001387131-22-003959: 'Revenues: Other income $ —' and, below the result, 'Other income 1,179'."""
    anchors = [dict(lb="Total operating expenses", value="1578", result=False),
               dict(lb="Net operating loss", value="-1578", result=True)]  # fmt: skip
    page = _page(["Revenues:"], ["Other income", "—", "—"], ["Total operating expenses", "1,578", "2,000"],
                 ["Net operating loss", "(1,578", ")", "(2,000", ")"], ["Other income", "1,179", "900"])  # fmt: skip
    assert revenue_face_dash.evidence(page, {"lb": "Other income"}, anchors)
    assert (
        "0001387131-22-003959",
        date(2021, 12, 31),
        4,
        "Revenues",
    ) in print_gates.PRINTED_DASHES


@pytest.mark.integration
def test_a_list_element_is_never_a_revenue_line(isolated_database_url):
    """GYRE FY2019 0001564590-20-005546: 'Contract revenue $ —' beside TypeOfRevenueExtensibleList."""
    element = "RevenueFromContractWithCustomerExcludingAssessedTax"
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0001124105")
        conn.execute(
            "insert into fsn.tag (tag, version, datatype, abstract) values ('TypeOfRevenueExtensibleList','2020','extensibleList',false)"
        )
        _year(
            db, "0001564590-20-005546", "OperatingExpenses", "57277000",
            [(element, "Contract revenue"), ("TypeOfRevenueExtensibleList", "Type of Revenue [Extensible List]"), "OperatingExpenses"], end="2019-12-31",
        )  # fmt: skip
        served, reasons, _ = _serve_from(db, "OperatingExpenses")
    assert served == {date(2019, 12, 31): 0}, reasons
