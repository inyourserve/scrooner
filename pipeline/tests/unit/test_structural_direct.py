"""Structural resolver rows served directly (ruling 2026-11-14): the value is read from the stored facts of the
resolver row's own accession and column, the filing is chosen by authority v2, hand fix rows win, and the resolver's
CSV value is only a cross-check. DB-backed (CI: Postgres 16); each assertion is mutation-checked."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import psycopg
import pytest

from scrooner_pipeline.common.authority import FaceIndex
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import structural_direct as sd

CIK = "0000000301"
END = date(2018, 12, 31)
HEAD = "cik,ticker,data_point,period_end,grain,decision,nodes,value,accession,column,calc_check,flags,resolver_version\n"


def _one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def _row(
    acc,
    value,
    tag="InvestmentIncomeNet",
    node=None,
    decision="mapped",
    dp="sd_inc",
    end=END,
    check="calc A: ok",
    tags=None,
    grain="FY",
):
    nodes = (
        tags or f"{tag}={node if node is not None else value} [NOTE] | why: note fact"
    )
    return f'{CIK},TST,{dp},{end},{grain},{decision},"{nodes}",{value},{acc},own,{check},core,r.1\n'


def _csv(tmp_path, *rows, monkeypatch):
    p = tmp_path / "resolver-all110-2026-11-14.csv"
    p.write_text(HEAD + "".join(rows))
    monkeypatch.setenv(sd.ENV_PATH, str(p))
    sd._claims_by_cik.cache_clear()
    return p


class W:
    """A scratch company with one yearly period, filings and stored facts."""

    def __init__(self, conn):
        self.conn = conn
        self.co = _one(
            conn,
            "insert into core.company (cik, company_name) values (%s,'t') returning id",
            CIK,
        )
        self.cc = {
            n: _one(
                conn,
                "insert into analytics.canonical_concept (name, statement, combination_mode) values (%s,'income_statement','first_match') returning id",
                n,
            )
            for n in ("sd_inc", "sd_da")
        }
        self.unit = _one(
            conn, "insert into core.unit (unit_name) values ('USD') returning id"
        )
        self.raw = _one(
            conn,
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values (%s,'u','s','p',200) returning id",
            CIK,
        )
        self.pid = _one(
            conn,
            "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'duration') returning id",
            self.co,
            date(2018, 1, 1),
            END,
        )
        self.tags: dict[str, int] = {}
        self.fil: dict[str, int] = {}

    def filing(self, acc, filed, por, form="10-K"):
        self.fil[acc] = _one(
            self.conn,
            "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id",
            self.co,
            acc,
            form,
            filed,
            por,
        )

    def core_fact(self, acc, tag, value, auth=False):
        if tag not in self.tags:
            self.tags[tag] = _one(
                self.conn,
                "insert into core.concept (taxonomy, tag) values ('us-gaap', %s) returning id",
                tag,
            )
        return _one(
            self.conn,
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, raw_object_id) values (%s,%s,%s,%s,%s,%s,%s,%s) returning id",
            self.co,
            self.tags[tag],
            self.unit,
            self.pid,
            self.fil[acc],
            Decimal(value),
            auth,
            self.raw,
        )

    def fsn_fact(self, acc, tag, value, custom=True):
        fid = self.conn.execute(
            "select id from fsn.filing where accession = %s", (acc,)
        ).fetchone()
        if fid is None:
            fid = (
                _one(
                    self.conn,
                    "insert into fsn.filing (accession, cik, form, fsn_set, accepted, period) values (%s,%s,'10-K','t',%s,%s) returning id",
                    acc,
                    CIK,
                    datetime(2019, 2, 1, tzinfo=timezone.utc),
                    END,
                ),
            )
        tid = _one(
            self.conn,
            "insert into fsn.tag (tag, version, custom) values (%s,'2018',%s) returning id",
            tag,
            custom,
        )
        return _one(
            self.conn,
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, coreg, value) values (%s,%s,%s,%s,4,'USD',0,0,'',%s) returning id",
            fid[0],
            self.co,
            tid,
            END,
            Decimal(value),
        )

    def fsn_dim_fact(self, acc, tag, segments, value, qtrs=4, uom="USD"):
        """A dimensioned fsn.value (the only store of a member fact: core.fact has no dimension column)."""
        fid = self.conn.execute(
            "select id from fsn.filing where accession = %s", (acc,)
        ).fetchone()
        if fid is None:
            fid = (
                _one(
                    self.conn,
                    "insert into fsn.filing (accession, cik, form, fsn_set, accepted, period) values (%s,%s,'10-K','t',%s,%s) returning id",
                    acc,
                    CIK,
                    datetime(2019, 2, 1, tzinfo=timezone.utc),
                    END,
                ),
            )
        tid = self.conn.execute(
            "select id from fsn.tag where tag = %s and version = '2018'", (tag,)
        ).fetchone()
        tid = (
            tid[0]
            if tid
            else _one(
                self.conn,
                "insert into fsn.tag (tag, version, custom) values (%s,'2018',false) returning id",
                tag,
            )
        )
        did = self.conn.execute(
            "select id from fsn.dim where dimh = %s", (segments,)
        ).fetchone()
        did = (
            did[0]
            if did
            else _one(
                self.conn,
                "insert into fsn.dim (dimh, segments, segt) values (%s,%s,false) returning id",
                segments,
                segments,
            )
        )
        return _one(
            self.conn,
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, coreg, value) values (%s,%s,%s,%s,%s,%s,%s,0,'',%s) returning id",
            fid[0],
            self.co,
            tid,
            END,
            qtrs,
            uom,
            did,
            Decimal(value),
        )

    def info(self):
        return {i: (n, "income_statement") for n, i in self.cc.items()}

    def periods(self):
        s, e = self.conn.execute(
            "select start_date, end_date from core.period where id = %s", (self.pid,)
        ).fetchone()
        return {self.pid: (s, e, "duration")}

    def cells(self, rows=()):
        return sd.direct_cells(
            self.conn, self.co, CIK, list(rows), self.periods(), self.info()
        )


ACC1, ACC2 = "0000000301-19-000001", "0000000301-20-000002"


@pytest.mark.integration
def test_note_fact_serves_with_no_map_row_and_lineage_is_the_filing(
    isolated_database_url, tmp_path, monkeypatch
):
    """The MSFT InvestmentIncomeNet shape: a note fact no face line carries, no tag-era map row at all."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        # the authoritative copy: the authority gate at the write point holds a cell citing any other (hard rule)
        fid = w.core_fact(ACC1, "InvestmentIncomeNet", "1234", auth=True)
        _csv(tmp_path, _row(ACC1, "1234"), monkeypatch=monkeypatch)
        judged, keep = [], sd.keep_precise_cells
        monkeypatch.setattr(
            sd, "keep_precise_cells", lambda *a: judged.append(a) or keep(*a)
        )
        cells, st = w.cells()
        # every served cell goes through the shared selector's precision read (X237)
        assert len(judged) == 1 and st["precise_kept"] == 0
        (c,) = cells
        assert (c["canonical_concept_id"], c["period_id"], c["value"]) == (
            w.cc["sd_inc"],
            w.pid,
            Decimal(1234),
        )
        assert (
            c["source_fact_ids"] == [fid]
            and c["value_source"] == "sec_api"
            and c["_accession"] == ACC1
        )
        assert (
            ACC1 in c["serve_note"]
            and "InvestmentIncomeNet=1234" in c["serve_note"]
            and "calc A: ok" in c["serve_note"]
        )
        # through the mapper: the tag-era path has no row and serves nothing; the direct path fills the cell
        stats = ctm.resolve_for_company(conn, w.co, set(), w.info(), commit=False)
        assert [(x["canonical_concept_id"], x["value"]) for x in stats["cells"]] == [
            (w.cc["sd_inc"], Decimal(1234))
        ]
        assert stats["structural_direct"]["served"] == 1


