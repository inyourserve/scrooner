"""certification/live_export.py: the display export's rows read from the live tables (replaces top100-coverage.csv)."""

import importlib.util
import json
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import live_export as le
from scrooner_pipeline.mapper.top100_coverage import CSV_COLUMNS

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "pattern_detectors_le", ROOT / "data-team/tags/library/pattern_detectors.py"
)
pd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pd)


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        # 0130 is not in pipeline/db/migrations: the columns live has
        c.execute("drop table if exists analytics.cell_display_state cascade")
        c.execute(
            "create table analytics.cell_display_state (company_id bigint, data_point text, period_end date, grain text,"
            " display text, hide_class text, evidence_accession text, evidence text, r_page text, badge text,"
            " value numeric, canonical_fact_id bigint)"
        )
        yield c


def test_rows_have_the_export_shape_from_live_state_and_latest_proof(db):
    cid = db.execute(
        "insert into core.company (cik, company_name, primary_ticker) values ('0000000007', 'A', 'AAA') returning id"
    ).fetchone()[0]
    acc = "0000000007-21-000001"
    cells = [  # data_point, period_end, grain, display, hide_class, evidence, badge, value
        (
            "revenue",
            "2020-12-31",
            "FY",
            "SHOWN_VALUE",
            None,
            None,
            "as_printed",
            "100.00",
        ),
        (
            "total_debt",
            "2020-12-31",
            "I",
            "SHOWN_VALUE",
            None,
            None,
            "derived:sum(printed debt lines)",
            "30",
        ),
        (
            "capex",
            "2020-12-31",
            "FY",
            "OPEN",
            None,
            "proof_disagrees:identity_break: the proof disagrees",
            None,
            None,
        ),
        (
            "goodwill",
            "2020-12-31",
            "I",
            "HIDDEN_ROW",
            "structural_not_presented",
            None,
            None,
            None,
        ),
        (
            "total_debt",
            "2020-09-30",
            "I",
            "OPEN",
            None,
            "blank: quarter end",
            None,
            None,
        ),
        ("revenue", "2020-09-30", "Q", "OPEN", None, "blank: quarter", None, None),
    ]
    for dp, pe, grain, disp, hide, ev, badge, val in cells:
        db.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class,"
            " evidence_accession, evidence, r_page, badge, value) values (%s,%s,%s,%s,%s,%s,%s,%s,'R2.htm',%s,%s)",
            (cid, dp, pe, grain, disp, hide, acc, ev, badge, val),
        )
    checks = {
        "claim": {"kind": "component", "stmt": "BS"},
        "component_parts": {
            "found": [
                {"tag": "DebtCurrent", "sign": 1, "value": "10"},
                {"tag": "LongTermDebtNoncurrent", "sign": 1, "value": "20"},
            ]
        },
    }
    for name, grain, verdict, code, val, tag, chk in (
        (
            "total_debt",
            "I",
            "UNCHECKED",
            None,
            "30",
            "DebtCurrent,LongTermDebtNoncurrent",
            checks,
        ),
        ("capex", "FY", "DISAGREE", "identity_break", "55", "Capex", {}),
    ):
        db.execute(
            "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, basis,"
            " shown_value, shown_tag, shown_accession, checks, verdict, reason_code, detector_version, rule_id)"
            " values (%s,%s,%s,'2020-12-31','2020-12-31','latest',%s,%s,%s,%s,%s,%s,'t','t.r@1')",
            (cid, name, grain, val, tag, acc, json.dumps(chk), verdict, code),
        )
    db.commit()
    rows = le.live_rows(db, [cid])
    by = {r["data_point"]: r for r in rows}
    assert len(rows) == 4  # the quarter cells are not export cells
    assert all(set(CSV_COLUMNS) <= set(r) for r in rows)
    assert (
        by["revenue"]["class"],
        by["revenue"]["shown_value"],
        by["revenue"]["fiscal_year"],
    ) == (
        "PROVEN",
        "100",
        "2020",
    )
    assert by["total_debt"]["parts"] == (
        f"DebtCurrent=10@{acc}#;LongTermDebtNoncurrent=20@{acc}#"
    )
    capex = by["capex"]
    assert (
        capex["class"],
        capex["reason_code"],
        capex["shown_value"],
        capex["display"],
    ) == (
        "DISAGREE",
        "identity_break",
        "55",
        "OPEN",
    )
    assert (by["goodwill"]["class"], by["goodwill"]["reason_code"]) == (
        "REASON",
        "structural_not_presented",
    )


def test_a_run_without_export_rows_keeps_the_previous_export_hits():
    """The library rebuild workflows have no database: with no export rows the earlier export-layer hits are unknown, not
    gone."""
    old = {c: "" for c in pd.HIT_COLUMNS} | {
        "pattern_id": "P08",
        "ticker": "AAA",
        "layer": "export",
        "source": "export",
    }
    kept = pd.run([], None, previous=[old])
    assert [(h["pattern_id"], h["source"]) for h in kept] == [
        ("P08", "previous:export")
    ]
    assert pd.run([], [], previous=[old]) == []  # an export with no hit clears it


def test_a_hidden_currency_row_is_exported_under_its_own_reason(db):
    from scrooner_pipeline.common import reporting_currency as rc

    ids = []
    for cik, ticker, evidence in (
        ("0000000008", "UNV", rc.UNVERIFIED_LABEL),
        ("0000000009", "CAD", f"{rc.NON_USD_LABEL}: CAD"),
    ):
        cid = db.execute(
            "insert into core.company (cik, company_name, primary_ticker) values (%s, %s, %s) returning id",
            (cik, ticker, ticker),
        ).fetchone()[0]
        ids.append(cid)
        db.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class,"
            " evidence) values (%s,'revenue','2020-12-31','FY','HIDDEN_ROW','non_usd_reporting',%s)",
            (cid, evidence),
        )
    db.commit()
    got = {r["ticker"]: (r["reason_code"], r["reason"]) for r in le.live_rows(db, ids)}
    assert got == {
        "UNV": (rc.UNVERIFIED_REASON, rc.UNVERIFIED_LABEL),
        "CAD": (rc.NON_USD_REASON, f"{rc.NON_USD_LABEL}: CAD"),
    }
