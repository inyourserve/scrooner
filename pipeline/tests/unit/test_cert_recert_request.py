"""certification/recert_request.py: a new certify request for a withdrawn company that passes again. Same Postgres fixture
as test_display_cert_load with the real ops tables (0135, 0136, 0138) and the real GILD certificate, withdrawn by the real
withdraw path."""

from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import sys

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import display_cert_load as dl
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import recert_request as rq
from scrooner_pipeline.certification import recheck as rc
from tests.unit.test_display_cert_load import GILD, ROOT, _seed, _sql, _ticker_col, db  # noqa: F401

RUN = "certified-recheck-weekly run 42"
ENTRY = "data-team/strategy/approvals/regressions/GILD-2026-12-25.md"
CERTIFICATES = "data-team/strategy/approvals/certificates"


@pytest.fixture
def world(db, tmp_path):  # noqa: F811
    """GILD certified, loaded and withdrawn; a repo tree with its registry, certificate, coverage file and regression
    entry; a current export that differs from the certified file in one byte and passes the gate."""
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    db.execute("update core.company set cik = '882095' where id = %s", (cert.company_id,))
    db.execute("drop schema if exists ops cascade")
    for n in ("0135", "0136", "0138"):
        db.execute(_sql(n))
    db.commit()
    dl.load(db, cert, apply=True)
    root = tmp_path / "repo"
    doc = json.loads(GILD.read_text())
    for rel in (f"{CERTIFICATES}/{GILD.name}", doc["coverage_path"]):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, root / rel)
    reg = root / eq.REGISTRY
    reg.write_text(
        "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n"
        f"GILD,2026-11-16,PASS,{cert.sample_hash},s,199,0,0.01,Ritwik (cloud)\n"
    )
    entry = root / ENTRY
    entry.parent.mkdir(parents=True, exist_ok=True)
    plan = rc.Withdrawal("company", "certified_cell_wrong", "a wrong cell")
    entry.write_text(rc._entry("GILD", "2026-12-25", "**FAIL**", cert.sample_hash, "f" * 64, plan))
    export = tmp_path / "out" / "top100-coverage.csv"
    export.parent.mkdir()
    shutil.copy(root / doc["coverage_path"], export)
    with export.open(newline="") as fh:
        rd = csv.DictReader(fh)
        fields, rows = rd.fieldnames, list(rd)
    rows[0]["reason"] += " (reworded)"
    with export.open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(rows)
    assert rc.withdraw_certificates(db, ["GILD"], True, root) == {"GILD": 506}

    class W:
        pass

    w = W()
    w.conn, w.cert, w.root, w.export, w.entry, w.coverage = (
        db, cert, root, export, entry, root / doc["coverage_path"],
    )  # fmt: skip
    return w


def _run(w, apply=True, passed=("GILD",), **kw):
    kw.setdefault("judge_version", "v+gate@1")
    return rq.open_requests(w.conn, list(passed), w.export, apply, RUN, w.root, **kw)


def _requests(w):
    r = w.conn.execute(
        "select status, coverage_sha256, request_path from ops.certify_request order by id"
    ).fetchall()
    w.conn.rollback()
    return r


def _cells(w):
    r = w.conn.execute(
        "select id, invalidated_at, invalidated_reason from analytics.display_cell_certificate order by id"
    ).fetchall()
    w.conn.rollback()
    return r


def _registry_row(w, verdict, sha, day="2026-12-26"):
    with (w.root / eq.REGISTRY).open("a") as fh:
        fh.write(f"GILD,{day},{verdict},{sha},s,199,1,0.02,Ritwik (cloud)\n")


def test_withdrawn_and_passing_opens_exactly_one_request_that_cites_the_withdrawal(world):
    w = world
    before = _cells(w)
    (o,) = _run(w)
    assert o.action == "requested" and not o.failed, o
    req = dc.read_request(w.root / o.request_path)
    md = (w.root / o.request_path).read_text()
    assert req.ticker == "GILD" and dc.sha256(w.root / req.coverage) == req.sha256 != w.cert.sample_hash
    assert f"certificate withdrawn: 506 cell(s) of `{w.cert.sample_hash[:12]}`, reason `certified_cell_wrong`" in md
    assert ENTRY in md and RUN in md
    assert dl.preparers(w.root, req.sha256) == [rq.PREPARER]  # the approver cannot be the preparer
    assert dc.sha256(w.coverage) == w.cert.sample_hash  # the certified file is never overwritten
    assert _requests(w) == [("open", req.sha256, o.request_path)]
    assert _cells(w) == before  # nothing is restored
    assert w.conn.execute("select cik from ops.work_item").fetchall() == [("882095",)]
    w.conn.rollback()


def test_a_second_run_opens_no_duplicate_even_on_newer_coverage(world):
    w = world
    (first,) = _run(w)
    assert [o.action for o in _run(w)] == ["already_requested"]
    w.export.write_text(w.export.read_text().replace("(reworded)", "(reworded again)"))
    assert [o.action for o in _run(w)] == ["already_requested"]
    assert len(_requests(w)) == 1
    assert (w.root / first.request_path).read_text().count(rq.CITATION) == 1