@pytest.mark.integration
def test_custom_tag_serves_from_the_filings_own_xbrl(
    isolated_database_url, tmp_path, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        vid = w.fsn_fact(ACC1, "DepreciationAmortizationAndOther", "777")
        _csv(
            tmp_path,
            _row(ACC1, "777", tag="msft:DepreciationAmortizationAndOther", dp="sd_da"),
            monkeypatch=monkeypatch,
        )
        (c,), _ = w.cells()
        assert (
            c["value"],
            c["value_source"],
            c["source_value_ids"],
            c["source_fact_ids"],
        ) == (Decimal(777), "fsn_xbrl", [vid], [])


@pytest.mark.integration
def test_authority_picks_the_latest_eligible_filing_across_resolver_rows(
    isolated_database_url, tmp_path, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.filing(
            ACC2, date(2020, 2, 1), date(2019, 12, 31)
        )  # the next 10-K prints the column too (restated)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        w.core_fact(ACC2, "InvestmentIncomeNet", "110")
        _csv(tmp_path, _row(ACC1, "100"), _row(ACC2, "110"), monkeypatch=monkeypatch)
        (c,), _ = w.cells()
        assert (c["value"], c["_accession"]) == (Decimal(110), ACC2)
        # a later filing that does not print the column (period_of_report 4 years on) is not eligible
        conn.execute(
            "update core.filing set period_of_report = %s where accession_number = %s",
            (date(2022, 12, 31), ACC2),
        )
        (c,), _ = w.cells()
        assert (c["value"], c["_accession"]) == (Decimal(100), ACC1)


@pytest.mark.integration
def test_hand_fix_row_wins_its_cell(isolated_database_url, tmp_path, monkeypatch):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        w.core_fact(ACC1, "Other", "5")
        _csv(
            tmp_path,
            _row(ACC1, "100"),
            _row(ACC1, "5", tag="Other", dp="sd_da"),
            monkeypatch=monkeypatch,
        )
        fix = ctm.MapRow(
            "us-gaap",
            "X",
            "IS",
            "concept",
            w.cc["sd_inc"],
            None,
            1,
            date(2015, 1, 1),
            None,
            rule_id=sd.FIX_RULE_ID,
        )
        cells, st = w.cells([fix])
        assert [c["canonical_concept_id"] for c in cells] == [
            w.cc["sd_da"]
        ]  # only the cell the fix does not cover
        assert st["fix_won"] == 1


@pytest.mark.integration
@pytest.mark.parametrize(
    "row,why",
    [
        (
            _row(ACC1, "999", node="100"),
            "differs from the resolver value",
        ),  # CSV total disagrees with the stored fact
        (
            _row(ACC1, "100", node="999"),
            "differs from the resolver node",
        ),  # a node value disagrees
        (
            _row(ACC1, "100", tag="NoSuchTag"),
            "no stored fact",
        ),  # nothing stored for that accession and column
        (
            _row(ACC1, "100", check="filing integrity: FAIL"),
            "quarantined",
        ),  # a filing-level check failed
    ],
)
def test_value_mismatch_or_missing_fact_rejects_the_claim(
    isolated_database_url, tmp_path, monkeypatch, row, why
):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        _csv(tmp_path, row, monkeypatch=monkeypatch)
        cells, st = w.cells()
        assert cells == [] and why in st["rejected"][0]["why"]


@pytest.mark.integration
def test_component_sum_signs_and_a_stored_fact_of_another_filing_is_never_used(
    isolated_database_url, tmp_path, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.filing(ACC2, date(2020, 2, 1), date(2019, 12, 31))
        w.core_fact(ACC1, "A", "100")
        w.core_fact(ACC1, "B", "30")
        w.core_fact(
            ACC2, "A", "999"
        )  # the other filing's copy is not the claim's accession
        nodes = "A=100 [R4:1]; B=30 [R4:2] | why: sum"
        _csv(
            tmp_path,
            _row(ACC1, "70", decision="component_sum", tags=nodes),
            monkeypatch=monkeypatch,
        )
        (c,), st = w.cells()
        assert c["value"] == Decimal(70) and c["_accession"] == ACC1


@pytest.mark.integration
def test_fiscal_52_53_week_column_matches_the_fsn_rounded_resolver_date(
    isolated_database_url, tmp_path, monkeypatch
):
    """The resolver prints the FSN month-end date (2018-12-31); the filing's true column ends 2018-12-29."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        conn.execute(
            "update core.period set end_date = %s where id = %s",
            (date(2018, 12, 29), w.pid),
        )
        w.filing(ACC1, date(2019, 2, 1), date(2018, 12, 29))
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        _csv(tmp_path, _row(ACC1, "100"), monkeypatch=monkeypatch)
        (c,), _ = w.cells()
        assert (c["period_id"], c["value"]) == (w.pid, Decimal(100))


@pytest.mark.integration
def test_a_tag_era_cell_from_a_strictly_later_filing_is_kept(
    isolated_database_url, tmp_path, monkeypatch
):
    """Authority v2 across the two paths: the resolver row speaks for its own filing; a restated column in a later
    eligible filing (which the tag-era path already chose) is not overwritten by the original filing's value."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.filing(ACC2, date(2020, 2, 1), date(2019, 12, 31))
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        _csv(tmp_path, _row(ACC1, "100"), monkeypatch=monkeypatch)
        (d,), _ = w.cells()
        key = {
            "canonical_concept_id": d["canonical_concept_id"],
            "period_id": d["period_id"],
        }
        later = {**key, "value": Decimal(90), "_accession": ACC2}
        cells, stats = [dict(later)], {"held": [], "blanks": []}
        assert sd.apply_direct(conn, cells, stats, [d]) == 0
        assert cells[0]["value"] == Decimal(90) and stats[
            "structural_direct_kept_later_filing"
        ][0]["direct"] == Decimal(100)
        # the same or an earlier filing, or no cell: the resolver cell wins and clears the blank of that key
        same = {**key, "value": Decimal(90), "_accession": ACC1}
        cells, stats = [same], {"held": [], "blanks": [{**key}]}
        assert sd.apply_direct(conn, cells, stats, [d]) == 1
        assert cells[0]["value"] == Decimal(100) and stats["blanks"] == []
        # enforce_resolver (2026-11-21): the later copy 90 is a restatement (authority v2) and stays, listed; a later
        # copy off by 10^3 is no restatement: the resolver cell replaces it (resolver .91, STX DPS FY2022), nothing held
        _, st = w.cells()
        for v, kept in ((Decimal(90), True), (Decimal(100000), False)):
            cells, stats = [{**later, "value": v}], {"held": [], "blanks": []}
            sd.apply_direct(conn, cells, stats, [d])
            sd.enforce_resolver(
                cells,
                stats,
                st["resolver_values"],
                w.periods(),
                ctm._grain,
                "r@1",
                stats.pop("_filed_by_accession"),
            )
            assert [c["value"] for c in cells] == [v if kept else Decimal(100)]
            assert (len(stats["resolver_kept_restated"]) == 1) is kept
            assert stats["held"] == []


@pytest.mark.integration
def test_a_rejected_direct_claim_still_records_the_resolver_value(
    isolated_database_url, tmp_path, monkeypatch
):
    """The STX shape: the stored copy of the resolver's filing differs from the node it printed, so the direct claim is
    rejected; the resolver value is still recorded, so the tag-era copy left in its place is held, not served."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "InvestmentIncomeNet", "2770000")
        _csv(tmp_path, _row(ACC1, "2.77", node="2.77"), monkeypatch=monkeypatch)
        cells, st = w.cells()
        assert (
            cells == [] and "differs from the resolver node" in st["rejected"][0]["why"]
        )
        (rv,) = st["resolver_values"]
        assert (rv["canonical_concept_id"], rv["period_id"], rv["value"]) == (
            w.cc["sd_inc"],
            w.pid,
            Decimal("2.77"),
        )
        tag_era = [
            {
                "canonical_concept_id": w.cc["sd_inc"],
                "period_id": w.pid,
                "value": Decimal(2770000),
                "_accession": ACC1,
            }
        ]
        stats = {"held": [], "blanks": []}
        sd.enforce_resolver(
            tag_era, stats, st["resolver_values"], w.periods(), ctm._grain, "r@1"
        )
        assert (
            tag_era == []
            and stats["blanks"][0]["reason_code"] == sd.DIFFERS_FROM_RESOLVER
        )


@pytest.mark.integration
def test_two_stored_units_resolve_only_by_evidence(
    isolated_database_url, tmp_path, monkeypatch
):
    """EPS-style: one tag, one filing and column, two units. The resolver node value picks the stored value; with no
    node value and no single authoritative copy the claim is rejected, never guessed."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        u2 = _one(
            conn, "insert into core.unit (unit_name) values ('USD/shares') returning id"
        )
        conn.execute(
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, raw_object_id) values (%s,%s,%s,%s,%s,%s,false,%s)",
            (
                w.co,
                w.tags["InvestmentIncomeNet"],
                u2,
                w.pid,
                w.fil[ACC1],
                Decimal("5"),
                w.raw,
            ),
        )
        _csv(tmp_path, _row(ACC1, "100"), monkeypatch=monkeypatch)
        (c,), _ = w.cells()
        assert c["value"] == Decimal(100)
        _csv(
            tmp_path,
            _row(ACC1, "100").replace("InvestmentIncomeNet=100", "InvestmentIncomeNet"),
            monkeypatch=monkeypatch,
        )
        cells, st = w.cells()
        assert cells == [] and "two stored values" in st["rejected"][0]["why"]


def test_period_id_disambiguates_stray_instants_by_the_filings_period_of_report():
    """Lowe's shape: the FSN date 2018-01-31 stands for the real year end 2018-02-02 and for a stray instant 2018-02-03
    (a subsequent-event date): no exact end, so the filing's period_of_report picks; without that evidence: None."""
    periods = {
        1: (date(2018, 2, 2), date(2018, 2, 2), "instant"),
        2: (date(2018, 2, 3), date(2018, 2, 3), "instant"),
    }
    jan31 = date(2018, 1, 31)
    assert sd._period_id(periods, jan31, "I") is None
    assert sd._period_id(periods, jan31, "I", frozenset({date(2018, 2, 2)})) == (
        1,
        date(2018, 2, 2),
    )
    assert sd._period_id(periods, date(2018, 2, 3), "I") == (2, date(2018, 2, 3))


@pytest.mark.integration
def test_ambiguous_column_resolves_by_the_stored_fact_of_the_claims_own_filing(
    isolated_database_url, tmp_path, monkeypatch
):
    """Two periods match the rounded date, the filing carries no usable period_of_report: only the real column holds
    the filing's stored fact, the stray period holds none."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        conn.execute(
            "update core.period set end_date = %s where id = %s",
            (date(2018, 12, 29), w.pid),
        )
        stray = _one(
            conn,
            "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'duration') returning id",
            w.co,
            date(2018, 1, 3),
            date(2019, 1, 2),
        )
        w.filing(ACC1, date(2019, 2, 1), None)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        _csv(tmp_path, _row(ACC1, "100"), monkeypatch=monkeypatch)
        periods = {
            pid: (s, e, "duration")
            for pid, s, e in conn.execute(
                "select id, start_date, end_date from core.period where company_id = %s",
                (w.co,),
            ).fetchall()
        }
        assert len(periods) == 2 and stray in periods
        cells, stats = sd.direct_cells(conn, w.co, CIK, [], periods, w.info())
        assert [(c["period_id"], c["value"]) for c in cells] == [(w.pid, Decimal(100))]
        assert stats["rejected"] == []


@pytest.mark.integration
def test_two_periods_with_the_same_end_resolve_by_the_stored_fact_of_the_own_filing(
    isolated_database_url, tmp_path, monkeypatch
):
    """BofA shape: a stray year period with the SAME end and a start one day later holds a few facts of another
    filing only; the claim goes to the period that holds the claim's own filing's fact."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        stray = _one(
            conn,
            "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'duration') returning id",
            w.co,
            date(2018, 1, 2),
            END,
        )
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        _csv(tmp_path, _row(ACC1, "100"), monkeypatch=monkeypatch)
        periods = {
            pid: (s, e, "duration")
            for pid, s, e in conn.execute(
                "select id, start_date, end_date from core.period where company_id = %s",
                (w.co,),
            ).fetchall()
        }
        assert stray in periods and w.pid in periods
        cells, stats = sd.direct_cells(conn, w.co, CIK, [], periods, w.info())
        assert [(c["period_id"], c["value"]) for c in cells] == [(w.pid, Decimal(100))]
        assert stats["rejected"] == []


