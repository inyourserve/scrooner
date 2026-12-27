"""Top-100 coverage report: the work queue for every session (read-only on the database).

One row per (company, template data point, fiscal year FY2015..latest FY) for ranks 1-100 of
the rank source (orchestrator/cohort.rank_source_path) by default; `ranks` (main) or `company_ids` widens the set to any
rank of the
rank source (any CSV with rank, ticker, company_id columns), built in chunks of CHUNK companies. Each cell is exactly one class:

  PROVEN     served value and the latest analytics.cell_proof verdict (basis='latest') is PROVEN for that value
  REASON     no served value and an evidenced reason is stored (cell_proof NOT_PRESENTED, cell_blank_reason
             not_presented / not_in_template / evidenced_zero / undefined_by_math / history_horizon,
             or an analytics.company_tag_map not_presented / not_in_template decision covering the period)
  HELD       no served value, withheld on purpose: a defect row that is a held_/hold_ code or whose defect_class is
             guard_hidden / finding_open / filer_error (guard-held wrong value, scale error, open finding). Not a reason
             (nothing proves the line is absent), not BLANK (the work queue knows why it is empty); it is not counted in
             pct_proven_plus_reason
  DISAGREE   latest current cell_proof verdict is DISAGREE (class of every template cell, shown or not)
  UNCHECKED  a value is served but no PROVEN verdict covers it (no proof row, verdict UNCHECKED, or the proof was for
             another value)
  BLANK      nothing served and no evidenced reason (reason_code carries the stored defect code or the docmap status
             that is not loaded yet, for the work queue)

HEADLINE "DISAGREE cell" (one definition; summary column `disagree_grid`, `is_grid_disagree`): a cell of the display grid
that a user could be shown, whose latest current proof verdict is DISAGREE. The grid is the rows of this export: template
data point x FY (flow: FY duration; instant: the FY-end I proof), FY2015 onward (FIRST_FY, period_end >= 2015-01-01),
excluding display HIDDEN_ROW / HIDDEN_YEAR (evidenced hides) and OUT (not a template cell, never a row). So it counts class
DISAGREE with display SHOWN_VALUE or OPEN. The `DISAGREE` class column is wider (it also counts a DISAGREE cell that is
hidden) and is not a headline. Counts from older CSV snapshots, or from proofs not at the current rule version, are not it.

Template: the per-company data-point list is the FILING-CHECKED docmap (data-team/companies/reads/<T>-docmap-*.csv, latest
file); rows with status OUT are not cells. A company with no docmap (ranks 101+, Stage 4 Prove M6) takes the registry
template (metrics/registry/data_points.csv, the one applicability source; is_template_cell applies its sector): every
cell is still classified from the database (proof, served value, stored reason), its docmap_status is NO_DOCMAP, and an
unexplained cell is BLANK `no_docmap` (OPEN work), never skipped. The summary note says TEMPLATE_FROM_REGISTRY.
"""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import islice, product
from pathlib import Path
from typing import Any
from collections.abc import Callable, Collection, Mapping

from scrooner_pipeline.certification.display_cert import (
    HIDE_FAMILY,
    TEMP_EQUITY_TAGS,
    TOTAL_EQUITY_TAGS,
    Term,
    _pick,
    norm_dims,
)
from scrooner_pipeline.certification.display_cert import (
    PERIODIC_FORMS as CERT_PERIODIC_FORMS,
)
from scrooner_pipeline.common import instance_facts
from scrooner_pipeline.common import redeemable_common as rcom
from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.common.per_share_guard import (
    FILER_SCALE_REASON,
    filer_scale_error,
)
from scrooner_pipeline.common.company_filings import (
    company_filings,
    core_filings_cte,
    fsn_filings_cte,
)
from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.common.verifier_verdicts import (
    CERT_REGISTRY,  # noqa: F401 -- re-exported: certified_guard reads it from here
)
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification.cert_state import company_states, pass_coverage
from scrooner_pipeline.mapper import cell_rules as cr
from scrooner_pipeline.mapper import comparative_guard as cg
from scrooner_pipeline.mapper import hide_audit as ha
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper import split_basis
from scrooner_pipeline.mapper import docmap_loader as dl
from scrooner_pipeline.mapper import gap_reasons as gr
from scrooner_pipeline.mapper import structural_loader as sl
from scrooner_pipeline.mapper.note_report_lookup import load_lookup
from scrooner_pipeline.proof.prove import DETECTOR_VERSION, unit_class
from scrooner_pipeline.proof.fsn import fsn_ddate
from scrooner_pipeline.proof.rules import TEXT_NOT_STORED, row_is_current, stale_rules

CLASSES = ("PROVEN", "REASON", "DERIVED", "HELD", "DISAGREE", "UNCHECKED", "BLANK")
REASON_STATES = {
    "not_presented",
    "not_in_template",
    "evidenced_zero",
    "undefined_by_math",
    "history_horizon",
}
HELD_RE = re.compile(r"^(held|hold)_")
# A defect of these classes means a value (or a candidate) exists and a guard or an open finding withholds it:
# the cell is held, not blank and not a verified reason.
HELD_DEFECT_CLASSES = {"guard_hidden", "finding_open", "filer_error"}
# Point-in-time (balance sheet / cover) data points: the FY cell is the instant at fiscal year end.
INSTANT_DPS = {
    "cash_and_equivalents",
    "accounts_receivable",
    "inventory",
    "current_assets",
    "ppe_net",
    "goodwill",
    "total_assets",
    "accounts_payable",
    "current_liabilities",
    "total_liabilities",
    "stockholders_equity",
    "shares_outstanding",
    "total_debt",
    "deposits",
    "loans_net",
}
# canonical_fact.family of a served value the filing does not print (mapper/derived_cells.py): the cell is DERIVED
# only while every input cell is PROVEN at the current detector version and all inputs cite the same filing.
DERIVED_FAMILY = "company_tag_map:derived_not_printed"
DERIVED_CODE = "derived_not_printed"
DERIVED_UNPROVEN = "derived_inputs_unproven"
DERIVED_INPUTS = {
    "gross_profit": ("revenue", "cost_of_revenue"),
    "total_liabilities": ("total_assets", "stockholders_equity"),
}
FIRST_FY = 2015
UNMAPPED = "era_unmapped"
COMBINED = "line_presented_combined"
# a served cell whose newest floor-version proof row used a rule that has since moved version (proof/rules.py): the
# verdict exists but is not current. It stays OPEN (not proven) and is never no_proof_row: the next rule-scoped
# `scrooner-proof run --write` (top100_flow.sh proof step) re-proves exactly these cells (2026-11-22: the
# component_parts v1->v3 bumps turned ~460 PROVEN cells into no_proof_row with their values unchanged)
PROOF_STALE = "proof_stale"
# reason_class values of a tagless not_in_template row that records a printed combined line
COMBINED_CLASSES = {
    COMBINED,
    "docmap_combined",
    "docmap_fix_combined",
    "line_presented_combined_with_others",
}
# docmap data point -> concept names looked up in order (resolved concept first: it is what is served).
SPECIAL_CANDIDATES = {"revenue": ["revenue_sanity_resolved", "revenue"]}

CSV_COLUMNS = [
    "rank",
    "ticker",
    "company_id",
    "data_point",
    "fiscal_year",
    "period_end",
    "class",
    "reason_code",
    "reason",
    "shown_value",
    "proof_verdict",
    "verdict",
    "accession",
    "r_page",
    "locator_source",
    "evidence",
    "tag",
    "value_source",
    "docmap_status",
    "parts",
    "display",
    "hide_class",
    "stated_zero",
    "text_stated",
    "badge",  # registry/data_points.csv fallback step of a shown cell (metrics/registry.badge_for); certify_display checks it
    "sector",  # the data_points.csv sector template the badge was read under
]


# Display layer (founder 2026-11-16, doc 02): coverage = a real proven value in EVERY shown cell. A reason is no longer
# a covered shown cell: a row the company never reports is hidden, years before its first filing are hidden, and
# every other non-value cell is open work. Method: data-team/strategy/approvals/CERTIFICATION-METHOD-2026-11-16.md.
SHOWN_VALUE, HIDDEN_ROW, HIDDEN_YEAR, OPEN = (
    "SHOWN_VALUE",
    "HIDDEN_ROW",
    "HIDDEN_YEAR",
    "OPEN",
)
# THE SWITCH. Ruling (Dhairya, 2026-11-16): a year counts as presented only when a PERIODIC report (10-K, 10-Q, 20-F,
# 40-F, comparative columns included) presents it. A year that appears only in a Form 10, S-1 or F-1 is a pre-filing
# year and is HIDDEN_YEAR (GEV FY2022 balance-sheet cells). Default False. True would let a registration statement
# present a year; the pre-filing rule then cannot be proven from periodic filings and is switched off (only an
# evidenced no-period reason hides a year).
REGISTRATION_STATEMENT_PRESENTS_YEAR = False
# reason codes that evidence "the company does not present this line" (a row is hidden only when EVERY year is one)
NOT_PRESENTED_CODES = {
    "structural_not_presented",
    "docmap_not_presented",
    "company_tag_map:not_presented",
    "docmap_fix_not_presented",
}
# evidenced no filing presents the period (no_10k_presents_period is written by structural_loader / structural_direct;
# the guard that refuses the reason when a later 10-K presents the period lives there; here it is re-checked, never
# duplicated: a year that a periodic report presents is never hidden)
# the proof's own verdict for a year before the filing history (NOT_PRESENTED pre_filing_period, detector v21)
PRE_FILING_CODE = "pre_filing_period"
NO_PERIOD_CODES = {
    "no_public_filing_for_period",
    "no_10k_presents_period",
    PRE_FILING_CODE,  # no balance sheet of the shown filing presents the date (CRWD cash 2018-01-31)
}
NOT_PRESENTED_BUT_SHOWN = "not_presented_but_row_shown"
WORK_TYPES = ("combined_split", "gap_fill", "proof", "reprove", "blank", "held")


def is_template_cell(dp: str, dm: dict[str, Any], sector: str) -> bool:
    """A docmap data point is a cell of the company's template unless the docmap marks it OUT or the registry's sector
    template does not apply it to the company's sector (metrics/registry/data_points.csv applies = no, read through
    sector_templates.data_point_applies; founder 2026-11-01 'fields outside a sector template are not shown', approved
    SECTOR-TEMPLATES s8.1). Such a cell could never be shown: display_cert.check_badges fails any shown value of a data point
    not applicable to the sector ('a shown value is wrong'), so it was an OPEN cell nothing could close (JPM and WFC
    accounts_payable FY2015-25, WELL gross_profit). It is not a hide: the cell is not in the template. Pure."""
    from scrooner_pipeline.mapper.sector_templates import data_point_applies

    if dm.get("status") == "OUT":
        return False
    return data_point_applies(dp, sector)


def candidates(dp: str) -> list[str]:
    return SPECIAL_CANDIDATES.get(dp, [f"{dp}_resolved", dp])


STATEMENT_STMTS = ("IS", "BS", "CF", "CI", "EQ")
# report titles that name a main statement (fsn.report.shortname), used only when fsn.line holds none of it
TITLE_PATTERNS = {
    "BS": re.compile(r"balance sheet|financial position|financial condition", re.I),
    "IS": re.compile(
        r"statements? of (consolidated )?(operations|income|earnings)|income statements?|results of operations",
        re.I,
    ),
}


@dataclass
class LocatorIndex:
    """The printed layout of the filings a cell may cite, from fsn.line (one accession = one filing).
    Every lookup is keyed by the accession, so a page can never come from another filing than the accession beside it."""

    pos: dict[tuple[str, int, int], tuple[str, str, str]] = field(
        default_factory=dict
    )  # (acc, report, line) -> (stmt, tag, plabel)
    line: dict[tuple[str, str, int], int] = field(
        default_factory=dict
    )  # (acc, stmt, line) -> report
    tag: dict[tuple[str, str], list[tuple[str, int]]] = field(
        default_factory=lambda: defaultdict(list)
    )  # (acc, tag) -> [(stmt, report)]
    plabel: dict[tuple[str, str], int] = field(
        default_factory=dict
    )  # (acc, plabel) -> report
    stmt_n: dict[tuple[str, str, int], int] = field(
        default_factory=lambda: defaultdict(int)
    )  # (acc, stmt, report) -> lines
    titles: dict[tuple[str, int], str] = field(
        default_factory=dict
    )  # (acc, report) -> the report's short name (fsn.report)
    line_reps: dict[tuple[str, str, int], list[int]] = field(
        default_factory=lambda: defaultdict(list)
    )  # (acc, stmt, line) -> every report with a line there (a parenthetical repeats the statement's stmt)

    def add(
        self, acc: str, report: int, line: int, stmt: str, tag: str, plabel: str | None
    ) -> None:
        self.pos[(acc, report, line)] = (stmt, tag, plabel or "")
        self.line.setdefault((acc, stmt, line), report)
        self.line_reps[(acc, stmt, line)].append(report)
        self.tag[(acc, tag)].append((stmt, report))
        if plabel:
            self.plabel.setdefault((acc, plabel), report)
        if stmt in STATEMENT_STMTS:
            self.stmt_n[(acc, stmt, report)] += 1

    def stmt_report(self, acc: str, stmt: str) -> int | None:
        """The report that carries most of the statement's lines in THIS filing (a parenthetical has few). A filing
        whose FSN load stored no lines for the statement (SHOP's 40-F balance sheet) falls back to the filing's own
        report list (fsn.report): the lowest report whose title names the statement."""
        best = [
            (n, -r) for (a, s, r), n in self.stmt_n.items() if a == acc and s == stmt
        ]
        if best:
            return -max(best)[1]
        pat = TITLE_PATTERNS.get(stmt)
        named = sorted(
            r
            for (a, r), title in self.titles.items()
            if a == acc
            and pat
            and pat.search(title)
            and "parenthetical" not in title.lower()
        )
        return named[0] if named else None


OWN_UNVERIFIED = "reason_own_filing_unverified"
# A 10-K ending at P prints the balance sheet for P and P-1 and the income and cash-flow statements for P, P-1, P-2.
_DAY_TOL = 12


def eligible_filings(
    filings: list[tuple[date, str]], period_end: date, instant: bool
) -> set[str]:
    """Accessions of the company's annual filings that present the fiscal year ending `period_end`: its own 10-K
    (period == year end) or a later one whose face columns still carry the year (one more year for a balance-sheet
    instant, two more for a duration). Pure."""
    span = (366 if instant else 2 * 366) + _DAY_TOL
    # fsn.filing.period is the SEC's month-end rounding: a 52/53-week year end (NVDA 2026-01-25, AAPL 2026-09-26) sits
    # up to ~16 days from it, so "own period" is fsn_end_matches, not a plain day window
    return {
        acc
        for p, acc in filings
        if fsn_end_matches(p, period_end, _DAY_TOL) or 0 < (p - period_end).days <= span
    }


NO_FILING = (
    "no_public_filing_for_period"  # = structural_loader.NO_FILING_REASON (tested)
)
NO_FILING_CODES = cg.NO_FILING_CODES  # both codes claim no filing presents the period
COMPARATIVE_PRESENTED = "reason_refused_comparative_presented"
# = structural_loader.PERIODIC_FORMS (tested): forms that prove the company was filing periodic reports
PERIODIC_FORMS = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-KT/A",
    "10-Q",
    "10-Q/A",
    "10-QT",
    "10-QT/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)


def own_period_reason(
    cls: str,
    code: str | None,
    acc: str,
    filings: list[tuple[date, str]],
    period_end: date,
    instant: bool,
    earliest_filing: date | None = None,
    columns: list[cg.Column] | None = None,
    stmts: tuple[str, ...] | None = None,
) -> tuple[str, str | None]:
    """A REASON stays REASON only when its locator accession presents the cell's own period; else UNCHECKED.
    no_public_filing_for_period has no filing of its own period by definition: it stays REASON only when the company's
    earliest 10-K/10-Q/20-F in core.filing (`earliest_filing`) was filed after the period end; otherwise UNCHECKED."""
    if cls == "REASON" and code in NO_FILING_CODES:
        # comparative guard: a filing that prints a column for the period refutes "no filing presents it"; the cell is
        # open for the resolver to fill from that column, never a reason
        if cg.presenting(columns or (), period_end, instant, stmts):
            return "UNCHECKED", COMPARATIVE_PRESENTED
        if earliest_filing is not None and earliest_filing > period_end:
            return cls, code
        return "UNCHECKED", OWN_UNVERIFIED
    if cls == "REASON" and acc not in eligible_filings(filings, period_end, instant):
        return "UNCHECKED", OWN_UNVERIFIED
    return cls, code


# annual reports: 10-K, 20-F and 40-F families all count as periodic filings (resolver .34, Dhairya 2026-11-16)
ANNUAL_FORMS = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-KT/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)


def year_presence(
    filings: list[tuple[date, str]],
    earliest_filing: date | None,
    period_end: date,
    instant: bool,
) -> dict[str, Any]:
    """How the company's annual reports (10-K / 20-F / 40-F) present the year ending `period_end`. Pure.
    presented: some annual report's face columns carry it (a later comparative column counts).
    before_first: it ends before the company's first periodic filing and no annual report presents it.
    comparative_only: the FIRST annual report presents it only as a comparative column (the year ends before that
    report's own fiscal year); first_presenting is the earliest accession that carries it (the evidence column is
    the period end). From the first report's own fiscal year onward this is false: every shown cell must hold a value."""
    ok = eligible_filings(filings, period_end, instant)
    presenting = sorted((p, a) for p, a in filings if a in ok)
    first_period = min((p for p, _ in filings), default=None)
    return {
        "presented": bool(presenting),
        "before_first": bool(
            earliest_filing is not None
            and period_end < earliest_filing
            and not presenting
        ),
        "comparative_only": bool(
            presenting
            and first_period is not None
            and not fsn_end_matches(first_period, period_end, _DAY_TOL)
            and first_period > period_end
            and presenting[0][1] == min(filings)[1]
        ),
        "first_presenting": presenting[0][1] if presenting else "",
    }


def _annual_filings(conn: Any, ids: list[int]) -> dict[int, list[tuple[date, str]]]:
    out: dict[int, list[tuple[date, str]]] = defaultdict(list)
    for cid, period, acc in conn.execute(
        "with "
        + fsn_filings_cte("co.id = any(%s)")
        + """ select company_id, period, accession from company_filings
           where period is not null and form = any(%s)""",
        (ids, list(ANNUAL_FORMS)),
    ).fetchall():
        out[cid].append((period, acc))
    return out


def _earliest_filings(conn: Any, ids: list[int]) -> dict[int, date]:
    """company id -> filing date of its earliest periodic filing (10-K/10-Q/20-F/40-F and amendments) in core.filing."""
    return {
        cid: d
        for cid, d in conn.execute(
            "with "
            + core_filings_cte("co.id = any(%s)")
            + " select company_id, min(filed) from company_core_filings"
            " where form = any(%s) group by company_id",
            (ids, list(PERIODIC_FORMS)),
        ).fetchall()
        if d is not None
    }


def _page(report: int | None) -> str:
    return "" if report is None else f"R{report}.htm"


def proven_locator(
    acc: str | None,
    stmt: str | None,
    line: int | None,
    tags: str | None,
    idx: LocatorIndex,
    note_lookup: dict[tuple[str, str], int] | None = None,
) -> tuple[str, str, str]:
    """(accession, r_page, source) for a cell with a proof: the proof's accession and a report of THAT filing only.
    The page must hold the fact: the R page that carries the shown tag, preferring the claimed statement, then the
    balance sheet (HCAC stockholders_equity FY2025, 2026-12-21: the proof's BS line 28 is the face total tagged
    StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest on R2, the cited StockholdersEquity fact is on
    the equity statement R5, so the approver's locator check could not find the tag on R2).
    Order: the proof's own (stmt, line) position when that line carries a shown tag (or no tag is given, or the shown
    tag is on no line of the filing); the line carrying the shown tag(s) (note line for a note claim); the filing's main
    report of the claimed statement. No page found: the accession alone, page blank."""
    if not acc:
        return "", "", "none"
    want = [x.strip() for x in (tags or "").split(",") if x.strip()]
    on_lines = [t for t in want if idx.tag.get((acc, t))]
    if stmt and line is not None and (acc, stmt, line) in idx.line:
        # every report of this filing with a line at (stmt, line); the first whose line carries a shown tag wins
        reps = sorted(idx.line_reps.get((acc, stmt, line), ()))
        held = [r for r in reps if idx.pos[(acc, r, line)][1] in on_lines]
        if held:
            return acc, _page(held[0]), "proof_line"
        if not on_lines:
            return acc, _page(idx.line[(acc, stmt, line)]), "proof_line"
    votes: dict[int, int] = defaultdict(int)
    for t in on_lines:
        hits = idx.tag.get((acc, t), [])
        same = (
            [r for s_, r in hits if s_ == stmt]
            or [r for s_, r in hits if s_ == "BS"]
            or [r for _s, r in hits]
        )
        if same:
            votes[min(same)] += 1
    if votes:
        return acc, _page(min(votes, key=lambda r: (-votes[r], r))), "proof_tag"
    if stmt in STATEMENT_STMTS and not (tags or "").strip():
        # no tag to place: the statement's main report. A tag on no line of this filing (a note-only fact) is
        # NEVER placed on the statement page: the page stays blank.
        rep = idx.stmt_report(acc, stmt)
        if rep is not None:
            return acc, _page(rep), "proof_stmt"
    # a note-only fact: the report of the SAME filing's SEC pre.tsv (cached lookup, note_report_lookup.py)
    reps = [
        note_lookup[(acc, t)]
        for t in (x.strip() for x in (tags or "").split(",") if x.strip())
        if note_lookup and (acc, t) in note_lookup
    ]
    if reps:
        return acc, _page(min(reps)), "note_report_from_pre"
    return acc, "", "note_fact_report_not_stored"


TEXT_STATED_ELEMENT = re.compile(r"\((?:[a-z][a-z0-9-]*:)?([A-Z][A-Za-z0-9]+) \(")
TEXT_STATED_PAGE = re.compile(r"^R(\d+)\.htm\b")


def text_stated_locator(
    checks: Any,
    acc: str | None,
    stmt: str | None,
    idx: LocatorIndex,
    note_lookup: dict[tuple[str, str], int] | None = None,
) -> tuple[str, str]:
    """(r_page, source) of a proof with no shown tag whose value a filing read states (checks.text_stated), from THAT
    read's filing only (its accession must be the shown one): the element the read names (`(us-gaap:Tag (...`) on a
    line or note report of the filing, else the R page the read's locator starts with (MRK FY2019 amortization:
    'R9.htm (us-gaap:AdjustmentForAmortization (CF face line ...)) of 0000310158-22-000003'). ('', '') otherwise."""
    ts = (checks or {}).get("text_stated") if isinstance(checks, dict) else None
    if not acc or not isinstance(ts, dict) or ts.get("accession") != acc:
        return "", ""
    loc = str(ts.get("locator") or "")
    m = TEXT_STATED_ELEMENT.search(loc)
    if m:
        _a, page, src = proven_locator(acc, stmt, None, m.group(1), idx, note_lookup)
        if page:
            return page, "text_stated_" + src
    m = TEXT_STATED_PAGE.match(loc)
    if m:
        return f"R{m.group(1)}.htm", "text_stated_locator"
    return "", ""


def _num(v: Any) -> str:
    d = Decimal(str(v))
    return format(d.quantize(Decimal(1)) if d == d.to_integral_value() else d, "f")


def load_fix_pages(
    reads_dir: Path, lines_dir: Path | None = None
) -> dict[tuple[str, str, str, str], dict[str, int]]:
    """(ticker, data_point, period_end, accession) -> {tag: R page} from the per-part evidence of the fix rows
    (reads/fixes/*.csv, node text 'Tag=value [BS R4:20 ...]') and of the structural total_debt CSV
    (tags/line_map/total_debt-*.csv). A NOTE node carries no page, so it is never in the result. Keyed by accession:
    a page is used only for the same filing."""
    out: dict[tuple[str, str, str, str], dict[str, int]] = {}
    node = re.compile(r"(?:^|;\s*)([A-Za-z0-9]+)=[-0-9.]+ \[(?:IS|BS|CF|CI|EQ) R(\d+):")

    def take(t: str, dp: str, pe: str, acc: str, nodes: str) -> None:
        for m in node.finditer(nodes or ""):
            out.setdefault((t, dp, pe, acc), {})[m.group(1)] = int(m.group(2))

    for f in sorted((reads_dir / "fixes").glob("*-fixes-*.csv")):
        t = f.name.split("-fixes-")[0]
        with f.open(newline="") as fh:
            for r in csv.DictReader(fh):
                tags = (r.get("tags") or "").split("+")
                pages = (r.get("r_page") or "").split("+")
                if len(tags) == len(pages):
                    for tg, pg in zip(tags, pages):
                        m = re.fullmatch(r"R(\d+)\.htm", pg.strip())
                        if m:
                            out.setdefault(
                                (
                                    t,
                                    r.get("data_point", ""),
                                    r.get("period_end", ""),
                                    r.get("accession", ""),
                                ),
                                {},
                            )[tg.split(":")[-1].strip()] = int(m.group(1))
    ld = lines_dir or reads_dir.parent.parent / "tags" / "line_map"
    for f in sorted(ld.glob("total_debt-*.csv")):
        with f.open(newline="") as fh:
            for r in csv.DictReader(fh):
                take(
                    r.get("ticker", ""),
                    "total_debt",
                    r.get("period_end", ""),
                    r.get("accession", ""),
                    r.get("nodes", ""),
                )
    return out


def instance_pages(path: Path | None = None) -> dict[tuple[str, str], str]:
    """(accession, 'Tag[Axis=Member]') -> 'R<n>.htm' from the r_page column of the committed instance-facts file
    (read here, not in common/instance_facts.py, which is a hashed proof source), every file of FACTS_PATHS (or the one path
    given; a row with an `axis` column names its own axis). A conflicting page drops the key."""
    out: dict[tuple[str, str], str] = {}
    bad: set[tuple[str, str]] = set()
    for p in (path,) if path else instance_facts.FACTS_PATHS:
        if not p.exists():
            continue
        with p.open(newline="") as fh:
            for r in csv.DictReader(fh):
                raw_axis = (r.get("axis") or "").strip()
                member = (
                    (
                        r.get("member")
                        if raw_axis
                        else r.get("balance_sheet_location_member")
                    )
                    or ""
                ).strip()
                page = (r.get("r_page") or "").strip()
                if not member or not page:
                    continue
                name = member.rpartition(":")[2]
                if name.endswith("Member") and name != "Member":
                    name = name[: -len("Member")]
                axis = (
                    raw_axis.rpartition(":")[2]
                    if raw_axis
                    else instance_facts.LOCATION_AXIS
                )
                if axis.endswith("Axis") and axis != "Axis":
                    axis = axis[: -len("Axis")]
                k = (
                    r["adsh"].strip(),
                    instance_facts.part_tag(r["tag"].strip(), f"{axis}={name};"),
                )
                if k in out and out[k] != page:
                    bad.add(k)
                out[k] = page
    for k in bad:
        del out[k]
    return out


