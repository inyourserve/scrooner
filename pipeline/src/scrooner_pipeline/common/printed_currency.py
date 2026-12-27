"""The currency each filing PRINTS on its statements, read from the primary document
(data-team/tags/line_map/tools/read_currency.py) into printed_currency.csv. Per filing, not per company. A filing with no
row, or one not established, says nothing."""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).with_name("printed_currency.csv")


def _code(code: str) -> str:
    return {"RMB": "CNY", "USN": "USD"}.get(code.upper(), code.upper())


@lru_cache(maxsize=1)
def printed() -> dict[str, frozenset[str]]:
    """accession -> the currencies the filing prints, established filings only."""
    with PATH.open(newline="") as fh:
        return {
            row["accession"]: frozenset(map(_code, row["printed"].split("|")))
            for row in csv.DictReader(fh)
            if row["status"] == "established" and row["printed"]
        }


def reconcile(code: str, copies: str | None, accession: str | None) -> str:
    """The currency `code` (read from a fact's unit) against what the fact's filing prints: the code itself when printed;
    else a copy of the fact in a printed currency; else "!" + code, a unit tag that disagrees with the printed currency."""
    shown = printed().get(accession) if accession else None
    if not shown or _code(code) in shown:
        return code
    for copy in (copies or "").split(","):
        if copy and _code(copy) in shown:
            return _code(copy)
    return f"!{code}"
