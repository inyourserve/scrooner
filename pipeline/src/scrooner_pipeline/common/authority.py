"""Which copy of a fact may be the authoritative one: the face-column eligibility rule (Dhairya 2026-11-13,
tagmap-authority v2). ONE definition; the normalizer (conflict_latest_filed) and the proof (R13) both import it.

Why: a filing carries a period as a copy for many reasons. HD Goodwill at 2015-02-01 is 1,353M in seven filings
(FY2014 10-K, 10-Qs, FY2015 and FY2017 10-Ks); the FY2018 10-K printed 2,102M for that date from a note rollforward
context and won as "latest filed". A filing speaks for a period only when it PRINTS that period as a face column,
which its own period_of_report bounds:

  instant   10-K / 10-Q (and amendments): period_of_report - end_date <= 400 days (current and prior year-end)
  duration  10-K family: <= 2 years + 10 days (the income statement and cash flow print three fiscal years)
            10-Q family: <= 400 days
  The original filing (period_of_report within 10 days of the end date) is always eligible, so every period keeps
  an eligible copy. An amendment takes the same windows on its own period_of_report. Forms that are not periodic
  reports are never eligible. An unknown period_of_report cannot be judged and is treated as eligible (no evidence
  it is a far-later filing); the form test still applies.

Eligible copies compete (latest filed wins, ties to the lower accession); an ineligible copy is history only.

Statement coherence (Dhairya 2026-11-13, tag expert identity triage: 257 real breaks, mostly vintage mixes; JPM total
assets came from a summary table of the next year's 10-Q):
  1. A copy is face-eligible only if that filing's FACE statement prints that tag for that column (fsn.line of
     BS/IS/CF/CI/EQ plus a non-dimensional fsn.value in the column), not a summary table or a note: FaceIndex.eligible.
     Exception: tags the map claims as NOTE (stmt NOTE/UN, reason_class component_in_note) follow their own note rule.
     A filing the FSN store does not hold (no face line) cannot be judged and keeps the window rule above only.
  2. For one company, statement and period, every served member comes from ONE filing: the latest face-eligible filing
     that prints the column (FaceIndex.statement_filing / statement_filing()). The mapper's selection, tagmap-authority
     v2 (core.fact is_authoritative) and the proof's authority all call it. A member the statement filing does not
     print keeps its own latest eligible copy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, TypeVar

from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.common.periodic_forms import (
    ANNUAL_FORMS_ALL,
    PERIODIC_FORMS_ALL,
)

K = TypeVar("K", int, str)

ORIGINAL_WINDOW_DAYS = 10
INSTANT_WINDOW_DAYS = 400
QUARTERLY_DURATION_WINDOW_DAYS = 400
ANNUAL_DURATION_WINDOW_DAYS = 2 * 365 + 10


def face_column_eligible(
    form: str,
    period_of_report: date | None,
    end_date: date,
    period_type: str,
) -> bool:
    """True when `form`'s filing (period_of_report) prints the period ending end_date as a face column."""
    if form not in PERIODIC_FORMS_ALL:
        return False
    if period_of_report is None:
        return True
    days = (period_of_report - end_date).days
    if days <= ORIGINAL_WINDOW_DAYS:
        return True
    if period_type == "instant":
        return days <= INSTANT_WINDOW_DAYS
    if form in ANNUAL_FORMS_ALL:
        return days <= ANNUAL_DURATION_WINDOW_DAYS
    return days <= QUARTERLY_DURATION_WINDOW_DAYS


# X233 (Dhairya 2026-12-26, final): every amendment (10-K/A, 10-Q/A), restated or not, takes its ORIGINAL filing's
# place in the order. Within that place it beats its own original (a later amendment an earlier one), so a correction no
# later report re-prints still serves; any later filing beats both. A place is the filing date; the acceptance time only
# breaks a tie of equal filing dates.
CUTOFF = time(17, 30)  # EDGAR's: a filing date without its acceptance time stands here


def original_form(form: str | None) -> str | None:
    """'10-K/A' -> '10-K'; None for a filing that is no amendment."""
    return form[:-2] if form and form.endswith("/A") else None


def stamp(order: Any) -> tuple[date, datetime]:
    """(filing date, acceptance time) of an order key: that pair, a (filing date, accepted epoch) pair of FaceIndex, a
    SQL order array, a datetime, or a filing date alone. The acceptance only breaks a tie of equal filing dates."""
    if isinstance(order, datetime):
        at = order.replace(tzinfo=None)
        return at.date(), at
    if isinstance(order, date):
        return order, datetime.combine(order, CUTOFF)
    filed, accepted = order
    if isinstance(filed, datetime):  # SQL order_sql array
        return filed.date(), accepted
    if not isinstance(accepted, datetime):
        accepted = (
            datetime.fromtimestamp(accepted, timezone.utc).replace(tzinfo=None)
            if accepted
            else datetime.combine(filed, CUTOFF)
        )
    return filed if filed != date.min else accepted.date(), accepted


def order_sql(alias: str) -> str:
    """stamp as SQL for a fsn.filing row: a comparable array [filing date, acceptance time]."""
    return (
        f"array[coalesce({alias}.filed, {alias}.accepted::date)::timestamp, "
        f"{alias}.accepted at time zone 'UTC']"
    )


class Place(tuple):
    """(the stamp whose place is taken, the filing's own stamp)."""


def as_place(order: Any) -> Place:
    if isinstance(order, Place):
        return order
    at = stamp(order)
    return Place((at, at))


@dataclass(frozen=True)
class Figure:
    """What one filing prints for one cell: (element or "" when unknown, value, decimals) per part, whether its column
    is labelled restated, and every figure of its face column."""

    values: tuple[tuple[str, Decimal, int | None], ...]
    labelled: bool = False
    others: frozenset[Decimal] = frozenset()