def instance_part_page(
    acc: str, tag: str, pages: dict[tuple[str, str], str] | None = None
) -> str:
    """'R<n>.htm' of an instance-sourced part `Tag[Axis=Member]` in filing `acc`, from the instance-facts file's
    r_page. Unknown: ''. Never another filing's page."""
    return (pages if pages is not None else instance_pages()).get((acc, tag), "")


def statement_page_fallback(
    acc: str, stmt: str, instant: bool, idx: LocatorIndex
) -> tuple[str, str]:
    """(R page, source) of the cell's statement in filing `acc` ONLY: the docmap statement if it is a main
    statement, else (a parenthetical or off-face share count of an instant data point) the balance sheet. A cell with
    no statement (a not_presented reason: the line is absent) cites the statement where its absence is shown: the
    balance sheet for an instant data point, the income statement otherwise (Dhairya, 2026-11-14)."""
    # a note stmt (NOTE, UN: the data point lives in a note, so this filing's faces do not print it) is "no
    # statement" here: the live PM amortization FY2022 REASON has stmt NOTE and cited no page (2026-11-14)
    stmt = "" if stmt in ("NOTE", "UN") else stmt
    # a main statement the filing does not carry as its own report (META dividends per share: no EQ report) falls
    # back the same way: the income statement shows the absence of a duration line
    fallback = ["BS"] if instant else ["IS"]
    for st in [stmt] + fallback:
        rep = idx.stmt_report(acc, st) if st else None
        if rep is not None:
            return _page(rep), "evidence_acc_stmt_page"
    return "", ""


def parts_locator(
    checks: Any,
    acc: str | None,
    idx: LocatorIndex,
    note_lookup: dict[tuple[str, str], int] | None,
    fix_pages: dict[str, int] | None,
    inst_pages: dict[tuple[str, str], str] | None = None,
) -> tuple[str, int]:
    """(parts text, parts whose page is unknown) of a component-sum cell: ';'-joined tag=value@acc#R<page>, one per
    part of the proof's checks.component_parts. The accession is the proof's shown accession and every page is of
    THAT filing: a face part from fsn.line, a note part (checks.note_facts) from the same filing's pre.tsv lookup,
    then the fix rows' per-part page of that same accession. Unknown page: blank after '#'."""
    if not acc or not isinstance(checks, dict):
        return "", 0
    cp = checks.get("component_parts") or {}
    found = cp.get("found") or []
    if not found or (checks.get("claim") or {}).get("kind") != "component":
        return "", 0
    stmt = (checks.get("claim") or {}).get("stmt")
    notes = set(cp.get("note_facts") or [])
    out, blank = [], 0
    for p in found:
        tag = p.get("tag") or ""
        rep: int | None = None
        if tag in notes:
            rep = (note_lookup or {}).get((acc, tag))
            if rep is None:
                # a note fact that THIS filing also prints on a statement line (MRK FY2019
                # OtherNonoperatingIncomeExpense, IS face R3 line 7 of 0000310158-22-000003): that face report
                hits = idx.tag.get((acc, tag), [])
                same = [r for s_, r in hits if s_ == stmt] or [
                    r for s_, r in hits if s_ in STATEMENT_STMTS
                ]
                rep = min(same) if same else None
        else:
            hits = idx.tag.get((acc, tag), [])
            same = [r for s_, r in hits if s_ == stmt] or [
                r for s_, r in hits if s_ in STATEMENT_STMTS
            ]
            rep = min(same) if same else None
            if rep is None:
                rep = (note_lookup or {}).get((acc, tag))
        if rep is None and fix_pages:
            rep = fix_pages.get(tag)
        page = "" if rep is None else f"R{rep}"
        if tag == rcom.FACE_LABEL_PART:
            # no fact carries this part: the proof re-read it from a face line, so it cites that line's page and line
            read = checks.get("face_label_count") or {}
            if read.get("accession") == acc and read.get("report"):
                page = f"R{read['report']}:{read['line']}"
        if rep is None and instance_facts.is_instance_part(tag):
            # an instance-sourced part (Tag[Axis=Member]): the page of the committed instance-facts file, for THIS filing
            page = instance_part_page(acc, tag, inst_pages).replace(".htm", "")
        if not page and "[" in tag:
            # a member part (Tag[Axis=Member]: shares by class on the balance-sheet parenthetical, cost of revenue by
            # product on the income statement, a related-party line): its member row is printed on the report that
            # prints the BASE tag in THIS filing (statement line first, then the note lookup)
            base = tag.split("[", 1)[0]
            hits = idx.tag.get((acc, base), [])
            same = [r for s_, r in hits if s_ == stmt] or [
                r for s_, r in hits if s_ in STATEMENT_STMTS
            ]
            brep = min(same) if same else (note_lookup or {}).get((acc, base))
            if brep is not None:
                page = f"R{brep}"
        if not page:
            blank += 1
        sign = "-" if p.get("sign") == -1 else ""
        out.append(f"{sign}{tag}={_num(p.get('value'))}@{acc}#{page}")
    return ";".join(out), blank


def reason_locator(
    evidence: list[tuple], stmt: str | None, idx: LocatorIndex
) -> tuple[str, str, str, str]:
    """(accession, r_page, source, printed label) from the covering map rows' evidence
    (adsh, report, line, plabel, row stmt). The adsh and the report are of one row, so one filing."""
    for adsh, rep, ln, label, rstmt in evidence:
        if not adsh:
            continue
        if rep is None and ln is not None and rstmt and (adsh, rstmt, ln) in idx.line:
            rep = idx.line[(adsh, rstmt, ln)]
        if not label and rep is not None and ln is not None:
            label = idx.pos.get((adsh, rep, ln), ("", "", ""))[2]
        if rep is None and label and (adsh, label) in idx.plabel:
            rep = idx.plabel[(adsh, label)]
        if rep is not None:
            return adsh, _page(rep), "evidence_report", label or ""
        srep = idx.stmt_report(adsh, stmt or rstmt or "")
        if srep is not None:
            return adsh, _page(srep), "evidence_stmt", label or ""
        return adsh, "", "evidence_acc_no_page", label or ""
    return "", "", "none", ""


def reason_fields(cls: str, code: str | None, text: str | None) -> tuple[str, str]:
    """(reason_code, reason_text): only a non-PROVEN cell carries them (a stale text on a value contradicts it)."""
    if cls == "PROVEN":
        return "", ""
    return code or "", text or ""


def combined_reason_text(text: str | None, label: str) -> str:
    """The stored combined reason quotes the printed label; an empty quote is replaced by the evidence's label."""
    text = text or ""
    if "combined line ''" in text:
        text = text.replace(
            "combined line ''",
            f"combined line '{label}'"
            if label
            else "combined line (printed label not recorded)",
        )
    return text


def stale_reason_text(why: list[str] | None) -> str:
    """The reason text of a proof_stale cell: the rules whose version moved since its newest proof row. Pure."""
    return (
        "proof at an older rule version ("
        + ", ".join(why or ["unrecorded"])
        + "); re-proved by the next rule-scoped proof --write"
    )


def stale_summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Shown proof_stale cells per moved rule ('cells' = all of them): the cells a rule-scoped proof --write
    re-proves. The hourly export is read-only, so it reports them; the flow's proof step re-proves them. Pure."""
    out: Counter = Counter()
    for r in rows:
        if r.get("reason_code") == PROOF_STALE and r.get("display") in (
            OPEN,
            SHOWN_VALUE,
        ):
            out["cells"] += 1
            out.update(r.get("_stale_rules") or ["unrecorded"])
    return dict(out.most_common())


def cls_is_value(svalue: Any, verdict: str | None) -> bool:
    """Parts are listed for a cell that serves a value with a proof row."""
    return svalue is not None and verdict is not None


def classify(
    proof_verdict: str | None,
    proof_reason: str | None,
    proof_value: Decimal | None,
    served_value: Decimal | None,
    blank_state: str | None,
    blank_reason: str | None,
    tagmap_decision: str | None,
    docmap_status: str | None,
    blank_defect_class: str | None = None,
    tagmap_reason_class: str | None = None,
    in_template: bool | None = None,
    combined_evidence: bool = False,
    stale_proof: bool = False,
) -> tuple[str, str | None]:
    """(class, reason_code). Pure. Precedence: proof verdict, served-but-unproven value, stored reason, blank.
    stale_proof: the cell has no current proof row but its newest floor row is at an older rule version."""
    if proof_verdict == "PROVEN":
        if served_value is None:
            return "BLANK", "proof_proven_but_no_served_value"
        if proof_value is None or served_value != proof_value:
            return "UNCHECKED", "proof_is_for_another_value"
        return "PROVEN", None
    if proof_verdict == "DISAGREE":
        return "DISAGREE", proof_reason
    if proof_verdict == "UNCHECKED":
        return "UNCHECKED", proof_reason or "proof_unchecked"
    if served_value is not None:
        return "UNCHECKED", PROOF_STALE if stale_proof else "no_proof_row"
    if proof_verdict == "NOT_PRESENTED":
        return "REASON", proof_reason or "not_presented"
    # a combined line with filing evidence (accession, printed line, R page) is the reason: the filing prints one line
    # that spans this data point and others. Without evidence a not_in_template on an in-template point is a contradiction.
    if combined_evidence:
        return "REASON", COMBINED
    # era_unmapped: the era guard found no filing-checked mapping for that year. A gap in the map, not a reason.
    # a stored gap code (mapper/gap_reasons.GAP_CODES) is the specific cause of the same gap: it stays BLANK
    if blank_reason in gr.GAP_CODES:
        return "BLANK", blank_reason
    if tagmap_decision and tagmap_reason_class == UNMAPPED and not blank_state:
        return "BLANK", UNMAPPED
    # not_in_template on a data point the company's current template includes is a contradiction, never a reason
    if in_template and (
        blank_state == "not_in_template" or tagmap_decision == "not_in_template"
    ):
        return "BLANK", "not_in_template_but_in_template"
    if blank_state in REASON_STATES:
        return "REASON", blank_reason or blank_state
    if blank_state == "defect" and (
        (blank_reason and HELD_RE.match(blank_reason))
        or blank_defect_class in HELD_DEFECT_CLASSES
    ):
        return "HELD", blank_reason or blank_defect_class
    if tagmap_decision in ("not_presented", "not_in_template"):
        return "REASON", f"company_tag_map:{tagmap_decision}"
    if blank_state == "defect":
        return "BLANK", blank_reason or "defect"
    if docmap_status == NO_DOCMAP:
        return "BLANK", NO_DOCMAP
    if docmap_status and docmap_status != "mapped":
        return "BLANK", f"docmap_{docmap_status.replace(' ', '_')}_not_loaded"
    return "BLANK", "no_value_no_reason"


@dataclass(frozen=True)
class Company:
    rank: int
    ticker: str
    company_id: int
    excluded: str


# docmap_status of a cell whose company has no docmap (its template is the registry's, see registry_template)
NO_DOCMAP = "no_docmap"
# companies per build_rows call: every read is set-based over one chunk (`= any(ids)`), never a query per company or cell
CHUNK = 100
DEFAULT_TOP = 100


def parse_ranks(spec: str) -> tuple[int, int]:
    """'101-200' -> (101, 200); '500' -> (500, 500). Pure."""
    a, _, b = spec.strip().partition("-")
    try:
        lo, hi = int(a), int(b or a)
    except ValueError:
        raise SystemExit(f"--ranks wants N or N-M, got {spec!r}")
    if lo < 1 or hi < lo:
        raise SystemExit(f"--ranks wants 1 <= N <= M, got {spec!r}")
    return lo, hi


def load_company_ids_csv(path: Path) -> list[int]:
    """The company_id column of a CSV (a universe file, e.g. a 5k list). Sorted, no duplicates."""
    with path.open(newline="") as fh:
        ids = {
            int(r["company_id"])
            for r in csv.DictReader(fh)
            if (r.get("company_id") or "").strip()
        }
    if not ids:
        raise SystemExit(f"{path}: no company_id values")
    return sorted(ids)


def load_top(
    path: Path, n: int = DEFAULT_TOP, ranks: tuple[int, int] | None = None
) -> list[Company]:
    """Companies of the rank source with rank in `ranks` (inclusive), default 1..n."""
    lo, hi = ranks or (1, n)
    out = []
    with path.open(newline="") as fh:
        for r in csv.DictReader(fh):
            if r["rank"].isdigit() and lo <= int(r["rank"]) <= hi:
                out.append(
                    Company(
                        int(r["rank"]),
                        r["ticker"],
                        int(r["company_id"]),
                        (r.get("excluded") or "").strip().removeprefix("excluded:"),
                    )
                )
    return sorted(out, key=lambda c: c.rank)


def load_docmap(reads_dir: Path, ticker: str) -> dict[str, dict[str, str]]:
    files = sorted(reads_dir.glob(f"{ticker}-docmap-*.csv"))
    if not files:
        return {}
    with files[-1].open(newline="") as fh:
        return {r["data_point"]: r for r in csv.DictReader(fh)}


@lru_cache(maxsize=1)
def registry_template() -> dict[str, dict[str, str]]:
    """The template of a company with no docmap: every registry data point (metrics/registry/data_points.csv), status
    NO_DOCMAP and no statement. is_template_cell then keeps only the points that apply to the company's sector."""
    from scrooner_pipeline.metrics.registry import load_data_points

    return {
        dp: {"data_point": dp, "status": NO_DOCMAP, "stmt": ""}
        for dp in sorted({dp for dp, _sector in load_data_points()})
    }


def company_template(reads_dir: Path, ticker: str) -> dict[str, dict[str, str]]:
    """The filing-checked docmap when one exists, else the registry template (never an empty template)."""
    return load_docmap(reads_dir, ticker) or registry_template()


def reached_by_filing(
    end: date, filings: list[tuple[date, str]] | None, today: date
) -> bool:
    """True when `end` can be a cell period: it is not in the future and some annual filing has reached it (a 10-K whose
    period ends on or after `end`, within the day tolerance). The period table also holds cover-page instants that
    carry fiscal_period 'FY' (e.g. 2026-09-12 for a company whose last 10-K ends 2025-12-31); no filing has reached
    them, so they are not cells. A company with no annual filing in the store is left unfiltered (no evidence either
    way; the template check reports it). Pure."""
    if end > today:
        return False
    if not filings:
        return True
    last = max(p for p, _ in filings)
    return end <= last + timedelta(days=_DAY_TOL) or fsn_end_matches(
        last, end, _DAY_TOL
    )


def _fy_periods(
    conn: Any,
    ids: list[int],
    today: date,
    annual: dict[int, list[tuple[date, str]]] | None = None,
) -> dict[tuple[int, int, str], tuple[date, date]]:
    """(company, fiscal_year, 'duration'|'instant') -> (start, end) of the company's fiscal year (duration >= 300 days)
    among the periods an annual filing has reached (reached_by_filing).

    core.period can hold several FY-labelled periods for one fiscal year: PG FY2024 has 2023-07-01..2024-06-30 and a
    stray 2023-10-01..2024-09-30; MU FY2023 has 2022-09-02..2023-08-31 and a calendar 2023; MU FY2026 has instants
    2026-09-03 and 2026-09-12. Taking the latest end keyed 78 open cells to a quarter date (Dhairya, 2026-11-21). The
    period is anchored to the annual filings instead: a candidate must end at an annual filing's period (fsn_end_matches,
    which allows 52/53-week ends and the SEC's month-end rounding), and the closest one wins (ties: later end). A year
    with no matching annual filing in the store keeps the latest end (no evidence either way)."""
    cur = conn.execute(
        """select company_id, fiscal_year, period_type, start_date, end_date from core.period
           where company_id = any(%s) and fiscal_period = 'FY' and fiscal_year >= %s and end_date <= %s""",
        (ids, FIRST_FY, today),
    )
    cands: dict[tuple[int, int, str], list[tuple[date, date]]] = defaultdict(list)
    for cid, fy, ptype, s, e in cur.fetchall():
        if ptype == "duration" and (e - s).days < 300:
            continue
        if annual is not None and not reached_by_filing(e, annual.get(cid), today):
            continue
        cands[(cid, fy, ptype)].append((s, e))
    # 52/53-week filer or calendar filer, by vote over the years with ONE duration candidate (BLK, BAC, KLAC are
    # calendar/month-end filers with a stray 364-day duplicate; Deere and MU are 52/53-week filers)
    votes: dict[int, int] = defaultdict(int)
    for (cid, _fy, ptype), periods in cands.items():
        if ptype == "duration" and len(periods) == 1:
            votes[cid] += 1 if _whole_weeks(periods[0]) else -1
    best: dict[tuple[int, int, str], tuple[date, date]] = {}
    for key, periods in cands.items():
        best[key] = pick_fy_period(
            periods, (annual or {}).get(key[0]), weekly=votes.get(key[0], 0) > 0
        )
    return best


def _whole_weeks(se: tuple[date, date]) -> bool:
    return (se[1] - se[0]).days + 1 in (364, 371)


def _style_fits(se: tuple[date, date], weekly: bool) -> bool:
    """An instant fits either style; a duration fits when its length is the company's kind of year."""
    if se[0] == se[1]:
        return True
    return _whole_weeks(se) if weekly else (se[1] - se[0]).days + 1 in (365, 366)


def pick_fy_period(
    periods: list[tuple[date, date]],
    filings: list[tuple[date, str]] | None,
    weekly: bool = False,
) -> tuple[date, date]:
    """The (start, end) among one fiscal year's candidate periods that ends at an annual filing's period. Order: the
    company's year length first (`weekly`: 364 or 371 days, a 52/53-week year; else 365 or 366 days), then the closest
    end in days, then the later end, then the earlier start. The filing period is month-end rounded for 52/53-week
    filers (Deere's 10-Ks say 10-31 for FY2015, which ended 2015-11-01, and FY2016, which ended 2016-10-30), so the
    length decides between duplicates. No annual filing matches any candidate: the latest end (the old rule). Pure."""
    ends = [p for p, _ in filings or []]

    def dist(e: date) -> int | None:
        near = [abs((e - p).days) for p in ends if fsn_end_matches(p, e, _DAY_TOL)]
        return min(near) if near else None

    anchored = [(d, se) for se in periods if (d := dist(se[1])) is not None]
    if anchored:
        return min(
            anchored,
            key=lambda x: (
                not _style_fits(x[1], weekly),
                x[0],
                -x[1][1].toordinal(),
                x[1][0].toordinal(),
            ),
        )[1]
    return max(periods, key=lambda se: (se[1], -se[0].toordinal()))


def _with_stated_why(proof: tuple) -> tuple:
    """(verdict, reason_code, ..., checks): an UNCHECKED row has no reason_code (0114 check), so a stated claim's reason
    is read back from its check, and the cell says why it is open instead of `proof_unchecked`. Pure."""
    checks = proof[-1] or {}
    if proof[0] == "UNCHECKED" and not proof[1]:
        for key in ("stated_zero", "text_stated"):
            if (checks.get(key) or {}).get("why") == TEXT_NOT_STORED:
                return (proof[0], TEXT_NOT_STORED, *proof[2:])
    return proof


def load_current_proofs(
    conn: Any,
    ids: list[int],
    names: list[str],
    stale: dict[tuple[int, str, date, date], list[str]] | None = None,
    grains: tuple[str, ...] = ("FY", "I"),
) -> dict[tuple[int, str, date, date], tuple]:
    """The verdict of each cell key: its newest analytics.cell_proof row at the CURRENT floor version whose recorded rules
    are all at their current version (proof/rules.py row_is_current; a row with no record is not current).
    A row of an older detector is history, never the verdict (a held cell is not re-proved, so a pre-R13
    restated_copies_disagree row outlived its rule for 48 MSFT cells).
    `stale`, when given, receives the keys whose newest floor row is NOT current, with why (rules.stale_rules): such a
    cell has a verdict at an older rule version (proof_stale), not a missing proof. `grains`: the cell_proof grains read
    (the FY export reads FY and I; the quarter grain reads Q, whose (start, end) keys never collide with a year's)."""
    proofs: dict[tuple[int, str, date, date], tuple] = {}
    # chunked by company: one scan over the whole top-100 dropped the pooled connection (3 of 3 runs, 2026-11-16)
    for i in range(0, len(ids), 10):
        for row in conn.execute(
            """select distinct on (company_id, data_point_name, period_start, period_end)
                      company_id, data_point_name, period_start, period_end, verdict, reason_code, reason_text,
                      shown_value, shown_tag, shown_accession, position_source, fsn_stmt, fsn_line, checks
               from analytics.cell_proof
               where company_id = any(%s) and data_point_name = any(%s) and basis = 'latest'
                 and detector_version = %s
                 and period_grain = any(%s) and period_end >= %s
               order by company_id, data_point_name, period_start, period_end, proved_at desc, id desc""",
            (
                ids[i : i + 10],
                names,
                DETECTOR_VERSION,
                list(grains),
                date(FIRST_FY - 1, 1, 1),
            ),
        ).fetchall():
            # ONE-PATH step 1: current = at the floor AND every rule the row used is at its current version
            if row_is_current(DETECTOR_VERSION, row[13], DETECTOR_VERSION):
                proofs[(row[0], row[1], row[2], row[3])] = _with_stated_why(row[4:])
            elif stale is not None:
                stale[(row[0], row[1], row[2], row[3])] = stale_rules(row[13])
    return proofs


# one statement per batch keeps every read bounded: the latest-basis blank rows of 100 companies are ~1.35M random heap
# reads, which passed the 10 minute statement_timeout under load (runs 51682187348, 51771537990)
BLANK_BATCH = 5
# the accessions one derived-part fact read asks for (run 51637341063: one read over every accession passed 60s)
FACT_BATCH = 50


def load_served(conn: Any, ids: list[int], names: list[str]) -> list[tuple]:
    """(company, concept, start, end, value, family, fact id) of the served FY facts. Read BLANK_BATCH companies at a
    time: over 100 companies the planner scans all of canonical_fact and core.period (3 minutes, run 51845664782);
    a few companies use the company indexes (under half a second)."""
    out: list[tuple] = []
    for i in range(0, len(ids), BLANK_BATCH):
        out.extend(
            conn.execute(
                """select f.company_id, c.name, p.start_date, p.end_date, f.value, f.family, f.id
                   from analytics.canonical_fact f join core.period p on p.id = f.period_id
                   join analytics.canonical_concept c on c.id = f.canonical_concept_id
                   where f.company_id = any(%s) and c.name = any(%s) and p.fiscal_period = 'FY' and p.fiscal_year >= %s""",
                (ids[i : i + BLANK_BATCH], names, FIRST_FY),
            ).fetchall()
        )
    return out


def load_latest_blanks(
    conn: Any, ids: list[int], names: list[str]
) -> dict[tuple[int, str, date, date], tuple]:
    """(company, data point, start, end) -> (state, reason_code, reason_text, defect_class) of the cell's newest
    latest-basis cell_blank_reason row. Read BLANK_BATCH companies at a time; a key holds its company, so batching
    cannot change which row is newest."""
    blanks: dict[tuple[int, str, date, date], tuple] = {}
    for i in range(0, len(ids), BLANK_BATCH):
        for row in conn.execute(
            """select distinct on (company_id, data_point_name, period_start, period_end)
                      company_id, data_point_name, period_start, period_end, state, reason_code, reason_text,
                      defect_class
               from analytics.cell_blank_reason
               where company_id = any(%s) and data_point_name = any(%s) and basis = 'latest'
                 and period_grain in ('FY', 'I') and period_end >= %s
               order by company_id, data_point_name, period_start, period_end, created_at desc, id desc""",
            (ids[i : i + BLANK_BATCH], names, date(FIRST_FY - 1, 1, 1)),
        ).fetchall():
            blanks[(row[0], row[1], row[2], row[3])] = row[4:]
    return blanks


def _statement_pages(
    conn: Any, ids: list[int]
) -> dict[tuple[int, date, str], tuple[str, str]]:
    """(company, fiscal year end, statement code) -> (accession, 'R<n>.htm') of that year's own 10-K: the report that
    carries most of the statement's lines (fsn.line.stmt) in the filing whose period is the year end."""
    best: dict[tuple[int, date, str], tuple[int, str, str]] = {}
    for cid, period, acc, stmt, report, n in conn.execute(
        """select f.company_id, f.period, f.accession, l.stmt, l.report, count(*)
           from fsn.filing f join fsn.line l on l.filing_id = f.id
           where f.company_id = any(%s) and f.form in ('10-K', '10-K/A', '10-KT') and f.period is not null
             and l.stmt in ('IS', 'BS', 'CF', 'CI', 'EQ')
           group by f.company_id, f.period, f.accession, l.stmt, l.report""",
        (ids,),
    ).fetchall():
        k = (cid, period, stmt)
        if k not in best or (n, acc) > (best[k][0], best[k][1]):
            best[k] = (n, acc, f"R{report}.htm")
    return {k: (v[1], v[2]) for k, v in best.items()}


def own_year_page(
    stmt_pages: dict[tuple[int, date, str], tuple[str, str]],
    cid: int,
    end: date,
    stmt: str,
    by_cs: dict[tuple[int, str], list[tuple[date, tuple[str, str]]]] | None = None,
) -> tuple[str, str]:
    """The own-year statement page for a cell whose true period end is `end`. stmt_pages is keyed on fsn.filing.period
    (month-end rounding), so an exact lookup misses every 52/53-week year end; match with fsn_end_matches. Pure."""
    hit = stmt_pages.get((cid, end, stmt))
    if hit:
        return hit
    for p2, v in sorted(
        by_cs.get((cid, stmt), ()) if by_cs else _scan(stmt_pages, cid, stmt)
    ):
        if fsn_end_matches(p2, end, _DAY_TOL):
            return v
    return ("", "")


def _scan(
    stmt_pages: dict[tuple[int, date, str], tuple[str, str]], cid: int, stmt: str
) -> list[tuple[date, tuple[str, str]]]:
    return [(p, v) for (c, p, s), v in stmt_pages.items() if c == cid and s == stmt]


def stmt_pages_by_company(
    stmt_pages: dict[tuple[int, date, str], tuple[str, str]],
) -> dict[tuple[int, str], list[tuple[date, tuple[str, str]]]]:
    out: dict[tuple[int, str], list[tuple[date, tuple[str, str]]]] = defaultdict(list)
    for (c, p, s), v in stmt_pages.items():
        out[(c, s)].append((p, v))
    return out


