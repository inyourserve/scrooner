"""onboarding/no_filing rule (b) (2026-12-27): a predecessor window is no ground for "no filing" for a period whose
predecessor reports are stored. BlackRock and ExxonMobil Holdings shapes, a part-loaded predecessor, an unloaded one;
and the docmap load that takes the bounded `CIK:YYYY-MM-DD` form."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.mapper import docmap_loader as dl
from scrooner_pipeline.mapper import era_predictor as ep
from scrooner_pipeline.onboarding import no_filing
from tests.unit.test_era_predictor import CSV, MD, snap, write_preds

XOM, XOM_OLD = "0002115436", "0000034088"
BLK, BLK_OLD = "0002012383", "0001364742"
PART, PART_OLD = "0000000041", "0000000042"
BARE, BARE_OLD = "0000000051", "0000000052"


def _company(conn, cik, old, window_to, predecessor_filings=()) -> int:
    cid = conn.execute(
        "insert into core.company (cik, company_name) values (%s, %s) returning id",
        (cik, f"CO {cik}"),
    ).fetchone()[0]
    conn.execute(
        "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, valid_to, reason) "
        "values (%s, %s, 'predecessor', 'p', '2009-01-01', %s, 't')",
        (cid, old, window_to),
    )
    # the successor's own first 10-Q: no 10-K of its own
    conn.execute(
        "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report, is_amendment) "
        "values (%s, %s, '10-Q', '2026-08-01', '2026-06-30', false)",
        (cid, f"{cik}-own"),
    )
    for n, (form, period) in enumerate(predecessor_filings):
        conn.execute(
            "insert into fsn.filing (accession, company_id, cik, form, period, fsn_set) values (%s, %s, %s, %s, %s, 't')",
            (f"{old}-{n}", cid, old, form, period),
        )
    return cid


@pytest.mark.integration
def test_rule_b_does_not_apply_where_predecessor_reports_are_loaded(
    isolated_database_url, monkeypatch, capsys
):
    with psycopg.connect(isolated_database_url) as conn:
        ids = [
            _company(
                conn,
                XOM,
                XOM_OLD,
                date(2026, 3, 31),
                [("10-Q", date(2019, 9, 30)), ("10-K", date(2012, 12, 31))],
            ),
            _company(
                conn, BLK, BLK_OLD, date(2024, 6, 30), [("10-Q", date(2011, 9, 30))]
            ),
            _company(
                conn,
                PART,
                PART_OLD,
                date(2025, 6, 30),
                # the 8-K and the report outside the window load nothing
                [
                    ("10-K", date(2021, 12, 31)),
                    ("8-K", date(2012, 1, 31)),
                    ("10-K", date(2008, 12, 31)),
                ],
            ),
            _company(conn, BARE, BARE_OLD, date(2025, 6, 30)),
        ]
        # a report under the company's own CIK is not a loaded predecessor report
        conn.execute(
            "insert into fsn.filing (accession, company_id, cik, form, period, fsn_set) values ('own', %s, %s, '10-Q', '2012-03-31', 't')",
            (ids[-1], BARE),
        )
        conn.commit()
        rows = no_filing.load_rows(conn, ids)
    assert no_filing.no_filing_ciks(rows) == [f"{PART}:2019-12-28", BARE]
    monkeypatch.setenv("SCROONER_DATABASE_URL", isolated_database_url)
    assert no_filing.main(["--company-ids", ",".join(map(str, ids))]) == 0
    assert capsys.readouterr().out.strip() == f"{PART}:2019-12-28,{BARE}"


@pytest.mark.unit
def test_parse_no_filing():
    assert dl.parse_no_filing({"77", "0000000041:2019-12-28"}) == {
        "0000000077": None,
        "0000000041": date(2019, 12, 28),
    }


@pytest.mark.integration
def test_a_bounded_reason_leaves_later_years_to_the_predictor(
    isolated_database_url, tmp_path: Path
):
    (tmp_path / "ZZE-docmap-2026-11-12.csv").write_text(CSV)
    (tmp_path / "ZZE-docmap-2026-11-12.md").write_text(MD)
    paths = sorted(tmp_path.glob("*-docmap-*.csv"))
    eras = tmp_path / "eras"
    write_preds(eras)
    with psycopg.connect(isolated_database_url) as conn:
        cid = conn.execute(
            "insert into core.company (cik, company_name, primary_ticker) values ('0000000077', 'Z', 'ZZE') returning id"
        ).fetchone()[0]
        conn.commit()

        def reasons():
            return [r for r in snap(conn, cid) if r[5] == ep.NO_FILING_REASON]

        stats = dl.load(
            conn,
            paths,
            apply=True,
            predictor_eras=eras,
            no_filing_ciks={"77:2022-01-01"},
        )
        assert stats["blocked"] == {}
        assert {(r[2], r[3]) for r in reasons()} == {("2015-01-01", "2021-12-31")}
        later = [r for r in snap(conn, cid) if r[0] == ep.PREDICTOR_BY]
        assert later and min(r[2] for r in later) == "2022-01-01"
        # loaded from before the template window: the company is not listed and the old reason rows go
        dl.load(conn, paths, apply=True, predictor_eras=eras)
        assert reasons() == []
