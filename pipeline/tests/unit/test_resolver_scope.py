"""A per-company job opens only its own resolver files (SCROONER_RESOLVER_SCOPE): parsing all 4,797 files (1 GB) on every
pass was the slowest part of every orchestrator item (2026-12-25)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from scrooner_pipeline.mapper import derived_cells, docmap_loader
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper import structural_direct as sd
from scrooner_pipeline.mapper import structural_loader as sl
from scrooner_pipeline.orchestrator import cohort, stages

HEAD = "cik,ticker,data_point,period_end,grain,nodes,calc_check,accession,resolver_version\n"
ROW_CIK = re.compile(rb"^(\d{1,10}),", re.MULTILINE)


def files(root: Path) -> Path:
    d = root / "resolver"
    d.mkdir()
    for ticker, cik in (
        ("AAA", "0000000001"),
        ("BBB", "0000000002"),
        ("CCC", "0000000003"),
    ):
        (d / f"{ticker}.csv").write_text(
            HEAD + f"{cik},{ticker},revenue,2025-12-31,FY,,ok,{cik}-25-000001,v1\n"
        )
    return d


def tickers(root: Path) -> list[str]:
    return [r["ticker"] for r in rf.iter_rows(root)]


def test_unscoped_reads_everything(tmp_path, monkeypatch):
    monkeypatch.delenv(rf.SCOPE_ENV, raising=False)
    files(tmp_path)
    assert tickers(tmp_path) == ["AAA", "BBB", "CCC"]


def test_scope_by_cik_or_ticker(tmp_path, monkeypatch):
    files(tmp_path)
    # an unpadded CIK and a ticker; BBB is not in scope
    monkeypatch.setenv(rf.SCOPE_ENV, "1,CCC")
    assert tickers(tmp_path) == ["AAA", "CCC"]
    # a file named by another listing than the scoped ticker is found by its CIK
    monkeypatch.setenv(rf.SCOPE_ENV, "0000000002,OTHER")
    assert tickers(tmp_path) == ["BBB"]


def test_a_company_without_a_file_reads_nothing_and_never_falls_back(
    tmp_path, monkeypatch
):
    d = files(tmp_path)
    (tmp_path / "resolver-all110-2026-01-01.csv").write_text(
        HEAD + "9,ZZZ,revenue,,FY,,,,v0\n"
    )
    monkeypatch.setenv(rf.SCOPE_ENV, "0000000009")
    assert tickers(tmp_path) == []
    assert rf.resolver_source(tmp_path) == d


def test_a_scoped_file_that_cannot_be_read_errors(tmp_path, monkeypatch):
    """Listed but unreadable: an error, never a silent skip (matched by CIK here, by ticker stem in the second case)."""
    d = files(tmp_path)
    listed = rf.split_files(tmp_path)
    (d / "BBB.csv").unlink()
    monkeypatch.setenv(rf.SCOPE_ENV, "0000000002")
    with pytest.raises(FileNotFoundError):
        rf.scoped(listed)
    monkeypatch.setenv(rf.SCOPE_ENV, "BBB")
    assert d / "BBB.csv" in rf.scoped(listed)  # kept by name, so the reader opens it
    monkeypatch.setattr(sl, "role_stmts", lambda path: {})
    monkeypatch.setattr(Path, "glob", lambda self, pattern: iter(listed))
    with pytest.raises(FileNotFoundError):
        sl.read_claims(d)


def test_committed_resolver_files_each_belong_to_one_company():
    """scoped() matches a file by its ticker name or its FIRST row's CIK. A file holding a second company's rows, or a
    second file for one company starting with another CIK, would be dropped from that company's job without an error.
    So on the committed directory: every row of a file carries one non-empty CIK, and no CIK has two files."""
    owner: dict[str, str] = {}
    bad: list[str] = []
    for p in rf.split_files():
        # a line scan, not a csv parse (1 GB): cik is the first column and every row starts with it
        data = p.read_bytes()
        assert data.startswith(b"cik,"), p.name
        ciks = {c.decode().zfill(10) for c in set(ROW_CIK.findall(data))}
        if len(ciks) != 1 or "0000000000" in ciks:
            bad.append(f"{p.name}: {sorted(ciks)[:3]}")
            continue
        (cik,) = ciks
        if owner.setdefault(cik, p.name) != p.name:
            bad.append(f"{p.name}: CIK {cik} also in {owner[cik]}")
    assert not bad, bad[:20]


def test_loader_and_claim_readers_are_scoped(tmp_path, monkeypatch):
    d = files(tmp_path)
    opened = []
    real = Path.open

    def spy(self, *a, **k):
        opened.append(self.stem)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "open", spy)
    monkeypatch.setenv(rf.SCOPE_ENV, "0000000002")
    assert sl.read_claims(d)[2]["files_read"] == 1
    derived_cells._gp_claims(str(d), rf.company_scope())
    assert set(opened) == {"BBB"}


def test_claim_cache_follows_the_scope(tmp_path, monkeypatch):
    d = files(tmp_path)
    seen = []
    monkeypatch.setattr(
        sl, "read_claims", lambda p: (seen.append(rf.company_scope()), ([], [], {}))[1]
    )
    sd._claims_by_cik.cache_clear()
    for scope in ("1", "2", "2"):
        monkeypatch.setenv(rf.SCOPE_ENV, scope)
        sd._claims_by_cik(str(d), rf.company_scope())
    sd._claims_by_cik.cache_clear()
    assert seen == ["1", "2"]


def test_stage_env_scopes_the_child_to_the_company():
    m = cohort.Member(7, "AAA", 1, "0000000001")
    assert stages.resolver_scope(m) == {rf.SCOPE_ENV: "0000000001,AAA"}


def test_flow_script_scopes_the_job_before_any_reader():
    text = (Path(__file__).parents[3] / "scripts/top100_flow.sh").read_text()
    scope = text.index('export SCROONER_RESOLVER_SCOPE="$CIKS,')
    assert (
        scope
        < text.index("jobs.map docmap-load")
        < text.index("jobs.map structural-load")
    )


def test_docmap_load_without_docmaps_never_scans_the_tag_map(monkeypatch):
    class Cursor:
        description: list = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            return self

        def fetchall(self):
            return []

    class Conn:
        def cursor(self):
            return Cursor()

    monkeypatch.setattr(
        docmap_loader,
        "global_candidates",
        lambda conn: (_ for _ in ()).throw(AssertionError("scanned company_tag_map")),
    )
    assert docmap_loader.load(Conn(), [], extend_eras=True)["files"] == 0


def test_proof_only_runs_both_children_scoped(tmp_path):
    m = cohort.Member(7, "AAA", 1, "0000000001")
    envs = []

    def run(cmd, *, log, env=None, cwd=None, timeout=0):
        if env is not None:
            envs.append(env)
        return 0, "cell-proof: {}"

    runner = stages.FlowRunner(None, {m.cik: m}, tmp_path, root=tmp_path, run=run)
    runner.proof_only(SimpleNamespace(cik=m.cik, versions={"proof_only": True}))
    assert [e[rf.SCOPE_ENV] for e in envs] == [
        "0000000001,AAA"
    ] * 2  # proof, then the coverage export