def _locator_index(conn: Any, accessions: set[str], tags: set[str]) -> LocatorIndex:
    """fsn.line of the cited filings: every statement line, and the note lines (any stmt) of the tags shown.

    Egress fix (2026-11-28): the rows of a filing are read from the local cache (common/fsn_read_cache) while the
    filing's fsn.filing.src_sha256 is unchanged; only the missing filings go to the DB, all in batched queries."""
    from scrooner_pipeline.common import fsn_read_cache as rc

    idx = LocatorIndex()
    accs = sorted(a for a in accessions if a)
    tag_list = sorted(tags)
    shas = rc.filing_shas(conn, accs) if accs and rc.enabled() else {}
    key_tail = "|".join(list(STATEMENT_STMTS)) + "#" + ",".join(tag_list)
    hit: dict[str, tuple[list, list]] = {}
    miss: list[str] = []
    for acc in accs:
        got = (
            rc.get("locator", acc + "|" + key_tail, shas[acc])
            if shas.get(acc)
            else None
        )
        if got is None:
            miss.append(acc)
        else:
            hit[acc] = got
    fetched: dict[str, tuple[list, list]] = {a: ([], []) for a in miss}
    for i in range(0, len(miss), 1000):
        chunk = miss[i : i + 1000]
        for acc, report, line, stmt, tag, plabel in conn.execute(
            """select f.accession, l.report, l.line, l.stmt, t.tag, l.plabel
               from fsn.line l join fsn.filing f on f.id = l.filing_id join fsn.tag t on t.id = l.tag_id
               where f.accession = any(%s) and (l.stmt = any(%s) or t.tag = any(%s))""",
            (chunk, list(STATEMENT_STMTS), tag_list),
        ).fetchall():
            fetched[acc][0].append((acc, report, line, stmt, tag, plabel))
        for acc, report, title in conn.execute(
            """select f.accession, r.report, r.shortname
               from fsn.report r join fsn.filing f on f.id = r.filing_id
               where f.accession = any(%s) and r.shortname is not null""",
            (chunk,),
        ).fetchall():
            fetched[acc][1].append((acc, report, title))
    for acc, got in fetched.items():
        if shas.get(acc):
            rc.put("locator", acc + "|" + key_tail, shas[acc], got)
    hit.update(fetched)
    for acc in accs:
        lines, titles = hit[acc]
        for a2, report, line, stmt, tag, plabel in lines:
            idx.add(a2, report, line, stmt, tag, plabel)
        for a2, report, title in titles:
            idx.titles[(a2, report)] = title
    return idx


# the cells the last build_rows call put OUT of a company's template (read by the display-state writer)
OUT_CELLS: list[dict[str, Any]] = []


def _load_tagmap(conn: Any, ids: list[int]) -> dict[tuple[int, str], list[tuple]]:
    """(company, concept name) -> the analytics.company_tag_map not_presented / not_in_template / combined decisions:
    (decision, era_from, era_to, reason, reason_class, has_evidence, (adsh, report, line, plabel, stmt)). Read-only."""
    tagmap: dict[tuple[int, str], list[tuple]] = defaultdict(list)
    for (
        cid,
        name,
        dec,
        ef,
        et,
        reason,
        rclass,
        eadsh,
        erep,
        elab,
        eline,
        mstmt,
    ) in conn.execute(
        """select m.company_id, c.name, m.decision, m.era_from, m.era_to, m.reason, m.reason_class,
                  m.evidence_adsh, m.evidence_report, m.evidence_plabel, m.evidence_line, m.stmt
           from analytics.company_tag_map m join analytics.canonical_concept c on c.id = m.canonical_concept_id
           where m.company_id = any(%s) and m.decision in ('not_presented', 'not_in_template', 'combined')""",
        (ids,),
    ).fetchall():
        tagmap[(cid, name)].append(
            (
                dec,
                ef,
                et,
                reason,
                rclass,
                bool(eadsh and (erep or elab)),
                (eadsh, erep, eline, elab, mstmt),
            )
        )
    return tagmap


def _current_in_template(
    conn: Any, ids: list[int], today: date
) -> dict[tuple[int, str], bool]:
    """(company, data point) -> in_template of the company's CURRENT sector template (latest effective_from <= today)."""
    in_tpl: dict[tuple[int, str], bool] = {}
    for cid, dp, inn in conn.execute(
        """select t.company_id, t.data_point, t.in_template from analytics.company_data_point_template t
           where t.company_id = any(%s) and t.effective_from = (
             select max(effective_from) from analytics.company_data_point_template x
             where x.company_id = t.company_id and x.effective_from <= %s)""",
        (ids, today),
    ).fetchall():
        in_tpl[(cid, dp)] = bool(inn)
    return in_tpl


def build_rows(
    conn: Any,
    companies: list[Company],
    reads_dir: Path,
    today: date,
    note_lookup: dict[tuple[str, str], int] | None = None,
    fix_pages: dict[tuple[str, str, str, str], dict[str, int]] | None = None,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    docmapped = {c.company_id for c in companies if load_docmap(reads_dir, c.ticker)}
    templates = {c.company_id: company_template(reads_dir, c.ticker) for c in companies}
    live = list(companies)
    ids = [c.company_id for c in live]
    # the resolver loaders below read these companies' files only: every result is keyed by ticker, and reading the
    # whole directory (~1 GB) once per loader took minutes per company export
    tickers = {c.ticker for c in live}
    annual = _annual_filings(conn, ids)
    periods = _fy_periods(conn, ids, today, annual)
    names = sorted(
        {n for c in live for dp in templates[c.company_id] for n in candidates(dp)}
    )
    concept_id: dict[str, int] = {}
    statement_of: dict[str, str] = {}
    for i, n, st in conn.execute(
        "select id, name, statement from analytics.canonical_concept where name = any(%s)",
        (names,),
    ).fetchall():
        concept_id[n], statement_of[n] = i, st
    from scrooner_pipeline.mapper import structural_direct as sd

    gaps = gr.load_companies(conn, ids, sd.resolver_path())
    served: dict[tuple[int, str, date, date], Decimal] = {}
    served_family: dict[tuple[int, str, date, date], str] = {}
    served_fact_id: dict[tuple[int, str, date, date], int] = {}
    for cid, name, s, e, v, fam, fid in load_served(conn, ids, names):
        served[(cid, name, s, e)] = v
        served_family[(cid, name, s, e)] = fam or ""
        served_fact_id[(cid, name, s, e)] = fid
    stale: dict[tuple[int, str, date, date], list[str]] = {}
    proofs = load_current_proofs(conn, ids, names, stale)
    blanks = load_latest_blanks(conn, ids, names)
    tagmap = _load_tagmap(conn, ids)

    # the company's CURRENT sector template (latest effective_from <= today): data point -> in_template
    in_tpl = _current_in_template(conn, ids, today)

    stmt_pages = _statement_pages(conn, ids)
    stmt_by_cs = stmt_pages_by_company(stmt_pages)
    cited = {v[0] for v in stmt_pages.values()}
    cited |= {p[5] for p in proofs.values() if p[5]}
    cited |= {ev[6][0] for evs in tagmap.values() for ev in evs if ev[6][0]}
    shown_tags = {
        t.strip() for p in proofs.values() if p[4] for t in p[4].split(",") if t.strip()
    }
    idx = _locator_index(conn, cited, shown_tags)
    earliest = _earliest_filings(conn, ids)
    # one read of every 10-K / 10-Q column: the annual ones feed the no-filing reason guard, all of them the
    # hide audit's period test (a year some 10-K or 10-Q presents is never hidden as pre-filing)
    periodic_columns = ha.read_presenting_columns(conn, ids)
    sectors = load_sectors(conn, ids)
    columns = {
        cid: [x for x in cols if x.form in cg.ANNUAL_FORMS]
        for cid, cols in periodic_columns.items()
    }

    rows: list[dict[str, Any]] = []
    no_years: set[int] = set()
    for c in live:
        years = sorted({fy for (cid, fy, _t) in periods if cid == c.company_id})
        if not years:
            no_years.add(c.company_id)
            continue
        sector = sectors.get(c.company_id, "general")
        for dp, dm in sorted(templates[c.company_id].items()):
            if not is_template_cell(dp, dm, sector):
                continue
            ptype = "instant" if dp in INSTANT_DPS else "duration"
            for fy in years:
                per = periods.get((c.company_id, fy, ptype))
                if per is None:
                    continue
                s, e = per
                cand = candidates(dp)
                svalue = sname = sfid = None
                sfam = ""
                for n in cand:
                    if (c.company_id, n, s, e) in served:
                        svalue, sname = served[(c.company_id, n, s, e)], n
                        sfam = served_family.get((c.company_id, n, s, e), "")
                        sfid = served_fact_id.get((c.company_id, n, s, e))
                        break
                prow = brow = pname = None
                srules: list[str] | None = None
                for n in ([sname] if sname else []) + cand:
                    if prow is None and (c.company_id, n, s, e) in proofs:
                        prow, pname = proofs[(c.company_id, n, s, e)], n
                    if srules is None and (c.company_id, n, s, e) in stale:
                        srules = stale[(c.company_id, n, s, e)]
                    if brow is None and (c.company_id, n, s, e) in blanks:
                        brow = blanks[(c.company_id, n, s, e)]
                tm = None
                comb = False
                covering: list[tuple[bool, tuple]] = []
                for n in cand:
                    for dec, ef, et, why, rcl, evid, evt in tagmap.get(
                        (c.company_id, n), []
                    ):
                        if (ef is None or ef <= e) and (et is None or et >= e):
                            is_comb = dec == "combined" or rcl in COMBINED_CLASSES
                            if evid and is_comb:
                                comb = True
                            if evt[0]:
                                covering.append((is_comb, evt))
                            if dec != "combined":
                                tm = (dec, why, rcl)
                (
                    verdict,
                    preason,
                    ptext,
                    pval,
                    ptag,
                    pacc,
                    psrc,
                    pstmt,
                    pline,
                    pchecks,
                ) = prow if prow else (None,) * 10
                parts, parts_blank = (
                    parts_locator(
                        pchecks,
                        pacc,
                        idx,
                        note_lookup,
                        (fix_pages or {}).get(
                            (c.ticker, dp, e.isoformat(), pacc or "")
                        ),
                    )
                    if cls_is_value(svalue, verdict)
                    else ("", 0)
                )
                cls, code = classify(
                    verdict,
                    preason,
                    pval,
                    svalue,
                    brow[0] if brow else None,
                    brow[1] if brow else None,
                    tm[0] if tm else None,
                    dm["status"],
                    brow[3] if brow else None,
                    tm[2] if tm else None,
                    in_tpl.get((c.company_id, dp)),
                    comb,
                    stale_proof=prow is None and srules is not None,
                )
                # ONE filing per locator: the accession and the page always come from the same fsn filing.
                #  - a cell with a proof: the proof's shown_accession and that filing's line/report of the shown tag;
                #  - a REASON: the covering map row's evidence_adsh and its evidence_report;
                #  - otherwise the year's own 10-K (accession and statement report both from it).
                dstmt = dm.get("stmt", "")
                label = ""
                if cls == "REASON" and covering:
                    # only evidence of a filing that presents THIS period counts; prefer such a row
                    ok_accs = eligible_filings(
                        annual.get(c.company_id, []), e, ptype == "instant"
                    )
                    covering = [x for x in covering if x[1][0] in ok_accs] or covering
                    pref = sorted(
                        covering,
                        key=lambda x: (x[0] != (code == COMBINED), x[1][1] is None),
                    )
                    acc, page, lsrc, label = reason_locator(
                        [x[1] for x in pref], dstmt, idx
                    )
                else:
                    acc, page, lsrc = proven_locator(
                        pacc, pstmt, pline, ptag, idx, note_lookup
                    )
                    if (
                        lsrc == "note_fact_report_not_stored"
                        and not (ptag or "").strip()
                    ):
                        # no shown tag: the page the proof's own filing read cites (same accession only)
                        page_, lsrc_ = text_stated_locator(
                            pchecks, acc, pstmt, idx, note_lookup
                        )
                        if page_:
                            page, lsrc = page_, lsrc_
                if (
                    lsrc
                    in (
                        "none",
                        "note_fact_report_not_stored",
                        "evidence_acc_no_page",
                    )
                    and not (acc and page)
                    and not (
                        # a PROVEN cell whose shown tag is a note fact cites that filing's NOTE page, never the
                        # statement page of the year (PM interest_expense: IS prints only 'Interest expense, net')
                        cls == "PROVEN" and lsrc == "note_fact_report_not_stored"
                    )
                ):
                    own_acc, own_page = own_year_page(
                        stmt_pages, c.company_id, e, dstmt, stmt_by_cs
                    )
                    if own_acc and not acc:
                        acc, page, lsrc = own_acc, own_page, "own_year"
                    elif own_acc and acc == own_acc and own_page:
                        page, lsrc = own_page, "own_year"
                if cls == "REASON" and acc and not page:
                    # accession without a page: the page of the cell's statement in THAT filing (a parenthetical
                    # share count is placed on the balance sheet of an instant data point); never another filing's
                    page_, lsrc_ = statement_page_fallback(
                        acc, dstmt, ptype == "instant", idx
                    )
                    if page_:
                        page, lsrc = page_, lsrc_
                # a REASON is evidence only from the cell's own-period filing (or a later one that presents the
                # period); a reason cited from any other filing is not evidence for this period
                cls, code = own_period_reason(
                    cls,
                    code,
                    acc,
                    annual.get(c.company_id, []),
                    e,
                    ptype == "instant",
                    earliest.get(c.company_id),
                    columns.get(c.company_id),
                )
                # a residual gap code is refined to its cause from the resolver rows and the stored filing periods
                served_as = dl.served_concept(dp, set(concept_id))
                concept = next(
                    (n for n in (served_as, *cand) if n in concept_id), served_as
                )
                if cls == "BLANK" and code in (UNMAPPED, NO_DOCMAP):
                    cause = gr.gap_reason(
                        gaps.get(c.company_id),
                        concept,
                        set(concept_id),
                        statement_of.get(concept, ""),
                        e,
                        ptype == "instant",
                    )
                    if cause:
                        code, ptext = cause, f"{gr.TEXT[cause]} ({cause})"
                        brow = None
                # reason text only on a non-PROVEN cell; a combined reason quotes the printed label of its evidence
                reason_text = reason_fields(
                    cls,
                    code,
                    stale_reason_text(srules)
                    if code == PROOF_STALE
                    else ptext
                    or (brow[2] if brow else None)
                    or (tm[1] if tm else None),
                )[1]
                if cls == "REASON" and code == COMBINED:
                    reason_text = combined_reason_text(
                        reason_text
                        or next(
                            (
                                w
                                for n in cand
                                for d_, f_, t_, w, rc_, ev_, et_ in tagmap.get(
                                    (c.company_id, n), []
                                )
                                if (f_ is None or f_ <= e)
                                and (t_ is None or t_ >= e)
                                and w
                            ),
                            "",
                        ),
                        label,
                    )
                ef_ = earliest.get(c.company_id)
                ann = annual.get(c.company_id, [])
                yp = year_presence(ann, ef_, e, ptype == "instant")
                in_window = [(p_, a_) for p_, a_ in ann if p_.year >= FIRST_FY - 1]
                shown = (
                    svalue
                    if svalue is not None
                    else (pval if cls == "DISAGREE" else None)
                )
                rows.append(
                    {
                        "rank": c.rank,
                        "ticker": c.ticker,
                        "company_id": c.company_id,
                        "data_point": dp,
                        "fiscal_year": fy,
                        "period_end": e.isoformat(),
                        "class": cls,
                        "reason_code": reason_fields(cls, code, "")[0],
                        "reason": reason_text or "",
                        "shown_value": "" if shown is None else format(shown, "f"),
                        "proof_verdict": verdict or "",
                        "verdict": verdict or "",
                        "accession": acc,
                        "r_page": page,
                        "locator_source": lsrc,
                        "evidence": "",
                        "_shown_acc": pacc or "",
                        "_family": sfam,
                        "_canonical_fact_id": sfid,
                        "_sector": sectors.get(c.company_id, "general"),
                        "tag": ptag or "",
                        "value_source": psrc
                        or ("canonical_fact" if svalue is not None else ""),
                        "docmap_status": dm["status"],
                        "parts": parts,
                        "_parts_blank": parts_blank,
                        "_stale_rules": srules if code == PROOF_STALE else None,
                        "_before_first_filing": yp["before_first"],
                        "_comparative_only": yp["comparative_only"],
                        "_presented": yp["presented"],
                        "_earliest_filing": ef_.isoformat() if ef_ else "",
                        "_first_presenting": yp["first_presenting"],
                        "_latest_10k": max(ann)[1] if ann else "",
                        "_first_10k": min(in_window)[1] if in_window else "",
                    }
                )
    rows, _out = split_out_of_template(rows, load_not_in_template(tickers=tickers))
    OUT_CELLS.clear()
    OUT_CELLS.extend(_out)
    resolve_derived(
        rows, load_input_prints(conn, rows), load_direct_derived(conn, rows)
    )
    attach_only_combined(rows, load_only_combined(tickers=tickers))
    attach_absent_in_own(rows, load_absent_in_own(tickers=tickers))
    companies_of_rows = {r["company_id"] for r in rows}
    attach_reporting_currencies(conn, rows, companies_of_rows)
    steps = load_resolver_steps(tickers=tickers)
    attach_redeemable_common(
        rows, rcom.load_signals(conn, {r["company_id"] for r in rows}), steps
    )
    attach_temp_equity_short(
        rows, rcom.load_face_signals(conn, {r["company_id"] for r in rows}), steps
    )
    attach_filing_read_hides(rows, load_filing_read_hides(tickers=tickers))
    attach_x243_holds(rows, load_x243_holds(tickers=tickers))
    attach_presence(rows, load_presence(conn, ids))
    ha.attach_period_presence(rows, periodic_columns, INSTANT_DPS)
    vocab = ha.build_vocab(resolver_dir=RESOLVER_DIR, tickers=tickers)
    ha.attach_line_hits(
        rows,
        ha.hits_by_row(
            ha.load_line_hits(conn, ids, vocab, date(FIRST_FY, 1, 1)),
            vocab,
            {c.company_id: c.ticker for c in live},
            {(r["company_id"], r["data_point"]) for r in rows},
            INSTANT_DPS,
        ),
        periodic_columns,
        INSTANT_DPS,
    )
    attach_stated_zero(rows, load_stated_zero(tickers=tickers))
    apply_display(rows)
    record_derived_parts(rows, load_derived_part_facts(conn, rows))
    # hide audit rule 4 (approver FAIL a1637b23c, SCHW shares_outstanding FY2022-25): a line-tested hidden year whose
    # presenting 10-K / 10-Q prints a line on one of the row's tags (family or a shown cell's parts) is reopened
    cand = ha.printed_year_candidates(rows)
    if cand:
        rtags = ha.row_tags(rows)
        ha.audit_printed_years(
            rows,
            ha.load_printed_tags(
                conn,
                sorted({r["company_id"] for r in cand}),
                set().union(*(rtags[(r["company_id"], r["data_point"])] for r in cand)),
            ),
            periodic_columns,
            INSTANT_DPS,
        )
    attach_restated_columns(conn, rows, steps)
    attach_badges(rows, steps)
    demote_untied_class_sums(rows)
    hold_inconsistent_totals(rows)
    _apply_split_basis(conn, rows)
    note: dict[int, str] = {}
    for c in companies:
        note_parts: list[str] = []
        if c.company_id in no_years:
            note_parts.append(
                f"NO_FY_PERIODS (no FY period since FY{FIRST_FY} reached by a 10-K)"
            )
        if c.company_id not in docmapped:
            note_parts.append("TEMPLATE_FROM_REGISTRY (no docmap)")
        if c.excluded:
            note_parts.append(f"excluded: {c.excluded}")
        if note_parts:
            note[c.company_id] = "; ".join(note_parts)
    return rows, note


def _apply_split_basis(conn: Any, rows: list[dict[str, Any]]) -> None:
    """X232 (mapper/split_basis.py): shown share counts on the latest split basis, pre-split EPS / DPS say so."""
    ids = sorted(
        {r["company_id"] for r in rows if r["data_point"] in split_basis.DATA_POINTS}
    )
    if not ids:
        return
    companies = split_basis.load_companies(conn, ids)
    counts = split_basis.apply_faces(rows, split_basis.load_faces(), companies)  # X236
    counts |= split_basis.apply(rows, companies)
    if counts:
        print(f"split basis (X232): {counts}", flush=True)


def build_rows_chunked(
    conn: Any,
    companies: list[Company],
    reads_dir: Path,
    today: date,
    note_lookup: dict[tuple[str, str], int] | None = None,
    fix_pages: dict[tuple[str, str, str, str], dict[str, int]] | None = None,
    chunk: int = CHUNK,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """build_rows over `companies` in chunks of `chunk` (rank order): each chunk's reads are set-based over its ids, so
    a 5,000-company run is 50 bounded passes, not one unbounded scan. OUT_CELLS holds every chunk's OUT cells after."""
    rows: list[dict[str, Any]] = []
    notes: dict[int, str] = {}
    outs: list[dict[str, Any]] = []
    for i in range(0, len(companies), chunk):
        part = companies[i : i + chunk]
        r, n = build_rows(conn, part, reads_dir, today, note_lookup, fix_pages)
        rows.extend(r)
        notes.update(n)
        outs.extend(OUT_CELLS)
        if len(companies) > chunk:
            print(
                f"chunk {i // chunk + 1}: {len(part)} companies, {len(r)} cells",
                flush=True,
            )
    OUT_CELLS.clear()
    OUT_CELLS.extend(outs)
    return rows, notes


# the sign of each DERIVED_INPUTS input in the identity (gross profit = revenue - cost; liabilities = assets - equity)
DERIVED_INPUT_SIGNS = {"gross_profit": (1, -1), "total_liabilities": (1, -1)}


def derived_input_parts(r: dict[str, Any], inputs: list[dict[str, Any] | None]) -> str:
    """The export's parts text (`[-]tag=value@accession#R<page>` joined by ';') of a cell derived from its proven
    inputs (certify_display reads it, founder 2026-11-22 registry badges), or '' when it cannot be stated exactly:
    every input must sit in ONE accession with an R page and a single tag (or its own parts), and the signed parts
    must sum to the shown value. An input sum that misses the value (total_liabilities = assets - parent equity when
    the balance sheet also prints NCI or temporary equity) gives '' and the cell stays with its identity check. Pure."""
    signs = DERIVED_INPUT_SIGNS.get(r["data_point"])
    if not signs or len(inputs) != len(signs) or r.get("shown_value", "") == "":
        return ""
    out: list[tuple[int, str, Decimal, str, str]] = []
    for sg, i in zip(signs, inputs, strict=True):
        if (
            i is None
            or not i.get("_shown_acc")
            or not i.get("r_page")
            or i.get("shown_value", "") == ""
        ):
            return ""
        acc = i["_shown_acc"]
        if i.get("parts"):
            for raw in str(i["parts"]).split(";"):
                m = re.match(
                    r"^(-?)([A-Za-z0-9_]+(?:\[[^\]]*\])?)=(-?[0-9.]+)@([0-9-]+)#(R?\d+)(?::\d+)?$",
                    raw.strip(),
                )
                if not m or m.group(4) != acc:
                    return ""
                out.append(
                    (
                        sg * (-1 if m.group(1) else 1),
                        m.group(2),
                        Decimal(m.group(3)),
                        acc,
                        m.group(5),
                    )
                )
            continue
        tags = [t for t in (i.get("tag") or "").split(",") if t]
        if len(tags) != 1:
            return ""
        page = re.match(r"^R?(\d+)", str(i["r_page"]))
        if not page:
            return ""
        out.append(
            (
                sg,
                tags[0].split(":")[-1],
                Decimal(str(i["shown_value"])),
                acc,
                f"R{page.group(1)}",
            )
        )
    if len({o[3] for o in out}) != 1 or sum(
        sg * v for sg, _t, v, _a, _p in out
    ) != Decimal(str(r["shown_value"])):
        return ""
    return ";".join(
        f"{'-' if sg < 0 else ''}{t}={_num(v)}@{a}#{pg}" for sg, t, v, a, pg in out
    )


def _vkey(v: Any) -> str:
    return format(Decimal(str(v)).normalize(), "f")


def _pending_derived(
    rows: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], list[dict[str, Any] | None]]]:
    by = {(r["company_id"], r["data_point"], r["fiscal_year"]): r for r in rows}
    return [
        (
            r,
            [
                by.get((r["company_id"], dp, r["fiscal_year"]))
                for dp in DERIVED_INPUTS.get(r["data_point"], ())
            ],
        )
        for r in rows
        # a derived cell the proof PROVES from its parts (rule derived_parts, 2026-12-22) still takes its derivation, parts
        # and evidence filing here: the proof row has no tag and no accession of its own, and a derived badge without
        # parts is opened (attach_badges)
        if r.get("_family") == DERIVED_FAMILY and r["class"] != "DISAGREE"
    ]


def direct_derived_evidence(
    claim: Any, part_values: list[Decimal], shown: str
) -> tuple[str, str, str] | None:
    """(parts text, accession, first page) of a derived-pair cell (shares issued - treasury, CI total - NCI), or None.
    `claim` is the resolver's derived row (structural_direct form: two signed parts, node values, R pages, ONE accession);
    `part_values` are the two values stored for exactly that accession and column. Valid only when the filing's own
    printed lines equal the resolver's node values and their signed sum equals the served value. The parts text is the
    export's parts format, `[-]tag=value@accession#R<page>` joined by ';'. Pure."""
    from scrooner_pipeline.mapper import structural_direct as sd

    if sd.derived_problem(claim) is not None or len(part_values) != 2 or shown == "":
        return None
    if any(
        Decimal(nv) != v for nv, v in zip(claim.node_values, part_values, strict=True)
    ):
        return None
    if part_values[0] - part_values[1] != Decimal(shown):
        return None
    text = ";".join(
        f"{'-' if sg < 0 else ''}{tag}={_num(v)}@{claim.accession}#R{loc[0]}"
        for (sg, _tx, tag), v, loc in zip(
            claim.parts, part_values, claim.locs, strict=True
        )
    )
    return text, claim.accession, f"R{claim.locs[0][0]}"


def load_direct_derived(
    conn: Any, rows: list[dict[str, Any]]
) -> dict[tuple[int, str, str], tuple[str, str, str]]:
    """(company, data point, period_end) -> direct_derived_evidence of the pending derived-pair cells (data points of
    structural_loader.DERIVED_DIRECT). The parts come from the resolver's derived row (committed evidence; the serve
    note is not stored) and are re-read from the stored facts of that one filing (core.fact, else fsn.value): a part
    missing from that filing, or a sum that is not the served value, leaves the cell UNCHECKED."""
    from scrooner_pipeline.mapper import structural_direct as sd

    pend = [
        r
        for r, _i in _pending_derived(rows)
        if r["data_point"] in sl.DERIVED_DIRECT and r.get("shown_value", "") != ""
    ]
    out: dict[tuple[int, str, str], tuple[str, str, str]] = {}
    path = sd.resolver_path()
    if not pend or path is None:
        return out
    ciks = dict(
        conn.execute(
            "select id, cik from core.company where id = any(%s)",
            (sorted({r["company_id"] for r in pend}),),
        ).fetchall()
    )
    for r in pend:
        cik = str(ciks.get(r["company_id"], "")).zfill(10)
        pe = date.fromisoformat(r["period_end"])
        claim = next(
            (
                c
                for c in sd.claims_for(path, cik)
                if c.decision == sd.DERIVED
                and c.data_point == r["data_point"]
                and fsn_end_matches(c.period_end, pe)
            ),
            None,
        )
        if claim is None or sd.derived_problem(claim) is not None:
            continue
        tags = {t for _s, _x, t in claim.parts}
        stored = sd._stored_values(
            conn, r["company_id"], {claim.accession}, tags, {pe, claim.period_end}
        )
        vals: list[Decimal] = []
        for (_s, _x, tag), nv in zip(claim.parts, claim.node_values, strict=True):
            got = None
            for end in (pe, claim.period_end):
                g = sd._part_value(stored[(claim.accession, tag, end)], Decimal(nv))
                if not isinstance(g, str):
                    got = g[0]
                    break
            if got is None:
                break
            vals.append(got)
        ev = direct_derived_evidence(claim, vals, r["shown_value"])
        if ev:
            out[(r["company_id"], r["data_point"], r["period_end"])] = ev
    return out


