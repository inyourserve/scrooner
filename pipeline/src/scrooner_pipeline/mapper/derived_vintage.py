"""Derived cash-flow cells follow their inputs' source columns (Ritwik 2026-12-26). The resolver reads the filings and
writes two flags on the input cells (resolve_all.apply_derived_holds); this module reads them for the metric stages:
  derived_hold:<metric>:<code>          the metric is not verified for that year: no value, with the reason
  printed_net_change=<value>|<sum>      net_change_in_cash is the filing's printed line, given the three sections sum to <sum>
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper import resolver_files as rf

NOT_VERIFIED = "not yet verified"
HOLD_FLAG = "derived_hold:"
PRINTED_FLAG = "printed_net_change="


def from_rows(rows: Iterable[dict]) -> tuple[dict, dict]:
    """({(metric, period_end): reason code}, {period_end: (printed net change, sum of the served sections)})."""
    holds: dict[tuple[str, date], str] = {}
    printed: dict[date, tuple[Decimal, Decimal]] = {}
    for r in rows:
        flags = r.get("flags") or ""
        if HOLD_FLAG not in flags and PRINTED_FLAG not in flags:
            continue
        end = date.fromisoformat(r["period_end"])
        for f in flags.split(";"):
            if f.startswith(HOLD_FLAG):
                _, metric, code = f.split(":")
                holds[(metric, end)] = code
            elif f.startswith(PRINTED_FLAG):
                value, total = f[len(PRINTED_FLAG) :].split("|")
                printed[end] = (Decimal(value), Decimal(total))
    return holds, printed


def load(cik: str) -> tuple[dict, dict]:
    """The committed resolver rows of one company."""
    src = rf.resolver_source()
    if src is None:
        return {}, {}
    cik = str(cik).zfill(10)
    found = []
    for p in rf.files_for(src, [cik]) or [src]:
        with p.open(newline="") as fh:
            found += [r for r in csv.DictReader(fh) if r["cik"].zfill(10) == cik]
    return from_rows(found)


def _at(table: dict, key_of, end: date):
    return next(
        (v for k, v in table.items() if abs((key_of(k) - end).days) <= 7), None
    )


def apply(
    metric: str,
    end: date,
    value: Decimal | None,
    reason: str | None,
    holds: dict,
    printed: dict,
) -> tuple[Decimal | None, str | None]:
    """One annual metric cell after the source-column rules."""
    code = _at(
        {k: v for k, v in holds.items() if k[0] == metric}, lambda k: k[1], end
    )
    if code is not None:
        return None, f"{NOT_VERIFIED}: {code}"
    if metric == "net_change_in_cash" and value is not None:
        hit = _at(printed, lambda k: k, end)
        if hit is not None and hit[1] == value:
            return hit[0], None
    return value, reason
