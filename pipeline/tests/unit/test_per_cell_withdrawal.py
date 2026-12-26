"""Per-cell certificate withdrawal (certification/recheck.plan_withdrawal; approver conditions A-E, 2026-12-26): a
changed certified cell withdraws only itself, an unchanged cell that newly fails a check withdraws the company, and so do
the size limit and anything that cannot be classified. The DB half is in test_display_cert_load.py."""

import json
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import recheck as rc
from scrooner_pipeline.certification import registry_check
from tests.unit.test_cert_backbone import ACC, Src, _reg_row, fact, row, write

PAGE, DISPLAY = 8, 11  # columns of the shared coverage header


def _company(tmp_path: Path, certified: list[list[str]], current: list[list[str]]):
    """A certified company T (registry PASS, certificate JSON, certified coverage) and its current export."""
    cov = write(tmp_path / "certified.csv", certified)
    sha = dc.sha256(cov)
    (tmp_path / "certificates").mkdir()
    (tmp_path / "certificates" / f"T-{sha[:12]}.json").write_text(
        json.dumps({"coverage_path": str(cov), "coverage_sha256": sha})
    )
    reg = tmp_path / "registry.csv"
    dc.record_verdict(
        reg, {**_reg_row("T", "2026-11-22", "PASS"), "coverage_sha256": sha}
    )
    return reg, write(tmp_path / "export.csv", current), sha


def _recheck(tmp_path, reg, exp):
    res = rc.recheck(
        reg,
        exp,
        {"T": "1"},
        lambda t: Src([fact("Revenues", "100")]),
        tmp_path / "w",
        tmp_path / "regressions",
        "2026-12-28",
        root=tmp_path,
    )
    assert len(res) == 1
    f = tmp_path / "regressions" / "T-2026-12-28.md"
    return res[0], eq.parse_withdrawal(f.read_text()) if f.exists() else None


def _rows(n=20, **changes):
    """n shown cells dp0..; changes: dpN={column: value}."""
    out = [row(f"dp{i}") for i in range(n)]
    for name, cols in changes.items():
        for col, v in cols.items():
            out[int(name[2:])][col] = v
    return out


VALUE, ACCESSION, PERIOD = 6, 7, 5
KEY = ("dp3", "2023-12-31", "FY")


def test_one_changed_cell_withdraws_exactly_that_cell(tmp_path):
    reg, exp, sha = _company(tmp_path, _rows(), _rows(dp3={VALUE: "101"}))
    res, plan = _recheck(tmp_path, reg, exp)
    # every mechanical check passes: the move alone is the regression
    assert res.status == "REGRESSION" and "mechanical PASS" in res.detail
    assert plan == ("cells", "cells_changed", [KEY])
    text = (tmp_path / "regressions" / "T-2026-12-28.md").read_text()
    assert f"- certified coverage sha256: `{sha}`" in text


def test_a_changed_cell_that_fails_the_gate_is_still_one_cell(tmp_path):
    cur = _rows(dp3={DISPLAY: "OPEN", VALUE: "", ACCESSION: "", PAGE: ""})
    reg, exp, _ = _company(tmp_path, _rows(), cur)
    res, plan = _recheck(tmp_path, reg, exp)
    assert "mechanical FAIL" in res.detail and plan == ("cells", "cells_changed", [KEY])


def test_an_unchanged_cell_newly_failing_withdraws_the_company(tmp_path):
    # dp5 loses only its R page (not a content column): the gate fails it; dp3 moved too
    cur = _rows(dp3={VALUE: "101"}, dp5={PAGE: ""})
    reg, exp, sha = _company(tmp_path, _rows(), cur)
    res, plan = _recheck(tmp_path, reg, exp)
    assert res.status == "REGRESSION"
    assert plan == ("company", "certified_cell_wrong", [])
    (r,) = eq.regression_rows(_as_repo(tmp_path))
    assert (r.root_cause_family, r.idempotency_key) == (
        "cert_withdrawal:certified_cell_wrong",
        f"CERT_WITHDRAWAL|T|certified_cell_wrong|{sha}",
    )