def load_input_prints(
    conn: Any, rows: list[dict[str, Any]]
) -> dict[tuple[int, str, str, str], set[str]]:
    """(company, period_end, tag, value) -> accessions of the annual filings that print that fact, for the single-tag
    PROVEN inputs of the derived cells still unresolved (C1 same-filing: one filing must print both inputs)."""
    want: set[tuple[int, str, str, str]] = set()
    for _r, inputs in _pending_derived(rows):
        for i in inputs:
            tags = [t for t in (i["tag"] or "").split(",") if t] if i else []
            if (
                i
                and i["class"] == "PROVEN"
                and len(tags) == 1
                and i["shown_value"] != ""
            ):
                want.add(
                    (i["company_id"], i["period_end"], tags[0], _vkey(i["shown_value"]))
                )
    out: dict[tuple[int, str, str, str], set[str]] = defaultdict(set)
    if not want:
        return out
    ids = sorted({k[0] for k in want})
    tags = sorted({k[2] for k in want})
    ends = sorted({date.fromisoformat(k[1]) for k in want})
    for cid, tag, end, start, ptype, value, acc in conn.execute(
        """select f.company_id, c.tag, p.end_date, p.start_date, p.period_type, f.value, fl.accession_number
           from core.fact f join core.concept c on c.id = f.concept_id join core.period p on p.id = f.period_id
           join core.filing fl on fl.id = f.filing_id
           where f.company_id = any(%s) and c.tag = any(%s) and p.end_date = any(%s) and not f.is_derived
             and fl.form in ('10-K', '10-K/A', '10-KT', '10-KT/A', '20-F', '20-F/A', '40-F', '40-F/A')""",
        (ids, tags, ends),
    ).fetchall():
        if ptype == "duration" and (end - start).days < 300:
            continue
        key = (cid, end.isoformat(), tag, _vkey(value))
        if key in want:
            out[key].add(acc)
    return out


def resolve_derived(
    rows: list[dict[str, Any]],
    prints: dict[tuple[int, str, str, str], set[str]] | None = None,
    direct: dict[tuple[int, str, str], tuple[str, str, str]] | None = None,
) -> None:
    """In place. A served cell of family derived_not_printed is DERIVED only when every input data point of the same
    company and fiscal year is PROVEN and all inputs sit in ONE filing: either the same shown_accession, or (`prints`,
    C1 same-filing) one annual filing that prints each input's served value under its tag, one of the inputs'
    locators being in that filing. The row then lists the derivation as `dp=value@accession`. Any other case is
    UNCHECKED derived_inputs_unproven."""
    for r, inputs in _pending_derived(rows):
        dd = (direct or {}).get(
            (r["company_id"], r["data_point"], r.get("period_end", ""))
        )
        if dd is not None:
            # a derived pair (issued - treasury, total CI - NCI): both signed parts are printed lines of ONE filing
            # (load_direct_derived); the parts and their R pages are the evidence
            r["class"], r["reason_code"] = "DERIVED", DERIVED_CODE
            r["evidence"] = r["parts"] = dd[0]
            r["_parts_blank"] = 0
            r["reason"] = (
                f"{r['data_point']} is not printed; derived from {dd[0]}, "
                "both parts printed in one filing"
            )
            r["accession"], r["r_page"], r["locator_source"] = (
                dd[1],
                dd[2],
                "derived_parts",
            )
            continue
        ok = (
            bool(inputs)
            and all(
                i is not None and i["class"] == "PROVEN" and i["_shown_acc"]
                for i in inputs
            )
            and len({i["_shown_acc"] for i in inputs if i}) == 1
        )
        host = None
        if (
            not ok
            and prints
            and inputs
            and all(i is not None and i["class"] == "PROVEN" for i in inputs)
        ):
            sets: list[set[str]] = []
            for i in inputs:
                tags = [t for t in (i["tag"] or "").split(",") if t] if i else []
                if i is None or len(tags) != 1 or i["shown_value"] == "":
                    sets = []
                    break
                sets.append(
                    prints.get(
                        (
                            i["company_id"],
                            i["period_end"],
                            tags[0],
                            _vkey(i["shown_value"]),
                        ),
                        set(),
                    )
                )
            common = set.intersection(*sets) if sets else set()
            host = next(
                (i for i in inputs if i and i["_shown_acc"] in common and i["r_page"]),
                None,
            )
            ok = host is not None
        if inputs:
            r["evidence"] = "; ".join(
                f"{i['data_point']}={i['shown_value']}@"
                f"{(host['_shown_acc'] if host else i['_shown_acc']) or '?'}"
                for i in inputs
                if i is not None
            )
        first = host or next((i for i in inputs if i is not None), None)
        if ok and first is not None:
            r["class"], r["reason_code"] = "DERIVED", DERIVED_CODE
            r["parts"] = derived_input_parts(r, inputs)
            r["_parts_blank"] = 0
            r["reason"] = (
                f"{r['data_point']} is not printed; derived from {r['evidence']}, "
                "inputs proven against one filing"
            )
            r["accession"], r["r_page"], r["locator_source"] = (
                first["accession"],
                first["r_page"],
                "derived_input",
            )
        else:
            r["class"], r["reason_code"] = "UNCHECKED", DERIVED_UNPROVEN


RESOLVER_DIR = Path(
    "data-team/tags/line_map"
)  # readers go through resolver_files (per-company dir or the single file)
OC_EVIDENCE_RE = re.compile(r"reported only combined: ([^|,]*)")


def load_not_in_template(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> set[tuple[str, str]]:
    """(ticker, data_point) pairs the CURRENT resolver (resolver_files: the per-company directory, else the newest resolver-all110-*.csv) decides `not_in_template` in every
    one of its rows (resolver .57: the bank data points for the non-bank companies). The pair is outside the company's
    grid. A pair with any other decision in some row is not returned. Missing file: empty."""
    files = rf.resolver_files(resolver_dir)
    seen: dict[tuple[str, str], bool] = {}
    if not files:
        return set()
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            key = (r["ticker"], r["data_point"])
            seen[key] = seen.get(key, True) and r.get("decision") == "not_in_template"
    return {k for k, all_out in seen.items() if all_out}


def split_out_of_template(
    rows: list[dict[str, Any]], out: set[tuple[str, str]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(kept, out_of_template). A cell whose (ticker, data_point) the resolver decides not_in_template is OUT: not a
    shown cell, not OPEN, in no count (Dhairya 2026-11-16). The existing in-template contradiction guard (a
    company_tag_map / blank-state not_in_template on a template point) is a different case and is untouched. Pure."""
    kept = [r for r in rows if (r["ticker"], r["data_point"]) not in out]
    dropped = [r for r in rows if (r["ticker"], r["data_point"]) in out]
    return kept, dropped


def load_only_combined(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> dict[tuple[str, str, str], tuple[str, str, str]]:
    """(ticker, data_point, period_end) -> (hide kind 'row'|'years', evidence text, accession) from the CURRENT resolver
    file on main (the newest resolver-all110-*.csv; the flags are read, never recomputed, and no resolver version is
    pinned). only_combined_row: the company never reports the pure figure in any year; only_combined_years: it does in
    other years (Dhairya 2026-11-16). Missing file or no flags: empty."""
    files = rf.resolver_files(resolver_dir)
    out: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    if not files:
        return out
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            flags = (r.get("flags") or "").split(";")
            if "only_combined" not in flags or r.get("grain") != "FY":
                continue
            kind = "row" if "only_combined_row" in flags else "years"
            m = OC_EVIDENCE_RE.search(r.get("nodes") or "")
            line = (m.group(1).strip() if m else "") or "unnamed line"
            out[(r["ticker"], r["data_point"], r["period_end"])] = (
                kind,
                f"reported only combined: {line}",
                r.get("accession") or "",
            )
    return out


def attach_only_combined(
    rows: list[dict[str, Any]],
    oc: dict[tuple[str, str, str], tuple[str, str, str]],
) -> None:
    """Carry the resolver's only_combined hide, its evidence text and its accession on each flagged non-value cell. The
    combined printed number stays in the data as evidence and is never shown as the standard data point. Pure."""
    # the resolver keys on the FSN month end (ADI 2016-10-31), a cell on the true 52/53-week end (2016-10-29): match with
    # fsn_end_matches on the same ticker and data point, and only when exactly one resolver period matches
    by_key: dict[tuple[str, str], list[tuple[date, tuple[str, str, str]]]] = (
        defaultdict(list)
    )
    for (tk, dp, pe), v in oc.items():
        by_key[(tk, dp)].append((date.fromisoformat(pe), v))
    for r in rows:
        if r["class"] in ("PROVEN", "DERIVED"):
            continue
        hit = oc.get((r["ticker"], r["data_point"], r["period_end"]))
        if hit is None:
            end = date.fromisoformat(r["period_end"])
            near = [
                v
                for d, v in by_key.get((r["ticker"], r["data_point"]), ())
                if fsn_end_matches(d, end)
            ]
            hit = near[0] if len(near) == 1 else None
        if hit:
            r["_only_combined"], r["evidence"], r["_oc_accession"] = hit
            if not r.get("accession"):
                r["accession"] = hit[2]


ABSENT_EVIDENCE = "no face-statement line for this role in the year's own 10-K (resolver not_presented, column own)"
_VALUED_DECISIONS = ("mapped", "component_sum", "derived_not_printed", "combined")


# ALLOWLIST: only data points checked against the filings may be hidden by this rule. The resolver's not_presented is a
# tag-list lookup and misses printed content: custom tags (QCOM interest paid, CVX sbc, CRM amortization), notes (NFLX
# trade receivables), MD&A (PH interest income), a line tagged as another element (T inventories as PrepaidExpenseCurrent),
# per-plan or quarterly-only prints (SCCO sbc, C/DHR/SYK dividends per share). FILING-CHECKED 2026-11-16, two verifier
# samples, 40 cells: operating_income 6/6, shares_outstanding 3/3, share_buybacks 6/6, 0 wrong. A data point is added
# here only after a >=20-cell filing check with 0 wrong; every other data point stays OPEN for the resolver to fill.
VERIFIED_ABSENT_HIDE = frozenset(
    {
        "operating_income",
        "shares_outstanding",
        "share_buybacks",
        # round 3, FILING-CHECKED 2026-11-16, 0 wrong each: current_assets + current_liabilities 20, gross_profit 20,
        # dividends_paid 20, total_debt 37 (all), share_buybacks re-sample 20. research_and_development FAILED
        # (MCK FY2021 R&D $74M stated in Item 1 after the face line was dropped) and stays out.
        "current_assets",
        "current_liabilities",
        "gross_profit",
        "dividends_paid",
        "total_debt",
        # round 4, FILING-CHECKED 2026-11-17: inventory 20 checked, 0 wrong (resolver .63+ face-label fix). sbc FAILED
        # (XOM/CVX note totals) and ppe_net FAILED outside the sample filter (GS Other-assets note 2014-21); both stay out.
        "inventory",
    }
)


def load_absent_in_own(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> dict[tuple[str, str], tuple[dict[str, str], list[date]]]:
    """Only VERIFIED_ABSENT_HIDE data points. (ticker, data_point) -> ({period_end: own accession} for cells the CURRENT resolver (resolver_files: the per-company directory, else the newest resolver-all110-*.csv)
    decides `not_presented` in the year's own 10-K, the resolver periods where the line IS printed). The resolver has no
    flag literally named absent_in_own_filing: the meaning is decision = not_presented, column = own, and not a
    before_first_10k / line_not_printed pre-filing year (those are other hides). `accession` is the evidence column.
    The printed periods feed the later-filing guard. Missing file: empty."""
    files = rf.resolver_files(resolver_dir)
    absent: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    printed: dict[tuple[str, str], list[date]] = defaultdict(list)
    if not files:
        return {}
    # a comparative_fill row's accession is a LATER filing's: that filing's own period is the period_end of the `own`
    # rows carrying the same accession (any data point)
    own_period: dict[tuple[str, str], date] = {}
    comparative: list[tuple[tuple[str, str], str, date]] = []
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            key = (r["ticker"], r["data_point"])
            if r.get("column") == "own" and r.get("accession"):
                own_period[(r["ticker"], r["accession"])] = date.fromisoformat(
                    r["period_end"]
                )
            if r["data_point"] not in VERIFIED_ABSENT_HIDE:
                continue  # unverified data point: never hidden by this rule, stays open for the resolver
            if r.get("decision") in _VALUED_DECISIONS:
                pe = date.fromisoformat(r["period_end"])
                if r.get("column") == "comparative" and r.get("accession"):
                    comparative.append((key, r["accession"], pe))
                else:
                    printed[key].append(pe)
                continue
            flags = (r.get("flags") or "").split(";")
            if (
                r.get("decision") != "not_presented"
                or r.get("column") != "own"
                or "before_first_10k" in flags
                or "line_not_printed" in flags
                or not r.get("accession")
            ):
                continue
            absent[key][r["period_end"]] = r["accession"]
    for key, acc, pe in comparative:
        # the line is printed by the filing that fills the comparative, not by a filing OF that period: the later-filing
        # guard asks whether THAT filing's columns carry the absent year (DHR/UBER FY2022 buybacks are filled from the
        # FY2024 10-K, which does not carry FY2020-21; the FY2022 10-K itself prints no line). Filing unknown: the
        # period itself (the strict old behaviour).
        printed[key].append(own_period.get((key[0], acc), pe))
    return {k: (v, printed.get(k, [])) for k, v in absent.items()}


def attach_absent_in_own(
    rows: list[dict[str, Any]],
    absent: dict[tuple[str, str], tuple[dict[str, str], list[date]]],
) -> None:
    """Mark each non-value cell the resolver decides not_presented in its own annual report as `_absent_own`, carrying
    the resolver accession as evidence (Dhairya 2026-11-16). Matching is only_combined's: same ticker and data point,
    exact period or fsn_end_matches, exactly one candidate. Guard, never hide a year a later annual report prints for
    the data point: a later resolver period inside the span eligible_filings gives (the later report's own column; it
    carries the year as a comparative) where the line is printed keeps the cell open, so the resolver fills it. Pure."""
    for r in rows:
        if r["class"] in ("PROVEN", "DERIVED"):
            continue
        got = absent.get((r["ticker"], r["data_point"]))
        if not got:
            continue
        cells, printed = got
        end = date.fromisoformat(r["period_end"])
        acc = cells.get(r["period_end"])
        if acc is None:
            near = [
                a
                for d, a in cells.items()
                if fsn_end_matches(date.fromisoformat(d), end)
            ]
            acc = near[0] if len(near) == 1 else None
        if acc is None:
            continue
        instant = r["data_point"] in INSTANT_DPS
        later = [
            d
            for d in printed
            if d > end
            and not fsn_end_matches(d, end, _DAY_TOL)
            and eligible_filings([(d, "L")], end, instant)
        ]
        if later:
            continue
        r["_absent_own"] = True
        r["_oc_accession"] = acc
        r["evidence"] = r.get("evidence") or ABSENT_EVIDENCE
        if not r.get("accession"):
            r["accession"] = acc


STATED_ZERO_FAMILY = "company_tag_map:stated_zero"
TEXT_STATED_FAMILY = "company_tag_map:text_stated"
# (accession, locator, quote, kind, value)
StatedRec = tuple[str, str, str, str, Decimal]


def load_stated_zero(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> dict[tuple[str, str], dict[str, StatedRec]]:
    """Rulings 2026-11-16 (Dhairya): (ticker, data_point) -> {period_end: (accession, locator, quote, kind, value)} for
    every VALID stated_zero / text_stated row of the newest resolver-all110-*.csv (same validation as serving: quote,
    locator, accession, value 0 / nonzero, quote_period == period_end). An invalid row is absent, so its cell stays
    what it was. Missing file: empty."""
    files = rf.resolver_files(resolver_dir)
    out: dict[tuple[str, str], dict[str, StatedRec]] = defaultdict(dict)
    if not files:
        return {}
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            kind = sl.stated_kind(r.get("decision", ""), r.get("flags", ""))
            if not kind:
                continue
            try:
                pe = date.fromisoformat(r["period_end"])
            except ValueError:
                continue
            if sl.stated_zero_problem(r, pe, r.get("accession", ""), kind):
                continue
            out[(r["ticker"], r["data_point"])][r["period_end"]] = (
                r["accession"],
                r["locator"].strip(),
                r["quote"].strip(),
                kind,
                Decimal(r["value"]),
            )
    return dict(out)


def attach_stated_zero(
    rows: list[dict[str, Any]],
    sz: dict[tuple[str, str], dict[str, StatedRec]],
) -> None:
    """A cell SERVED by the stated_zero or text_stated family whose resolver row is valid, of the same kind and the same
    value, is a shown value: `_stated_zero`, accession = the filing that states it, r_page = the section/page locator
    (the page gate accepts a section), evidence = the exact quote, column `stated_zero` or `text_stated` = Y so Ritwik
    can sample every such cell. Matching is the same ticker and data point and the exact period or exactly one
    fsn_end_matches period. Pure."""
    fam = {STATED_ZERO_FAMILY: sl.STATED_ZERO, TEXT_STATED_FAMILY: sl.TEXT_STATED}
    for r in rows:
        kind = fam.get(r.get("_family", ""))
        if kind is None or r.get("shown_value") in ("", None):
            continue
        got = sz.get((r["ticker"], r["data_point"]))
        if not got:
            continue
        rec = got.get(r["period_end"])
        if rec is None:
            end = date.fromisoformat(r["period_end"])
            near = [
                v for d, v in got.items() if fsn_end_matches(date.fromisoformat(d), end)
            ]
            rec = near[0] if len(near) == 1 else None
        if rec is None or rec[3] != kind or Decimal(r["shown_value"]) != rec[4]:
            continue
        r["_stated_zero"] = True
        r[kind] = "Y"
        r["accession"], r["r_page"], r["evidence"] = rec[0], rec[1], rec[2]
        r["locator_source"] = kind
        part = locator_valued_parts(rec[1], rec[0], rec[4]) or locator_part(
            rec[1], rec[0], rec[4]
        )
        if part and not r.get("tag") and not r.get("parts"):
            # a tagged statement is a printed value (badge as_printed), never a derivation: certify_display reads a cell
            # with neither tag nor parts as derived (MA cash_paid_for_interest FY2025, DPS FY2020-21, 2026-11-22)
            r["parts"] = part


# the tagged fact a text_stated / stated_zero locator names: 'R89.htm; ... (us-gaap:InterestExpenseDebt (note)) of ...',
# 'R94.htm (us-gaap:CommonStockDividendsPerShareDeclared [StatementEquityComponentsAxis=CommonStockMember]) of ...'
_LOCATOR_TAG = re.compile(
    r"^\s*R(?P<r>\d+)\.htm\b[^(]*\((?:[a-z][\w-]*):(?P<tag>[A-Za-z0-9_]+)(?:\s*\[(?P<dims>[^\]]+)\])?"
)


_VALUED_TERM = re.compile(
    r"(?:^|(?P<sign>[-+]))\s*(?:[a-z][\w-]*):(?P<tag>[A-Za-z0-9_]+)(?:\s*\[(?P<dims>[^\]]+)\])?=(?P<val>-?[0-9.]+)"
)
_LOCATOR_HEAD = re.compile(r"^\s*R(?P<r>\d+)\.htm\b[^(]*\((?P<body>.*)\)\s+of\s")


def locator_valued_parts(locator: str, accession: str, value: Decimal) -> str:
    """The parts of a read whose element lists every printed line with its value ('R2.htm (us-gaap:A=4751000000 +
    us-gaap:B=6468000000 + bmy:C=97000000) of ...'): '[-]Tag=value@accession#R<n>' joined by ';' when the signed
    values sum to the shown value, else ''. A summed cell (badge derived:sum(...)) is shown only with its parts
    (verifier 2026-11-22: BMY operating_expenses FY2017-18 had none). Pure."""
    m = _LOCATOR_HEAD.match(locator or "")
    if not m or not accession:
        return ""
    body = m["body"]
    terms = list(_VALUED_TERM.finditer(body))
    if len(terms) < 2:
        return ""
    total = Decimal(0)
    out = []
    for t in terms:
        v = Decimal(t["val"])
        sg = -1 if t["sign"] == "-" else 1
        total += sg * v
        dims = f"[{t['dims'].strip()}]" if t["dims"] else ""
        out.append(
            f"{'-' if sg < 0 else ''}{t['tag']}{dims}={format(v.normalize(), 'f')}@{accession}#R{m['r']}"
        )
    return ";".join(out) if total == value else ""


_LOCATOR_FORMULA = re.compile(r"\s*[-+*/]\s*\(?\s*[a-z][\w-]*:[A-Za-z]")


def locator_part(locator: str, accession: str, value: Decimal) -> str:
    """The one-filing part `Tag[dims]=value@accession#R<n>` of a stated value whose locator names the R page and the
    element that tags the statement, or '' (an untagged sentence keeps its quote locator only). Pure."""
    m = _LOCATOR_TAG.match(locator or "")
    if not m or not accession:
        return ""
    if _LOCATOR_FORMULA.match(locator[m.end() :]):
        # a computation of printed lines ('R3.htm (us-gaap:Revenues - us-gaap:CostOfGoodsAndServicesSold)'): the value
        # is not the first element's, so no single part names it; the cell keeps its quote locator (the approver reads
        # it). LLY gross_profit FY2024 and BMY FY2015-16 were opened by the self-check as 'filing differs: Revenues=...'
        # (flow run 45038935707) because the part labelled the gross profit as revenue.
        return ""
    dims = f"[{m['dims'].strip()}]" if m["dims"] else ""
    return f"{m['tag']}{dims}={format(value.normalize(), 'f')}@{accession}#R{m['r']}"


# LINE-level presence (Dhairya 2026-11-16): a cell is never hidden when ANY periodic filing of the company (10-K, 10-Q,
# 20-F, 40-F, own or comparative column, via the shared company_filings()) prints THIS data point's line or fact at that
# period end: an undimensioned, valued fact on a tag of the data point's family (HIDE_FAMILY, the approver's own family
# list) that sits on a rendered line. A period some filing presents while none prints the line does not block a hide
# (a period-level test would make every year inside the filing window unhideable). Not matched: a line printed under a
# custom tag or only by label, which the family list cannot see.
_FAMILY_TAGS = sorted({t for tags in HIDE_FAMILY.values() for t in tags})
# materialized steps fix the join order: facts of the filings, then the tag family, then "rendered". As one join the
# planner tested fsn.line (a BitmapAnd of two indexes) for EVERY value row before the tag filter: 320 s for one company's
# 52 filings against 12 s this way, the longest statement of the per-company export (2026-12-25).
_PRESENCE_SQL = """
with tg as materialized (select id, tag from fsn.tag where tag = any(%(tags)s)),
ln as materialized (select distinct filing_id, tag_id from fsn.line where filing_id = any(%(ids)s)),
v as materialized (
  select x.filing_id, x.tag_id, x.ddate, x.qtrs, x.dim_id from unnest(%(ids)s::bigint[]) as f(id)
  cross join lateral (select filing_id, tag_id, ddate, qtrs, dim_id from fsn.value
    where filing_id = f.id and coalesce(coreg, '') = '' and value is not null and qtrs in (0, 4) offset 0) x)
select v.filing_id, tg.tag, v.ddate, v.qtrs from v
join tg on tg.id = v.tag_id
join ln on ln.filing_id = v.filing_id and ln.tag_id = v.tag_id
join fsn.dim d on d.id = v.dim_id and d.segments = ''
"""


def load_presence(
    conn: Any, company_ids: list[int], chunk: int = 10
) -> dict[int, list[tuple[date, str, int]]]:
    """company id -> (ddate, tag, qtrs) of every undimensioned, valued, rendered fact on a HIDE_FAMILY tag
    in ANY periodic filing of the company (company_filings(): predecessors inside their windows). Read-only."""
    tags = _FAMILY_TAGS
    out: dict[int, list[tuple[date, str, int]]] = defaultdict(list)
    for i in range(0, len(company_ids), chunk):
        ids = company_ids[i : i + chunk]
        owner = {
            f.id: f.company_id
            for f in company_filings(conn, ids, source="fsn", forms=CERT_PERIODIC_FORMS)
        }
        if not owner:
            continue
        for fid, tag, dd, q in conn.execute(
            _PRESENCE_SQL, {"ids": list(owner), "tags": tags}
        ).fetchall():
            out[owner[fid]].append((dd, tag, int(q)))
    return out


def attach_presence(
    rows: list[dict[str, Any]],
    presence: dict[int, list[tuple[date, str, int]]],
) -> None:
    """Set `_family_hit`: a fact on the data point's own tag family, undimensioned, rendered, annual (instant for a
    balance-sheet point), dated at the cell's period, in any periodic filing. The cell is then not hidden, and a row with
    any such year is not 'never reported'. Pure."""
    by_co: dict[int, dict[str, list[tuple[date, int]]]] = {}
    for cid, facts in presence.items():
        fam: dict[str, list[tuple[date, int]]] = defaultdict(list)
        for d, t, q in facts:
            fam[t].append((d, q))
        by_co[cid] = fam
    for r in rows:
        fam = by_co.get(r["company_id"], {})
        end = date.fromisoformat(r["period_end"])
        want = 0 if r["data_point"] in INSTANT_DPS else 4
        r["_family_hit"] = any(
            q == want and fsn_end_matches(d, end, 7)
            for t in HIDE_FAMILY.get(r["data_point"], ())
            for d, q in fam.get(t, ())
        )


# HIDE CLASSES (doc 02, "Display rules under the 2026-11-16 founder decision"; certify_display.check_hide_reasons).
# A cell may be HIDDEN_ROW or HIDDEN_YEAR only on one of these bases; every other reason is a PIPELINE STATE (era_unmapped,
# *_unverified, no_role, proof_unchecked, no_proof_row, predictor_candidate, open_period, held_*, anything new) and stays
# OPEN. The value is the cell's `hide_class` column.
HC_STRUCTURAL = "structural_not_presented"
HC_COMBINED = "line_presented_combined"
HC_PRE_FILING = "pre_filing"
HC_VERIFIED_ABSENT = "verified_absent"
# ruling 2026-11-21 (Dhairya, resolver .86): share-based compensation the filing discloses ONLY after tax is never served
# as sbc (VZ FY2017-25 RSU/PSU narrative, GE FY2015-17 note); the year is hidden with this class, evidenced by the read
HC_AFTER_TAX = "only_after_tax_disclosed"
# ruling 2026-12-25 (Dhairya, doc 02 "Non-USD reporters"): V1 is USD only, so the MONETARY cells (money and per-share data points)
# of a company whose latest annual report is in another currency are hidden rows with this class. One definition:
# common/reporting_currency.NON_USD_REASON; the detection reads the filing's own units. Not in HIDE_ELIGIBLE (no reason
# code earns it): apply_display assigns it from the row's `_non_usd` currency, set by attach_non_usd.
HC_NON_USD = rcur.NON_USD_REASON
NOT_SEPARATELY_STATED = "interest_income_not_separately_stated"
HIDE_ELIGIBLE: dict[str, str] = {
    **{code: HC_STRUCTURAL for code in NOT_PRESENTED_CODES},
    **{code: HC_PRE_FILING for code in NO_PERIOD_CODES},
    "line_presented_combined": HC_COMBINED,
    "only_combined": HC_COMBINED,
    HC_AFTER_TAX: HC_AFTER_TAX,
}
# the resolver flag a full 10-K read writes (data-team/tags/line_map/tools/filing_reads.py apply: `filing_read_hide;<class>`)
# -> the display hide class. never_reported is doc 02's "a line never presented" (structural_not_presented).
FILING_READ_HIDE = "filing_read_hide"
READER_HIDE_CLASSES: dict[str, str] = {
    "structural_not_presented": HC_STRUCTURAL,
    "never_reported": HC_STRUCTURAL,
    "line_presented_combined": HC_COMBINED,
    "verified_absent": HC_VERIFIED_ABSENT,
    "pre_filing": HC_PRE_FILING,
    HC_AFTER_TAX: HC_AFTER_TAX,
    # founder/Dhairya 2026-11-22 discontinued-disclosure ruling: a year the company stopped disclosing (NVDA
    # cash_paid_for_interest FY2026, LLY interest_income FY2025) is a verified-absent YEAR; it hides only on the
    # allowlist (founder 2026-12-25: a search sentence hides nothing)
    "disclosure_discontinued": HC_VERIFIED_ABSENT,
    # founder 2026-11-28 (session scrooner-36, doc 02): a year in which every filing presenting it prints only a residual
    # "Other income (expense), net" and states no annual interest-income amount (CRWD FY2018-20). It is a verified-absent
    # YEAR: stored under the existing class (no schema change), named by the reader class in reason_code and evidence, and
    # accepted only for interest_income with a full-text-search quote that cites the 10-K (not_separately_stated_problem)
    NOT_SEPARATELY_STATED: HC_VERIFIED_ABSENT,
}
NOT_SEPARATELY_STATED_DPS = frozenset({"interest_income"})
_CITED_ACCESSION = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")
# (reader class, display hide class, evidence text, accession, locator)
ReaderHide = tuple[str, str, str, str, str]
# Founder decision 2026-12-25 (doc 02, "open the 192 hides"), superseding the search-quote half of the 2026-11-22 and
# 2026-11-28 rulings: a "searched the filings, found nothing" sentence cannot be verified, so it hides nothing. Outside
# the VERIFIED_ABSENT_HIDE allowlist such a year is OPEN with this reason. full_search_evidenced only recognises the claim.
SEARCH_CLAIM_UNVERIFIABLE = "search_claim_not_verifiable"
_FULL_SEARCH_RE = re.compile(r"full[- ](?:text|document) search", re.I)
_NO_AMOUNT_RE = re.compile(
    r"\b0 (?:hits|matches)\b|returns 0\b|finds? no\b|no 10-K or 10-Q (?:states|prints)|finds only|finds? ['\x22][^'\x22]{1,60}['\x22] only in (?:the title|product|risk)|\bhits only\b|\bnone from\b",
    re.I,
)


def full_search_evidenced(evidence: str | None) -> bool:
    """True when a reader's hide quote records a full-text search of the filings that found no amount. Pure."""
    ev = evidence or ""
    return bool(_FULL_SEARCH_RE.search(ev) and _NO_AMOUNT_RE.search(ev))


def not_separately_stated_problem(data_point: str, evidence: str) -> str:
    """Why a `interest_income_not_separately_stated` year hide is refused, or ''. The state exists only for interest_income
    and needs the full-text-search quote that finds no annual amount and cites the 10-K (an accession). Pure."""
    if data_point not in NOT_SEPARATELY_STATED_DPS:
        return f"{NOT_SEPARATELY_STATED} applies to {sorted(NOT_SEPARATELY_STATED_DPS)} only"
    if not full_search_evidenced(evidence):
        return "no full-text-search quote that finds no annual amount"
    if not _CITED_ACCESSION.search(evidence):
        return "the quote cites no 10-K accession"
    return ""


def load_filing_read_hides(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> dict[tuple[str, str, str], ReaderHide]:
    """(ticker, data_point, period_end) -> ReaderHide for every resolver row flagged `filing_read_hide;<class>` (read,
    never recomputed). A class outside READER_HIDE_CLASSES is skipped (the cell stays what it was: open work). A derived
    row keeps its flag but is a counted value, so attach never hides it. Missing file: empty."""
    out: dict[tuple[str, str, str], ReaderHide] = {}
    if not rf.resolver_files(resolver_dir):
        return out
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            flags = (r.get("flags") or "").split(";")
            if FILING_READ_HIDE not in flags:
                continue
            i = flags.index(FILING_READ_HIDE)
            cls = flags[i + 1] if i + 1 < len(flags) else ""
            hc = READER_HIDE_CLASSES.get(cls)
            if hc is None:
                continue
            quote = (r.get("quote") or "").strip()
            if cls == NOT_SEPARATELY_STATED and not_separately_stated_problem(
                r["data_point"], quote
            ):
                continue  # refused: the cell stays what it was (open work)
            out[(r["ticker"], r["data_point"], r["period_end"])] = (
                cls,
                hc,
                f"filing read, {cls}: {quote}" if quote else f"filing read, {cls}",
                r.get("accession") or "",
                (r.get("locator") or "").strip(),
            )
    return out


def attach_filing_read_hides(
    rows: list[dict[str, Any]],
    hides: dict[tuple[str, str, str], ReaderHide],
) -> None:
    """Carry the reader's hide class, quote, locator and accession on each non-value cell the resolver flags
    `filing_read_hide` (`_reader_hide` = display hide class, `_reader_class` = the reader's own class). Matching is
    only_combined's: exact period or exactly one fsn_end_matches period. A proven or derived value is never hidden. Pure."""
    by_key: dict[tuple[str, str], list[tuple[date, ReaderHide]]] = defaultdict(list)
    for (tk, dp, pe), v in hides.items():
        by_key[(tk, dp)].append((date.fromisoformat(pe), v))
    for r in rows:
        if r["class"] in ("PROVEN", "DERIVED") or r.get("_stated_zero"):
            continue
        hit = hides.get((r["ticker"], r["data_point"], r["period_end"]))
        if hit is None:
            end = date.fromisoformat(r["period_end"])
            near = [
                v
                for d, v in by_key.get((r["ticker"], r["data_point"]), ())
                if fsn_end_matches(d, end)
            ]
            hit = near[0] if len(near) == 1 else None
        if not hit:
            continue
        r["_reader_class"], r["_reader_hide"], r["evidence"], acc, loc = hit
        r["_oc_accession"] = acc
        if acc:
            r["accession"] = acc
        if loc:
            r["r_page"] = loc
            r["locator_source"] = FILING_READ_HIDE


def load_sectors(conn: Any, ids: list[int]) -> dict[int, str]:
    """company_id -> registry sector (mapper/sector_templates.sic_group of core.company cik and sic_code); one read."""
    from scrooner_pipeline.mapper.sector_templates import sic_group

    out: dict[int, str] = {}
    for cid, cik, sic in conn.execute(
        "select id, cik, sic_code from core.company where id = any(%s)", (ids,)
    ).fetchall():
        sic_s = (sic or "").strip()
        out[cid] = sic_group(
            str(cik).zfill(10), int(sic_s) if sic_s.isdigit() else None
        )
    return out


# resolver decisions that put a value (or a combined line) in a cell: the rows a badge is read from
_BADGE_DECISIONS = {"mapped", "component_sum", "derived_not_printed", "combined"}


def load_resolver_steps(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> dict[tuple[str, str], list[tuple[date, dict[str, str]]]]:
    """(ticker, data_point) -> [(resolver period_end, {decision, flags, nodes, locator})] for the rows whose decision names a
    fallback step (the CURRENT resolver output, read through resolver_files). Missing file: empty."""
    out: dict[tuple[str, str], list[tuple[date, dict[str, str]]]] = defaultdict(list)
    if not rf.resolver_files(resolver_dir):
        return out
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            if r.get("decision") not in _BADGE_DECISIONS:
                continue
            out[(r["ticker"], r["data_point"])].append(
                (
                    date.fromisoformat(r["period_end"]),
                    {
                        k: r.get(k) or ""
                        for k in (
                            "decision",
                            "flags",
                            "nodes",
                            "locator",
                            "value",
                            "accession",
                            "grain",
                        )
                    },
                )
            )
    return out


def load_x243_holds(
    resolver_dir: Path = RESOLVER_DIR,
    tickers: Collection[str] | None = None,
) -> dict[tuple[str, str], list[tuple[date, str]]]:
    """(ticker, data_point) -> (period end, hold code) of each current resolver row under an X243 hold (cell_rules.X243_REASONS).
    Such a row carries no value, so load_resolver_steps never sees it."""
    out: dict[tuple[str, str], list[tuple[date, str]]] = defaultdict(list)
    if not rf.resolver_files(resolver_dir):
        return out
    with rf.open_rows(resolver_dir, tickers) as rows:
        for r in rows:
            for code in cr.HELD_REASONS.keys() & set((r.get("flags") or "").split(";")):
                out[(r["ticker"], r["data_point"])].append(
                    (date.fromisoformat(r["period_end"]), code)
                )
    return out


def attach_x243_holds(
    rows: list[dict[str, Any]],
    holds: Mapping[tuple[str, str], list[tuple[date, str]]],
) -> None:
    """Set `_x243_hold` on each cell of a held resolver row (exact end, else the FSN month-end rounding). Pure, in place."""
    for r in rows:
        held = holds.get((r["ticker"], r["data_point"]))
        if not held:
            continue
        end = date.fromisoformat(r["period_end"])
        for e, code in held:
            if e == end or fsn_end_matches(e, end):
                r["_x243_hold"] = code


def split_value_served(shown: Any, rebased: Any) -> bool:
    """True when the shown value is the resolver row's re-based (X142) value. Unparseable or missing -> False."""
    try:
        return Decimal(str(shown)) == Decimal(str(rebased))
    except (InvalidOperation, ValueError, TypeError):
        return False


STALE_VALUE = "stale_value"


def stale_value_issue(shown: Any, hit: dict[str, str] | None) -> str:
    """Why a shown value is not what the CURRENT resolver row serves, else "". A row with a value (mapped, component_sum,
    derived_not_printed, split-rebased) must equal the shown value exactly; a row with decision `combined` and no value
    puts no value in the cell, so any shown canonical value is an older serving. No row: nothing to compare ("")."""
    if hit is None:
        return ""
    rv = str(hit.get("value") or "").strip()
    if rv:
        if split_value_served(shown, rv):
            return ""
        return (
            f"{STALE_VALUE}: shown {shown}, resolver {hit.get('decision')} value {rv}"
        )
    if hit.get("decision") == "combined" and str(shown or "").strip():
        return (
            f"{STALE_VALUE}: shown {shown}, resolver decision combined carries no value"
        )
    return ""


def _badge_hit(
    r: dict[str, Any],
    steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]],
) -> tuple[date, dict[str, str]] | None:
    """(resolver period end, resolver row) of a cell: an exact end first, else the FSN month-end rounding of its end. Pure."""
    end = date.fromisoformat(r["period_end"])
    cands = steps.get((r["ticker"], r["data_point"]), ())
    return next((c for c in cands if c[0] == end), None) or next(
        (c for c in cands if fsn_end_matches(c[0], end)), None
    )


def attach_restated_columns(
    conn: Any,
    rows: list[dict[str, Any]],
    steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]],
) -> None:
    """Set `_restated_column` on a PROVEN cell whose value comes from a filing accepted AFTER the resolver row's and is that
    filing's restated column of the resolver's line (decision 12; cell_rules.restated_column). The resolver row names its
    own filing's column, so attach_badges does not call such a value stale. Reads only the cells where the two differ."""
    todo = []
    for r in rows:
        shown_acc = r.get("_shown_acc") or ""
        if r.get("display") != SHOWN_VALUE or r.get("class") != "PROVEN":
            continue
        found = _badge_hit(r, steps)
        if not found:
            continue
        end, hit = found
        base_acc = hit.get("accession") or ""
        if (
            not shown_acc
            or not base_acc
            or base_acc == shown_acc
            or hit.get("decision") not in ("mapped", "component_sum")
            or not stale_value_issue(r.get("shown_value"), hit)
        ):
            continue
        claim = sl.from_resolver(hit, {})
        tags, vals = claim["tags"].split("+"), claim["node_values"].split("+")
        if any("[" in t or ":" in t for t in tags) or not all(vals):
            continue
        todo.append(
            (
                r,
                end,
                hit,
                shown_acc,
                base_acc,
                [(t, Decimal(v)) for t, v in zip(tags, vals)],
            )
        )
    if not todo:
        return
    source = dc.SqlFactSource(conn, timeout_ms=cr.AUTHORITY_READ_TIMEOUT_MS)
    accs = {a for t in todo for a in (t[3], t[4])}
    names = {n for t in todo for n, _ in t[5]} | {
        x
        for t in todo
        for x in (t[0].get("tag") or "", cr.subtotal_total_tag(t[0]["data_point"]))
        if x
    }
    accepted = dict(
        conn.execute(
            "select accession, accepted from fsn.filing where accession = any(%s)",
            (sorted(accs),),
        ).fetchall()
    )
    prints: dict[tuple[str, str, int], dict[str, tuple[Decimal, int]]] = defaultdict(
        dict
    )
    for f in source.facts(accs, names):
        if f.dims:
            continue
        got = prints[(f.accession, f.ddate, f.qtrs)]
        if f.tag not in got or f.dcml > got[f.tag][1]:
            got[f.tag] = (f.value, f.dcml)
    lines: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for acc, tag, stmt, report, line, label, parents in source.face_lines(accs, names):
        lines[acc][tag].append((stmt, report, line, label, frozenset(parents)))
    components: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    # a fake or bundle source without calculation links compares nothing
    calc_of: Callable[..., list] = getattr(source, "calc_children", lambda a, t: [])
    for acc, parent, child, sign in calc_of(accs, names):
        components[acc][parent].add((child, int(sign)))
    for r, end, hit, shown_acc, base_acc, claim_nodes in todo:
        was, now = accepted.get(base_acc), accepted.get(shown_acc)
        if was is None or now is None or now <= was:
            continue
        qtrs = 0 if hit.get("grain") == "I" else 4
        ddate = fsn_ddate(end).isoformat()  # FSN stores month-end dates
        other = _badge_hit(
            {**r, "data_point": cr.subtotal_total_data_point(r["data_point"])}, steps
        )
        total = other[1].get("value") if other else ""
        if cr.restated_column(
            r["data_point"],
            Decimal(r["shown_value"]),
            r.get("tag") or "",
            claim_nodes,
            Decimal(hit["value"]),
            prints.get((base_acc, ddate, qtrs), {}),
            prints.get((shown_acc, ddate, qtrs), {}),
            lines.get(base_acc, {}),
            lines.get(shown_acc, {}),
            Decimal(total) if total else None,
            components.get(base_acc, {}),
            components.get(shown_acc, {}),
        ):
            r["_restated_column"] = True


def attach_badges(
    rows: list[dict[str, Any]],
    steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]],
) -> None:
    """Set row['_badge'] on every SHOWN_VALUE cell: metrics/registry.badge_for of the resolver row of the same
    (ticker, data point, period end) (an exact end first, else the FSN month-end rounding of the cell's end). A shown
    cell with no resolver row takes the step its own located evidence shows (proof_step: one printed fact ->
    as_printed, printed parts of one filing that add up -> the additive step). A shown cell that still fits no step
    (no row and no evidence step, or a row naming no single fallback step) becomes OPEN with reason_code
    no_registry_step and the reason in row['_badge_issue'] (founder 2026-11-22: every shown cell carries a registry
    step; MA and WMT certifications 2026-11-22 failed on 37 shown cells with a blank badge). Pure, in place."""
    from scrooner_pipeline.metrics import registry as reg

    for r in rows:
        r["_badge"] = None
        r["_badge_issue"] = ""
        r["badge"] = ""
        r["sector"] = r.get("_sector") or "general"
        if r.get("display") != SHOWN_VALUE:
            continue
        found = _badge_hit(r, steps)
        hit = found[1] if found else None
        sector = r.get("_sector") or "general"
        if hit is None:
            r["_badge_issue"] = "no_resolver_row"
        else:
            try:
                r["_badge"] = r["badge"] = reg.badge_for(r["data_point"], sector, hit)
            except reg.BadgeUndecided as exc:
                r["_badge_issue"] = f"badge_undecided: {exc}"
        if not r["_badge"] and hit is None:
            # the resolver names no step (no row, or no_role / not_presented while the cell proof shows a value: MA
            # net_income FY2024-25, ProfitLoss on R3): the cell's OWN located evidence names it. One printed fact on its
            # R page is as_printed; printed parts of one filing that add up are the data point's additive step. A resolver
            # row that names a step the registry cannot place (BadgeUndecided) is never second-guessed here.
            step = proof_step(r)
            if step:
                try:
                    r["_badge"] = r["badge"] = reg.badge_for(
                        r["data_point"], sector, {"decision": step, "flags": "proof"}
                    )
                    r["_badge_issue"] = ""
                except reg.BadgeUndecided as exc:
                    r["_badge_issue"] += f"; proof step: {exc}"
        r["_resolver_hit"] = hit
        r["_split_stale"] = None
        # a restated column (attach_restated_columns) is not the resolver's vintage: nothing to compare
        stale = (
            ""
            if r.get("_restated_column")
            else stale_value_issue(r.get("shown_value"), hit)
        )
        if stale:
            if r["data_point"] in split_basis.SHARE_TAGS and r["_badge"]:
                # X232: the split step re-bases the served count; if it lands on the resolver's value the cell is shown
                if "split_basis_derived" in str((hit or {}).get("flags") or ""):
                    r["_split_stale"] = r["_badge"]
            # coordinator 2026-12-25 (LRCX weighted_basic FY2019 shown at 152,478,000 under split_rebased(10); GM
            # depreciation_amortization and CTAS cost_of_revenue shown under combined:): the badge is read from the CURRENT
            # resolver row while the value is what canonical_fact still holds from an older serving. A badge always
            # describes the value beside it: a cell whose current resolver row names another value, or no value at all, is
            # open work until stage 3 serves the resolver's value, never a mislabelled shown cell. One rule, any badge.
            r["_badge_issue"] = (
                f"{stale} (badge {r['_badge'] or r['_badge_issue'] or 'none'})"
            )
            r["_badge"], r["badge"] = None, ""
        badge, no_parts = r["_badge"] or "", not str(r.get("parts") or "").strip()
        if no_parts and (
            badge.startswith("derived:sum(")
            or (badge.startswith("derived:") and not str(r.get("tag") or "").strip())
        ):
            # verifier 2026-11-22 (BMY opex FY2017-18): a summed cell is shown only with the printed parts it adds; approver
            # 2026-11-29 (LLY shares_outstanding derived:issued-treasury-employee_benefit_trust, 11 cells): so is every derived
            # cell that has no printed fact of its own (record_derived_parts states the parts from the filing's facts where it
            # can). A derived-badged cell carrying one printed tag is matched to that fact (BA total_liabilities FY2019-23).
            r["_badge_issue"] = f"{badge} badge without parts"
            r["_badge"], r["badge"] = None, ""
        if not r["_badge"]:
            # founder 2026-11-22 (badges): a shown cell carries the registry step that produced it. A value that fits no
            # step is open work with the reason, never a shown cell with a blank badge.
            r["display"] = OPEN
            r["hide_class"] = ""
            r["reason_code"] = NO_REGISTRY_STEP
            r["reason"] = f"shown value fits no registry step: {r['_badge_issue']}"


