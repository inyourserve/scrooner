"""A filing-ownership change (history_reassign; Dow's 10-Ks leaving DD) marks resolver files behind, and an extract made
before it, or before a new annual filing, is never used again."""

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from scrooner_pipeline.orchestrator import ownership, producers
from scrooner_pipeline.orchestrator.cohort import Member

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "data-team/tags/line_map/tools"))
import data_refresh as dr  # noqa: E402
import rediff  # noqa: E402

DD, DOW = "0001666700", "0001751788"
OLD_DOW = "0000029915"
A_DOW = "0000029915-17-000011"
A_DD = "0001666700-18-000009"
A_DD19 = "0001666700-19-000006"
FILINGS = [
    (OLD_DOW, A_DOW, "2016-12-31"),
    (DD, A_DD, "2017-12-31"),
    (DD, A_DD19, "2018-12-31"),
]
# after the reassign: the 29915 filings are DOW's predecessor, no longer DD's
HISTORY = [(DOW, OLD_DOW, "predecessor", "2014-01-01", "2018-12-31")]
EXTRACT = {A_DD: "2017-12-31", A_DD19: "2018-12-31"}
BEFORE_MOVE = {A_DOW: "2016-12-31", **EXTRACT}


def own():
    return ownership.Ownership(FILINGS, HISTORY)


def resolver_file(d: Path, ticker: str, cik: str, accessions) -> Path:
    p = d / f"{ticker}.csv"
    p.write_text(
        "cik,ticker,data_point,nodes,accession,resolver_version\n"
        + "".join(f"{cik},{ticker},x,,{a},.104\n" for a in accessions)
    )
    return p


def test_a_moved_filing_marks_the_loser_and_the_gainer(tmp_path):
    files = {
        "DD": (DD, resolver_file(tmp_path, "DD", DD, [A_DOW, A_DD])),
        "DOW": (DOW, resolver_file(tmp_path, "DOW", DOW, [])),
    }
    assert ownership.moved(own(), files) == ["DD", "DOW"]
    files["DD"] = (DD, resolver_file(tmp_path, "DD", DD, [A_DD]))
    assert ownership.moved(own(), files) == []


def test_moved_company_is_behind_at_the_current_rules(tmp_path, monkeypatch):
    lm = tmp_path / "data-team/tags/line_map"
    (lm / "resolver").mkdir(parents=True)
    (lm / "CHANGELOG.md").write_text("| .104 | x |\n")
    resolver_file(lm / "resolver", "DD", DD, [A_DOW, A_DD])
    monkeypatch.setattr(ownership, "load", lambda conn: own())
    monkeypatch.setattr(producers, "annual_ciks", lambda conn, ciks: set(ciks))
    got = producers.resolver_behind(None, [Member(1, "DD", 1, DD)], tmp_path)
    assert [m.ticker for m in got] == ["DD"]


MADE = datetime(2026, 12, 6, tzinfo=UTC)
EARLIER, LATER = datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC)


def stale(extract, made=MADE, loads=(), history=HISTORY, filings=FILINGS):
    return ownership.Ownership(filings, history, loads).stale_extract(DD, extract, made)


def test_an_extract_must_be_younger_than_the_companys_latest_load():
    assert stale(EXTRACT, loads=[(DD, EARLIER)]) is None
    assert "older than" in stale(
        EXTRACT, loads=[(DD, LATER)]
    )  # same accessions, reloaded
    assert "creation time" in stale(EXTRACT, made=None)
    # a load of a predecessor the company takes filings from counts too
    pred = [(DD, OLD_DOW, "predecessor", "2014-01-01", "2016-12-31")]
    assert "older than" in stale(BEFORE_MOVE, loads=[(OLD_DOW, LATER)], history=pred)


def test_an_extract_must_hold_every_filing_of_the_company_and_no_other():
    assert stale(EXTRACT) is None
    assert "no longer" in stale(BEFORE_MOVE)
    assert "no filing" in stale({}, filings=[])
    assert "misses" in stale({A_DD: "2017-12-31"})
    # a year missing in the MIDDLE of the range
    three = [*FILINGS, (DD, "0001666700-20-000006", "2019-12-31")]
    gap = {A_DD: "2017-12-31", "0001666700-20-000006": "2019-12-31"}
    assert "misses" in stale(gap, filings=three)
    # a second filing of a period the extract holds is one it drops on purpose
    twice = [*FILINGS, (DD, "0001666700-18-000010", "2017-12-31")]
    assert stale(EXTRACT, filings=twice) is None
    # an excluded window: that filing is not the company's, so it is not missed
    excluded = [(DD, "", "exclude", "2018-01-01", "2018-12-31")]
    assert stale({A_DD: "2017-12-31"}, history=excluded) is None
    rows = [{"cik": DD, "a": a, "p": p} for a, p in BEFORE_MOVE.items()]
    assert list(dr.stale_extract_companies(own(), rows, ["1666700"], MADE)) == [DD]


