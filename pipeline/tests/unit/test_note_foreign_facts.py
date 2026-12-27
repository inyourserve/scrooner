"""The note-level foreign-fact report (scripts/note_foreign_facts.py): lists, never hides."""

import contextlib
import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import psycopg

from scrooner_pipeline.common import usd_guard

SPEC = importlib.util.spec_from_file_location(
    "note_foreign_facts",
    Path(__file__).resolve().parents[2] / "scripts" / "note_foreign_facts.py",
)
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)


def _seed(conn) -> int:
    one = lambda sql, *p: conn.execute(sql, p).fetchone()[0]  # noqa: E731
    cid = one(
        "insert into core.company (cik, company_name) values ('0990200001', 'US') returning id"
    )
    raw = one(
        "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status)"
        " values ('0990200001', 'u', 's', 'p', 200) returning id"
    )
    filing = one(
        "insert into core.filing (company_id, accession_number, form) values (%s, 'a', '10-K') returning id",
        cid,
    )
    period = one(
        "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period)"
        " values (%s, %s, %s, 'instant', 2025, 'FY') returning id",
        cid,
        date(2025, 12, 31),
        date(2025, 12, 31),
    )
    for tag, unit, current in (
        ("Assets", "usd", True),
        ("DebtInstrumentFaceAmount", "eur", True),  # counted
        ("DebtInstrumentFaceAmount", "eur/shares", True),  # counted
        ("OilReserves", "bbl", True),  # not a currency
        ("Revenues", "eur", True),  # an anchor tag: the hide's business, not this report's
        ("LineOfCredit", "gbp", False),  # not authoritative
    ):  # fmt: skip
        concept = one(
            "insert into core.concept (taxonomy, tag) values ('us-gaap', %s)"
            " on conflict (taxonomy, tag) do update set tag = excluded.tag returning id",
            tag,
        )
        unit_id = one(
            "insert into core.unit (unit_name) values (%s)"
            " on conflict (unit_name) do update set unit_name = excluded.unit_name returning id",
            unit,
        )
        conn.execute(
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative,"
            " raw_object_id) values (%s, %s, %s, %s, %s, 1, %s, %s)",
            (cid, concept, unit_id, period, filing, current, raw),
        )
    return cid


def test_counts_non_anchor_foreign_money_and_hides_nothing(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        cid = _seed(conn)
        rows = script.report(conn, [cid])
        assert [(r["currency"], r["facts"]) for r in rows] == [("EUR", 2)]
        # the only foreign anchor is a stray one: whatever the guard says, the report states it and changes nothing
        assert rows[0]["hidden_as_non_usd"] == (
            cid in usd_guard.non_usd_companies(conn, [cid])
        )


def test_a_batch_past_the_cap_is_split_and_the_unreadable_company_is_named():
    """One slow company must not lose the whole report."""

    class Conn:
        def transaction(self):
            return contextlib.nullcontext()

        def execute(self, sql, params):
            ids = params[0]
            if 2 in ids:
                raise psycopg.errors.QueryCanceled()
            return SimpleNamespace(fetchall=lambda: [(i, "eur", 1) for i in ids])

    unread: list[int] = []
    got = script._facts(Conn(), [1, 2, 3, 4], [], unread)
    assert ([r[0] for r in got], unread) == ([1, 3, 4], [2])
