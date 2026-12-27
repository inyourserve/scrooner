"""company_filings on a migrated scratch database (CI: Postgres 16, every migration replayed).

Shapes: S has a predecessor P (window 2014-01-01..2018-12-29) and an own CIK; E has an exclude window on its own CIK
(a legal acquirer's pre-merger filings); N has neither (the no-behaviour-change case)."""

from __future__ import annotations

from datetime import date

import psycopg
import pytest

from scrooner_pipeline.fsn_store import increment
from scrooner_pipeline.common.company_filings import (
    HAS_FACT,
    company_filing_accessions,
    company_filings,
    core_filings_cte,
    fsn_filings_cte,
)

S, P, E, N = "0001744489", "0001001039", "0001111111", "0002222222"


def _fsn(conn, acc, cik, form, period, company_id=None):
    conn.execute(
        "insert into fsn.filing (accession, company_id, cik, form, period, fsn_set) values (%s,%s,%s,%s,%s,'t')",
        (acc, company_id, cik, form, period),
    )


def _core(conn, company_id, acc, form, period, sub_cik):
    sid = conn.execute(
        "insert into raw.sec_submissions (cik, source_url, sha256, storage_path, http_status) "
        "values (%s,'u','h',%s,200) returning id",
        (sub_cik, "p/" + acc),
    ).fetchone()[0]
    conn.execute(
        "insert into core.filing (company_id, accession_number, form, period_of_report, filing_date, raw_submission_id) "
        "values (%s,%s,%s,%s,%s,%s)",
        (company_id, acc, form, period, period, sid),
    )