@pytest.mark.integration
def test_cash_claim_on_a_component_of_the_bs_face_total_is_rejected(
    isolated_database_url, tmp_path, monkeypatch
):
    """AXP shape: the resolver picked CashAndDueFromBanks, the calc child of the BS face 'Total cash and cash
    equivalents'; the cell is not served from it. A cash claim on the total itself is served."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        cc = _one(
            conn,
            "insert into analytics.canonical_concept (name, statement, combination_mode) values ('cash_and_equivalents','balance_sheet','first_match') returning id",
        )
        conn.execute(
            "update core.period set start_date = end_date, period_type = 'instant' where id = %s",
            (w.pid,),
        )
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "CashAndDueFromBanks", "7118")
        w.core_fact(
            ACC1,
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
            "46596",
        )
        fid = w.fsn_fact(ACC1, "CashAndDueFromBanks", "7118", custom=False)
        filing = conn.execute(
            "select id from fsn.filing where accession = %s", (ACC1,)
        ).fetchone()[0]
        tid = {
            t: _one(conn, "select id from fsn.tag where tag = %s", t)
            for t in ["CashAndDueFromBanks"]
        }
        parent = _one(
            conn,
            "insert into fsn.tag (tag, version, custom) values ('CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents','2018',false) returning id",
        )
        conn.execute(
            "insert into fsn.line (filing_id, report, line, stmt, tag_id) values (%s,6,13,'BS',%s)",
            (filing, parent),
        )
        conn.execute(
            "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) values (%s,1,1,%s,%s,1)",
            (filing, parent, tid["CashAndDueFromBanks"]),
        )
        assert fid
        info = {cc: ("cash_and_equivalents", "balance_sheet")}
        periods = {w.pid: (END, END, "instant")}
        rows = [
            _row(
                ACC1,
                "7118",
                tag="CashAndDueFromBanks",
                dp="cash_and_equivalents",
                grain="I",
            ),
        ]
        _csv(tmp_path, *rows, monkeypatch=monkeypatch)
        cells, stats = sd.direct_cells(conn, w.co, CIK, [], periods, info)
        assert cells == []
        assert "component of the BS face total" in stats["rejected"][0]["why"]
        rows = [
            _row(
                ACC1,
                "46596",
                tag="CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
                dp="cash_and_equivalents",
                grain="I",
            )
        ]
        _csv(tmp_path, *rows, monkeypatch=monkeypatch)
        cells, stats = sd.direct_cells(conn, w.co, CIK, [], periods, info)
        assert [c["value"] for c in cells] == [Decimal(46596)]


def test_a_combined_line_map_row_forbids_serving_the_concept():
    """JPM accounts receivable: the map says the line is combined (line_presented_combined), yet the resolver claim
    was served with no claim row. A value-bearing claim row of the concept lifts the ban; other classes never ban."""

    def row(decision, rc=None, tag=None):
        return ctm.MapRow(
            "us-gaap",
            tag,
            "BS",
            decision,
            7,
            None,
            1,
            date(2015, 1, 1),
            None,
            reason_class=rc,
        )

    end = date(2018, 12, 31)
    banned = row("not_in_template", "line_presented_combined")
    assert sd.map_forbids([banned], 7, end)
    assert sd.map_forbids([row("not_in_template", "combined")], 7, end)
    assert sd.map_forbids([row("combined")], 7, end)
    assert sd.map_forbids([banned, row("concept", None, "X")], 7, end) is None
    assert sd.map_forbids([row("not_presented", "era_unmapped")], 7, end) is None
    assert sd.map_forbids([banned], 8, end) is None
    assert sd.map_forbids([banned], 7, date(2014, 1, 1)) is None


@pytest.mark.integration
def test_direct_serve_refuses_a_cell_the_map_calls_a_combined_line(
    isolated_database_url, tmp_path, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        w.core_fact(ACC1, "InvestmentIncomeNet", "100")
        _csv(tmp_path, _row(ACC1, "100"), monkeypatch=monkeypatch)
        (c,), _ = w.cells([])
        assert c["value"] == Decimal(100)  # no map row: served
        ban = ctm.MapRow(
            "us-gaap",
            None,
            "BS",
            "not_in_template",
            w.cc["sd_inc"],
            None,
            1,
            date(2015, 1, 1),
            None,
            reason_class="line_presented_combined",
        )
        cells, st = w.cells([ban])
        assert cells == []
        assert any("combined line" in r["why"] for r in st["rejected"])


@pytest.mark.integration
def test_printed_zero_serves_as_zero_with_no_fact_id_only_when_no_fact_is_stored(
    isolated_database_url, tmp_path, monkeypatch
):
    """Ruling 2026-11-14: a dash or 0 printed on the face is served as 0, lineage = the resolver row (no fact id)."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        row = _row(ACC1, "0", node="0").replace(
            ",core,r.1", ",cf_family;printed_zero,r.1"
        )
        _csv(tmp_path, row, monkeypatch=monkeypatch)
        cells, st = w.cells()
        (c,) = cells
        assert c["value"] == Decimal(0) and c["value_source"] == "printed_zero"
        assert c["source_fact_ids"] == [] and c["source_value_ids"] == []
        assert "printed_zero" in c["serve_note"] and c["_accession"] == ACC1
        # a stored fact of another value is read as any other part, never replaced by the zero
        w.core_fact(ACC1, "InvestmentIncomeNet", "7")
        cells, st = w.cells()
        assert cells == [] and "differs" in st["rejected"][0]["why"]
        # without the flag a missing fact stays a rejected claim
        w.filing(ACC2, date(2020, 2, 1), END)
        _csv(tmp_path, _row(ACC2, "0", node="0"), monkeypatch=monkeypatch)
        cells, st = w.cells()
        assert cells == [] and "no stored fact" in st["rejected"][0]["why"]