def test_an_open_request_filed_by_the_normal_flow_gets_the_citation_and_no_second_one(world):
    w = world
    (w.root / rq.REQUESTS).mkdir(parents=True)
    md = w.root / rq.REQUESTS / "GILD-request-2026-12-20.md"
    md.write_text("# Certification request: GILD\n")
    w.conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
        "values ('882095', 5, '{x}', '{}', %s, 'done', now())",
        ("e" * 64,),
    )
    w.conn.execute(
        "insert into ops.certify_request (work_item_id, ticker, coverage_sha256, judge_version, request_path) "
        "select id, 'GILD', %s, 'j', %s from ops.work_item",
        ("d" * 64, f"{rq.REQUESTS}/{md.name}"),
    )
    w.conn.commit()
    assert [o.action for o in _run(w)] == ["already_requested"]
    assert rq.CITATION in md.read_text() and len(_requests(w)) == 1


def test_latest_fail_opens_no_request(world):
    w = world
    _registry_row(w, "FAIL", w.cert.sample_hash)
    (o,) = _run(w)
    assert o.action == "latest_fail" and not o.failed
    assert _requests(w) == [] and not (w.root / rq.REQUESTS).exists()


def test_a_company_that_did_not_pass_or_has_nothing_withdrawn_is_left_alone(world):
    w = world
    assert _run(w, passed=()) == []
    _registry_row(w, "PASS", "a" * 64)  # a newer certificate: nothing of it is withdrawn
    assert _run(w) == [] and _requests(w) == []


def test_a_gate_failure_is_loud_and_files_nothing(world):
    w = world
    (o,) = _run(w, gate=lambda *_: "gate FAIL GILD: 30 shown cell(s) without accession or R page")
    assert o.action == "gate_failed" and o.failed and "R page" in o.detail
    assert _requests(w) == []
    assert "- no certify request: gate FAIL GILD" in w.entry.read_text() and RUN in w.entry.read_text()


def test_identical_coverage_is_never_requested_as_it_could_not_load(world):
    w = world
    shutil.copy(w.coverage, w.export)
    before = _cells(w)
    (o,) = _run(w)
    assert o.action == "cannot_file" and o.failed, o
    assert _requests(w) == [] and _cells(w) == before


def test_dry_run_writes_nothing(world):
    w = world
    before = w.entry.read_text()
    assert [o.action for o in _run(w, apply=False)] == ["requested"]
    assert _requests(w) == [] and not (w.root / rq.REQUESTS).exists()
    assert [o.action for o in _run(w, apply=False, gate=lambda *_: "no")] == ["gate_failed"]
    assert w.entry.read_text() == before


def test_the_re_certification_censuses_after_a_whole_company_withdrawal(world):
    """Condition C for every withdrawn certificate, one written before per-cell withdrawal included."""
    w = world
    a = w.root / "data-team/strategy/approvals"
    (o,) = _run(w)
    cov = w.root / dc.read_request(w.root / o.request_path).coverage
    previous, census = rc.recertification(a, cov, "GILD", w.root)
    assert previous == w.cert.sample_hash
    legacy = "\n".join(x for x in w.entry.read_text().splitlines() if not x.startswith("- withdrawal"))
    w.entry.write_text(legacy)
    assert rc.recertification(a, cov, "GILD", w.root) == (previous, census)
    (a / "certificates" / GILD.name).unlink()  # certified file unreadable: everything is censused
    assert rc.recertification(a, cov, "GILD", w.root)[1] == {c.key for c in dc.read_coverage(cov)}


def test_no_code_path_restores_a_withdrawn_certificate():
    pattern = re.compile(r"invalidated_at\s*=\s*null", re.IGNORECASE)
    roots = [ROOT / "pipeline/src", ROOT / "pipeline/scripts", ROOT / "scripts", ROOT / ".github", ROOT / "pipeline/db"]
    hits = [
        str(f)
        for r in roots
        for f in r.rglob("*")
        if f.suffix in (".py", ".sql", ".yml", ".sh") and pattern.search(f.read_text(errors="replace"))
    ]
    assert hits == []


def test_the_script_and_workflow_as_they_are_called():
    wf = (ROOT / ".github/workflows/certified-recheck-weekly.yml").read_text()
    step = wf.split("Request a new certification for withdrawn companies")[1]
    assert '--request-from "$RUNNER_TEMP/passed.json"' in step and '[ "$APPLY" = "true" ]' in step
    assert '--passed-out "$RUNNER_TEMP/passed.json"' in wf
    r = subprocess.run(
        [sys.executable, str(ROOT / "pipeline/scripts/recheck_certified.py"), "--request-from", "x.json"],
        capture_output=True, text=True, cwd=ROOT,
    )  # fmt: skip
    assert r.returncode == 2 and "needs --coverage" in r.stderr
