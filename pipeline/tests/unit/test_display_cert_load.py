"""analytics.display_cell_certificate (0132) and the certificate loader display_cert_load (JSON, display-certificate/1).

Parser tests run on the real signed GILD and JNJ certificates in data-team/strategy/approvals/certificates/. DB tests build
a minimal core/fsn/analytics schema in an isolated Postgres clone, apply 0130 and 0132 as written, and prove the loader
and the read-time invalidation: a restatement marks a cell stale, a same-value later filing does not, a version-only
change does not, a sampled cell is never verified, the latest certificate wins."""

import copy
import dataclasses
import json
import re
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import (
    cert_state,
    certificate_autoload,
    registry_check,
)
from scrooner_pipeline.certification import display_cert_load as dl
from scrooner_pipeline.certification import recheck as rc

ROOT = Path(__file__).resolve().parents[3]
DB = ROOT / "pipeline" / "db"
CERTS = ROOT / "data-team" / "strategy" / "approvals" / "certificates"
GILD = CERTS / "GILD-e4ed0b0f7eb9.json"
JNJ = CERTS / "JNJ-674389ae0acd.json"


def _sql(num):
    f = list(DB.glob(f"pending/{num}_*.sql")) + list(DB.glob(f"migrations/{num}_*.sql"))
    assert len(f) == 1
    return f[0].read_text()


def test_loads_both_signed_certificates_every_cell_with_evidence():
    for path, ticker in ((GILD, "GILD"), (JNJ, "JNJ")):
        c = dl.parse(path, ROOT)
        assert (c.ticker, c.verdict, len(c.cells), c.drawn) == (ticker, "PASS", 506, 32)
        assert c.detector_version and c.resolver and c.code_sha and c.sample_hash == c.sample_hash.lower()
    g = dl.parse(GILD, ROOT)
    by = {}
    for x in g.cells:
        by[x.evidence] = by.get(x.evidence, 0) + 1
    assert by == {"drawn": 32, "census": 22, "sampled": 452}
    assert all(x.result == "SAMPLED" for x in g.cells if x.evidence == "sampled")
    assert any(x.display == "HIDDEN_ROW" and x.shown_value is None for x in g.cells)
    ta = [x for x in g.cells if x.data_point == "total_assets" and x.grain == "I" and x.shown_value == Decimal("56977000000")]
    assert ta and isinstance(ta[0].shown_value, Decimal)


def _tamper(tmp_path, mutate):
    root = tmp_path
    doc = json.loads(GILD.read_text())
    (root / "data-team/strategy/certification").mkdir(parents=True, exist_ok=True)
    cov = root / doc["coverage_path"]
    cov.write_bytes((ROOT / doc["coverage_path"]).read_bytes())
    mutate(doc, cov)
    p = root / "c.json"
    p.write_text(json.dumps(doc))
    return p, root


def test_refuses_bad_certificates(tmp_path):
    def run(mutate, match):
        p, root = _tamper(tmp_path, mutate)
        with pytest.raises(ValueError, match=match):
            dl.parse(p, root)

    run(lambda d, cov: d.update(verdict="FAIL"), "only PASS")
    run(lambda d, cov: cov.write_bytes(cov.read_bytes().replace(b"56977000000", b"56977000001", 1)), "hashes to")
    run(lambda d, cov: d.pop("code_sha"), "schema violations")
    run(lambda d, cov: d.update(extra=1), "schema violations")

    def wrong_value(d, cov):
        next(c for c in d["cells"] if c["evidence"] == "drawn")["shown_value"] = "1"

    run(wrong_value, "disagrees with the coverage file")

    def sampled_marked_match(d, cov):
        next(c for c in d["cells"] if c["evidence"] == "sampled")["result"] = "MATCH"

    run(sampled_marked_match, "evidence sampled with result MATCH")

    def review_under_pass(d, cov):
        d["gate"].append({"data_point": "revenue", "fiscal_year": "2022", "severity": "REVIEW", "detail": "restate"})

    run(review_under_pass, "FAIL/REVIEW gate finding")

    def review_read_mismatch(d, cov):
        d["gate"].append({"data_point": "revenue", "fiscal_year": "2022", "severity": "REVIEW", "detail": "restate",
                          "read_settled": {"check": "restate", "verdict": "MISMATCH", "reader": "R", "evidence": "p.4"}})

    run(review_read_mismatch, "not read-settled")

    def review_read_no_evidence(d, cov):
        d["gate"].append({"data_point": "revenue", "fiscal_year": "2022", "severity": "REVIEW", "detail": "restate",
                          "read_settled": {"check": "restate", "verdict": "MATCH", "reader": "R", "evidence": ""}})

    run(review_read_no_evidence, "not read-settled")

    def bound_n(d, cov):
        d["bound"]["n"] = 33

    run(bound_n, "bound.n")


def test_accepts_a_gate_review_only_when_read_settled(tmp_path):
    """Approver proposal 2026-12-21: a census REVIEW the approver read and found MATCH is recorded read-settled in the
    certificate's gate list; the loader accepts that one, and still refuses an unsettled REVIEW (ef34e5914)."""
    finding = {"data_point": "share_buybacks", "fiscal_year": "2023", "severity": "REVIEW", "detail": "restate"}
    settled = {**finding, "check": "restate",
               "read_settled": {"check": "restate", "verdict": "MATCH", "reader": "Ritwik", "evidence": "10-K p.88"}}
    p, root = _tamper(tmp_path, lambda d, cov: d["gate"].append(settled))
    assert dl.parse(p, root).verdict == "PASS"
    p, root = _tamper(tmp_path, lambda d, cov: d["gate"].append(finding))
    with pytest.raises(ValueError, match="not read-settled"):
        dl.parse(p, root)
    fail = {**settled, "severity": "FAIL"}
    p, root = _tamper(tmp_path, lambda d, cov: d["gate"].append(fail))
    with pytest.raises(ValueError, match="FAIL/REVIEW gate finding"):
        dl.parse(p, root)