def filing_places(
    filings: dict[K, tuple[str | None, date | None, Any]],
    figures: dict[K, Figure | None] | None = None,
) -> dict[K, Place]:
    """key -> Place (place in the order, own stamp), from key -> (form, period_of_report, own order). The place of an
    amendment is that of its original: the earliest filing of the base form with the same period of report; none: its
    own. `figures` moves nothing."""

    def group(form: str | None, por: date | None) -> tuple:
        # fsn.filing.period is rounded to a month end, core.filing.period_of_report is exact: one key for both
        near = por + timedelta(days=15) if por else None
        return (original_form(form) or form, (near.year, near.month) if near else None)

    own = {k: stamp(o) for k, (_f, _p, o) in filings.items() if o is not None}
    originals: dict[tuple, tuple] = {}
    for key, at in own.items():
        form, por, _o = filings[key]
        if original_form(form) is None:
            g = group(form, por)
            originals[g] = min(at, originals.get(g, at))
    out = {}
    for key, at in own.items():
        form, por, _o = filings[key]
        place = (
            at if original_form(form) is None else originals.get(group(form, por), at)
        )
        out[key] = Place((place, at))
    return out


def place_sql(alias: str, tag_ids: str, ddate: str, qtrs: str, dim: str = "0") -> str:
    """The place filing_places gives a fsn.filing row, as SQL (the column arguments move nothing)."""
    return original_order_bound_sql(alias)


def original_order_bound_sql(alias: str) -> str:
    """An amendment's original's stamp, any other row's own."""
    return (
        f"coalesce((select min({order_sql('o')}) from fsn.filing o where right({alias}.form, 2) = '/A' "
        f"and o.company_id = {alias}.company_id and o.form = left({alias}.form, -2) "
        f"and o.period = {alias}.period), {order_sql(alias)})"
    )


def place_row_sql(
    alias: str, tag_ids: str, ddate: str, qtrs: str, dim: str = "0"
) -> str:
    """The whole Place as a SQL row value, comparable with <, >."""
    own = order_sql(alias)
    return f"row(coalesce({place_sql(alias, tag_ids, ddate, qtrs, dim)}, {own}), {own})"


# X237 ruling (Dhairya 2026-12-26, decision 12 precision): a later print that differs only within its own rounding
# is the same value, not a restatement. A restatement or reclassification label on the later print's line always wins.
RESTATEMENT_LABEL = re.compile(r"(?i)restat|reclassif|recast|\brevised\b|as adjusted")
TITLE_LABEL = re.compile(r"(?i)restated")  # "CONSOLIDATED BALANCE SHEETS (As Restated)"
INF_DECIMALS = 32767


def rounding_tolerance(dcml: int | None, calc_children: int) -> Decimal | None:
    """How far a print at XBRL `decimals` may sit from the exact figure: half a unit; a total its own calc linkbase
    foots from n rounded lines 0.5 x (n + 1), at most 1.5 units. None (the rule does not apply): decimals absent, INF
    or nil. Never read from trailing zeros."""
    if dcml is None or not -INF_DECIMALS < dcml < INF_DECIMALS:
        return None
    half = Decimal("0.5")
    return min(half * (calc_children + 1), Decimal("1.5")) * Decimal(1).scaleb(-dcml)


def same_print(
    value: Decimal,
    later: Decimal,
    later_dcml: int | None,
    calc_children: int = 0,
    restated: bool = False,
) -> bool:
    """THE comparison: `later` is the same figure as `value` (equal, or apart only by the later print's own rounding
    with no restatement label). Selection, certification and the status view (same_print_sql) all use it."""
    if value == later:
        return True
    tol = rounding_tolerance(later_dcml, calc_children)
    return tol is not None and not restated and abs(value - later) <= tol


def same_print_sql(
    value: str, later: str, dcml: str, calc_children: str = "0", restated: str = "false"
) -> str:
    """same_print as a SQL condition over the named expressions (generated from the same constants)."""
    return (
        f"({value} = {later} or coalesce(not ({restated}) and {dcml} > {-INF_DECIMALS} and {dcml} < {INF_DECIMALS} "
        f"and abs({value} - {later}) <= least(0.5 * (coalesce({calc_children}, 0) + 1), 1.5) "
        f"* power(10::numeric, -{dcml}), false))"
    )


def calc_children_sql(filing_id: str, tag_match: str) -> str:
    """The number of calc children a filing's calc linkbase gives a tag (the most of any one role)."""
    return (
        f"(select max(n) from (select count(*) n from (select * from fsn.calc_arc x where x.filing_id = {filing_id} "
        f"offset 0) ca where ca.parent_tag_id {tag_match} group by ca.parent_tag_id, ca.grp) per_role)"
    )


def restated_label_sql(filing_id: str, tag_match: str) -> str:
    """True when a face line of the tag in the filing carries a restatement or reclassification label, or its
    statement's title says restated."""
    pattern = RESTATEMENT_LABEL.pattern.removeprefix("(?i)").replace("\\b", "\\y")
    return (
        # the filing's lines first (offset 0): reading fsn.line by tag instead took RESTATE_PRINTS_SQL past 30s
        f"exists (select 1 from (select * from fsn.line x where x.filing_id = {filing_id} offset 0) rl "
        f"left join fsn.report rr on rr.filing_id = rl.filing_id "
        f"and rr.report = rl.report where rl.tag_id {tag_match} "
        f"and (rl.plabel ~* '{pattern}' or rr.shortname ~* '{TITLE_LABEL.pattern.removeprefix('(?i)')}'))"
    )


def face_value_dim_sql(alias: str) -> str:
    """True when the fsn.value row `alias` is its face line's figure: undimensioned, or, when the filing prints no
    undimensioned figure for the column, one carrying a FACE_LINE_MEMBERS member on an element with a face line."""
    members = ", ".join(f"'{m}'" for m in FACE_LINE_MEMBERS)
    stmts = ", ".join(f"'{s}'" for s in FACE_STMTS)
    same = " and ".join(
        f"u.{c} = {alias}.{c}" for c in ("filing_id", "tag_id", "ddate", "qtrs")
    )
    return (
        f"({alias}.dim_id = 0 or ({alias}.iprx = 0 and exists (select 1 from fsn.dim dm where dm.id = {alias}.dim_id "
        f"and dm.segments in ({members})) "
        f"and exists (select 1 from (select * from fsn.line x where x.filing_id = {alias}.filing_id offset 0) fl "
        f"where fl.tag_id = {alias}.tag_id and fl.stmt in ({stmts})) "
        f"and not exists (select 1 from fsn.value u where {same} and u.dim_id = 0 and u.iprx = 0 "
        "and coalesce(u.coreg, '') = '' and u.value is not null)))"
    )


