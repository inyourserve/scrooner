"""Why a cell has no value and no filing reason: one specific code per cause (PIPELINE-AUDIT-2026-12-25 row 13).

`era_unmapped` (no era of the merged map covers the period) and `no_docmap` (a company with no docmap has nothing for
the cell) named at least eight different causes. The cause is read from what is already at hand: the company's resolver
rows (data-team/tags/line_map) and the periods of its stored filings. The two old codes remain only as the residual,
when neither says why. Every code here is a GAP (open work), never a reason that the filing lacks the line.

The one register of gap codes is GAP_CODES: coverage classifies a stored one as BLANK through it.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg

from scrooner_pipeline.common.company_filings import company_filings
from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.mapper import docmap_loader as dl
from scrooner_pipeline.mapper import structural_loader as sl

# the residual codes (the cause is not derivable)
ERA_UNMAPPED = "era_unmapped"
NO_DOCMAP = "no_docmap"

COMPANY_NOT_RESOLVED = "gap_company_not_resolved"
BEFORE_FIRST_FILING = "gap_before_first_xbrl_filing"
PERIOD_NOT_IN_FILINGS = "gap_period_not_in_filings"
INTERIM_PERIOD = "gap_interim_period_not_resolved"
COMPARATIVE_ONLY = "gap_only_a_later_filing_presents_period"
FILING_NOT_RESOLVED = "gap_filing_not_resolved"
DATA_POINT_NOT_RESOLVED = "gap_data_point_not_resolved"
STATEMENT_QUARANTINED = "gap_statement_quarantined"
STATEMENT_NOT_READ = "gap_statement_not_read"
LINE_NOT_FOUND = "gap_line_not_found"
DERIVED_NOT_LOADED = "gap_derived_value_not_loaded"
COMBINED_NOT_LOADED = "gap_combined_line_not_loaded"
ABSENCE_NOT_LOADED = "gap_absence_claim_not_loaded"
VALUE_NOT_MAPPED = "gap_resolver_value_not_in_map"
# total_debt holds: each class names its own cause (the resolver row's flag)
DEBT_LINE_VALUE_MISSING = "gap_debt_line_value_missing"
DEBT_MEMBER_ONLY_UNCLAIMED = "gap_debt_member_only_unclaimed"
DEBT_TOTAL_INCOMPLETE = "gap_debt_total_incomplete"
ROYALTY_UNCONFIRMED = "gap_royalty_liability_unconfirmed"
CIP_UNSPLIT = "gap_cip_combined_line_unsplit"
OVERDRAFT_UNKNOWN = "gap_overdraft_type_unknown"
SEGMENT_SPLIT_UNTIED = "gap_debt_segment_split_untied"
FACE_CAPTION_UNREAD = "gap_debt_face_caption_not_read"
FACE_CAPTION_UNCLEAR = "gap_debt_face_caption_unclear"
UNCLAIMED_BORROWING_CAPTION = "gap_debt_unclaimed_borrowing_caption"
BORROWING_INSIDE_NONBORROWING_LINE = (
    "gap_debt_borrowing_inside_nonborrowing_line_unsplit"
)
OPERATING_LEASE_LABELLED_FINANCE = "gap_debt_operating_lease_element_labelled_finance"
FINANCE_LEASE_TOTAL_NOT_STATED = "gap_debt_finance_lease_total_not_stated"
# resolver flag (its start) -> the code, for a row the resolver holds as `combined`
HOLD_FLAGS: tuple[tuple[str, str], ...] = (
    ("debt_line_without_value", DEBT_LINE_VALUE_MISSING),
    ("unclaimed_debt_line_without_face_value", DEBT_MEMBER_ONLY_UNCLAIMED),
    ("debt_incomplete_beside_royalty_sale", DEBT_TOTAL_INCOMPLETE),
    ("royalty_named_line_not_claimed", ROYALTY_UNCONFIRMED),
    ("royalty_note_total", ROYALTY_UNCONFIRMED),
    ("cip_combined_line_unsplit", CIP_UNSPLIT),
    ("overdraft_type_unknown", OVERDRAFT_UNKNOWN),
    ("debt_segment_split_untied", SEGMENT_SPLIT_UNTIED),
    ("face_caption_not_read", FACE_CAPTION_UNREAD),
    ("caption_unread", FACE_CAPTION_UNREAD),
    ("face_caption_unclear", FACE_CAPTION_UNCLEAR),
    ("unclaimed_borrowing_caption", UNCLAIMED_BORROWING_CAPTION),
    ("operating_lease_element_labelled_finance", OPERATING_LEASE_LABELLED_FINANCE),
    ("finance_lease_total_not_stated", FINANCE_LEASE_TOTAL_NOT_STATED),
    ("borrowing_inside_nonborrowing_line_unsplit", BORROWING_INSIDE_NONBORROWING_LINE),
)

# code -> what the reason text says
TEXT: dict[str, str] = {
    COMPANY_NOT_RESOLVED: "the resolver has no output for this company",
    BEFORE_FIRST_FILING: "the period ends before the company's first stored XBRL filing",
    PERIOD_NOT_IN_FILINGS: "no stored periodic filing has this period",
    INTERIM_PERIOD: "only an interim filing has this date; the resolver reads annual filings",
    COMPARATIVE_ONLY: "no stored annual filing of its own for the period; a later one shows it as a comparative",
    FILING_NOT_RESOLVED: "the period's annual filing has no resolver rows",
    DATA_POINT_NOT_RESOLVED: "the period's annual filing was resolved without a row for this data point",
    STATEMENT_QUARANTINED: "the filing's own calculation check failed for this statement",
    STATEMENT_NOT_READ: "the resolver read no line of this statement in the filing",
    LINE_NOT_FOUND: "the resolver found no line for this data point on the statement",
    DERIVED_NOT_LOADED: "the resolver derived the value; a derived value is not loaded from the map",
    COMBINED_NOT_LOADED: "the resolver reads a combined line that the line map does not hold",
    ABSENCE_NOT_LOADED: "the resolver says the line is absent but that claim is not in the line map",
    VALUE_NOT_MAPPED: "the resolver has a tag and value that the line map does not hold",
    DEBT_LINE_VALUE_MISSING: "a debt line on the balance sheet has no consolidated figure in this column",
    DEBT_MEMBER_ONLY_UNCLAIMED: "a debt line on the balance sheet is tagged only by member and is not placed",
    DEBT_TOTAL_INCOMPLETE: "beside a sale-of-future-revenue liability, a debt line is left out of the total",
    ROYALTY_UNCONFIRMED: "a royalty or future-revenue liability is not confirmed in full",
    CIP_UNSPLIT: "debt of consolidated investment products is combined with other liabilities and not split",
    SEGMENT_SPLIT_UNTIED: "a debt line is printed by segment only and the segments do not tie to a printed total",
    FACE_CAPTION_UNREAD: "the printed balance sheet caption of a line that may be debt has not been read",
    FACE_CAPTION_UNCLEAR: "the printed balance sheet caption of a line does not say whether it is a borrowing",
    UNCLAIMED_BORROWING_CAPTION: "a balance sheet line printed as a borrowing is not yet counted",
    BORROWING_INSIDE_NONBORROWING_LINE: "a loan sits inside a balance sheet line that is not debt, and the filing gives no amount for it",
    OPERATING_LEASE_LABELLED_FINANCE: "a line tagged as an operating lease is labelled as a finance lease and the filing does not settle which",
    FINANCE_LEASE_TOTAL_NOT_STATED: "the filing shows finance leases for this date but states no total",
    OVERDRAFT_UNKNOWN: "the filing does not say whether the overdraft is a bank borrowing or outstanding checks",
}
GAP_CODES = frozenset(TEXT) | {ERA_UNMAPPED, NO_DOCMAP}

ANNUAL_FORMS = frozenset(
    {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
)
_TOL = 12


@dataclass(frozen=True)
class Row:
    data_point: str
    period_end: date
    instant: bool
    decision: str
    accession: str
    checks: str
    stmts: tuple[str, ...]
    path: str
    flags: str = ""


@dataclass(frozen=True)
class Company:
    rows: tuple[Row, ...]
    # (fsn period, form, accession) of every stored periodic filing
    filings: tuple[tuple[date, str, str], ...]


def read_rows(path: Path, tickers_by_cik: dict[str, set[str]]) -> dict[str, list[Row]]:
    """cik -> its resolver rows, every decision (read_claims drops no_role and derived rows, the causes named here).
    `path` is the per-company directory or one file, as structural_direct.resolver_path returns it."""
    roles = sl.role_stmts(path)
    if path.is_dir():
        tickers = {t for ts in tickers_by_cik.values() for t in ts}
        files = [p for t in sorted(tickers) if (p := path / f"{t}.csv").is_file()]
    else:
        files = [path]
    out: dict[str, list[Row]] = {}
    for file in files:
        with file.open(newline="") as fh:
            for raw in csv.DictReader(fh):
                r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
                cik = r.get("cik", "").zfill(10)
                if cik not in tickers_by_cik:
                    continue
                if "nodes" in r:
                    r = sl.from_resolver(r, roles)
                end = sl._date(r.get("period_end", ""))
                if end is None:
                    continue
                out.setdefault(cik, []).append(
                    Row(
                        data_point=r.get("data_point") or "total_debt",
                        period_end=end,
                        instant=r.get("grain", "") == "I",
                        decision=r.get("decision") or r.get("status", ""),
                        accession=r.get("accession", ""),
                        checks=r.get("filing_checks", ""),
                        stmts=tuple((r.get("stmts") or r.get("stmt", "")).split("+")),
                        path=r.get("path", ""),
                        flags=r.get("flags", ""),
                    )
                )
    return out


def load_companies(
    conn: psycopg.Connection, company_ids: Iterable[int], path: Path | None
) -> dict[int, Company]:
    """company id -> what `gap_reason` reads. Set-based: one query for the CIKs and tickers, one per filing store.
    A company whose resolver output cannot be looked up at all (no resolver path, no CIK) is absent: its gaps keep the
    residual code."""
    ids = sorted(set(company_ids))
    if not ids or path is None or not path.exists():
        return {}
    cik_of: dict[int, str] = {}
    tickers: dict[str, set[str]] = {}
    for cid, cik, ticker in conn.execute(
        """select c.id, c.cik, upper(x.t) from core.company c
             left join lateral (select c.primary_ticker union
                                select l.ticker from core.listing l where l.company_id = c.id) x(t) on true
           where c.id = any(%s) and c.cik is not null""",
        (ids,),
    ).fetchall():
        cik_of[cid] = cik
        tickers.setdefault(cik, set()).update([ticker] if ticker else [])
    rows = read_rows(path, tickers)
    filings: dict[int, set[tuple[date, str, str]]] = {}
    for f in company_filings(conn, ids):
        if f.period is not None:
            filings.setdefault(f.company_id, set()).add((f.period, f.form, f.accession))
    return {
        cid: Company(tuple(rows.get(cik, ())), tuple(sorted(filings.get(cid, set()))))
        for cid, cik in cik_of.items()
    }


def gap_reason(
    co: Company | None,
    concept: str,
    names: set[str],
    statement: str,
    end: date,
    instant: bool,
) -> str | None:
    """The gap code of one cell, or None when the cause is not derivable (the caller keeps its residual code).
    `statement` is the concept's statement (canonical_concept.statement); `names` the canonical concept names. Pure."""
    if co is None:
        return None
    if not co.rows:
        return COMPANY_NOT_RESOLVED
    home = sl.STATEMENT_CODE.get(statement, "")
    mine = [
        r
        for r in co.rows
        if r.instant == instant
        and fsn_end_matches(r.period_end, end)
        and dl.served_concept(r.data_point, names) == concept
    ]
    if mine:
        return _from_rows(co, mine, home)
    if not co.filings:
        return None
    annual = [(p, a) for p, form, a in co.filings if form in ANNUAL_FORMS]
    own = {a for p, a in annual if fsn_end_matches(p, end, _TOL)}
    if own:
        resolved = {r.accession for r in co.rows}
        return DATA_POINT_NOT_RESOLVED if own & resolved else FILING_NOT_RESOLVED
    if end < co.filings[0][0] - timedelta(days=_TOL):
        return BEFORE_FIRST_FILING
    span = timedelta(days=(366 if instant else 2 * 366) + _TOL)
    if any(timedelta(0) < p - end <= span for p, _ in annual):
        return COMPARATIVE_ONLY
    if any(fsn_end_matches(p, end, _TOL) for p, _, _ in co.filings):
        return INTERIM_PERIOD
    return PERIOD_NOT_IN_FILINGS