def test_refuses_a_read_settled_cell_without_the_reads_trace_in_the_gate_list(tmp_path):
    """CRAC-7e744bd1c343 (2026-12-21): cash_and_equivalents hidden_row read-settled (cell detail names the read) with no
    gate entry carrying reader, evidence and check. Restate reads (MMTX) already carry it. Refused until the trace is
    there, from the same reader, for the same check and key (a hidden row's key is fiscal_year '*')."""
    crac = json.loads((CERTS / "CRAC-7e744bd1c343.json").read_text())
    assert dl.untraced_settlements(crac) == ["cash_and_equivalents 2025 (hidden_row)"]
    assert dl.untraced_settlements(json.loads((CERTS / "MMTX-02c9f0dc723a.json").read_text())) == []

    def hidden_cell(d):
        return next(c for c in d["cells"] if c["display"] == "HIDDEN_ROW")

    def settle(d, cov):
        c = hidden_cell(d)
        c["detail"] = "filing read MATCH (hidden_row, Ritwik (cloud)): no such line in any 10-K; finding: no evidence"

    p, root = _tamper(tmp_path, settle)
    with pytest.raises(ValueError, match="read-settled with no gate entry"):
        dl.parse(p, root)

    def trace(reader, check="hidden_row", year="*"):
        def m(d, cov):
            settle(d, cov)
            c = hidden_cell(d)
            d["gate"].append({"data_point": c["data_point"], "fiscal_year": year, "severity": "REVIEW",
                              "detail": "no evidence", "check": check,
                              "read_settled": {"check": check, "verdict": "MATCH", "reader": reader,
                                               "evidence": "no such line in any 10-K"}})
        return m

    p, root = _tamper(tmp_path, trace("Ritwik (cloud)"))
    assert dl.parse(p, root).verdict == "PASS"
    for bad in (trace("someone else"), trace("Ritwik (cloud)", check="hidden_year"), trace("Ritwik (cloud)", year="1999")):
        p, root = _tamper(tmp_path, bad)
        with pytest.raises(ValueError, match="read-settled with no gate entry"):
            dl.parse(p, root)


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        c.execute("drop schema if exists analytics cascade; drop schema if exists core cascade; drop schema if exists fsn cascade")
        c.execute("create schema core; create schema analytics; create schema fsn")
        c.execute(
            "create table core.company (id bigint primary key, cik text);"
            "create table core.filing (id bigint generated always as identity primary key, company_id bigint, "
            "accession_number text unique, form text, filing_date date, period_of_report date);"
            "create table analytics.company_certification (company_id bigint primary key);"
        )
        fsn = _sql("0118") if False else (DB / "migrations" / "0118_fsn_store.sql").read_text()
        # line and calc_arc: the restate judge reads the filings' face lines and calc slots (display_cert._line_counterparts)
        for name in ("filing", "tag", "dim", "value", "line", "calc_arc", "report"):
            c.execute(re.search(rf"create table if not exists fsn\.{name} \(.*?\n\);", fsn, re.S).group(0)
                      .replace("references core.company (id)", ""))
        c.execute("insert into fsn.dim (id, dimh, segments, segt) overriding system value values (0, '0x00000000', '', false)")
        c.execute(re.sub(r"references core\.company \(id\)", "", _sql("0130")))
        c.execute(_sql("0132"))
        c.execute(_sql("0134"))
        # the served value column of 0140 (applied in production 2026-12-06), which stale_value compares
        c.execute("alter table analytics.cell_display_state add column if not exists value numeric")
        c.commit()
        yield c


def _hc(cell):
    """hide_class the live state would hold (the GILD certificate states none for its hidden rows)."""
    return None if cell.display == 'SHOWN_VALUE' else (cell.hide_class or cell.reason_code)


def _seed(c, cert, version="res-v1"):
    """core.filing + display state + fsn.value so every SHOWN cell is valid. The value printed is the certified one."""
    cid = cert.company_id
    c.execute("insert into core.company values (%s, 'x')", (cid,))
    for cell in cert.cells:
        if cell.display == "SHOWN_VALUE":
            c.execute(
                "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) "
                "values (%s, %s, '10-K', '2020-01-01', %s) on conflict do nothing",
                (cid, cell.accession, cell.period_end),
            )
        c.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class, "
            "evidence_accession, resolver_version, value) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (cid, cell.data_point, cell.period_end, cell.grain, cell.display, _hc(cell),
             cell.accession if cell.display == "SHOWN_VALUE" else None, version,
             cell.shown_value if cell.display == "SHOWN_VALUE" else None),
        )
    for acc in {x.accession for x in cert.cells if x.accession}:
        c.execute("insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted) values (%s, %s, 'x', '10-K', 's', '2020-01-01')", (acc, cid))
    tag_ids = {}
    for cell in cert.cells:
        for t, d in cell.restate_keys:
            if t not in tag_ids:
                tag_ids[t] = c.execute("insert into fsn.tag (tag, version) values (%s, 'v') returning id", (t,)).fetchone()[0]
    c.commit()
    return tag_ids


def _print_value(c, cert, tag_ids, cell, accession, value, accepted="2020-01-01", form="10-K", new_filing=False):
    """One fsn.value row: `accession` prints `value` for the cell's first restate key and period."""
    cid = cert.company_id
    if new_filing:
        c.execute("insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted) values (%s, %s, 'x', %s, 's', %s)", (accession, cid, form, accepted))
    fid = c.execute("select id from fsn.filing where accession = %s", (accession,)).fetchone()[0]
    c.execute(
        "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s, %s, %s, %s, %s, 'USD', 0, %s)",
        (fid, cid, tag_ids[cell.restate_keys[0][0]], cell.period_end, 0 if cell.grain == "I" else 4, value),
    )
    c.commit()


def _statuses(c):
    return {r[0]: r[1] for r in c.execute("select status, count(*) from analytics.display_cell_certificate_status group by 1")}


def _cell(cert, dp, evidence=None):
    return next(x for x in cert.cells if x.data_point == dp and x.display == "SHOWN_VALUE" and (evidence is None or x.evidence == evidence))


def test_dry_run_writes_nothing_apply_loads_all_cells_and_is_idempotent(db):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    assert dl.load(db, cert, apply=False) == 506
    assert db.execute("select count(*) from analytics.display_cell_certificate").fetchone()[0] == 0
    assert dl.load(db, cert, apply=True) == 506
    assert dl.load(db, cert, apply=True) == 0
    assert dl.load(db, cert, apply=False) == 0
    assert _statuses(db) == {"valid": 506}
    st = db.execute(
        "select state, cells, valid_cells, drawn_cells, census_cells, sampled_cells from analytics.company_certification_derived"
    ).fetchall()
    assert st == [("display_certified", 506, 506, 32, 22, 452)]
    # versions and identity come from the certificate
    v = db.execute("select distinct detector_version, resolver, code_sha, sample_hash from analytics.display_cell_certificate").fetchall()
    assert v == [(cert.detector_version, cert.resolver, cert.code_sha, cert.sample_hash)]
    # a sampled cell is never stored as verified
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("update analytics.display_cell_certificate set result = 'MATCH' where evidence = 'sampled' and id = (select min(id) from analytics.display_cell_certificate where evidence = 'sampled')")
    db.rollback()
    assert db.execute("select count(*) from analytics.display_cell_certificate where evidence = 'sampled' and result <> 'SAMPLED'").fetchone()[0] == 0


def test_restatement_marks_stale_same_value_and_version_bump_do_not(db):
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = _cell(cert, "total_assets", "drawn")
    _print_value(db, cert, tags, cell, cell.accession, cell.shown_value)  # the certified filing's own printed value
    dl.load(db, cert, apply=True)
    assert _statuses(db) == {"valid": 506}

    # a later 10-K re-presents the period as a comparative column with the SAME value: nothing changes
    _print_value(db, cert, tags, cell, "0000000000-27-000001", cell.shown_value, accepted="2027-02-01", new_filing=True)
    assert _statuses(db) == {"valid": 506}

    # a version-only bump (resolver_version differs, nothing else) makes nothing stale
    db.execute("update analytics.cell_display_state set resolver_version = 'res-v2'")
    db.commit()
    assert _statuses(db) == {"valid": 506}

    # a later 10-Q printing a DIFFERENT value for the same tag, period and dimensions: a restatement
    _print_value(db, cert, tags, cell, "0000000000-27-000002", cell.shown_value + 1, accepted="2027-05-01", form="10-Q", new_filing=True)
    s = _statuses(db)
    assert s == {"valid": 505, "stale_restated": 1}
    assert db.execute("select state, valid_cells from analytics.company_certification_derived").fetchone() == ("stale", 505)
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 1
    assert db.execute("select analytics.invalidate_display_cell_certificates()").fetchone()[0] == 0
    assert db.execute("select invalidated_reason from analytics.display_cell_certificate where invalidated_at is not null").fetchall() == [("restated",)]


