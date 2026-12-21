"""Approver draw order (orchestrator.certify_queue): rank ascending, unranked after ranked, small shells last."""

from pathlib import Path

from scrooner_pipeline.orchestrator import certify_queue as cq

RANKS = (
    "rank,company_id,cik,ticker,name,rank_basis,mcap_bn,excluded,flags\n"
    "75,1030,0000078003,PFE,Pfizer,x,1,,\n"
    "1469,4801,0002074973,CCXI,Churchill XI,x,1,,\n"
    "2874,4606,0002055879,VNME,Vendome,x,1,,\n"
    "640,900,0000000900,MID,Mid Co,x,1,,\n"
    "3,30,0000000030,BIG,Big Co,x,1,excluded: wrong mcap,\n"
)


def req(ticker, cid, rows):
    return f"# Certification request: {ticker} (company {cid}), 2026-12-13\n\n- sha256: `{'a' * 64}`\n- rows: {rows}\n"


class FakeConn:
    def __init__(self, rows):
        self.rows = rows
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        return self

    def fetchall(self):
        return self.rows


def setup(tmp_path, monkeypatch, files):
    (tmp_path / "ranks.csv").write_text(RANKS)
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(tmp_path / "ranks.csv"))
    d = tmp_path / "data-team/strategy/approvals/requests"
    d.mkdir(parents=True)
    for name, text in files.items():
        (d / name).write_text(text)
    return [f"data-team/strategy/approvals/requests/{n}" for n in files]


FILES = {
    "CCXI-request-2026-12-11.md": req(
        "CCXI", 4801, 13
    ),  # shell, rank 1469, 13 cells -> last
    "NEWCO-request-2026-12-12.md": req("NEWCO", 7777, 40),  # not in the rank source
    "PFE-request-2026-12-04.md": req("PFE", 1030, 506),
    "VNME-request-2026-12-12.md": req("VNME", 4606, 13),  # shell
    "MID-request-2026-12-12.md": req("MID", 900, 60),
    "BIG-request-2026-12-12.md": req(
        "BIG", 30, 400
    ),  # excluded from planning but still ranked
}


def test_files_order_rank_then_unranked_then_small_shells(tmp_path, monkeypatch):
    paths = setup(tmp_path, monkeypatch, FILES)
    conn = FakeConn(
        [
            (4801, "6770", "Shell Companies"),
            (4606, "3569", "Shell Companies"),
            (1030, "2834", "Drugs"),
            (900, "6770", "Shell Companies"),
            (30, "3571", "Hardware"),
            (7777, "1000", "Mining"),
        ]
    )
    got = cq.order_files(paths, conn, root=tmp_path)
    assert [r.ticker for r in got] == ["BIG", "PFE", "MID", "NEWCO", "CCXI", "VNME"]
    # MID is SIC 6770 but has a full template (60 cells): it keeps its rank
    assert [cq.band(r) for r in got] == [
        "1-100",
        "1-100",
        "101-1000",
        "unranked",
        "shells",
        "shells",
    ]
    assert cq.band_counts(got) == {
        "1-100": 2,
        "101-1000": 1,
        "1001-5000": 0,
        "unranked": 1,
        "shells": 2,
    }


def test_files_without_database_still_rank_ordered(tmp_path, monkeypatch):
    paths = setup(tmp_path, monkeypatch, FILES)
    got = cq.order_files(paths, None, root=tmp_path)
    assert [r.ticker for r in got] == ["BIG", "PFE", "MID", "CCXI", "VNME", "NEWCO"]


def test_shell_boundary_and_classes():
    assert cq.is_shell("6770", None) and cq.is_shell("3569", "Shell Companies")
    assert not cq.is_shell("6199", "Education & Training Services")
    assert cq.Request("S", 2000, 14, True).shell_last
    assert not cq.Request("S", 2000, 15, True).shell_last
    assert cq.Request(
        "S", 2000, None, True
    ).shell_last  # unreadable request: treated as a small shell
    assert not cq.Request("N", 2000, 5, False).shell_last
    assert cq.band(cq.Request("A", 100, 9, False)) == "1-100"
    assert cq.band(cq.Request("A", 101, 9, False)) == "101-1000"
    assert cq.band(cq.Request("A", 1001, 9, False)) == "1001-5000"


def test_open_requests_query_order(tmp_path, monkeypatch):
    paths = setup(tmp_path, monkeypatch, FILES)
    p = {Path(x).name.split("-")[0]: x for x in paths}
    conn = FakeConn(
        [
            (50, "CCXI", p["CCXI"], 4801, "3569", "Shell Companies"),
            (51, "VNME", p["VNME"], 4606, "6770", "Shell Companies"),
            (26, "PFE", p["PFE"], 1030, "2834", "Drug Manufacturers - General"),
            (60, "MID", p["MID"], 900, "6770", "Shell Companies"),
            (61, "GONE", None, None, None, None),
        ]
    )
    got = cq.open_requests(conn, root=tmp_path)
    assert [r.ticker for r in got] == ["PFE", "MID", "GONE", "CCXI", "VNME"]
    assert "status = 'open'" in conn.sql[0]


def test_cli_files_prints_draw_order(tmp_path, monkeypatch, capsys):
    paths = setup(tmp_path, monkeypatch, FILES)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SCROONER_DATABASE_URL", raising=False)
    monkeypatch.setattr(cq.cohort, "ROOT", tmp_path)
    assert cq.main(["files", *paths]) == 0
    out = capsys.readouterr().out.split()
    assert [Path(x).name.split("-")[0] for x in out] == [
        "BIG",
        "PFE",
        "MID",
        "CCXI",
        "VNME",
        "NEWCO",
    ]
