"""Structural loader: the Tag Expert's structural resolver output (data-team/tags/STRUCTURAL-MAPPING.md,
data-team/tags/line_map/) becomes analytics.company_tag_map rows under ONE generated rule source,
rule_id company_tag_map.structural@1, decided_by structural_resolver, for every company at once. No per-ticker fix files.

INPUT (CSV files; a directory loads every recognised file, a file loads itself). One row per company x data point x
fiscal year (the filing's OWN column; a later filing is never carried back):
  ticker, [cik], data_point, decision (or status), period_end, accession, tags, [stmts|stmt], [r_pages|r_lines|lines],
  [label], [calc_parent], [path], [filing_checks], [era_from], [era_to], [filed], [value], [action]
- decision: mapped | component_sum | combined | not_presented | not_in_template   -> loaded
            derived / derived_not_printed (a computed value is a new perimeter, founder ruling) -> counted, not loaded
            no_role (the resolver found no node: a gap, NOT evidence of absence)  -> counted, not loaded
- tags: '+'/';' separated parts, each `[-][taxonomy:]LocalName`; a leading '-' is the part's sign (the calc weight).
  Without a taxonomy prefix the taxonomy is looked up (the company's SEC tags, then core.concept; us-gaap wins).
  A part with no sign is +1: a resolver that emits weights must write '-' on the -1 parts.
- stmts: per part ('BS+BS+NOTE') or one for all; the r_pages tokens may carry it too ('BS R5:21+BS R5:22+NOTE').
- r_pages: per part 'R5:21' (report 5, line 21) or one token for all parts; NOTE = no R page.
- filing_checks: the filer's own calc arithmetic on the filing ('calc Assets: ok;calc ...: FAIL'). A filing with any
  FAIL quarantines the statement that check is about (STRUCTURAL-MAPPING.md section 2); the other statements load.
- era: each row covers its own fiscal year (day after the previous year ended .. period_end; 52/53-week neighbours
  close, as docmap fixes do) unless era_from/era_to are given. --open-last leaves each series' last era open-ended.
- three shapes are recognised: the per-filing line_map CSVs (<TICKER>.csv), the per-cell shape above (also the
  structural-fixrows-* files) and the total_debt-* cell files (data point total_debt, columns tags/r_pages/accession).
  Rows whose `action` is review_missing_column_value or no_structural_node are skipped (not a decision).
  A later-dated file corrects an earlier one for the same cell.

PRECEDENCE, per (company, concept, period), kind-merged as docmap-load does (a value competes with values, a
reason with reasons, a combined line with both):
  1. hand fix rows (company_tag_map.docmap_fix@1) win their cells; every structural cell they cover is listed in the
     exceptions report (agreeing or not). A fix naming a strict subset of a component_sum claim's parts (one printed
     line of the sum) does not win: it is cut around the era and listed as `superseded` (sum_supersedes_fix);
  2. structural clips docmap@1, era_extend@1 and predictor/guard rows around its eras (the other years stay);
  3. library rows follow the docmap merge rule: same decision and tags -> the library row stands; different -> the
     structural row wins (it cites a filing page) and the library row is cut around the era; a library `combined`
     line is the Tag Expert's call (the structural cell is dropped and listed).
Validation: unknown concept, bad tags, every 0122 table rule (company_tag_map_seed.normalize), instant sums, a row is
rejected alone. Idempotent: a rerun replaces the structural rows of the (company, concept) pairs in the input.
Dry run unless apply=True; one transaction per company; a company whose merged map would overlap is skipped whole.
"""

from __future__ import annotations

import csv
import itertools
import re
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import psycopg

from scrooner_pipeline.common import filer_xbrl_errors as fxe
from scrooner_pipeline.common import fsn_dropped_facts as fsn_dropped
from scrooner_pipeline.common import handoff, member_facts
from scrooner_pipeline.common.company_filings import core_filings_cte
from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.mapper import comparative_guard as cg
from scrooner_pipeline.mapper import docmap_loader as dl
from scrooner_pipeline.mapper import reason_guard as rg
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper.company_tag_map import STATEMENT_CODE
from scrooner_pipeline.mapper.company_tag_map_seed import (
    INSERT,
    check_overlaps,
    instant_sum_refused,
    normalize,
)

RULE_ID = "company_tag_map.structural@1"
# X248: a resolver `no_role` row ("no line holds this data point") writes no map row, so a data point whose every row
# since SINCE is no_role never replaced the loader's OWN rows of an earlier resolver release: the old line kept being
# served (PDSB revenue = 'Total operating expenses'). Such a row now withdraws them (rename the rule here only).
NO_LINE_RULE = "X248"
# a 52/53-week year can start a day or two before the previous year ends: the cut starts after that end, and what
# is left of a row that began with the withdrawn year (a few days, holding no period end) is dropped
PRIOR_END_SLACK = timedelta(days=2)
SLIVER = timedelta(days=14)
DECIDED_BY = "structural_resolver"
HAND_FIX_RULE_ID = dl.FIX_RULE_ID
# rows structural overrides outright (machine reads): docmap@1, era_extend@1 (and its predictor/guard rows)
MACHINE_RULES = (dl.RULE_ID, dl.era_extend.EXT_RULE_ID)
SINCE = date(2015, 1, 1)
STANDARD_TAXONOMIES_LOCAL = (
    "us-gaap",
    "ifrs-full",
    "dei",
    "srt",
)  # = company_tag_map.STANDARD_TAXONOMIES
BEFORE_FIRST_10K = "before_first_10k"
NO_FILING_REASON = (
    "no_public_filing_for_period"  # equals era_predictor.NO_FILING_REASON (tested)
)
# what the loader writes: no annual filing presents the period (a Form 10 / S-1 may have; core.filing holds none, so
# "nothing at all was public" cannot be proven here). The legacy NO_FILING_REASON stays valid for old rows.
NO_10K_REASON = "no_10k_presents_period"  # = comparative_guard.NO_10K_REASON (tested)
FIRST_10K_RE = re.compile(r"first 10-K \((\d{10}-\d{2}-\d{6})\)")
# forms whose existence proves the company was filing periodic reports (an S-1 or an 8-K is not one)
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
LOADABLE = {"mapped", "component_sum", "combined", "not_presented", "not_in_template"}
NOT_A_DECISION = {"derived", "derived_not_printed", "no_role"}
# Stated zero (ruling 2026-11-16, Dhairya): the filing STATES a zero for the cell's period in words or a dash line
# ("did not pay any dividends", "Long-term debt $ -"). A `mapped` row flagged stated_zero with value 0 and the extra
# columns quote / locator / quote_period (RESOLVER-OUTPUT-FORMAT.md). Never inferred from silence.
STATED_ZERO = "stated_zero"
# Text stated (Dhairya 2026-11-16): the same, for a NONZERO value the filing states in text (MCK R&D, Item 1).
TEXT_STATED = "text_stated"
STATED_FLAGS = (STATED_ZERO, TEXT_STATED)


def stated_kind(decision: str, flags: str) -> str | None:
    """`stated_zero`, `text_stated` or None for a resolver row's decision and flags."""
    if decision != "mapped":
        return None
    fl = {f.strip() for f in flags.replace(",", ";").split(";")}
    for k in STATED_FLAGS:
        if k in fl:
            return k
    return None


def is_stated_zero(decision: str, flags: str) -> bool:
    return stated_kind(decision, flags) == STATED_ZERO


def is_text_stated(decision: str, flags: str) -> bool:
    return stated_kind(decision, flags) == TEXT_STATED


def stated_zero_problem(
    r: dict[str, str], pe: date | None, accn: str, kind: str = STATED_ZERO
) -> str | None:
    """Why a stated_zero row is refused, or None. It needs the exact quoted sentence, the section/page locator, the own
    accession, the value 0, and a quote_period equal to the cell's period_end (the sentence speaks for THIS period).
    A zero with no quote is a zero inferred from silence: refused. Pure."""
    if not ACCN_RE.fullmatch(accn or ""):
        return f"{kind}: no accession"
    if not (r.get("quote") or "").strip():
        return f"{kind}: no quoted sentence (a value is never inferred from silence)"
    if not (r.get("locator") or "").strip():
        return f"{kind}: no section/page locator"
    try:
        if (r.get("value") or "").strip() == "":
            return (
                "stated_zero: value is not 0"
                if kind == STATED_ZERO
                else f"{kind}: no value"
            )
        zero = Decimal(r["value"]) == 0
    except ArithmeticError:
        return f"{kind}: value is not a number"
    if kind == STATED_ZERO and not zero:
        return "stated_zero: value is not 0"
    if kind == TEXT_STATED and zero:
        return "text_stated: value is 0 (a stated zero belongs under stated_zero)"
    qp = _date(r.get("quote_period", ""))
    if qp is None:
        return f"{kind}: no quote_period"
    if pe is None or qp != pe:
        return f"{kind}: the quote speaks for {qp}, the cell is {pe}"
    return None


# derived_not_printed rows of these data points are served by mapper/derived_cells (C1 gross profit, C2 total
# liabilities), which needs the map's not_presented row; other derived rows stay counted, not loaded
DERIVED_VIA_MAP = ("gross_profit", "total_liabilities")
# X142 (resolver .95): a weighted share count filed before a stock split is served re-based, the printed count (or its
# class members) times the ratio of every later split; flag split_basis_derived, registry step
# derived:split_rebased(<ratio>, <split filing accession>). Served DIRECTLY like DERIVED_DIRECT: data point -> printed tags.
SPLIT_FLAG = "split_basis_derived"
_BASIC_AND_DILUTED = "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"  # one printed count for both
SPLIT_DIRECT: dict[str, frozenset[str]] = {
    "weighted_basic_shares": frozenset(
        {"WeightedAverageNumberOfSharesOutstandingBasic", _BASIC_AND_DILUTED}
    ),
    "weighted_diluted_shares": frozenset(
        {"WeightedAverageNumberOfDilutedSharesOutstanding", _BASIC_AND_DILUTED}
    ),
    # instant (decision 2026-12-22): the printed count, or the ruled issued-less-treasury pair (DERIVED_DIRECT), re-based
    "shares_outstanding": frozenset({"CommonStockSharesOutstanding"}),
}


def split_flagged(dp: str, flags: str) -> bool:
    return dp in SPLIT_DIRECT and SPLIT_FLAG in {
        f.strip() for f in (flags or "").split(";")
    }


