"""RESTATE_PRINTS_SQL finds the face-column filings once per (base filing, date, duration), not once per tag key.

2026-12-05 canary: the per-tag form (`join fsn.filing lf on lf.id = bf.id or (<face test>)`) took 161s on LLY's 459 keys
(38 distinct periods) against the 15s statement_timeout, so the verifier self-check errored for all 10 canaries and LLY
and MA at 0 OPEN stayed NOT_GATE_READY. The rewrite returns the same rows (the old text is kept here as the oracle) in
about 2s. The later-value lateral then reads by tag id (2026-12-06: PFE 17.1s -> 2.2s, SCHW 18.2s -> 2.4s, TMO
17.8s -> 2.8s). Real SQL (CI: Postgres 16)."""

from __future__ import annotations

import re

import psycopg
import pytest
from scrooner_pipeline.certification import display_cert as dc

# The pre-2026-12-06 query, verbatim: the oracle the rewrite must match row for row.
OLD_RESTATE_PRINTS_SQL = (
    """
select k.acc, k.tag, k.ddate::text, k.qtrs, lf.accession, lf.accepted, lv.value, lv.dcml
from unnest(%(acc)s::text[], %(tag)s::text[], %(ddate)s::date[], %(qtrs)s::int[]) as k(acc, tag, ddate, qtrs)
join fsn.filing bf on bf.accession = k.acc
join fsn.filing lf on lf.id = bf.id or (lf.company_id = bf.company_id and lf.accepted > bf.accepted and """
    + dc.FACE_FILING_SQL.format(
        d="k.ddate", q="k.qtrs", inst="%(inst)s::text[]", flow="%(flow)s::text[]"
    )
    + """)
left join lateral (
    select later.value, later.dcml
    from fsn.tag lt join fsn.value later on later.filing_id = lf.id and later.tag_id = lt.id and later.ddate = k.ddate
                                        and later.qtrs = k.qtrs and later.dim_id = 0 and coalesce(later.coreg, '') = ''
                                        and later.value is not null
    where lt.tag = k.tag
    order by later.dcml desc nulls last, later.iprx
    limit 1
) lv on true
"""
)


def test_face_test_runs_per_distinct_period_not_per_tag_key():
    """The face-filing template is applied inside the CTE over distinct periods (p), which carries no tag."""
    sql = dc.RESTATE_PRINTS_SQL
    face = dc.FACE_FILING_SQL.format(
        d="k.ddate", q="k.qtrs", inst="%(inst)s::text[]", flow="%(flow)s::text[]"
    )
    assert sql.count(face) == 1
    head = sql[: sql.index(face)]
    # the face join's left side is the distinct-period CTE, and no `or` join can defeat the filing index
    assert re.search(
        r"from p as k join fsn\.filing bf on bf\.id = k\.bf_id\s+join fsn\.filing lf on lf\.company_id = bf\.company_id",
        head,
    )
    assert "select distinct k.acc, k.ddate, k.qtrs" in head
    assert "lf.id = bf.id or" not in sql
    # the later value is read by (filing_id, tag_id, ddate, qtrs) on the value key index: tag ids resolved once per key.
    # Joining fsn.tag by name inside the lateral scanned every value of the filing at that date (PFE/SCHW/TMO 17-19s
    # against the 15s timeout, display-certify run 47562389254); by tag id: about 2s.
    assert "later.tag_id = any(k.tag_ids)" in sql
    assert "array(select t.id from fsn.tag t where t.tag = u.tag) as tag_ids" in sql
    assert "lt.tag = k.tag" not in sql


class Fsn:
    def __init__(self, conn):
        self.conn = conn
        self.cid = conn.execute(
            "insert into core.company (cik, company_name) values ('0000000777','T') returning id"
        ).fetchone()[0]

    def tag(self, t):
        return self.conn.execute(
            "insert into fsn.tag (tag, version, custom) values (%s,'us-gaap/2024',false) "
            "on conflict (tag, version) do update set tag=excluded.tag returning id",
            (t,),
        ).fetchone()[0]

    def filing(self, acc, form, period, accepted, values):
        """values: [(tag, ddate, qtrs, value, dcml)]"""
        fid = self.conn.execute(
            "insert into fsn.filing (accession, cik, form, fsn_set, company_id, period, filed, accepted) "
            "values (%s,'0000000777',%s,'t',%s,%s,%s,%s) returning id",
            (acc, form, self.cid, period, accepted[:10], accepted + " 10:00+00"),
        ).fetchone()[0]
        for tag, ddate, qtrs, value, dcml in values:
            self.conn.execute(
                "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, coreg, value, dcml) "
                "values (%s,%s,%s,%s,%s,'USD',0,0,'',%s,%s)",
                (fid, self.cid, self.tag(tag), ddate, qtrs, value, dcml),
            )


def _keys(rows):
    return sorted((r[0], r[1], r[2], int(r[3]), r[4], str(r[6])) for r in rows)


