"""Finding reads (approver proposal 2026-12-21): a reads-file row with check != drawn settles exactly one census
REVIEW finding (restate, hidden_row, hidden_year, debt, derived). MATCH keeps the finding, marked read-settled, and the
verdict no longer holds on it; MISMATCH turns it into FAIL; a read that names no open finding raises; a reads file
without the check column still parses (every row a drawn read)."""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck

ACC = "0000078003-25-000010"
HDR = "data_point,fiscal_year,verdict,reader,evidence"


def _cell(dp: str, fy: str, display: str = dc.SHOWN) -> dc.Cell:
    return dc.Cell(dp, fy, f"{fy}-12-31", display, D("10") if display == dc.SHOWN else None, ACC, "R4", "X")


def _run() -> dc.Run:
    """PFE-like: two restate REVIEWs, one hidden-row REVIEW, one debt REVIEW, one derived LOCATOR; nothing else open."""
    debt = _cell("total_debt", "2024")
    derived = _cell("free_cash_flow", "2024")
    return dc.Run(
        "PFE",
        "cov.csv",
        "0" * 64,
        "s",
        {},
        gate=[
            dc.Finding("restate", "share_buybacks", "2023", "REVIEW", "no rebuild of the later print"),
            dc.Finding("restate", "shares_outstanding", "2025", "REVIEW", "no rebuild of the later print"),
            dc.Finding("restate", "revenue", "2024", "INFO", "same value"),
        ],
        hides=[dc.Finding("hidden_row", "goodwill", "*", "REVIEW", "no evidence either way")],
        debt=[dc.DebtCheck(debt, "REVIEW", D("10"), "perimeter below shown")],
        derived=[dc.CellCheck(derived, "LOCATOR", D("10"), "page differs")],
        cells=[debt, derived],
    )


def _reads(tmp_path: Path, rows: list[str], header: str = HDR + ",check") -> Path:
    p = tmp_path / "reads.csv"
    p.write_text("\n".join([header, *rows]) + "\n")
    return p


ALL_MATCH = [
    "share_buybacks,2023,MATCH,Ritwik,10-K 2024 p.88 repurchases 2023 = 0,restate",
    "shares_outstanding,2025,MATCH,Ritwik,10-K 2025 cover 5.68bn,restate",
    "goodwill,*,MATCH,Ritwik,no goodwill line in any 10-K,hidden_row",
    "total_debt,2024,MATCH,Ritwik,note 7 total debt 61.6bn,debt",
    "free_cash_flow,2024,MATCH,Ritwik,CFO less capex on R7,derived",
]


def _apply(tmp_path: Path, rows: list[str]) -> dc.Run:
    return dc.apply_finding_reads(_run(), dck.load_finding_reads(_reads(tmp_path, rows)))


def test_match_reads_settle_each_finding_and_the_verdict_passes(tmp_path):
    assert _run().verdict == "REVIEW"
    run = _apply(tmp_path, ALL_MATCH)
    assert run.verdict == "PASS"
    # the findings stay in the run, marked read-settled with reader and evidence
    restate = [f for f in run.gate if f.check == "restate" and f.severity == "REVIEW"]
    assert len(restate) == 2 and all(f.settled and f.settled.reader == "Ritwik" for f in restate)
    assert run.hides[0].severity == "REVIEW" and run.hides[0].settled is not None
    assert run.debt[0].settled is not None and run.derived[0].settled is not None
    # one finding left unread keeps the company REVIEW
    assert _apply(tmp_path, ALL_MATCH[1:]).verdict == "REVIEW"
    assert _apply(tmp_path, ALL_MATCH[:3] + ALL_MATCH[4:]).verdict == "REVIEW"
    # the certificate keeps the finding and records the read
    cert = dc.certificate(run, None, "2026-12-21", "Ritwik")
    g = next(x for x in cert["gate"] if x["data_point"] == "share_buybacks")
    assert g["severity"] == "REVIEW" and g["read_settled"] == {
        "check": "restate",
        "verdict": "MATCH",
        "reader": "Ritwik",
        "evidence": "10-K 2024 p.88 repurchases 2023 = 0",
    }
    by = {c["data_point"]: c for c in cert["cells"]}
    assert by["total_debt"]["result"] == "MATCH" and "Ritwik" in by["total_debt"]["detail"]


