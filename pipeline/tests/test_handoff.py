"""common/handoff.py: the resolver / open-shown sets read from Storage by a git manifest, with the git file as the
fallback for a company that has no manifest entry. Fake storage backend; no network."""

import csv
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scrooner_pipeline.certification import exception_queue
from scrooner_pipeline.common import handoff
from scrooner_pipeline.common import repo_archive as ra
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.orchestrator import producers, versions

ROOT = Path(__file__).resolve().parents[2]
RES, OPEN = handoff.SETS["resolver"], handoff.SETS["open-shown"]
HDR = "cik,ticker,data_point,period_end,grain,decision,value,resolver_version\n"


def rows(ticker, value="1", version="resolver-all110-.5"):
    return HDR + f"1,{ticker},revenue,2024-12-31,FY,mapped,{value},{version}\n"


@pytest.fixture
def store(monkeypatch):
    objects, gets = {}, []

    def get(path):
        gets.append(path)
        if path not in objects:
            raise OSError(f"no such object {path}")
        return objects[path]

    monkeypatch.setattr(ra, "_put", lambda p, b: objects.__setitem__(p, b))
    monkeypatch.setattr(ra, "_get", get)
    monkeypatch.setattr(ra.time, "sleep", lambda s: None)
    handoff._logged.clear()
    return type("Store", (), {"objects": objects, "gets": gets})


def git_file(root, set_name, ticker, text):
    f = root / handoff.SETS[set_name] / f"{ticker}.csv"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def held(root, set_name, ticker, text):
    """A company the manifest holds: its object in the store and its pointer in git."""
    body = text.encode()
    digest = ra.put_object(body)
    p = handoff.pointer_path(root, set_name, f"{ticker}.csv")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"sha256": digest, "bytes": len(body)}))
    return digest


def tombstone(root, set_name, ticker):
    p = handoff.pointer_path(root, set_name, f"{ticker}.csv")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"deleted": true}')


def test_objects_are_compressed_content_addressed_and_downloaded_once(tmp_path, store):
    body = b"a,b\n" * 1000
    digest = ra.put_object(body)
    assert digest == hashlib.sha256(body).hexdigest()
    (path,) = store.objects
    assert path == f"repo-archive/cas/{digest[:2]}/{digest}.gz"
    assert len(store.objects[path]) < len(body) / 10
    store.gets.clear()
    assert ra.get_object(digest, tmp_path) == body
    assert ra.get_object(digest, tmp_path) == body
    assert len(store.gets) == 1


def test_a_missing_or_tampered_object_raises(tmp_path, store):
    digest = held(tmp_path, "resolver", "AAA", rows("AAA"))
    git_file(tmp_path, "resolver", "BBB", rows("BBB"))
    (path,) = store.objects
    blob = store.objects.pop(path)
    with pytest.raises(RuntimeError, match="could not be read"):
        handoff.files(tmp_path / RES)  # never a set with AAA silently left out
    with pytest.raises(RuntimeError, match="could not be read"):
        handoff.hydrate(tmp_path)
    store.objects[path] = blob[:-4] + b"xxxx"
    with pytest.raises(RuntimeError):
        ra.get_object(digest, tmp_path)
    assert not (tmp_path / RES / "AAA.csv").exists()


def test_files_is_the_manifest_plus_git_fallback(tmp_path, store, capsys):
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    git_file(tmp_path, "resolver", "BBB", rows("BBB"))
    git_file(tmp_path, "resolver", "GONE", rows("GONE"))
    tombstone(tmp_path, "resolver", "GONE")
    got = handoff.files(tmp_path / RES)
    assert [p.name for p in got] == ["AAA.csv", "BBB.csv"]
    assert got[0].read_text() == rows("AAA")
    assert "resolver: 1 files have no manifest entry" in capsys.readouterr().err


def test_a_present_file_is_not_overwritten_by_a_read(tmp_path, store, capsys):
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    f = git_file(tmp_path, "resolver", "AAA", rows("AAA", value="12345"))
    assert handoff.ensure(f).read_text() == rows("AAA", value="12345")
    assert handoff.files(tmp_path / RES)[0].read_text() == rows("AAA", value="12345")
    assert "differs from the manifest" in capsys.readouterr().err


def test_hydrate_makes_the_tree_equal_the_manifest_and_counts(tmp_path, store):
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    held(tmp_path, "resolver", "BBB", rows("BBB"))
    git_file(tmp_path, "resolver", "AAA", rows("AAA", value="stale"))
    git_file(tmp_path, "resolver", "CCC", rows("CCC"))
    git_file(tmp_path, "open-shown", "DDD", "x\n")
    tombstone(tmp_path, "open-shown", "DDD")
    out = handoff.hydrate(tmp_path)
    assert out["resolver"] == {
        "from_store": 2,
        "unchanged": 0,
        "removed": 0,
        "git_fallback": 1,
    }
    assert out["open-shown"]["removed"] == 1
    assert (tmp_path / RES / "AAA.csv").read_text() == rows("AAA")
    assert handoff.hydrate(tmp_path)["resolver"]["unchanged"] == 2


def test_an_empty_manifest_needs_no_storage_and_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_get", lambda p: pytest.fail("no storage read expected"))
    git_file(tmp_path, "resolver", "AAA", rows("AAA"))
    assert [p.name for p in handoff.files(tmp_path / RES)] == ["AAA.csv"]
    assert handoff.hydrate(tmp_path)["resolver"]["git_fallback"] == 1
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "b.csv").write_text("x")
    assert [p.name for p in handoff.files(other)] == ["b.csv"]