MEMBER_NODES = (
    "CostOfGoodsAndServicesSold[Product]=60 [IS face line]; "
    "CostOfGoodsAndServicesSold[Service]=40 [IS face line] | why: member sum"
)


@pytest.mark.integration
def test_member_parts_serve_from_the_one_stored_dimensioned_fact_with_provenance(
    isolated_database_url, tmp_path, monkeypatch
):
    """TMO/GE cost of revenue: Product and Service members of one filing sum to the cell; the value and its lineage
    (fsn value ids, accession) come from exactly those stored facts, never from the undimensioned total."""
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        t = "CostOfGoodsAndServicesSold"
        a = w.fsn_dim_fact(ACC1, t, "ProductOrService=Product;", "60")
        b = w.fsn_dim_fact(ACC1, t, "ProductOrService=Service;", "40")
        w.fsn_dim_fact(
            ACC1, t, "ProductOrService=Other;", "999"
        )  # another member: never read
        w.fsn_dim_fact(
            ACC1, t, "ProductOrService=Product;Segment=X;", "5"
        )  # extra axis: never read
        _csv(
            tmp_path,
            _row(ACC1, "100", tags=MEMBER_NODES, decision="component_sum"),
            monkeypatch=monkeypatch,
        )
        cells, st = w.cells()
        (c,) = cells
        assert c["value"] == Decimal(100) and c["value_source"] == "fsn_xbrl"
        assert c["source_value_ids"] == sorted([a, b]) and c["source_fact_ids"] == []
        assert c["_accession"] == ACC1 and ACC1 in c["serve_note"]
        assert (
            "CostOfGoodsAndServicesSold[ProductOrService=Product]=60" in c["serve_note"]
        )