def test_display_and_accession_change_are_stale_but_not_made_permanent(db):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    dl.load(db, cert, apply=True)
    a = _cell(cert, "sbc") if any(x.data_point == "sbc" for x in cert.cells) else _cell(cert, "total_assets", "drawn")
    b = next(x for x in cert.cells if x.display == "HIDDEN_ROW")
    db.execute("update analytics.cell_display_state set display = 'OPEN', hide_class = null where data_point = %s and period_end = %s", (a.data_point, a.period_end))
    db.execute("update analytics.cell_display_state set evidence_accession = '0000000000-99-999999' where data_point = %s and period_end = %s and grain = %s", (cert.cells[0].data_point, cert.cells[0].period_end, cert.cells[0].grain))
    db.execute("update analytics.cell_display_state set hide_class = 'pre_filing' where data_point = %s and period_end = %s", (b.data_point, b.period_end))
    db.commit()
    s = _statuses(db)
    # display change and accession change are stale; a hide_class change is not when the certificate states none (GILD)
    assert s == {"valid": 504, "stale_display": 1, "stale_accession": 1}
    assert db.execute("select state from analytics.company_certification_derived").fetchone()[0] == "stale"
    assert db.execute("select analytics.invalidate_display_cell_certificates()").fetchone()[0] == 0  # drift is not permanent
    # restoring the certified state restores validity
    db.execute("delete from analytics.cell_display_state")
    _seed_state_back(db, cert)
    assert _statuses(db) == {"valid": 506}


def _seed_state_back(c, cert):
    for cell in cert.cells:
        c.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class, evidence_accession, resolver_version) "
            "values (%s, %s, %s, %s, %s, %s, %s, 'res-v9')",
            (cert.company_id, cell.data_point, cell.period_end, cell.grain, cell.display, _hc(cell),
             cell.accession if cell.display == "SHOWN_VALUE" else None),
        )
    c.commit()


def test_latest_certificate_wins_and_older_is_superseded(db, tmp_path):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    dl.load(db, cert, apply=True)
    newer = copy.deepcopy(cert)
    object.__setattr__(newer, "sample_hash", "b" * 64)
    object.__setattr__(newer, "certified_at", cert.certified_at.replace(day=cert.certified_at.day + 1))
    assert dl.load(db, newer, apply=True) == 506
    s = _statuses(db)
    assert s == {"valid": 506, "invalidated": 506}
    reasons = {r[0] for r in db.execute("select invalidated_reason from analytics.display_cell_certificate where sample_hash = %s", (cert.sample_hash,))}
    assert reasons == {"superseded"}
    row = db.execute("select sample_hash, state, cells from analytics.company_certification_derived").fetchall()
    assert row == [("b" * 64, "display_certified", 506)]


def test_unknown_accession_is_unverifiable(db):
    cert = dl.parse(GILD, ROOT)
    db.execute("insert into core.company values (%s, 'x')", (cert.company_id,))
    db.commit()
    dl.load(db, cert, apply=True)
    s = _statuses(db)
    assert s.get("unverifiable_accession") == sum(1 for x in cert.cells if x.display == "SHOWN_VALUE")
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("update analytics.display_cell_certificate set invalidated_at = now() where id = (select min(id) from analytics.display_cell_certificate)")
    db.rollback()
    assert db.execute("select distinct certified_at::date from analytics.display_cell_certificate").fetchall() == [(cert.certified_at.date(),)]


OPTIONAL_TEXT = ("hide_class", "reason_code", "r_page", "tag", "accession")


def test_blank_optional_text_is_null_in_the_parsed_certificate():
    """The committed JNJ JSON holds "" for hide_class on 462 shown cells; the loader must hand NULL to the database."""
    raw = json.loads(JNJ.read_text())
    assert sum(1 for c in raw["cells"] if c["hide_class"] == "") == 462  # the input really has the blank
    cert = dl.parse(JNJ, ROOT)
    for cell in cert.cells:
        for f in OPTIONAL_TEXT:
            v = getattr(cell, f)
            assert v is None or (v.strip() == v and v != ""), (f, v)
    assert all(r[6] != "" for r in dl.rows(cert))
    assert dl._opt("  ") is None and dl._opt("") is None and dl._opt(" a ") == "a" and dl._opt(None) is None


def test_jnj_shown_cells_are_valid_not_stale_display(db):
    cert = dl.parse(JNJ, ROOT)
    _seed(db, cert)
    dl.load(db, cert, apply=True)
    assert db.execute("select count(*) from analytics.display_cell_certificate where btrim(hide_class) = ''").fetchone()[0] == 0
    assert _statuses(db) == {"valid": 506}


def test_blank_optional_text_is_refused_by_the_table(db):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    dl.load(db, cert, apply=True)
    for col in ("hide_class", "reason_code", "r_page", "tag", "detector_version", "resolver", "code_sha", "draw_seed"):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(f"update analytics.display_cell_certificate set {col} = ' ' where id = (select min(id) from analytics.display_cell_certificate)")
        db.rollback()


def test_0134_text_has_the_fixes():
    sql = _sql("0134")
    assert sql.rstrip().endswith(";")
    assert "idx_fsn_value_series" in sql and "later.dim_id = 0" in sql
    assert "lf.company_id = c.company_id" in sql
    assert "btrim(hide_class) = ''" in sql


def _dimensioned_cell_setup(db):
    """GILD, with the total_assets drawn cell keyed to a dimensioned member; the base filing prints V under dim D."""
    import dataclasses

    cert = dl.parse(GILD, ROOT)
    cell = _cell(cert, "total_assets", "drawn")
    tag = cell.restate_keys[0][0]
    new = dataclasses.replace(cell, restate_keys=((tag, "Seg=Mem;"),))
    cert = dataclasses.replace(cert, cells=tuple(new if x is cell else x for x in cert.cells))
    tags = _seed(db, cert)
    did = db.execute("insert into fsn.dim (dimh, segments, segt) values ('0x01', 'Seg=Mem;', true) returning id").fetchone()[0]
    return cert, new, tags, did


def _print_dim(db, cert, tags, cell, accession, value, did, accepted="2020-01-01", form="10-K", new_filing=False):
    cid = cert.company_id
    if new_filing:
        db.execute("insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted) values (%s, %s, 'x', %s, 's', %s)", (accession, cid, form, accepted))
    fid = db.execute("select id from fsn.filing where accession = %s", (accession,)).fetchone()[0]
    db.execute(
        "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s, %s, %s, %s, %s, 'USD', %s, %s)",
        (fid, cid, tags[cell.restate_keys[0][0]], cell.period_end, 0 if cell.grain == "I" else 4, did, value),
    )
    db.commit()


def test_restatement_detected_on_the_dimensioned_branch(db):
    cert, cell, tags, did = _dimensioned_cell_setup(db)
    _print_dim(db, cert, tags, cell, cell.accession, cell.shown_value, did)
    dl.load(db, cert, apply=True)
    assert _statuses(db) == {"valid": 506}
    _print_dim(db, cert, tags, cell, "0000000000-27-000005", cell.shown_value, did, accepted="2027-02-01", new_filing=True)
    assert _statuses(db) == {"valid": 506}  # same value on a later filing: no restatement
    _print_dim(db, cert, tags, cell, "0000000000-27-000006", cell.shown_value + 1, did, accepted="2027-05-01", form="10-Q", new_filing=True)
    assert _statuses(db) == {"valid": 505, "stale_restated": 1}
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 1


