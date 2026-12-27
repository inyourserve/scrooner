"""The FSN nightly and the missing-filings list cover the top-5,000 universe, not only the first 1,000."""

import csv

from scrooner_pipeline.jobs.fsn import NIGHTLY_COHORT
from scrooner_pipeline.jobs.fsn_missing import UNIVERSE_CSV
from scrooner_pipeline.operations import load_fsn_cohort_ids

ROOT = UNIVERSE_CSV.parents[4]


def test_nightly_default_cohort_is_the_5000_universe():
    path = ROOT / NIGHTLY_COHORT
    rows = list(csv.DictReader(path.open()))
    assert len(rows) >= 5000 and all(r["cik"] for r in rows)


def test_missing_list_default_reads_every_non_excluded_universe_company():
    ids = load_fsn_cohort_ids(UNIVERSE_CSV)
    assert 4900 < len(ids) <= len(list(csv.DictReader(UNIVERSE_CSV.open())))
    assert len(ids) > len(load_fsn_cohort_ids())  # shards.csv alone is the 1,000