# derived_not_printed rows served DIRECTLY by mapper/structural_direct (Dhairya's revised ruling 2026-11-16, RULEBOOK
# X60/X67): data point -> (resolver flag, the plus part's tags, the minus part's tags). Two parts, same filing and
# column, nothing else is accepted (structural_direct.derived_problem). The loader keeps the map's not_presented
# statement for these rows (the value is never loaded here), exactly like DERIVED_VIA_MAP
DERIVED_DIRECT: dict[str, tuple[str, frozenset[str], frozenset[str]]] = {
    "shares_outstanding": (
        "derived_issued_less_treasury",
        frozenset({"CommonStockSharesIssued"}),
        frozenset({"TreasuryStockShares", "TreasuryStockCommonShares"}),
    ),
    "comprehensive_income": (
        "ci_parent_derived",
        frozenset(
            {
                "ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest"
            }
        ),
        frozenset({"ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest"}),
    ),
    # parent equity not printed (VZ, T, PG): total equity incl. NCI minus the NCI line of the same balance sheet
    # (Dhairya ruling 2026-11-21, resolver .87 flag equity_parent_derived; replaces the PG hide precedent)
    "stockholders_equity": (
        "equity_parent_derived",
        frozenset(
            {"StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"}
        ),
        frozenset({"MinorityInterest"}),
    ),
}
SKIP_ACTIONS = {"review_missing_column_value", "no_structural_node"}
# Quarterly-sum DPS (registry data_points.csv dividends_per_share step 4, badge derived:sum(quarterly_dps); Dhairya
# 2026-11-16 C/SYK, the 2026-11-04 Q4 decision of doc 02): a 10-K with no annual per-share fact whose own XBRL reports the
# four quarterly amounts of its fiscal year. The resolver row (status component_sum, flag quarterly_sum) carries the four
# parts as `Tag[quarter ending YYYY-MM-DD]=value [NOTE]` in its node notes. Like DERIVED_DIRECT, the loader keeps the
# map's not_presented statement (no annual line is printed) and the parts ride on the claim (quarter_parts) for
# mapper/structural_direct, which reads the four quarterly facts of exactly that filing and serves their sum.
QUARTERLY_SUM = "quarterly_sum"
QUARTERLY_SUM_DPS = frozenset({"dividends_per_share"})
QUARTERLY_SUM_BADGE = "derived:sum(quarterly_dps)"


@lru_cache(maxsize=None)
def registry_has_quarterly_step(dp: str) -> bool:
    """The step is data: registry data_points.csv must list QUARTERLY_SUM_BADGE among the data point's badges (every
    sector row that applies), else a quarterly-sum row is refused."""
    from scrooner_pipeline.metrics import (
        registry,
    )  # lazy: the registry module is heavy and the loader is imported widely

    rows = [
        d for (n, _s), d in registry.load_data_points().items() if n == dp and d.applies
    ]
    return bool(rows) and all(QUARTERLY_SUM_BADGE in d.badges for d in rows)


QUARTER_NODE_RE = re.compile(
    r"(?P<tag>CommonStockDividendsPerShare\w+)\[quarter ending (?P<end>\d{4}-\d{2}-\d{2})\]=(?P<val>-?\d+(?:\.\d+)?) \[NOTE\]"
)


def quarter_parts(
    text: str, period_end: date | None, value: str
) -> tuple[tuple[str, date, str], ...] | str:
    """The four (tag, quarter end, value) parts of a quarterly-sum DPS row, or why the row is refused. One tag, four
    distinct quarter ends inside the fiscal year that ends at period_end (the last quarter ends with it, within a week:
    52/53-week years), and the parts sum to the row's value. Pure."""
    ms = list(QUARTER_NODE_RE.finditer(text or ""))
    if len(ms) != 4:
        return (
            f"quarterly_sum row with {len(ms)} quarter parts (exactly 4 are the step)"
        )
    tags = {m.group("tag") for m in ms}
    if len(tags) != 1:
        return f"quarterly_sum parts name {len(tags)} tags (one element for the four quarters)"
    parts = tuple(
        (m.group("tag"), date.fromisoformat(m.group("end")), m.group("val")) for m in ms
    )
    ends = [e for _t, e, _v in parts]
    if period_end is None or len(set(ends)) != 4 or ends != sorted(ends):
        return "quarterly_sum quarter ends are not four distinct ascending dates"
    if abs((ends[-1] - period_end).days) > 7 or (period_end - ends[0]).days >= 360:
        return f"quarterly_sum quarters {ends[0]}..{ends[-1]} are not the fiscal year ending {period_end}"
    try:
        total = sum(Decimal(v) for _t, _e, v in parts)
        want = Decimal(value)
    except ArithmeticError:
        return "quarterly_sum value is not a number"
    if total != want:
        return f"quarterly_sum parts sum to {total}, the row says {want}"
    return parts


ACCN_RE = dl.ACCN_RE
STMT_WORDS = {"BS", "IS", "CF", "CI", "EQ", "CP", "UN", "NOTE"}
LOC_RE = re.compile(
    r"\s*(?:(BS|IS|CF|CI|EQ|CP|UN|NOTE)\b)?\s*(?:R(\d+)(?:\.htm)?(?::(\d+))?)?\s*$"
)
FILE_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.csv$")
VALUE_DECISIONS = ("concept", "component")


@dataclass(frozen=True)
class Claim:
    ticker: str
    cik: str | None
    data_point: str
    decision: str
    parts: tuple[tuple[int, str | None, str], ...]  # (sign, taxonomy or None, tag)
    stmts: tuple[str, ...]  # per part ('' = the concept's own face)
    locs: tuple[tuple[int | None, int | None], ...]  # per part (R page, line)
    accession: str
    period_end: date
    era_from: date | None = None
    era_to: date | None = None
    label: str = ""
    calc_parent: str = ""
    path: str = ""
    checks: str = ""
    filed: str = ""
    source: str = ""
    file_rank: str = ""
    value: str = (
        ""  # the resolver's value for the cell (checked against the parts' SEC facts)
    )
    node_values: tuple[str, ...] = ()  # per part, when the nodes print them
    # a derived_not_printed row served directly (DERIVED_DIRECT): the claim stays a tagless not_presented statement for
    # load(); its signed parts and their (R page, line) ride here for mapper/structural_direct
    derived_parts: tuple[tuple[int, str | None, str], ...] = ()
    derived_locs: tuple[tuple[int | None, int | None], ...] = ()
    grain: str = (
        ""  # FY (duration) or I (instant) of the resolver row; '' for other file shapes
    )
    flags: str = (
        ""  # the resolver row's rule flags (`ap_related_sum`, `before_first_10k`, ...)
    )
    quote: str = ""  # stated_zero: the exact sentence the filing states
    locator: str = ""  # stated_zero: section or page of the accession holding the quote
    quote_period: str = (
        ""  # stated_zero: the period the quote speaks for (must equal period_end)
    )
    no_filing: bool = False  # a year before the company's first 10-K; accession is that first 10-K (FIRST_10K_RE)
    # a quarterly-sum DPS row (QUARTERLY_SUM): the claim stays a tagless not_presented statement for load(); the four
    # (tag, quarter end, node value) parts ride here for mapper/structural_direct
    quarter_parts: tuple[tuple[str, date, str], ...] = ()


def _split(s: str) -> list[str]:
    return [t.strip() for t in re.split(r"[+;]", s or "") if t.strip()]


def split_nodes(left: str) -> list[str]:
    """The resolver's `nodes` text up to ` | why:` -> one string per node. Nodes are joined by `; `, and a node's own
    bracket text may hold `;` (`FinanceLeaseLiability=1 [NOTE note lease; no ExtensibleList ...]`): split only at
    bracket depth 0. Pure."""
    out: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in left:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(depth - 1, 0)
        if ch in ";+" and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [t.strip() for t in out if t.strip()]


def parse_claim_parts(tags: str) -> tuple[tuple[int, str | None, str], ...]:
    """Claim text -> (sign, taxonomy or None, tag). A dimensioned part `Tag[Member]` / `Tag[Axis=Member]` is kept as that
    literal text (common/member_facts): it resolves to one stored dimensioned fact in load() and in direct serving."""
    out = []
    for t in _split(tags):
        if "[" in t or "]" in t:
            try:
                spec = member_facts.split_member_part(t)
            except ValueError:
                raise ValueError("member_not_supported") from None
            out.append((spec.sign, spec.prefix or None, spec.text()))
            continue
        sign = -1 if t.startswith("-") else 1
        prefix, sep, local = t.lstrip("-").partition(":")
        tax, tag = (prefix, local) if sep else (None, prefix)
        if not tag or ":" in tag or " " in tag:
            raise ValueError(f"bad tag {t!r}")
        out.append((sign, tax, tag))
    return tuple(out)


def orient_to_value(
    decision: str,
    parts: tuple[tuple[int, str | None, str], ...],
    node_values: tuple[str, ...],
    value: str,
    flags: str,
) -> tuple[tuple[int, str | None, str], ...]:
    """A single-part `mapped` claim whose node prints the filer's RAW element value while the resolver's value is its
    negation (flags band / presented_within_expenses / calc_weight_flip: the line is signed by its calc weight toward
    pretax or its cash-flow role) carries no '-' on the node, so the parsed sign would serve the raw value (LIN
    other_income_expense_net 2017-25: NetPeriodicDefinedBenefits... -164M is +164M of income; the resolver serves
    164M). The part sign is the one under which the printed node equals the resolver's value. polarity_flip rows
    are oriented too: common/polarity normalises only fixed-positive concepts and only flips a negative, so a value that
    arrives positive is never flipped twice, and a signed concept (cash_paid_for_income_taxes, UNP FY2021
    IncomeTaxesPaidNet -1,658M in the note, paid 1,658M) is served as the resolver's value. Anything that does not fit exactly is unchanged. Pure."""
    if (
        decision != "mapped"
        or len(parts) != 1
        or len(node_values) != 1
        or not node_values[0]
        or not value
    ):
        return parts
    try:
        nv, v = Decimal(node_values[0]), Decimal(value)
    except ArithmeticError:
        return parts
    sg, tax, tag = parts[0]
    if v != 0 and sg * nv != v and -sg * nv == v:
        return ((-sg, tax, tag),)
    return parts


def base_tag(tag: str) -> str:
    """The tag name of a claim part (a member part's text before its bracket)."""
    return tag.partition("[")[0]