@pytest.mark.integration
def test_rewrite_returns_the_old_rows_for_base_face_and_non_face_filings(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        f = Fsn(conn)
        fy23 = "2023-12-31"
        f.filing(
            "B23",
            "10-K",
            fy23,
            "2024-02-20",
            [
                ("Revenues", fy23, 4, 100, 0),
                ("ResearchAndDevelopmentExpense", fy23, 4, 10, 0),
                ("Assets", fy23, 0, 900, 0),
                ("Cash", fy23, 0, 50, 0),
            ],
        )
        # a later 10-K prints FY2023 as a face column (anchor + window): restated R&D 10 -> 12, Cash 50 -> 55
        f.filing(
            "L24",
            "10-K",
            "2024-12-31",
            "2025-02-20",
            [
                ("Revenues", fy23, 4, 100, 0),
                ("ResearchAndDevelopmentExpense", fy23, 4, 12, 0),
                ("Assets", fy23, 0, 900, 0),
                ("Cash", fy23, 0, 55, 0),
            ],
        )
        # a 10-Q never prints a whole-year flow as a face column; its instant at the prior FYE needs fye (unset): no row
        f.filing(
            "Q25",
            "10-Q",
            "2025-03-31",
            "2025-05-01",
            [
                ("Revenues", fy23, 4, 100, 0),
                ("ResearchAndDevelopmentExpense", fy23, 4, 99, 0),
            ],
        )
        # three years later: outside the 10-K face window although the anchor is there (selected-data table)
        f.filing(
            "L27",
            "10-K",
            "2027-12-31",
            "2028-02-20",
            [
                ("Revenues", fy23, 4, 100, 0),
                ("ResearchAndDevelopmentExpense", fy23, 4, 77, 0),
            ],
        )
        # AcquiredIPRD is in no filing: each face filing still returns its row, with a null value
        keys = [
            ("B23", "Revenues", fy23, 4),
            ("B23", "ResearchAndDevelopmentExpense", fy23, 4),
            ("B23", "AcquiredIPRD", fy23, 4),
            ("B23", "Cash", fy23, 0),
        ]
        conn.commit()
        src = dc.SqlFactSource(conn)
        new = src.restate_prints(keys)
        old = src._q(
            OLD_RESTATE_PRINTS_SQL,
            {
                "acc": [k[0] for k in sorted(keys)],
                "tag": [k[1] for k in sorted(keys)],
                "ddate": [k[2] for k in sorted(keys)],
                "qtrs": [k[3] for k in sorted(keys)],
                "inst": list(dc.RESTATE_ANCHORS_INSTANT),
                "flow": list(dc.RESTATE_ANCHORS_FLOW),
            },
        )
        assert _keys(new) == _keys(old)
        assert _keys(new) == [
            ("B23", "AcquiredIPRD", fy23, 4, "B23", "None"),
            ("B23", "AcquiredIPRD", fy23, 4, "L24", "None"),
            ("B23", "Cash", fy23, 0, "B23", "50"),
            ("B23", "Cash", fy23, 0, "L24", "55"),
            ("B23", "ResearchAndDevelopmentExpense", fy23, 4, "B23", "10"),
            ("B23", "ResearchAndDevelopmentExpense", fy23, 4, "L24", "12"),
            ("B23", "Revenues", fy23, 4, "B23", "100"),
            ("B23", "Revenues", fy23, 4, "L24", "100"),
        ]
        # end to end: the restatement judge reads the later face copy (R&D 10 -> 12)
        dec = dc.restate_decisions(
            [
                (
                    "research_and_development",
                    "2023",
                    fy23,
                    4,
                    "B23",
                    [("ResearchAndDevelopmentExpense", "", 1)],
                    dc.Decimal(10),
                )
            ],
            src,
        )
        assert [(d.severity, d.later_acc, d.later) for d in dec] == [
            ("FAIL", "L24", dc.Decimal(12))
        ]


@pytest.mark.integration
def test_a_10qa_accepted_after_a_later_periods_10k_is_no_later_face_print(
    isolated_database_url,
):
    """X233, AIFC: Dec 2016 as recast by the FY2017 10-K stands; the Q3-2017 10-Q/A filed later repeats the old figure."""
    with psycopg.connect(isolated_database_url) as conn:
        f = Fsn(conn)
        d = "2016-12-31"
        f.filing(
            "K16",
            "10-K",
            d,
            "2017-03-31",
            [("Assets", d, 0, 900, 0), ("InventoryNet", d, 0, 16, 0)],
        )
        f.filing(
            "K17",
            "10-K",
            "2017-12-31",
            "2018-06-12",
            [("Assets", d, 0, 900, 0), ("InventoryNet", d, 0, 1, 0)],
        )
        f.filing(
            "Q3",
            "10-Q",
            "2017-09-30",
            "2017-11-14",
            [("Assets", d, 0, 900, 0), ("InventoryNet", d, 0, 16, 0)],
        )
        f.filing(
            "QA",
            "10-Q/A",
            "2017-09-30",
            "2018-11-13",
            [("Assets", d, 0, 900, 0), ("InventoryNet", d, 0, 16, 0)],
        )
        conn.execute(
            "update fsn.filing set fye = '1231' where company_id = %s", (f.cid,)
        )
        conn.commit()
        rows = dc.SqlFactSource(conn).restate_prints([("K16", "InventoryNet", d, 0)])
        # the 10-Q/A takes the Q3 10-Q's place, before the FY2017 10-K, which therefore is the latest print
        assert [r[4] for r in sorted(rows, key=dc._print_order) if r[4] != "K16"] == [
            "Q3",
            "QA",
            "K17",
        ]
