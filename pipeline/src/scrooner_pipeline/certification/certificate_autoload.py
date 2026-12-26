"""Certificate autoload (founder standing approval 2026-11-30, doc 02).

Selects the tickers whose LATEST registry row is PASS and whose sample hash is not the one valid hash in
analytics.display_cell_certificate, then for each: display_cert_load dry run, --apply, registry_check for that ticker.
Any failure stops the run with exit 1. Selection reuses registry_check.latest_registry; loading is display_cert_load.

    python -m scrooner_pipeline.certification.certificate_autoload [--plan-only]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from scrooner_pipeline.certification import registry_check

ROOT = Path(__file__).resolve().parents[4]
CERT_DIR = ROOT / "data-team" / "strategy" / "approvals" / "certificates"
LOAD = "scrooner_pipeline.certification.display_cert_load"
REGISTRY_PATH = "data-team/strategy/approvals/registry.csv"
IDENTITY = ROOT / "data-team" / "strategy" / "approvals" / "autoload-approver.json"


def identity() -> dict:
    """The one accepted approver identity (also named in doc 02; test_certificate_autoload checks they agree)."""
    return json.loads(IDENTITY.read_text())


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def row_session(ticker: str, sha: str) -> str | None:
    """Claude-Session trailer of the commit that ADDED this ticker/hash registry row; None if it cannot be determined."""
    key = identity()["trailer_key"]
    try:
        lines = [
            ln
            for ln in (ROOT / REGISTRY_PATH).read_text().splitlines()
            if ln.startswith(f"{ticker},") and sha in ln
        ]
        if not lines:
            return None
        shas = _git(
            "log", "--reverse", "--format=%H", f"-S{lines[-1]}", "--", REGISTRY_PATH
        ).split()
        if not shas:
            return None
        return (
            _git(
                "log", "-1", f"--format=%(trailers:key={key},valueonly)", shas[0]
            ).strip()
            or None
        )
    except Exception:
        return None  # fail closed: unknown session is refused


def select(
    registry_rows: list[dict],
    db: dict[str, list[str]],
    cert_names: list[str],
    approver_of=None,
    session_of=None,
    ident: dict | None = None,
    refused: list | None = None,
    withdrawn: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
) -> list[tuple[str, str, str]]:
    """(ticker, sample_hash, certificate file name) to load, sorted. Only a latest-PASS hash that is not already the
    single valid DB hash; a missing certificate file raises (never load a guess). When approver_of(name) and
    session_of(ticker, hash) are given, a row is loaded only if the certificate's approver and the adding commit's
    Claude-Session trailer both equal the configured identity; anything else is appended to `refused` and skipped."""
    out = []
    for t, r in sorted(registry_check.latest_registry(registry_rows).items()):
        if r["verdict"].strip().upper() != "PASS":
            continue
        h = r["coverage_sha256"].strip()
        if sorted(set(db.get(t, []))) == [h]:
            continue
        if (t, h) in withdrawn:
            # the weekly re-check withdrew this certificate: the old PASS row must never load it back here. The only
            # ways back are certification/reinstate.py (identical coverage, mechanical checks pass) or a new verdict
            print(f"::warning::{t} {h[:12]}: certificate withdrawn, not reloaded")
            continue
        name = f"{t}-{h[:12]}.json"
        if name not in cert_names:
            raise FileNotFoundError(
                f"{t}: latest PASS {h[:12]} has no certificate {name}"
            )
        if approver_of is not None:
            ident = ident or identity()
            got = (approver_of(name), session_of(t, h))
            if got != (ident["approver"], ident["claude_session_url"]):
                if refused is not None:
                    refused.append((t, h, f"approver/session {got}"))
                continue
        out.append((t, h, name))
    return out


def _run(args: list[str]) -> int:
    print("+", " ".join(args), flush=True)
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=ROOT / "pipeline"
    ).returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.db_url:
        print("DATABASE_URL required", file=sys.stderr)
        return 2
    import psycopg

    with psycopg.connect(
        args.db_url, options="-c default_transaction_read_only=on"
    ) as conn:
        db = registry_check.read_db(conn)
        withdrawn = registry_check.read_withdrawn(conn)
    refused: list = []
    plan = select(
        registry_check.read_registry(),
        db,
        sorted(p.name for p in CERT_DIR.glob("*.json")),
        lambda n: json.loads((CERT_DIR / n).read_text()).get("approver"),
        row_session,
        identity(),
        refused,
        withdrawn,
    )
    for t, h, why in refused:
        print(f"::error::REFUSED {t} {h[:12]}: {why}")
    print(f"certificate_autoload: {len(plan)} to load: {[p[0] for p in plan]}")
    if args.plan_only:
        return 1 if refused else 0
    failed = list(refused)
    for t, h, name in plan:
        cert = str(CERT_DIR / name)
        if _run([LOAD, cert]) != 0:
            print(f"::error::{t} dry run not clean; nothing loaded for it")
            failed.append((t, h, "dry run"))
            continue
        # --apply checks registry_check for the ticker inside the same transaction; a mismatch rolls the load back.
        if _run([LOAD, cert, "--apply"]) != 0:
            print(
                f"::error::{t} apply or in-transaction registry_check failed; rolled back"
            )
            failed.append((t, h, "apply"))
    print(
        f"certificate_autoload: {len(plan) - len(failed) + len(refused)} loaded, {len(failed)} failed or refused"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
