"""PIPELINE-AUDIT-2026-12-25 row 12: a failed calc check quarantines its statement, not the whole filing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from scrooner_pipeline.mapper import structural_loader as sl
from test_structural_loader_db import HEAD, _setup

BS_FAIL = "calc LiabilitiesAndStockholdersEquity: FAIL"
CF_FAIL = "calc CashAndCashEquivalentsPeriodIncreaseDecrease: FAIL"


def _claim(checks, stmts=("",), path=""):
    return SimpleNamespace(checks=checks, stmts=stmts, path=path)


@pytest.mark.parametrize(
    ("checks", "stmts", "path", "home", "blocked"),
    [
        (CF_FAIL, ("",), "", "IS", None),
        (CF_FAIL, ("",), "", "BS", None),
        (CF_FAIL, ("",), "", "CF", "statement CF"),
        (BS_FAIL, ("",), "", "BS", "statement BS"),
        (BS_FAIL, ("",), "", "CF", None),
        # a claim that reads the failed statement is quarantined although its concept lives elsewhere
        (CF_FAIL, ("IS", "CF"), "", "IS", "statement CF"),
        (CF_FAIL, ("BS",), "CF line 40: ending cash", "BS", "statement CF"),
        (f"calc LiabilitiesAndStockholdersEquity: ok;{CF_FAIL}", ("",), "", "IS", None),
        # not statement-specific, or the claim's statement unknown: the whole filing, as before
        ("filing integrity: FAIL", ("",), "", "IS", "filing quarantined"),
        (CF_FAIL, ("NOTE",), "", "", "filing quarantined"),
    ],
)
def test_quarantine_is_scoped_to_the_failed_statement(
    checks, stmts, path, home, blocked
):
    got = sl.quarantined(_claim(checks, stmts, path), home)
    if blocked is None:
        assert got is None
    else:
        assert got.startswith(blocked) and "FAIL" in got


@pytest.mark.integration
def test_load_keeps_the_other_statements_of_a_filing_with_a_failed_check(
    isolated_database_url, tmp_path: Path
):
    chk = f"calc LiabilitiesAndStockholdersEquity: ok;{CF_FAIL}"
    acc = "0000000099-24-000011"
    body = (
        f"ZZT,revenue,mapped,2023-12-31,{acc},us-gaap:SalesRevenueNet,IS,R5:3,IS line 3,{chk}\n"
        f"ZZT,cfo,mapped,2023-12-31,{acc},us-gaap:NetCashProvidedByUsedInOperatingActivities,CF,R7:9,CF line 9,{chk}\n"
    )
    d = tmp_path / "structural"
    d.mkdir()
    (d / "ZZT.csv").write_text(HEAD + body)
    with psycopg.connect(isolated_database_url) as conn:
        cid = _setup(conn)
        stats = sl.load(conn, d, apply=True)
        (rej,) = stats["rejects"]
        assert rej["data_point"] == "cfo"
        assert rej["why"] == (
            f"statement CF quarantined, its own calc check failed: {CF_FAIL}"
        )
        got = conn.execute(
            "select tag from analytics.company_tag_map where company_id = %s and rule_id = %s",
            (cid, sl.RULE_ID),
        ).fetchall()
        assert got == [("SalesRevenueNet",)]
