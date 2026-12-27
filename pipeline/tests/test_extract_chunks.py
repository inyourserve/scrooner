"""Splitting the standard extract for the data branch (scripts/ci/extract_chunks.py, commit_extract.sh). No database."""
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("extract_chunks", ROOT / "scripts/ci/extract_chunks.py")
ec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ec)

NAMES = ['filings', 'notefacts', 'memberfacts', 'compfacts', 'zlines', 'clines', 'lentity']


def _extract(d):
    """A small extract written as standard_run.assemble and the manifest step write it."""
    d.mkdir(parents=True)
    data = {n: {} for n in NAMES}
    data['filings'] = [{'a': f'{i}', 'lines': 'é|"x", y ' * 20, 'n': 1.5} for i in range(30)]
    data['notefacts'] = {f'acc-{i}': 'tag|4|1.0~' * 20 for i in range(30)}
    files = {}
    for n, v in data.items():
        raw = json.dumps(v).encode()
        (d / f'{n}.json').write_bytes(raw)
        files[f'{n}.json'] = dict(rows=len(v), sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
    (d / 'manifest.json').write_text(json.dumps(dict(run_id='7', code_sha='abc', files=files)))
    return {n: (d / f'{n}.json').read_bytes() for n in NAMES}


def test_round_trip_parts_are_valid_json_under_the_limit(tmp_path):
    want = _extract(tmp_path / 'e')
    chunks = ec.split_dir(tmp_path / 'e', max_bytes=1500)
    assert sorted(chunks) == ['filings.json', 'notefacts.json']
    for name, entry in chunks.items():
        assert not (tmp_path / 'e' / name).exists() and len(entry['parts']) > 2
        pieces = []
        for part in entry['parts']:
            raw = (tmp_path / 'e' / part['name']).read_bytes()
            assert len(raw) == part['bytes'] <= 1500
            pieces.append(json.loads(raw))
        assert sum(len(p) for p in pieces) == len(json.loads(want[name[:-5]]))
    assert ec.read_bytes(tmp_path / 'e', 'filings.json') == want['filings']
    r = subprocess.run([sys.executable, str(ROOT / 'scripts/ci/extract_chunks.py'), 'join', str(tmp_path / 'e')],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert {n: (tmp_path / 'e' / f'{n}.json').read_bytes() for n in NAMES} == want


def test_small_files_are_untouched(tmp_path):
    want = _extract(tmp_path / 'e')
    manifest = (tmp_path / 'e/manifest.json').read_bytes()
    assert ec.split_dir(tmp_path / 'e') == {}
    assert ec.join_dir(tmp_path / 'e') == []
    assert (tmp_path / 'e/manifest.json').read_bytes() == manifest
    assert ec.read_bytes(tmp_path / 'e', 'filings.json') == want['filings']


def test_a_changed_part_fails(tmp_path):
    _extract(tmp_path / 'e')
    ec.split_dir(tmp_path / 'e', max_bytes=1500)
    part = tmp_path / 'e/filings.part002.json'
    part.write_bytes(part.read_bytes().replace(b'1.5', b'2.5', 1))
    with pytest.raises(SystemExit, match='filings.part002.json has the wrong sha256'):
        ec.join_dir(tmp_path / 'e')
    assert not (tmp_path / 'e/filings.json').exists()


def test_parts_listed_in_the_wrong_order_fail_on_the_whole_hash(tmp_path):
    _extract(tmp_path / 'e')
    ec.split_dir(tmp_path / 'e', max_bytes=1500)
    m = json.loads((tmp_path / 'e/manifest.json').read_text())
    m['chunks']['filings.json']['parts'].reverse()
    (tmp_path / 'e/manifest.json').write_text(json.dumps(m))
    with pytest.raises(SystemExit, match='reassembled sha256 differs'):
        ec.join_dir(tmp_path / 'e')


def test_a_missing_part_fails(tmp_path):
    _extract(tmp_path / 'e')
    ec.split_dir(tmp_path / 'e', max_bytes=1500)
    (tmp_path / 'e/filings.part001.json').unlink()
    with pytest.raises(SystemExit, match='filings.part001.json is missing'):
        ec.join_dir(tmp_path / 'e')


def test_split_refuses_a_file_that_differs_from_the_manifest(tmp_path):
    _extract(tmp_path / 'e')
    (tmp_path / 'e/zlines.json').write_text('{"a": 1}')
    with pytest.raises(SystemExit, match='zlines.json: sha256 differs'):
        ec.split_dir(tmp_path / 'e')


def test_commit_script_pushes_a_data_branch_that_joins_back(tmp_path):
    """The workflow's own step: commit_extract.sh from a main checkout into a bare origin."""
    want = _extract(tmp_path / 'dl')
    work, origin = tmp_path / 'work', tmp_path / 'origin.git'
    (work / 'scripts/ci').mkdir(parents=True)
    for f in ('extract_chunks.py', 'commit_extract.sh'):
        shutil.copy2(ROOT / 'scripts/ci' / f, work / 'scripts/ci' / f)

    def git(*args, cwd=work):
        return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    git('init', '-q', '--bare', str(origin), cwd=tmp_path)
    git('init', '-q', '-b', 'main')
    git('remote', 'add', 'origin', str(origin))
    env = dict(os.environ, GITHUB_REF='refs/heads/main', GITHUB_STEP_SUMMARY=str(tmp_path / 'summary'),
               GIT_CONFIG_GLOBAL=os.devnull)
    r = subprocess.run(['scripts/ci/commit_extract.sh', str(tmp_path / 'dl'), '7'], cwd=work, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    (branch,) = git('for-each-ref', '--format=%(refname:short)', 'refs/heads', cwd=origin).split()
    assert branch.startswith('data/extract-')
    git('clone', '-q', '-b', branch, str(origin), str(tmp_path / 'read'), cwd=tmp_path)
    (dest,) = (tmp_path / 'read/data-team/tags/line_map/extracts').iterdir()
    ec.join_dir(dest)
    assert {n: (dest / f'{n}.json').read_bytes() for n in NAMES} == want
    off = subprocess.run(['scripts/ci/commit_extract.sh', str(tmp_path / 'dl'), '7'], cwd=work,
                         env=dict(env, GITHUB_REF='refs/heads/x'), capture_output=True, text=True)
    assert off.returncode == 1 and 'main only' in off.stdout
