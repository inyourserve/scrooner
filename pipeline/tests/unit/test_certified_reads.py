"""The certified-regression loop (SYSTEMS.md #14/#15): the weekly re-check applies the approver's finding reads, and a
content-keyed read (cell_value, cell_accession, cell_period, cell_tag) survives a new coverage export while the cell is
unchanged (MRK/MA/BMY/GILD regressions re-opened every week, 2026-12-07/14/21, with no way to settle them)."""

import csv
from decimal import Decimal as D
from pathlib import Path

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import recheck as rc
from tests.unit.test_cert_backbone import (
    ACC,
    Src,
    _reg_row,
    certified_as,
    fact,
    row,
    write,
)

LATER = "0000000002-25-000001"


class RestateSrc(Src):
    """A later face-column filing that lacks the cell's tag: restate REVIEW 'an approver reads the cell'."""

    def restate_prints(self, keys):
        return [(ACC, "Revenues", "2023-12-31", 4, LATER, "2025-02-25", None, -6)]


def _setup(tmp_path, sha_for_file=None):
    reg = tmp_path / "registry.csv"
    dc.record_verdict(reg, _reg_row("T", "2026-11-22", "PASS"))
    exp = write(tmp_path / "export.csv", [row("revenue")])
    certified_as(reg, exp)
    return reg, exp


def _recheck(tmp_path, reg, exp, reads_dir, today="2026-12-28"):
    return rc.recheck(
        reg,
        exp,
        {"T": "1"},
        lambda t: RestateSrc([fact("Revenues", "100")]),
        tmp_path / "w",
        tmp_path / "reg",
        today,
        reads_dir,
    )


def _reads(
    tmp_path, name, cell=("100", ACC, "2023-12-31", "Revenues"), verdict="MATCH"
):
    d = tmp_path / "reads"
    d.mkdir(exist_ok=True)
    cols = ["data_point", "fiscal_year", "verdict", "reader", "evidence", "check"]
    vals = [
        "revenue",
        "2023",
        verdict,
        "approver",
        f"{ACC} R4 prints it; later filing drops the line",
        "restate",
    ]
    if cell:
        cols += list(dck.CELL_COLS)
        vals += list(cell)
    with open(d / name, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerow(vals)
    return d


def test_open_restate_review_is_a_regression_without_a_read(tmp_path):
    reg, exp = _setup(tmp_path)
    res = _recheck(tmp_path, reg, exp, tmp_path / "reads")
    assert [(r.ticker, r.status) for r in res] == [("T", "REGRESSION")]
    assert "restate revenue 2023" in (tmp_path / "reg" / "T-2026-12-28.md").read_text()


def test_a_content_keyed_read_settles_the_finding_whatever_the_coverage_sha(tmp_path):
    reg, exp = _setup(tmp_path)
    # the file name carries an OLD coverage sha: a new export must not orphan the read
    d = _reads(tmp_path, "T-000000000000.csv")
    res = _recheck(tmp_path, reg, exp, d)
    assert [(r.ticker, r.status) for r in res] == [("T", "PASS")]


def test_a_legacy_read_of_another_coverage_sha_does_not_settle(tmp_path):
    reg, exp = _setup(tmp_path)
    d = _reads(tmp_path, "T-000000000000.csv", cell=())
    res = _recheck(tmp_path, reg, exp, d)
    assert [(r.ticker, r.status) for r in res] == [("T", "REGRESSION")]


def test_a_changed_cell_makes_the_read_stale_and_the_finding_reopens(tmp_path):
    reg, exp = _setup(tmp_path)
    for bad in (
        ("101", ACC, "2023-12-31", "Revenues"),  # value moved
        ("100", "0000000009-25-000009", "2023-12-31", "Revenues"),  # other filing
        ("100", ACC, "2022-12-31", "Revenues"),  # other period
        ("100", ACC, "2023-12-31", "SalesRevenueNet"),  # other tag
    ):
        d = _reads(tmp_path, "T-000000000000.csv", cell=bad)
        res = _recheck(tmp_path, reg, exp, d)
        assert [(r.ticker, r.status) for r in res] == [("T", "REGRESSION")], bad
        assert (
            "stale filing read ignored"
            in (tmp_path / "reg" / "T-2026-12-28.md").read_text()
        )


def test_a_mismatch_read_fails_the_company(tmp_path):
    reg, exp = _setup(tmp_path)
    d = _reads(tmp_path, "T-000000000000.csv", verdict="MISMATCH")
    res = _recheck(tmp_path, reg, exp, d)
    assert (
        res[0].status == "REGRESSION"
        and "filing read MISMATCH" in (tmp_path / "reg" / "T-2026-12-28.md").read_text()
    )


def test_a_read_of_a_finding_that_is_gone_is_not_an_orphan_error_in_the_weekly_but_is_in_certify(
    tmp_path,
):
    reg, exp = _setup(tmp_path)
    d = _reads(tmp_path, "T-000000000000.csv")
    ok = rc.recheck(
        reg,
        exp,
        {"T": "1"},
        lambda t: Src([fact("Revenues", "100")]),
        tmp_path / "w",
        tmp_path / "reg",
        "2026-12-28",
        d,
    )
    assert [(r.ticker, r.status) for r in ok] == [("T", "PASS")]
    files = rc.split_export(exp, ["T"], tmp_path / "w2")
    with pytest.raises(ValueError, match="match no open REVIEW finding"):
        dc.certify(
            "T",
            "1",
            files["T"],
            Src([fact("Revenues", "100")]),
            mechanical=True,
            finding_reads=dck.load_finding_reads(d / "T-000000000000.csv"),
        )


def test_cell_fingerprint_roundtrips_the_value_format():
    c = dc.Cell(
        "revenue", "2023", "2023-12-31", dc.SHOWN, D("159629000"), ACC, "R2", "Revenues"
    )
    assert dc.cell_fingerprint(c) == ("159629000", ACC, "2023-12-31", "Revenues")
    r = dck.Read(
        "revenue",
        "2023",
        "MATCH",
        "a",
        "e",
        "restate",
        ("159,629,000", ACC, "2023-12-31", "Revenues"),
    )
    assert dc.read_names_cell(r, c) and not dc.read_names_cell(r, None)


def test_a_regression_entry_names_the_cause_of_every_open_cell(tmp_path):
    reg = tmp_path / "registry.csv"
    dc.record_verdict(reg, _reg_row("T", "2026-11-22", "PASS"))
    exp = write(tmp_path / "export.csv", [row("revenue")])
    # an OPEN cell with reason_code proof_stale (the rule-bump case)
    rows = list(csv.reader(open(exp)))
    o = list(rows[1])
    o[3], o[11], o[12] = "total_debt", dc.OPEN, "proof_stale"
    o[6] = o[7] = o[8] = o[9] = ""
    write(exp, [rows[1], o])
    certified_as(reg, exp)
    res = rc.recheck(
        reg,
        exp,
        {"T": "1"},
        lambda t: Src([fact("Revenues", "100")]),
        tmp_path / "w",
        tmp_path / "reg",
        "2026-12-28",
    )
    assert res[0].status == "REGRESSION"
    text = (tmp_path / "reg" / "T-2026-12-28.md").read_text()
    assert (
        "## OPEN cells by cause" in text
        and "total_debt: proof_stale, 1 cell(s), FY2023" in text
    )
