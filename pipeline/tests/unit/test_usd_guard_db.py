"""The guard on a migrated scratch database: a CAD reporter keeps no money or price-based metric value."""

from __future__ import annotations

import importlib.util
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.screener.resolve import resolve_most_recent_values

END = date(2025, 12, 31)
METRICS = ("ebitda", "gross_margin", "market_cap", "ev_ebitda")
spec = importlib.util.spec_from_file_location(
    "recalc", Path(__file__).resolve().parents[3] / "scripts" / "ci" / "recalc.py"
)
recalc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recalc)


def _company(conn, cik: str, unit: str) -> int:
    """A registrant with no fsn filing whose balance sheet is tagged in `unit`."""
    one = lambda sql, *p: conn.execute(sql, p).fetchone()[0]  # noqa: E731
    cid = one(
        "insert into core.company (cik, company_name) values (%s, %s) returning id",
        cik,
        f"Co {unit}",
    )
    concept = one(
        "insert into core.concept (taxonomy, tag) values ('us-gaap', 'Assets') "
        "on conflict (taxonomy, tag) do update set tag = excluded.tag returning id"
    )
    unit_id = one(
        "insert into core.unit (unit_name) values (%s) "
        "on conflict (unit_name) do update set unit_name = excluded.unit_name returning id",
        unit,
    )
    period = one(
        "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
        "values (%s, %s, %s, 'instant', 2025, 'FY') returning id",
        cid, END, END,
    )  # fmt: skip
    raw = one(
        "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) "
        "values (%s, 'u', %s, %s, 200) returning id",
        cik, cik, cik,
    )  # fmt: skip
    filing = one(
        "insert into core.filing (company_id, accession_number, form) values (%s, %s, '40-F') returning id",
        cid,
        cik,
    )
    conn.execute(
        "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, raw_object_id, value, "
        "is_derived, is_authoritative) values (%s, %s, %s, %s, %s, %s, 1, false, true)",
        (cid, concept, unit_id, period, filing, raw),
    )
    # the calculators' input read from that fact: what a ratio without source_fact_ids inherits its currency from
    for name in ("revenue", "cost_of_revenue"):  # gross_margin's inputs
        conn.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
            "select %s, %s, %s, 1, array[id] from core.fact where company_id = %s",
            (cid, _input_concept(conn, name), period, cid),
        )
    # one quarter of the other formulas' inputs: located, so the company's face facts decide what the trace cannot
    quarter = one(
        "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
        "values (%s, %s, %s, 'duration', 2025, 'Q4') returning id",
        cid, date(2025, 10, 1), END,
    )  # fmt: skip
    for name in ("operating_income", "total_debt"):
        conn.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
            "select %s, %s, %s, 1, array[id] from core.fact where company_id = %s",
            (cid, _input_concept(conn, name), quarter, cid),
        )
    return cid


def _input_concept(conn, name: str) -> int:
    return conn.execute(
        "insert into analytics.canonical_concept (name, statement, combination_mode) "
        "values (%s, 'income_statement', 'sum') "
        "on conflict (name) do update set name = excluded.name returning id",
        (name,),
    ).fetchone()[0]


def _build(conn):
    ids = {}
    for name in METRICS:
        ids[name] = conn.execute(
            "insert into analytics.metric_definition (metric_name, formula_version, formula_description) "
            "values (%s, 1, 'test') returning id",
            (name,),
        ).fetchone()[0]
    cad, usd = _company(conn, "0990100001", "cad"), _company(conn, "0990100002", "usd")
    for cid in (cad, usd):
        for name, mid in ids.items():
            conn.execute(
                "insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end, "
                "period_label, value) values (%s, %s, %s, %s, 'TTM', 7909000000)",
                (cid, mid, date(2025, 1, 1), END),
            )
    return ids, cad, usd


def _values(conn, cid):
    return {
        name: (value, reason)
        for name, value, reason in conn.execute(
            "select d.metric_name, v.value, v.is_null_reason from analytics.metric_value v "
            "join analytics.metric_definition d on d.id = v.metric_definition_id where v.company_id = %s",
            (cid,),
        )
    }