@pytest.fixture
def world(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        ids = {
            k: conn.execute(
                "insert into core.company (cik, company_name, fiscal_year_end) values (%s,%s,'1231') returning id",
                (cik, k),
            ).fetchone()[0]
            for k, cik in (("S", S), ("E", E), ("N", N))
        }
        conn.execute(
            "insert into core.company_history_source (company_id,source_cik,relation,source_name,valid_from,valid_to,reason) "
            "values (%s,%s,'predecessor','P','2014-01-01','2018-12-29','t')",
            (ids["S"], P),
        )
        conn.execute(
            "insert into core.company_history_source (company_id,source_cik,relation,source_name,valid_from,valid_to,reason) "
            "values (%s,%s,'exclude','E','2014-01-01','2016-12-31','t')",
            (ids["E"], E),
        )
        # S: own filings, predecessor filings in / out of the window, a shared period (successor wins)
        _fsn(conn, "S-20", S, "10-K", date(2020, 9, 30), ids["S"])
        _fsn(conn, "S-18", S, "10-K", date(2018, 9, 30), ids["S"])  # shared period with P-18
        _fsn(conn, "P-16", P, "10-K", date(2016, 9, 30), ids["S"])
        _fsn(conn, "P-17A", P, "10-K/A", date(2017, 9, 30), ids["S"])
        _fsn(conn, "P-18", P, "10-K", date(2018, 9, 30), ids["S"])  # dropped: S filed the same period
        _fsn(conn, "P-19", P, "10-K", date(2019, 9, 30), None)  # outside the window
        # E: own filing in its exclude window is another entity's
        _fsn(conn, "E-15", E, "10-K", date(2015, 12, 31), ids["E"])
        _fsn(conn, "E-20", E, "10-K", date(2020, 12, 31), ids["E"])
        # N: nothing special; a stranger's filing must not leak in
        _fsn(conn, "N-19", N, "10-K", date(2019, 12, 31), ids["N"])
        _fsn(conn, "N-20", N, "10-K", date(2020, 12, 31), ids["N"])
        # core.filing, owned by the successor like the normalizer does (raw submission cik = who filed it)
        _core(conn, ids["S"], "S-20", "10-K", date(2020, 9, 30), S)
        _core(conn, ids["S"], "S-18", "10-K", date(2018, 9, 30), S)
        _core(conn, ids["S"], "P-16", "10-K", date(2016, 9, 30), P)
        _core(conn, ids["S"], "P-17A", "10-K/A", date(2017, 9, 30), P)
        _core(conn, ids["S"], "P-18", "10-K", date(2018, 9, 30), P)
        _core(conn, ids["S"], "P-19", "10-K", date(2019, 9, 30), P)
        _core(conn, ids["E"], "E-15", "10-K", date(2015, 12, 31), E)
        _core(conn, ids["E"], "E-20", "10-K", date(2020, 12, 31), E)
        _core(conn, ids["N"], "N-19", "10-K", date(2019, 12, 31), N)
        _core(conn, ids["N"], "N-20", "10-K", date(2020, 12, 31), N)
        conn.commit()
        yield conn, ids


def _acc(conn, cid, source):
    return {f.accession for f in company_filings(conn, cid, source=source)}


def test_successor_gets_own_plus_predecessor_window_and_wins_shared_periods(world):
    conn, ids = world
    expect = {"S-20", "S-18", "P-16", "P-17A"}  # P-18 dropped (shared period), P-19 outside the window
    assert _acc(conn, ids["S"], "fsn") == expect
    assert _acc(conn, ids["S"], "core") == expect
    via = {f.accession: f.via for f in company_filings(conn, ids["S"], source="fsn")}
    assert via == {"S-20": "own", "S-18": "own", "P-16": "predecessor", "P-17A": "predecessor"}
    filer = {f.accession: f.filer_cik for f in company_filings(conn, ids["S"], source="fsn")}
    assert filer["P-16"] == P and filer["S-20"] == S
    # the company's cik is the key, never the filer's
    assert {f.cik for f in company_filings(conn, ids["S"])} == {S}


def test_exclude_window_removes_the_own_filing(world):
    conn, ids = world
    assert _acc(conn, ids["E"], "fsn") == {"E-20"}
    assert _acc(conn, ids["E"], "core") == {"E-20"}


def test_company_without_history_equals_the_raw_cik_set(world):
    conn, ids = world
    raw_fsn = {r[0] for r in conn.execute("select accession from fsn.filing where cik = %s", (N,))}
    raw_core = {
        r[0]
        for r in conn.execute(
            "select accession_number from core.filing where company_id = %s", (ids["N"],)
        )
    }
    assert _acc(conn, ids["N"], "fsn") == raw_fsn == {"N-19", "N-20"}
    assert _acc(conn, ids["N"], "core") == raw_core


def test_forms_period_filters_and_many_companies(world):
    conn, ids = world
    got = company_filings(
        conn, ids["S"], source="fsn", forms=["10-K"], min_period=date(2017, 1, 1)
    )
    assert {f.accession for f in got} == {"S-20", "S-18"}
    many = company_filing_accessions(conn, [ids["S"], ids["N"]], source="fsn")
    assert many == {"S-20", "S-18", "P-16", "P-17A", "N-19", "N-20"}


def test_the_embedded_sql_text_is_the_same_rule(world):
    conn, ids = world
    rows = conn.execute(
        "with " + fsn_filings_cte("co.cik::bigint in (%s)") + " select accession from company_filings",
        (int(S),),
    ).fetchall()
    assert {r[0] for r in rows} == _acc(conn, ids["S"], "fsn")
    rows = conn.execute(
        "with " + core_filings_cte("co.cik::bigint in (%s)") + " select accession from company_core_filings",
        (int(S),),
    ).fetchall()
    assert {r[0] for r in rows} == _acc(conn, ids["S"], "core")


def _fact_on(conn, company_id, acc):
    """One core.fact row on the core.filing `acc` (the HAS_FACT narrowing keys on core.fact.filing_id only)."""
    conn.execute(
        "insert into core.unit (unit_name) values ('usd') on conflict do nothing"
    )
    uid = conn.execute("select id from core.unit where unit_name = 'usd'").fetchone()[0]
    conn.execute(
        "insert into core.concept (taxonomy, tag) values ('us-gaap', 'Assets') on conflict do nothing"
    )
    kid = conn.execute(
        "select id from core.concept where taxonomy = 'us-gaap' and tag = 'Assets'"
    ).fetchone()[0]
    fid, period = conn.execute(
        "select id, period_of_report from core.filing where accession_number = %s",
        (acc,),
    ).fetchone()
    pid = conn.execute(
        "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'instant') returning id",
        (company_id, period, period),
    ).fetchone()[0]
    rid = conn.execute(
        "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) "
        "values ('0000000001','u','h',%s,200) returning id",
        ("cf/" + acc,),
    ).fetchone()[0]
    conn.execute(
        "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, raw_object_id) "
        "values (%s,%s,%s,%s,%s,1,true,%s)",
        (company_id, kid, uid, pid, fid, rid),
    )


def test_has_fact_narrows_rows_but_never_changes_a_decision(world):
    """JPM (25,214 core.filing rows, 23,310 FWP, facts in 53) timed out at 900 s in tagmap-plan: the fact loader now
    asks the CTE for fact-bearing filings only. The narrowed set must be exactly the full set's fact-bearing rows: a
    filing WITHOUT facts still decides another filing's fate (S-18 has no fact and still beats P-18's period)."""
    conn, ids = world
    for acc in ("S-20", "P-16", "P-18", "P-19"):
        _fact_on(conn, ids["S"], acc)
    _fact_on(conn, ids["E"], "E-15")
    _fact_on(conn, ids["N"], "N-20")

    def rows(cid, *narrow):
        return {
            r
            for r in conn.execute(
                "with "
                + core_filings_cte("co.id = %s", *narrow)
                + " select accession, via, reason from company_core_filings",
                (cid,),
            ).fetchall()
        }

    with_fact = {
        r[0]
        for r in conn.execute(
            "select f.accession_number from core.filing f where exists "
            "(select 1 from core.fact x where x.filing_id = f.id)"
        )
    }
    for k in ("S", "E", "N"):
        full = rows(ids[k])
        assert rows(ids[k], "true") == full  # the default is the unchanged rule
        assert rows(ids[k], HAS_FACT) == {r for r in full if r[0] in with_fact}
    assert {r[0] for r in rows(ids["S"], HAS_FACT)} == {
        "S-20",
        "P-16",
    }  # P-18 lost to fact-less S-18; P-19 out of window
    assert (
        rows(ids["E"], HAS_FACT) == set()
    )  # E-15 is in the exclude window, fact or not
    assert {r[0] for r in rows(ids["N"], HAS_FACT)} == {"N-20"}


def test_fact_loader_asks_for_fact_bearing_filings_only():
    """The tag-map fact read (the statement that timed out for JPM) embeds the narrowed CTE."""
    from scrooner_pipeline.mapper import company_tag_map as m

    seen: list[str] = []

    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, q, p=()):
            seen.append(q)

        def fetchall(self):
            return []

    class _Conn:
        def cursor(self):
            return _Cur()

    m._load_fact_vintages(_Conn(), 1, {("us-gaap", "Assets")}, latest_only=False)  # type: ignore[arg-type]
    assert seen and HAS_FACT in seen[-1]  # the fact read; the X269 column read goes first