def parse_locs(
    r_pages: str, n: int, stmt_col: str, path: str
) -> tuple[tuple[str, ...], tuple[tuple[int | None, int | None], ...]]:
    """Per-part statement codes and (R page, line) from the location tokens, the stmt column and the path text."""
    toks = _split(r_pages)
    locs: list[tuple[str | None, int | None, int | None]] = []
    for t in toks:
        m = LOC_RE.match(t)
        locs.append(
            (
                m.group(1),
                int(m.group(2)) if m and m.group(2) else None,
                int(m.group(3)) if m and m.group(3) else None,
            )
            if m
            else (None, None, None)
        )
    stmt_toks = [
        s.strip().upper() for s in re.split(r"[+;]", stmt_col or "") if s.strip()
    ]
    pm = re.match(r"\s*(BS|IS|CF|CI|EQ)\b", path or "")
    path_stmt = pm.group(1) if pm else ""
    stmts: list[str] = []
    out_locs: list[tuple[int | None, int | None]] = []
    per_loc = len(locs) == n
    for i in range(n):
        lc = locs[i] if per_loc else (locs[0] if locs else (None, None, None))
        s = (
            lc[0]
            or (
                stmt_toks[i]
                if len(stmt_toks) == n
                else (stmt_toks[0] if stmt_toks else "")
            )
            or path_stmt
        )
        stmts.append("UN" if s == "NOTE" else s)
        if per_loc:
            out_locs.append((lc[1], lc[2]))
        else:  # one location for several parts (a single printed line): the page, no per-part line
            out_locs.append((lc[1], lc[2] if n == 1 else None))
    return tuple(stmts), tuple(out_locs)


def _date(v: str) -> date | None:
    v = (v or "").strip()
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        return None


NODE_RE = re.compile(
    r"^(?P<neg>-)?(?:(?P<tax>[\w.-]+):)?(?P<tag>[A-Za-z0-9_]+)(?:\[(?P<mem>[^\]]*)\](?==|\s|$))?(?:=(?P<val>-?[\d.]+))?\s*(?:\[(?P<loc>[^\]]*)\])?$"
)


def from_resolver(r: dict[str, str], role_stmt: dict[str, str]) -> dict[str, str]:
    """One row of resolver-all110-*.csv (RESOLVER-OUTPUT-FORMAT.md) -> the generic claim dict. `nodes` is
    `Tag[=value] [R4:13 | R4.htm:13 | NOTE | BS R4:18 why]; ... | why: <role and tree path>`."""
    left, _, why = r.get("nodes", "").partition("| why:")
    tags: list[str] = []
    locs: list[str] = []
    vals: list[str] = []
    stmts: list[str] = []
    nodes = split_nodes(left)
    # member_face_fact (RULEBOOK X26): the resolver names the member in the node's locator or, in its current
    # format, only in the why text ("... carries the equity-statement column member EquityComponents=CommonStock: ...",
    # KO/PG/CVX shares_outstanding). Read from the why text only for a one-node row carrying the flag.
    why_member = (
        FACE_MEMBER_RE.search(why)
        if len(nodes) == 1 and "member_face_fact" in (r.get("flags") or "")
        else None
    )
    for node in nodes:
        m = NODE_RE.match(node.strip())
        if not m:
            tags.append(node.strip())  # rejected downstream as a bad tag
            locs.append("")
            vals.append("")
            stmts.append("")
            continue
        loc0 = (m.group("loc") or "").strip()
        mem = m.group("mem")
        if (
            mem is None
        ):  # face fact whose only own-period fact carries one member (member_face_fact)
            fm = FACE_MEMBER_RE.search(loc0) or why_member
            mem = f"{fm.group(1)}={fm.group(2).rstrip(':.')}" if fm else None
        tags.append(
            (m.group("neg") or "")
            + (m.group("tax") + ":" if m.group("tax") else "")
            + m.group("tag")
            + (f"[{mem}]" if mem else "")
        )
        vals.append(m.group("val") or "")
        loc = (m.group("loc") or "").strip()
        lm = LOC_RE_FREE.search(loc)
        sm = re.match(r"(BS|IS|CF|CI|EQ|CP|UN|NOTE)\b", loc)
        stmts.append(sm.group(1) if sm else "")
        locs.append(
            "NOTE"
            if loc.startswith("NOTE")
            else (
                f"R{lm.group(1)}" + (f":{lm.group(2)}" if lm.group(2) else "")
                if lm
                else ""
            )
        )
    out = dict(r)
    out["tags"] = "+".join(tags)
    out["r_pages"] = "+".join(locs)
    out["stmts"] = (
        "+".join(stmts) if any(stmts) else role_stmt.get(r.get("data_point", ""), "")
    )
    out["path"] = why.strip()
    out["filing_checks"] = r.get("calc_check", "")
    out["node_values"] = "+".join(vals)
    return out


FACE_MEMBER_RE = re.compile(r"\bmember\s+([A-Za-z0-9_]+)=([A-Za-z0-9_.:-]+)")
LOC_RE_FREE = re.compile(r"R(\d+)(?:\.htm)?(?::(\d+))?")


def role_stmts(path: Path) -> dict[str, str]:
    """data_point -> statement from rules/roles.csv next to the resolver output (the roles rows carry no stmt in the
    output). Empty when the file is absent: the concept's own face is used."""
    for cand in (path / "rules" / "roles.csv", path.parent / "rules" / "roles.csv"):
        if cand.is_file():
            with cand.open(newline="") as fh:
                return {
                    x["data_point"]: x["stmt"].strip().upper()
                    for x in csv.DictReader(fh)
                }
    return {}


def read_claims(
    path: Path,
    files: list[Path] | None = None,
    no_line: list[tuple[str | None, str, str, date]] | None = None,
) -> tuple[list[Claim], list[dict], dict[str, int]]:
    """Every recognised file under `path` -> claims, rejects, counters. Pure (no DB). `files` restricts a directory
    read to those CSVs of it (resolver_files.files_for: the files of the companies asked for). `no_line`, when given,
    collects (cik, ticker, data_point, period_end) of every resolver `no_role` row (NO_LINE_RULE)."""
    if files is None:
        files = [path] if path.is_file() else handoff.files(path)
    roles = role_stmts(path)
    claims: list[Claim] = []
    rejects: list[dict] = []
    counts: dict[str, int] = defaultdict(int)
    for p in files:
        if p.name.startswith("_") or "held" in p.name:
            counts["files_skipped"] += 1
            continue
        with p.open(newline="") as fh:
            rd = csv.DictReader(fh)
            head = {(h or "").strip() for h in (rd.fieldnames or [])}
            has_dp = "data_point" in head
            resolver = {"nodes", "calc_check", "grain", "accession"} <= head
            if not (
                resolver
                or {"ticker", "tags", "accession", "period_end"} <= head
                and ({"decision", "status"} & head)
                and (has_dp or {"r_pages", "sum"} & head)
            ):
                counts["files_skipped"] += 1
                continue
            counts["files_read"] += 1
            m = FILE_DATE_RE.search(p.name)
            rank = (m.group(1) if m else "0000-00-00") + p.name
            for raw in rd:
                r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
                if resolver:
                    r = from_resolver(r, roles)
                dp = r.get("data_point") or "total_debt"
                decision = (r.get("decision") or r.get("status") or "").strip()
                ticker = r.get("ticker", "").upper()

                def reject(why: str) -> None:
                    rejects.append(
                        {
                            "source": p.name,
                            "ticker": ticker,
                            "data_point": dp,
                            "period_end": r.get("period_end", ""),
                            "decision": decision,
                            "why": why,
                        }
                    )

                if r.get("action", "") in SKIP_ACTIONS:
                    counts["skipped_action"] += 1
                    continue
                derived_direct = False
                if decision == "derived_not_printed" and (
                    dp in DERIVED_VIA_MAP
                    or (
                        dp in DERIVED_DIRECT
                        and DERIVED_DIRECT[dp][0] in r.get("flags", "")
                    )
                    or split_flagged(dp, r.get("flags", ""))
                ):
                    # the derived path (mapper/derived_cells.py, rulings C1/C2) derives the value only where the
                    # company map says the line is NOT PRESENTED: load that statement; the value is never loaded here
                    decision = "not_presented"
                    derived_direct = dp in DERIVED_DIRECT or split_flagged(
                        dp, r.get("flags", "")
                    )
                    counts["derived_loaded_as_not_presented"] += 1
                qparts: tuple[tuple[str, date, str], ...] = ()
                if (
                    decision == "component_sum"
                    and dp in QUARTERLY_SUM_DPS
                    and QUARTERLY_SUM
                    in {f.strip() for f in r.get("flags", "").split(";")}
                ):
                    got = quarter_parts(
                        r.get("nodes") or r.get("path", ""),
                        _date(r.get("period_end", "")),
                        r.get("value", ""),
                    )
                    if isinstance(got, str):
                        reject(got)
                        continue
                    if not registry_has_quarterly_step(dp):
                        reject(
                            f"registry data_points.csv names no {QUARTERLY_SUM_BADGE} step for {dp}"
                        )
                        continue
                    qparts, decision = got, "not_presented"
                    counts["quarterly_sum_loaded_as_not_presented"] += 1
                if decision == "no_role" and resolver and no_line is not None:
                    pe = _date(r.get("period_end", ""))
                    if pe is not None and pe >= SINCE and r.get("grain") != "Q":
                        cik = r["cik"].zfill(10) if r.get("cik") else None
                        no_line.append((cik, ticker, dp, pe))
                if decision in NOT_A_DECISION:
                    counts[f"skipped_{decision}"] += 1
                    continue
                if decision not in LOADABLE:
                    reject(f"unknown decision {decision!r}")
                    continue
                pe = _date(r.get("period_end", ""))
                if pe is None:
                    reject("period_end is not a date")
                    continue
                accn = r.get("accession", "")
                no_filing = False
                if (
                    not accn
                    and decision == "not_presented"
                    and BEFORE_FIRST_10K in r.get("flags", "")
                ):
                    # a year with no filing behind it (resolver-2026-11-14.20): the row names the company's first
                    # 10-K in its `why`; load() serves it as no_public_filing_for_period only with evidence
                    # (no earlier periodic filing in core.filing)
                    fm = FIRST_10K_RE.search(r.get("path", ""))
                    if not fm:
                        reject("before_first_10k row names no first 10-K accession")
                        continue
                    accn, no_filing = fm.group(1), True
                if not ACCN_RE.fullmatch(accn):
                    reject("accession is not an SEC accession number")
                    continue
                stated = stated_kind(decision, r.get("flags", ""))
                if stated:
                    why = stated_zero_problem(r, pe, accn, stated)
                    if why:
                        reject(why)
                        continue
                tagless = stated or decision in (
                    "combined",
                    "not_presented",
                    "not_in_template",
                )
                try:
                    parts = () if tagless else parse_claim_parts(r.get("tags", ""))
                except ValueError as exc:
                    reject(str(exc))
                    continue
                if not tagless:
                    if not parts:
                        reject(f"{decision} row without a tag")
                        continue
                    if len({(t, g) for _, t, g in parts}) < len(parts):
                        reject("a part tag repeats (members are not separable by tag)")
                        continue
                    if decision == "mapped" and len(parts) != 1:
                        reject(f"mapped row with {len(parts)} tags")
                        continue
                stmts, locs = parse_locs(
                    r.get("r_pages") or r.get("r_lines") or r.get("lines", ""),
                    max(len(parts), 1),
                    r.get("stmts") or r.get("stmt", ""),
                    r.get("path", ""),
                )
                dparts: tuple[tuple[int, str | None, str], ...] = ()
                dlocs: tuple[tuple[int | None, int | None], ...] = ()
                if derived_direct:
                    try:
                        dparts = parse_claim_parts(r.get("tags", ""))
                    except ValueError:
                        dparts = ()
                    if dparts:
                        dlocs = parse_locs(
                            r.get("r_pages", ""), len(dparts), "", r.get("path", "")
                        )[1]
                claims.append(
                    Claim(
                        derived_parts=dparts,
                        derived_locs=dlocs,
                        ticker=ticker,
                        cik=(r.get("cik") or "").zfill(10) if r.get("cik") else None,
                        data_point=dp,
                        decision=decision,
                        parts=orient_to_value(
                            decision,
                            parts,
                            tuple(
                                x.strip() for x in r.get("node_values", "").split("+")
                            )
                            if r.get("node_values")
                            else (),
                            r.get("value", ""),
                            r.get("flags", ""),
                        ),
                        stmts=stmts if not tagless else (stmts[0],),
                        locs=locs if not tagless else (locs[0],),
                        accession=accn,
                        period_end=pe,
                        era_from=_date(r.get("era_from", "")),
                        era_to=_date(r.get("era_to", "")),
                        label=r.get("label", ""),
                        calc_parent=r.get("calc_parent", ""),
                        path=r.get("path") or r.get("nodes") or r.get("note", ""),
                        checks=r.get("filing_checks", ""),
                        filed=r.get("filed", ""),
                        source=p.name,
                        file_rank=rank,
                        value=r.get("value", ""),
                        grain=r.get("grain", ""),
                        flags=r.get("flags", ""),
                        no_filing=no_filing,
                        quarter_parts=qparts,
                        quote=r.get("quote", "") if stated else "",
                        locator=r.get("locator", "") if stated else "",
                        quote_period=r.get("quote_period", "") if stated else "",
                        node_values=tuple(
                            x.strip() for x in r.get("node_values", "").split("+")
                        )
                        if r.get("node_values")
                        else (),
                    )
                )
    return claims, rejects, dict(counts)


