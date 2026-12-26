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


# X233 ruling as refined (Dhairya 2026-12-26, replaces "every amendment takes its original's place"): the order is per
# FIGURE. A figure an amendment (10-K/A, 10-Q/A) repeats unchanged keeps the place of the version that first printed it
# (the original filing: AIFC (ARCA) 10-Q/A for Q3 2017 repeats the Dec 2016 inventory the FY2017 10-K had recast); a
# changed figure counts at the amendment's own place (HP equity 2022-10-31, 10-K/A); a column labelled restated is
# never an unchanged repeat. "Unchanged" is against the version before it: the same element, or, when that version does
# not print the element, any figure of its column (LFT FY2015 investing cash flow moved between two elements). A place
# is the filing date; the acceptance time only breaks a tie of equal filing dates (LFT: two 10-K/As of 2018-11-13).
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


def repeats(prev: Figure, cur: Figure) -> bool:
    """`cur` is an unchanged repeat of `prev` (same_print at cur's decimals)."""
    if cur.labelled:
        return False
    had = {t: v for t, v, _d in prev.values}
    every = set(had.values()) | prev.others
    for tag, value, dcml in cur.values:
        if tag in had:
            if not same_print(had[tag], value, dcml):
                return False
        elif not value or not any(same_print(o, value, dcml) for o in every):
            return False  # a zero proves nothing across elements
    return True


def filing_places(
    filings: dict[K, tuple[str | None, date | None, Any]],
    figures: dict[K, Figure | None] | None = None,
) -> dict[K, Place]:
    """key -> Place, from key -> (form, period_of_report, own order) and key -> Figure of the cell. An amendment's
    versions are the original (the earliest filing of the base form with the same period of report) and the amendments
    before it that print the figure. No figure or no original to compare with: the amendment counts at its own time."""

    def group(form: str | None, por: date | None) -> tuple:
        # fsn.filing.period is rounded to a month end, core.filing.period_of_report is exact: one key for both
        near = por + timedelta(days=15) if por else None
        return (original_form(form) or form, (near.year, near.month) if near else None)

    figures = figures or {}
    own = {k: stamp(o) for k, (_f, _p, o) in filings.items() if o is not None}
    originals: dict[tuple, K] = {}
    amendments: dict[tuple, list[K]] = {}
    for key in sorted(own, key=lambda k: own[k]):
        form, por, _o = filings[key]
        if original_form(form) is None:
            originals.setdefault(group(form, por), key)
        else:
            amendments.setdefault(group(form, por), []).append(key)
    out = {key: Place((at, at)) for key, at in own.items()}
    for g, keys in amendments.items():
        if g not in originals:
            continue
        # a column the original never printed is no correction of it: whatever an amendment prints or labels there
        # stands in the original's place and never displaces a later report's print of that period (Dhairya
        # 2026-12-26; company 2216: a Q2 10-Q/A printing an October column)
        prev = figures.get(originals[g])
        at = own[originals[g]]
        for key in keys:
            cur = figures.get(key)
            if cur is None:
                continue
            if prev is not None and not repeats(prev, cur):
                at = own[key]
            out[key] = Place((at, own[key]))
            prev = cur
    return out