@pytest.mark.integration
@pytest.mark.parametrize(
    "case,why",
    [
        (
            "missing",
            "no stored dimensioned fact",
        ),  # the member is not stored in that filing and column
        ("ambiguous", "ambiguous"),  # the member sits under two axes
        (
            "node",
            "differs from the resolver node",
        ),  # stored value is not the one the resolver printed
        (
            "total_only",
            "no stored dimensioned fact",
        ),  # only the undimensioned total exists: no fallback
    ],
)
def test_member_part_rejected_when_missing_ambiguous_or_different(
    isolated_database_url, tmp_path, monkeypatch, case, why
):
    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        t = "CostOfGoodsAndServicesSold"
        if case != "total_only":
            w.fsn_dim_fact(
                ACC1, t, "ProductOrService=Product;", "61" if case == "node" else "60"
            )
            if case != "missing":
                w.fsn_dim_fact(ACC1, t, "ProductOrService=Service;", "40")
            if case == "ambiguous":
                w.fsn_dim_fact(ACC1, t, "Segment=Service;", "40")
        else:
            w.core_fact(ACC1, t, "100")
        _csv(
            tmp_path,
            _row(ACC1, "100", tags=MEMBER_NODES, decision="component_sum"),
            monkeypatch=monkeypatch,
        )
        cells, st = w.cells()
        assert cells == [] and why in st["rejected"][0]["why"]