def test_cad_company_has_no_money_metric(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        ids, cad, usd = _build(conn)
        resolved = resolve_most_recent_values(conn, list(ids.values()), as_of=END)
        assert resolved[(cad, ids["ebitda"])]["value"] is None
        assert resolved[(usd, ids["ebitda"])]["value"] == Decimal(7909000000)

        assert usd_guard.enforce(conn, cad) == 2
        assert usd_guard.enforce(conn, usd) == 0
        got = _values(conn, cad)
        for name in ("ebitda", "ev_ebitda"):
            assert got[name] == (None, "non_usd_reporting"), name
        for name in ("gross_margin", "market_cap"):
            assert got[name][0] == Decimal(7909000000), name
        assert all(v == Decimal(7909000000) for v, _ in _values(conn, usd).values())
        conn.rollback()


def test_a_usd_reporters_value_from_a_cny_fact_is_held(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        ids, _, usd = _build(conn)
        cny = _company(conn, "0990100004", "cny")
        fact = conn.execute(
            "select id from core.fact where company_id = %s", (cny,)
        ).fetchone()[0]
        conn.execute(
            "update analytics.metric_value set source_fact_ids = %s where company_id = %s",
            ([fact], usd),
        )
        assert usd_guard.enforce(conn, usd) == 2
        got = _values(conn, usd)
        for name in ("ebitda", "ev_ebitda"):
            assert got[name] == (None, usd_guard.FOREIGN_INPUT_REASON), name
        assert got["gross_margin"][0] == Decimal(7909000000)
        conn.rollback()


def test_mixed_and_unproven_holds_on_the_real_schema(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        ids, cad, usd = _build(conn)
        facts = [
            conn.execute(
                "select id from core.fact where company_id = %s", (cid,)
            ).fetchone()[0]
            for cid in (cad, usd)
        ]
        # the CAD company's inputs: one CAD fact and one USD fact
        conn.execute(
            "update analytics.canonical_fact set source_fact_ids = %s where company_id = %s "
            "and period_id in (select id from core.period where fiscal_period = 'FY')",
            (facts, cad),
        )
        # gross_margin: two currencies cited; ev_ebitda (CAD company) is non_usd_reporting, not unproven
        conn.execute(
            "update analytics.metric_value set source_fact_ids = %s where company_id = %s "
            "and metric_definition_id = %s",
            (facts, usd, ids["gross_margin"]),
        )
        # only the mixed ratio: ev_ebitda's quarters cannot be traced, but every input of this USD reporter is USD
        assert usd_guard.enforce(conn, usd) == 1
        assert _values(conn, usd)["gross_margin"] == (
            None,
            usd_guard.MIXED_INPUTS_REASON,
        )
        assert usd_guard.enforce(conn, cad) == 3
        got = _values(conn, cad)
        assert got["gross_margin"] == (None, usd_guard.MIXED_INPUTS_REASON)
        for name in ("ebitda", "ev_ebitda"):
            assert got[name] == (None, "non_usd_reporting"), name
        conn.rollback()


@pytest.mark.parametrize(
    "unit,twin,held", [("aud", True, 0), ("usn", False, 0), ("cny", False, 2)]
)
def test_a_usd_copy_in_the_same_filing_or_the_usn_unit_counts_as_usd(
    isolated_database_url, unit, twin, held
):
    with psycopg.connect(isolated_database_url) as conn:
        ids, _, usd = _build(conn)
        other = _company(conn, "0990100005", unit)
        fact = conn.execute(
            "select id from core.fact where company_id = %s", (other,)
        ).fetchone()[0]
        if twin:  # the same element, period, filing and figure in US dollars
            conn.execute(
                "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, raw_object_id, value, "
                "is_derived, is_authoritative) select company_id, concept_id, "
                "(select id from core.unit where unit_name = 'usd'), period_id, filing_id, raw_object_id, value, "
                "false, false from core.fact where id = %s",
                (fact,),
            )
        conn.execute(
            "update analytics.metric_value set source_fact_ids = %s where company_id = %s",
            ([fact], usd),
        )
        assert usd_guard.enforce(conn, usd) == held
        conn.rollback()


def test_recalc_usd_guard_rolls_back_a_dry_run_and_writes_only_the_listed_company(
    isolated_database_url, tmp_path, monkeypatch
):
    monkeypatch.setenv("IN_STATEMENT_TIMEOUT", "60s")
    with psycopg.connect(isolated_database_url) as conn:
        _, cad, usd = _build(conn)
        # a second CAD company that the run is not asked for
        other = _company(conn, "0990100003", "eur")
        conn.execute(
            "insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end,"
            " period_label, value) select %s, metric_definition_id, period_start, period_end, period_label, value"
            " from analytics.metric_value where company_id = %s",
            (other, cad),
        )
        conn.commit()
        ciks = ["0990100001", "0990100002"]
        dry = recalc.usd_guard_run(conn, ciks, False, tmp_path)
        assert [(r["blanked"], r["kept"]) for r in dry] == [(2, 2), (0, 4)]
        assert len((tmp_path / "usd-guard-before.csv").read_text().splitlines()) == 3
        for cid in (cad, usd, other):
            assert all(v is not None for v, _ in _values(conn, cid).values())
        conn.rollback()
        recalc.usd_guard_run(conn, ciks, True, tmp_path)
    with psycopg.connect(isolated_database_url) as conn:
        assert _values(conn, cad)["ebitda"] == (None, "non_usd_reporting")
        assert _values(conn, cad)["gross_margin"][0] == Decimal(7909000000)
        for cid in (usd, other):
            assert all(v is not None for v, _ in _values(conn, cid).values())


def _fsn_filing(conn, accession, cid, tag, stmt, inpth=False):
    filing = conn.execute(
        "insert into fsn.filing (accession, company_id, cik, form, fsn_set) values (%s, %s, 'c', '10-K', 's') "
        "on conflict (accession) do update set form = excluded.form returning id",
        (accession, cid),
    ).fetchone()[0]
    tag_id = conn.execute(
        "insert into fsn.tag (tag, version) values (%s, 'us-gaap/2025') "
        "on conflict (tag, version) do update set tag = excluded.tag returning id",
        (tag,),
    ).fetchone()[0]
    conn.execute(
        "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id) values (%s, 1, "
        "(select coalesce(max(line), 0) + 1 from fsn.line where filing_id = %s), %s, %s, %s)",
        (filing, filing, stmt, inpth, tag_id),
    )


def _foreign_fact(conn, cid, unit):
    unit_id = conn.execute(
        "insert into core.unit (unit_name) values (%s) "
        "on conflict (unit_name) do update set unit_name = excluded.unit_name returning id",
        (unit,),
    ).fetchone()[0]
    conn.execute(
        "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, raw_object_id, value, "
        "is_derived, is_authoritative) select company_id, concept_id, %s, period_id, filing_id, raw_object_id, 2, "
        "false, false from core.fact where company_id = %s limit 1",
        (unit_id, cid),
    )


@pytest.mark.parametrize(
    "unit,line,expected",
    [
        ("eur", ("BS", False), [True]),
        ("cny/shares", ("IS", False), [True]),
        ("eur", ("BS", True), [False]),  # parenthetical only: not the face
        ("eur", ("UN", False), [False]),  # a note
        ("eur", None, [True]),  # the filing has no structure
        ("eur/usd", ("BS", False), []),
        ("bbl", ("BS", False), []),
    ],
)
def test_the_face_read_on_the_real_schema(isolated_database_url, unit, line, expected):
    with psycopg.connect(isolated_database_url) as conn:
        _, _, usd = _build(conn)
        _foreign_fact(conn, usd, unit)
        accession = conn.execute(
            "select accession_number from core.filing where company_id = %s", (usd,)
        ).fetchone()[0]
        if line:
            _fsn_filing(conn, accession, usd, "Assets", *line)
            # a face line of another element: the filing is structured either way
            _fsn_filing(conn, accession, usd, "Revenues", "IS")
        got = usd_guard._face_scope(conn, [usd]).get(usd, [])
        assert [breaks for _, breaks, _ in got] == expected
        conn.rollback()


@pytest.mark.parametrize("value,held", [(0, 0), (1, 2)])
def test_a_zero_fact_in_another_currency_holds_nothing_on_the_real_schema(
    isolated_database_url, value, held
):
    """Cited by a value, read as a calculator input and looked at by the proof: all three reads."""
    with psycopg.connect(isolated_database_url) as conn:
        ids, _, usd = _build(conn)
        other = _company(conn, "0990100006", "cny")
        conn.execute(
            "update core.fact set value = %s where company_id = %s", (value, other)
        )
        fact = conn.execute(
            "select id from core.fact where company_id = %s", (other,)
        ).fetchone()[0]
        _foreign_fact(conn, usd, "eur")
        conn.execute(
            "update core.fact set value = %s where company_id = %s "
            "and unit_id = (select id from core.unit where unit_name = 'eur')",
            (value, usd),
        )
        assert bool(usd_guard._face_scope(conn, [usd])) == bool(value)
        inputs = usd_guard._company_inputs(conn, [other], ["revenue"], {}, {})
        assert [bool(r.currencies) for r in inputs[other]["revenue"]] == [bool(value)]
        conn.execute(
            "update analytics.metric_value set source_fact_ids = %s where company_id = %s",
            ([fact], usd),
        )
        assert bool(usd_guard.enforce(conn, usd)) == bool(held)
        conn.rollback()


@pytest.mark.parametrize("batch_size", [1, 2, 50])
def test_batches_hold_what_single_companies_hold_on_the_real_schema(
    isolated_database_url, batch_size
):
    with psycopg.connect(isolated_database_url) as conn:
        _, cad, usd = _build(conn)
        other = _company(conn, "0990100004", "usd")
        conn.execute(
            "insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end, "
            "period_label, value) select %s, metric_definition_id, period_start, period_end, period_label, value "
            "from analytics.metric_value where company_id = %s",
            (other, usd),
        )
        _foreign_fact(conn, other, "eur")  # no structure: breaks its proof
        ids = [cad, usd, other]
        non_usd = {cad: "CAD"}
        alone = [
            h
            for cid in ids
            for h in usd_guard.input_currency_holds(conn, [cid], non_usd, batch_size=1)
        ]
        batched = usd_guard.input_currency_holds(
            conn, ids, non_usd, batch_size=batch_size
        )
        assert sorted(batched) == sorted(alone) and alone
        singly = {cid: usd_guard.enforce(conn, cid) for cid in ids}
        conn.rollback()
    with psycopg.connect(isolated_database_url) as conn:
        _, cad, usd = _build(conn)
        other = _company(conn, "0990100004", "usd")
        conn.execute(
            "insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end, "
            "period_label, value) select %s, metric_definition_id, period_start, period_end, period_label, value "
            "from analytics.metric_value where company_id = %s",
            (other, usd),
        )
        _foreign_fact(conn, other, "eur")
        together = usd_guard.enforce_many(
            conn, [cad, usd, other], batch_size=batch_size
        )
        assert [together[c] for c in (cad, usd, other)] == list(singly.values())
        conn.rollback()


def test_recalc_lists_the_held_rows_before_blanking_them(
    isolated_database_url, tmp_path, monkeypatch
):
    """A held row of a USD reporter is in the before file, and does not abort the run."""
    monkeypatch.setenv("IN_STATEMENT_TIMEOUT", "300s")
    with psycopg.connect(isolated_database_url) as conn:
        _, _, usd = _build(conn)
        _foreign_fact(conn, usd, "eur")
        conn.commit()
        (row,) = recalc.usd_guard_run(conn, ["0990100002"], False, tmp_path)
        lines = (tmp_path / "usd-guard-before.csv").read_text().splitlines()
        assert row["blanked"] > 0 and len(lines) == row["blanked"] + 1


def test_the_printed_currency_is_checked_on_the_real_schema(
    isolated_database_url, tmp_path, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        ids, _, usd = _build(conn)
        accession, fact = conn.execute(
            "select fl.accession_number, f.id from core.fact f join core.filing fl on fl.id = f.filing_id "
            "where f.company_id = %s",
            (usd,),
        ).fetchone()
        conn.execute(
            "update analytics.metric_value set source_fact_ids = %s where company_id = %s and metric_definition_id <> %s",
            ([fact], usd, ids["market_cap"]),
        )
        path = tmp_path / "printed_currency.csv"
        path.write_text(
            f"accession,cik,status,printed\n{accession},1,established,CAD\n"
        )
        monkeypatch.setattr(usd_guard.printed_currency, "PATH", path)
        usd_guard.printed_currency.printed.cache_clear()
        try:
            assert usd_guard._face_scope(conn, [usd])[usd]
            usd_guard.enforce(conn, usd)
            got = _values(conn, usd)
            for name in ("ebitda", "gross_margin", "ev_ebitda"):
                assert got[name] == (None, usd_guard.UNIT_TAG_CONFLICT_REASON), name
            assert got["market_cap"][0] == Decimal(7909000000)
        finally:
            usd_guard.printed_currency.printed.cache_clear()
        conn.rollback()