def assign_eras(
    claims: list[Claim], *, since: date = SINCE, open_last: bool = False
) -> tuple[list[tuple[Claim, date, date | None]], list[dict]]:
    """Claims -> (claim, era_from, era_to): one cell per company x data point x fiscal year. A later file (or later
    filing for the same period) corrects an earlier one; a row whose era ends before `since` is dropped. Pure."""
    log: list[dict] = []
    cells: dict[tuple, Claim] = {}
    for c in claims:
        k = (c.cik or c.ticker, c.data_point, c.period_end)
        old = cells.get(k)
        if old is None or (c.file_rank, c.filed, c.accession) >= (
            old.file_rank,
            old.filed,
            old.accession,
        ):
            if old is not None:
                log.append(
                    {
                        "ticker": c.ticker,
                        "data_point": c.data_point,
                        "period_end": c.period_end.isoformat(),
                        "why": f"superseded: {old.source} {old.accession} by {c.source} {c.accession}",
                    }
                )
            cells[k] = c
        else:
            log.append(
                {
                    "ticker": c.ticker,
                    "data_point": c.data_point,
                    "period_end": c.period_end.isoformat(),
                    "why": f"superseded: {c.source} {c.accession} by {old.source} {old.accession}",
                }
            )
    series: dict[tuple, list[Claim]] = defaultdict(list)
    for k, c in cells.items():
        series[(k[0], k[1])].append(c)
    out: list[tuple[Claim, date, date | None]] = []
    for _, cs in series.items():
        cs.sort(key=lambda c: c.period_end)
        prev_to: date | None = None
        for i, c in enumerate(cs):
            a = c.era_from or dl._fy_start(c.period_end)
            b: date | None = c.era_to or c.period_end
            if c.era_from is None and prev_to is not None:
                if a <= prev_to or (a - prev_to).days <= dl.GAP_CLOSE_DAYS:
                    a = prev_to + timedelta(days=1)
            if open_last and i == len(cs) - 1 and c.era_to is None:
                b = None
            if b is not None and a > b:
                log.append(
                    {
                        "ticker": c.ticker,
                        "data_point": c.data_point,
                        "period_end": c.period_end.isoformat(),
                        "why": "era empty after closing against the previous year",
                    }
                )
                continue
            prev_to = b or date.max
            if b is not None and b < since:
                continue
            out.append((c, a, b))
    return out, log


# Instant component sums beyond doc 02's two exceptions (total_debt, shares_outstanding): a resolver row flagged with a
# ruling it cites. `ap_related_sum` = accounts payable is every payable line on the face (trade line + related-party
# line), ruling 2026-11-14 cited by the resolver (RESOLVER-OUTPUT-FORMAT / resolve_all). `ar_related_sum` = the same for
# accounts receivable. Both under doc 02 (Dhairya ruling 2026-11-14, commit ac531753): a sum of printed instant lines from
# ONE filing's own column is not "derived". Narrow: this flag, this concept. `header_sum` = inventory is the printed
# sibling lines under one 'Inventories' face header with no inventory total (Dhairya ruling 2026-12-22, doc 02: same
# column of one filing, same header, exhaustive, no missing part; the resolver's inventory_header_sum enforces those
# guards and returns nothing otherwise), served with the badge derived:sum(printed inventory lines) and its parts.
INSTANT_SUM_RULED = {
    "ap_related_sum": "accounts_payable",
    "ar_related_sum": "accounts_receivable",
    "header_sum": "inventory",
}


def instant_sum_refused_for(claim: Claim, name: str, statement: str | None) -> bool:
    """instant_sum_refused, except a component sum whose resolver flag carries a ruling for exactly this concept."""
    if not instant_sum_refused(name, statement):
        return False
    flags = {f.strip() for f in claim.flags.replace(",", ";").split(";")}
    return not any(
        f in flags and name.removesuffix("_resolved") == base
        for f, base in INSTANT_SUM_RULED.items()
    )


def no_filing_evidence(
    period_end: date, earliest: date | None, first_10k_filed: date | None
) -> str | None:
    """None when the evidence holds that no periodic filing covers the year; else why the claim stays unloaded (the
    cell then stays UNCHECKED). Evidence: the company's earliest 10-K/10-Q/20-F/40-F in core.filing was filed after the
    period end, and the first 10-K the resolver names (when stored) was too. Pure."""
    if earliest is None:
        return "no periodic filing of the company in core.filing: cannot show that none covers the year"
    if earliest <= period_end:
        return f"a periodic filing filed {earliest} exists on or before the period end"
    if first_10k_filed is not None and first_10k_filed <= period_end:
        return f"the named first 10-K was filed {first_10k_filed}, not after the period end"
    return None


def claim_tags(claims: list[Claim]) -> dict[tuple[str, str], set[str]]:
    """(cik, data_point) -> base tags of the resolver's own value claims (mapped / component_sum, no member part)."""
    out: dict[tuple[str, str], set[str]] = defaultdict(set)
    for c in claims:
        if c.decision in ("mapped", "component_sum") and c.cik:
            out[(c.cik, c.data_point)] |= {
                base_tag(t) for _, _, t in c.parts if not member_facts.is_member_part(t)
            }
    return out


def reason_evidence(
    conn: psycopg.Connection,
    company_id: int,
    cik: str,
    todo: list[Claim],
    all_claims: list[Claim],
    concept_names: set[str],
) -> dict[Claim, tuple[list[dict], dict[str, int]]]:
    """Claim -> (evidence rows, tag -> R page) for the not_presented / combined claims `todo` of one company whose
    cited filing's own column holds the line (reason_guard). Claims with no evidence are absent. Read-only."""
    own = claim_tags(all_claims)
    ctags = rg.concept_tags(
        conn, {dl.served_concept(c.data_point, concept_names) for c in todo}
    )
    tagsets = {
        c: (
            ctags.get(
                rg.base_name(dl.served_concept(c.data_point, concept_names)), set()
            )
            | ctags.get(c.data_point, set())
            | own.get((cik, c.data_point), set())
        )
        for c in todo
    }
    pairs = {(c.accession, t) for c in todo for t in tagsets[c]}
    facts = rg.read_facts(conn, company_id, pairs)
    ruled = rg.ruled_true_reasons()
    found: dict[Claim, list[dict]] = {}
    for c in todo:
        by_tag = {t: facts.get((c.accession, t), []) for t in tagsets[c]}
        ev = rg.evidence_for(
            rg.kind_of(c.decision) or rg.COMBINED,
            c.period_end,
            c.grain == "I",
            tagsets[c],
            f"{c.path} {c.label}",
            by_tag,
            rg.ruled_tags(
                ruled,
                c.accession,
                rg.base_name(c.data_point),
                {c.period_end.year},
                rg.kind_of(c.decision) or rg.COMBINED,
                tagsets[c],
            ),
        )
        if ev:
            found[c] = ev
    pages = rg.read_pages(
        conn, {(c.accession, e["tag"]) for c, ev in found.items() for e in ev}
    )
    return {
        c: (
            ev,
            {
                e["tag"]: pages[(c.accession, e["tag"])]
                for e in ev
                if (c.accession, e["tag"]) in pages
            },
        )
        for c, ev in found.items()
    }


FACE_STATEMENTS = frozenset({"BS", "IS", "CF", "CI", "EQ"})
CALC_FAIL_RE = re.compile(r"^calc (\w+): FAIL\b")
PATH_STMT_RE = re.compile(r"\s*(BS|IS|CF|CI|EQ)\b")


def check_statement(check: str) -> str | None:
    """The statement a failed check is about. tools/resolve.py emits two calc checks: the balance sheet's L&SE root and
    the cash flow's change-in-cash root ('...PeriodIncreaseDecrease...'). None = not of that form: nothing says which
    statement failed, so it is a filing-level failure. Pure."""
    m = CALC_FAIL_RE.match(check)
    if not m:
        return None
    return "CF" if "PeriodIncreaseDecrease" in m.group(1) else "BS"


_EXPENSE_ELEMENT_RE = re.compile(r"^(InterestExpense\w*|InterestAndDebtExpense)$")