def test_later_filing_of_another_company_is_not_a_restatement(db):
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = _cell(cert, "total_assets", "drawn")
    _print_value(db, cert, tags, cell, cell.accession, cell.shown_value)
    dl.load(db, cert, apply=True)
    db.execute("insert into core.company values (999, 'y')")
    db.execute("insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted) values ('0000000000-27-000099', 999, 'y', '10-K', 's', '2027-02-01')")
    fid = db.execute("select id from fsn.filing where accession = '0000000000-27-000099'").fetchone()[0]
    db.execute(
        "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s, 999, %s, %s, %s, 'USD', 0, %s)",
        (fid, tags[cell.restate_keys[0][0]], cell.period_end, 0 if cell.grain == "I" else 4, cell.shown_value + 1),
    )
    db.commit()
    assert _statuses(db) == {"valid": 506}



# ---- 0139: restatement is the latest FACE-COLUMN filing rebuilding the cell (decision 12); parity with display_cert.restate_findings
@pytest.fixture
def db139(db):
    db.execute(_sql("0139"))
    db.commit()
    return db


def _later(c, cert, acc, accepted, period, form="10-K", fye=None):
    c.execute(
        "insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted, period, fye) values (%s, %s, 'x', %s, 's', %s, %s, %s)",
        (acc, cert.company_id, form, accepted, period, fye),
    )
    c.commit()


def _val(c, cert, tags, acc, tag, ddate, qtrs, value, iprx=0, dcml=None):
    if tag not in tags:
        tags[tag] = c.execute(
            "insert into fsn.tag (tag, version) values (%s, 'v') returning id", (tag,)
        ).fetchone()[0]
    fid = c.execute(
        "select id from fsn.filing where accession = %s", (acc,)
    ).fetchone()[0]
    c.execute(
        "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx, dcml) "
        "values (%s, %s, %s, %s, %s, 'USD', 0, %s, %s, %s)",
        (fid, cert.company_id, tags[tag], ddate, qtrs, value, iprx, dcml),
    )
    c.commit()


def _st(c, cell):
    """The target cell's own status (other cells may share the anchor tag)."""
    return c.execute(
        "select status from analytics.display_cell_certificate_status where data_point = %s and period_end = %s and grain = %s",
        (cell.data_point, cell.period_end, cell.grain),
    ).fetchone()[0]


def _anchor(c, cert, tags, acc, cell):
    _val(
        c,
        cert,
        tags,
        acc,
        "Assets" if cell.grain == "I" else "Revenues",
        cell.period_end,
        0 if cell.grain == "I" else 4,
        1,
    )


def _note_cell(cert):
    return next(
        x
        for x in cert.cells
        if x.display == "SHOWN_VALUE"
        and x.grain == "I"
        and len(x.restate_keys) == 1
        and x.restate_keys[0][0] not in ("Assets", "LiabilitiesAndStockholdersEquity")
        and not x.restate_keys[0][1]
        and x.shown_value is not None
        and x.shown_value > 0
    )


def _py_fails(c, cell):
    from scrooner_pipeline.certification import display_cert as dc

    signs = cell.restate_signs or (1,) * len(cell.restate_keys)
    row = (
        cell.data_point,
        str(cell.fiscal_year),
        cell.period_end.isoformat(),
        0 if cell.grain == "I" else 4,
        cell.accession,
        [(t, d, sg) for (t, d), sg in zip(cell.restate_keys, signs)],
        cell.shown_value,
    )
    return [
        f
        for f in dc.restate_findings([row], dc.SqlFactSource(c))
        if f.severity == "FAIL"
    ]


def _y(cell, years):
    return cell.period_end.replace(year=cell.period_end.year + years)


def test_note_only_and_five_year_table_prints_are_not_face_columns_but_a_face_print_is(
    db139,
):
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = _note_cell(cert)
    key = cell.restate_keys[0][0]
    dl.load(db, cert, apply=True)
    # 1. a later 10-K prints a different value for the same tag and date only in a note (no face total at that date): MRK goodwill
    _later(db, cert, "0000000000-27-000010", "2027-02-01", _y(cell, 1))
    _val(
        db,
        cert,
        tags,
        "0000000000-27-000010",
        key,
        cell.period_end,
        0,
        cell.shown_value - 10**9,
    )
    assert _st(db, cell) == "valid" and _py_fails(db, cell) == []
    # 2. the face total at that date is printed, but the date is outside a 10-K's two-year balance sheet window (a five-year table)
    _later(db, cert, "0000000000-29-000010", "2029-02-01", _y(cell, 4))
    _val(
        db,
        cert,
        tags,
        "0000000000-29-000010",
        key,
        cell.period_end,
        0,
        cell.shown_value - 10**9,
    )
    _anchor(db, cert, tags, "0000000000-29-000010", cell)
    assert _st(db, cell) == "valid" and _py_fails(db, cell) == []
    # 3. a face column: the face total is printed at that date inside the window (the prior year-end of the next 10-K)
    _anchor(db, cert, tags, "0000000000-27-000010", cell)
    assert _st(db, cell) == "stale_restated" and len(_py_fails(db, cell)) == 1
    # 4. a still later face filing that agrees with the shown copy wins: the latest face print decides
    _later(db, cert, "0000000000-28-000010", "2028-02-01", _y(cell, 1))
    _val(
        db,
        cert,
        tags,
        "0000000000-28-000010",
        key,
        cell.period_end,
        0,
        cell.shown_value,
    )
    _anchor(db, cert, tags, "0000000000-28-000010", cell)
    assert _st(db, cell) == "valid" and _py_fails(db, cell) == []


def test_a_later_face_copy_with_iprx_1_is_still_found(db139):
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = _note_cell(cert)
    dl.load(db, cert, apply=True)
    _later(db, cert, "0000000000-27-000020", "2027-02-01", _y(cell, 1))
    _val(
        db,
        cert,
        tags,
        "0000000000-27-000020",
        cell.restate_keys[0][0],
        cell.period_end,
        0,
        cell.shown_value - 10**9,
        iprx=1,
    )
    _anchor(db, cert, tags, "0000000000-27-000020", cell)
    assert _st(db, cell) == "stale_restated" and len(_py_fails(db, cell)) == 1


def test_rounding_in_a_later_face_print_is_not_a_restatement(db139):
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = _note_cell(cert)
    dl.load(db, cert, apply=True)
    unit = Decimal(10) ** 8
    rounded = (
        cell.shown_value / unit
    ).to_integral_value() * unit  # the later filing prints in hundreds of millions
    assert rounded != cell.shown_value
    _later(db, cert, "0000000000-27-000011", "2027-02-01", _y(cell, 1))
    _val(
        db,
        cert,
        tags,
        "0000000000-27-000011",
        cell.restate_keys[0][0],
        cell.period_end,
        0,
        rounded,
        dcml=-8,
    )
    _anchor(db, cert, tags, "0000000000-27-000011", cell)
    assert _st(db, cell) == "valid" and _py_fails(db, cell) == []
    db.execute(
        "update fsn.value set value = %s where tag_id = %s and filing_id = (select id from fsn.filing where accession = '0000000000-27-000011')",
        (rounded + unit, tags[cell.restate_keys[0][0]]),
    )
    db.commit()
    assert _st(db, cell) == "stale_restated" and len(_py_fails(db, cell)) == 1


