"""Quarter cells (grain Q) reach the draw, the checker and the certificate (pipeline audit 2026-12-25 row 7)."""

import csv
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import population_audit as pa
from scrooner_pipeline.mapper import certified_guard
from scrooner_pipeline.mapper import top100_coverage as t100

ROOT = Path(__file__).resolve().parents[3]
PE, PRIOR_END = "2024-12-31", "2024-09-30"
TENK, TENQ = "0000000001-25-000001", "0000000001-24-000003"
Q_PARTS = f"Revenues[4q]=1000@{TENK}; -Revenues[3q]=750@{TENQ}"


def _row(**kw):
    base = {
        "company_id": "7",
        "ticker": "ZZZ",
        "data_point": "revenue",
        "fiscal_year": "2024",
        "fiscal_period": "Q4",
        "period_end": PE,
        "display": "SHOWN_VALUE",
        "shown_value": "250",
        "accession": TENK,
        "r_page": "",
        "tag": "Revenues",
        "parts": Q_PARTS,
        "badge": "derived:fy-9m",
        "grain": "Q",
        "quarter_instant": "",
    }
    return base | kw


def _write(path, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def _cell(
    value="250", grain="Q", badge="as_printed", parts=(), r_page="R4", fy="2024Q4"
):
    return dc.Cell(
        "revenue",
        fy,
        PE,
        dc.SHOWN,
        Decimal(value),
        TENK,
        r_page,
        "Revenues",
        parts=parts,
        badge=badge,
        grain=grain,
    )


def _filing():
    f = dck.FilingFact
    return dck.Filing(
        [
            f(TENK, "Revenues", PE, 4, "", Decimal(1000)),
            f(TENK, "Revenues", PE, 1, "", Decimal(250)),
            f(TENQ, "Revenues", PRIOR_END, 3, "", Decimal(750)),
        ],
        [],
    )


def test_read_coverage_keeps_the_grain_and_quarter_keys_never_collide(tmp_path):
    annual = _row(
        grain="", parts="", badge="as_printed", r_page="R4", shown_value="1000"
    )
    cells = dc.read_coverage(_write(tmp_path / "c.csv", [annual, _row()]))
    assert [(c.fiscal_year, c.grain, c.db_grain, c.qtrs) for c in cells] == [
        ("2024", "", "FY", 4),
        ("2024Q4", "Q", "Q", 1),
    ]
    q = cells[1]
    assert q.derived_quarter
    assert [(p.qtrs, p.sign, p.accession) for p in q.parts] == [
        (4, 1, TENK),
        (3, -1, TENQ),
    ]
    # a derived quarter's inputs name filings, not pages: not a locator failure
    assert not [f for f in dc.gate(cells) if f.fiscal_year == "2024Q4"]


def test_a_printed_quarter_is_checked_against_the_three_month_fact_not_the_year():
    ok = dck.check_cell(_cell("250"), _filing())
    assert (ok.outcome, ok.fact.qtrs, ok.filing_value) == (
        dck.AUTO_MATCH,
        1,
        Decimal(250),
    )
    wrong = dck.check_cell(
        _cell("1000"), _filing()
    )  # the annual figure in a quarter cell
    assert wrong.outcome == dck.AUTO_MISMATCH
    annual = dck.check_cell(_cell("1000", grain="", fy="2024"), _filing())
    assert annual.outcome == dck.AUTO_MATCH


def test_a_derived_quarter_is_checked_against_its_stated_inputs():
    parts = dc.parse_quarter_parts(Q_PARTS)
    c = _cell(badge="derived:fy-9m", parts=parts, r_page="")
    assert dck.check_cell(c, _filing()).outcome == dck.AUTO_MATCH
    facts = [
        dc.Fact(TENK, "Revenues", PE, 4, "", Decimal(1000), frozenset()),
        dc.Fact(TENQ, "Revenues", PRIOR_END, 3, "", Decimal(700), frozenset()),
    ]
    claim = dc.check_cell(c, facts)
    assert claim.result == "MISMATCH" and "claimed 750" in claim.evidence
    # the claimed input differs from the filing
    bad = dc.parse_quarter_parts(f"Revenues[4q]=1000@{TENK}; -Revenues[3q]=700@{TENQ}")
    off = _cell("300", badge="derived:fy-9m", parts=bad, r_page="")
    assert dck.check_cell(off, _filing()).outcome == dck.AUTO_MISMATCH
    # two filings by construction: the one-filing badge rule is not for a quarter by subtraction
    assert dc.check_badges([c]) == []


def test_an_original_basis_quarter_badge_is_accepted_and_checked_on_its_inputs():
    """Option (2) (Dhairya 2026-12-26): derived:<ytd>-<prior>:original_basis is a derived-quarter badge (check_badges)
    and draws the same two inputs (draw_check.PERIOD_BADGES); any other suffix stays a FAIL."""
    parts = dc.parse_quarter_parts(Q_PARTS)
    for b in ("derived:fy-9m:original_basis", "derived:9m-6m:original_basis", "derived:6m-q1:original_basis",
              "derived:fy-9m:sibling_element", "derived:fy-9m:original_basis:sibling_element",
              "derived:fy-9m:recast_basis", "derived:9m-6m:recast_basis",
              "derived:fy-9m:recast_basis:sibling_element"):  # fmt: skip
        assert dc.check_badges([_cell(badge=b, parts=parts, r_page="")]) == []
        assert dck.PERIOD_BADGES[b] == dck.PERIOD_BADGES[":".join(b.split(":")[:2])]
    c = _cell(badge="derived:fy-9m:original_basis", parts=parts, r_page="")
    assert dck.check_cell(c, _filing()).outcome == dck.AUTO_MATCH
    for b in ("derived:fy-9m:restated", "derived:fy-9m:original", "derived:fy-6m:original_basis",
              "derived:fy-9m:sibling_element:original_basis", "derived:fy-9m:sibling",
              "derived:fy-9m:recast", "derived:fy-9m:recast_basis:original_basis"):  # fmt: skip
        out = dc.check_badges([_cell(badge=b, parts=parts, r_page="")])
        assert [f.severity for f in out] == ["FAIL"] and "derived quarter badge" in out[0].detail
        assert b not in dck.PERIOD_BADGES


def test_the_draw_samples_every_grain_with_a_minimum():
    def cells(grain, n, dp="revenue"):
        return [
            dc.Cell(
                dp,
                f"{grain}{i}",
                PE,
                dc.SHOWN,
                Decimal(1),
                TENK,
                "R4",
                "Revenues",
                grain=grain,
            )
            for i in range(n)
        ]

    pool = cells("", 1000) + cells("Q", 40) + cells("", 300, "total_assets")
    drawn = dc.draw(pool, "s", 199)
    by = {g: sum(1 for c in drawn if c.db_grain == g) for g in ("FY", "I", "Q")}
    assert (
        sum(by.values()) == 199
        and by["Q"] == dc.GRAIN_MIN
        and by["FY"] > by["I"] >= dc.GRAIN_MIN
    )
    big = dc.draw(cells("", 500) + cells("Q", 500), "s", 200)
    assert sum(1 for c in big if c.grain == "Q") == 100  # in proportion
    # an annual-only file draws exactly what it drew before the grains existed
    annual = cells("", 300)
    assert list(dc.strata(annual, 199)) == ["income_statement|as_printed"]


def test_the_population_audit_draws_the_quarter_grain():
    rows = [(1, "revenue", f"2020-{i:04d}", "FY", "") for i in range(2000)]
    rows += [(1, "revenue", f"2021-{i:04d}", "Q", "") for i in range(50)]
    frame = pa.build_frame(rows, {1: 1}, {"revenue": "income_statement"})
    drawn = pa.draw_frame(frame, 200, "seed")
    assert sum(1 for k in drawn if k.grain == "Q") == dc.GRAIN_MIN
    assert drawn[0].stratum.split("|")[2] in ("FY", "Q")
    t = pa.tally([(k.stratum, dck.AUTO_MATCH) for k in drawn], pa.stratum_sizes(frame))[
        0
    ]
    assert [(g.name, g.drawn) for g in pa.by_grain(t)] == [("FY", 170), ("Q", 30)]
    row = (
        1,
        "revenue",
        PE,
        "Q",
        "250",
        TENK,
        "",
        "derived:fy-9m",
        "",
        [],
        "parts: " + Q_PARTS,
    )
    c = pa.to_cell(row)
    assert c.derived_quarter and c.fiscal_year == PE and c.db_grain == "Q"


def test_certified_guard_ignores_quarter_rows(tmp_path):
    annual = _row(grain="", parts="", shown_value="1000") | {"class": "PROVEN"}
    p = _write(tmp_path / "c.csv", [annual, _row() | {"class": "PROVEN"}])
    assert certified_guard._read(p, 7)[("revenue", "2024")]["shown_value"] == "1000"


def test_the_export_writes_shown_quarter_cells_only():
    base = {
        "data_point": "revenue",
        "_grain": "Q",
        "_quarter_instant": False,
        "_sector": "bank",
    }
    out = t100.quarter_export_rows(
        [base | {"display": "SHOWN_VALUE"}, base | {"display": "OPEN"}]
    )
    assert [(r["grain"], r["sector"], r["quarter_instant"]) for r in out] == [
        ("Q", "bank", "")
    ]


def test_the_gate_appends_a_companys_quarter_cells_to_its_certification_file(tmp_path):
    annual = _row(
        grain="", parts="", badge="as_printed", r_page="R4", shown_value="1000"
    )
    main = {
        k: v
        for k, v in annual.items()
        if k not in ("grain", "quarter_instant", "fiscal_period")
    }
    _write(tmp_path / "top100-coverage.csv", [main])
    _write(
        tmp_path / "top100-coverage-quarters.csv",
        [_row(), _row(company_id="8", ticker="YYY")],
    )
    r = subprocess.run(
        [
            sys.executable,
            "-I",
            "scripts/ci/top100_gate.py",
            "--coverage-csv",
            str(tmp_path / "top100-coverage.csv"),
            "--company-id",
            "7",
            "--out-dir",
            str(tmp_path / "out"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    (cov,) = (tmp_path / "out").glob("ZZZ-coverage-*.csv")
    assert [(c.fiscal_year, c.db_grain) for c in dc.read_coverage(cov)] == [
        ("2024", "FY"),
        ("2024Q4", "Q"),
    ]