def test_a_settled_hide_leaves_its_read_in_the_gate_list(tmp_path):
    """CRAC-7e744bd1c343 (2026-12-21): a hidden_row read-settled in the run's .md left no reader in the JSON. A hide read
    is recorded like a restate read: gate entry with check and read_settled (reader, evidence); the loader's trace check
    finds it, and finds the gap when it is missing."""
    from scrooner_pipeline.certification import display_cert_load as dl

    run = _apply(tmp_path, ALL_MATCH)
    run.cells.append(_cell("goodwill", "2024", dc.HIDDEN_ROW))
    cert = dc.certificate(run, None, "2026-12-21", "Ritwik")
    g = [x for x in cert["gate"] if x.get("check") == "hidden_row"]
    assert g == [
        {
            "data_point": "goodwill",
            "fiscal_year": "*",
            "severity": "REVIEW",
            "detail": "no evidence either way",
            "check": "hidden_row",
            "read_settled": {
                "check": "hidden_row",
                "verdict": "MATCH",
                "reader": "Ritwik",
                "evidence": "no goodwill line in any 10-K",
            },
        }
    ]
    cell = next(c for c in cert["cells"] if c["data_point"] == "goodwill")
    assert cell["result"] == "MATCH" and "(hidden_row, Ritwik)" in cell["detail"]
    assert dl.untraced_settlements(cert) == []
    cert["gate"] = [x for x in cert["gate"] if x.get("check") != "hidden_row"]
    assert dl.untraced_settlements(cert) == ["goodwill 2024 (hidden_row)"]
    # an unsettled hide REVIEW is listed too (with its check, no read), so the loader refuses it as an open finding
    open_cert = dc.certificate(_run(), None, "2026-12-21", "Ritwik")
    assert [x for x in open_cert["gate"] if x.get("check") == "hidden_row"] == [
        {"data_point": "goodwill", "fiscal_year": "*", "severity": "REVIEW", "detail": "no evidence either way", "check": "hidden_row"}
    ]


def test_mismatch_read_turns_the_finding_into_fail(tmp_path):
    rows = list(ALL_MATCH)
    rows[0] = rows[0].replace(",MATCH,", ",MISMATCH,")
    run = _apply(tmp_path, rows)
    f = next(f for f in run.gate if f.data_point == "share_buybacks")
    assert f.severity == "FAIL" and run.verdict == "FAIL"
    for i, attr in ((3, "debt"), (4, "derived")):
        rows = list(ALL_MATCH)
        rows[i] = rows[i].replace(",MATCH,", ",MISMATCH,")
        run = _apply(tmp_path, rows)
        assert getattr(run, attr)[0].result == "MISMATCH" and run.verdict == "FAIL"


@pytest.mark.parametrize(
    "row",
    [
        "share_buybacks,2032,MATCH,Ritwik,typo year,restate",  # no such finding
        "revenue,2024,MATCH,Ritwik,an INFO finding is not open,restate",  # names a non-REVIEW finding
        "share_buybacks,2023,MATCH,Ritwik,wrong check,debt",  # right key, wrong check
    ],
)
def test_a_read_that_matches_no_open_finding_errors(tmp_path, row):
    with pytest.raises(ValueError, match="match no open REVIEW finding"):
        _apply(tmp_path, [*ALL_MATCH, row])


def test_reads_file_without_check_column_still_parses(tmp_path):
    p = _reads(tmp_path, ["revenue,2023,MATCH,agent,R4 row 1"], header=HDR)
    drawn = dck.load_reads(p)
    assert list(drawn) == [("revenue", "2023")] and drawn[("revenue", "2023")].check == "drawn"
    assert dck.load_finding_reads(p) == {}
    # a finding read never lands in the drawn reads (it must not settle a drawn cell), and a bad check is refused
    p = _reads(tmp_path, ["revenue,2023,MATCH,agent,R4,restate", "x,2023,MATCH,agent,R4,"])
    assert list(dck.load_reads(p)) == [("x", "2023")]
    assert list(dck.load_finding_reads(p)) == [("restate", "revenue", "2023")]
    with pytest.raises(ValueError, match="is not one of"):
        dck.load_reads(_reads(tmp_path, ["revenue,2023,MATCH,agent,R4,restat"]))