# ---- shell successor reports (Linde FY2017: 15 valued face lines against Praxair's 83) -----------------------------
SH_S, SH_P = "0003333333", "0004444444"


def _faces(conn, acc, n):
    """n valued BS face lines on the filing (an instant at its period)."""
    fid, period = conn.execute("select id, period from fsn.filing where accession = %s", (acc,)).fetchone()
    for i in range(n):
        tag = conn.execute(
            "insert into fsn.tag (tag, version, custom, abstract) values (%s, 'us-gaap/2017', false, false) returning id",
            (f"T{acc}{i}",),
        ).fetchone()[0]
        conn.execute(
            "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s, 2, %s, 'BS', %s)", (fid, i, tag)
        )
        conn.execute(
            "insert into fsn.value (filing_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s, %s, %s, 0, 'USD', 0, 1)",
            (fid, tag, period),
        )


@pytest.fixture
def shell_world(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        cid = conn.execute(
            "insert into core.company (cik, company_name, fiscal_year_end) values (%s, 'SH', '1231') returning id", (SH_S,)
        ).fetchone()[0]
        conn.execute(
            "insert into core.company_history_source (company_id,source_cik,relation,source_name,valid_from,valid_to,reason) "
            "values (%s,%s,'predecessor','P','2014-01-01','2018-12-31','t')",
            (cid, SH_P),
        )
        # FY2017: the successor's report is a shell (3 lines against 20); FY2016: a real one (18 against 20)
        for acc, cik, period, n in (
            ("SH-S17", SH_S, date(2017, 12, 31), 3),
            ("SH-P17", SH_P, date(2017, 12, 31), 20),
            ("SH-S16", SH_S, date(2016, 12, 31), 18),
            ("SH-P16", SH_P, date(2016, 12, 31), 20),
        ):
            _fsn(conn, acc, cik, "10-K", period, cid)
            _faces(conn, acc, n)
            _core(conn, cid, acc, "10-K", period, cik)
        conn.commit()
        yield conn, cid


def test_shell_successor_report_flips_the_winner_to_the_predecessor(shell_world):
    conn, cid = shell_world
    for source in ("fsn", "core"):
        got = {f.accession: f for f in company_filings(conn, cid, source=source) if f.period == date(2017, 12, 31)}
        assert set(got) == {"SH-P17"}, source
        assert got["SH-P17"].via == "predecessor" and got["SH-P17"].reason == "shell_successor_report"


def test_a_real_successor_report_still_wins_the_shared_period(shell_world):
    conn, cid = shell_world
    for source in ("fsn", "core"):
        got = {f.accession: f for f in company_filings(conn, cid, source=source) if f.period == date(2016, 12, 31)}
        assert set(got) == {"SH-S16"}, source  # 18 of 20 is not under 25%
        assert got["SH-S16"].reason is None


def test_nightly_candidates_are_the_shared_rule_over_filings_not_in_the_store(world):
    conn, ids = world
    pred = conn.execute(
        "insert into core.company (cik, company_name, fiscal_year_end) values (%s,'P','1231') returning id", (P,)
    ).fetchone()[0]
    # not in fsn.filing yet
    _core(conn, pred, "P-15Q", "10-Q", date(2015, 3, 31), P)  # owned by the predecessor's company row
    conn.commit()  # candidates() ends with a rollback
    # the only pending filing sits on the predecessor's row: the successor must still be found
    assert [(c.company_id, c.accession) for c in increment.candidates(conn, [S], date(2014, 1, 1))] == [
        (ids["S"], "P-15Q")
    ]
    _core(conn, ids["S"], "S-24", "10-Q", date(2024, 3, 31), S)
    _core(conn, ids["E"], "E-16Q", "10-Q", date(2016, 3, 31), E)  # E's exclude window
    _core(conn, ids["N"], "N-24", "10-Q", date(2024, 3, 31), N)  # N is not asked for
    _core(conn, ids["S"], "S-24K", "8-K", date(2024, 4, 30), S)  # not periodic
    _core(conn, ids["S"], "S-13", "10-K", date(2013, 9, 30), S)  # before since
    conn.commit()

    got = increment.candidates(conn, [S, E], date(2014, 1, 1))
    assert [(c.company_id, c.cik, c.accession, c.filer_cik) for c in got] == [
        (ids["S"], S, "P-15Q", P),
        (ids["S"], S, "S-24", S),
    ]
    assert increment.candidates(conn, [S, E], date(2025, 1, 1)) == []


def _probe_loops(conn, company_id) -> int:
    """How many times the shell probe over the company's filings (core.filing p) ran in the core CTE."""
    plan = conn.execute(
        "explain (analyze, format json) with "
        + core_filings_cte("co.id = %s")
        + " select * from company_core_filings",
        (company_id,),
    ).fetchone()[0]
    loops, stack = 0, [plan[0]["Plan"]]
    while stack:
        node = stack.pop()
        if node.get("Relation Name") == "filing" and node.get("Alias") == "p":
            loops += node["Actual Loops"]
        stack.extend(node.get("Plans", ()))
    return loops


def test_the_shell_probe_runs_only_for_periods_a_predecessor_window_covers(world):
    """Unguarded it read every filing of the company once per filing: quadratic, 10 minutes for the top 100
    (hourly coverage export, run 51824296202)."""
    conn, ids = world
    assert _probe_loops(conn, ids["N"]) == 0  # no predecessor: the company's filings are never re-scanned
    assert _probe_loops(conn, ids["S"]) > 0