@pytest.mark.integration
def test_stated_zero_serves_as_zero_with_quote_in_note_and_rejects_silence_and_period_mismatch(
    isolated_database_url, tmp_path, monkeypatch
):
    """Ruling 2026-11-16: a zero the filing states is served as 0, no fact id, quote and locator in the serve note."""
    head = HEAD.rstrip("\n") + ",quote,locator,quote_period\n"
    quote = "We did not pay any dividends during 2018."

    def row(q=quote, qp=str(END)):
        return f'{CIK},TST,sd_inc,{END},FY,mapped,"",0,{ACC1},own,,stated_zero,r.1,"{q}",Item 5,{qp}\n'

    def write(*rows):
        p = tmp_path / "resolver-all110-2026-11-16.csv"
        p.write_text(head + "".join(rows))
        monkeypatch.setenv(sd.ENV_PATH, str(p))
        sd._claims_by_cik.cache_clear()

    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        write(row())
        cells, st = w.cells()
        (c,) = cells
        assert c["value"] == Decimal(0) and c["value_source"] == "stated_zero"
        assert c["source_fact_ids"] == [] and c["source_value_ids"] == []
        assert quote in c["serve_note"] and "Item 5" in c["serve_note"]
        assert c["_accession"] == ACC1
        # silence (no quote) and a quote for another period are rejected, nothing served
        for bad in (row(q=""), row(qp="2017-12-31")):
            write(bad)
            cells, st = w.cells()
            assert cells == []


@pytest.mark.integration
def test_text_stated_serves_the_nonzero_value_with_quote_and_rejects_zero_silence_and_period_mismatch(
    isolated_database_url, tmp_path, monkeypatch
):
    """Dhairya 2026-11-16: a nonzero value stated in the filing's text is served with no fact id."""
    head = HEAD.rstrip("\n") + ",quote,locator,quote_period\n"
    quote = "R&D expenses were $74 million during 2018."

    def row(v="74000000", q=quote, qp=str(END)):
        return f'{CIK},TST,sd_inc,{END},FY,mapped,"",{v},{ACC1},own,,text_stated,r.1,"{q}",Item 1 p.13,{qp}\n'

    def write(*rows):
        p = tmp_path / "resolver-all110-2026-11-16.csv"
        p.write_text(head + "".join(rows))
        monkeypatch.setenv(sd.ENV_PATH, str(p))
        sd._claims_by_cik.cache_clear()

    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(ACC1, date(2019, 2, 1), END)
        write(row())
        cells, st = w.cells()
        (c,) = cells
        assert c["value"] == Decimal("74000000") and c["value_source"] == "text_stated"
        assert c["source_fact_ids"] == [] and c["source_value_ids"] == []
        assert quote in c["serve_note"] and "Item 1 p.13" in c["serve_note"]
        for bad in (row(v="0"), row(q=""), row(qp="2017-12-31")):
            write(bad)
            cells, st = w.cells()
            assert cells == []


