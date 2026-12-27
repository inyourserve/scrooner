"""The rank source rule (orchestrator/universe.py). 2026-12-27: companies with no market cap were ordered by 10-K/10-Q count
alone, so a 20-F or 40-F filer (NXT Energy) was never ranked."""

from datetime import date
from decimal import Decimal

import psycopg

from scrooner_pipeline.orchestrator import universe

SHARDS = [
    {"rank": "1", "company_id": "1", "cik": "c1", "ticker": "BIG", "name": "Big", "mcap_bn": "9", "excluded": ""}
]  # fmt: skip
COMPANIES = {i: universe.Company(i, f"c{i}", f"T{i}", f"Co {i}") for i in range(1, 6)}


def test_order_cap_and_carried_decisions():
    rows = universe.rank_universe(
        SHARDS,
        COMPANIES,
        market_caps={3: (Decimal("2000000000"), date(2026, 12, 1))},
        report_counts={2: 4, 3: 1, 4: 9, 5: 2},
        loaded=[],
        previous=[{"company_id": "4", "ticker": "", "excluded": "excluded:x", "flags": "f"}],
        size=4,
    )  # fmt: skip
    assert [r["company_id"] for r in rows] == [1, 3, 4, 2]
    assert [r["rank"] for r in rows] == [1, 2, 3, 4]
    assert rows[1]["mcap_bn"] == "2.000"
    assert (rows[2]["excluded"], rows[2]["flags"]) == ("excluded:x", "f")


def test_foreign_annual_reports_count_like_domestic_ones(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        ids = {}
        for cik, forms in (
            ("0000000001", ["20-F", "20-F", "40-F"]),
            ("0000000002", ["10-K", "10-Q"]),
            ("0000000003", ["8-K", "20-F/A"]),
        ):
            ids[cik] = c.execute(
                "insert into core.company (cik, company_name) values (%s, 'x') returning id",
                (cik,),
            ).fetchone()[0]
            for n, form in enumerate(forms):
                c.execute(
                    "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report)"
                    " values (%s, %s, %s, '2020-03-01', '2019-12-31')",
                    (ids[cik], f"{cik}-{n}", form),
                )
        inputs = universe.read_inputs(c)
    rows = universe.rank_universe([], **inputs)
    assert [r["cik"] for r in rows] == ["0000000001", "0000000002"]
    assert rows[0]["rank_basis"].endswith("(3)")