CLASS_SUM_BADGE = "derived:sum(class shares outstanding)"


def demote_untied_class_sums(rows: list[dict[str, Any]]) -> None:
    """Ritwik and Dhairya 2026-12-26: a share count summed across classes is PROVEN only when it ties to an all-class total
    printed at the period date. A cell badged CLASS_SUM_BADGE is a sum because the resolver read no such total (with one it
    serves the total itself), so it is DERIVED, still shown, with the badge. The cover count is dated after the balance sheet:
    it may support a sum, it neither proves nor rejects one. Pure, in place."""
    for r in rows:
        if r.get("class") == "PROVEN" and r.get("_badge") == CLASS_SUM_BADGE:
            r["class"], r["reason_code"] = "DERIVED", DERIVED_CODE
            r["reason"] = (
                "sum of the printed class counts; no printed all-class total to tie it to"
            )


# A derived badge carries its parts (approver FAIL LLY 2026-11-29: 11 shares_outstanding cells badged
# derived:issued-treasury-employee_benefit_trust with no parts; the census could not rebuild them). A shown cell with a
# derivation and no parts gets them from the filing's own facts: the elements its locator formula names ('R6.htm; R64.htm
# (us-gaap:SharesIssued [EquityComponents=CommonStock] - us-gaap:SharesIssued [EquityComponents=TreasuryStock] -
# us-gaap:CommonStockSharesHeldInEmployeeTrustShares) of <acc>'), else the registry identity of total_liabilities
# (liabilities and equity - total equity - temporary equity). A cell whose parts cannot be stated exactly stays without
# them and attach_badges opens it.
_FORMULA_LOC = re.compile(
    r"^\s*(?P<pages>R\d+\.htm(?:\s*[;,]\s*R\d+\.htm)*)\s*\((?:derived:\s*)?(?P<body>[^()]*)(?:\([^()]*\)\s*)?\)\s+of\s+(?P<acc>\d{10}-\d{2}-\d{6})"
)
_FORMULA_EL = re.compile(
    r"\s*(?P<sign>[-+])?\s*(?:[a-z][\w-]*):(?P<tag>[A-Za-z0-9_]+)(?:\s*\[(?P<dims>[^\]]+)\])?\s*"
)


def formula_terms(
    locator: str,
) -> tuple[str, list[str], list[tuple[int, str, str]]] | None:
    """(accession, R pages, [(sign, tag, dims)]) of a locator that names a computation of two or more elements and
    nothing else (no values, no operators but + and -), or None. Pure."""
    m = _FORMULA_LOC.match(locator or "")
    if not m:
        return None
    body, pos = m["body"], 0
    out: list[tuple[int, str, str]] = []
    while pos < len(body):
        e = _FORMULA_EL.match(body, pos)
        if not e or e.end() == pos or (out and not e["sign"]):
            return None
        out.append(
            (
                -1 if e["sign"] == "-" else 1,
                e["tag"],
                norm_dims((e["dims"] or "").replace(",", ";")),
            )
        )
        pos = e.end()
    if len(out) < 2:
        return None
    pages = [p.strip().removesuffix(".htm") for p in re.split(r"[;,]", m["pages"])]
    return m["acc"], pages, out


def _identity_terms(
    r: dict[str, Any], facts: list[Any]
) -> list[tuple[int, str, str]] | None:
    """total_liabilities = liabilities and equity (else assets) - total equity - temporary equity, every element an
    undimensioned fact of the cell's own filing (registry badge derived:liabilities_and_equity-total_equity-temporary_equity)."""
    if r["data_point"] != "total_liabilities":
        return None
    have = {f.tag for f in facts if f.accession == r.get("accession") and f.dims == ""}
    top = next(
        (t for t in ("LiabilitiesAndStockholdersEquity", "Assets") if t in have), None
    )
    eq = next((t for t in TOTAL_EQUITY_TAGS if t in have), None)
    if top is None or eq is None:
        return None
    return [(1, top, ""), (-1, eq, "")] + [
        (-1, t, "") for t in TEMP_EQUITY_TAGS if t in have
    ]


def _facts_at(
    facts: list[Any], acc: str, tag: str, dims: str, period_end: str, qtrs: int
) -> list[Any]:
    """The facts of one element in one filing at a period end (within 7 days), nearest date and most precise first, one per
    value. Pure."""
    best = _pick(facts, Term(tag, dims, acc, ""), period_end, qtrs)
    if best is None:
        return []
    out, seen = [best], {best.value}
    for f in facts:
        if (
            f.accession == acc
            and f.tag == tag
            and f.dims == dims
            and f.qtrs == qtrs
            and abs((date.fromisoformat(f.ddate) - date.fromisoformat(period_end)).days)
            <= 7
            and f.value not in seen
        ):
            out.append(f)
            seen.add(f.value)
    return out


