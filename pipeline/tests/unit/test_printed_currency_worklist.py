"""The read worklist's choices (no database)."""

import csv
import importlib.util
from datetime import date
from pathlib import Path

from scrooner_pipeline.common import printed_currency

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
spec = importlib.util.spec_from_file_location(
    "printed_currency_worklist", SCRIPTS / "printed_currency_worklist.py"
)
worklist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worklist)


def test_the_latest_annual_report_and_the_filings_of_held_periods():
    filings = [
        ("k21", "10-K", date(2021, 12, 31), date(2022, 2, 1)),
        ("k22", "20-F", date(2022, 12, 31), date(2023, 2, 1)),
        ("q1", "10-Q", date(2021, 3, 31), date(2021, 5, 1)),
        ("q2", "10-Q", date(2021, 6, 30), date(2021, 8, 1)),
        ("8k", "8-K", date(2021, 3, 31), date(2021, 4, 1)),
    ]
    assert worklist.pick(filings, set()) == {"k22"}
    assert worklist.pick(filings, {date(2021, 4, 3)}) == {"k22", "q1"}


def test_the_control_group_is_repeatable_from_its_seed():
    ciks = [f"{i:010d}" for i in range(200)]
    first = worklist.control_group(ciks, 7)
    assert len(first) == 30 and first == worklist.control_group(ciks[::-1], 7)
    assert first != worklist.control_group(ciks, 8)


def test_the_unit_majority_counts_currencies_only():
    assert worklist.majority({"shares": 90, "usd": 3, "cad": 5, "USD": 1}) == "CAD"
    assert worklist.majority({"pure": 1}) is None


def test_a_pending_filing_has_no_reading():
    with (SCRIPTS / "printed_currency_pending.csv").open(newline="") as fh:
        pending = {row["accession"] for row in csv.DictReader(fh)}
    assert len(pending) == 4
    assert not pending & set(printed_currency.printed())
