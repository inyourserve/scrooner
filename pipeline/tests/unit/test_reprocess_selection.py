"""The company selection of scripts/reprocess_recent_filers.sh, run from the script's own heredoc against Postgres:
an indexed 10-K/10-Q that never reached core.filing is selected whatever its age (audit 2026-12-25 row 4)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import psycopg
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reprocess_recent_filers.sh"


def _selection(url: str, **env: str) -> set[str]:
    block = re.search(r"\nCIKS=\$\(.*?<<'PY'\n(.*?)\nPY\n", SCRIPT.read_text(), re.S)
    assert block, "CIKS heredoc not found"
    out = subprocess.run(
        [sys.executable, "-c", block.group(1)],
        capture_output=True,
        text=True,
        env={**os.environ, "DATABASE_URL": url, "LOOKBACK_DAYS": "4", **env},
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return {c for c in out.stdout.strip().split(",") if c}


def _indexed(
    conn, cik: str, form: str = "10-Q", days_ago: int = 45, normalized: bool = False
) -> None:
    company = conn.execute(
        "insert into core.company (cik, company_name, status) values (%s, %s, 'active') returning id",
        (cik, f"CO {cik}"),
    ).fetchone()[0]
    accession = f"{cik}-26-000001"
    filed = date.today() - timedelta(days=days_ago)
    conn.execute(
        "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url) values (%s, %s, %s, %s, 'u')",
        (cik, accession, form, filed),
    )
    if normalized:
        conn.execute(
            "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment) values (%s, %s, %s, %s, false)",
            (company, accession, form, filed),
        )


@pytest.mark.integration
def test_an_old_indexed_filing_absent_from_core_is_selected_in_bounded_batches(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        _indexed(conn, "0000000031")
        _indexed(conn, "0000000032", form="10-K", days_ago=300)
        _indexed(conn, "0000000033", form="8-K")
        _indexed(conn, "0000000034", normalized=True, days_ago=300)
    # core.filing rows without facts inside 150 days belong to the other backlog branch; 0000000034 is older
    assert _selection(isolated_database_url) == {"0000000031", "0000000032"}
    assert len(_selection(isolated_database_url, UNNORMALIZED_LIMIT="1")) == 1