def derived_parts_needs(rows: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """(accessions, tags) record_derived_parts reads for the shown cells that have a derivation and no parts. Pure."""
    accs: set[str] = set()
    tags: set[str] = set()
    for r in rows:
        if (
            r.get("display") != SHOWN_VALUE
            or r.get("tag")
            or str(r.get("parts") or "").strip()
        ):
            continue
        ft = formula_terms(str(r.get("r_page") or ""))
        if ft:
            accs.add(ft[0])
            tags |= {t for _s, t, _d in ft[2]}
        elif r["data_point"] == "total_liabilities" and r.get("accession"):
            accs.add(r["accession"])
            tags |= {
                "LiabilitiesAndStockholdersEquity",
                "Assets",
                *TOTAL_EQUITY_TAGS,
                *TEMP_EQUITY_TAGS,
            }
    return accs, tags


def record_derived_parts(rows: list[dict[str, Any]], facts: list[Any]) -> None:
    """In place: a shown cell with no tag and no parts whose derivation is stated (formula_terms, or the total_liabilities
    identity) gets parts `[-]Tag[dims]=value@accession#R<page>` from the filing's own facts, when every element has a fact at
    the cell's period end in that filing and the signed sum equals the shown value exactly. A part's page is the R page the
    fact is presented on (one the locator names first), else the one locator page no other part is presented on. Pure."""
    for r in rows:
        if (
            r.get("display") != SHOWN_VALUE
            or r.get("tag")
            or str(r.get("parts") or "").strip()
        ):
            continue
        if r.get("shown_value", "") in ("", None):
            continue
        ft = formula_terms(str(r.get("r_page") or ""))
        if ft:
            acc, pages, ts = ft
        else:
            ids = _identity_terms(r, facts)
            page = re.match(r"^R?(\d+)", str(r.get("r_page") or ""))
            if not ids or not page:
                continue
            acc, pages, ts = r["accession"], [f"R{page.group(1)}"], ids
        qtrs = 0 if r["data_point"] in INSTANT_DPS else 4
        # every element's facts of that filing at the period end (a filing can tag one element twice: BA FY2019 total
        # equity -8,300 on the face and -8,462 elsewhere); the first combination whose signed sum is the shown value
        cands = [
            _facts_at(facts, acc, tag, dims, r["period_end"], qtrs)
            for _s, tag, dims in ts
        ]
        shown = Decimal(str(r["shown_value"]))
        hit = next(
            (
                combo
                for combo in islice(product(*cands), 64)
                if sum(
                    (sg * f.value for (sg, _t, _d), f in zip(ts, combo, strict=True)),
                    Decimal(0),
                )
                == shown
            ),
            None,
        )
        if hit is None:
            continue
        got = [(sg, tag, dims, f) for (sg, tag, dims), f in zip(ts, hit, strict=True)]
        used = {p for *_x, f in got for p in f.reports}
        free = [p for p in pages if p not in used]
        out = []
        for sg, tag, dims, f in got:
            pg = next((p for p in pages if p in f.reports), None) or (
                f.reports[0] if f.reports else None
            )
            if pg is None:
                pg = (
                    free[0]
                    if len(free) == 1
                    else (pages[0] if len(pages) == 1 else None)
                )
            if pg is None:
                break
            out.append(
                f"{'-' if sg < 0 else ''}{tag}{'[' + dims + ']' if dims else ''}={_num(f.value)}@{acc}#{pg}"
            )
        if len(out) == len(got):
            r["parts"] = ";".join(out)


def load_derived_part_facts(conn: Any, rows: list[dict[str, Any]]) -> list[Any]:
    """The filing facts record_derived_parts reads (display_cert.SqlFactSource, read-only, statement_timeout set)."""
    from scrooner_pipeline.certification.display_cert import SqlFactSource

    accs, tags = derived_parts_needs(rows)
    if not accs:
        return []
    source = SqlFactSource(conn, timeout_ms=60000)
    ordered = sorted(accs)
    # a fact belongs to one accession, so the batches' rows are exactly the one-read rows
    return [
        f
        for i in range(0, len(ordered), FACT_BATCH)
        for f in source.facts(ordered[i : i + FACT_BATCH], tags)
    ]


NO_REGISTRY_STEP = "no_registry_step"
TOTAL_PARTS_MISMATCH = "derived_total_parts_mismatch"
# A derived total the approver checks against the SHOWN cells of its parts (display_cert.check_derived): data point ->
# (plus part, minus part). The minus part is taken unsigned (a cost is shown positive or negative by filer).
SHOWN_PART_IDENTITIES: dict[str, tuple[str, str]] = {
    "gross_profit": ("revenue", "cost_of_revenue"),
}


def hold_inconsistent_totals(rows: list[dict[str, Any]]) -> int:
    """A shown derived total (badge derived:...) must equal the arithmetic of the SHOWN cells of its parts for the same
    company and year; otherwise it is OPEN work (class HELD, reason TOTAL_PARTS_MISMATCH), never a shown total that the
    page's own parts contradict. TMO gross_profit FY2017 (approver FAIL a1637b23c): a filing read served 9,448 from the
    FY2019 10-K's restated cost of revenue (8,975 + 2,495) while the shown cost of revenue is the FY2017 10-K's first print
    11,473 (8,976 + 2,497): 20,918 - 11,473 = 9,445. A total whose parts are missing is left to the approver. Returns the
    cells held. Pure, in place."""
    shown: dict[tuple[Any, Any, Any], Decimal] = {}
    for r in rows:
        if r.get("display") == SHOWN_VALUE and r.get("shown_value") not in ("", None):
            shown[(r["company_id"], r.get("data_point"), r.get("fiscal_year"))] = (
                Decimal(str(r["shown_value"]))
            )
    n = 0
    for r in rows:
        spec = SHOWN_PART_IDENTITIES.get(r.get("data_point") or "")
        if (
            spec is None
            or r.get("display") != SHOWN_VALUE
            or not str(r.get("badge") or "").startswith("derived:")
        ):
            continue
        key = (r["company_id"], r.get("fiscal_year"))
        plus, minus = (
            shown.get((key[0], spec[0], key[1])),
            shown.get((key[0], spec[1], key[1])),
        )
        total = shown.get((key[0], r["data_point"], key[1]))
        if plus is None or minus is None or total is None:
            continue
        want = plus - abs(minus)
        if want == total:
            continue
        r["display"] = OPEN
        r["hide_class"] = ""
        r["class"] = "HELD"
        r["_badge"], r["badge"] = None, ""
        r["reason_code"] = TOTAL_PARTS_MISMATCH
        r["reason"] = (
            f"shown {r['data_point']} {total} != shown {spec[0]} {plus} - shown {spec[1]} {abs(minus)} = {want}: "
            "the total and its parts come from different filings or bases (a restatement mix); one vintage must serve all three"
        )
        n += 1
    return n


_ACC_RX = re.compile(r"^\d{10}-\d{2}-\d{6}$")


def proof_step(r: dict[str, Any]) -> str:
    """The resolver-decision name of the step a shown cell's own evidence shows, or '': `mapped` for ONE printed fact
    (a single tag, no parts, an accession and an R page; or a single unsigned part), `component_sum` for two or more
    printed parts of one filing, all added, that sum to the shown value. Pure."""
    if r.get("shown_value") in ("", None) or not _ACC_RX.match(
        str(r.get("accession") or "")
    ):
        return ""
    parts = [p.strip() for p in str(r.get("parts") or "").split(";") if p.strip()]
    if not parts:
        tags = [t for t in str(r.get("tag") or "").split(",") if t.strip()]
        page = re.match(r"^R?\d+", str(r.get("r_page") or ""))
        return "mapped" if len(tags) == 1 and page else ""
    rx = re.compile(
        r"^([A-Za-z0-9_]+(?:\[[^\]]*\])?)=(-?[0-9.]+)@(\d{10}-\d{2}-\d{6})#R?\d+$"
    )
    got = [rx.match(p) for p in parts]
    if not all(got) or len({m.group(3) for m in got if m}) != 1:
        return ""
    if len(got) == 1:
        return "mapped"
    total = sum((Decimal(m.group(2)) for m in got if m), Decimal(0))
    return "component_sum" if total == Decimal(str(r["shown_value"])) else ""


# doc 02 display rule 1 defines verified_absent for a YEAR inside the filing window; a row hidden in every year is
# structural_not_presented (certify_display.check_hide_reasons; JNJ 674389ae and MA 13e6d648, rulings addendum 9). The
# line-level proof behind a verified-absent year (no presented fact of the family at any display-year end) is the
# structural proof, so the evidence carries over unchanged.
ROW_CLASS_OF_YEAR_CLASS: dict[str, str] = {HC_VERIFIED_ABSENT: HC_STRUCTURAL}
# the other way: a reader's row class applied to a single year (filing_reads HIDE structural_not_presented / never_reported)
YEAR_CLASS_OF_ROW_CLASS: dict[str, str] = {HC_STRUCTURAL: HC_VERIFIED_ABSENT}


_INCLUDED_IN_RE = re.compile(r"\bincluded_in:([a-z_]+)")


def included_in_shown_row(
    c: dict[str, Any], shown_keys: set[tuple[Any, Any, Any]]
) -> bool:
    """A cell hidden as reported only combined whose evidence names included_in:<dp> (resolver .92 X130) and whose company
    shows <dp> in the same fiscal year: its amount is printed inside that shown cell. Pure."""
    if c.get("_only_combined") not in ("row", "years"):
        return False
    m = _INCLUDED_IN_RE.search(str(c.get("evidence") or ""))
    if m is None:
        return False
    return (c["company_id"], m.group(1), c.get("fiscal_year")) in shown_keys


def whole_row_hide_class(hc: str) -> str:
    """The hide class a cell carries when its whole row is hidden: a year-only class becomes its row class. Pure."""
    return ROW_CLASS_OF_YEAR_CLASS.get(hc, hc)


def collapse_to_hidden_row(cells: list[dict[str, Any]]) -> None:
    """Hide a row all of whose cells are hidden years, in place. A row of only pre-filing years is one hidden row
    (pre_filing, as before). Otherwise the pre-filing years stay hidden years (pre_filing is a year class, never a row
    class) and every other year becomes HIDDEN_ROW with whole_row_hide_class of its class. Pure."""
    if all(c.get("hide_class") == HC_PRE_FILING for c in cells):
        for c in cells:
            c["display"] = HIDDEN_ROW
        return
    for c in cells:
        if c.get("hide_class") == HC_PRE_FILING:
            continue
        c["display"] = HIDDEN_ROW
        c["hide_class"] = whole_row_hide_class(c.get("hide_class") or "")


def non_usd_hide_reason(r: Mapping[str, Any], currency: str) -> tuple[str, str]:
    """(reason_code, reason) of a cell held by the non-USD hide; the hide class is HC_NON_USD either way."""
    if r.get("_usd_mixed"):
        return rcur.UNVERIFIED_REASON, rcur.UNVERIFIED_LABEL
    return rcur.NON_USD_REASON, f"{rcur.NON_USD_LABEL}: {currency}"


def attach_reporting_currencies(
    conn: Any, rows: list[dict[str, Any]], company_ids: Collection[int]
) -> None:
    """attach_non_usd with what the database says of these companies."""
    currencies = rcur.reporting_currencies(conn, company_ids)
    reasons = rcur.hold_reasons(conn, currencies)
    attach_non_usd(
        rows,
        currencies,
        rcur.reporting_currencies(conn, company_ids, convertible_only=True),
        {c for c, why in reasons.items() if why == rcur.UNVERIFIED_REASON},
    )


def attach_non_usd(
    rows: list[dict[str, Any]],
    currencies: Mapping[int, str],
    convertible: Collection[int] | None = None,
    unverified: Collection[int] = (),
) -> None:
    """Set `_non_usd` (the ISO currency) on every row of a company that reports in a non-USD currency, and `_native_currency` on
    every row (the filing's own currency, USD for a reporter not in `currencies`; carried to cell_display_state.reporting_currency,
    migration 0150). `convertible` (None: all of them): the companies of `currencies` whose values may be converted; the others
    get `_usd_unproven` and stay hidden even once the USD layer serves. `unverified`: the companies whose anchors carry USD
    beside another currency; they get `_usd_mixed`, and their hide states that reason. Pure, in place."""
    for r in rows:
        cur = currencies.get(r["company_id"])
        if cur and convertible is not None and r["company_id"] not in convertible:
            r["_usd_unproven"] = True
        if cur and r["company_id"] in unverified:
            r["_usd_mixed"] = True
        r["_native_currency"] = cur or "USD"
        if cur:
            r["_non_usd"] = cur


def _includes_redeemable(
    r: dict[str, Any],
    signal: str,
    steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]],
) -> bool:
    """The shown share count already adds the redeemable class in (the resolver row's printed parts). Only the share count:
    a per-share figure built on it is still held. Pure."""
    if rcom.base_name(r.get("data_point")) != "shares_outstanding":
        return False
    found = _badge_hit(r, steps)
    if not found or not r.get("shown_value"):
        return False
    claim = sl.from_resolver(found[1], {})
    tags, vals = claim["tags"].split("+"), claim["node_values"].split("+")
    return all(vals) and rcom.sum_includes_redeemable(
        signal, Decimal(r["shown_value"]), [(t, Decimal(v)) for t, v in zip(tags, vals)]
    )


def attach_redeemable_common(
    rows: list[dict[str, Any]],
    signals: Mapping[int, Mapping[date, str]],
    steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]] | None = None,
) -> None:
    """Set `_redeemable_common` (the signal text) on every share-count / per-share row whose balance-sheet date shows redeemable
    common in temporary equity (common/redeemable_common.py; `signals` from load_signals). The cell is then HELD by
    hold_redeemable_common, never SHOWN and never hidden. Pure, in place."""
    for r in rows:
        sig = signals.get(r["company_id"])
        if not sig or not rcom.is_held_data_point(r.get("data_point")):
            continue
        try:
            d = date.fromisoformat(str(r["period_end"]))
        except ValueError:
            continue
        if d in sig and not _includes_redeemable(r, sig[d], steps or {}):
            r["_redeemable_common"] = sig[d]


def _claim_parts(
    r: dict[str, Any], steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]]
) -> list[tuple[str, Decimal]]:
    """The printed parts of the shown value's resolver row ([] when there is none). Pure."""
    found = _badge_hit(r, steps)
    if not found:
        return []
    claim = sl.from_resolver(found[1], {})
    tags, vals = claim["tags"].split("+"), claim["node_values"].split("+")
    return [(t, Decimal(v)) for t, v in zip(tags, vals)] if all(vals) else []


def attach_temp_equity_short(
    rows: list[dict[str, Any]],
    face: Mapping[int, Mapping[tuple[str, date], rcom.Signal]],
    steps: dict[tuple[str, str], list[tuple[date, dict[str, str]]]] | None = None,
) -> None:
    """Set `_temp_equity_short` (reason, text) on every share-count row whose own filing prints redeemable common in
    temporary equity and whose shown count does not hold those shares (gated by the face, never by SIC). Pure, in place."""
    for r in rows:
        by = face.get(r["company_id"])
        if (
            not by
            or rcom.base_name(r.get("data_point")) != "shares_outstanding"
            or not r.get("shown_value")
        ):
            continue
        try:
            d = date.fromisoformat(str(r["period_end"]))
        except ValueError:
            continue
        sig = by.get((str(r.get("accession") or ""), d))
        if sig is None or not rcom.is_short(
            sig, Decimal(r["shown_value"]), _claim_parts(r, steps or {})
        ):
            continue
        if sig.shares is not None:
            r["_temp_equity_short"] = (rcom.REASON, f"{rcom.LABEL}: {sig}")
        elif sig.label_evidence:
            code, text = (
                (rcom.DISAGREE_REASON, rcom.DISAGREE_LABEL)
                if sig.disagrees
                else (rcom.LABEL_REASON, rcom.LABEL_LABEL)
            )
            r["_temp_equity_short"] = (
                code,
                f"{text}: {r.get('accession')} {sig.label_evidence}",
            )
        else:
            r["_temp_equity_short"] = (
                rcom.UNTAGGED_REASON,
                f"{rcom.UNTAGGED_LABEL}: {sig}",
            )


def hold_redeemable_common(r: dict[str, Any]) -> None:
    """HOLD one row flagged `_redeemable_common`: a value class becomes HELD with reason redeemable_common_in_temporary_equity
    (open work, a pipeline state: not in HIDE_ELIGIBLE, so never a hidden row; OPEN is not served). A REASON row keeps its
    own reason. In place."""
    short = r.get("_temp_equity_short")
    flag = short or r.get("_redeemable_common")
    if flag and (
        r["class"] in ("PROVEN", "DERIVED", "DISAGREE", "UNCHECKED", "HELD")
        or r.get("_stated_zero")
    ):
        r["class"] = "HELD"
        r["reason_code"], r["reason"] = short or (
            rcom.REASON,
            f"{rcom.LABEL}: {r['_redeemable_common']}",
        )
        r["_stated_zero"] = False


def hold_x243(r: dict[str, Any]) -> None:
    """HOLD a cell flagged `_x243_hold`, whatever it holds: OPEN ("not yet verified") with the reason, never a number and never
    a bare blank. In place."""
    code = r.get("_x243_hold")
    if code:
        r["class"] = "HELD"
        r["reason_code"] = code
        r["reason"] = f"not yet verified: {cr.HELD_REASONS[code]} ({code})"
        r["_stated_zero"] = False


def name_unverifiable_search_claims(rows: list[dict[str, Any]]) -> None:
    """An OPEN cell whose year hide rested on a search sentence says so (founder 2026-12-25). Pure."""
    for r in rows:
        hc = r.get("_reader_hide") or ""
        if (
            r.get("display") == OPEN
            and r["class"] in ("BLANK", "REASON")
            and YEAR_CLASS_OF_ROW_CLASS.get(hc, hc) == HC_VERIFIED_ABSENT
            and r.get("data_point") not in VERIFIED_ABSENT_HIDE
            and not r.get("_family_hit")
            and full_search_evidenced(r.get("evidence"))
        ):
            r["reason_code"] = SEARCH_CLAIM_UNVERIFIABLE
            r["reason"] = (
                "the hide rested on a sentence saying a search of the filings found no amount, "
                f"which cannot be verified ({SEARCH_CLAIM_UNVERIFIABLE})"
            )


def apply_display(rows: list[dict[str, Any]]) -> None:
    """Set row['display'] and row['hide_class'] for every cell. Pure, in place. Precedence per cell: a proven or derived
    value is shown; a year that NO periodic report presents (row['_presented'] false) and that either ends before the
    company's first periodic filing (row['_before_first_filing']) or carries an evidenced no-period reason is a hidden
    year (a later 10-K comparative column makes it presented, so it is never hidden); a row whose every non-hidden-year
    cell is an evidenced not-presented reason is a hidden row; everything else is open. A hide needs a HIDE_ELIGIBLE
    class (never a pipeline-state reason), also on the row-collapse path."""
    by_row: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    # filer-scale hold (common/per_share_guard.py): an already-served per-share value >= 1000 that is 10^3 or 10^6 times
    # the company's other shown values of the same data point is never SHOWN; it is HELD (open work, a pipeline state,
    # never hidden: not in HIDE_ELIGIBLE). The serving layer compares the same filing's other columns; here the export
    # has only the shown cells, so the company's other shown values stand in for them (DATA-INFERRED).
    _peers: dict[tuple[Any, Any], list[str]] = defaultdict(list)
    for r in rows:
        if r.get("shown_value"):
            _peers[(r["company_id"], r.get("data_point"))].append(r["shown_value"])
    for r in rows:
        if (
            r["class"] in ("PROVEN", "DERIVED", "DISAGREE", "UNCHECKED")
            or r.get("_stated_zero")
        ) and filer_scale_error(
            r.get("data_point"),
            r.get("shown_value"),
            _peers[(r["company_id"], r.get("data_point"))],
        ):
            r["class"] = "HELD"
            r["reason_code"] = FILER_SCALE_REASON
            r["reason"] = (
                f"served per-share value {r['shown_value']} is 10^3 or 10^6 times the other columns: filer monetary scale"
            )
            r["_stated_zero"] = False
    for r in rows:
        hold_redeemable_common(r)
        hold_x243(r)
    for r in rows:
        code = r.get("reason_code")
        is_reason = r["class"] == "REASON"
        reason_hc = HIDE_ELIGIBLE.get(code) if is_reason and code else None
        before = bool(
            r.get("_before_first_filing") and not REGISTRATION_STATEMENT_PRESENTS_YEAR
        )
        no_period = before or reason_hc == HC_PRE_FILING
        hc: str | None = None
        if (
            r.get("_non_usd")
            and (not rcur.USD_LAYER_SERVES or r.get("_usd_unproven"))
            and rcur.is_monetary_data_point(
                r.get("data_point") or "", unit_class(r.get("data_point") or "")
            )
        ):
            # until the USD layer serves (rcur.USD_LAYER_SERVES), a monetary cell of a non-USD reporter is never shown, even
            # when a value exists
            r["display"], hc = HIDDEN_ROW, HC_NON_USD
            r["reason_code"], r["reason"] = non_usd_hide_reason(r, r["_non_usd"])
        elif r["class"] in ("PROVEN", "DERIVED") or (
            r.get("_stated_zero") and r["class"] != "DISAGREE"
        ):
            # a stated / text-stated value is shown on its quote, but never against its own proof: a DISAGREE verdict
            # (identity break, perimeter) leaves the cell OPEN until the proof agrees (founder 2026-11-16; M1 review
            # 2026-11-29: ORCL cost_of_revenue FY2024 and CRM total_debt FY2018 served while DISAGREE)
            r["display"] = SHOWN_VALUE
        elif r.get("_reader_hide") and (
            r["_reader_hide"] != HC_VERIFIED_ABSENT
            or r.get("data_point") in VERIFIED_ABSENT_HIDE
        ):
            # a full 10-K read's hide (filing_reads.py): the reader's class is the ruling; the year is hidden with that
            # class and the read's quote (a row whose every year is such a hide collapses below). Still subject to the
            # line-level presence test. A row class (structural_not_presented: the line is never reported) read for ONE
            # year is that year's verified absence (doc 02 rule 1, a year class): an allowlisted data point hides the
            # year; any other is hidden only if every year of the row is hidden (then one structural row, collapse
            # below), else the year is open (WMT other_income_expense_net FY2015, 2026-11-22: a row class on a year).
            yc = YEAR_CLASS_OF_ROW_CLASS.get(r["_reader_hide"], r["_reader_hide"])
            r["display"], hc = HIDDEN_YEAR, yc
            r["_row_only_hide"] = (
                yc == HC_VERIFIED_ABSENT
                and r["_reader_hide"] != HC_VERIFIED_ABSENT
                and r.get("data_point") not in VERIFIED_ABSENT_HIDE
            )
        elif r.get("_only_combined") == "years":
            r["display"], hc = HIDDEN_YEAR, HC_COMBINED
        elif r.get("_only_combined") == "row":
            r["display"], hc = HIDDEN_ROW, HC_COMBINED
        elif r.get("_absent_own") and r.get("data_point") in VERIFIED_ABSENT_HIDE:
            r["display"], hc = HIDDEN_YEAR, HC_VERIFIED_ABSENT
        elif no_period and not r.get("_presented"):
            r["display"], hc = HIDDEN_YEAR, HC_PRE_FILING
        elif r.get("_comparative_only") and reason_hc in (
            HC_PRE_FILING,
            HC_STRUCTURAL,
        ):
            # Dhairya 2026-11-16: the FIRST annual report presents the year only as a comparative column and no line
            # is printed there (an evidenced reason, no value): hidden for that row, evidenced by that accession
            r["display"], hc = HIDDEN_YEAR, reason_hc
        else:
            r["display"] = OPEN
        if r["display"] == HIDDEN_YEAR and r.get("_family_hit"):
            # ONE line-level presence test for EVERY hidden-year route (only_combined years, absent_in_own, comparative-only,
            # no-period reasons): a period in which any periodic filing prints THIS data point's line is never hidden; it
            # stays OPEN until filled (BA 2026-11-16). A period presented without the line may still be hidden.
            r["display"], hc = OPEN, None
        if r["display"] == HIDDEN_YEAR and hc == HC_PRE_FILING:
            # hide audit rule 1: "pre-filing" needs NO 10-K or 10-Q of the company to print a column for the period
            # (own or comparative); rule 3: a year only a registration statement presents stays hidden, as
            # no_10k_presents_period (the legacy no_public_filing_for_period is renamed)
            col = r.get("_period_presenting")
            if col is not None:
                ha.reopen(r, ha.RULE_YEAR, hc, col.accession, ha.year_evidence(col))
                hc = None
            else:
                if r.get("reason_code") == ha.LEGACY_NO_FILING:
                    r["reason_code"] = ha.NO_10K_REASON
                if not r.get("evidence"):
                    r["evidence"] = ha.no_10k_evidence(r)
        r["hide_class"] = hc or ""
        by_row[(r["company_id"], r.get("data_point"))].append(r)
    shown_keys = {
        (r["company_id"], r.get("data_point"), r.get("fiscal_year"))
        for r in rows
        if r.get("display") == SHOWN_VALUE
    }
    for cells in by_row.values():
        if any(c["display"] == SHOWN_VALUE for c in cells):
            # rulings 2026-11-21 item 14 (GILD total_liabilities FY2015): structural_not_presented means the row is
            # NEVER reported; a row that shows a value in another year contradicts it, so the reason is invalid for
            # a year left open: the class is rejected (the cell is a gap to fill, never an evidenced reason).
            for c in cells:
                if (
                    c["display"] == OPEN
                    and c["class"] == "REASON"
                    and c.get("reason_code") in NOT_PRESENTED_CODES
                ):
                    c["class"] = "BLANK"
                    c["reason_code"] = NOT_PRESENTED_BUT_SHOWN
                    c["hide_class"] = ""
        rest = [c for c in cells if c["display"] != HIDDEN_YEAR]
        if rest and all(
            c["display"] == HIDDEN_ROW
            or (c["class"] == "REASON" and c.get("reason_code") in NOT_PRESENTED_CODES)
            for c in rest
        ):
            for c in rest:
                if c["display"] != HIDDEN_ROW:
                    c["hide_class"] = HC_STRUCTURAL
                c["display"] = HIDDEN_ROW
        elif any(c["display"] == SHOWN_VALUE for c in cells):
            # the resolver says the pure figure is never reported but a value is shown in this row: a contradiction
            # that stays visible as open work, never a silent hide
            for c in cells:
                if c["display"] == HIDDEN_ROW and c.get("_only_combined") == "row":
                    c["display"] = OPEN
                    c["hide_class"] = ""
        elif not rest and cells:
            # every year is a hidden year (before the first filing, verified absent, comparative-only): nothing of this
            # row can be shown, so it is one hidden row, with a ROW class (whole_row_hide_class)
            collapse_to_hidden_row(cells)
        # hide audit rule 2: a row hidden as never reported is wrong for a year when a filing that prints a column for THAT
        # year has a line the resolver or tag library maps to the data point (or a learned label of it): open, citing the
        # line. Each cell carries only the lines of filings presenting its own period (ha.attach_line_hits).
        for c in cells:
            hits = c.get("_line_hits")
            if (
                hits
                and c["display"] == HIDDEN_ROW
                and c.get("hide_class") == HC_STRUCTURAL
            ):
                ha.reopen(
                    c,
                    ha.RULE_ROW,
                    HC_STRUCTURAL,
                    hits[0].accession,
                    ha.row_evidence(hits),
                )
        if any(c.get("_family_hit") for c in cells):
            # a row hidden as never reported must have no year whose own filing prints the line (MO other income FY2015):
            # a row with any printed year is not a hidden row; its cells are judged per year (open until filled).
            # Resolver .92 X130: a cell hidden as included_in:<first> IS printed, inside <first>'s shown cell of the same
            # year (WMT sga_expense in 'Operating, selling, general and administrative expenses'): it stays hidden.
            for c in cells:
                if (
                    c["display"] == HIDDEN_ROW
                    and c.get("hide_class") != HC_NON_USD
                    and not included_in_shown_row(c, shown_keys)
                ):
                    c["display"] = OPEN
                    c["hide_class"] = ""
        # a reader's never-reported class read for one year of a data point off the year-hide allowlist: valid only
        # as part of a hidden row (every other year hidden: one structural row); otherwise the year has no year class
        # and is open work, never a row class on a year (WMT other_income_expense_net FY2015, 2026-11-22)
        row_hidden = all(
            c["display"] in (HIDDEN_ROW, HIDDEN_YEAR)
            for c in cells
            if not (c["display"] == HIDDEN_YEAR and c.get("_row_only_hide"))
        )
        for c in cells:
            if c["display"] == HIDDEN_YEAR and c.get("_row_only_hide"):
                if row_hidden:
                    c["display"], c["hide_class"] = HIDDEN_ROW, HC_STRUCTURAL
                else:
                    c["display"], c["hide_class"] = OPEN, ""
                    c["reason"] = (
                        f"reader class {c.get('_reader_class') or HC_STRUCTURAL} is a row class; "
                        f"{c.get('data_point')} is not on the year-hide allowlist and the row is not hidden"
                    )
    name_unverifiable_search_claims(rows)


def work_type(r: dict[str, Any]) -> str:
    """The work an OPEN cell needs: combined_split (printed combined, split from notes), gap_fill (an evidenced reason
    or a gap inside a row that must carry a value), proof (value served or candidate, not proven), blank, held. Pure."""
    cls, code = r["class"], r["reason_code"]
    if cls == "HELD":
        return "held"
    if cls == "BLANK":
        return "blank"
    if cls == "REASON":
        return "combined_split" if code in {COMBINED, *COMBINED_CLASSES} else "gap_fill"
    if code == PROOF_STALE:
        return "reprove"  # a verdict exists at an older rule version: a scoped proof --write, not new proof work
    return "proof"  # UNCHECKED, DISAGREE


