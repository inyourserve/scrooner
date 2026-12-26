"""X248 (structural_loader.NO_LINE_RULE): a data point the resolver reads as `no_role` withdraws the loader's own value
rows of an earlier release. Fixtures are the resolver's revenue rows of five companies whose income statement prints
operating expenses and no revenue line; the stale map row is 'Total operating expenses' mapped to revenue."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common import company_rules
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import structural_loader as sl

FIXTURES = Path(__file__).parents[1] / "fixtures/no_revenue_line"
TICKERS = ("PDSB", "TRVI", "CELC", "OMER", "ETON")
REVENUE = "revenue_sanity_resolved"


def _no_line(ticker: str) -> list[tuple]:
    got: list[tuple] = []
    sl.read_claims(FIXTURES / f"{ticker}.csv", no_line=got)
    return got


def _stale(rid: int, year: int, **kw) -> dict:
    return {
        "id": rid,
        "rule_id": sl.RULE_ID,
        "canonical_concept_id": 7,
        "parent_concept_id": None,
        "decision": "concept",
        "tag": "OperatingExpenses",
        "era_from": date(year, 1, 1),
        "era_to": date(year, 12, 31),
        **kw,
    }


def test_no_role_rows_are_read_since_2015_only():
    got = _no_line("PDSB")
    assert sorted(pe.year for _, _, _, pe in got) == list(range(2015, 2026))
    assert {(cik, t, dp) for cik, t, dp, _ in got} == {
        ("0001472091", "PDSB", "revenue")
    }


def test_a_no_role_row_before_2015_withdraws_nothing(tmp_path: Path):
    """Mutation: collect no_role rows without the SINCE bound -> the 2014 row is withdrawn."""
    head, *rows = (FIXTURES / "PDSB.csv").read_text().splitlines()
    early = next(r for r in rows if ",2015-12-31," in r).replace(
        ",2015-12-31,", ",2014-12-31,"
    )
    path = tmp_path / "PDSB.csv"
    path.write_text(f"{head}\n{early}\n")
    got: list[tuple] = []
    sl.read_claims(path, no_line=got)
    plan = sl.plan_company(
        [_stale(1, 2014)], [], {7: REVENUE}, {(7, pe) for _, _, _, pe in got}
    )
    assert got == []
    assert plan.own_delete == plan.withdrawn == []


def test_only_own_value_rows_of_a_decided_period_are_withdrawn():
    """Mutation: no withdrawal in plan_company -> nothing is deleted."""
    existing = [
        _stale(1, 2025),
        _stale(2, 2012),  # a year the resolver did not decide
        _stale(3, 2025, rule_id="company_tag_map.docmap@1"),  # not the loader's row
        _stale(4, 2025, canonical_concept_id=8),  # another data point
        _stale(5, 2025, decision="not_in_template", tag=None),  # a reason, not a value
    ]
    plan = sl.plan_company(existing, [], {7: REVENUE}, {(7, date(2025, 12, 31))})
    assert plan.own_delete == plan.withdrawn == [1]
    assert plan.deletes == [] and plan.inserts == [] and plan.updates == []
    assert sorted(r["id"] for r in plan.merged) == [2, 3, 4, 5]


@pytest.mark.integration
def test_load_withdraws_operating_expenses_served_as_revenue(isolated_database_url):
    """PDSB's only revenue claim is before 2015 (dropped), so before X248 its eleven stale rows survived every load;
    TRVI, CELC, OMER and ETON had another loadable revenue claim, which already replaced theirs.
    Mutation: drop the `withdraw` argument of plan_company in load() -> PDSB keeps its rows."""
    stale: dict[str, tuple[int, list[int]]] = {}
    with psycopg.connect(isolated_database_url) as conn:
        concept = conn.execute(
            "select id from analytics.canonical_concept where name = %s", (REVENUE,)
        ).fetchone()
        concept = (
            concept
            or conn.execute(
                "insert into analytics.canonical_concept (name, statement, combination_mode)"
                " values (%s,'income_statement','first_match') returning id",
                (REVENUE,),
            ).fetchone()
        )[0]
        # the taxonomy of the mapped claims' tags, so OMER's and ETON's claims load as they do in production
        for tag in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"):
            conn.execute(
                "insert into core.concept (taxonomy, tag) values ('us-gaap', %s) on conflict do nothing",
                (tag,),
            )
        for ticker in TICKERS:
            got = _no_line(ticker)
            cid = conn.execute(
                "insert into core.company (cik, company_name, primary_ticker) values (%s,%s,%s) returning id",
                (got[0][0], ticker, ticker),
            ).fetchone()[0]
            years = sorted(pe.year for _, _, _, pe in got)
            stale[ticker] = (cid, years)
            for year in years:
                # PDSB FY2019 and FY2020 served the R&D line, not total operating expenses (0001140361-20-007252,
                # 0001140361-21-009142): the withdrawal is by data point and period, whatever line was mapped
                tag = (
                    "ResearchAndDevelopmentExpense"
                    if ticker == "PDSB" and year in (2019, 2020)
                    else "OperatingExpenses"
                )
                conn.execute(
                    "insert into analytics.company_tag_map (company_id, taxonomy, tag, stmt, decision,"
                    " canonical_concept_id, sign, era_from, era_to, decided_by, rule_id)"
                    " values (%s,'us-gaap',%s,'IS','concept',%s,1,%s,%s,'structural_resolver',%s)",
                    (cid, tag, concept, f"{year}-01-01", f"{year}-12-31", sl.RULE_ID),
                )
        conn.commit()
        rnd = (
            "select extract(year from era_from)::int from analytics.company_tag_map"
            " where company_id = %s and tag = 'ResearchAndDevelopmentExpense' order by 1"
        )
        assert conn.execute(rnd, (stale["PDSB"][0],)).fetchall() == [(2019,), (2020,)]
        for ticker, (cid, years) in stale.items():
            stats = sl.load(
                conn, FIXTURES, apply=True, company_ids={cid}, check_values=False
            )
            assert stats["blocked"] == {}
            # ETON has claims and a no_role year: its rows are replaced by the claims, none is "withdrawn"
            # (mutation: withdraw keys that have claims too -> the count inflates)
            (company,) = stats["companies"].values()
            assert company["previously_structural"] == len(years), ticker
            assert company["withdrawn_no_line"] == (
                len(years) if ticker == "PDSB" else 0
            ), ticker
            left = conn.execute(
                "select era_from from analytics.company_tag_map where company_id = %s and tag in ('OperatingExpenses', 'ResearchAndDevelopmentExpense')",
                (cid,),
            ).fetchall()
            assert left == [], ticker
        assert stale["PDSB"][1] == list(range(2015, 2026))


def test_a_cell_with_no_value_in_the_filing_is_held_whatever_the_mapper_serves():
    row = company_rules.rows("cell.hold")["0001472091"]
    assert row["reason"] == "no_revenue_line"
    assert "0001140361-26-012030" in row["evidence"]
    assert company_rules.parse_cell_holds(row["value"]) == [
        (REVENUE, "FY", date(2025, 12, 31), None)
    ]
    periods = {
        1: (date(2025, 1, 1), date(2025, 12, 31), "duration"),
        2: (date(2024, 1, 1), date(2024, 12, 31), "duration"),
    }
    cells = [
        {"canonical_concept_id": 7, "period_id": p, "value": Decimal("31543959")}
        for p in periods
    ]
    stats: dict = {"held": [], "blanks": []}
    ctm.apply_cell_holds(cells, stats, row, periods, {7: (REVENUE, "income_statement")})
    assert [c["period_id"] for c in cells] == [
        2
    ]  # FY2024 is not filing-checked: no hold
    assert [(b["period_id"], b["reason_code"]) for b in stats["blanks"]] == [
        (1, "no_revenue_line")
    ]
    assert "filing prints" in stats["blanks"][0]["reason"]