def stale_band_sign(c: Claim) -> str | None:
    """Why an other-income band claim predates resolver rule X169, or None. Pretax - operating income - the band's interest
    lines adds a positive interest EXPENSE back; a claim that subtracts it was built by a resolver before X169 and counts
    the interest twice (KIDS FY2024: -9.54M for -4.298M). Such a claim is not served; a re-resolve replaces it. Pure."""
    if (
        c.data_point != "other_income_expense_net"
        or c.decision != "component_sum"
        or "band_identity" not in c.flags.split(";")
    ):
        return None
    for (sign, _tax, tag), node in zip(c.parts, c.node_values):
        if sign < 0 and _EXPENSE_ELEMENT_RE.match(tag) and node and Decimal(node) > 0:
            return f"stale resolver claim (before X169): the interest expense {tag} is subtracted from other income"
    return None


def quarantined(c: Claim, home: str) -> str | None:
    """Why this claim may not load, or None. `home` is the statement code of the claim's concept.

    A failed calc check quarantines the STATEMENT it is about, never the other statements of the filing. A claim
    touches its concept's statement, every statement its parts were read from and the statement its path names; any
    failed one of those quarantines it. A failure that names no statement, or a claim whose statement is unknown, is
    quarantined as the whole filing was. Pure."""
    stale = stale_band_sign(c)
    if stale:
        return stale
    bad = [x.strip() for x in c.checks.split(";") if re.search(r"\bFAIL\b", x)]
    if not bad:
        return None
    pm = PATH_STMT_RE.match(c.path or "")
    mine = {
        home,
        *(s or "" for s in c.stmts),
        pm.group(1) if pm else "",
    } & FACE_STATEMENTS
    failed = [(x, check_statement(x)) for x in bad]
    if not mine or any(st is None for _, st in failed):
        return f"filing quarantined, its own calc check failed: {'; '.join(bad)}"
    hit = [(x, st) for x, st in failed if st in mine]
    if not hit:
        return None
    return (
        f"statement {'+'.join(sorted({str(st) for _, st in hit}))} quarantined, its own calc check failed: "
        + "; ".join(x for x, _ in hit)
    )


def evidence_text(c: Claim) -> str:
    bits = [f"structural resolver: {c.path}" if c.path else "structural resolver"]
    if c.checks:
        bits.append(f"filing checks: {c.checks}")
    return "; ".join(bits)


def build_rows(
    c: Claim,
    era_from: date,
    era_to: date | None,
    company_id: int,
    cik: str,
    concept_name: str,
    concept_statement: dict[str, str],
    taxonomy_of: dict[str, str],
) -> list[dict]:
    """Seeder-shaped rows for one cell. Raises ValueError/KeyError on anything the table would refuse. Pure."""
    home = STATEMENT_CODE.get(concept_statement[concept_name], "UN")
    base: dict[str, Any] = {
        "company_id": company_id,
        "cik": cik,
        "era_from": era_from,
        "era_to": era_to,
        "evidence_adsh": c.accession,
        "evidence_plabel": c.label or None,
        "evidence_cal_parent": c.calc_parent or None,
        "decided_by": DECIDED_BY,
        "rule_id": RULE_ID,
    }
    if c.decision in ("combined", "not_presented", "not_in_template"):
        rep, line = c.locs[0]
        reason = c.path or "not printed in this filing"
        if c.no_filing:
            return [
                {
                    **base,
                    "evidence_report": None,
                    "evidence_line": None,
                    "decision": "not_presented",
                    "canonical_concept": concept_name,
                    "stmt": dl.stmt_code(
                        c.stmts[0] or home,
                        concept_name,
                        concept_statement[concept_name],
                        value_row=False,
                    ),
                    "reason": f"no periodic filing exists for the period: {reason}",
                    "reason_class": NO_10K_REASON,
                }
            ]
        if c.decision == "combined":
            reason = f"combined line: {reason}"
        return [
            {
                **base,
                "evidence_report": rep,
                "evidence_line": line,
                "decision": "not_in_template"
                if c.decision == "combined"
                else c.decision,
                "canonical_concept": concept_name,
                "stmt": dl.stmt_code(
                    c.stmts[0] or home,
                    concept_name,
                    concept_statement[concept_name],
                    value_row=False,
                ),
                "reason": f"{reason}; filing checks: {c.checks}"
                if c.checks
                else reason,
                "reason_class": dl.COMBINED_CLASS
                if c.decision == "combined"
                else f"structural_{c.decision}",
            }
        ]
    rows = []
    for i, (sign, tax, tag) in enumerate(c.parts):
        taxonomy = tax or taxonomy_of.get(base_tag(tag))
        if not taxonomy:
            raise ValueError(f"taxonomy unresolved for tag {tag}")
        rep, line = c.locs[i]
        raw = c.stmts[i] or home
        stmt = dl.stmt_code(
            raw, concept_name, concept_statement[concept_name], value_row=True
        )
        rows.append(
            {
                **base,
                "evidence_report": rep,
                "evidence_line": line,
                "decision": "concept" if c.decision == "mapped" else "component",
                "canonical_concept"
                if c.decision == "mapped"
                else "parent_concept": concept_name,
                "taxonomy": taxonomy,
                "tag": tag,
                "sign": sign,
                "stmt": stmt,
                "reason": evidence_text(c),
                "reason_class": f"structural_{c.decision}",
            }
        )
    return rows


def _key(r: dict) -> int | None:
    return r["canonical_concept_id"] or r["parent_concept_id"]


def _held(r: dict) -> bool:
    """A library status row that HOLDS the cell (reason_class held_*: held_c6, held_tax_note, ...): a defect pending a
    definition, not a reason. A not_presented claim of a filing is never 'the same' as such a hold."""
    return (r.get("reason_class") or "").lower().startswith("held_")


def _sig(rows: list[dict]) -> frozenset:
    return frozenset(
        (
            r["decision"],
            r["taxonomy"],
            r["tag"],
            r["sign"] if r["decision"] in VALUE_DECISIONS else 1,
            _held(r),
        )
        for r in rows
    )


def _kind(r: dict) -> str:
    return "value" if r["decision"] in VALUE_DECISIONS else "reason"


def _overlap(a: date, b: date | None, c: date, d: date | None) -> bool:
    return a <= (d or date.max) and c <= (b or date.max)


def _subtract(
    pieces: list[tuple[date, date | None]], cuts: list[tuple[date, date | None]]
) -> list[tuple[date, date | None]]:
    for ca, cb in cuts:
        nxt: list[tuple[date, date | None]] = []
        for lo, hi in pieces:
            if not _overlap(lo, hi, ca, cb):
                nxt.append((lo, hi))
                continue
            if lo < ca:
                nxt.append((lo, ca - timedelta(days=1)))
            if cb is not None and (hi is None or hi > cb):
                nxt.append((cb + timedelta(days=1), hi))
        pieces = nxt
    return pieces


def _groups(rows: list[dict]) -> list[list[dict]]:
    g: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        g[(r["rule_id"], r["decided_by"], r["era_from"], r["era_to"], _kind(r))].append(
            r
        )
    return list(g.values())


def _tags_of(rows: list[dict]) -> str:
    return "+".join(
        sorted(
            f"{'-' if r['sign'] < 0 else ''}{r['taxonomy']}:{r['tag']}"
            if r["tag"]
            else r["decision"]
            for r in rows
        )
    )


@dataclass
class Plan:
    own_delete: list[int] = field(default_factory=list)
    withdrawn: list[int] = field(default_factory=list)  # NO_LINE_RULE: rows cut
    updates: list[tuple[int, date, date | None]] = field(default_factory=list)
    deletes: list[int] = field(default_factory=list)
    inserts: list[dict] = field(
        default_factory=list
    )  # new structural rows and clip pieces
    conflicts: list[dict] = field(default_factory=list)
    exceptions: list[dict] = field(default_factory=list)
    agree: int = 0
    dropped: int = 0
    value_cells: int = (
        0  # structural value cells (company x data point x period) this load writes
    )
    reason_cells: int = 0
    merged: list[dict] = field(default_factory=list)  # the company's map after the load


# a fix row written FROM an earlier structural run (note `source=line_map`, tools/total_debt.py fills from a later
# filing's comparative column: NEE FY2018 total debt 63M = the lease part alone, VRTX FY2018) is a stale copy of the
# resolver, not a reader's call: the current resolver claim of the own filing replaces it, as it does a library row
LINE_MAP_SOURCE = "source=line_map"


COMBINED_FIX_CLASSES = frozenset({"line_presented_combined", "combined"})


def hand_fix_wins(rule_id: str, serve_note: str | None) -> bool:
    """THE predicate (loader and direct serving): a docmap_fix@1 row not generated from an earlier structural run wins
    its cell. Pure."""
    return rule_id == HAND_FIX_RULE_ID and LINE_MAP_SOURCE not in (serve_note or "")


def is_hand_fix(r: dict) -> bool:
    return hand_fix_wins(r["rule_id"], r.get("serve_note"))


def combined_badge_supersedes_fix(
    fixes: Iterable[tuple[str | None, str | None]], claim: Claim | None
) -> bool:
    """THE predicate (loader and direct serving, resolver X143 / founder standard 2026-11-22): the resolver's current claim
    of the cell is a `mapped` value carrying the `combined:<label>` badge flag (the only printed line holding the item is a
    combined line, served as that line with its badge), and every covering hand fix is a combined-class reason (decision
    combined, or not_in_template with reason_class line_presented_combined / combined). Such a fix is the older answer to
    the question the claim now answers with a value and a badge, so it does not win the cell (MSFT D&A FY2015-24: the
    2026-11-13 reader fix said combined, the .96 resolver serves the line with the badge, and the cell stayed OPEN). A fix
    that maps a tag or a different reason still wins. `fixes` = (decision, reason_class) of each covering fix row. Pure."""
    if claim is None or claim.decision != "mapped":
        return False
    if not any(
        f.strip().startswith("combined:") for f in (claim.flags or "").split(";")
    ):
        return False
    fx = list(fixes)
    return bool(fx) and all(
        d == "combined"
        or (d == "not_in_template" and (rc or "") in COMBINED_FIX_CLASSES)
        for d, rc in fx
    )


def sum_supersedes_fix(fix_tags: Iterable[str | None], claim: Claim | None) -> bool:
    """THE predicate (loader and direct serving): the resolver's claim of the cell is a component_sum of two or more
    parts, and the hand fix names a strict subset of those parts. The fix then read ONE printed line of a sum the
    filing's own structure adds (KO other_income_expense_net FY2015: the 2026-11-13 reader fix maps
    OtherNonoperatingIncomeExpense 631M, the IS band between operating income and pretax holds that line AND equity
    income 489M, resolver 1,120M), so the fix does not win: the claim serves the sum with its parts. A fix naming a tag
    outside the claim's parts is a different reading and still wins. Pure."""
    if claim is None or claim.decision != "component_sum" or len(claim.parts) < 2:
        return False
    fix = {base_tag(t) for t in fix_tags if t}
    return bool(fix) and fix < {base_tag(g) for _s, _t, g in claim.parts}


