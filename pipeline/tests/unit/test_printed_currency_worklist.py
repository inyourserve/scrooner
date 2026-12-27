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
    ciks = [f"{i:010d}" for i in range(1000)]
    foreign = set(ciks[::5])
    asked: list[str] = []

    def has_foreign(chunk):
        asked.extend(chunk)
        return foreign & set(chunk)

    first = worklist.control_group(ciks, has_foreign, 7)
    assert len(first) == 30 and set(first) <= foreign
    assert len(asked) < len(ciks)  # stops once 30 are found
    assert first == worklist.control_group(ciks[::-1], has_foreign, 7)
    assert first != worklist.control_group(ciks, has_foreign, 8)
    assert worklist.control_group(ciks[:20], has_foreign, 7) == sorted(ciks[:20:5])


def test_the_unit_majority_counts_currencies_only():
    assert worklist.majority({"shares": 90, "usd": 3, "cad": 5, "USD": 1}) == "CAD"
    assert worklist.majority({"pure": 1}) is None


def test_the_pending_filings_lead_in_order_and_have_no_reading():
    with (SCRIPTS / "printed_currency_pending.csv").open(newline="") as fh:
        pending = [row["accession"] for row in csv.DictReader(fh)]
    assert pending[:4] == [
        "0001193125-26-085815",  # CECO
        "0001493152-26-044572",  # PTN
        "0001558370-20-001802",  # UR-Energy
        "0001493152-26-004135",  # Coda Octopus
    ]
    assert len(pending) == len(set(pending)) == 7
    assert not set(pending) & set(printed_currency.printed())
