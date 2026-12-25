"""PIPELINE.md stage 6 for one company: the existing metric stages, in the order pipeline-recompute.yml runs them, on one
connection with a statement_timeout set in-session (the pooler ignores PGOPTIONS). Each stage writes the company's rows in
one batch. A stage that reports an errored company stops the run: a partial recompute is never reported as done.

    python -m scrooner_pipeline.mapper.company_metrics --cik 0000320193
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import Any

import psycopg

from scrooner_pipeline.common.config import settings
from scrooner_pipeline.mapper.calculate import calculate
from scrooner_pipeline.mapper.dividend_streak import calculate_dividend_streak
from scrooner_pipeline.mapper.expanded_metrics import calculate_expanded_metrics
from scrooner_pipeline.mapper.fcf_growth import calculate_fcf_growth
from scrooner_pipeline.mapper.price_metrics import calculate_price_metrics
from scrooner_pipeline.mapper.quality_flags import calculate_quality_flags
from scrooner_pipeline.mapper.quality_score import calculate_piotroski
from scrooner_pipeline.mapper.reconciliation import calculate_reconciliation
from scrooner_pipeline.mapper.tax_reconciliation import calculate_tax_reconciliation
from scrooner_pipeline.mapper.ttm import (
    compute_growth,
    compute_ttm_margins,
    compute_ttm_returns,
)

STATEMENT_TIMEOUT = "120s"

STAGES: tuple[tuple[str, Callable[..., dict]], ...] = (
    ("calculate", calculate),
    ("growth", compute_growth),
    ("ttm-returns", compute_ttm_returns),
    ("ttm-margins", compute_ttm_margins),
    ("price-metrics", calculate_price_metrics),
    ("expanded-metrics", calculate_expanded_metrics),
    ("piotroski", calculate_piotroski),
    ("quality-flags", calculate_quality_flags),
    ("reconciliation", calculate_reconciliation),
    ("tax-reconciliation", calculate_tax_reconciliation),
    ("fcf-growth", calculate_fcf_growth),
    ("dividend-streak", calculate_dividend_streak),
)


class MetricStageFailed(RuntimeError):
    pass


def run(conn: Any, cik: str) -> dict[str, dict]:
    conn.execute(f"set statement_timeout = '{STATEMENT_TIMEOUT}'")
    conn.commit()
    out: dict[str, dict] = {}
    for name, stage in STAGES:
        stats = stage(conn, {cik})
        if stats.get("errored") or stats.get("no_company"):
            raise MetricStageFailed(
                f"metric stage {name} failed for cik {cik}: {stats} (error in analytics.mapper_error)"
            )
        out[name] = stats
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cik", required=True)
    args = ap.parse_args(argv)
    with psycopg.connect(settings.database_url) as conn:
        stats = run(conn, args.cik.zfill(10))
    computed = sum(s.get("computed", 0) for s in stats.values())
    null = sum(s.get("null", 0) for s in stats.values())
    print(f"company-metrics: stages={len(stats)} computed={computed} null={null}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