def plan_company(
    existing: list[dict],
    cells: list[tuple[Claim, date, date | None, list[dict]]],
    names_by_id: dict[int, str],
    no_line: AbstractSet[tuple[int, date]] = frozenset(),
) -> Plan:
    """existing: every analytics.company_tag_map row of the company. cells: (claim, era_from, era_to, normalized rows).
    no_line: (concept id, period_end) the resolver read and found no line for. Pure: returns the rows to
    insert/clip/delete and the reports."""
    plan = Plan()
    keys = {_key(rows[0]) for _, _, _, rows in cells}
    own = [r for r in existing if r["rule_id"] == RULE_ID]
    plan.own_delete = [r["id"] for r in own if _key(r) in keys]
    # NO_LINE_RULE: a key with no accepted claim (a claim load() rejects is not in `cells`, so it protects nothing),
    # only `no_role` rows: the fiscal year of each such period is cut out of the loader's own value rows. The other
    # years of a multi-year or open-ended row stay. Only own rows, only value rows, only years the resolver decided on.
    cuts = [
        (k, dl._fy_start(pe) + PRIOR_END_SLACK, pe)
        for k, pe in sorted(no_line)
        if k not in keys
    ]
    mine = [r for r in own if _key(r) not in keys and r["decision"] in VALUE_DECISIONS]
    trimmed: list[dict] = []  # the rows of `mine` as they stand after the cut
    for r in mine:
        kept = dl.clip_rows([{**r, "id": None}], cuts)[0]
        left = [
            p
            for p in kept
            if p["era_to"] is None or p["era_to"] - p["era_from"] >= SLIVER
        ]
        if [(p["era_from"], p["era_to"]) for p in kept] == [
            (r["era_from"], r["era_to"])
        ]:
            trimmed.append(r)
            continue
        plan.withdrawn.append(r["id"])
        if not left:
            plan.own_delete.append(r["id"])
            continue
        plan.updates.append((r["id"], left[0]["era_from"], left[0]["era_to"]))
        plan.inserts += left[1:]
        trimmed.append({**left[0], "id": r["id"]})
        trimmed += left[1:]
    gone = set(plan.own_delete) | {r["id"] for r in mine}
    rest = [r for r in existing if r["id"] not in gone]
    fixes = [r for r in rest if is_hand_fix(r)]
    machine = [r for r in rest if r["rule_id"] in MACHINE_RULES]
    library = [
        r
        for r in rest
        if r["rule_id"] not in MACHINE_RULES + (HAND_FIX_RULE_ID, RULE_ID)
        or (r["rule_id"] == HAND_FIX_RULE_ID and not is_hand_fix(r))
    ]
    spans: dict[str, list[tuple[Any, date, date]]] = {"value": [], "reason": []}
    new_rows: list[dict] = []
    superseded_fixes: list[
        dict
    ] = []  # hand fix rows a component_sum claim supersedes (sum_supersedes_fix)
    # combined-class fix rows a badged combined claim supersedes (combined_badge_supersedes_fix): reason rows, cut
    # around the claim's own era only (the value spans never reach a reason row)
    badge_fixes: list[dict] = []
    badge_spans: list[tuple[Any, date, date]] = []
    for claim, a, b, rows in sorted(cells, key=lambda x: (_key(x[3][0]), x[1])):
        k = _key(rows[0])
        dp_name = names_by_id.get(k or 0, "")
        sig = _sig(rows)
        combined = claim.decision == "combined"
        kind = "value" if rows[0]["decision"] in VALUE_DECISIONS else "reason"

        def compatible(r: dict) -> bool:
            return combined or _kind(r) == kind

        def info(extra: dict, rows: list[dict] = rows, claim: Claim = claim) -> dict:
            return {
                "ticker": claim.ticker,
                "data_point": dp_name,
                "era_from": a.isoformat(),
                "era_to": b.isoformat() if b else "",
                "structural_decision": claim.decision,
                "structural_tags": _tags_of(rows),
                "structural_accession": claim.accession,
                "structural_source": claim.source,
                **extra,
            }

        pieces: list[tuple[date, date | None]] = [(a, b)]
        # 1. hand fixes win their cells and are logged as exceptions
        fix_hit = [
            g
            for g in _groups([r for r in fixes if _key(r) == k])
            if _overlap(a, b, g[0]["era_from"], g[0]["era_to"])
        ]
        badge_sup = [
            g
            for g in fix_hit
            if combined_badge_supersedes_fix(
                ((r["decision"], r.get("reason_class")) for r in g), claim
            )
        ]
        superseded = [
            g
            for g in fix_hit
            if sum_supersedes_fix((r["tag"] for r in g), claim)
            or any(g is x for x in badge_sup)
        ]
        fix_hit = [g for g in fix_hit if not any(g is x for x in superseded)]
        for g in superseded:
            # the fix read one part of the claim's printed sum: cut around the structural era like a library row
            plan.exceptions.append(
                info(
                    {
                        "agrees": "superseded",
                        "fix_decision": g[0]["decision"],
                        "fix_tags": _tags_of(g),
                        "fix_era_from": g[0]["era_from"].isoformat(),
                        "fix_era_to": g[0]["era_to"].isoformat()
                        if g[0]["era_to"]
                        else "",
                        "fix_accession": g[0]["evidence_adsh"],
                    }
                )
            )
            superseded_fixes.extend(g)
            if any(g is x for x in badge_sup):
                badge_fixes.extend(g)
                badge_spans.append((k, a, b or date.max))
        for g in fix_hit:
            plan.exceptions.append(
                info(
                    {
                        "agrees": "yes" if _sig(g) == sig else "no",
                        "fix_decision": g[0]["decision"],
                        "fix_tags": _tags_of(g),
                        "fix_era_from": g[0]["era_from"].isoformat(),
                        "fix_era_to": g[0]["era_to"].isoformat()
                        if g[0]["era_to"]
                        else "",
                        "fix_accession": g[0]["evidence_adsh"],
                    }
                )
            )
        pieces = _subtract(
            pieces, [(g[0]["era_from"], g[0]["era_to"]) for g in fix_hit]
        )
        if not pieces:
            plan.dropped += 1
            continue
        # 3. library rows (merge rule of docmap-load)
        lib = [
            r
            for r in library
            if _key(r) == k
            or (r["decision"] == "combined" and dp_name in (r["components"] or []))
        ]
        lib = [r for r in lib if r["decision"] != "excluded"]
        lib_combined = any(
            r["decision"] == "combined" and _overlap(a, b, r["era_from"], r["era_to"])
            for r in lib
        )
        if lib_combined and kind == "value":
            # claim sync (Dhairya, option 1): the resolver found a value in the filing, so direct serving serves it; the
            # map must carry the claim too (a combined line with no covering value claim forbids the cell)
            plan.conflicts.append(
                info(
                    {
                        "winner": "structural",
                        "why": "resolver prints a value where the library has a combined line: the claim is kept",
                        "existing": "",
                    }
                )
            )
        elif lib_combined and not combined:
            plan.conflicts.append(
                info(
                    {
                        "winner": "library",
                        "why": "library combined line: Tag Expert decides",
                        "existing": "",
                    }
                )
            )
            plan.dropped += 1
            continue
        agree_spans: list[tuple[date, date | None]] = []
        for g in _groups([r for r in lib if compatible(r) and _key(r) == k]):
            if not _overlap(a, b, g[0]["era_from"], g[0]["era_to"]):
                continue
            existing_txt = f"{g[0]['rule_id']} {_tags_of(g)} {g[0]['era_from']}..{g[0]['era_to'] or ''}"
            if _sig(g) == sig:
                plan.agree += 1
                agree_spans.append((g[0]["era_from"], g[0]["era_to"]))
            else:
                plan.conflicts.append(
                    info(
                        {
                            "winner": "structural",
                            "why": "structural cites its filing page",
                            "existing": existing_txt,
                        }
                    )
                )
        pieces = _subtract(pieces, agree_spans)
        # 2. machine rows (docmap, era_extend, predictor): overridden, listed when they disagree
        for g in _groups([r for r in machine if _key(r) == k and compatible(r)]):
            if _overlap(a, b, g[0]["era_from"], g[0]["era_to"]) and _sig(g) != sig:
                plan.conflicts.append(
                    info(
                        {
                            "winner": "structural",
                            "why": "structural overrides the machine read",
                            "existing": f"{g[0]['rule_id']} {_tags_of(g)} {g[0]['era_from']}..{g[0]['era_to'] or ''}",
                        }
                    )
                )
        # value beside an existing reason (or the reverse) coexists: the value is served where printed
        for p_a, p_b in pieces:
            for r in rest:
                if (
                    _key(r) == k
                    and not compatible(r)
                    and r["decision"] != "excluded"
                    and _overlap(p_a, p_b, r["era_from"], r["era_to"])
                ):
                    plan.conflicts.append(
                        info(
                            {
                                "winner": "coexist",
                                "why": f"structural {kind} beside an existing {_kind(r)}: both kept",
                                "existing": f"{r['rule_id']} {r['decision']} {r['era_from']}..{r['era_to'] or ''}",
                            }
                        )
                    )
                    break
        for p_a, p_b in pieces:
            if kind == "value":
                plan.value_cells += 1
            else:
                plan.reason_cells += 1
            for r in rows:
                new_rows.append({**r, "era_from": p_a, "era_to": p_b})
            if combined:
                spans["value"].append((k, p_a, p_b or date.max))
                spans["reason"].append((k, p_a, p_b or date.max))
            else:
                spans[kind].append((k, p_a, p_b or date.max))
    # clip the machine and disagreeing library rows around the final structural eras (never delete other years)
    clippable = (
        machine
        + [r for r in library if _key(r) is not None]
        + [
            r
            for r in fixes
            if any(r is x for x in superseded_fixes)
            and not any(r is x for x in badge_fixes)
        ]
        + badge_fixes
    )
    kept_other = [r for r in rest if r not in clippable]
    out_rows: list[dict] = []
    if badge_fixes:
        ks, ups, dels, extras = dl.clip_rows(badge_fixes, badge_spans)  # type: ignore[arg-type]
        plan.updates += ups
        plan.deletes += dels
        plan.inserts += extras
        out_rows += ks + extras
    for knd in ("value", "reason"):
        sub = [
            r
            for r in clippable
            if _kind(r) == knd and not any(r is x for x in badge_fixes)
        ]
        ks, ups, dels, extras = dl.clip_rows(sub, spans[knd])  # type: ignore[arg-type]
        plan.updates += ups
        plan.deletes += dels
        plan.inserts += extras
        out_rows += ks + extras
    plan.inserts += new_rows
    plan.merged = trimmed + kept_other + out_rows + new_rows
    plan.merged = [r for r in plan.merged if r.get("id") not in set(plan.deletes)]
    return plan