def _multi_cell(cert):
    return next(
        x
        for x in cert.cells
        if x.display == "SHOWN_VALUE"
        and x.grain == "FY"
        and len(x.restate_keys) >= 2
        and -1 in x.restate_signs
        and not any(d for _, d in x.restate_keys)
        and x.shown_value is not None
    )


def test_a_multi_part_cell_is_compared_at_its_own_value_with_signs(db139):
    """BMY opex FY2020: 1,095M moved between two parts, the total is the same in both 10-Ks: not a restatement."""
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = _multi_cell(cert)
    n = len(cell.restate_keys)
    assert (
        db.execute(
            "select count(*) from analytics.display_cell_certificate"
        ).fetchone()[0]
        == 0
    )
    dl.load(db, cert, apply=True)
    assert db.execute(
        "select bool_and(k ? 'sign') from analytics.display_cell_certificate c, jsonb_array_elements(c.restate_keys) k where c.data_point = %s and c.period_end = %s",
        (cell.data_point, cell.period_end),
    ).fetchone()[0]
    acc = "0000000000-27-000030"
    _later(db, cert, acc, "2027-02-01", _y(cell, 1))
    _anchor(db, cert, tags, acc, cell)
    # the later filing prints the parts split differently but summing (signed) to the shown value
    vals = [Decimal(1000) * (i + 1) for i in range(n)]
    signed = sum(sg * v for sg, v in zip(cell.restate_signs, vals))
    vals[0] += cell.shown_value - signed
    if cell.restate_signs[0] < 0:
        vals[0] = vals[0] * 1
    signed = sum(sg * v for sg, v in zip(cell.restate_signs, vals))
    assert signed == cell.shown_value
    for (t, _), v in zip(cell.restate_keys, vals):
        _val(db, cert, tags, acc, t, cell.period_end, 4, v)
    assert _st(db, cell) == "valid" and _py_fails(db, cell) == []
    # the same split with a changed total IS a restatement; a part moving alone is not
    db.execute(
        "update fsn.value set value = value + 10000000000 where tag_id = %s and filing_id = (select id from fsn.filing where accession = %s)",
        (tags[cell.restate_keys[1][0]], acc),
    )
    db.commit()
    assert _st(db, cell) == "stale_restated" and len(_py_fails(db, cell)) == 1


def test_restate_sql_in_the_view_is_this_template():
    """The view text is display_cert's templates with the view's expressions: the judge and the view cannot drift apart silently."""
    from scrooner_pipeline.certification import display_cert as dc

    q = "(case c.grain when 'I' then 0 when 'Q' then 1 else 4 end)"
    face = dc.FACE_FILING_SQL.format(
        d="c.period_end",
        q=q,
        inst="array['Assets', 'LiabilitiesAndStockholdersEquity']",
        flow="array['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'NetIncomeLoss', 'ProfitLoss', 'NetCashProvidedByUsedInOperatingActivities']",
    )
    assert face in _sql("0156")
    assert (
        "iprx = base.iprx" not in _sql("0152").split("dimensioned keys: unchanged")[0]
    )


def test_a_missing_part_rebuilds_the_total_by_identity_in_the_view_and_the_judge(db139):
    """GILD opex FY2020 (3 parts). The later 10-K prints only two of them (a retagged line) plus gross profit and operating income."""
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = next(x for x in cert.cells if x.data_point == "operating_expenses" and x.display == "SHOWN_VALUE" and x.period_end.year == 2020)
    dl.load(db, cert, apply=True)
    acc = "0000000000-27-000040"
    _later(db, cert, acc, "2027-02-01", _y(cell, 1))
    _anchor(db, cert, tags, acc, cell)
    for t, _ in cell.restate_keys[:-1]:
        _val(db, cert, tags, acc, t, cell.period_end, 4, 1000000)
    _val(db, cert, tags, acc, "GrossProfit", cell.period_end, 4, cell.shown_value + 5 * 10**9)
    _val(db, cert, tags, acc, "OperatingIncomeLoss", cell.period_end, 4, 5 * 10**9)
    # the base filing (the shown copy's own) reproduces the shown total by the same identity: self-calibration
    _val(db, cert, tags, cell.accession, "GrossProfit", cell.period_end, 4, cell.shown_value + 5 * 10**9)
    _val(db, cert, tags, cell.accession, "OperatingIncomeLoss", cell.period_end, 4, 5 * 10**9)
    assert _st(db, cell) == "valid" and _py_fails(db, cell) == []  # gross profit - operating income = the shown total
    db.execute("update fsn.value set value = value + 20000000 where tag_id = %s and filing_id = (select id from fsn.filing where accession = %s)", (tags["OperatingIncomeLoss"], acc))
    db.commit()
    assert _st(db, cell) == "stale_restated" and len(_py_fails(db, cell)) == 1
    # the identity does NOT reproduce the shown value on the base filing (it also carries other items there): not used, REVIEW only
    db.execute("update fsn.value set value = value + 7000000 where tag_id = %s and filing_id = (select id from fsn.filing where accession = %s)", (tags["OperatingIncomeLoss"], cell.accession))
    db.commit()
    assert _st(db, cell) == "valid"
    assert _py_fails(db, cell) == []


# --- autoload: in-transaction registry_check (rollback) and the withdrawal exception-row write ---------------------------
_REG_HEAD = "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n"


def _registry(tmp_path, cert, verdict, sha=None):
    p = tmp_path / "registry.csv"
    p.write_text(_REG_HEAD + f"{cert.ticker},2026-11-30,{verdict},{sha or cert.sample_hash},s,199,0,0.01,Ritwik (cloud)\n")
    return p


def _ticker_col(db, cert):
    db.execute("alter table core.company add column primary_ticker text")
    db.execute("update core.company set primary_ticker = %s where id = %s", (cert.ticker, cert.company_id))
    db.commit()


def _rows(db, cert):
    return db.execute("select count(*) from analytics.display_cell_certificate where company_id = %s", (cert.company_id,)).fetchone()[0]


def test_registry_mismatch_rolls_the_whole_ticker_back(db, tmp_path):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    reg = _registry(tmp_path, cert, "FAIL")  # latest registry row is not a PASS on this hash
    with pytest.raises(RuntimeError, match="rolled back"):
        dl.load(db, cert, apply=True, verify=dl.make_verify(cert, reg))
    assert _rows(db, cert) == 0  # nothing of the ticker survived


def test_registry_match_commits_the_load(db, tmp_path):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    reg = _registry(tmp_path, cert, "PASS")
    assert dl.load(db, cert, apply=True, verify=dl.make_verify(cert, reg)) == 506
    assert _rows(db, cert) == 506


def test_withdrawal_opens_an_exception_row_idempotently(db, isolated_database_url, tmp_path):
    from scrooner_pipeline.certification import registry_check as rc

    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    dl.load(db, cert, apply=True)
    db.execute("create schema if not exists ops")
    db.execute(_sql("0135").replace("create schema if not exists ops;", ""))
    db.commit()
    reg = _registry(tmp_path, cert, "FAIL")  # DB-valid certificate, latest row FAIL: a withdrawal
    args = ["--registry", str(reg), "--db-url", isolated_database_url, "--open-exceptions"]
    assert rc.main(args) == 1  # fails loudly, and does not withdraw
    assert rc.main(args) == 1
    q = db.execute("select kind, owner_lane, ticker, root_cause_family, closed_at from ops.exception_queue").fetchall()
    assert q == [("CENSUS_FAIL", "approver", cert.ticker, "cert_withdrawal:NOT_PASS", None)]
    assert _statuses(db) == {"valid": 506}  # never auto-withdrawn