def test_read_at_reads_the_pointer_of_that_revision(tmp_path, store):
    def git(*a):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit():
        git("add", "-A", "data-team")
        git("commit", "-qm", "c")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git_file(tmp_path, "resolver", "AAA", rows("AAA", value="1"))
    a = commit()
    (tmp_path / RES / "AAA.csv").unlink()
    held(tmp_path, "resolver", "AAA", rows("AAA", value="2"))
    b = commit()
    tombstone(tmp_path, "resolver", "AAA")
    c = commit()
    read = lambda rev: handoff.read_at(tmp_path, rev, "resolver", "AAA.csv")
    assert (read(a), read(b), read(c)) == (
        rows("AAA", value="1"),
        rows("AAA", value="2"),
        None,
    )


# ---- the readers, on a checkout where one company exists only through the manifest


def script(name):
    spec = importlib.util.spec_from_file_location(
        f"handoff_{name}", ROOT / "scripts/ci" / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolver_readers_see_a_manifest_only_company(tmp_path, store):
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    line_map = (tmp_path / RES).parent
    assert [r["ticker"] for r in rf.iter_rows(line_map)] == ["AAA"]
    assert rf.resolver_source(line_map) == tmp_path / RES


@pytest.mark.parametrize(
    "read",
    [
        lambda root: rf.resolver_files((root / RES).parent, ["AAA"]),
        lambda root: producers.resolver_served_points("AAA", root),
        lambda root: producers.resolver_fy_rows("AAA", root),
        lambda root: versions.resolver_rows_sha("AAA", root) != "none",
    ],
    ids=["resolver_files", "served_points", "fy_rows", "rows_sha"],
)
def test_per_company_readers_fetch_it(tmp_path, store, read):
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    assert read(tmp_path)


def test_open_shown_readers_see_a_manifest_only_company(tmp_path, store):
    text = (
        "company_id,ticker,data_point,period_end,fiscal_year,class,reason_code,accession,r_page,shown_value\n"
        "7,AAA,revenue,2024-12-31,2024,OPEN,x,a,R2,1\n"
    )
    held(tmp_path, "open-shown", "AAA", text)
    assert [r.ticker for r in exception_queue.coverage_rows(tmp_path)] == ["AAA"]
    canary = script("top100_canary")
    snap = canary.snapshot([{"company_id": "7", "ticker": "AAA"}], tmp_path, "", "")
    assert snap["companies"]["7"]["open_shown"] == 1


def test_daily_drill_and_data_refresh_see_a_manifest_only_company(tmp_path, store):
    held(tmp_path, "resolver", "AAA", HDR + "1,AAA,revenue,2024-12-31,FY,mapped,1,.5\n")
    spec = importlib.util.spec_from_file_location(
        "handoff_data_refresh",
        ROOT / "data-team/tags/line_map/tools/data_refresh.py",
    )
    refresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(refresh)
    assert refresh.ticker_ciks(tmp_path / RES) == {"AAA": "0000000001"}
    drill = script("daily_drill")
    assert isinstance(drill.resolver_read_tags(str(tmp_path / RES)), set)
    assert (tmp_path / RES / "AAA.csv").is_file()


def test_top100_changed_compares_rows_across_the_move_to_storage(tmp_path, store):
    def git(*a):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit():
        git("add", "-A", "data-team", "s.csv")
        git("commit", "-qm", "c")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    (tmp_path / "s.csv").write_text("ticker,company_id\nAAA,11\nBBB,22\n")
    for t in ("AAA", "BBB"):
        git_file(tmp_path, "resolver", t, rows(t))
    a = commit()
    # both move to the manifest; only BBB's value changes
    for t, v in (("AAA", "1"), ("BBB", "9")):
        (tmp_path / RES / f"{t}.csv").unlink()
        digest = held(tmp_path, "resolver", t, rows(t, value=v))
        ra.get_object(digest, tmp_path)  # the subprocess reads the local cache
    b = commit()
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci/top100_changed.py")]
        + ["companies", a, b, "--summary", "s.csv"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.stdout.strip() == "22", run.stderr


READERS = re.compile(
    r"top100_coverage(?!_merge)|(zsh|bash) scripts/top100_flow\.sh|data_refresh\.py|\$T\b|build_library|daily_drill\.py|run_extract_sql"
    r"|exception_queue|top100_canary\.py (snapshot|compare)|top100_changed\.py companies|resolve_all"
    r"|scrooner_pipeline\.orchestrator (plan|run|work)|pytest (pipeline/tests(?!/)|data-team/tags)"
)


def test_every_job_that_reads_a_set_hydrates_it_first():
    missing = []
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        body = wf.read_text().split("\njobs:\n", 1)[1]
        jobs = re.split(r"(?m)^  (?=[A-Za-z0-9_-]+:\s*(?:#.*)?$)", body)
        for job in filter(None, jobs):
            code = "\n".join(
                ln for ln in job.splitlines() if not ln.lstrip().startswith("#")
            )
            if "actions/checkout@" not in code or "sparse-checkout" in code:
                continue
            m = READERS.search(code)
            if m and "uses: ./.github/actions/handoff-hydrate" not in code:
                missing.append(f"{wf.name}:{job.split(':')[0]} ({m.group(0)})")
    assert not missing, missing