class Conn:
    def __init__(self):
        self.timeout = "2min"

    def execute(self, sql, params=None):
        self.sql = sql
        if "set_config" in sql:
            self.timeout = params[0]
        return self

    def fetchone(self):
        return (self.timeout if "current_setting" in self.sql else "exists",)

    def fetchall(self):
        return []


def test_load_restores_the_callers_statement_timeout():
    conn = Conn()
    ownership.load(conn)
    assert conn.timeout == "2min"


def test_rediff_plan_takes_the_newest_extract_that_still_matches():
    files = {"DD": (DD, {A_DOW, A_DD, A_DD19})}
    extracts, made = {1: {DD: EXTRACT}, 2: {DD: BEFORE_MOVE}}, {1: MADE, 2: MADE}
    assert rediff.plan(own(), extracts, made, {"DD"}, files) == ({1: ["DD"]}, {})
    one = {1: {DD: EXTRACT}}
    # an extract without a filing the file cites, or with one the resolver never saw, is left to the normal drain
    assert rediff.plan(own(), one, made, {"DD"}, {"DD": (DD, {A_DD})})[0] == {}
    jobs, left = rediff.plan(
        ownership.Ownership(FILINGS, []),
        one,
        made,
        {"DD"},
        {"DD": (DD, {A_DD, A_DD19, "0001666700-20-000006"})},
    )
    assert jobs == {} and "lacks" in left["DD"]


def test_a_rediff_commit_starts_no_fan_out(tmp_path):
    def git(*a):
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=a", *a],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    rules = tmp_path / "data-team/tags/line_map"
    rules.mkdir(parents=True)

    def commit(ticker, subject):
        (rules / f"{ticker}.csv").write_text(subject)
        git("add", "-A")
        git("commit", "-qm", subject)

    git("init", "-q")
    commit("BASE", "base")
    commit(
        "AAA", "Resolver data refresh .1.d1 (resolver-rediff run 7, stored extracts)"
    )
    commit("BBB", "a rules change")
    script = REPO / "scripts/ci/top100_changed.py"
    summary = tmp_path / "s.csv"
    summary.write_text("ticker,company_id\nAAA,1\nBBB,2\n")
    out = subprocess.run(
        [
            sys.executable,
            str(script),
            "companies",
            "HEAD~2",
            "HEAD",
            "--summary",
            str(summary),
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == "2"


def test_the_workflows_stay_within_four_and_beside_no_refresh():
    wf = REPO / ".github/workflows"
    rediff_wf = (wf / "resolver-rediff.yml").read_text()
    assert "max-parallel: 4\n" in rediff_wf and "group: heavy-db-jobs\n" in rediff_wf
    assert "workflow run top100-auto-trigger" not in rediff_wf
    assert "resolver-rediff run $GITHUB_RUN_ID" in rediff_wf
    refresh = (wf / "resolver-data-refresh.yml").read_text()
    assert "N < 12" not in refresh and refresh.count("N < 4 ? N : 4") == 2
    assert refresh.count('--made-at "$(made_at ') == 2


def test_apply_puts_back_only_the_company_with_a_new_bad_cell(tmp_path, monkeypatch):
    rdir, before, part = tmp_path / "r", tmp_path / "b", tmp_path / "p"
    for d in (rdir, before, part):
        d.mkdir()
    for t in ("GOOD", "BAD"):
        (rdir / f"{t}.csv").write_text("old")
        (before / f"{t}.csv").write_text("old")
        (part / f"{t}.csv").write_text("new")

    def oracle(d, reads):
        bad = ["BAD|x|2016"] if (d / "BAD.csv").read_text() == "new" else []
        return {"bad": len(bad), "bad_cells": bad}

    monkeypatch.setattr(rediff.dr, "oracle", oracle)
    new = {t: part / f"{t}.csv" for t in ("GOOD", "BAD")}
    ran, changed, _, after, refused = rediff.apply_parts(
        rdir, before, ["GOOD", "BAD"], new, []
    )
    assert (ran, changed, list(refused), after["bad"]) == (
        ["GOOD"],
        ["GOOD"],
        ["BAD"],
        0,
    )
    assert (rdir / "BAD.csv").read_text() == "old"
    assert (rdir / "GOOD.csv").read_text() == "new"