@pytest.mark.integration
def test_stated_claims_quoted_from_a_later_filings_text_serve_from_their_quote(
    isolated_database_url, tmp_path, monkeypatch
):
    """Stage 3 Resolve, M2 (CVX dividends_per_share FY2015-17 quoted from the FY2019 10-K's five-year summary, TMUS
    FY2015-19 'never paid' from the FY2022 10-K): a text_stated / stated_zero claim is read from text, not a face
    column, so the face-column authority must not refuse it. It serves from its quote row, the latest filing wins."""
    head = HEAD.rstrip("\n") + ",quote,locator,quote_period\n"
    late = "0000000301-23-000009"

    def row(acc, v, flag, q):
        return f'{CIK},TST,sd_inc,{END},FY,mapped,"",{v},{acc},own,,{flag},r.1,"{q}",Five-Year Summary,{END}\n'

    def write(*rows):
        p = tmp_path / "resolver-all110-2026-11-29.csv"
        p.write_text(head + "".join(rows))
        monkeypatch.setenv(sd.ENV_PATH, str(p))
        sd._claims_by_cik.cache_clear()

    with psycopg.connect(isolated_database_url) as conn:
        w = W(conn)
        w.filing(
            ACC2, date(2022, 2, 1), date(2021, 12, 31)
        )  # FY2021 10-K: no face column for 2018 either
        w.filing(
            late, date(2023, 2, 1), date(2022, 12, 31)
        )  # FY2022 10-K: 2018 is no face column there
        write(
            row(ACC2, "4.20", "text_stated", "Dividends per share 2018: $4.20"),
            row(late, "4.28", "text_stated", "Cash dividends per share 2018 $4.28"),
        )
        cells, st = w.cells()
        (c,) = cells
        assert c["value"] == Decimal("4.28") and c["value_source"] == "text_stated"
        assert (
            c["_accession"] == late
            and "Cash dividends per share 2018 $4.28" in c["serve_note"]
        )
        assert "Five-Year Summary" in c["serve_note"] and st["rejected"] == []
        write(
            row(
                late,
                "0",
                "stated_zero",
                "We have never paid or declared any cash dividends.",
            )
        )
        (c,) = w.cells()[0]
        assert c["value"] == Decimal(0) and c["value_source"] == "stated_zero"
        # a stated claim with no quote is still silence: nothing served
        write(row(late, "4.28", "text_stated", ""))
        cells, st = w.cells()
        assert cells == []


class _FiledConn:
    """A connection stand-in for apply_direct's one filing-date read (no DB)."""

    def __init__(self, filed: dict[str, date]):
        self.filed = filed

    def cursor(self):
        conn = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, _sql, params):
                self.rows = [(a, conn.filed[a]) for a in params[0] if a in conn.filed]

            def fetchall(self):
                return self.rows

        return _Cur()


def test_stx_shape_a_later_scale_copy_loses_to_the_resolver_cell():
    """Resolver .91 (STX dividends_per_share FY2022): the FY2024 10-K stores the FY2022 column as 2,770,000 (a filer
    scale error); the own FY2022 10-K prints $2.77. The later copy is no restatement (shape 'scale'), so the resolver
    cell is served; a later copy that differs by an ordinary amount (a restatement) still stays."""
    old_acc, own_acc = "0001137789-24-000068", "0001137789-22-000055"
    conn = _FiledConn({old_acc: date(2024, 8, 2)})
    key = {"canonical_concept_id": 7, "period_id": 11}
    direct = {
        **key,
        "value": Decimal("2.77"),
        "_accession": own_acc,
        "_filed": date(2022, 8, 5),
    }
    for later, served in (
        (Decimal(2770000), Decimal("2.77")),
        (Decimal("-2.77"), Decimal("2.77")),
        (Decimal("2.70"), Decimal("2.70")),
    ):
        cells, stats = (
            [{**key, "value": later, "_accession": old_acc}],
            {"held": [], "blanks": []},
        )
        sd.apply_direct(conn, cells, stats, [direct])
        assert [c["value"] for c in cells] == [served]