# The totals that show which columns a filing's balance sheet presents (the status view's anchor, display_cert).
BALANCE_ANCHORS = ("Assets", "LiabilitiesAndStockholdersEquity")


def line_label(label: str | None) -> str:
    """A face label for comparing one line across filings: no footnote marks, parentheticals, punctuation or case."""
    return " ".join(
        re.findall(r"[a-z]+", re.sub(r"\([^)]*\)", " ", (label or "").lower()))
    )


def precise_print(prints: list[tuple[Decimal, int | None, int, bool]]) -> int:
    """Index of the print to serve among one line's prints of one column, latest first, each (value, decimals, calc
    children, restatement label). The latest wins unless an earlier, finer print differs from it only by the later
    print's rounding (XXI total liabilities: 486,809 thousands re-prints the 10-K's 486,808,272). The walk stops at the
    first real difference, so no restated or reclassified value (VNME current liabilities) is ever jumped."""
    cur = 0
    for i in range(1, len(prints)):
        value, dcml, children, restated = prints[cur]
        old, old_dcml = prints[i][0], prints[i][1]
        if old == value:
            continue
        if not same_print(old, value, dcml, children, restated):
            break
        if old_dcml is not None and dcml is not None and old_dcml > dcml:
            cur = i
    return cur


# F2 (Dhairya 2026-12-26): a print that fails its own statement's arithmetic or contradicts the same filing holds as
# amendment_does_not_tie and the earlier value stays. Each check also needs another filing's print of the column that
# disagrees, so a filer's consistent presentation is never refused.
DOES_NOT_TIE = "amendment_does_not_tie"
NEVER = (
    date.min,
    datetime.min,
)  # the place of a print that does not tie: behind every other
SCALE_BAND = Decimal(
    10
)  # EPS against the same filing's annual share count: 100x and 1000x scale slips, nothing near
PROFIT_TAGS = ("NetIncomeLoss", "ProfitLoss")
# The one member a face line may carry and still be that line: the part that is not with a related party.
NONRELATED = "RelatedPartyTransactionsByRelatedParty=NonrelatedParty;"
EQUITY_SHARES = "EquityComponents=CommonStock;"
# the one list of members a face line may carry alone and still be that line (FaceIndex and face_value_dim_sql)
FACE_LINE_MEMBERS = (NONRELATED,)
# A held print is one analytics.cell_evidence row (0100): the decision is made here once and written; the status view
# (0156) only reads it. Active = this rule id and not superseded.
HOLD_RULE_ID = f"selector.{DOES_NOT_TIE}@1"
HOLD_CLEARED_RULE_ID = "selector.amendment_tie_cleared@1"


def held_print_sql(
    company: str, data_point: str, grain: str, period_end: str, accession: str
) -> str:
    """True when the filing's print of the cell is held (the arguments are SQL expressions)."""
    return (
        f"exists (select 1 from analytics.cell_evidence h where h.company_id = {company} "
        f"and h.data_point_name = {data_point} and h.period_grain = {grain} and h.period_end = {period_end} "
        f"and h.accession = {accession} and h.rule_id = '{HOLD_RULE_ID}' and h.superseded_by is null)"
    )


def order_key(order: Any) -> tuple:
    """An acceptance time, filing date or Place as a sort key; None (unknown) sorts first."""
    return (False,) if order is None else (True, as_place(order))


def latest_complete_filing(
    prints_by_part: list[dict[K, date | None]], prefer: K | None = None
) -> K | None:
    """The filing a component sum (SG&A = S&M + G&A, opex = R&D + ...) is read from: among the filings that print
    EVERY part, the latest filed, ties to the higher key. ONE definition: the mapper (_one_filing_parts, keys are
    filing ids) and the proof (shown.py, keys are accessions) both call it, so what is shown and what the proof
    treats as authoritative cannot drift. Each element maps filing key -> filing date (None sorts first); the caller
    passes only face-column-eligible prints (face_column_eligible). None when no filing prints every part."""
    if not prints_by_part:
        return None
    common = set.intersection(*(set(p) for p in prints_by_part))
    if not common:
        return None
    if prefer is not None and prefer in common:
        return prefer  # the statement filing (FaceIndex.statement_filing) when it prints every part
    # a figure is changed when any part is: the latest place among the parts
    return max(common, key=lambda k: (max(order_key(p[k]) for p in prints_by_part), k))


def latest_eligible(filed_by_key: dict[K, date | None]) -> K | None:
    """The authoritative copy among face-column-eligible copies of one cell: the latest filed, ties to the lower key
    (the normalizer's conflict_latest_filed rule). ONE definition: the proof (shown.py) picks the cell's authoritative
    filing with it instead of reading per-tag is_authoritative flags, which say nothing across tags (JNJ cash 2022:
    the restricted-cash tag's FY2022 copy was authoritative for ITS tag and was taken for the cell's authority).
    Each element maps filing key -> filing date (None sorts first); the caller passes only eligible copies."""
    if not filed_by_key:
        return None
    best = max(order_key(d) for d in filed_by_key.values())
    return min(k for k, d in filed_by_key.items() if order_key(d) == best)


# statements whose lines are the face of a filing; the comprehensive-income statement folds into IS (a combined
# statement of operations and comprehensive income is filed as either)
FACE_STMTS = ("BS", "IS", "CF", "CI", "EQ")
_STMT_FOLD = {"CI": "IS"}
NOTE_STMTS = (
    "NOTE",
    "UN",
    "CP",
)  # UN/CP = note only, no face (Claim docstring); NOTE kept for the ruling wording