def _from_rows(co: Company, mine: list[Row], home: str) -> str | None:
    """The cause when the resolver has rows for the cell: they exist, so what kept them out of the map."""
    live = [
        r
        for r in mine
        if sl.quarantined(
            SimpleNamespace(checks=r.checks, stmts=r.stmts, path=r.path), home
        )
        is None
    ]
    if not live:
        return STATEMENT_QUARANTINED
    decisions = {r.decision for r in live}
    if decisions & {"mapped", "component_sum"}:
        return VALUE_NOT_MAPPED
    if "combined" in decisions:
        flags = [
            f.strip()
            for r in live
            if r.decision == "combined"
            for f in r.flags.split(";")
        ]
        return next(
            (code for key, code in HOLD_FLAGS if any(f.startswith(key) for f in flags)),
            COMBINED_NOT_LOADED,
        )
    if decisions & {"derived", "derived_not_printed"}:
        return DERIVED_NOT_LOADED
    if decisions & {"not_presented", "not_in_template"}:
        return ABSENCE_NOT_LOADED
    if "no_role" in decisions:
        accessions = {r.accession for r in live}
        stmt = {r.data_point for r in co.rows if home and home in r.stmts}
        same = [
            r for r in co.rows if r.accession in accessions and r.data_point in stmt
        ]
        if same and all(r.decision == "no_role" for r in same):
            return STATEMENT_NOT_READ
        return LINE_NOT_FOUND
    return None
