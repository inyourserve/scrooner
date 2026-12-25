"""scripts/ci/top100_changed.py on a throwaway git repo: row-level resolver diff -> company ids, caps, requests."""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/top100_changed.py"
HDR = "cik,ticker,data_point,period_end,grain,decision,value,resolver_version\n"
RES = "data-team/tags/line_map/resolver-all110-x.csv"
REQ = "data-team/strategy/approvals/requests"


def sh(cwd, *a):
    return subprocess.run(a, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, files):
    for p, t in files.items():
        f = repo / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(t)
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
    return sh(repo, "git", "rev-parse", "HEAD")


def run(repo, *a):
    return subprocess.run([sys.executable, str(SCRIPT), *a], cwd=repo, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    sh(tmp_path, "git", "init", "-q")
    (tmp_path / "s.csv").write_text("ticker,company_id\nAAA,11\nBBB,22\nCCC,33\n")
    return tmp_path


def base_rows(v="v1", bval="2"):
    return (HDR + f"1,AAA,total_assets,2020-12-31,I,mapped,1,{v}\n2,BBB,total_assets,2020-12-31,I,mapped,{bval},{v}\n"
            f"3,CCC,total_assets,2020-12-31,I,mapped,3,{v}\n")


def test_only_changed_rows_map_to_ids(repo):
    a = commit(repo, {RES: base_rows()})
    b = commit(repo, {RES: base_rows(bval="9")})
    r = run(repo, "companies", a, b, "--summary", "s.csv")
    assert r.stdout.strip() == "22", r.stderr


def test_version_bump_alone_changes_nothing(repo):
    a = commit(repo, {RES: base_rows("v1")})
    b = commit(repo, {RES: base_rows("v2")})
    assert run(repo, "companies", a, b, "--summary", "s.csv").stdout.strip() == ""


def test_added_and_removed_rows_and_new_file(repo):
    a = commit(repo, {"x": "1"})
    b = commit(repo, {RES: base_rows()})
    assert run(repo, "companies", a, b, "--summary", "s.csv").stdout.strip() == "11,22,33"
    c = commit(repo, {RES: HDR + "1,AAA,total_assets,2020-12-31,I,mapped,1,v1\n"})
    assert run(repo, "companies", b, c, "--summary", "s.csv").stdout.strip() == "22,33"


def test_ticker_rules_file_and_unknown_ticker(repo):
    a = commit(repo, {"x": "1"})
    b = commit(repo, {"data-team/tags/line_map/BBB.csv": "t\n", "data-team/tags/line_map/ZZZ.csv": "t\n",
                      "data-team/tags/line_map/rules/roles.csv": "t\n"})
    r = run(repo, "companies", a, b, "--summary", "s.csv")
    assert r.stdout.strip() == "22" and "ZZZ" in r.stderr


def test_more_than_256_companies_are_all_printed_never_an_error(repo):
    """Run 51801945964: 277 changed companies exited 3 ("exceeds the cap 256") and failed every full orchestrator plan."""
    tickers = [f"T{i:03d}" for i in range(277)]
    (repo / "s.csv").write_text("ticker,company_id\n" + "".join(f"{t},{i}\n" for i, t in enumerate(tickers)))
    a = commit(repo, {"x": "1"})
    b = commit(repo, {f"data-team/tags/line_map/{t}.csv": "t\n" for t in tickers})
    r = run(repo, "companies", a, b, "--summary", "s.csv")
    assert r.returncode == 0, r.stderr
    assert len(r.stdout.strip().split(",")) == 277 and "WARNING" not in r.stderr


def test_a_runaway_diff_warns_but_still_prints_every_company(repo):
    a = commit(repo, {"x": "1"})
    b = commit(repo, {RES: base_rows()})
    r = run(repo, "companies", a, b, "--summary", "s.csv", "--warn-above", "2")
    assert r.returncode == 0 and r.stdout.strip() == "11,22,33" and "WARNING 3 changed companies" in r.stderr


def test_zero_sha_is_refused(repo):
    a = commit(repo, {"x": "1"})
    assert run(repo, "companies", "0" * 40, a).returncode == 2


def test_requests_only_added_request_files(repo):
    a = commit(repo, {f"{REQ}/OLD-request-2026-11-15.md": "o"})
    b = commit(repo, {f"{REQ}/OLD-request-2026-11-15.md": "o2", f"{REQ}/NEW-request-2026-11-17.md": "n",
                      f"{REQ}/notes.md": "x"})
    assert run(repo, "requests", a, b).stdout.strip() == f"{REQ}/NEW-request-2026-11-17.md"


SPLIT_DIR = "data-team/tags/line_map/resolver"


def test_per_company_resolver_files_scope_the_flow(repo):
    """AUTO_FLOW_ON_RESOLVER link: only companies whose resolver/<TICKER>.csv rows changed are dispatched."""
    one = HDR + "1,AAA,total_assets,2020-12-31,I,mapped,1,v1\n"
    two = HDR + "2,BBB,total_assets,2020-12-31,I,mapped,2,v1\n"
    a = commit(repo, {f"{SPLIT_DIR}/AAA.csv": one, f"{SPLIT_DIR}/BBB.csv": two})
    b = commit(repo, {f"{SPLIT_DIR}/AAA.csv": one.replace(",v1", ",v2"), f"{SPLIT_DIR}/BBB.csv": two.replace(",2,v1", ",7,v2")})
    assert run(repo, "companies", a, b, "--summary", "s.csv").stdout.strip() == "22"
    c = commit(repo, {f"{SPLIT_DIR}/CCC.csv": HDR + "3,CCC,total_assets,2020-12-31,I,mapped,3,v2\n"})
    assert run(repo, "companies", b, c, "--summary", "s.csv").stdout.strip() == "33"