# ---------------------------------------------------------------------------------------------------------------------


def taxonomies(
    conn: psycopg.Connection, company_ids: set[int], tags: set[str]
) -> tuple[dict[int, dict[str, str]], list[dict]]:
    """company id -> tag -> taxonomy for tags written without a prefix. The company's own SEC tags first, then
    core.concept; us-gaap wins; an ambiguous or unknown tag is left out (the row is rejected alone)."""
    out: dict[int, dict[str, str]] = {c: {} for c in company_ids}
    if not tags:
        return out, []
    with conn.cursor() as cur:
        cur.execute(
            """select s.company_id, c.tag, array_agg(distinct c.taxonomy)
               from analytics.company_sec_tag s join core.concept c on c.id = s.concept_id
               where s.company_id = any(%s) and c.tag = any(%s) group by 1, 2""",
            (sorted(company_ids), sorted(tags)),
        )
        for cid, tag, taxes in cur.fetchall():
            pick = (
                "us-gaap"
                if "us-gaap" in taxes
                else (taxes[0] if len(taxes) == 1 else None)
            )
            if pick:
                out[cid][tag] = pick
        cur.execute(
            "select tag, array_agg(distinct taxonomy) from core.concept where tag = any(%s) group by 1",
            (sorted(tags),),
        )
        glob = {
            t: ("us-gaap" if "us-gaap" in x else (x[0] if len(x) == 1 else None))
            for t, x in cur.fetchall()
        }
    for cid in company_ids:
        for t, p in glob.items():
            if p and t not in out[cid]:
                out[cid][t] = p
    # a tag core.concept (the SEC API's standard tags) does not know is the company's own extension tag only when the
    # FSN store marks that tag custom (any filer): its taxonomy is the company's extension prefix (the one its existing
    # map rows use, else the lower-case ticker, the SEC prefix convention). The value is still read by tag name from the
    # filing's own XBRL, so the prefix is a label. A tag the store does not know as custom stays rejected alone.
    unknown = {t for t in tags if any(t not in out[cid] for cid in company_ids)}
    if unknown:
        with conn.cursor() as cur:
            cur.execute(
                "select tag, custom, version from fsn.tag where tag = any(%s)",
                (sorted(unknown),),
            )
            custom: set[str] = set()
            std_tax: dict[str, set[str]] = defaultdict(set)
            for t, is_custom, version in cur.fetchall():
                if is_custom:
                    custom.add(t)
                elif (
                    version and "/" in version
                ):  # 'us-gaap/2023': the taxonomy the tag was filed under
                    std_tax[t].add(version.split("/")[0])
            cur.execute(
                "select id, lower(primary_ticker) from core.company where id = any(%s)",
                (sorted(company_ids),),
            )
            ticker_of = dict(cur.fetchall())
            cur.execute(
                """select company_id, array_agg(distinct taxonomy) from analytics.company_tag_map
                   where company_id = any(%s) and taxonomy is not null and taxonomy <> all(%s) group by 1""",
                (sorted(company_ids), sorted(STANDARD_TAXONOMIES_LOCAL)),
            )
            own_prefix = {c: x[0] for c, x in cur.fetchall() if len(x) == 1}
        for cid in company_ids:
            prefix = own_prefix.get(cid) or ticker_of.get(cid)
            if not prefix:
                continue
            for t in custom:
                out[cid].setdefault(t, prefix)
    for cid in company_ids:
        for t, taxes in std_tax.items() if unknown else ():
            if t not in custom and t not in out[cid]:
                pick = (
                    "us-gaap"
                    if "us-gaap" in taxes
                    else (next(iter(taxes)) if len(taxes) == 1 else None)
                )
                if pick in STANDARD_TAXONOMIES_LOCAL:
                    out[cid][t] = pick
    return out, []


def member_bases(parts) -> set[str]:
    """Tag names of the member parts among (sign, tax, tag) claim parts."""
    return {base_tag(t) for _s, _x, t in parts if member_facts.is_member_part(t)}


def resolve_member_claim(
    c: Claim,
    company_id: int,
    member_rows: dict[tuple[int, str, str], list],
) -> tuple[Claim, str]:
    """The claim with each member part's text replaced by the resolved `Tag[Axis=Member]` of the ONE stored fact in the
    claim's own accession and column (the same resolution direct serving reads its value from), or (claim, reason).
    The resolver node value, when printed, must equal the stored value. Pure given the rows."""
    parts = list(c.parts)
    for i, (sign, tax, tag) in enumerate(c.parts):
        if not member_facts.is_member_part(tag):
            continue
        spec = member_facts.split_member_part(tag)
        want = (
            Decimal(c.node_values[i])
            if i < len(c.node_values) and c.node_values[i]
            else None
        )
        hit = member_facts.resolve_member_part(
            member_rows.get((company_id, c.accession, spec.base), []),
            spec,
            c.period_end,
            want,
            member_facts.axis_hint_of(c.flags),
        )
        if isinstance(hit, str):
            return c, f"{tag}: {hit}"
        if want is not None and want != hit.value:
            return c, f"{tag}: stored {hit.value} differs from the resolver node {want}"
        parts[i] = (sign, tax, hit.part_tag)
    return replace(c, parts=tuple(parts)), ""


def solve_signs(
    claim: Claim, options: list[set[Decimal]]
) -> tuple[tuple[int, ...] | None, str]:
    """The part signs under which the parts sum to the claim's value. `options` = each part's candidate values (the
    node's printed value, else its SEC facts at the period). The declared signs (+1 when none) are tried first, then
    fewest minus signs. Returns (signs, "") or (None, why). Pure."""
    target = Decimal(claim.value)
    n = len(claim.parts)
    if any(not o for o in options):
        miss = [claim.parts[i][2] for i, o in enumerate(options) if not o]
        return None, f"no value to check the sum for part(s) {','.join(miss)}"
    if n > 10:
        return None, "too many parts to check"
    declared = tuple(sg for sg, _, _ in claim.parts)
    combos = sorted(
        itertools.product((1, -1), repeat=n),
        key=lambda sg: (sg != declared, sg.count(-1)),
    )
    for sg in combos:
        for vals in itertools.product(*[sorted(o) for o in options]):
            if sum(sg[i] * vals[i] for i in range(n)) == target:
                return sg, ""
    return None, "the parts do not sum to the resolver value under any sign pattern"


def fact_options(
    conn: psycopg.Connection, items: list[tuple[int, str, date]]
) -> dict[tuple[int, str, date], set[Decimal]]:
    """(company id, tag, FSN period end) -> authoritative SEC fact values: instants, and durations of about a year.
    The resolver's period_end is the FSN date (rounded to a month end); a 52/53-week filer's facts end on the true
    date (NVDA FY2018: 2018-01-28 for FSN 2018-01-31), so facts match by fsn_end_matches, never by equality. Every
    matching end contributes (a stray fact dated on the month end must not hide the true 52/53-week fact): the sign
    solve only accepts a combination that sums to the resolver's value, so extra candidates are safe."""
    out: dict[tuple[int, str, date], set[Decimal]] = defaultdict(set)
    if not items:
        return out
    cids = sorted({i[0] for i in items})
    tags = sorted({i[1] for i in items})
    ends = sorted({i[2] for i in items})
    lo, hi = ends[0] - timedelta(days=16), ends[-1] + timedelta(days=16)
    want: dict[tuple[int, str], set[date]] = defaultdict(set)
    for cid, tag, end in items:
        want[(cid, tag)].add(end)
    with conn.cursor() as cur:
        cur.execute(
            """select f.company_id, c.tag, p.end_date, f.value
               from core.fact f join core.concept c on c.id = f.concept_id
                 join core.period p on p.id = f.period_id
               where f.company_id = any(%s) and c.tag = any(%s) and p.end_date between %s and %s
                 and f.is_authoritative
                 and (p.period_type = 'instant' or p.start_date <= p.end_date - 330)""",
            (cids, tags, lo, hi),
        )
        for cid, tag, end, v in cur.fetchall():
            for w in want.get((cid, tag), ()):
                if end == w or fsn_end_matches(w, end):
                    out[(cid, tag, w)].add(Decimal(v))
    return out


def fixed_option(c: Claim, tag: str, stored: set[Decimal]) -> set[Decimal]:
    """The values a part may take in the sign solve: its stored facts, or ONLY the printed value when the filing's
    filer XBRL correction (common/filer_xbrl_errors) covers (accession, tag, qtrs). Pure."""
    qtrs = 0 if c.grain == "I" else 4
    fixes = fxe.load().get((c.accession, tag, qtrs))
    if fixes:
        return {f.printed_value for f in fixes}
    drop = fsn_dropped.load().get((c.accession, tag, qtrs, ""))
    return {drop.value} if drop is not None and not stored else stored