def column_matches(
    ddate: date, qtrs: int, start: date | None, end: date, period_type: str
) -> bool:
    """An FSN value column (ddate rounded to a month end, qtrs) stands for the core period (start, end, type)."""
    if not fsn_end_matches(ddate, end):
        return False
    if period_type == "instant":
        return qtrs == 0
    if qtrs <= 0 or start is None:
        return False
    return qtrs * 91 - 20 <= (end - start).days <= qtrs * 91 + 20


@dataclass
class FaceIndex:
    """What each filing of ONE company prints on its face statements (fsn.line + fsn.value), read once per company.
    filings: accession -> (form, period_of_report, order key (filed, accepted epoch)); only filings with a face line.
    prints: (accession, tag) -> [(stmt, ddate, qtrs)] of the non-dimensional values on those lines.
    note_tags: tags the map claims as NOTE (exempt from the face check)."""

    filings: dict[str, tuple[str, date | None, tuple[date, float]]] = field(
        default_factory=dict
    )
    prints: dict[tuple[str, str], list[tuple[str, date, int]]] = field(
        default_factory=dict
    )
    note_tags: frozenset[str] = frozenset()
    # (accession, tag) -> (ddate, qtrs) -> (value, decimals, calc children, restatement label) of the face print
    values: dict[
        tuple[str, str], dict[tuple[date, int], tuple[Decimal, int | None, int, bool]]
    ] = field(default_factory=dict)
    _by_acc: dict[str, dict[str, dict]] | None = field(
        default=None, repr=False, compare=False
    )
    _columns: dict[str, dict[tuple[date, int], set[str]]] | None = field(
        default=None, repr=False, compare=False
    )
    # (accession, tag) -> the normalised labels of the tag's face lines (line_label)
    labels: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    # accession -> column date -> the equity statement's common-stock share balance (a dimensioned fact)
    equity_shares: dict[str, dict[date, Decimal]] = field(default_factory=dict)
    # (accession, total tag) -> calc role -> [(part tag, weight)], the filing's own calculation linkbase
    calc: dict[tuple[str, str], dict[int, list[tuple[str, Decimal]]]] = field(
        default_factory=dict
    )

    def columns_of(self, stmt: str) -> dict[tuple[date, int], set[str]]:
        """(ddate, qtrs) -> the accessions that print it on `stmt`. Built once, on first use, from the loaded prints:
        statement_filing walked every print of every filing on each call, 232 of one company's 500 s proof."""
        if self._columns is None:
            out: dict[str, dict[tuple[date, int], set[str]]] = {}
            for (acc, _tag), cols in self.prints.items():
                for s, d, q in cols:
                    out.setdefault(_STMT_FOLD.get(s, s), {}).setdefault(
                        (d, q), set()
                    ).add(acc)
            self._columns = out
        return self._columns.get(stmt, {})

    def judged(self, accession: str) -> bool:
        return accession in self.filings

    def prints_column(
        self,
        accession: str,
        tag: str,
        start: date | None,
        end: date,
        period_type: str,
    ) -> bool:
        return any(
            column_matches(d, q, start, end, period_type)
            for _s, d, q in self.prints.get((accession, tag), ())
        )

    def printed_ok(
        self,
        accession: str,
        tag: str,
        start: date | None,
        end: date,
        period_type: str,
    ) -> bool:
        """The face-print half of eligible() alone: True when the filing is not judged (not in the FSN store) or
        the tag is note-claimed, else the filing's face statement prints the tag for the column."""
        if tag in self.note_tags or not self.judged(accession):
            return True
        return self.prints_column(accession, tag, start, end, period_type)

    def eligible(
        self,
        form: str,
        period_of_report: date | None,
        accession: str,
        tag: str,
        start: date | None,
        end: date,
        period_type: str,
    ) -> bool:
        """face_column_eligible AND the filing's face statement prints the tag for the column (rule 1)."""
        if not face_column_eligible(form, period_of_report, end, period_type):
            return False
        return self.printed_ok(accession, tag, start, end, period_type)

    def stmt_of(
        self, accession: str, tag: str, end: date, period_type: str, start=None
    ) -> str | None:
        """The statement (BS/IS/CF) a tag's column is printed on in that filing (BS, IS, CF in that order)."""
        got = {
            _STMT_FOLD.get(s, s)
            for s, d, q in self.prints.get((accession, tag), ())
            if column_matches(d, q, start, end, period_type)
        }
        return next((s for s in ("BS", "IS", "CF", "EQ") if s in got), None)

    def statement_filing(
        self,
        stmt: str,
        start: date | None,
        end: date,
        period_type: str,
        tags: list[str] | None = None,
    ) -> str | None:
        """THE filing every member of `stmt` is served from for the column: the latest face-eligible filing whose
        face statement `stmt` prints it (latest filed, then accepted; ties to the lower accession). None when no
        judged filing prints the column (the caller keeps per-tag selection). `tags`: the elements of the cell served,
        whose figures decide an amendment's place; none given: the whole statement column."""
        metas = self._column_filings(stmt, start, end, period_type)
        return _latest_accession(metas, self.places(tags, start, end, period_type))

    def rounding_kept(
        self, tag: str, start: date | None, end: date, period_type: str
    ) -> tuple[frozenset[str], str] | None:
        """(the later filings that only re-round, the filing whose print is served) for `tag` in the column; None when
        the latest face print is served as it stands (precise_print)."""
        found = []
        for (acc, t), _cols in self.values.items():
            if t != tag or (meta := self.filings.get(acc)) is None:
                continue
            if not face_column_eligible(meta[0], meta[1], end, period_type):
                continue
            print_ = self._column_print(acc, t, start, end, period_type)
            if print_ is not None:
                found.append((acc, print_))
        places = self.places([tag], start, end, period_type)
        found.sort(key=lambda x: (places[x[0]], _neg(x[0])), reverse=True)
        keep = precise_print([p for _a, p in found])
        if not keep:
            return None
        value = found[keep][1][0]
        return frozenset(a for a, p in found[:keep] if p[0] != value), found[keep][0]

    def _values_of(self, accession: str) -> dict[str, dict]:
        if self._by_acc is None:
            out: dict[str, dict[str, dict]] = {}
            for (acc, tag), cols in self.values.items():
                out.setdefault(acc, {})[tag] = cols
            self._by_acc = out
        return self._by_acc.get(accession, {})

    def figure(
        self,
        accession: str,
        tags: list[str] | None,
        start: date | None,
        end: date,
        period_type: str,
    ) -> Figure | None:
        """The filing's face figure of `tags` for the column (tags None, or none of them printed: None / see places)."""
        column = {
            tag: print_
            for tag in self._values_of(accession)
            if (print_ := self._column_print(accession, tag, start, end, period_type))
        }
        mine = column if tags is None else {t: column[t] for t in tags if t in column}
        if not mine:
            return None
        return Figure(
            tuple((t, p[0], p[1]) for t, p in sorted(mine.items())),
            any(p[3] for p in mine.values()),
            frozenset(p[0] for p in column.values()),
        )

    def places(
        self,
        tags: list[str] | None,
        start: date | None,
        end: date,
        period_type: str,
        given: dict[str, tuple] | None = None,
    ) -> dict[str, Place]:
        """accession -> Place for the cell's column (filing_places). `given`: accession -> (form, period_of_report,
        order, value) of the copies a caller holds; their figure is read from the face when this index has it, else it
        is the value given, and the originals to compare with come from the index."""
        filings: dict[str, tuple[str | None, date | None, Any]] = dict(self.filings)
        for acc, (form, por, order, _value) in (given or {}).items():
            filings.setdefault(acc, (form, por, order))
        out = filing_places(filings)
        for acc in self.does_not_tie(tags, start, end, period_type, out):
            out[acc] = Place((NEVER, out[acc][1]))
        return out

    def does_not_tie(
        self,
        tags: list[str] | None,
        start: date | None,
        end: date,
        period_type: str,
        accessions: Any = None,
    ) -> dict[str, str]:
        """accession -> why its print of the column does not tie (DOES_NOT_TIE). Empty when every print fails: there is
        no earlier value to stay."""
        if not tags or len(tags) != 1:
            return {}
        tag = tags[0]
        prints = {
            acc: hit
            for acc in (self.filings if accessions is None else accessions)
            if (hit := self._column_value(acc, tag, start, end, period_type))
        }
        out = {}
        for acc, (ddate, qtrs, value) in prints.items():
            others = {v for a, (_d, _q, v) in prints.items() if a != acc}
            if not others - {value}:
                continue
            why = self._contradiction(acc, tag, ddate, qtrs, value, others)
            if why:
                out[acc] = why
        return {} if len(out) == len(prints) else out

    def held_prints(
        self, tags: set[str], periods: dict[Any, tuple]
    ) -> list[tuple[str, Any, str, str]]:
        """(tag, period key, accession, why) of every print of `tags` that does not tie, over `periods` (key ->
        (start, end, period type))."""
        columns: dict[str, dict[tuple[date, int], dict[str, Decimal]]] = {}
        for (acc, tag), cols in self.values.items():
            if tag in tags:
                for column, print_ in cols.items():
                    columns.setdefault(tag, {}).setdefault(column, {})[acc] = print_[0]
        out: list[tuple[str, Any, str, str]] = []
        for tag, by_column in columns.items():
            for (ddate, qtrs), prints in by_column.items():
                if len(set(prints.values())) < 2:
                    continue
                for key, (start, end, ptype) in periods.items():
                    if column_matches(ddate, qtrs, start, end, ptype):
                        held = self.does_not_tie([tag], start, end, ptype)
                        out.extend((tag, key, a, why) for a, why in held.items())
        return out

    def _column_value(self, accession, tag, start, end, period_type):
        for (d, q), print_ in self.values.get((accession, tag), {}).items():
            if column_matches(d, q, start, end, period_type):
                return d, q, print_[0]
        return None

    def _contradiction(self, acc, tag, ddate, qtrs, value, others) -> str | None:
        columns = self.values.get((acc, tag), {})
        if not self._foots(acc, tag, ddate, qtrs):
            return "the column does not foot: the total differs from the parts the filing's calc linkbase gives it"
        if self._tag_moved(acc, tag, ddate, qtrs, others):
            return "the tag sits on another line here; the line it named still prints the earlier figure"
        if tag.startswith("EarningsPerShare") and value:
            profit = next(
                (p for t in PROFIT_TAGS if (p := self.values.get((acc, t)))), {}
            )
            mine = profit.get((ddate, qtrs))
            years = sorted(
                abs(profit[c][0] / v[0])
                for c, v in columns.items()
                if c[1] == 4 and c != (ddate, qtrs) and v[0] and c in profit
            )
            if mine and mine[0] and years:
                ratio = abs(mine[0] / value) / years[len(years) // 2]
                if not 1 / SCALE_BAND < ratio < SCALE_BAND:
                    return "net income over EPS is off the filing's annual share count"
        if tag == "CommonStockSharesOutstanding":
            equity = self.equity_shares.get(acc, {}).get(ddate)
            if equity is not None and equity != value and equity in others:
                return "the filing's equity statement prints another share balance"
        if tag == "CommonStockSharesIssued":
            # another filing prints the outstanding count under this element: the issued count is not it
            held = self.values.get((acc, "CommonStockSharesOutstanding"), {})
            treasury = self.values.get((acc, "TreasuryStockShares")) or self.values.get(
                (acc, "TreasuryStockCommonShares"), {}
            )
            column = (ddate, qtrs)
            outstanding = (
                held[column][0]
                if column in held
                else value - treasury[column][0]
                if column in treasury
                else value
            )
            if outstanding != value and outstanding in others:
                return (
                    "the filing prints this as issued, more than the shares outstanding"
                )
        # one non-round flow figure under two periods is a mis-dated copy
        if (
            qtrs
            and value % 1000
            and any(
                q == qtrs and d != ddate and v[0] == value
                for (d, q), v in columns.items()
            )
        ):
            return "the filing prints the same figure for another period"
        return None

    def order_of(self) -> dict[str, tuple[str, date | None, tuple[date, datetime]]]:
        """accession -> (form, period_of_report, stamp): the originals a caller's own copies need."""
        return {
            a: (f, por, stamp(order)) for a, (f, por, order) in self.filings.items()
        }

    def precise_filing(
        self,
        tags: list[str],
        accession: str,
        start: date | None,
        end: date,
        period_type: str,
    ) -> str | None:
        """The one filing a figure read from `accession` as `tags` (one line, or the parts of a sum) is served from
        when `accession` only re-rounds it: every part's print there is the same_print of an earlier, finer one, all in
        that same filing. None: `accession` stands."""
        kept = [self.rounding_kept(t, start, end, period_type) for t in tags]
        targets = {k[1] for k in kept if k and accession in k[0]}
        if len(targets) != 1:
            return None
        target = targets.pop()
        for t in tags:
            here = self._column_print(accession, t, start, end, period_type)
            there = self._column_print(target, t, start, end, period_type)
            if here is None or there is None or not same_print(there[0], *here):
                return None
        return target

    def _column_print(self, accession, tag, start, end, period_type):
        for (d, q), print_ in self.values.get((accession, tag), {}).items():
            if column_matches(d, q, start, end, period_type):
                return None if self._off_balance_sheet(accession, tag, d, q) else print_
        return None

    def _balance_columns(self, accession: str) -> set[date]:
        """The instants the filing's balance sheet presents (empty: unknown, no anchor total is indexed)."""
        return {
            d
            for tag in BALANCE_ANCHORS
            for (d, q) in self.values.get((accession, tag), {})
            if q == 0
        }

    def _off_balance_sheet(
        self, accession: str, tag: str, ddate: date, qtrs: int
    ) -> bool:
        """A balance-sheet line's figure at an instant the filing's balance sheet does not present (a cash-flow
        reconciliation table, an equity-statement or note balance): another line, never a print of the face line
        (Dhairya 2026-12-26, X259; Trulieve cash 2021-12-31)."""
        if qtrs != 0 or not any(
            stmt == "BS" for stmt, _d, _q in self.prints.get((accession, tag), ())
        ):
            return False
        presented = self._balance_columns(accession)
        return bool(presented) and ddate not in presented

    def _tag_moved(
        self, acc: str, tag: str, ddate: date, qtrs: int, others: set
    ) -> bool:
        """Decision 12 is about the same LINE, not the same element (X259; IEH other income): here the tag's label is
        none of those the other filings give it, and another element of this filing carries one of those labels with a
        figure another filing prints for the tag."""
        mine = self.labels.get((acc, tag), set())
        known = set().union(
            *(
                labels
                for (a, t), labels in self.labels.items()
                if t == tag
                and a != acc
                and (ddate, qtrs) in self.values.get((a, t), {})
            )
        )
        if not mine or not known or mine & known:
            return False
        return any(
            t != tag
            and self.labels.get((acc, t), set()) & known
            and cols.get((ddate, qtrs), (None,))[0] in others
            for t, cols in self._values_of(acc).items()
        )

    def _foots(self, acc: str, tag: str, ddate: date, qtrs: int) -> bool:
        """False when the statement's own roll-up of the total sums to another figure: the calc role with the most parts
        that are face lines (a note or revision table gives the total fewer). A part the column leaves blank counts as
        zero when that foots; otherwise nothing is judged."""
        total = self.values[(acc, tag)][(ddate, qtrs)]
        roles = [
            parts
            for parts in self.calc.get((acc, tag), {}).values()
            if len(parts) > 1 and all(self.prints.get((acc, t)) for t, _w in parts)
        ]
        widest = max((len(parts) for parts in roles), default=0)
        failed = False
        for parts in (p for p in roles if len(p) == widest):
            prints = [
                (self.values.get((acc, t), {}).get((ddate, qtrs)), w) for t, w in parts
            ]
            known = [(p, w) for p, w in prints if p is not None]
            coarsest = min(
                (p[1] for p in (total, *(p for p, _w in known)) if p[1] is not None),
                default=None,
            )
            gap = abs(total[0] - sum(w * p[0] for p, w in known))
            if gap <= (rounding_tolerance(coarsest, len(parts)) or 0):
                return True
            failed = failed or len(known) == len(prints)
        return not failed

    def amendment_superseded(
        self,
        stmt: str,
        start: date | None,
        end: date,
        period_type: str,
        tags: list[str] | None = None,
    ) -> bool:
        """X233 changed the choice for this column: the latest print is an amendment that does not stand."""
        metas = self._column_filings(stmt, start, end, period_type)
        own = _latest_accession(metas, {a: as_place(m[2]) for a, m in metas.items()})
        return own != self.statement_filing(stmt, start, end, period_type, tags)

    def _column_filings(
        self, stmt: str, start: date | None, end: date, period_type: str
    ) -> dict[str, tuple]:
        """accession -> meta of the face-eligible filings whose face statement `stmt` prints the column."""
        accs: set[str] = set()
        for (d, q), printed in self.columns_of(stmt).items():
            if column_matches(d, q, start, end, period_type):
                accs |= printed
        if stmt == "BS" and period_type == "instant":
            accs = {
                a
                for a in accs
                if not (cols := self._balance_columns(a))
                or any(column_matches(d, 0, start, end, period_type) for d in cols)
            }
        return {
            acc: meta
            for acc in accs
            if (meta := self.filings.get(acc)) is not None
            and face_column_eligible(meta[0], meta[1], end, period_type)
        }


def _latest_accession(metas: dict[str, tuple], order: dict) -> str | None:
    """The last in order (Place: an amendment in its original's place; filing date, then acceptance); ties to the lower accession."""
    if not metas:
        return None
    return max(metas, key=lambda a: (order[a], _neg(a)))


def _neg(acc: str) -> tuple[int, ...]:
    """Sort key reversed so that max() prefers the lower accession."""
    return tuple(-ord(c) for c in acc)


def _face_rows(conn: Any, company_ids: list[int]) -> list[tuple]:
    """The face line/value rows of the companies, per company from the local cache (common/fsn_read_cache) while the
    company's fsn.filing source hashes are unchanged; the missing companies are read in ONE batched query."""
    from scrooner_pipeline.common import fsn_read_cache as rc

    company_ids = list(dict.fromkeys(company_ids))
    shas = rc.company_shas(conn, company_ids) if rc.enabled() else {}
    key_tail = "|".join(FACE_STMTS) + "|precision2"
    per: dict[int, list[tuple]] = {}
    miss: list[int] = []
    for cid in company_ids:
        got = rc.get("face", f"{cid}|{key_tail}", shas[cid]) if shas.get(cid) else None
        if got is None:
            miss.append(cid)
        else:
            per[cid] = got
    if miss:
        fetched: dict[int, list[tuple]] = {c: [] for c in miss}
        for row in conn.execute(
            """
            select f.company_id, f.accession, f.form, f.period, f.filed, f.accepted, t.tag, l.stmt,
                   v.ddate, v.qtrs, v.value, v.dcml,
                   coalesce(l.plabel, '') || coalesce((select ' ' || r.shortname from fsn.report r
                     where r.filing_id = f.id and r.report = l.report and r.shortname ~* 'restated' limit 1), ''),
                   (select max(n) from (select count(*) n from fsn.calc_arc a
                     where a.filing_id = f.id and a.parent_tag_id = l.tag_id group by a.grp) per_role)
            from fsn.filing f
            join fsn.line l on l.filing_id = f.id and l.stmt = any(%s)
            join fsn.tag t on t.id = l.tag_id
            left join fsn.value v on v.filing_id = f.id and v.tag_id = l.tag_id and v.dim_id = 0
                                  and v.coreg = '' and v.iprx = 0 and v.value is not null
            where f.company_id = any(%s)
            """,
            (list(FACE_STMTS), miss),
        ).fetchall():
            fetched[row[0]].append(row)
        for cid, rws in fetched.items():
            if shas.get(cid):
                rc.put("face", f"{cid}|{key_tail}", shas[cid], rws)
        per.update(fetched)
    return [r for cid in company_ids for r in per.get(cid, [])]


def _cached_rows(conn: Any, company_ids: list[int], kind: str, sql: str) -> list[tuple]:
    """Rows of `sql` (company_id first, one %s = the companies), cached per company like the face rows."""
    from scrooner_pipeline.common import fsn_read_cache as rc

    shas = rc.company_shas(conn, company_ids) if rc.enabled() else {}
    out: list[tuple] = []
    miss: list[int] = []
    for cid in company_ids:
        got = rc.get(kind, str(cid), shas[cid]) if shas.get(cid) else None
        if got is None:
            miss.append(cid)
        else:
            out.extend(got)
    if miss:
        rows = conn.execute(sql, (miss,)).fetchall()
        for cid in miss:
            if shas.get(cid):
                rc.put(kind, str(cid), shas[cid], [r for r in rows if r[0] == cid])
        out.extend(rows)
    return out


# the two single-member facts the face index reads (NONRELATED, EQUITY_SHARES). By filing (offset 0): reading fsn.value
# by company or tag runs past a minute
_MEMBER_SQL = f"""
    select o.company_id, o.accession, t.tag, v.ddate, v.qtrs, v.value, v.dcml, d.segments
    from (select * from fsn.filing x where x.company_id = any(%s) offset 0) o
    cross join lateral (select * from fsn.value y where y.filing_id = o.id offset 0) v
    join fsn.dim d on d.id = v.dim_id
                  and d.segments in ({", ".join(f"'{m}'" for m in (*FACE_LINE_MEMBERS, EQUITY_SHARES))})
    join fsn.tag t on t.id = v.tag_id
    where v.iprx = 0 and v.coreg = '' and v.value is not null
"""
_CALC_SQL = """
    select o.company_id, o.accession, a.grp, p.tag, c.tag, a.weight
    from (select * from fsn.filing x where x.company_id = any(%s) offset 0) o
    cross join lateral (select * from fsn.calc_arc y where y.filing_id = o.id offset 0) a
    join fsn.tag p on p.id = a.parent_tag_id
    join fsn.tag c on c.id = a.child_tag_id
"""


def load_face_indexes(conn: Any, company_ids: list[int]) -> dict[int, FaceIndex]:
    """company_id -> FaceIndex, two indexed reads (fsn.line/fsn.value of the companies; the map's NOTE claims).
    A company with no FSN filing has an empty index (nothing is judged)."""
    out: dict[int, FaceIndex] = {c: FaceIndex() for c in company_ids}
    if not company_ids:
        return out
    if conn.execute("select to_regclass('fsn.line')").fetchone()[0] is not None:
        rows = _face_rows(conn, company_ids)
        seen: set[tuple[int, str, str, str, date, int]] = set()
        lines: dict[tuple[int, str, str], set[str]] = {}
        for cid, acc, form, por, filed, accepted, tag, stmt, ddate, qtrs, *more in rows:
            ix = out[cid]
            lines.setdefault((cid, acc, tag), set()).add(stmt)
            ix.filings.setdefault(
                acc,
                (
                    form,
                    por,
                    (filed or date.min, accepted.timestamp() if accepted else 0.0),
                ),
            )
            if ddate is None:
                continue
            if more:
                value, dcml, plabel, children = more
                cols = ix.values.setdefault((acc, tag), {})
                seen_label = cols.get((ddate, qtrs), (0, 0, 0, False))[3]
                cols[(ddate, qtrs)] = (
                    value,
                    dcml,
                    int(children or 0),
                    seen_label or bool(RESTATEMENT_LABEL.search(plabel or "")),
                )
                if label := line_label(plabel):
                    ix.labels.setdefault((acc, tag), set()).add(label)
            k = (cid, acc, tag, stmt, ddate, qtrs)
            if k in seen:
                continue
            seen.add(k)
            ix.prints.setdefault((acc, tag), []).append((stmt, ddate, qtrs))
    if conn.execute("select to_regclass('fsn.dim')").fetchone()[0] is not None:
        for row in _cached_rows(conn, company_ids, "member", _MEMBER_SQL):
            cid, acc, tag, ddate, qtrs, value, dcml, segments = row
            ix = out[cid]
            if segments == EQUITY_SHARES:
                if tag == "SharesOutstanding" and qtrs == 0:
                    ix.equity_shares.setdefault(acc, {})[ddate] = value
                continue
            # a face line whose only figure for the column carries the non-related member: that is the line's print
            stmts = lines.get((cid, acc, tag))
            if stmts and (ddate, qtrs) not in ix.values.get((acc, tag), {}):
                ix.values.setdefault((acc, tag), {})[(ddate, qtrs)] = (
                    value,
                    dcml,
                    0,
                    False,
                )
                ix.prints.setdefault((acc, tag), []).extend(
                    (stmt, ddate, qtrs) for stmt in sorted(stmts)
                )
    if conn.execute("select to_regclass('fsn.calc_arc')").fetchone()[0] is not None:
        for cid, acc, grp, parent, child, weight in _cached_rows(
            conn, company_ids, "calc", _CALC_SQL
        ):
            roles = out[cid].calc.setdefault((acc, parent), {})
            roles.setdefault(grp, []).append((child, weight))
    if conn.execute("select to_regclass('analytics.company_tag_map')").fetchone()[0]:
        notes: dict[int, set[str]] = {}
        for cid, tag in conn.execute(
            """
            select company_id, tag from analytics.company_tag_map
            where company_id = any(%s) and tag is not null
              and (stmt = any(%s) or reason_class = 'component_in_note')
            """,
            (company_ids, list(NOTE_STMTS)),
        ).fetchall():
            notes.setdefault(cid, set()).add(tag)
        for cid, tags in notes.items():
            out[cid].note_tags = frozenset(tags)
    return out


ABSENT_ZERO_EVIDENCE = "absent_on_face_parent_ties"


def load_calc_ties(
    conn: Any, company_ids: list[int]
) -> dict[tuple[str, str], list[tuple[date, int, bool]]]:
    """(accession, calc parent local tag) -> [(ddate, qtrs, ok)] of the filing's own calculation checks
    (fsn.filing_check, check_id 'calc:<parent>:<grp>': parent = sum of its children as printed in the column).
    Empty before the FSN store exists."""
    out: dict[tuple[str, str], list[tuple[date, int, bool]]] = {}
    if (
        not company_ids
        or conn.execute("select to_regclass('fsn.filing_check')").fetchone()[0] is None
    ):
        return out
    for acc, ddate, qtrs, check_id, ok in conn.execute(
        """
        select f.accession, c.ddate, c.qtrs, c.check_id, c.ok
        from fsn.filing f join fsn.filing_check c on c.filing_id = f.id
        where f.company_id = any(%s) and c.check_id like 'calc:%%'
        """,
        (company_ids,),
    ).fetchall():
        ptag = check_id[len("calc:") :].rsplit(":", 1)[0]
        out.setdefault((acc, ptag.rsplit(":", 1)[-1]), []).append(
            (ddate, int(qtrs), bool(ok))
        )
    return out


def load_calc_parents(
    conn: Any, company_id: int, tags: list[str]
) -> dict[str, set[str]]:
    """local tag -> local calc parents the company's filings give it (fsn.calc_arc, any filing): where a part is absent
    from the period's filing, its calc parent is learnt from the filings that do print it. Empty before the FSN store."""
    out: dict[str, set[str]] = {}
    if (
        not tags
        or conn.execute("select to_regclass('fsn.calc_arc')").fetchone()[0] is None
    ):
        return out
    local = sorted({t.rsplit(":", 1)[-1] for t in tags})
    for child, parent in conn.execute(
        """
        select distinct ct.tag, pt.tag
        from fsn.calc_arc a
        join fsn.filing f on f.id = a.filing_id
        join fsn.tag ct on ct.id = a.child_tag_id
        join fsn.tag pt on pt.id = a.parent_tag_id
        where f.company_id = %s and substring(ct.tag from '[^:]*$') = any(%s)
        """,
        (company_id, local),
    ).fetchall():
        out.setdefault(child.rsplit(":", 1)[-1], set()).add(parent.rsplit(":", 1)[-1])
    return out


def absent_part_is_zero(
    face: FaceIndex,
    ties: dict[tuple[str, str], list[tuple[date, int, bool]]],
    accession: str | None,
    part_tag: str,
    cal_parents: Any,
    start: date | None,
    end: date,
    period_type: str,
) -> str | None:
    """Rule 1 (Dhairya 2026-11-14): a part of a component sum that is absent from the period's filing counts as 0 ONLY
    when (a) that filing is judged (its face statements are in the FSN store), its face omits the part's line in the
    cell's column, the part is not a note claim, and (b) the filing's own calc parent of the part (`cal_parents`, local
    tags from the map row's evidence) ties in that column: fsn.filing_check calc:<parent> ok, every such check ok. No
    parent to tie, or a failing tie: None (the part stays unknown). ONE definition for the mapper and the proof.
    Returns the evidence string (serve note / lineage) or None."""
    if accession is None or not face.judged(accession) or part_tag in face.note_tags:
        return None
    if face.prints_column(accession, part_tag, start, end, period_type):
        return None
    for parent in sorted({p for p in (cal_parents or ()) if p}):
        checks = [
            ok
            for d, q, ok in ties.get((accession, parent), ())
            if column_matches(d, q, start, end, period_type)
        ]
        if checks and all(checks):
            return (
                f"{ABSENT_ZERO_EVIDENCE}: {part_tag} absent from the face of {accession} in this column, "
                f"its calc parent {parent} ties without it; counted as 0"
            )
    return None


def statement_filing(
    conn: Any,
    company_id: int,
    stmt: str,
    start: date | None,
    end: date,
    period_type: str,
) -> str | None:
    """Accession of the filing a company's statement `stmt` ('BS'/'IS'/'CF') is served from for the period."""
    return load_face_indexes(conn, [company_id])[company_id].statement_filing(
        stmt, start, end, period_type
    )