def place_sql(alias: str, tag_ids: str, ddate: str, qtrs: str, dim: str = "0") -> str:
    """The first element of a fsn.filing row's Place as SQL (the same rule as filing_places over one cell's figure:
    elements `tag_ids` (a bigint[] expression), column `ddate`/`qtrs`, dimension `dim`). NULL for an amendment that
    does not print the figure: the caller orders it at its own acceptance time."""
    column = f"x.ddate = {ddate} and x.qtrs = {qtrs} and coalesce(x.coreg, '') = '' and x.value is not null"
    mine = f"x.tag_id = any({tag_ids}) and x.dim_id = {dim} and {column}"
    prints = (
        "select distinct on (xt.tag) xt.tag, x.tag_id, x.value, x.dcml from fsn.value x "
        "join fsn.tag xt on xt.id = x.tag_id where x.filing_id = {fid} and "
        + mine
        + " order by xt.tag, x.dcml desc nulls last, x.iprx"
    )
    cur, before = prints.format(fid="s.id"), prints.format(fid="s.prev")
    same = same_print_sql("pre_.value", "mine_.value", "mine_.dcml")
    anywhere = same_print_sql("x.value", "mine_.value", "mine_.dcml")
    changed = (
        restated_label_sql("s.id", f"in (select mine_.tag_id from ({cur}) mine_)")
        + f" or s.prev is not null and exists (select 1 from ({cur}) mine_ left join ({before}) pre_ on pre_.tag = mine_.tag where not (case "
        + f"when pre_.tag is not null then {same} else mine_.value <> 0 and exists (select 1 from fsn.value x "
        + "join fsn.line xl on xl.filing_id = x.filing_id and xl.tag_id = x.tag_id "
        + f"where x.filing_id = s.prev and x.dim_id = {dim} and {column} and {anywhere}) end))"
    )
    original = (
        f"select o.id from fsn.filing o where o.company_id = {alias}.company_id and o.form = left({alias}.form, -2) "
        f"and o.period = {alias}.period order by {order_sql('o')} limit 1"
    )
    versions = (
        f"select v.id, {order_sql('v')} as at, right(v.form, 2) <> '/A' as original, "
        f"lag(v.id) over (order by right(v.form, 2) = '/A', {order_sql('v')}) as prev from fsn.filing v "
        f"where (v.id = ({original}) or (v.company_id = {alias}.company_id and v.form = {alias}.form "
        f"and v.period = {alias}.period and {order_sql('v')} <= {order_sql(alias)})) "
        "and (right(v.form, 2) <> '/A' and exists (select 1 from fsn.value x join fsn.line xl "
        f"on xl.filing_id = x.filing_id and xl.tag_id = x.tag_id where x.filing_id = v.id and x.dim_id = {dim} "
        f"and {column}) or exists (select 1 from fsn.value x where x.filing_id = v.id and {mine}))"
    )
    return (
        f"(case when right({alias}.form, 2) <> '/A' then {order_sql(alias)} else (select case "
        f"when not coalesce(bool_or(w.id = {alias}.id), false) then null "
        "when not bool_or(w.original) then coalesce("
        f"(select {order_sql('o2')} from fsn.filing o2 where o2.id = ({original})), {order_sql(alias)}) "
        "else coalesce(max(w.at) filter (where w.changed), min(w.at) filter (where w.original)) end "
        f"from (select s.*, not s.original and ({changed}) as changed from ({versions}) s) w) end)"
    )


def original_order_bound_sql(alias: str) -> str:
    """The earliest stamp a fsn.filing row's Place can take (its original's, else its own): the tag-free bound a
    query prefilters later filings with before place_sql judges them per figure."""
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
        # only a report that has an amendment needs figures (statement_filing runs per cell: keep it cheap)
        amended = {original_form(m[0]) for m in filings.values()} - {None}
        if not amended:
            return filing_places(filings)
        figures = {}
        for acc in (
            a for a, m in filings.items() if (original_form(m[0]) or m[0]) in amended
        ):
            fig = self.figure(acc, tags, start, end, period_type)
            if fig is None and given and acc in given and given[acc][3] is not None:
                fig = Figure((("", given[acc][3], None),))
            elif (
                fig is None
                and tags is not None
                and original_form(filings[acc][0]) is None
            ):
                # none of the cell's elements printed: the column itself is what a later version is compared with
                fig = self.figure(acc, None, start, end, period_type)
            figures[acc] = fig
        return filing_places(filings, figures)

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
                return print_
        return None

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
        return {
            acc: meta
            for acc in accs
            if (meta := self.filings.get(acc)) is not None
            and face_column_eligible(meta[0], meta[1], end, period_type)
        }


def _latest_accession(metas: dict[str, tuple], order: dict) -> str | None:
    """The last in order (Place: accepted; an unchanged repeat in the original's place; filing date, then acceptance); ties to the lower accession."""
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


def load_face_indexes(conn: Any, company_ids: list[int]) -> dict[int, FaceIndex]:
    """company_id -> FaceIndex, two indexed reads (fsn.line/fsn.value of the companies; the map's NOTE claims).
    A company with no FSN filing has an empty index (nothing is judged)."""
    out: dict[int, FaceIndex] = {c: FaceIndex() for c in company_ids}
    if not company_ids:
        return out
    if conn.execute("select to_regclass('fsn.line')").fetchone()[0] is not None:
        rows = _face_rows(conn, company_ids)
        seen: set[tuple[int, str, str, str, date, int]] = set()
        for cid, acc, form, por, filed, accepted, tag, stmt, ddate, qtrs, *more in rows:
            ix = out[cid]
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
            k = (cid, acc, tag, stmt, ddate, qtrs)
            if k in seen:
                continue
            seen.add(k)
            ix.prints.setdefault((acc, tag), []).append((stmt, ddate, qtrs))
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