# --- drift: a certified cell whose live display state no longer matches (LRCX shares OPEN 2026-11-29) -------------------
def _drifted(db, tmp_path, isolated_database_url, **set_clause):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    dl.load(db, cert, apply=True)
    cells = [c for c in cert.cells if c.display == "SHOWN_VALUE"][:3]
    for c in cells:
        sets = ", ".join(f"{k} = %s" for k in set_clause)
        db.execute(
            f"update analytics.cell_display_state set {sets} where company_id = %s and data_point = %s "
            "and period_end = %s and grain = %s",
            (*set_clause.values(), cert.company_id, c.data_point, c.period_end, c.grain),
        )
    db.commit()
    return cert, cells


def test_stale_display_cells_are_reported_and_queued(db, isolated_database_url, tmp_path):
    from scrooner_pipeline.certification import registry_check as rc

    cert, cells = _drifted(db, tmp_path, isolated_database_url, display="OPEN")
    db.execute("create schema if not exists ops")
    db.execute(_sql("0135").replace("create schema if not exists ops;", ""))
    db.commit()
    reg = _registry(tmp_path, cert, "PASS")  # registry and hash agree: the only finding is the drift
    assert [m[:2] for m in rc.check(db, reg)] == [(cert.ticker, "STALE_CELLS")]
    args = ["--registry", str(reg), "--db-url", isolated_database_url, "--open-exceptions"]
    assert rc.main(args) == 1
    q = db.execute("select kind, owner_lane, root_cause_family, cells_affected from ops.exception_queue").fetchall()
    assert q == [("CENSUS_FAIL", "approver", "cert_stale:stale_display", 3)]


def test_stale_accession_cells_are_reported(db, isolated_database_url, tmp_path):
    from scrooner_pipeline.certification import registry_check as rc

    cert, _ = _drifted(db, tmp_path, isolated_database_url, evidence_accession="0000000000-99-999999")
    mm = rc.check(db, _registry(tmp_path, cert, "PASS"))
    assert len(mm) == 1 and mm[0][1] == "STALE_CELLS" and mm[0][2].startswith("stale_accession: 3 cell(s)")


def test_no_drift_is_clean(db, tmp_path):
    from scrooner_pipeline.certification import registry_check as rc

    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    _ticker_col(db, cert)
    dl.load(db, cert, apply=True)
    assert rc.check(db, _registry(tmp_path, cert, "PASS")) == []


def test_migration_0141_invalidates_stale_display_and_accession(db, isolated_database_url, tmp_path):
    cert, _ = _drifted(db, tmp_path, isolated_database_url, display="OPEN")
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 0  # 0134: not stamped
    db.execute(_sql("0141"))
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 3
    assert db.execute(
        "select invalidated_reason, count(*) from analytics.display_cell_certificate where invalidated_at is not null group by 1"
    ).fetchall() == [("display", 3)]


def test_light_stale_query_equals_the_status_view(db, isolated_database_url, tmp_path):
    """registry_check reads the two display branches directly (the view is minutes slow); they must agree with the view."""
    from scrooner_pipeline.certification import registry_check as rc

    cert, cells = _drifted(db, tmp_path, isolated_database_url, display="OPEN")
    _, c2 = (None, [c for c in cert.cells if c.display == "SHOWN_VALUE"][3:5])
    for c in c2:
        db.execute(
            "update analytics.cell_display_state set evidence_accession = '0000000000-99-999999' where company_id = %s "
            "and data_point = %s and period_end = %s and grain = %s",
            (cert.company_id, c.data_point, c.period_end, c.grain),
        )
    db.commit()
    view = db.execute(
        "select status, count(*) from analytics.display_cell_certificate_status where status in ('stale_display','stale_accession') "
        "and invalidated_at is null group by 1"
    ).fetchall()
    light = {}
    for t, st, dp, h, n, lo, hi in rc.read_stale(db):
        light[st] = light.get(st, 0) + n
    assert dict(view) == light and light == {"stale_display": 3, "stale_accession": 2}


# --- a certified value that is no longer the served value, same accession (Ritwik condition 2026-12-24, MA other income) ---
def test_stale_value_cells_are_reported(db, isolated_database_url, tmp_path):
    from scrooner_pipeline.certification import registry_check as rc

    cert, _ = _drifted(db, tmp_path, isolated_database_url, value=123456789)
    mm = rc.check(db, _registry(tmp_path, cert, "PASS"))
    assert len(mm) == 1 and mm[0][1] == "STALE_CELLS" and mm[0][2].startswith("stale_value: 3 cell(s)"), mm


def test_migration_0146_invalidates_a_changed_value_with_the_same_accession(db, isolated_database_url, tmp_path):
    cert, _ = _drifted(db, tmp_path, isolated_database_url, value=123456789)
    db.execute(_sql("0141"))
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 0  # 0141: not stamped
    db.execute(_sql("0146"))
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 3
    assert db.execute(
        "select invalidated_reason, count(*) from analytics.display_cell_certificate where invalidated_at is not null group by 1"
    ).fetchall() == [("value", 3)]
    assert db.execute("select analytics.invalidate_display_cell_certificates(%s)", (cert.company_id,)).fetchone()[0] == 0  # idempotent


def _regression_root(tmp_path, ticker, sha, day="2026-12-21"):
    """A repo root with a PASS registry row for `sha` and a later re-check regression entry for it."""
    a = tmp_path / "data-team/strategy/approvals"
    (a / "regressions").mkdir(parents=True)
    (a / "registry.csv").write_text(
        "ticker,date,verdict,coverage_sha256\n" + f"{ticker},2026-11-22,PASS,{sha}\n"
    )
    (a / "regressions" / f"{ticker}-{day}.md").write_text(
        f"# Certified regression: {ticker}, {day}\n\n- certified coverage sha256: `{sha}`\n"
    )
    return tmp_path


def test_a_regression_withdraws_the_certificate_and_queues_it_and_it_is_not_reloaded(db, tmp_path):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    db.execute("alter table core.company add column primary_ticker text")
    db.execute("update core.company set primary_ticker = 'GILD'")
    db.execute("create schema if not exists ops")
    db.execute(_sql("0135"))
    db.commit()
    dl.load(db, cert, apply=True)
    root = _regression_root(tmp_path, "GILD", cert.sample_hash)

    assert rc.withdraw_certificates(db, ["GILD"], False, root) == {"GILD": 506}  # dry run writes nothing
    assert _statuses(db) == {"valid": 506}
    assert db.execute("select count(*) from ops.exception_queue").fetchone()[0] == 0
    db.rollback()

    assert rc.withdraw_certificates(db, ["GILD"], True, root) == {"GILD": 506}
    assert _statuses(db) == {"invalidated": 506}
    assert db.execute("select state from analytics.company_certification_derived").fetchone()[0] == "stale"
    q = db.execute("select idempotency_key, kind, owner_lane, ticker, closed_at from ops.exception_queue").fetchall()
    assert q == [(f"CERT_WITHDRAWAL|GILD|RECHECK_REGRESSION|{cert.sample_hash}", "CENSUS_FAIL", "approver", "GILD", None)]
    db.rollback()
    assert rc.withdraw_certificates(db, ["GILD"], True, root) == {"GILD": 0}  # idempotent

    # the registry still says PASS: neither the autoload nor a hand load brings the certificate back
    reg = registry_check.read_registry(root / "data-team/strategy/approvals/registry.csv")
    withdrawn = registry_check.read_withdrawn(db)
    assert certificate_autoload.select(reg, registry_check.read_db(db), [], withdrawn=withdrawn) == []
    mm = registry_check.check(db, root / "data-team/strategy/approvals/registry.csv", with_stale=False)
    assert [(t, k) for t, k, _d in mm] == [("GILD", "WITHDRAWN")]
    with pytest.raises(RuntimeError, match="rolled back"):
        dl.load(db, cert, True, dl.make_verify(cert, root / "data-team/strategy/approvals/registry.csv"))


