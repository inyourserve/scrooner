"""certification/reinstate.py: the way back for a certificate the weekly re-check withdrew. Same Postgres fixture as
test_display_cert_load (0130/0132/0134, plus 0141 and 0146: the invalidation the reinstatement relies on) with the real
ops tables (0135, 0136, 0138) and the real GILD certificate."""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import display_cert_load as dl
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import recheck as rc
from scrooner_pipeline.certification import reinstate as ri
from tests.unit.test_display_cert_load import GILD, ROOT, _seed, _sql, _ticker_col, db  # noqa: F401

RUN = "certified-recheck-weekly run 42"
ENTRY = "data-team/strategy/approvals/regressions/GILD-2026-12-25.md"


@pytest.fixture
def world(db, tmp_path):  # noqa: F811
    """GILD certified, loaded and then withdrawn by the real withdraw path; a repo tree with its registry, certificate,
    coverage file and regression entry; an export that is that coverage file."""
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    db.execute(
        "update core.company set cik = '882095' where id = %s", (cert.company_id,)
    )
    db.execute("drop schema if exists ops cascade")
    for n in ("0135", "0136", "0138"):
        db.execute(_sql(n))
    for n in ("0141", "0146"):
        db.execute(_sql(n))
    db.commit()
    dl.load(db, cert, apply=True)
    root = tmp_path / "repo"
    doc = json.loads(GILD.read_text())
    for rel in (f"{ri.CERTIFICATES}/{GILD.name}", doc["coverage_path"]):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, root / rel)
    reg = root / eq.REGISTRY
    reg.write_text(
        "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n"
        f"GILD,2026-11-16,PASS,{cert.sample_hash},s,199,0,0.01,Ritwik (cloud)\n"
    )
    entry = root / ENTRY
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        rc._entry("GILD", "2026-12-25", "**FAIL**", cert.sample_hash, "f" * 64)
    )
    export = tmp_path / "out" / "top100-coverage.csv"
    export.parent.mkdir()
    shutil.copy(root / doc["coverage_path"], export)
    assert rc.withdraw_certificates(db, ["GILD"], True, root, run_id=RUN) == {
        "GILD": 506
    }

    class W:
        pass

    w = W()
    w.conn, w.cert, w.root, w.export, w.entry, w.coverage = (
        db, cert, root, export, entry, root / doc["coverage_path"],
    )  # fmt: skip
    return w


def _valid(w):
    return w.conn.execute(
        "select count(*) from analytics.display_cell_certificate where invalidated_at is null"
    ).fetchone()[0]


def _queue(w):
    r = w.conn.execute(
        "select closed_by, close_rule_id, evidence_locator, reopened_count, closed_at is null from ops.exception_queue"
    ).fetchall()
    w.conn.rollback()
    return r


def _run(w, apply=True, passed=("GILD",), **kw):
    kw.setdefault("judge_version", "v+gate@1")
    return ri.reinstate(w.conn, list(passed), w.export, apply, RUN, w.root, **kw)


def _change_export(w):
    """The same cells, one different byte in one value's evidence text: a different coverage file that passes the gate."""
    with w.export.open(newline="") as fh:
        rd = csv.DictReader(fh)
        fields, rows = rd.fieldnames, list(rd)
    rows[0]["reason"] = rows[0]["reason"] + " (reworded)"
    with w.export.open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(rows)


def test_identical_coverage_reinstates_every_withdrawn_cell_and_closes_the_row(world):
    w = world
    assert "- withdrawn: " in w.entry.read_text() and RUN in w.entry.read_text()
    out = _run(w)
    assert [(o.ticker, o.action, o.cells) for o in out] == [("GILD", "reinstated", 506)]
    assert _valid(w) == 506
    assert _queue(w) == [(RUN, "cert.reinstate@1", ENTRY, 0, False)]
    line = w.entry.read_text().split("- reinstated: ")[1]
    assert RUN in line and w.cert.sample_hash[:12] in line
    # the entry no longer stands: the queue sync cannot reopen or re-create it
    assert eq.regression_rows(w.root) == []
    assert _run(w) == []  # idempotent


def test_dry_run_writes_nothing(world):
    w = world
    before = w.entry.read_text()
    out = _run(w, apply=False)
    assert [(o.action, o.cells) for o in out] == [("reinstated", 506)]
    assert _valid(w) == 0 and w.entry.read_text() == before
    assert _queue(w)[0][4] is True
    _change_export(w)
    assert [o.action for o in _run(w, apply=False)] == ["requested"]
    assert not (w.root / ri.REQUESTS).exists() and w.entry.read_text() == before
    assert w.conn.execute("select count(*) from ops.certify_request").fetchone()[0] == 0


def test_a_company_that_did_not_pass_is_left_withdrawn(world):
    assert _run(world, passed=()) == []
    assert _valid(world) == 0


def test_a_cell_that_no_longer_matches_the_live_display_rolls_everything_back(world):
    w = world
    cell = next(c for c in w.cert.cells if c.display == "SHOWN_VALUE")
    w.conn.execute(
        "update analytics.cell_display_state set value = 1 where company_id = %s and data_point = %s and period_end = %s "
        "and grain = %s",
        (w.cert.company_id, cell.data_point, cell.period_end, cell.grain),
    )
    w.conn.commit()
    (o,) = _run(w)
    assert o.action == "refused" and "value x1" in o.detail and o.failed
    assert _valid(w) == 0 and _queue(w)[0][4] is True
    assert "- reinstated:" not in w.entry.read_text()