def _as_repo(tmp_path: Path) -> Path:
    """The same registry and regression files at their repo paths, for exception_queue."""
    root = tmp_path / "repo"
    for rel, src in (
        (eq.REGISTRY, tmp_path / "registry.csv"),
        *(
            (f"{eq.REGRESSIONS}/{p.name}", p)
            for p in (tmp_path / "regressions").glob("*.md")
        ),
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(src.read_text())
    return root


@pytest.mark.parametrize(("changed", "scope"), [(2, "cells"), (3, "company")])
def test_more_than_ten_percent_changed_withdraws_the_company(tmp_path, changed, scope):
    cur = _rows(**{f"dp{i}": {VALUE: "101"} for i in range(changed)})
    reg, exp, _ = _company(tmp_path, _rows(20), cur)
    _res, plan = _recheck(tmp_path, reg, exp)
    assert plan[0] == scope and plan[1] == (
        "cells_changed" if scope == "cells" else "changed_over_limit"
    )


def _cell(i, value=1):
    return dc.Cell(
        f"dp{i}", "2023", "2023-12-31", dc.SHOWN, D(value), ACC, "R4", "Revenues"
    )


def _run(cells, gate=()):
    return dc.Run("T", "x", "y", "z", {}, gate=list(gate), cells=cells, mechanical=True)


@pytest.mark.parametrize(("changed", "scope"), [(199, "cells"), (200, "company")])
def test_more_than_199_changed_withdraws_the_company(changed, scope):
    cert = [_cell(i) for i in range(3000)]
    now = [_cell(i, 2 if i < changed else 1) for i in range(3000)]
    assert rc.plan_withdrawal(cert, _run(now)).scope == scope


def _fail(dp, fy):
    return dc.Finding("gate", dp, fy, "FAIL", "boom")


@pytest.mark.parametrize(
    ("certified", "current", "gate"),
    [
        # a finding on no one cell
        (
            [_cell(i) for i in range(20)],
            [_cell(i, 2 if i == 1 else 1) for i in range(20)],
            [_fail("dp1", "*")],
        ),
        # a failing cell the certificate never had
        (
            [_cell(i) for i in range(20)],
            [_cell(i, 2 if i == 1 else 1) for i in range(20)] + [_cell(99)],
            [_fail("dp99", "2023")],
        ),
        # which cell is which cannot be told
        (
            [_cell(i) for i in range(20)] + [_cell(0)],
            [_cell(i, 2 if i == 1 else 1) for i in range(20)],
            [],
        ),
    ],
    ids=["wildcard_finding", "new_cell", "duplicate_key"],
)
def test_an_ambiguous_kind_withdraws_the_company(certified, current, gate):
    plan = rc.plan_withdrawal(certified, _run(current, gate))
    assert (plan.scope, plan.reason) == ("company", "certified_cell_wrong")


@pytest.mark.parametrize(
    "damage", ["hash_differs", "coverage_missing", "certificate_missing"]
)
@pytest.mark.parametrize("fails", [False, True])
def test_certified_cells_that_cannot_be_read_are_an_error_and_withdraw_nothing(
    tmp_path, damage, fails
):
    reg, exp, _ = _company(
        tmp_path, _rows(), _rows(dp5={PAGE: ""} if fails else {}, dp3={VALUE: "101"})
    )
    if damage == "hash_differs":
        # read as certified, the failing cells would look merely changed
        write(tmp_path / "certified.csv", _rows(dp5={VALUE: "999"}))
    elif damage == "coverage_missing":
        (tmp_path / "certified.csv").unlink()
    else:
        next((tmp_path / "certificates").iterdir()).unlink()
    res, plan = _recheck(tmp_path, reg, exp)
    assert (
        res.status == "ERROR"
        and "nothing withdrawn" in res.detail
        and res.entry is None
    )
    assert plan is None and rc.exit_code([res]) == 2


def test_a_verdict_that_is_not_pass_with_no_failing_cell_and_nothing_changed_withdraws_the_company():
    cells = [_cell(i) for i in range(20)]
    run = _run(cells)
    run.auto = [dck.AutoCheck("dp0", "2023", dck.NEEDS_READ, "m", None, "pending")]
    assert run.verdict == "REVIEW" and not rc._failing_keys(run)
    plan = rc.plan_withdrawal(cells, run)
    assert plan is not None and (plan.scope, plan.reason) == (
        "company",
        "certified_cell_wrong",
    )


def test_a_shown_cell_without_a_certificate_is_reported_and_withdraws_nothing(tmp_path):
    reg, exp, sha = _company(tmp_path, _rows(), _rows(21))
    res, plan = _recheck(tmp_path, reg, exp)
    assert res.status == "REGRESSION" and plan == ("none", "uncovered_cells", [])
    regressions = tmp_path / "regressions"
    assert registry_check.uncovered_cells(regressions, "T", sha) == [
        "dp20|2023-12-31|FY"
    ]
    assert registry_check.uncovered_cells(regressions, "T", "0" * 64) == []
    (r,) = eq.regression_rows(_as_repo(tmp_path))
    assert (r.root_cause_family, r.cells_affected) == (
        "cert_withdrawal:uncovered_cells",
        1,
    )
    assert "none withdrawn" in r.detail
    # and it is censused by the re-certification
    assert rc.recertification(tmp_path, exp, "T", tmp_path) == (
        sha,
        frozenset({("dp20", "2023")}),
    )


def test_uncovered_cells_are_listed_beside_a_withdrawal(tmp_path):
    cur = _rows(21, dp3={VALUE: "101"})
    reg, exp, sha = _company(tmp_path, _rows(), cur)
    _res, plan = _recheck(tmp_path, reg, exp)
    assert plan == ("cells", "cells_changed", [KEY])
    assert registry_check.uncovered_cells(tmp_path / "regressions", "T", sha) == [
        "dp20|2023-12-31|FY"
    ]


@pytest.mark.parametrize(
    ("change", "moved"),
    [
        ({}, False),
        ({"value": D(2)}, True),
        ({"accession": "0000000009-25-000009"}, True),
        ({"period_end": "2023-12-30"}, True),
        ({"display": dc.OPEN}, True),
        ({"badge": "derived:x"}, True),
        ({"reason_code": "proof_stale"}, True),
        ({"tag": "Other", "r_page": "R9"}, False),
        # the filing check now calls the same number wrong: the certificate was wrong, not moved
        ({"display": dc.OPEN, "proof": "DISAGREE"}, False),
        ({"display": dc.OPEN, "proof": "DISAGREE", "value": D(2)}, True),
        ({"hide_class": "never_reported"}, True),
    ],
)
def test_what_counts_as_changed(change, moved):
    old = replace(_cell(0), badge="as_printed", hide_class="")
    assert bool(rc.changed_cells([old], [replace(old, **change)])) is moved


def test_a_missing_certified_cell_is_changed():
    assert rc.changed_cells([_cell(0), _cell(1)], [_cell(0)]) == [_cell(1)]


def test_a_withdrawal_made_before_per_cell_keeps_its_queue_row_and_is_not_restored(
    tmp_path,
):
    reg, exp, sha = _company(tmp_path, _rows(), _rows(dp3={VALUE: "101"}))
    old = tmp_path / "regressions" / "T-2026-12-25.md"
    old.parent.mkdir()
    old.write_text(f"- certified coverage sha256: `{sha}`\n")
    _recheck(tmp_path, reg, exp)
    (r,) = eq.regression_rows(_as_repo(tmp_path))
    assert r.idempotency_key == f"CERT_WITHDRAWAL|T|RECHECK_REGRESSION|{sha}"
    assert eq.parse_withdrawal((_as_repo(tmp_path) / r.source_path).read_text()) is None


class AllMatch(Src):
    def facts(self, accessions, tags):
        return [fact("Revenues", "100")]


def test_recertification_censuses_every_changed_cell_and_records_both_shas(
    tmp_path, monkeypatch
):
    """Condition C: the standard draw over the new coverage (unchanged cells included) plus a census of the changed ones."""
    reg, exp, sha = _company(
        tmp_path,
        _rows(250),
        _rows(250, **{f"dp{i}": {VALUE: "101"} for i in range(20)}),
    )
    _recheck(tmp_path, reg, exp)
    previous, census = rc.recertification(tmp_path, exp, "T", tmp_path)
    assert previous == sha and census == {(f"dp{i}", "2023") for i in range(20)}

    run = dc.certify(
        "T", "1", exp, AllMatch(), census=census, previous_coverage_sha256=previous
    )
    drawn = {s.cell.key for s in run.shown}
    assert len(drawn) == dc.DRAW_SIZE and run.seed == f"T-{dc.sha256(exp)[:12]}"
    assert census <= drawn | {c.cell.key for c in run.derived}
    assert {c.cell.key for c in run.derived} == census - drawn and census - drawn
    assert any(k not in census for k in drawn)
    doc = dc.certificate(run, None, "2026-12-29", "Ritwik")
    assert (doc["previous_coverage_sha256"], doc["coverage_sha256"]) == (
        sha,
        dc.sha256(exp),
    )
    evidence = {
        (c["data_point"], c["fiscal_year"]): c["evidence"] for c in doc["cells"]
    }
    assert all(evidence[k] in ("drawn", "census") for k in census)

    # a later PASS of the new coverage ends it
    dc.record_verdict(
        tmp_path / "registry.csv",
        {**_reg_row("T", "2026-12-29", "PASS"), "coverage_sha256": "new"},
    )
    assert rc.recertification(tmp_path, exp, "T", tmp_path) is None


def test_certify_display_passes_the_census_of_a_partly_withdrawn_company(
    tmp_path, monkeypatch, capsys
):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "certify_display", Path(__file__).parents[2] / "scripts/certify_display.py"
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    reg, exp, sha = _company(
        tmp_path,
        _rows(250),
        _rows(250, **{f"dp{i}": {VALUE: "101"} for i in range(20)}),
    )
    _recheck(tmp_path, reg, exp)
    monkeypatch.setattr(cli, "DEFAULT_REGISTRY", tmp_path / "registry.csv")
    monkeypatch.setattr(cli, "REPO", tmp_path)
    plans = []
    monkeypatch.setattr(cli.dc, "bundle_sql", lambda cik, p: plans.append(p) or "")
    assert (
        cli.main(
            [
                "--ticker",
                "T",
                "--cik",
                "1",
                "--coverage",
                str(exp),
                "--emit-sql",
                "--registry",
                str(tmp_path / "copy.csv"),
            ]
        )
        == 0
    )
    assert (
        plans[0].census and f"previous coverage {sha[:12]}" in capsys.readouterr().err
    )


@pytest.mark.parametrize(("moved", "passes"), [(True, True), (False, True)])
def test_a_company_passing_the_mechanical_checks_is_listed_for_a_request(tmp_path, moved, passes):
    """Moved certified cells are a regression and still a mechanical pass: the new draw is the way back."""
    cur = _rows(20, dp3={VALUE: "101"}) if moved else _rows()
    reg, exp, _ = _company(tmp_path, _rows(), cur)
    result, _plan = _recheck(tmp_path, reg, exp)
    assert result.status == ("REGRESSION" if moved else "PASS")
    assert result.mechanical_pass is passes


def _withdraw(tmp_path: Path, day: str, sha: str, plan: rc.Withdrawal) -> None:
    d = tmp_path / "regressions"
    d.mkdir(exist_ok=True)
    (d / f"T-{day}.md").write_text(rc._entry("T", day, "**FAIL**", sha, "f" * 64, plan))


@pytest.mark.parametrize(
    "newer",
    [
        None,
        rc.Withdrawal("cells", "cells_changed", "x", (("dp5", "2023-12-31", "FY"),)),
        rc.Withdrawal("none", "uncovered_cells", "x"),
    ],
    ids=["one_file", "newer_cells_file", "newer_uncovered_file"],
)
def test_a_withdrawn_cell_that_reverted_is_still_censused(tmp_path, newer):
    """The export equals the certified file again: only the regression files say which cells were withdrawn."""
    _reg, exp, sha = _company(tmp_path, _rows(), _rows())
    _withdraw(tmp_path, "2026-12-21", sha, rc.Withdrawal("cells", "cells_changed", "x", (KEY,)))
    want = {("dp3", "2023")}
    if newer is not None:
        _withdraw(tmp_path, "2026-12-28", sha, newer)
        want |= {(c[0], "2023") for c in newer.cells}
    assert rc.recertification(tmp_path, exp, "T", tmp_path) == (sha, frozenset(want))


@pytest.mark.parametrize("newer", [False, True])
def test_a_whole_company_withdrawal_censuses_every_current_cell(tmp_path, newer):
    _reg, exp, sha = _company(tmp_path, _rows(), _rows(21))
    _withdraw(tmp_path, "2026-12-21", sha, rc.Withdrawal("company", "certified_cell_wrong", "x"))
    if newer:  # a later uncovered-only file does not shrink it
        _withdraw(tmp_path, "2026-12-28", sha, rc.Withdrawal("none", "uncovered_cells", "x"))
    previous, census = rc.recertification(tmp_path, exp, "T", tmp_path)
    assert previous == sha and census == {(f"dp{i}", "2023") for i in range(21)}


def test_the_files_of_a_replaced_certificate_do_not_count(tmp_path):
    _reg, exp, sha = _company(tmp_path, _rows(), _rows())
    _withdraw(tmp_path, "2026-12-14", "0" * 64, rc.Withdrawal("company", "certified_cell_wrong", "x"))
    _withdraw(tmp_path, "2026-12-21", sha, rc.Withdrawal("cells", "cells_changed", "x", (KEY,)))
    assert rc.recertification(tmp_path, exp, "T", tmp_path) == (sha, frozenset({("dp3", "2023")}))
