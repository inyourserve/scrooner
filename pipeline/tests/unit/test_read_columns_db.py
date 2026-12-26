"""comparative_guard.read_columns: batched by company, and the per-filing SQL returns the old query's rows.

2026-12-26, coverage export run 51968217822: one statement over 100 companies scanned all of fsn.line and passed the
10 minute statement_timeout. The old text is kept here as the oracle. The DB test needs real SQL (CI: Postgres 16)."""

from __future__ import annotations

import psycopg
import pytest
from scrooner_pipeline.mapper import comparative_guard as cg

# the single-statement query used until 2026-12-26, verbatim
OLD_SQL = """with base as (
             select f.id fid, f.company_id, f.accession, f.form, l.stmt, l.report, v.tag_id, v.ddate, v.qtrs
             from fsn.filing f
             join fsn.line l on l.filing_id = f.id and l.stmt = any(%s) and not l.inpth
             join fsn.value v on v.filing_id = f.id and v.tag_id = l.tag_id and v.dim_id = 0
                              and v.iprx = 0 and v.coreg = '' and v.value is not null
             where f.company_id = any(%s) and f.form = any(%s) and v.qtrs in (0, %s)),
           tot as (select fid, stmt, count(distinct tag_id) n from base group by fid, stmt)
           select b.company_id, b.accession, b.form, b.stmt, b.ddate, b.qtrs, min(b.report),
                  count(distinct b.tag_id), t.n
           from base b join tot t on t.fid = b.fid and t.stmt = b.stmt
           group by b.company_id, b.accession, b.form, b.stmt, b.ddate, b.qtrs, t.n"""


class _Recorder:
    def __init__(self):
        self.batches: list[list[int]] = []

    def execute(self, sql, params):
        self.batches.append(params["ids"])
        return self

    def fetchall(self):
        cid = self.batches[-1][0]
        return [(cid, "a", "10-K", "BS", None, 0, 2, 1, 1)]


def test_one_statement_never_covers_more_than_a_few_companies():
    ids = list(range(1, 101))
    conn = _Recorder()
    out = cg.read_columns(conn, ids + [1, 2])
    assert cg.COLUMN_BATCH <= 5
    assert max(map(len, conn.batches)) <= cg.COLUMN_BATCH
    assert [i for b in conn.batches for i in b] == ids  # all, once
    assert sorted(out) == [b[0] for b in conn.batches]  # every batch's rows kept


def _seed(conn) -> list[int]:
    def one(sql, *p):
        return conn.execute(sql + " returning id", p).fetchone()[0]

    tags = {
        t: one("insert into fsn.tag (tag, version, custom) values (%s,'t',false)", t)
        for t in ("A", "B", "C", "D")
    }
    dim = one("insert into fsn.dim (dimh, segments) values ('0xabc','x')")
    companies = []
    for n in range(cg.COLUMN_BATCH + 2):  # more than one batch
        cik = f"{900 + n:010d}"
        cid = one("insert into core.company (cik, company_name) values (%s,'T')", cik)
        companies.append(cid)
        for k, form in enumerate(("10-K", "10-Q", "8-K")):
            fid = one(
                "insert into fsn.filing (accession, cik, form, fsn_set, company_id) "
                "values (%s,%s,%s,'t',%s)",
                f"{cik}-{k}",
                cik,
                form,
                cid,
            )
            # A printed on two reports of the BS (lowest wins), B parenthetical only, C on a non-face statement
            for line, (tag, stmt, report, inpth) in enumerate(
                [
                    ("A", "BS", 4, False),
                    ("A", "BS", 2, False),
                    ("A", "BS", 1, True),
                    ("B", "BS", 2, True),
                    ("C", "UN", 9, False),
                    ("D", "IS", 3, False),
                    ("A", "CF", 5, False),
                ]
            ):
                conn.execute(
                    "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id) "
                    "values (%s,%s,%s,%s,%s,%s)",
                    (fid, report, line, stmt, inpth, tags[tag]),
                )
            for tag, ddate, qtrs, uom, d, iprx, coreg, value in [
                ("A", "2024-12-31", 0, "USD", 0, 0, "", 1),
                ("A", "2024-12-31", 0, "EUR", 0, 0, "", 1),
                ("A", "2023-12-31", 0, "USD", 0, 0, "", 1),
                ("B", "2024-12-31", 0, "USD", 0, 0, "", 1),
                ("C", "2024-12-31", 0, "USD", 0, 0, "", 1),
                ("D", "2024-12-31", 4, "USD", 0, 0, "", 1),
                ("D", "2024-09-30", 1, "USD", 0, 0, "", 1),
                ("D", "2022-12-31", 4, "USD", dim, 0, "", 1),
                ("D", "2021-12-31", 4, "USD", 0, 1, "", 1),
                ("D", "2020-12-31", 4, "USD", 0, 0, "Sub", 1),
                ("D", "2019-12-31", 4, "USD", 0, 0, "", None),
            ]:
                conn.execute(
                    "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, coreg, "
                    "value) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (fid, cid, tags[tag], ddate, qtrs, uom, d, iprx, coreg, value),
                )
    return companies


@pytest.mark.integration
def test_batched_read_returns_the_old_querys_columns(isolated_database_url):
    forms = ["10-K", "10-Q"]
    with psycopg.connect(isolated_database_url) as conn:
        ids = _seed(conn)
        old = conn.execute(
            OLD_SQL, (list(cg.FACE_STMTS), ids, forms, cg.ANNUAL_QTRS)
        ).fetchall()
        new = cg.read_columns(conn, ids, forms=forms)
    want = sorted(
        (
            (cid, cg.Column(a, f, s, d, int(q), r, int(n), int(t)))
            for cid, a, f, s, d, q, r, n, t in old
        ),
        key=repr,
    )
    got = sorted(((cid, col) for cid, cols in new.items() for col in cols), key=repr)
    assert got == want
    # per filing: BS 2024 and 2023 (A), IS 2024 (D), CF 2024 and 2023 (A)
    assert len(got) == 5 * 2 * len(ids)
    assert {c.report for _, c in got if c.stmt == "BS"} == {2}