HIDDEN_ROW_COLUMNS = [
    "rank",
    "ticker",
    "company_id",
    "data_point",
    "years",
    "reason_codes",
    "hide_class",
    "method",
    "latest_10k",
    "first_10k",
    "cell_evidence_accessions",
    "both_10ks_cited",
    "evidence",
]
HIDDEN_YEAR_COLUMNS = [
    "rank",
    "ticker",
    "company_id",
    "data_point",
    "fiscal_year",
    "period_end",
    "reason_code",
    "hide_class",
    "earliest_filing_date",
    "earliest_10k_presenting",
    "basis",
    "evidence",
    "evidence_accession",
]


def hidden_evidence(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evidence the certifier checks (method points 4 and 5): per hidden row the latest and first in-window 10-K and the
    accessions the cells cite; per hidden year the first filing and the earliest 10-K presenting it. 'method' is the
    stored evidence kind (locator source), so a row whose cells do not cite both 10-Ks is visible as
    both_10ks_cited = no and still needs the face-and-notes check. Pure."""
    groups: dict[tuple[Any, str], list[dict[str, Any]]] = defaultdict(list)
    years_out = []
    for r in rows:
        if r["display"] == HIDDEN_ROW:
            groups[(r["company_id"], r["data_point"])].append(r)
        elif r["display"] == HIDDEN_YEAR:
            years_out.append(
                {
                    **{k: r[k] for k in HIDDEN_YEAR_COLUMNS if k in r},
                    "earliest_filing_date": r.get("_earliest_filing") or "",
                    "earliest_10k_presenting": r.get("_first_presenting") or "",
                    "basis": "before_first_periodic_filing"
                    if r.get("_before_first_filing")
                    else f"filing_read:{r['_reader_class']}"
                    if r.get("_reader_hide")
                    else "reported_only_combined"
                    if r.get("_only_combined")
                    else "absent_in_own_filing"
                    if r.get("_absent_own")
                    else "first_report_comparative_only"
                    if r.get("_comparative_only")
                    else "evidenced_no_period_reason",
                    "evidence": r.get("evidence") or "",
                    "evidence_accession": r.get("_oc_accession")
                    or r.get("_first_presenting")
                    or "",
                }
            )
    rows_out = []
    for cells in groups.values():
        c0 = cells[0]
        accs = sorted({c["accession"] for c in cells if c.get("accession")})
        latest, first = c0.get("_latest_10k", ""), c0.get("_first_10k", "")
        rows_out.append(
            {
                **{k: c0[k] for k in ("rank", "ticker", "company_id", "data_point")},
                "years": ",".join(str(c["fiscal_year"]) for c in cells),
                "reason_codes": ",".join(sorted({c["reason_code"] for c in cells})),
                "hide_class": ",".join(
                    sorted({c.get("hide_class") or "" for c in cells} - {""})
                ),
                "method": ",".join(
                    sorted({c.get("locator_source") or "none" for c in cells})
                ),
                "latest_10k": latest,
                "first_10k": first,
                "cell_evidence_accessions": ",".join(accs),
                "evidence": " || ".join(
                    sorted({c["evidence"] for c in cells if c.get("evidence")})
                ),
                "both_10ks_cited": "yes"
                if latest and first and latest in accs and first in accs
                else "no",
            }
        )
    return sorted(rows_out, key=lambda r: (r["rank"], r["data_point"])), sorted(
        years_out, key=lambda r: (r["rank"], r["data_point"], r["fiscal_year"])
    )


def pageless_counts(rows: list[dict[str, Any]]) -> dict[int, dict[str, int]]:
    """Per company: PROVEN / REASON / DERIVED cells with no r_page, and the component parts whose page is blank
    (the page gate, Ritwik 2026-11-14). Pure."""
    out: dict[int, dict[str, int]] = defaultdict(
        lambda: dict.fromkeys(PAGELESS_COLS, 0)
    )
    for r in rows:
        o = out[r["company_id"]]
        if r["class"] in ("PROVEN", "REASON", "DERIVED") and not r.get("r_page"):
            o["pageless_" + r["class"].lower()] += 1
        o["parts_blank"] += r.get("_parts_blank", 0) or 0
    return out


PAGELESS_COLS = [
    "pageless_proven",
    "pageless_reason",
    "pageless_derived",
    "parts_blank",
]


# Summary columns of the currency hides, BY REASON. Both reasons share the hide class non_usd_reporting (the table's CHECK),
# so a count by hide_class would report an unverified company as a non-USD reporter (PR 34 approval, 2026-12-27).
CURRENCY_HIDE_COLS = {
    "hidden_non_usd_cells": rcur.NON_USD_REASON,
    "hidden_currency_unverified_cells": rcur.UNVERIFIED_REASON,
}


def currency_hide_counts(rows: Collection[Mapping[str, Any]]) -> dict[str, int]:
    """Hidden annual cells per currency-hide reason (reason_code, never hide_class). Pure."""
    held = Counter(
        r.get("reason_code") for r in rows if r.get("display") == HIDDEN_ROW
    )
    return {col: held[reason] for col, reason in CURRENCY_HIDE_COLS.items()}


# the verifier's certificates (certify_display, one line per verdict, appended in order)
def is_grid_disagree(r: Mapping[str, Any]) -> bool:
    """The headline DISAGREE cell (module docstring): class DISAGREE and a display a user could be shown
    (not HIDDEN_ROW / HIDDEN_YEAR). Pure; the row must have `display` set (apply_display)."""
    return r["class"] == "DISAGREE" and r["display"] in (SHOWN_VALUE, OPEN)


def summarize(
    rows: list[dict[str, Any]],
    companies: list[Company],
    notes: dict[int, str],
    as_of: str,
    certified: Collection[int] = (),
) -> list[dict[str, Any]]:
    """One summary line per company. gate_ready is the top100-flow MECHANICAL gate (shown cells, 0 OPEN, 0 pageless,
    0 blank parts); verifier_certified is "yes" for the company ids in `certified`, those whose certificate stands
    (certification/cert_state.py: the headline's "certified", never a partial or withdrawn one). They are different
    claims and never merged (MA 2026-11-21)."""
    if any("display" not in r for r in rows):
        apply_display(rows)
    by: dict[int, dict[str, int]] = defaultdict(lambda: dict.fromkeys(CLASSES, 0))
    for r in rows:
        by[r["company_id"]][r["class"]] += 1
    grid_dis: dict[int, int] = defaultdict(int)
    for r in rows:
        if is_grid_disagree(r):
            grid_dis[r["company_id"]] += 1
    pl = pageless_counts(rows)
    disp: dict[int, dict[str, int]] = defaultdict(
        lambda: {
            SHOWN_VALUE: 0,
            OPEN: 0,
            HIDDEN_ROW: 0,
            HIDDEN_YEAR: 0,
            "rows": 0,
            "pageless_shown": 0,
            "parts_blank_shown": 0,
        }
    )
    seen_rows: set[tuple[Any, Any]] = set()
    by_company: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_company[r["company_id"]].append(r)
    for r in rows:
        d = disp[r["company_id"]]
        d[r["display"]] += 1
        key = (r["company_id"], r.get("data_point"))
        if r["display"] == HIDDEN_ROW and key not in seen_rows:
            seen_rows.add(key)
            d["rows"] += 1
        if r["display"] == SHOWN_VALUE:
            d["pageless_shown"] += 0 if r.get("r_page") and r.get("accession") else 1
            d["parts_blank_shown"] += r.get("_parts_blank", 0) or 0
    out = []
    for c in companies:
        t = by.get(c.company_id, dict.fromkeys(CLASSES, 0))
        total = sum(t.values())
        dd = disp.get(c.company_id)
        shown = (dd[SHOWN_VALUE] + dd[OPEN]) if dd else 0
        out.append(
            {
                "rank": c.rank,
                "ticker": c.ticker,
                "company_id": c.company_id,
                "cells": total,
                **t,
                "disagree_grid": grid_dis.get(c.company_id, 0),
                **pl.get(c.company_id, dict.fromkeys(PAGELESS_COLS, 0)),
                "shown_cells": shown,
                "shown_values": dd[SHOWN_VALUE] if dd else 0,
                "open_shown": dd[OPEN] if dd else 0,
                "hidden_rows": dd["rows"] if dd else 0,
                "hidden_years": dd[HIDDEN_YEAR] if dd else 0,
                "pageless_shown": dd["pageless_shown"] if dd else 0,
                "parts_blank_shown": dd["parts_blank_shown"] if dd else 0,
                "pct_shown_values": f"{100 * dd[SHOWN_VALUE] / shown:.1f}"
                if dd and shown
                else "",
                "gate_ready": "yes"
                if dd
                and shown
                and dd[OPEN] == 0
                and dd["pageless_shown"] == 0
                and dd["parts_blank_shown"] == 0
                else "no",
                "verifier_certified": "yes" if c.company_id in certified else "no",
                "pct_proven_plus_reason": f"{100 * (t['PROVEN'] + t['REASON'] + t['DERIVED']) / total:.1f}"
                if total
                else "",
                "note": notes.get(c.company_id, ""),
                "as_of": as_of,
                **currency_hide_counts(by_company.get(c.company_id, [])),
            }
        )
    return out


QUARTERS_CSV = "top100-coverage-quarters.csv"
QUARTER_CSV_COLUMNS = [
    *CSV_COLUMNS,
    "grain",
    "fiscal_period",
    "period_start",
    "quarter_instant",
]


def quarter_export_rows(qrows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SHOWN quarter cells as coverage rows: what certification draws from beside the annual export (the gate
    appends a company's rows to its certification coverage file). Open and hidden quarter cells are not exported."""
    return [
        {
            **r,
            "sector": r.get("sector") or r.get("_sector") or "general",
            "grain": r.get("_grain") or Q_GRAIN,
            "quarter_instant": "true" if r.get("_quarter_instant") else "",
        }
        for r in qrows
        if r.get("display") == SHOWN_VALUE
    ]


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    # the hourly export writes to a fresh $RUNNER_TEMP/cov that nothing else creates (failed runs 44840727260, 44878997358)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


OPEN_COLUMNS = [
    "work",
    "rank",
    "ticker",
    "company_id",
    "data_point",
    "fiscal_year",
    "period_end",
    "class",
    "reason_code",
    "reason",
    "shown_value",
    "accession",
    "r_page",
    "parts",
]
SUMMARY_DISPLAY_COLS = [
    "shown_cells",
    "shown_values",
    "open_shown",
    "hidden_rows",
    "hidden_years",
    "pct_shown_values",
    "pageless_shown",
    "parts_blank_shown",
    "gate_ready",
    "verifier_certified",
]


def open_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per OPEN cell with its work type: the work queue. Pure."""
    return [
        {**r, "work": work_type(r)}
        for r in sorted(
            (r for r in rows if r["display"] == OPEN),
            key=lambda r: (r["rank"], r["data_point"], r["fiscal_year"]),
        )
    ]


def _display_state(
    rows: list[dict[str, Any]],
    out_cells: list[dict[str, Any]],
    now: datetime,
    write: bool,
) -> None:
    """Dry run by default: count what analytics.cell_display_state would hold. write=True upserts it (scoped
    delete-then-insert per exported company) on its own connection: the export's read connection stays read-only."""
    from scrooner_pipeline.mapper import cell_display_state as cds

    run_id = "top100_coverage-" + now.strftime("%Y%m%dT%H%MZ")
    # per company: a refresh rewrites only changed files, so the first file's version is not every company's version
    versions = cds.resolver_versions()
    if not versions:
        versions = {"": cds.resolver_version() or ""}
    table_rows = cds.state_rows(rows, out_cells, run_id, versions)
    counts: dict[str, int] = {}
    for t in table_rows:
        counts[t[4]] = counts.get(t[4], 0) + 1
    print(
        f"display-state {'WRITE' if write else 'dry run'}: {len(table_rows)} rows, "
        f"{len({t[0] for t in table_rows})} companies, {counts}"
    )
    shown = [r for r in rows if r.get("display") == SHOWN_VALUE]
    issues: dict[str, int] = {}
    for r in rows:
        if r.get("reason_code") == NO_REGISTRY_STEP:
            k = (r.get("_badge_issue") or "none").split(":", 1)[0]
            issues[k] = issues.get(k, 0) + 1
    print(
        f"badges: {sum(1 for r in shown if r.get('_badge'))} of {len(shown)} shown cells badged; "
        f"{sum(issues.values())} value cell(s) fit no registry step and are OPEN ({NO_REGISTRY_STEP}) {issues}"
    )
    if not write:
        return
    from scrooner_pipeline.db.connection import get_connection

    with get_connection() as wconn:
        wconn.execute("set statement_timeout = '10min'")
        written = cds.write_display_state(
            wconn, table_rows, quarter_keys=cds.quarter_instant_keys(rows)
        )
    print(
        f"display-state written: {sum(written.values())} rows for {len(written)} companies"
        + (
            f"; {written.quarters_skipped} quarter rows not written (grain Q needs pending 0144)"
            if getattr(written, "quarters_skipped", 0)
            else ""
        )
    )


# ---- Quarter grain (launch item 2026-12-22: the app shows proven quarterly figures) -----------------------------------
# One display row per (company, template DURATION data point, fiscal quarter ending on or after 2015-01-01), grain 'Q' of
# analytics.cell_display_state (pending 0144 widens its grain CHECK). The classes are the FY ones (classify over the
# quarter's latest current cell_proof verdict, served canonical_fact value, stored blank reason and tag-map decision);
# the display rules are the FY precedence, scoped to a quarter:
#   SHOWN_VALUE  a PROVEN value with a registry badge. A printed 3-month figure takes the badge of the company's shown FY
#                cell of the same data point and the same printed tags (one printed line, one step: a combined line
#                stays combined:<label>), else the step its own evidence shows (proof_step, as the FY fallback). A
#                quarter derived by subtraction of two printed year-to-date lines (Q4 = FY - 9M, Q3 = 9M - 6M,
#                Q2 = 6M - Q1; founder 2026-11-04, doc 02) is badged derived:<ytd>-<prior> and carries both parts
#                (value@accession) read from the proof's own check, which must add up to the shown value exactly.
#                EPS and share counts are never derived (proof.prove.never_derived): such a cell is OPEN.
#   HIDDEN_YEAR  pre_filing: no 10-Q or 10-K of the company prints a column for the quarter (its own 10-Q, the 10-K that
#                closes the year for a Q4, or the next year's 10-Q comparative column), with the quarter before the
#                first 10-Q (Q_BEFORE_FIRST_10Q) or inside the filing history (Q_NO_FILING), evidence naming the filings.
#                A quarter a filing presents is never hidden as pre-filing (hide audit rule 1, FY).
#   HIDDEN_ROW   the company's FY row of the data point is hidden as never reported / combined / after-tax only, and no
#                quarter of the row holds a value: the quarter row inherits the annual row's class and evidence.
#   OPEN         everything else, with its reason (cell_display_state.open_reason).
# Balance-sheet instants at a quarter end (the 10-Q balance-sheet column; Q4's end is the fiscal year end, already an FY
# export cell) are grain I rows flagged _quarter_instant, built by the same proof and badge path. They are printed only:
# a derived instant (derived family, a derivation check, or a derived: badge) is OPEN (Q_INSTANT_DERIVED). Presence is
# the own 10-Q or 10-K balance sheet at that date (quarter_presence instant=True). The writer holds them back with the Q
# rows until 0144 is applied, so the quarter view switches on in one step.
Q_GRAIN = "Q"
Q_FISCAL_PERIODS = ("Q1", "Q2", "Q3", "Q4")
Q_MIN_DAYS, Q_MAX_DAYS = 80, 100
Q_FIRST_END = date(
    FIRST_FY, 1, 1
)  # data window: quarters ending on or after 2015-01-01 (invariant I11)
QUARTERLY_FORMS = ha.QUARTERLY_FORMS
TEN_K_FORMS = ("10-K", "10-K/A", "10-KT", "10-KT/A")
# a next-year 10-Q prints the same quarter of the prior year: its period ends about a year after the quarter
# (364/371 days for a 52/53-week filer, 365/366 otherwise, the SEC's month-end rounding on top)
Q_COMPARATIVE_DAYS = (345, 385)
Q_BEFORE_FIRST_10Q = "quarter_before_first_10q"
Q_NO_FILING = "no_10q_or_10k_presents_quarter"
Q_NEVER_DERIVED = "derived_quarter_never_derived"
Q_PARTS_MISSING = "derived_quarter_parts_missing"
Q_PARTS_MISMATCH = "derived_quarter_parts_mismatch"
Q_ROW_FROM_FY = "annual_row_hidden"
# quarter-end balance-sheet instants (grain I at a quarter end that is not a fiscal year end): printed only, never derived
Q_INSTANT_DERIVED = "quarter_instant_never_derived"
DERIVED_QUARTER_FAMILY = "company_tag_map:derived_quarter"
# year-to-date length in quarters -> its name in a derived badge (Q4 = derived:fy-9m)
Q_SPAN_NAME = {1: "q1", 2: "6m", 3: "9m", 4: "fy"}
# FY badges a printed quarter of the same line inherits (a derived or restated FY step is the year's own, never the quarter's)
Q_INHERITED_BADGE_PREFIXES = ("as_printed", "combined:")
# annual row classes a quarter row inherits (pre_filing is a period fact, judged per quarter by quarter_presence)
Q_INHERITED_ROW_CLASSES = (HC_STRUCTURAL, HC_COMBINED, HC_AFTER_TAX)
_Q_VALUE_CLASSES = ("PROVEN", "DERIVED", "DISAGREE", "UNCHECKED", "HELD")


@dataclass(frozen=True)
class QuarterPeriod:
    fiscal_year: int
    fiscal_period: str
    start: date
    end: date


def pick_quarters(
    cands: list[QuarterPeriod],
    keyed: Counter[tuple[date, date]] | dict[tuple[date, date], int],
) -> list[QuarterPeriod]:
    """One period per quarter end (core.period can hold two for one end: MSFT FY2017 Q1 2016-07-01 and 2016-07-02). The
    candidate the most proof and served cells are keyed to wins, then the earlier start. Sorted by end. Pure."""
    by_end: dict[date, list[QuarterPeriod]] = defaultdict(list)
    for q in cands:
        by_end[q.end].append(q)
    return [
        min(qs, key=lambda q: (-keyed.get((q.start, q.end), 0), q.start))
        for _end, qs in sorted(by_end.items())
    ]


def quarter_presence(
    filings: list[tuple[date, str, str]], start: date, end: date, instant: bool = False
) -> dict[str, Any]:
    """Which periodic filing prints a column for the quarter (start, end). `filings`: (fsn period, accession, form) of
    the company's 10-K and 10-Q filings. Returns presenting (accession, how) or None; first_10q (period, accession) or
    None; before_first (the quarter ends before the first 10-Q's period); evidence (the text a hidden cell carries).
    Own 10-Q: period = the quarter end. Q4: the 10-K whose period is the quarter end (Q4 = FY - 9M). Comparative: a 10-Q
    whose period ends about a year later (Q_COMPARATIVE_DAYS). `instant`: the balance sheet at the quarter end, presented
    only by the 10-Q or 10-K whose period is that date (a balance sheet's comparative column is the prior year end, never
    a prior quarter end). Pure."""
    q10 = sorted(
        (p, a) for p, a, f in filings if f in QUARTERLY_FORMS and p is not None
    )
    k10 = sorted((p, a) for p, a, f in filings if f in TEN_K_FORMS and p is not None)
    lo, hi = Q_COMPARATIVE_DAYS
    hits = (
        [(a, "own 10-Q") for p, a in q10 if fsn_end_matches(p, end, _DAY_TOL)]
        + [
            (a, "10-K closing the year (Q4 = FY - 9M)")
            for p, a in k10
            if fsn_end_matches(p, end, _DAY_TOL)
        ]
        + [
            (a, "next year's 10-Q comparative column")
            for p, a in q10
            if not instant and lo <= (p - end).days <= hi
        ]
    )
    first = q10[0] if q10 else None
    before = (
        first is not None
        and end < first[0]
        and not fsn_end_matches(first[0], end, _DAY_TOL)
    )
    if hits:
        return {
            "presenting": hits[0],
            "first_10q": first,
            "before_first": before,
            "evidence": "",
        }
    periodic = sorted(q10 + k10)
    prev = [x for x in periodic if x[0] < end]
    nxt = [x for x in periodic if x[0] > end]
    span = ", ".join(
        f"{w} {x[1]} (period {x[0].isoformat()})"
        for w, x in (
            ("previous", prev[-1] if prev else None),
            ("next", nxt[0] if nxt else None),
        )
        if x
    )
    checked = (
        "own 10-Q or 10-K balance sheet at the quarter end"
        if instant
        else "own 10-Q, the 10-K closing the year, the next year's 10-Q comparative column"
    )
    if first is None:
        why = f"the company files no 10-Q; no 10-Q or 10-K prints a column for quarter {start}..{end} (checked: {checked})"
    elif before:
        why = (
            f"quarter {start}..{end} ends before the company's first 10-Q {first[1]} (period {first[0].isoformat()}) "
            f"and no 10-Q or 10-K prints a column for it (checked: {checked})"
        )
    else:
        why = f"no 10-Q or 10-K of the company prints a column for quarter {start}..{end} (checked: {checked})"
    return {
        "presenting": None,
        "first_10q": first,
        "before_first": before or first is None,
        "evidence": why + (f"; nearest filings: {span}" if span else ""),
        "evidence_accession": (nxt[0][1] if nxt else (prev[-1][1] if prev else "")),
    }


def _tagset(tags: Any) -> frozenset[str]:
    return frozenset(t.strip() for t in str(tags or "").split(",") if t.strip())


def derived_quarter_parts(r: dict[str, Any]) -> tuple[str, str, str]:
    """(badge, parts, problem) of a quarter derived by subtraction, from its proof's own check: components_sum.inputs
    (ytd, prior and their accessions) and period_length (ytd_qtrs, prior_qtrs). parts: `<tag>[<n>q]=<ytd>@<acc>;
    -<tag>[<m>q]=<prior>@<acc>`; badge derived:<ytd span>-<prior span> (Q4: derived:fy-9m). problem is Q_PARTS_MISSING
    when the inputs cannot be stated, Q_PARTS_MISMATCH when ytd - prior is not the shown value. Pure."""
    checks = r.get("_checks") or {}
    cs = checks.get("components_sum") if isinstance(checks, dict) else None
    pl = checks.get("period_length") if isinstance(checks, dict) else None
    inp = cs.get("inputs") if isinstance(cs, dict) else None
    if not isinstance(inp, dict) or not isinstance(pl, dict):
        return "", "", Q_PARTS_MISSING
    ya, pa = str(inp.get("ytd_accession") or ""), str(inp.get("prior_accession") or "")
    yq, pq = pl.get("ytd_qtrs"), pl.get("prior_qtrs")
    try:
        ytd, prior = Decimal(str(inp["ytd"])), Decimal(str(inp["prior"]))
        shown = Decimal(str(r.get("shown_value")))
    except (KeyError, ArithmeticError, ValueError):
        return "", "", Q_PARTS_MISSING
    if not (
        _ACC_RX.match(ya)
        and _ACC_RX.match(pa)
        and yq in Q_SPAN_NAME
        and pq in Q_SPAN_NAME
        and yq - pq == 1
    ):
        return "", "", Q_PARTS_MISSING
    if ytd - prior != shown:
        return "", "", Q_PARTS_MISMATCH
    tag = min(_tagset(r.get("tag")), default=r["data_point"])
    parts = f"{tag}[{yq}q]={_num(ytd)}@{ya}; -{tag}[{pq}q]={_num(prior)}@{pa}"
    return f"derived:{Q_SPAN_NAME[yq]}-{Q_SPAN_NAME[pq]}", parts, ""


def is_derived_quarter(r: dict[str, Any]) -> bool:
    """The served quarter is a difference of two year-to-date lines: the proof's check names its inputs or a derivation,
    or the served fact is the mapper's derived quarter. Pure."""
    checks = r.get("_checks") or {}
    cs = checks.get("components_sum") if isinstance(checks, dict) else None
    return (
        (isinstance(cs, dict) and bool(cs.get("inputs")))
        or (isinstance(checks, dict) and "derivation" in checks)
        or r.get("_family") == DERIVED_QUARTER_FAMILY
    )


def quarter_badge(
    r: dict[str, Any],
    fy_badges: dict[tuple[int, str], list[tuple[date, frozenset[str], str]]],
) -> tuple[str | None, str]:
    """(badge, problem) of a PROVEN quarter. Sets r['parts'] and r['_shown_evidence'] for a derived quarter. Pure but for
    those two keys. Order: derived by subtraction (never for EPS / share counts); the badge of the company's nearest shown
    FY cell of the same data point and printed tags (as_printed / as_printed:* / combined:*); the quarter's own evidence
    step (proof_step + registry.badge_for, as the FY fallback); else no step (OPEN no_registry_step)."""
    from scrooner_pipeline.mapper.derived_quarters import eligible_concept
    from scrooner_pipeline.metrics import registry as reg

    if is_derived_quarter(r):
        if not eligible_concept(
            r.get("_proof_name") or r["data_point"], "income_statement"
        ):
            return None, Q_NEVER_DERIVED
        badge, parts, problem = derived_quarter_parts(r)
        if problem:
            return None, problem
        r["parts"] = parts
        r["_shown_evidence"] = f"parts: {parts}"
        return badge, ""
    end = date.fromisoformat(r["period_end"])
    tags = _tagset(r.get("tag"))
    same = [
        (abs((fe - end).days), b)
        for fe, ft, b in fy_badges.get((r["company_id"], r["data_point"]), ())
        if tags
        and ft == tags
        and (b == "as_printed" or b.startswith(("as_printed:", "combined:")))
    ]
    if same:
        return min(same)[1], ""
    step = proof_step(r)
    if not step:
        return (
            None,
            f"{NO_REGISTRY_STEP}: no FY badge of the same printed line and no evidence step",
        )
    try:
        badge = reg.badge_for(
            r["data_point"],
            r.get("_sector") or "general",
            {"decision": step, "flags": "proof"},
        )
    except reg.BadgeUndecided as exc:
        return None, f"{NO_REGISTRY_STEP}: {exc}"
    if badge.startswith("derived:") and not str(r.get("parts") or "").strip():
        return None, f"{NO_REGISTRY_STEP}: {badge} badge without parts"
    return badge, ""


def apply_quarter_display(
    rows: list[dict[str, Any]],
    fy_rows: list[dict[str, Any]],
    da_lines: Mapping[str, list[tuple[str, str]]] | None = None,
) -> None:
    """Set display, hide_class, badge and evidence on every quarter cell (rules: the Quarter grain comment above). Pure,
    in place. `fy_rows`: the same companies' FY export rows after apply_display and attach_badges. `da_lines`: load_quarter_da_lines (without it every valued D&A quarter
    is held as unverified)."""
    attach_x243_quarter_holds(rows, fy_rows, da_lines or {})
    fy_badges: dict[tuple[int, str], list[tuple[date, frozenset[str], str]]] = (
        defaultdict(list)
    )
    fy_by_row: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for f in fy_rows:
        fy_by_row[(f["company_id"], f["data_point"])].append(f)
        if f.get("display") == SHOWN_VALUE and f.get("_badge"):
            fy_badges[(f["company_id"], f["data_point"])].append(
                (
                    date.fromisoformat(f["period_end"]),
                    _tagset(f.get("tag")),
                    str(f["_badge"]),
                )
            )
    fy_row_hide: dict[tuple[int, str], tuple[str, str, str]] = {}
    for key, cells in fy_by_row.items():
        hidden_rows = [c for c in cells if c.get("display") == HIDDEN_ROW]
        if (
            hidden_rows
            and all(c.get("display") in (HIDDEN_ROW, HIDDEN_YEAR) for c in cells)
            and hidden_rows[0].get("hide_class") in Q_INHERITED_ROW_CLASSES
        ):
            c0 = hidden_rows[0]
            fy_row_hide[key] = (
                c0["hide_class"],
                str(
                    c0.get("evidence")
                    or c0.get("reason")
                    or c0.get("reason_code")
                    or ""
                ),
                str(
                    c0.get("_oc_accession")
                    or c0.get("_first_presenting")
                    or c0.get("accession")
                    or ""
                ),
            )
    peers: dict[tuple[Any, Any], list[str]] = defaultdict(list)
    for r in rows:
        if r.get("shown_value"):
            peers[(r["company_id"], r["data_point"])].append(r["shown_value"])
    by_row: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    # non-USD reporters (ruling 2026-12-25): the FY rows carry `_non_usd`; the quarter (Q) and quarter-end instant (I) grains
    # take the same hide, so no grain serves a monetary cell of such a company
    non_usd = {f["company_id"]: f["_non_usd"] for f in fy_rows if f.get("_non_usd")}
    unproven = {f["company_id"] for f in fy_rows if f.get("_usd_unproven")}
    mixed = {f["company_id"] for f in fy_rows if f.get("_usd_mixed")}
    for r in rows:
        r["_badge"], r["badge"], r["hide_class"] = None, "", ""
        r.setdefault("parts", "")
        by_row[(r["company_id"], r["data_point"])].append(r)
        cur = r.get("_non_usd") or non_usd.get(r["company_id"])
        if (
            cur
            and (  # the one switch, same as the FY grain (apply_display)
                not rcur.USD_LAYER_SERVES or r["company_id"] in unproven
            )
            and rcur.is_monetary_data_point(
                r.get("data_point") or "", unit_class(r.get("data_point") or "")
            )
        ):
            r["_non_usd"] = cur
            r["display"], r["hide_class"] = HIDDEN_ROW, HC_NON_USD
            r["reason_code"], r["reason"] = non_usd_hide_reason(
                {"_usd_mixed": r["company_id"] in mixed}, cur
            )
            continue
        hold_redeemable_common(r)
        hold_x243(r)
        if r["class"] in _Q_VALUE_CLASSES and filer_scale_error(
            r["data_point"],
            r.get("shown_value"),
            peers[(r["company_id"], r["data_point"])],
        ):
            r["class"], r["reason_code"] = "HELD", FILER_SCALE_REASON
            r["reason"] = (
                f"served per-share value {r['shown_value']} is 10^3 or 10^6 times the other quarters: filer monetary scale"
            )
        pres = r.get("_q_presence") or {}
        if r["class"] == "PROVEN":
            if r.get("_quarter_instant") and (
                is_derived_quarter(r) or "derived" in str(r.get("_family") or "")
            ):
                badge, problem = None, Q_INSTANT_DERIVED
            else:
                badge, problem = quarter_badge(r, fy_badges)
                if badge and r.get("_quarter_instant") and badge.startswith("derived:"):
                    badge, problem = None, Q_INSTANT_DERIVED
            if badge:
                r["display"], r["_badge"], r["badge"] = SHOWN_VALUE, badge, badge
                continue
            r["display"] = OPEN
            r["reason_code"] = problem.split(":", 1)[0]
            r["reason"] = (
                f"shown value fits no registry step: {problem.split(':', 1)[1].strip()}"
                if problem.startswith(NO_REGISTRY_STEP)
                else f"{problem}: the derived quarter value is not shown"
                + (
                    " (EPS and share counts are never derived)"
                    if problem == Q_NEVER_DERIVED
                    else " (quarter-end balance-sheet values are printed only)"
                    if problem == Q_INSTANT_DERIVED
                    else ""
                )
            )
        elif pres.get("presenting") is None and pres and not r.get("shown_value"):
            r["display"], r["hide_class"] = HIDDEN_YEAR, HC_PRE_FILING
            r["reason_code"] = (
                Q_BEFORE_FIRST_10Q if pres.get("before_first") else Q_NO_FILING
            )
            r["evidence"] = pres.get("evidence") or ""
            r["accession"] = (
                pres.get("evidence_accession") or (pres.get("first_10q") or ("", ""))[1]
            )
        else:
            r["display"] = OPEN
    for key, cells in by_row.items():
        hide = fy_row_hide.get(key)
        if hide is None or any(
            c["class"] in _Q_VALUE_CLASSES
            or c.get("shown_value")
            or c["display"] == SHOWN_VALUE
            for c in cells
        ):
            continue
        hc, ev, acc = hide
        for c in cells:
            if c["display"] == OPEN:
                c["display"], c["hide_class"] = HIDDEN_ROW, hc
                c["reason_code"] = Q_ROW_FROM_FY
                c["evidence"] = (
                    f"{Q_ROW_FROM_FY} ({hc}): the annual row is hidden: {ev}"
                )
                c["accession"] = acc or c.get("accession") or ""


_DA_DP = "depreciation_and_amortization"
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")


def quarter_source_filings(r: Mapping[str, Any]) -> set[str]:
    """The filings a quarter D&A value was read from: the cited one and those its proof's parts name."""
    found = set(_ACCESSION.findall(str(r.get("_checks") or "")))
    return found | ({str(r["accession"])} if r.get("accession") else set())


def load_quarter_da_lines(
    conn: Any, rows: list[dict[str, Any]]
) -> dict[str, list[tuple[str, str]]]:
    """accession -> (label, tag) of each cash-flow line of the filings behind the valued quarter D&A cells."""
    accs: set[str] = set()
    for r in rows:
        if r["data_point"] == _DA_DP and r.get("shown_value"):
            accs |= quarter_source_filings(r)
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    if not accs:
        return out
    for acc, label, tag in conn.execute(
        """select f.accession, l.plabel, t.tag from fsn.filing f join fsn.line l on l.filing_id = f.id
           join fsn.tag t on t.id = l.tag_id where f.accession = any(%s) and l.stmt = 'CF' and not l.inpth""",
        (sorted(accs),),
    ).fetchall():
        out[acc].append((label or "", tag))
    return out


def attach_x243_quarter_holds(
    rows: list[dict[str, Any]],
    fy_rows: list[dict[str, Any]],
    lines: Mapping[str, list[tuple[str, str]]],
) -> None:
    """The X243 / D1 guard on quarter D&A. A Q4 of a year whose FY cell is held is held with it. A valued quarter is held when
    a filing behind it names impairment on a D&A cash-flow line (no quarterly zero is stored, so nothing releases it), and held
    as unverified when such a filing's cash-flow lines cannot be read. Pure, in place."""
    held = {
        (f["company_id"], str(f["period_end"])): f["_x243_hold"]
        for f in fy_rows
        if f["data_point"] == _DA_DP and f.get("_x243_hold")
    }
    for r in rows:
        if r["data_point"] != _DA_DP:
            continue
        code = (
            held.get((r["company_id"], str(r["period_end"])))
            if r.get("fiscal_period") == "Q4"
            else None
        )
        if not code and r.get("shown_value"):
            accs = quarter_source_filings(r)
            if any(
                cr.da_line_names_impairment(lb, tag)
                for a in accs
                for lb, tag in lines.get(a, ())
            ):
                code = cr.X243_IMPAIRMENT
            elif any(  # X260: the D&A line itself also holds debt cost
                cr.da_debt_cost_label(lb)
                and cr.da_debt_cost(lb, tag) == "mixed_da"
                and re.search(r"(?i)depreciation|depletion", f"{lb} {tag}")
                for a in accs
                for lb, tag in lines.get(a, ())
            ):
                code = cr.X260_HOLD
            elif not accs or any(not lines.get(a) for a in accs):
                code = cr.X243_UNVERIFIED
        if code:
            r["_x243_hold"] = code


def quarter_instant_cell(q: QuarterPeriod, fy_instant_ends: set[str]) -> bool:
    """True when the balance sheet at the quarter's end is a quarter cell of its own: not a Q4 and not the end of any FY
    export instant of the company (that key is the FY row's; a quarter row there would overwrite it). Pure."""
    return q.fiscal_period != "Q4" and q.end.isoformat() not in fy_instant_ends


def _periodic_filings(
    conn: Any, ids: list[int]
) -> dict[int, list[tuple[date, str, str]]]:
    """company id -> (fsn period, accession, form) of its stored 10-K and 10-Q filings (the canonical fsn CTE)."""
    out: dict[int, list[tuple[date, str, str]]] = defaultdict(list)
    for cid, period, acc, form in conn.execute(
        "with "
        + fsn_filings_cte("co.id = any(%s)")
        + """ select company_id, period, accession, form from company_filings
           where period is not null and form = any(%s)""",
        (ids, list(QUARTERLY_FORMS + TEN_K_FORMS)),
    ).fetchall():
        out[cid].append((period, acc, form))
    return out


def build_quarter_rows(
    conn: Any,
    companies: list[Company],
    fy_rows: list[dict[str, Any]],
    reads_dir: Path,
    today: date,
    note_lookup: dict[tuple[str, str], int] | None = None,
) -> list[dict[str, Any]]:
    """The quarter cells of `companies` (read-only, set-based over the chunk), display applied (apply_quarter_display).
    A duration data point's row carries _grain 'Q'; an instant data point's row is the balance sheet at a quarter end
    that is not the fiscal year end (_grain 'I', _quarter_instant True)."""
    ids = [c.company_id for c in companies]
    if not ids:
        return []
    templates = {c.company_id: company_template(reads_dir, c.ticker) for c in companies}
    names = sorted(
        {n for c in companies for dp in templates[c.company_id] for n in candidates(dp)}
    )
    qcands: dict[int, list[QuarterPeriod]] = defaultdict(list)
    for cid, fy, fp, s, e in conn.execute(
        """select company_id, fiscal_year, fiscal_period, start_date, end_date from core.period
           where company_id = any(%s) and period_type = 'duration' and fiscal_period = any(%s)
             and end_date - start_date between %s and %s and end_date >= %s and end_date <= %s""",
        (ids, list(Q_FISCAL_PERIODS), Q_MIN_DAYS, Q_MAX_DAYS, Q_FIRST_END, today),
    ).fetchall():
        qcands[cid].append(QuarterPeriod(fy, fp, s, e))
    served: dict[tuple[int, str, date, date], tuple[Decimal, str, int]] = {}
    for cid, name, s, e, v, fam, fid in conn.execute(
        """select f.company_id, c.name, p.start_date, p.end_date, f.value, f.family, f.id
           from analytics.canonical_fact f join core.period p on p.id = f.period_id
           join analytics.canonical_concept c on c.id = f.canonical_concept_id
           where f.company_id = any(%s) and c.name = any(%s) and p.period_type = 'duration'
             and p.fiscal_period = any(%s) and p.end_date - p.start_date between %s and %s and p.end_date >= %s""",
        (ids, names, list(Q_FISCAL_PERIODS), Q_MIN_DAYS, Q_MAX_DAYS, Q_FIRST_END),
    ).fetchall():
        served[(cid, name, s, e)] = (v, fam or "", fid)
    # quarter-end instants (fiscal_period Q1-Q3 on core.period; a Q4 end is the year end, an FY export cell)
    for cid, name, e, v, fam, fid in conn.execute(
        """select f.company_id, c.name, p.end_date, f.value, f.family, f.id
           from analytics.canonical_fact f join core.period p on p.id = f.period_id
           join analytics.canonical_concept c on c.id = f.canonical_concept_id
           where f.company_id = any(%s) and c.name = any(%s) and p.period_type = 'instant'
             and p.fiscal_period = any(%s) and p.end_date >= %s""",
        (ids, names, list(Q_FISCAL_PERIODS), Q_FIRST_END),
    ).fetchall():
        served.setdefault((cid, name, e, e), (v, fam or "", fid))
    stale: dict[tuple[int, str, date, date], list[str]] = {}
    proofs = load_current_proofs(conn, ids, names, stale, grains=(Q_GRAIN, "I"))
    blanks: dict[tuple[int, str, date, date], tuple] = {}
    for row in conn.execute(
        """select distinct on (company_id, data_point_name, period_start, period_end)
                  company_id, data_point_name, period_start, period_end, state, reason_code, reason_text, defect_class
           from analytics.cell_blank_reason
           where company_id = any(%s) and data_point_name = any(%s) and basis = 'latest'
             and period_grain = any(%s) and period_end >= %s
           order by company_id, data_point_name, period_start, period_end, created_at desc, id desc""",
        (ids, names, [Q_GRAIN, "I"], Q_FIRST_END),
    ).fetchall():
        blanks[(row[0], row[1], row[2], row[3])] = row[4:]
    tagmap = _load_tagmap(conn, ids)
    in_tpl = _current_in_template(conn, ids, today)
    sectors = load_sectors(conn, ids)
    filings = _periodic_filings(conn, ids)
    keyed: dict[int, Counter[tuple[date, date]]] = defaultdict(Counter)
    for cid, _n, s, e in list(served) + list(proofs):
        if s != e:
            keyed[cid][(s, e)] += 1
    fy_instant_ends: dict[int, set[str]] = defaultdict(set)
    for f in fy_rows:
        if f["data_point"] in INSTANT_DPS:
            fy_instant_ends[f["company_id"]].add(str(f["period_end"]))
    cited = {p[5] for p in proofs.values() if p[5]}
    shown_tags = {
        t.strip() for p in proofs.values() if p[4] for t in p[4].split(",") if t.strip()
    }
    idx = _locator_index(conn, cited, shown_tags)
    rows: list[dict[str, Any]] = []
    for c in companies:
        cid = c.company_id
        fl = filings.get(cid, [])
        reach = [(p, a) for p, a, _f in fl]
        quarters = [
            q
            for q in pick_quarters(qcands.get(cid, []), keyed[cid])
            if reached_by_filing(q.end, reach, today)
        ]
        presence = {q.end: quarter_presence(fl, q.start, q.end) for q in quarters}
        ipresence = {
            q.end: quarter_presence(fl, q.end, q.end, instant=True) for q in quarters
        }
        sector = sectors.get(cid, "general")
        for dp, dm in sorted(templates[cid].items()):
            if not is_template_cell(dp, dm, sector):
                continue
            inst = dp in INSTANT_DPS
            cand = candidates(dp)
            for q in quarters:
                if inst and not quarter_instant_cell(q, fy_instant_ends[cid]):
                    continue  # the year-end balance sheet is the FY export's I cell
                s, e = (q.end if inst else q.start), q.end
                sv = sname = None
                sfam, sfid = "", None
                for n in cand:
                    if (cid, n, s, e) in served:
                        (sv, sfam, sfid), sname = served[(cid, n, s, e)], n
                        break
                prow = brow = pname = None
                srules: list[str] | None = None
                for n in ([sname] if sname else []) + cand:
                    if prow is None and (cid, n, s, e) in proofs:
                        prow, pname = proofs[(cid, n, s, e)], n
                    if srules is None and (cid, n, s, e) in stale:
                        srules = stale[(cid, n, s, e)]
                    if brow is None and (cid, n, s, e) in blanks:
                        brow = blanks[(cid, n, s, e)]
                tm = None
                comb = False
                for n in cand:
                    for dec, ef, et, why, rcl, evid, _evt in tagmap.get((cid, n), []):
                        if (ef is None or ef <= e) and (et is None or et >= e):
                            if evid and (dec == "combined" or rcl in COMBINED_CLASSES):
                                comb = True
                            if dec != "combined":
                                tm = (dec, why, rcl)
                (
                    verdict,
                    preason,
                    ptext,
                    pval,
                    ptag,
                    pacc,
                    _psrc,
                    pstmt,
                    pline,
                    pchecks,
                ) = prow if prow else (None,) * 10
                cls, code = classify(
                    verdict,
                    preason,
                    pval,
                    sv,
                    brow[0] if brow else None,
                    brow[1] if brow else None,
                    tm[0] if tm else None,
                    dm["status"],
                    brow[3] if brow else None,
                    tm[2] if tm else None,
                    in_tpl.get((cid, dp)),
                    comb,
                    stale_proof=prow is None and srules is not None,
                )
                parts, _pb = (
                    parts_locator(pchecks, pacc, idx, note_lookup, None)
                    if cls_is_value(sv, verdict)
                    else ("", 0)
                )
                acc, page, lsrc = proven_locator(
                    pacc, pstmt, pline, ptag, idx, note_lookup
                )
                shown = sv if sv is not None else (pval if cls == "DISAGREE" else None)
                rows.append(
                    {
                        "rank": c.rank,
                        "ticker": c.ticker,
                        "company_id": cid,
                        "data_point": dp,
                        "fiscal_year": q.fiscal_year,
                        "fiscal_period": q.fiscal_period,
                        "period_start": s.isoformat(),
                        "period_end": e.isoformat(),
                        "class": cls,
                        "reason_code": reason_fields(cls, code, "")[0],
                        "reason": reason_fields(
                            cls,
                            code,
                            stale_reason_text(srules)
                            if code == PROOF_STALE
                            else ptext
                            or (brow[2] if brow else None)
                            or (tm[1] if tm else None),
                        )[1],
                        "shown_value": "" if shown is None else format(shown, "f"),
                        "proof_verdict": verdict or "",
                        "verdict": verdict or "",
                        "accession": acc,
                        "r_page": page,
                        "locator_source": lsrc,
                        "evidence": "",
                        "tag": ptag or "",
                        "parts": parts,
                        "docmap_status": dm["status"],
                        "_grain": "I" if inst else Q_GRAIN,
                        "_quarter_instant": inst,
                        "_proof_name": pname or sname or "",
                        "_checks": pchecks or {},
                        "_family": sfam,
                        "_canonical_fact_id": sfid,
                        "_sector": sector,
                        "_q_presence": ipresence[e] if inst else presence[e],
                    }
                )
    attach_redeemable_common(
        rows, rcom.load_signals(conn, {r["company_id"] for r in rows})
    )
    attach_temp_equity_short(
        rows, rcom.load_face_signals(conn, {r["company_id"] for r in rows})
    )
    apply_quarter_display(rows, fy_rows, load_quarter_da_lines(conn, rows))
    _apply_split_basis(conn, rows)
    demote_untied_class_sums(rows)
    return rows


def build_quarter_rows_chunked(
    conn: Any,
    companies: list[Company],
    fy_rows: list[dict[str, Any]],
    reads_dir: Path,
    today: date,
    note_lookup: dict[tuple[str, str], int] | None = None,
    chunk: int = CHUNK,
) -> list[dict[str, Any]]:
    """build_quarter_rows over `companies` in chunks of `chunk` (each chunk's reads are set-based over its ids)."""
    by_cid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for f in fy_rows:
        by_cid[f["company_id"]].append(f)
    out: list[dict[str, Any]] = []
    for i in range(0, len(companies), chunk):
        part = companies[i : i + chunk]
        out.extend(
            build_quarter_rows(
                conn,
                part,
                [f for c in part for f in by_cid.get(c.company_id, [])],
                reads_dir,
                today,
                note_lookup,
            )
        )
    return out


def quarter_summary(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """ticker -> {'<grain> <display>': cells} of the quarter rows (the dry-run report; grain I = quarter-end balance
    sheet). Pure."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        out[r["ticker"]][f"{r.get('_grain') or Q_GRAIN} {r['display']}"] += 1
    return {t: dict(v) for t, v in out.items()}


def universe(
    shards: Path,
    n: int = DEFAULT_TOP,
    ranks: tuple[int, int] | None = None,
    company_ids: list[int] | None = None,
) -> list[Company]:
    """The rank set: `ranks` when given; else every rank of the rank source when company_ids picks the companies (a
    company at rank 500 is selectable by id); else the top n (the hourly default, unchanged)."""
    if ranks is not None:
        return load_top(shards, ranks=ranks)
    if company_ids is not None:
        return load_top(shards, ranks=(1, 10**9))
    return load_top(shards, n)


def select_companies(
    companies: list[Company], company_ids: list[int] | None, scope: str = "the rank set"
) -> list[Company]:
    """The companies to export: all of them, or only `company_ids` (every id must be in the list; rank order kept).

    The flow exports ONE company per job (scale plan 2026-11-17, section 6 item 1): exporting all 100 in every job was
    about 5 of its 8 minutes and would scale O(N^2). Rows and summary lines for the other companies are untouched on
    main; scripts/ci/top100_coverage_merge.py replaces only this company's rows there."""
    if company_ids is None:
        return companies
    wanted = set(company_ids)
    known = {c.company_id for c in companies}
    missing = sorted(wanted - known)
    if missing:
        raise SystemExit(
            f"company ids not in {scope} ({len(companies)} companies): {missing}. Nothing was exported. A certified "
            "company that left the rank source: restore its row, or withdraw its certificate before it leaves."
        )
    return [c for c in companies if c.company_id in wanted]


def preflight(
    out_dir: Path,
    shards: Path,
    reads_dir: Path,
    company_ids: list[int] | None = None,
    ranks: tuple[int, int] | None = None,
) -> int:
    """Refuse, with no database and no write, whatever `main` would refuse on its file inputs. The flow runs this before
    its first production write: a refusal after the rewrite left 28 companies blank (2026-12-25, run 51832376152)."""
    companies = select_companies(
        universe(shards, DEFAULT_TOP, ranks, company_ids), company_ids, str(shards)
    )
    load_lookup()
    load_fix_pages(reads_dir)
    pass_coverage(
        CERT_REGISTRY
    )  # an unreadable registry refuses here, not after the rewrite
    for c in companies:
        company_template(reads_dir, c.ticker)
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"preflight ok: {len(companies)} companies")
    return 0


def main(
    out_dir: Path,
    shards: Path,
    reads_dir: Path,
    n: int = DEFAULT_TOP,
    write_display_state: bool = False,
    company_ids: list[int] | None = None,
    ranks: tuple[int, int] | None = None,
    quarters: bool = True,
) -> int:
    """The export. `quarters`: also build the quarter cells (grain Q, build_quarter_rows_chunked) and hand them to the
    display-state writer with the FY and I cells (the writer rewrites a company's rows as one set). They are counted on
    stdout, never written to the committed CSVs."""
    from scrooner_pipeline.db.connection import get_connection

    scope = f"ranks {ranks[0]}-{ranks[1]} of {shards}" if ranks else str(shards)
    companies = select_companies(
        universe(shards, n, ranks, company_ids), company_ids, scope
    )
    now = datetime.now(timezone.utc)
    with get_connection() as conn:
        conn.execute("set transaction read only")
        conn.execute("set statement_timeout = '10min'")
        rows, notes = build_rows_chunked(
            conn,
            companies,
            reads_dir,
            now.date(),
            load_lookup(),
            load_fix_pages(reads_dir),
        )
        out_cells = list(OUT_CELLS)
        qrows = (
            build_quarter_rows_chunked(
                conn, companies, rows, reads_dir, now.date(), load_lookup()
            )
            if quarters
            else []
        )
        states = company_states(
            conn, {c.company_id: c.ticker for c in companies}, CERT_REGISTRY
        )
    as_of = now.strftime("%Y-%m-%dT%H:%MZ")
    if quarters:
        qs = quarter_summary(qrows)
        print(
            f"quarter grain: {len(qrows)} cells, {sum(1 for r in qrows if r['display'] == SHOWN_VALUE)} shown; {qs}"
        )
    _display_state(rows + qrows, out_cells, now, write_display_state)
    summary = summarize(
        rows,
        companies,
        notes,
        as_of,
        {cid for cid, st in states.items() if st.state == "certified"},
    )
    write_csv(out_dir / "top100-coverage.csv", rows, CSV_COLUMNS)
    if quarters:
        write_csv(
            out_dir / QUARTERS_CSV, quarter_export_rows(qrows), QUARTER_CSV_COLUMNS
        )
    scols = [
        "rank",
        "ticker",
        "company_id",
        "cells",
        *CLASSES,
        *PAGELESS_COLS,
        "pct_proven_plus_reason",
        *SUMMARY_DISPLAY_COLS,
        "note",
        "as_of",
        # LAST: the summary merge only accepts appended columns (scripts/ci/top100_coverage_merge.py APPENDABLE)
        "disagree_grid",
        *CURRENCY_HIDE_COLS,
    ]
    write_csv(out_dir / "top100-coverage-summary.csv", summary, scols)
    oq = open_rows(rows)
    stamp = now.strftime("%Y%m%dT%H%MZ")
    write_csv(out_dir / f"top100-open-shown-cells-{stamp}.csv", oq, OPEN_COLUMNS)
    hr, hy = hidden_evidence(rows)
    write_csv(out_dir / f"top100-hidden-rows-{stamp}.csv", hr, HIDDEN_ROW_COLUMNS)
    write_csv(out_dir / f"top100-hidden-years-{stamp}.csv", hy, HIDDEN_YEAR_COLUMNS)
    audit = ha.audit_rows(rows)
    write_csv(out_dir / f"top100-hide-audit-{stamp}.csv", audit, ha.AUDIT_COLUMNS)
    print(f"hide audit: {ha.audit_summary(audit)}")
    wt = {k: sum(1 for r in oq if r["work"] == k) for k in WORK_TYPES}
    print(
        f"display: shown values {sum(r['shown_values'] for r in summary)} of "
        f"{sum(r['shown_cells'] for r in summary)} shown cells; open {len(oq)} {wt}; "
        f"hidden rows {sum(r['hidden_rows'] for r in summary)}, hidden years {sum(r['hidden_years'] for r in summary)}; "
        f"gate ready {sum(1 for r in summary if r['gate_ready'] == 'yes')}, "
        f"verifier certified {sum(1 for r in summary if r['verifier_certified'] == 'yes')}"
    )
    print(
        "currency hides by reason (cells): "
        + ", ".join(
            f"{reason} {sum(r[col] for r in summary)}"
            for col, reason in CURRENCY_HIDE_COLS.items()
        )
    )
    print(
        f"proof_stale (verdict at an older rule version, not missing): {stale_summary(rows)}"
    )
    tot = {k: sum(r[k] for r in summary) for k in CLASSES}
    print(
        f"headline DISAGREE (grid definition): {sum(r['disagree_grid'] for r in summary)}"
    )
    pc = sum(1 for r in rows if r.get("parts"))
    pb = sum(r.get("_parts_blank", 0) for r in rows)
    pg = {k: sum(r[k] for r in summary) for k in PAGELESS_COLS}
    print(
        f"top100 coverage as of {as_of}: {len(rows)} cells {tot}; component_sum cells {pc}, part pages blank {pb}"
    )
    print(f"page gate (cells with no r_page): {pg}")
    for r in summary:
        if any(r[k] for k in PAGELESS_COLS):
            print(
                "  "
                + r["ticker"]
                + " "
                + " ".join(f"{k}={r[k]}" for k in PAGELESS_COLS)
            )
    return 0
