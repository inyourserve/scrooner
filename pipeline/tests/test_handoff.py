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


# ---- writers (rule handoff.storage@1)

ON = {"SCROONER_RULES_ENABLED": "handoff.storage@1"}
WRITERS = {
    "resolver-data-refresh.yml": "refresh",
    "top100-flow.yml": "publish",
    "pipeline-orchestrator.yml": "publish",
    "tag-library-learn.yml": "commit",
}


def repo_with(tmp_path, files):
    def git(*a):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    for set_name, ticker, text in files:
        git_file(tmp_path, set_name, ticker, text)
    (tmp_path / "keep").write_text("k")
    git("add", "-A")
    git("commit", "-qm", "base")
    return git


def test_the_rule_is_off_by_default_and_git_mode_writes_the_file(tmp_path, store):
    src = tmp_path / "new.csv"
    src.write_text("x\n1\n")
    assert handoff.writer_mode(tmp_path, "open-shown", {}) == "git"
    paths = handoff.write(tmp_path, "open-shown", "AAA.csv", src, {})
    assert paths == [f"{OPEN}/AAA.csv"] and not store.objects
    assert (tmp_path / OPEN / "AAA.csv").read_text() == "x\n1\n"
    assert handoff.write(tmp_path, "open-shown", "AAA.csv", None, {}) == paths
    assert handoff.write(tmp_path, "open-shown", "AAA.csv", None, {}) == []


def test_storage_mode_uploads_then_points_and_removal_is_a_tombstone(tmp_path, store):
    repo_with(tmp_path, [("open-shown", "AAA", "old\n")])
    src = tmp_path / "new.csv"
    src.write_text("x\n1\n")
    pointed = "data-team/strategy/handoff/open-shown/AAA.csv.json"
    assert handoff.write(tmp_path, "open-shown", "AAA.csv", src, ON) == [pointed]
    ptr = handoff.pointer(tmp_path, "open-shown", "AAA.csv")
    assert ra.get_object(ptr["sha256"], tmp_path) == b"x\n1\n" and ptr["bytes"] == 4
    assert handoff.write(tmp_path, "open-shown", "AAA.csv", src, ON) == []  # same
    removed = handoff.write(tmp_path, "open-shown", "AAA.csv", None, ON)
    assert removed == [pointed, f"{OPEN}/AAA.csv"]  # the git copy goes too
    assert not handoff.exists(tmp_path / OPEN / "AAA.csv")


def test_a_failed_upload_leaves_the_manifest_unchanged(tmp_path, store, monkeypatch):
    git_file(tmp_path, "resolver", "AAA", rows("AAA"))
    git_file(tmp_path, "resolver", "BBB", rows("BBB"))
    real = ra._put

    def put(path, blob):
        if ra.hashlib.sha256(rows("BBB").encode()).hexdigest() in path:
            raise OSError("upload refused")
        real(path, blob)

    monkeypatch.setattr(ra, "_put", put)
    with pytest.raises(OSError):
        handoff.publish(tmp_path, "resolver", ["AAA.csv", "BBB.csv"])
    assert handoff.pointers(tmp_path, "resolver") == {}


def test_publish_records_the_rules_version(tmp_path, store):
    git_file(tmp_path, "resolver", "AAA", rows("AAA"))
    handoff.publish(tmp_path, "resolver", ["AAA.csv"])
    ptr = handoff.pointer(tmp_path, "resolver", "AAA.csv")
    assert ptr["rules_version"] == "resolver-all110-.5"


def test_a_git_writer_is_refused_once_the_manifest_holds_files(tmp_path, store):
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    with pytest.raises(RuntimeError, match="is off for this writer"):
        handoff.writer_mode(tmp_path, "resolver", {})
    assert handoff.writer_mode(tmp_path, "resolver", ON) == "storage"


def test_dirty_finds_new_changed_and_ignored_output(tmp_path, store):
    repo_with(tmp_path, [("resolver", "AAA", rows("AAA")), ("resolver", "BBB", "b\n")])
    assert handoff.dirty(tmp_path, "resolver") == []
    git_file(tmp_path, "resolver", "BBB", rows("BBB"))
    git_file(tmp_path, "resolver", "NEW", rows("NEW"))
    assert handoff.dirty(tmp_path, "resolver") == ["BBB.csv", "NEW.csv"]
    (tmp_path / ".gitignore").write_text(f"{RES}/\n")  # after the cutover
    assert handoff.dirty(tmp_path, "resolver") == ["BBB.csv", "NEW.csv"]
    handoff.publish(tmp_path, "resolver", handoff.dirty(tmp_path, "resolver"))
    assert handoff.dirty(tmp_path, "resolver") == []
    git_file(tmp_path, "resolver", "NEW", rows("NEW", value="2"))
    assert handoff.dirty(tmp_path, "resolver") == ["NEW.csv"]


