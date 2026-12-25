#!/usr/bin/env python3
"""Bring every resolver file to the current rules from the STORED standard extracts (.github/workflows/resolver-rediff.yml).
A rules release changes no filing fact, so no new database extract is needed: one job per stored extract runs
data_refresh.py prepare + resolve, and one job at the end gates everything and commits once.

  plan  --artifacts DIR     DIR/<extract run id>/{manifest.json,filings.json,made_at}; reads DATABASE_URL (read-only) for
                            who owns which filing today and when it was loaded -> {version, matrix:[{extract, tickers}], left:{ticker: why}}
  part  --work W --out DIR  one matrix job's result: ran.json + the changed files
  apply --work W --parts DIR --base SHA --version V --run-id N   overlay the parts on the current checkout; a company with a
                            new oracle BAD cell is put back and recorded, the rest goes on to the tests and the gate
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import data_refresh as dr  # noqa: E402
from scrooner_pipeline.common import handoff  # noqa: E402
from scrooner_pipeline.orchestrator import ownership, refusals  # noqa: E402
from scrooner_pipeline.orchestrator.versions import behind_rules, record_checked, rules_number  # noqa: E402

JOB_SIZE = 150


def load_extracts(artifacts: Path) -> dict[int, dict[str, dict[str, str]]]:
    """extract run id -> cik -> {accession: period}."""
    out = {}
    for d in Path(artifacts).iterdir():
        if not (d / 'filings.json').is_file(): continue
        by: dict[str, dict[str, str]] = {}
        for f in json.loads((d / 'filings.json').read_text()):
            by.setdefault(str(f['cik']).zfill(10), {})[f['a']] = f.get('p') or ''
        out[int(d.name)] = by
    return out


def made_times(artifacts: Path) -> dict:
    """extract run id -> when the run was created (the workflow writes it beside the artifact's files)."""
    return {int(d.name): dr.made_at((d / 'made_at').read_text())
            for d in Path(artifacts).iterdir() if (d / 'made_at').is_file()}


def plan(own, extracts, made, todo, files) -> tuple[dict[int, list[str]], dict[str, str]]:
    """files: ticker -> (cik, cited accessions). Each company of `todo` gets the newest extract that (a) still matches who
    owns which filing, (b) holds every filing its file cites that is still its own, and (c) has no filing the resolver has
    never seen (that needs sec.gov evidence: the normal refresh does it). The others are left, with the reason."""
    known = {a for _, cited in files.values() for a in cited}
    jobs: dict[int, list[str]] = {}
    left = {}
    for t in sorted(todo):
        cik, cited = files[t]
        keep = cited - own.not_theirs(cik, cited)
        why, reason = 'no stored extract holds the company', None
        for run in sorted(extracts, reverse=True):
            got = extracts[run].get(cik)
            if not got: continue
            why = own.stale_extract(cik, got, made.get(run)) or (
                'the extract lacks a filing the file cites' if keep - set(got) else
                'the extract holds a filing new to the resolver' if set(got) - known else None)
            if why is None:
                jobs.setdefault(run, []).append(t); break
            reason = reason or why   # report the newest extract's reason
        if why: left[t] = reason or why
    return jobs, left


def resolver_cited(rdir: Path) -> dict[str, tuple[str, set]]:
    ciks = dr.ticker_ciks(rdir)
    return {t: (c, ownership.cited(rdir / f'{t}.csv')) for t, c in ciks.items()}


def cmd_plan(a):
    import os

    import psycopg
    repo = Path(a.repo)
    rdir = dr.resolver_dir(repo)
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        conn.read_only = True
        own = ownership.load(conn)
    files = resolver_cited(rdir)
    moved = ownership.moved(own, {t: (c, rdir / f'{t}.csv') for t, (c, _) in files.items()})
    todo = behind_rules(files, repo) | set(moved)
    if a.tickers: todo &= {t.strip() for t in a.tickers.split(',')}
    jobs, left = plan(own, load_extracts(Path(a.artifacts)), made_times(Path(a.artifacts)), todo, files)
    matrix = [{'extract': str(run), 'tickers': ','.join(ts[i:i + JOB_SIZE])}
              for run, ts in sorted(jobs.items(), reverse=True) for i in range(0, len(ts), JOB_SIZE)]
    version = dr.next_version((repo / 'data-team/tags/line_map/CHANGELOG.md').read_text())
    print(json.dumps(dict(version=version, matrix=matrix, companies=sum(map(len, jobs.values())), moved=moved, left=left)))


def cmd_part(a):
    repo, work, out = Path(a.repo), Path(a.work), Path(a.out)
    rdir = dr.resolver_dir(repo)
    ran = [t for t in json.loads((work / 'scope.json').read_text())['tickers'] if (rdir / f'{t}.csv').is_file()]
    changed = json.loads((work / 'changed.json').read_text())
    (out / 'files').mkdir(parents=True, exist_ok=True)
    for t in changed['changed']:
        shutil.copyfile(rdir / f'{t}.csv', out / 'files' / f'{t}.csv')
    (out / 'ran.json').write_text(json.dumps(dict(ran=ran, changed=changed['changed'], values_changed=changed['values_changed'])))


def read_parts(parts: Path):
    ran, new = [], {}
    for f in sorted(Path(parts).glob('*/ran.json')):
        d = json.loads(f.read_text())
        ran += d['ran']
        new.update({t: f.parent / 'files' / f'{t}.csv' for t in d['changed']})
    return ran, new


def moved_on(repo: Path, base: str, tickers) -> set[str]:
    """Companies whose file changed on main since the plan (another refresh): their part is out of date."""
    def show(t):
        r = subprocess.run(['git', 'show', f'{base}:{handoff.POINTERS}/resolver/{t}.csv.json'], cwd=repo, capture_output=True, text=True, check=False)
        return json.loads(r.stdout) if r.returncode == 0 else None
    return {t for t in tickers if show(t) != handoff.pointer(repo, 'resolver', f'{t}.csv')}


def apply_parts(rdir: Path, before: Path, ran, new, reads) -> tuple[list[str], list[str], dict, dict, dict]:
    """Overlay the parts; put back every company that adds an oracle BAD cell. -> ran, changed, before, after, refused."""
    for t, p in new.items():
        shutil.copyfile(p, rdir / f'{t}.csv')
    o0, o1 = dr.oracle(before, reads), dr.oracle(rdir, reads)
    refused = {}
    for cell in sorted(set(o1['bad_cells']) - set(o0['bad_cells'])):
        t = cell.split('|')[0]
        if t in new:
            refused.setdefault(t, 'oracle BAD rose: ' + cell)
    for t in refused:
        shutil.copyfile(before / f'{t}.csv', rdir / f'{t}.csv')
    if refused: o1 = dr.oracle(rdir, reads)
    return [t for t in ran if t not in refused], sorted(t for t in new if t not in refused), o0, o1, refused


def cmd_apply(a):
    repo, work = Path(a.repo), Path(a.work)
    rdir, rules = dr.resolver_dir(repo), repo / 'data-team/tags/line_map/rules'
    work.mkdir(parents=True, exist_ok=True)
    ran, new = read_parts(Path(a.parts))
    late = moved_on(repo, a.base, ran)
    ran, new = [t for t in ran if t not in late], {t: p for t, p in new.items() if t not in late}
    handoff.files(rdir)
    before = work / 'before'
    shutil.rmtree(before, ignore_errors=True); shutil.copytree(rdir, before)
    fixes = sorted(str(p) for p in (repo / 'data-team/strategy/open-shown-fixes').glob('*.csv'))
    kept, _ = dr.filing_reads.import_files(str(rdir), fixes)
    ran, changed, o0, o1, refused = apply_parts(rdir, before, ran, new, dr.latest_value_reads(fixes))
    cells = rules / 'filing_read_cells.csv'
    old = dr.read_csv(cells) if cells.exists() else []
    dr._write_csv(cells, dr.merge_cells(old, [{k: ('' if v is None else str(v)) for k, v in r.items()} for r in kept], ran),
                  dr.filing_reads.OUT_COLS)
    record_checked(ran, rules_number(a.version), repo)
    refusals.clear(ran, repo)
    if refused: refusals.record(refused, a.run_id, repo)
    nvals = sum(json.loads(f.read_text())['values_changed'] for f in Path(a.parts).glob('*/ran.json'))
    json.dump(dict(before=o0, after=o1), open(work / 'oracle.json', 'w'))
    json.dump(dict(changed=changed, values_changed=nvals), open(work / 'changed.json', 'w'))
    json.dump(dict(tickers=ran), open(work / 'scope.json', 'w'))
    print(json.dumps(dict(ran=len(ran), changed=len(changed), refused=sorted(refused), skipped_changed_on_main=sorted(late),
                          oracle_bad=[o0['bad'], o1['bad']])))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('plan', 'part', 'apply'):
        s = sub.add_parser(name)
        s.add_argument('--repo', default=str(dr.REPO))
        for opt in ('--artifacts', '--tickers', '--work', '--out', '--parts', '--base', '--version', '--run-id'):
            s.add_argument(opt, default='')
    a = ap.parse_args(argv)
    globals()['cmd_' + a.cmd](a)


if __name__ == '__main__':
    main()
