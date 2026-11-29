"""Certificate autoload (founder standing approval 2026-11-30, doc 02).

Selects the tickers whose LATEST registry row is PASS and whose sample hash is not the one valid hash in
analytics.display_cell_certificate, then for each: display_cert_load dry run, --apply, registry_check for that ticker.
Any failure stops the run with exit 1. Selection reuses registry_check.latest_registry; loading is display_cert_load.

    python -m scrooner_pipeline.certification.certificate_autoload [--plan-only]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from scrooner_pipeline.certification import registry_check

ROOT = Path(__file__).resolve().parents[4]
CERT_DIR = ROOT / "data-team" / "strategy" / "approvals" / "certificates"
LOAD = "scrooner_pipeline.certification.display_cert_load"


def select(
    registry_rows: list[dict], db: dict[str, list[str]], cert_names: list[str]
) -> list[tuple[str, str, str]]:
    """(ticker, sample_hash, certificate file name) to load, sorted. Only a latest-PASS hash that is not already the
    single valid DB hash; a missing certificate file raises (never load a guess)."""
    out = []
    for t, r in sorted(registry_check.latest_registry(registry_rows).items()):
        if r["verdict"].strip().upper() != "PASS":
            continue
        h = r["coverage_sha256"].strip()
        if sorted(set(db.get(t, []))) == [h]:
            continue
        name = f"{t}-{h[:12]}.json"
        if name not in cert_names:
            raise FileNotFoundError(f"{t}: latest PASS {h[:12]} has no certificate {name}")
        out.append((t, h, name))
    return out


def _run(args: list[str]) -> int:
    print("+", " ".join(args), flush=True)
    return subprocess.run([sys.executable, "-m", *args], cwd=ROOT / "pipeline").returncode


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
    plan = select(
        registry_check.read_registry(), db, sorted(p.name for p in CERT_DIR.glob("*.json"))
    )
    print(f"certificate_autoload: {len(plan)} to load: {[p[0] for p in plan]}")
    if args.plan_only:
        return 0
    for t, h, name in plan:
        cert = str(CERT_DIR / name)
        if _run([LOAD, cert]) != 0:
            print(f"::error::{t} dry run not clean; nothing loaded for it")
            return 1
        # --apply runs registry_check for the ticker after the write and exits 1 on any mismatch.
        if _run([LOAD, cert, "--apply"]) != 0:
            print(f"::error::{t} apply or post-load registry_check failed")
            return 1
    print(f"certificate_autoload: loaded {len(plan)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