def test_the_refresh_sees_its_output_when_the_directory_is_ignored(tmp_path, store):
    spec = importlib.util.spec_from_file_location(
        "handoff_data_refresh_w",
        ROOT / "data-team/tags/line_map/tools/data_refresh.py",
    )
    refresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(refresh)
    repo_with(tmp_path, [])
    (tmp_path / ".gitignore").write_text(f"{RES}/\n")
    held(tmp_path, "resolver", "AAA", rows("AAA"))
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "p"],
        cwd=tmp_path,
        check=True,
    )
    handoff.hydrate(tmp_path)
    assert refresh.output_changed(tmp_path) is False
    git_file(tmp_path, "resolver", "AAA", rows("AAA", value="2"))
    assert refresh.output_changed(tmp_path) is True


def test_orchestrator_publish_commits_the_pointer_not_the_file(
    tmp_path, store, monkeypatch
):
    repo = tmp_path / "repo"
    repo.mkdir()
    repo_with(repo, [("open-shown", "GONE", "x\n")])
    for cid, ticker, n in (("7", "AAA", 1), ("8", "GONE", 0)):
        pub = tmp_path / f"parts/s/publish_c{cid}"
        pub.mkdir(parents=True)
        (pub / "open-shown.json").write_text(json.dumps({"ticker": ticker, "open": n}))
        (pub / "open-shown.csv").write_text("cell\nx\n")
    monkeypatch.setenv("SCROONER_RULES_ENABLED", "handoff.storage@1")
    paths = script("orchestrator_publish").apply(repo, tmp_path / "parts")
    assert paths == [
        "data-team/strategy/handoff/open-shown/AAA.csv.json",
        "data-team/strategy/handoff/open-shown/GONE.csv.json",
        f"{OPEN}/GONE.csv",
    ]
    subprocess.run(["git", "add", "--", *paths], cwd=repo, check=True)


def test_every_writer_job_carries_the_same_switch_and_goes_through_the_accessor():
    values = {}
    for name, job in WRITERS.items():
        body = (ROOT / ".github/workflows" / name).read_text()
        text = body.split(f"\n  {job}:\n", 1)[1]
        text = re.split(r"(?m)^  (?=[A-Za-z0-9_-]+:\s*$)", text)[0]
        values[name] = re.findall(r"SCROONER_RULES_ENABLED: (\S+)", text)
        assert "handoff.py" in text or "orchestrator_publish.py" in text, name
    assert len({tuple(v) for v in values.values()}) == 1, values
    assert all(len(v) == 1 for v in values.values()), values
    # no workflow commits a file of either set around the accessor
    for wf in (ROOT / ".github/workflows").glob("*.yml"):
        code = "\n".join(
            ln for ln in wf.read_text().splitlines() if not ln.lstrip().startswith("#")
        )
        for line in code.splitlines():
            if re.search(
                r"git (add|rm)\b.*(line_map/resolver|L/resolver|open-shown)", line
            ):
                assert (
                    '"$SINK" != git' in line or "git add $L/resolver/*.csv" in line
                ), (
                    wf.name,
                    line,
                )


def test_the_learner_copy_loads_without_the_pipeline_package(tmp_path):
    """tag-library-auto-rebuild runs the library tests with a plain python (no scrooner_pipeline installed), and the
    learner's test runs a copy of the script from a temp directory: a module-level import of the accessor broke it."""
    copy = tmp_path / "l.py"
    copy.write_text((ROOT / "data-team/tags/library/learn_from_filings.py").read_text())
    run = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            "import runpy, sys; runpy.run_path(sys.argv[1])",
            str(copy),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr


# ---- the transport: kept-alive reads, retried uploads


@pytest.fixture
def server(monkeypatch):
    """A local Storage stand-in: counts connections; `fail` holds the statuses to answer before serving."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    state = type("S", (), {"objects": {}, "fail": [], "connections": 0, "gets": 0})()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            state.connections += 1
            super().setup()

        def answer(self, status, body=b""):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            state.gets += 1
            if state.fail:
                return self.answer(state.fail.pop(0))
            path = self.path.removeprefix("/storage/v1/object/")
            if path not in state.objects:
                return self.answer(404)
            self.answer(200, state.objects[path])

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if state.fail:
                return self.answer(state.fail.pop(0))
            state.objects[self.path.removeprefix("/storage/v1/object/")] = body
            self.answer(200)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("SUPABASE_URL", f"http://127.0.0.1:{httpd.server_port}")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setattr(ra.time, "sleep", lambda s: None)
    ra._local.__dict__.clear()
    yield state
    httpd.shutdown()
    httpd.server_close()


def test_reads_share_one_connection_and_a_503_is_retried(tmp_path, server):
    a, b = ra.put_object(b"a\n"), ra.put_object(b"b\n")
    ra._local.__dict__.clear()
    server.connections = server.gets = 0
    server.fail = [503]
    assert ra.get_object(a, tmp_path) == b"a\n"
    assert ra.get_object(b, tmp_path) == b"b\n"
    assert server.gets == 3 and server.connections == 1


def test_a_404_is_not_retried(tmp_path, server):
    with pytest.raises(RuntimeError, match="404"):
        ra.get_object("0" * 64, tmp_path)
    assert server.gets == 1


def test_an_upload_survives_a_503(tmp_path, server):
    server.fail = [503]
    digest = ra.put_object(b"x\n")
    assert ra.object_path(digest) in server.objects
    server.fail = [503, 503, 503]
    with pytest.raises(OSError):
        ra.put_object(b"y\n")