def test_a_changed_cell_withdraws_exactly_one_certificate_and_leaves_the_company_partial(db, tmp_path):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    db.execute("alter table core.company add column primary_ticker text")
    db.execute("update core.company set primary_ticker = 'GILD'")
    db.execute("create schema if not exists ops")
    db.execute(_sql("0135"))
    db.commit()
    dl.load(db, cert, apply=True)
    co = db.execute("select id from core.company").fetchone()[0]

    def state():
        # the one rule of the report headline and the certified guard
        return cert_state.certificate_states(db, {co: cert.sample_hash})[co]

    assert state().state == "certified"
    x = _cell(cert, "total_assets")
    root = _regression_root(tmp_path, "GILD", cert.sample_hash)
    f = next((root / "data-team/strategy/approvals/regressions").glob("*.md"))
    f.write_text(
        f.read_text() + "- withdrawal scope: `cells`\n- withdrawal reason: `cells_changed` (1)\n"
        f"- withdraw cell: `{x.data_point}|{x.period_end}|{x.grain}`\n"
    )
    assert rc.withdraw_certificates(db, ["GILD"], False, root) == {"GILD": 1}
    assert _statuses(db) == {"valid": 506}
    db.rollback()
    assert rc.withdraw_certificates(db, ["GILD"], True, root) == {"GILD": 1}
    assert _statuses(db) == {"valid": 505, "invalidated": 1}
    assert db.execute(
        "select data_point, period_end, grain, invalidated_reason from analytics.display_cell_certificate "
        "where invalidated_at is not null"
    ).fetchall() == [(x.data_point, x.period_end, x.grain, "recheck_regression")]
    assert db.execute("select idempotency_key, cells_affected from ops.exception_queue").fetchall() == [
        (f"CERT_WITHDRAWAL|GILD|cells_changed|{cert.sample_hash}", 1)
    ]
    # partly certified: not certified, and the old PASS row neither reloads the cell nor reports a mismatch
    after = state()
    assert after.state == "partial"
    assert (x.data_point, str(x.fiscal_year)) not in after.held and after.held
    reg = root / "data-team/strategy/approvals/registry.csv"
    assert registry_check.check(db, reg, with_stale=False) == []
    db.rollback()


def test_a_regression_of_uncovered_cells_only_queues_and_withdraws_nothing(db, tmp_path):
    cert = dl.parse(GILD, ROOT)
    _seed(db, cert)
    db.execute("alter table core.company add column primary_ticker text")
    db.execute("update core.company set primary_ticker = 'GILD'")
    db.execute("create schema if not exists ops")
    db.execute(_sql("0135"))
    db.commit()
    dl.load(db, cert, apply=True)
    root = _regression_root(tmp_path, "GILD", cert.sample_hash)
    f = next((root / "data-team/strategy/approvals/regressions").glob("*.md"))
    f.write_text(
        f.read_text() + "- withdrawal scope: `none`\n- withdrawal reason: `uncovered_cells` (1)\n"
        "- uncovered cell: `revenue|2026-12-31|FY`\n"
    )
    assert rc.withdraw_certificates(db, ["GILD"], True, root) == {"GILD": 0}
    assert _statuses(db) == {"valid": 506}
    assert db.execute("select idempotency_key from ops.exception_queue").fetchall() == [
        (f"CERT_WITHDRAWAL|GILD|uncovered_cells|{cert.sample_hash}",)
    ]


def test_withdrawal_needs_a_standing_regression(tmp_path):
    with pytest.raises(ValueError, match="no standing regression"):
        rc.withdraw_certificates(None, ["GILD"], True, tmp_path)


@pytest.mark.parametrize(("preparer", "refused"), [("Ritwik (agent)", True), (" ritwik ", True), ("cohort-cert preparer (agent)", False)])
def test_refuses_an_approver_who_is_the_preparer_of_the_request(tmp_path, preparer, refused):
    def request(d, cov):
        reqs = tmp_path / "data-team/strategy/approvals/requests"
        reqs.mkdir(parents=True)
        (reqs / "GILD-request-2026-11-16.md").write_text(
            f"- sha256: `{d['coverage_sha256']}`\n- preparer: `{preparer}`\n"
        )

    p, root = _tamper(tmp_path, request)  # the certificate's approver is "Ritwik (cloud), approver" or "Ritwik (cloud)"
    if refused:
        with pytest.raises(ValueError, match="is the preparer"):
            dl.parse(p, root)
    else:
        assert dl.parse(p, root).ticker == "GILD"


# ---- quarter cells (0152) ---------------------------------------------------------------------------------------------
def _with_quarter_cell(db):
    """GILD plus one printed quarter cell: the revenue of the quarter ending at a certified year end."""
    import dataclasses

    cert = dl.parse(GILD, ROOT)
    fy = _cell(cert, "revenue")
    q = dataclasses.replace(
        fy, grain="Q", shown_value=Decimal(250), evidence="sampled", result="SAMPLED", restate_keys=(fy.restate_keys[0],),
        restate_signs=(),
    )
    cert = dataclasses.replace(cert, cells=(*cert.cells, q))
    db.execute(_sql("0144"))
    tags = _seed(db, cert)
    _val(db, cert, tags, q.accession, q.restate_keys[0][0], q.period_end, 1, 250)
    _val(db, cert, tags, q.accession, q.restate_keys[0][0], q.period_end, 4, fy.shown_value, iprx=1)
    return cert, q, tags


def test_quarter_cells_are_left_out_with_a_reason_until_0152(db, capsys):
    cert, _q, _tags = _with_quarter_cell(db)
    db.execute(_sql("0139"))
    db.commit()
    assert not dl.quarter_grain_allowed(db)
    assert dl.load(db, cert, apply=True) == len(cert.cells) - 1
    assert "1 quarter cells (grain Q) not loaded" in capsys.readouterr().out
    assert db.execute("select count(*) from analytics.display_cell_certificate where grain = 'Q'").fetchone()[0] == 0