def test_a_later_filings_other_element_is_no_restated_column_of_the_claimed_line():
    """X210, EPD FY2020: the resolver claims 'Depreciation, amortization and accretion' 2,071.9M from the FY2020 10-K; the
    FY2022 10-K prints a narrower 'Depreciation and accretion' 1,697M (amortization apart), which the tag-era path reads."""
    own, late = "0001061219-21-000009", "0001061219-23-000006"
    conn = _FiledConn({late: date(2023, 2, 28)})
    key = {"canonical_concept_id": 290, "period_id": 411726}
    direct = {
        **key,
        "value": Decimal(2071900000),
        "_accession": own,
        "_filed": date(2021, 3, 1),
        "_restate": (
            "depreciation_and_amortization",
            "2020",
            "2020-12-31",
            4,
            own,
            [("DepreciationAmortizationAndAccretionNet", "", 1)],
            Decimal(2071900000),
        ),
    }
    for tag, served in (
        ("DepreciationAndAccretion", Decimal(2071900000)),
        ("DepreciationAmortizationAndAccretionNet", Decimal(1697000000)),
    ):
        later = {
            **key,
            "value": Decimal(1697000000),
            "_accession": late,
            "_dcml_keys": [(late, tag, date(2020, 12, 31))],
        }
        cells, stats = [later], {"held": [], "blanks": []}
        sd.apply_direct(conn, cells, stats, [direct])
        assert [c["value"] for c in cells] == [served], tag


class _MetaConn(_FiledConn):
    """apply_direct's filing reads: accession -> (filed, form, period_of_report)."""

    def cursor(self):
        cur = super().cursor()
        meta = self.filed

        def execute(sql, params):
            cur.rows = [(a, *meta[a]) for a in params[0] if a in meta]

        cur.execute = execute
        return cur


@pytest.mark.parametrize(
    "form, por, original_filed, repeat, served",
    [
        # AIFC: the Q3-2017 10-Q/A filed 2018-11 repeats the 2017-11 10-Q, so the 10-K that recast stays the later print
        ("10-Q/A", date(2017, 9, 30), date(2017, 11, 14), 16291000, 1119000),
        # the same amendment printing a changed figure counts at its own acceptance
        ("10-Q/A", date(2017, 9, 30), date(2017, 11, 14), 15000000, 15000000),
        # the same for a 10-K/A of the year before, filed after the later 10-K
        ("10-K/A", date(2016, 12, 31), date(2017, 4, 14), 16291000, 1119000),
        ("10-Q", date(2018, 9, 30), None, 16291000, 16291000),  # an original filed later does win
        ("10-Q/A", date(2018, 9, 30), date(2018, 11, 1), 16291000, 16291000),  # its original is the later one too
    ],
)  # fmt: skip
def test_an_unchanged_repeat_takes_its_originals_place_aifc_2016(
    monkeypatch, form, por, original_filed, repeat, served
):
    """X233: the tag-era cell reads a filing accepted after the FY2017 10-K that recast 16,291K to 1,119K."""
    k17, qa, q = "0001683168-18-001663", "0001683168-18-003377", "original"
    end = date(2016, 12, 31)
    key = {"canonical_concept_id": 1, "period_id": 2}
    direct = {
        **key,
        "value": Decimal(1119000),
        "_accession": k17,
        "_filed": date(2018, 6, 12),
        "_restate": ("inventory", "2016", end.isoformat(), 0, k17,
                     [("InventoryNet", "", 1)], Decimal(1119000)),
    }  # fmt: skip
    meta = {
        k17: (date(2018, 6, 12), "10-K", date(2017, 12, 31)),
        qa: (date(2018, 11, 13), form, por),
    }
    prints = {k17: 1119000, qa: repeat}
    index = {a: (m[1], m[2], (m[0], 0.0)) for a, m in meta.items()}
    if original_filed:
        index[q] = (form.removesuffix("/A"), por, (original_filed, 0.0))
        prints[q] = 16291000
    face = FaceIndex(
        filings=index,
        values={
            (a, "InventoryNet"): {(end, 0): (Decimal(v), 0, 0, False)}
            for a, v in prints.items()
        },
    )
    monkeypatch.setattr(sd, "_company_of", lambda *a: 1)
    monkeypatch.setattr(sd, "load_face_indexes", lambda *a: {1: face})
    later = {**key, "value": Decimal(repeat), "_accession": qa}
    cells, stats = [later], {"held": [], "blanks": []}
    sd.apply_direct(_MetaConn(meta), cells, stats, [dict(direct)])
    assert [c["value"] for c in cells] == [Decimal(served)]


def test_the_segregated_total_tagged_as_cash_in_a_later_10q_loses_to_the_cash_line_ax_2022():
    """X210 on a balance sheet, AX June 2022: the Q1 10-Q comparative tags 'Total cash, cash equivalents and cash
    segregated' 1,574,699K with CashAndCashEquivalentsAtCarryingValue; the resolver claims the cash line
    (CashAndDueFromBanks 1,202,587K). Another element is a line-role difference, not a later vintage."""
    k22, q = "0001299709-22-000232", "0001299709-22-000278"
    key = {"canonical_concept_id": 255, "period_id": 3}
    direct = {
        **key,
        "value": Decimal(1202587000),
        "_accession": k22,
        "_filed": date(2022, 9, 8),
        "_restate": (
            "cash_and_equivalents",
            "2022",
            "2022-06-30",
            0,
            k22,
            [("CashAndDueFromBanks", "", 1)],
            Decimal(1202587000),
        ),
    }
    later = {
        **key,
        "value": Decimal(1574699000),
        "_accession": q,
        "_dcml_keys": [(q, "CashAndCashEquivalentsAtCarryingValue", date(2022, 6, 30))],
    }
    cells, stats = [later], {"held": [], "blanks": []}
    sd.apply_direct(_FiledConn({q: date(2022, 10, 28)}), cells, stats, [direct])
    assert [c["value"] for c in cells] == [Decimal(1202587000)]
