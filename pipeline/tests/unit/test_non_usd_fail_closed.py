"""A company with any non-USD anchor is never read as a USD reporter (common/reporting_currency.py, 2026-12-27). CHNR, SIFY and
RCON print a USD convenience translation beside their CNY / INR statements; loading them into the FSN store would otherwise
have un-hidden them. Anchor units as core.fact holds them for the latest 20-F: CHNR 0001079973-25-000827, SIFY
0001575872-25-000398, RCON 0001104659-25-099502."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common import reporting_currency as rc
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.screener import missing_reasons, resolve

FILERS = {
    "CHNR": (1480, "CNY"),
    "SIFY": (1, "INR"),
    "RCON": (5878, "CNY"),
}
USD_CO = 9999
# FSN anchor rows (company, uom), the shape of LATEST_ANNUAL_ANCHOR_UOMS_SQL; the latest periodic filing is the 20-F itself
ROWS = [(cid, u) for cid, ccy in FILERS.values() for u in (ccy, "USD")] + [
    (USD_CO, "USD")
]
IDS = [cid for cid, _ in FILERS.values()] + [USD_CO]
EXPECTED = {cid: ccy for cid, ccy in FILERS.values()}


class _Cur:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if "metric_name <> all(%s)" in sql:
            self.rows = [(1,)]
        else:
            self.rows = [r for r in ROWS if r[0] in params["ids"]]

    def fetchall(self):
        return self.rows


class _Conn:
    def cursor(self):
        return _Cur()


@pytest.mark.parametrize("ticker", list(FILERS))
def test_a_convenience_translation_does_not_make_a_usd_reporter(ticker):
    cid, ccy = FILERS[ticker]
    assert rc.reporting_currencies(_Conn(), [cid, USD_CO]) == {cid: ccy}


def test_the_guard_and_the_screener_read_hide_them():
    assert usd_guard.non_usd_companies(_Conn(), IDS) == EXPECTED
    result = {(cid, 1): {"value": 5, "is_null_reason": None} for cid in IDS}
    assert resolve._suppress_non_usd(_Conn(), result, [1]) == 3
    assert result[(USD_CO, 1)]["value"] == 5
    assert all(result[(cid, 1)]["value"] is None for cid in EXPECTED)


def test_the_display_hide_by_company_hides_them():
    rows = [
        {
            "company_id": cid,
            "data_point": "revenue",
            "class": "SHOWN_PROVEN",
            "shown_value": "1",
        }
        for cid in IDS
    ]
    t100.attach_non_usd(rows, rc.reporting_currencies(_Conn(), IDS))
    assert {r["company_id"]: r["_native_currency"] for r in rows} == {
        **EXPECTED,
        USD_CO: "USD",
    }


def test_a_mixed_company_stays_hidden_and_is_never_converted_once_the_layer_serves(
    monkeypatch,
):
    monkeypatch.setattr(rc, "USD_LAYER_SERVES", True)
    assert rc.reporting_currencies(_Conn(), IDS, convertible_only=True) == {}
    rows = [
        {
            "company_id": FILERS["CHNR"][0],
            "data_point": "revenue",
            "class": "SHOWN_PROVEN",
            "shown_value": "1",
            "_grain": "Q",
            "period_end": "2024-09-30",
        }
    ]
    t100.attach_non_usd(rows, EXPECTED, convertible=set())
    fy = [dict(rows[0], rank=1, ticker="CHNR", fiscal_year=2024, reason_code="")]
    fy[0].update(reason="", accession="", r_page="", evidence="", _parts_blank=0)
    del fy[0]["_grain"]
    t100.apply_display(fy)
    assert fy[0]["hide_class"] == rc.NON_USD_REASON
    q = [dict(rows[0])]
    t100.apply_quarter_display(q, rows)
    assert q[0]["hide_class"] == rc.NON_USD_REASON


def test_a_later_usd_filing_does_not_clear_a_mixed_annual_report():
    assert rc.corroborated_currency(["CNY", "USD"], ["USD"]) == "CNY"


def test_only_a_printed_usd_proof_lifts_the_hide_and_there_is_none_today(monkeypatch):
    cid = FILERS["CHNR"][0]
    assert rc.printed_usd_proven(_Conn(), IDS) == frozenset()
    monkeypatch.setattr(rc, "printed_usd_proven", lambda conn, ids: frozenset({cid}))
    assert cid not in usd_guard.non_usd_companies(_Conn(), IDS)
    assert set(usd_guard.non_usd_companies(_Conn(), IDS)) == set(EXPECTED) - {cid}


# CECO 0001193125-26-085815: US 10-K, USD anchors and one stray EUR `Revenues` fact. NOUSD: statements in CAD only.
CECO, NOUSD = 3197, 8888
SPLIT_ROWS = [(CECO, "USD"), (CECO, "EUR"), (NOUSD, "CAD")]
SPLIT = {CECO: rc.UNVERIFIED_REASON, NOUSD: rc.NON_USD_REASON}


@pytest.fixture
def split(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "ROWS", SPLIT_ROWS)


def test_each_company_is_held_with_the_reason_that_is_true_of_it(split):
    assert rc.hold_reasons(_Conn(), SPLIT) == SPLIT
    result = {(cid, 1): {"value": 5, "is_null_reason": None} for cid in SPLIT}
    assert resolve._suppress_non_usd(_Conn(), result, [1]) == 2
    assert {cid: v["is_null_reason"] for (cid, _), v in result.items()} == SPLIT


@pytest.mark.parametrize("cid", list(SPLIT))
def test_the_display_and_quarter_cells_carry_the_same_reason(split, cid):
    row = {
        "company_id": cid,
        "data_point": "revenue",
        "class": "SHOWN_PROVEN",
        "shown_value": "1",
        "period_end": "2024-09-30",
    }
    fy = [dict(row, rank=1, ticker="X", fiscal_year=2024, reason_code="")]
    fy[0].update(reason="", accession="", r_page="", evidence="", _parts_blank=0)
    mixed = {c for c, why in SPLIT.items() if why == rc.UNVERIFIED_REASON}
    t100.attach_non_usd(fy, {CECO: "EUR", NOUSD: "CAD"}, unverified=mixed)
    t100.apply_display(fy)
    q = [dict(row, _grain="Q")]
    t100.apply_quarter_display(q, fy)
    for r in (fy[0], q[0]):
        assert (r["hide_class"], r["reason_code"]) == (rc.NON_USD_REASON, SPLIT[cid])
        text = (
            "Reporting currency not yet verified: a non-USD fact sits beside USD figures"
            if cid == CECO
            else "Reported in a non-USD currency (V1 serves USD only): CAD"
        )
        assert r["reason"] == text
    assert missing_reasons.reason_entry(SPLIT[cid])["label"] == text.split(": CAD")[0]


def test_the_export_reads_which_reason_from_the_database(split):
    rows = [{"company_id": cid, "data_point": "revenue"} for cid in SPLIT]
    t100.attach_reporting_currencies(_Conn(), rows, set(SPLIT))
    assert {r["company_id"]: r.get("_usd_mixed", False) for r in rows} == {
        CECO: True,
        NOUSD: False,
    }


def test_the_stored_metric_values_are_blanked_with_the_companys_reason(split):
    written = []

    class Cur(_Cur):
        rowcount = 1

        def execute(self, sql, params=None):
            if sql.lstrip().startswith("update analytics.metric_value"):
                written.append((params[1], params[0]))
            elif params and "ids" in params:
                super().execute(sql, params)

    class Conn(_Conn):
        def cursor(self):
            return Cur()

    for cid in SPLIT:
        usd_guard.enforce(Conn(), cid)
    assert dict(written) == SPLIT


def test_a_certified_company_missing_from_the_rank_source_fails_loudly(tmp_path):
    """The weekly re-check exports the certified ids as CI runs the script: a clear refusal, never a traceback."""
    ranks = tmp_path / "universe.csv"
    ranks.write_text("rank,company_id,cik,ticker,excluded\n1,1,0000000001,AAA,\n")
    root = Path(__file__).resolve().parents[3]
    run = subprocess.run(
        [
            sys.executable,
            "pipeline/scripts/top100_coverage.py",
            str(tmp_path / "cov"),
            "--company-ids",
            "1,2",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TOP100_RANK_SOURCE": str(ranks),
            "PYTHONPATH": str(root / "pipeline/src"),
            "DATABASE_URL": "postgresql://unused@127.0.0.1:9/unused",
        },
    )
    assert run.returncode == 1, run.stderr
    assert "Traceback" not in run.stderr
    assert "company ids not in" in run.stderr and "[2]" in run.stderr
    assert "certified company that left the rank source" in run.stderr
    assert not (tmp_path / "cov" / "top100-coverage.csv").exists()


# one company per shape: (ticker, [(tag, uom, presented on a face statement)], expected hold reason or None)
SHAPES = (
    # CECO 0001193125-26-085815: the only EUR fact is a note's Pillar Two threshold, tagged Revenues
    ("CECO", [("Assets", "USD", True), ("Revenues", "EUR", False)], None),
    # PTN 0001493152-26-044572: a contract amount in EUR with a USD twin, both in a note
    (
        "PTN",
        [
            ("Assets", "USD", True),
            ("Revenues", "EUR", False),
            ("Revenues", "USD", False),
        ],
        None,
    ),
    # a USD convenience translation on the face beside CNY: the genuine unproven case
    (
        "MIXED",
        [("Assets", "CNY", True), ("Assets", "USD", True)],
        rc.UNVERIFIED_REASON,
    ),
    ("CADCO", [("Assets", "CAD", True)], rc.NON_USD_REASON),
    # a parenthetical line is not the face
    ("PAREN", [("Assets", "USD", True), ("Revenues", "EUR", "paren")], None),
    # no face structure at all: every anchor fact counts (fail closed)
    (
        "NOLINES",
        [("Assets", "USD", False), ("Revenues", "EUR", False)],
        rc.UNVERIFIED_REASON,
    ),
)


def _seed_shapes(conn) -> dict[str, int]:
    one = lambda sql, *p: conn.execute(sql, p).fetchone()[0]  # noqa: E731
    out = {}
    for n, (ticker, facts, _) in enumerate(SHAPES):
        cik = f"099100000{n}"
        cid = out[ticker] = one(
            "insert into core.company (cik, company_name, primary_ticker) values (%s, %s, %s) returning id",
            cik,
            ticker,
            ticker,
        )
        filing = one(
            "insert into fsn.filing (company_id, accession, cik, form, period, filed, fsn_set)"
            " values (%s, %s, %s, '10-K', '2025-12-31', '2026-02-01', '2026q1') returning id",
            cid,
            f"acc-{ticker}",
            cik,
        )
        for line, (tag, uom, face) in enumerate(facts):
            tag_id = one(
                "insert into fsn.tag (tag, version) values (%s, %s)"
                " on conflict (tag, version) do update set tag = excluded.tag returning id",
                tag,
                f"v-{ticker}",
            )
            conn.execute(
                "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value)"
                " values (%s, %s, %s, '2025-12-31', 0, %s, 0, 1)",
                (filing, cid, tag_id, uom),
            )
            if face:
                conn.execute(
                    "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id)"
                    " values (%s, 2, %s, 'BS', %s, %s) on conflict do nothing",
                    (filing, line, face == "paren", tag_id),
                )
    return out


def test_only_a_fact_presented_on_a_face_statement_can_hide(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        ids = _seed_shapes(conn)
        want = {ids[t]: why for t, _, why in SHAPES if why}
        held = usd_guard.non_usd_companies(conn, ids.values())
        assert set(held) == set(want)
        assert rc.hold_reasons(conn, held) == want


# ---- PR 34 approval conditions (2026-12-27): hide_class stays non_usd_reporting, so nothing may count or explain by it


def test_the_summary_counts_an_unverified_company_under_its_own_reason(split):
    rows = [
        {
            "company_id": cid,
            "data_point": "revenue",
            "class": "PROVEN",
            "shown_value": "1",
            "period_end": "2024-09-30",
            "rank": 1,
            "ticker": "X",
            "fiscal_year": year,
            "reason_code": "",
            "reason": "",
            "accession": "",
            "r_page": "",
            "evidence": "",
        }
        for cid, years in ((CECO, (2023, 2024)), (NOUSD, (2024,)))
        for year in years
    ]
    t100.attach_non_usd(rows, {CECO: "EUR", NOUSD: "CAD"}, unverified={CECO})
    t100.apply_display(rows)
    assert {r["hide_class"] for r in rows} == {rc.NON_USD_REASON}
    companies = [t100.Company(1, "CECO", CECO, ""), t100.Company(2, "NOUSD", NOUSD, "")]
    got = {
        s["company_id"]: (
            s["hidden_non_usd_cells"],
            s["hidden_currency_unverified_cells"],
        )
        for s in t100.summarize(rows, companies, {}, "x")
    }
    assert got == {CECO: (0, 2), NOUSD: (1, 0)}


def test_a_hidden_row_is_explained_by_its_reason_never_by_the_hide_class():
    """Display contract (cell_display_state.hide_class is non_usd_reporting for BOTH reasons): the reader that explains a
    missing value maps each reason to its own label."""
    unverified = missing_reasons.reason_entry("reporting_currency_unverified")
    non_usd = missing_reasons.reason_entry("non_usd_reporting")
    assert unverified["label"] == rc.UNVERIFIED_LABEL
    assert non_usd["label"] == missing_reasons.NON_USD_LABEL
    assert unverified["label"] != non_usd["label"]


SRC = Path(rc.__file__).resolve().parents[1]
CURRENCY_LABELS = {"NON_USD_LABEL", "UNVERIFIED_LABEL"}


def _names(node):
    """Identifiers and non-docstring string constants under `node`."""
    docs = {
        id(n.body[0].value)
        for n in ast.walk(node)
        if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Module))
        and n.body
        and isinstance(n.body[0], ast.Expr)
    }
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            yield n.id
        elif isinstance(n, ast.Attribute):
            yield n.attr
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            if id(n) not in docs:
                yield n.value


def test_no_module_renders_currency_text_from_the_hide_class():
    """Guard: no function that uses a currency label looks at the hide class, and the user-facing screener package never
    reads hide_class at all."""
    offenders = []
    # common/hidden_reason.py is the one mapping allowed to read the class: it picks the label from the row's evidence
    # (test_hidden_reason.py holds it to both directions)
    mapping = SRC / "common" / "hidden_reason.py"
    for path in SRC.rglob("*.py"):
        if path == mapping:
            continue
        tree = ast.parse(path.read_text())
        if "screener" in path.relative_to(SRC).parts:
            if any("hide_class" in n or n == "HC_NON_USD" for n in _names(tree)):
                offenders.append(f"{path.name}: screener reads the hide class")
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                used = set(_names(fn))
                if used & CURRENCY_LABELS and (
                    "HC_NON_USD" in used or any("hide_class" in n for n in used)
                ):
                    offenders.append(f"{path.name}:{fn.name}")
    assert offenders == []