def load(
    conn: psycopg.Connection,
    path: Path,
    *,
    apply: bool = False,
    check_values: bool = True,
    company_ids: set[int] | None = None,
    since: date = SINCE,
    open_last: bool = False,
) -> dict:
    by_ticker = dl.companies_by_ticker(conn)
    with conn.cursor() as cur:
        cur.execute("select cik, id from core.company where cik is not null")
        by_cik = {c: i for c, i in cur.fetchall()}
    files = None
    if company_ids is not None:
        # only these companies' files: the whole directory is ~1 GB and was parsed once per company run
        files = rf.files_for(
            path,
            [c for c, i in by_cik.items() if i in company_ids],
            [
                t
                for t, hits in by_ticker.items()
                if any(i in company_ids for i, _ in hits)
            ],
        )
    no_line: list[tuple[str | None, str, str, date]] = []
    claims, rejects, counts = read_claims(path, files, no_line)
    stats: dict[str, Any] = {
        **counts,
        "claims": len(claims),
        "rejects": rejects,
        "conflicts": [],
        "exceptions": [],
        "blocked": {},
        "companies": {},
        "era_log": [],
        "decisions": defaultdict(int),
        "applied": False,
    }
    cells, stats["era_log"] = assign_eras(claims, since=since, open_last=open_last)
    with conn.cursor() as cur:
        cur.execute("select name, id, statement from analytics.canonical_concept")
        cc = cur.fetchall()
    concept_ids = {n: i for n, i, _ in cc}
    names_by_id = {i: n for n, i in concept_ids.items()}
    concept_statement = {n: s for n, _, s in cc}
    # resolve companies
    resolved: list[tuple[Claim, date, date | None, int, str]] = []
    for c, a, b in cells:
        if c.cik and c.cik in by_cik:
            cid, cik = by_cik[c.cik], c.cik
        else:
            hits = by_ticker.get(c.ticker, set())
            if len(hits) != 1:
                stats["blocked"][c.ticker] = (
                    f"ticker {c.ticker} resolves to {len(hits)} companies"
                )
                continue
            ((cid, cik),) = hits
        if company_ids is not None and cid not in company_ids:
            continue
        if stated_kind(c.decision, c.flags):
            # no tag, no map row: served only by structural_direct (value_source stated_zero / text_stated)
            stats["stated_zero_direct_only"] = (
                stats.get("stated_zero_direct_only", 0) + 1
            )
            continue
        resolved.append((c, a, b, cid, cik))
    need_tax: dict[int, set[str]] = {cid: set() for cid in {r[3] for r in resolved}}
    for c, _, _, cid, _ in resolved:
        need_tax[cid] |= {base_tag(tag) for _, tax, tag in c.parts if tax is None}
    all_tags = set().union(*need_tax.values()) if need_tax else set()
    tax_of, _ = taxonomies(conn, set(need_tax), all_tags)
    by_company: dict[
        int, tuple[str, list[tuple[Claim, date, date | None, list[dict]]]]
    ] = {}
    facts: dict[tuple[int, str, date], set[Decimal]] = {}
    if check_values:
        facts = fact_options(
            conn,
            [
                (cid, tag, c.period_end)
                for c, _, _, cid, _ in resolved
                if c.decision == "component_sum" and c.value and not c.node_values
                for _, _, tag in c.parts
            ],
        )
    earliest: dict[int, date] = {}
    first_filed: dict[str, date] = {}
    presented_cols: dict[int, list[cg.Column]] = {}
    nf = [(c, cid) for c, _, _, cid, _ in resolved if c.no_filing]
    if nf:
        with conn.cursor() as cur:
            cur.execute(
                "with "
                + core_filings_cte("co.id = any(%s)")
                + " select company_id, min(filed) from company_core_filings"
                " where form = any(%s) group by company_id",
                (sorted({cid for _, cid in nf}), list(PERIODIC_FORMS)),
            )
            earliest = {i: d for i, d in cur.fetchall() if d is not None}
            cur.execute(
                "select accession_number, filing_date from core.filing where accession_number = any(%s)",
                (sorted({c.accession for c, _ in nf}),),
            )
            first_filed = {a: d for a, d in cur.fetchall() if d is not None}
        presented_cols = cg.read_columns(conn, sorted({cid for _, cid in nf}))
    member_rows = {}
    for cid in {r[3] for r in resolved}:
        accs = {
            r[0].accession
            for r in resolved
            if r[3] == cid and r[0].decision in ("mapped", "component_sum")
        }
        bases = {b for r in resolved if r[3] == cid for b in member_bases(r[0].parts)}
        if bases:
            member_rows.update(
                {
                    (cid, k[0], k[1]): v
                    for k, v in member_facts.read_member_rows(
                        conn, cid, accs, bases
                    ).items()
                }
            )
    refuted: dict[Claim, tuple[list[dict], dict[str, int]]] = {}
    if check_values:
        for cid in {r[3] for r in resolved}:
            todo = [
                r[0]
                for r in resolved
                if r[3] == cid and not r[0].no_filing and rg.kind_of(r[0].decision)
            ]
            if todo:
                cik_ = next(r[4] for r in resolved if r[3] == cid)
                refuted.update(
                    reason_evidence(conn, cid, cik_, todo, claims, set(concept_ids))
                )
    stats["refused_false_reasons"] = 0
    for c, a, b, cid, cik in resolved:

        def reject(why: str, c: Claim = c) -> None:
            stats["rejects"].append(
                {
                    "source": c.source,
                    "ticker": c.ticker,
                    "data_point": c.data_point,
                    "period_end": c.period_end.isoformat(),
                    "decision": c.decision,
                    "why": why,
                }
            )

        if c.no_filing:
            why = no_filing_evidence(
                c.period_end, earliest.get(cid), first_filed.get(c.accession)
            )
            if why:
                reject(f"no_public_filing_for_period not evidenced: {why}")
                continue
            home_stmt = STATEMENT_CODE.get(
                concept_statement.get(
                    dl.served_concept(c.data_point, set(concept_ids)), ""
                )
            )
            pw = cg.refuse_no_filing_reason(
                presented_cols.get(cid, ()),
                c.period_end,
                c.grain == "I",
                (home_stmt,) if home_stmt in cg.FACE_STMTS else None,
            )
            if pw:
                stats["refused_comparative"] = stats.get("refused_comparative", 0) + 1
                reject(f"no-filing reason refused, a filing presents the period: {pw}")
                continue
        q = quarantined(
            c,
            STATEMENT_CODE.get(
                concept_statement.get(
                    dl.served_concept(c.data_point, set(concept_ids)), ""
                ),
                "",
            ),
        )
        if q:
            reject(q)
            continue
        if c in refuted:
            e = refuted[c][0][0]
            stats["refused_false_reasons"] += 1
            reject(
                f"false reason refused: the cited filing's own column holds {e['tag']}={e['value']}"
                + (" (member rows)" if e["member"] else "")
                + f" ({c.decision}); the cell stays open"
            )
            continue
        if any(member_facts.is_member_part(t) for _, _, t in c.parts):
            c, why = resolve_member_claim(c, cid, member_rows)
            if why:
                reject(f"member part: {why}")
                continue
        if check_values and c.decision == "component_sum" and c.value:
            if (
                c.node_values
                and len(c.node_values) == len(c.parts)
                and all(c.node_values)
            ):
                opts = [{Decimal(v)} for v in c.node_values]
            else:
                opts = [
                    fixed_option(c, tag, facts.get((cid, tag, c.period_end), set()))
                    for _, _, tag in c.parts
                ]
            try:
                sg, why = solve_signs(c, opts)
            except (ArithmeticError, ValueError) as exc:
                sg, why = None, f"bad value: {exc}"
            if sg is None:
                reject(f"component sum not verified: {why}")
                continue
            c = replace(
                c, parts=tuple((sg[i], t, g) for i, (_, t, g) in enumerate(c.parts))
            )
        name = dl.served_concept(c.data_point, set(concept_ids))
        if name not in concept_ids:
            reject("no canonical concept of that name")
            continue
        if c.decision == "component_sum" and instant_sum_refused_for(
            c, name, concept_statement[name]
        ):
            reject("instant component sum refused (only total_debt)")
            continue
        try:
            rows = [
                normalize(t, {}, concept_ids, RULE_ID, [])
                for t in build_rows(
                    c, a, b, cid, cik, name, concept_statement, tax_of[cid]
                )
            ]
        except (ValueError, TypeError, KeyError) as exc:
            reject(f"invalid row: {exc}")
            continue
        stats["decisions"][c.decision] += 1
        by_company.setdefault(cid, (cik, []))[1].append((c, a, b, rows))
    withdraw: dict[int, set[tuple[int, date]]] = defaultdict(set)
    for nl_cik, ticker, dp, pe in no_line:
        cid = by_cik.get(nl_cik) if nl_cik else None
        if cid is None:
            hits = by_ticker.get(ticker, set())
            if len(hits) != 1:
                continue
            ((cid, nl_cik),) = hits
        k = concept_ids.get(dl.served_concept(dp, set(concept_ids)))
        if k is None or (company_ids is not None and cid not in company_ids):
            continue
        withdraw[cid].add((k, pe))
        by_company.setdefault(
            cid, (nl_cik or "", [])
        )  # a company may have no claim at all
    with conn.cursor() as cur:
        cur.execute(
            "select * from analytics.company_tag_map where company_id = any(%s)",
            (sorted(by_company),),
        )
        cols = [x.name for x in cur.description]
        existing: dict[int, list[dict]] = defaultdict(list)
        for row in cur.fetchall():
            rec = dict(zip(cols, row))
            existing[rec["company_id"]].append(rec)
    writes = []
    for cid, (cik, cs) in sorted(by_company.items()):
        plan = plan_company(existing[cid], cs, names_by_id, withdraw.get(cid, set()))
        if not cs and not plan.withdrawn:
            continue
        errors = check_overlaps(plan.merged)
        if errors:
            stats["blocked"][cik] = "; ".join(errors[:3])
            continue
        stats["conflicts"] += plan.conflicts
        stats["exceptions"] += plan.exceptions
        before = [r for r in existing[cid] if r["rule_id"] == RULE_ID]
        stats["companies"][cik] = {
            "company_id": cid,
            "cells": len(cs),
            "inserted": len([r for r in plan.inserts if r.get("rule_id") == RULE_ID]),
            "previously_structural": len(plan.own_delete),
            "withdrawn_no_line": len(plan.withdrawn),
            "library_clipped": len(
                [u for u in plan.updates if u[0] not in plan.withdrawn]
            ),
            "library_deleted": len(plan.deletes),
            "agree": plan.agree,
            "value_cells": plan.value_cells,
            "reason_cells": plan.reason_cells,
            "dropped": plan.dropped,
            "conflicts": len(plan.conflicts),
            "exceptions": len(plan.exceptions),
            "unchanged_structural": len(before) - len(plan.own_delete),
        }
        writes.append((cid, plan))
    stats["decisions"] = dict(stats["decisions"])
    if not apply:
        return stats
    for cid, plan in writes:
        with conn.transaction():
            doomed = plan.own_delete + plan.deletes
            if doomed:
                conn.execute(
                    "delete from analytics.company_tag_map where id = any(%s)",
                    (doomed,),
                )
            with conn.cursor() as cur:
                if plan.updates:
                    cur.executemany(
                        "update analytics.company_tag_map set era_from = %s, era_to = %s where id = %s",
                        [(a, b, rid) for rid, a, b in plan.updates],
                    )
                cur.executemany(INSERT, plan.inserts)
    stats["applied"] = True
    return stats


def spans_of(rows: list[dict]) -> list[tuple[Any, date, date]]:
    """(concept key, era_from, era_to) of structural rows: the cells docmap-load must not overwrite."""
    return sorted(
        {
            (_key(r), r["era_from"], r["era_to"] or date.max)
            for r in rows
            if r["rule_id"] == RULE_ID and _key(r) is not None
        },
        key=repr,
    )