def test_0152_certifies_a_quarter_and_restates_it_on_its_own_duration(db):
    cert, q, tags = _with_quarter_cell(db)
    db.execute(_sql("0139"))
    db.execute(_sql("0152"))
    db.execute(_sql("0152"))  # idempotent
    db.commit()
    assert dl.load(db, cert, apply=True) == len(cert.cells)
    tag = q.restate_keys[0][0]
    # a later 10-K prints another full-year figure at that date: the year, not the quarter, was restated
    _later(db, cert, "0000000000-27-000001", "2027-02-01", q.period_end)
    _val(db, cert, tags, "0000000000-27-000001", "Revenues", q.period_end, 4, 1)
    _val(db, cert, tags, "0000000000-27-000001", tag, q.period_end, 4, 999999)
    assert _st(db, q) == "valid"
    # the next year's 10-Q comparative column prints another figure for the quarter itself
    _later(db, cert, "0000000000-27-000002", "2027-05-01", _y(q, 1), form="10-Q")
    _val(db, cert, tags, "0000000000-27-000002", "Revenues", q.period_end, 1, 1)
    if tag != "Revenues":
        _val(db, cert, tags, "0000000000-27-000002", tag, q.period_end, 1, 400)
    else:
        db.execute("update fsn.value set value = 400 where tag_id = %s and qtrs = 1 and filing_id = "
                   "(select id from fsn.filing where accession = '0000000000-27-000002')", (tags[tag],))
        db.commit()
    assert _st(db, q) == "stale_restated"


def test_the_checkers_own_read_returns_quarter_facts_and_the_prior_year_to_date(db):
    from datetime import date

    from scrooner_pipeline.certification import draw_check as dck

    acc = "0000000000-27-000009"
    db.execute("insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted) values (%s, 1, 'x', '10-Q', 's', '2025-01-01')", (acc,))
    db.execute("insert into fsn.tag (id, tag, version) overriding system value values (900, 'Revenues', 'v')")
    for ddate, qtrs in ((date(2024, 12, 31), 1), (date(2024, 9, 30), 3), (date(2023, 9, 30), 3)):
        db.execute(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) "
            "select id, 1, 900, %s, %s, 'USD', 0, 1 from fsn.filing where accession = %s",
            (ddate, qtrs, acc),
        )
    facts, _lines = dck.sql_filing_facts(lambda sql, p: db.execute(sql, p).fetchall(), [acc], ["2024-12-31"])
    assert sorted((f.ddate, f.qtrs) for f in facts) == [("2024-09-30", 3), ("2024-12-31", 1)]


# ---- 0157: the view takes the judge's two sum rules, X256 (unprinted duplicate) and X259 (same line) ------------------------
OTHER, IE, II = "OtherNonoperatingIncomeExpense", "InterestExpense", "InvestmentIncomeInterest"
BAND, GL, NONOP = "NonoperatingIncomeExpense", "GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense"
FACE_CALC = {OTHER: ((IE, -1), (II, 1), ("GainLossOnSaleOfInvestments", 1))}  # BIIB FY2015 10-K: the whole total
NARROW_CALC = {BAND: ((IE, -1), (II, 1), (OTHER, 1))}  # BIIB FY2017 10-K: 'other' is one leaf under the total


def _calc(c, tags, acc, links):
    fid = c.execute("select id from fsn.filing where accession = %s", (acc,)).fetchone()[0]
    arc = 0
    for parent, kids in links.items():
        for child, weight in kids:
            for t in (parent, child):
                if t not in tags:
                    tags[t] = c.execute("insert into fsn.tag (tag, version) values (%s, 'v') returning id", (t,)).fetchone()[0]
            arc += 1
            c.execute("insert into fsn.calc_arc values (%s, 1, %s, %s, %s, %s)", (fid, arc, tags[parent], tags[child], weight))
    c.commit()


def _sum_cell(db, parts, shown, base_calc=None, base_printed=None):
    """GILD's revenue cell served as a sum: parts = {element: (value in the cell's own filing, sign)}."""
    cert = dl.parse(GILD, ROOT)
    fy = _cell(cert, "revenue")
    cell = dataclasses.replace(
        fy, shown_value=Decimal(shown), restate_keys=tuple((t, "") for t in parts), restate_signs=tuple(s for _, s in parts.values())
    )
    cert = dataclasses.replace(cert, cells=tuple(cell if x is fy else x for x in cert.cells))
    db.execute(_sql("0139"))
    db.execute(_sql("0152"))
    tags = _seed(db, cert)
    dl.load(db, cert, apply=True)
    for t, (v, _) in parts.items():
        _val(db, cert, tags, cell.accession, t, cell.period_end, 4, v)
    _lines(db, tags, cell.accession, base_printed or tuple(parts))
    _calc(db, tags, cell.accession, base_calc or {})
    return cert, cell, tags


def _lines(c, tags, acc, names):
    fid = c.execute("select id from fsn.filing where accession = %s", (acc,)).fetchone()[0]
    for n, t in enumerate(names, 1):
        c.execute("insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s, 2, %s, 'IS', %s)", (fid, n, tags[t]))
    c.commit()


def _face_filing(c, cert, cell, tags, acc, accepted, values, printed, calc):
    _later(c, cert, acc, accepted, _y(cell, 1))
    _anchor(c, cert, tags, acc, cell)
    for t, v in values.items():
        _val(c, cert, tags, acc, t, cell.period_end, 4, v)
    _lines(c, tags, acc, printed)
    _calc(c, tags, acc, calc)


def _both(c, cell):
    """(the view's verdict, the judge's) on the new view text."""
    c.execute(_sql("0157"))
    c.commit()
    return _st(c, cell), ["FAIL" for _ in _py_fails(c, cell)]


@pytest.mark.parametrize(
    "gl_later,expected",
    [
        ("-8368000000", ("valid", [])),  # WMT: the unprinted element repeats the printed amount
        ("-100000000", ("stale_restated", ["FAIL"])),  # another amount is a real addend: still a restatement
    ],
)
def test_0157_x256_an_unprinted_duplicate_is_not_an_addend_in_the_view(db, gl_later, expected):
    cert, cell, tags = _sum_cell(db, {GL: (0, 1), NONOP: (-8368000000, 1)}, -8368000000)
    acc = "0000000000-27-000040"
    _face_filing(db, cert, cell, tags, acc, "2027-02-01", {GL: gl_later, NONOP: -8368000000}, (NONOP,), {})
    assert _both(db, cell) == expected


BIIB_BASE = {OTHER: (-123700000, 1), IE: (95500000, 1), II: (22100000, -1)}
BIIB_LATER = {OTHER: -13800000, IE: 95500000, II: 22100000}


@pytest.mark.parametrize(
    "later_calc,expected",
    [
        (NARROW_CALC, ("valid", [])),  # BIIB: 'other' is another line there, the claim stands
        (FACE_CALC, ("stale_restated", ["FAIL"])),  # the same components with another value restate
    ],
)
def test_0157_x259_only_the_same_line_restates_in_the_view(db, later_calc, expected):
    cert, cell, tags = _sum_cell(db, BIIB_BASE, -50300000, base_calc=FACE_CALC)
    _face_filing(db, cert, cell, tags, "0000000000-27-000041", "2027-02-01", BIIB_LATER, tuple(BIIB_LATER), later_calc)
    assert _both(db, cell) == expected


def test_0157_a_filing_printing_another_line_is_passed_over_for_the_next_one(db):
    cert, cell, tags = _sum_cell(db, BIIB_BASE, -50300000, base_calc=FACE_CALC)
    restated = {**BIIB_LATER, OTHER: -130000000}  # same components, another value
    _face_filing(db, cert, cell, tags, "0000000000-27-000042", "2027-01-01", restated, tuple(restated), FACE_CALC)
    _face_filing(db, cert, cell, tags, "0000000000-27-000043", "2027-02-01", BIIB_LATER, tuple(BIIB_LATER), NARROW_CALC)
    assert _both(db, cell) == ("stale_restated", ["FAIL"])