def test_other_coverage_is_never_reinstated_and_opens_a_certify_request(world):
    w = world
    _change_export(w)
    (o,) = _run(w)
    assert o.action == "requested", o
    assert _valid(w) == 0
    md = (w.root / o.request_path).read_text()
    req = dc.read_request(w.root / o.request_path)
    cov = w.root / req.coverage
    assert req.ticker == "GILD" and dc.sha256(cov) == req.sha256 != w.cert.sample_hash
    # the certified file is never overwritten, and the approver cannot be the preparer
    assert dc.sha256(w.coverage) == w.cert.sample_hash
    assert dl.preparers(w.root, req.sha256) == [ri.PREPARER] and RUN in md
    assert w.conn.execute(
        "select r.status, r.coverage_sha256, r.request_path, i.cik from ops.certify_request r "
        "join ops.work_item i on i.id = r.work_item_id"
    ).fetchall() == [("open", req.sha256, o.request_path, "882095")]
    w.conn.rollback()
    _, _, locator, _, is_open = _queue(w)[0]
    assert is_open and locator == o.request_path
    # the file-built queue row says the same, so a later sync keeps the pointer
    assert [r.evidence_locator for r in eq.regression_rows(w.root)] == [o.request_path]
    assert [x.action for x in _run(w)] == ["already_requested"]
    assert w.conn.execute("select count(*) from ops.certify_request").fetchone()[0] == 1


def test_a_gate_failure_is_loud_and_files_nothing(world):
    w = world
    _change_export(w)
    (o,) = _run(w, gate=lambda *_: "gate FAIL GILD: 1 OPEN cell(s)")
    assert o.action == "no_request" and o.failed and "OPEN cell" in o.detail
    assert w.conn.execute("select count(*) from ops.certify_request").fetchone()[0] == 0
    # why it is still out is on the entry, on the queue row and in what a later sync builds
    assert "- not reinstated: coverage changed" in w.entry.read_text()
    detail = w.conn.execute("select detail from ops.exception_queue").fetchone()[0]
    w.conn.rollback()
    assert "OPEN cell" in detail and "OPEN cell" in eq.regression_rows(w.root)[0].detail


def test_a_new_valid_certificate_closes_the_withdrawal_row(world):
    w = world
    new = "a" * 64
    w.conn.execute(
        "insert into analytics.display_cell_certificate (company_id, data_point, period_end, grain, fiscal_year, display, "
        "evidence, result, sample_hash, certificate_path, approver, certified_at) select company_id, data_point, period_end, "
        "grain, fiscal_year, display, evidence, result, %s, certificate_path, approver, now() "
        "from analytics.display_cell_certificate where display <> 'SHOWN_VALUE' limit 1",
        (new,),
    )
    w.conn.commit()
    with (w.root / eq.REGISTRY).open("a") as fh:
        fh.write(f"GILD,2026-12-27,PASS,{new},s,199,0,0.01,Ritwik (cloud)\n")
    assert [(o.action, o.detail) for o in _run(w, passed=())] == [
        ("resolved", "rule cert.recertified@1")
    ]
    assert _queue(w)[0][1] == "cert.recertified@1"


def test_a_second_withdrawal_of_a_reinstated_sha_reopens_the_row(world):
    w = world
    _run(w)
    w.entry.write_text(
        rc._entry("GILD", "2026-12-25", "**FAIL** again", w.cert.sample_hash, "e" * 64)
    )
    assert rc.withdraw_certificates(w.conn, ["GILD"], True, w.root, run_id=RUN) == {
        "GILD": 506
    }
    assert _queue(w) == [(None, None, ENTRY, 1, True)]


def test_certified_shape_is_the_gate_file_with_quarter_rows(tmp_path):
    """A certification file with quarter rows is compared with annual + quarter rows of the export, as the gate wrote it."""

    def write(name, fields, rows):
        p = tmp_path / name
        with p.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        return p

    a = {"company_id": "1", "data_point": "revenue"}
    other = {"company_id": "2", "data_point": "revenue"}
    q = {**a, "grain": "Q"}
    export = write("top100-coverage.csv", ["company_id", "data_point"], [a, other])
    write(ri.QUARTERS_CSV, ["company_id", "data_point", "grain"], [q])
    annual = write("annual.csv", ["company_id", "data_point"], [a])
    both = write("both.csv", ["company_id", "data_point", "grain"], [a, q])
    for certified in (annual, both):
        assert ri.certified_shape(
            export, 1, certified, tmp_path / "c.csv"
        ) == dc.sha256(certified)
    assert ri.certified_shape(export, 3, annual, tmp_path / "c.csv") is None


def test_the_script_as_the_workflow_calls_it(world, tmp_path, isolated_database_url):
    """--reinstate-from through the real CLI, against a copy of the repo layout; dry by default."""
    wf = (ROOT / ".github/workflows/certified-recheck-weekly.yml").read_text()
    step = wf.split("Reinstate or re-request withdrawn certificates")[1]
    assert (
        '--reinstate-from "$RUNNER_TEMP/passed.json"' in step
        and '[ "$APPLY" = "true" ]' in step
    )
    assert '--passed-out "$RUNNER_TEMP/passed.json"' in wf
    r = subprocess.run(
        [sys.executable, str(ROOT / "pipeline/scripts/recheck_certified.py"), "--reinstate-from", "x.json"],
        capture_output=True, text=True, cwd=ROOT,
    )  # fmt: skip
    assert r.returncode == 2 and "needs --coverage" in r.stderr
