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
from datetime import date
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


QUARTERLY_AMENDMENT_FORMS = ("10-Q/A", "10-QT/A")


def superseded_amendment(
    form: str | None,
    period_of_report: date | None,
    order: Any,
    annuals: Any,
) -> bool:
    """X233 (decision 12: "latest" means the latest annual-or-later print; an amendment takes its original filing's
    place in the order, not its own filing date). A 10-Q/A restates its own quarter, on that
    quarter's basis. Filed after the annual report of a LATER period, its year-end column is not a later print of it: AIFC
    (ARCA) 10-Q/A for Q3 2017, filed 2018-11, repeats Dec 2016 inventory 16,291K, which the FY2017 10-K (2018-06) had
    recast to 1,119K. annuals: (period_of_report, order) of the annual reports that print the column; order compares like
    this filing's (filing date, or (filed, accepted)). A 10-K/A and an original 10-Q are never superseded here."""
    if form not in QUARTERLY_AMENDMENT_FORMS or period_of_report is None:
        return False
    return any(
        por is not None and por > period_of_report and o is not None and o < order
        for por, o in annuals
    )


# X237 ruling (Dhairya 2026-12-26, decision 12 precision): a later print that differs only within its own rounding
# is the same value, not a restatement. A restatement or reclassification label on the later print's line always wins.
RESTATEMENT_LABEL = re.compile(r"(?i)restat|reclassif|recast|\brevised\b|as adjusted")
INF_DECIMALS = 32767


def rounding_tolerance(dcml: int | None, calc_children: int) -> Decimal | None:
    """How far a print at XBRL `decimals` may sit from the exact figure: half a unit; a total its own calc linkbase
    foots from n rounded lines 0.5 x (n + 1), at most 1.5 units. None (the rule does not apply): decimals absent, INF
    or nil. Never read from trailing zeros."""
    if dcml is None or not -INF_DECIMALS < dcml < INF_DECIMALS:
        return None
    half = Decimal("0.5")
    return min(half * (calc_children + 1), Decimal("1.5")) * Decimal(1).scaleb(-dcml)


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
        tol = rounding_tolerance(dcml, children)
        if tol is None or restated or abs(value - old) > tol:
            break
        if old_dcml is not None and old_dcml > dcml:
            cur = i
    return cur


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
    return max(common, key=lambda k: (prints_by_part[0][k] or date.min, k))


def latest_eligible(filed_by_key: dict[K, date | None]) -> K | None:
    """The authoritative copy among face-column-eligible copies of one cell: the latest filed, ties to the lower key
    (the normalizer's conflict_latest_filed rule). ONE definition: the proof (shown.py) picks the cell's authoritative
    filing with it instead of reading per-tag is_authoritative flags, which say nothing across tags (JNJ cash 2022:
    the restricted-cash tag's FY2022 copy was authoritative for ITS tag and was taken for the cell's authority).
    Each element maps filing key -> filing date (None sorts first); the caller passes only eligible copies."""
    if not filed_by_key:
        return None
    best = max(d or date.min for d in filed_by_key.values())
    return min(k for k, d in filed_by_key.items() if (d or date.min) == best)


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
        self, stmt: str, start: date | None, end: date, period_type: str
    ) -> str | None:
        """THE filing every member of `stmt` is served from for the column: the latest face-eligible filing whose
        face statement `stmt` prints it (latest filed, then accepted; ties to the lower accession). None when no
        judged filing prints the column (the caller keeps per-tag selection)."""
        metas = self._column_filings(stmt, start, end, period_type)
        annuals = [(m[1], m[2]) for m in metas.values() if m[0] in ANNUAL_FORMS_ALL]
        return _latest_accession(
            {
                a: m
                for a, m in metas.items()
                if not superseded_amendment(m[0], m[1], m[2], annuals)
            }
        )

    def rounding_kept(
        self, tag: str, start: date | None, end: date, period_type: str
    ) -> tuple[frozenset[str], str] | None:
        """(the later filings that only re-round, the filing whose print is served) for `tag` in the column; None when
        the latest face print is served as it stands (precise_print)."""
        found = []
        for (acc, t), cols in self.values.items():
            if t != tag or (meta := self.filings.get(acc)) is None:
                continue
            if not face_column_eligible(meta[0], meta[1], end, period_type):
                continue
            for (d, q), print_ in cols.items():
                if column_matches(d, q, start, end, period_type):
                    found.append((meta, acc, print_))
                    break
        annuals = [(m[1], m[2]) for m, _a, _p in found if m[0] in ANNUAL_FORMS_ALL]
        found = sorted(
            (
                x
                for x in found
                if not superseded_amendment(x[0][0], x[0][1], x[0][2], annuals)
            ),
            key=lambda x: (x[0][2], _neg(x[1])),
            reverse=True,
        )
        keep = precise_print([p for _m, _a, p in found])
        if not keep:
            return None
        value = found[keep][2][0]
        return frozenset(a for _m, a, p in found[:keep] if p[0] != value), found[keep][
            1
        ]

    def amendment_superseded(
        self, stmt: str, start: date | None, end: date, period_type: str
    ) -> bool:
        """X233 changed the choice for this column: the latest filed print is a superseded 10-Q/A."""
        metas = self._column_filings(stmt, start, end, period_type)
        return _latest_accession(metas) != self.statement_filing(
            stmt, start, end, period_type
        )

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


def _latest_accession(metas: dict[str, tuple]) -> str | None:
    """Latest filed, then accepted (meta[2]); ties to the lower accession."""
    if not metas:
        return None
    return max(metas, key=lambda a: (metas[a][2], _neg(a)))


def _neg(acc: str) -> tuple[int, ...]:
    """Sort key reversed so that max() prefers the lower accession."""
    return tuple(-ord(c) for c in acc)


def _face_rows(conn: Any, company_ids: list[int]) -> list[tuple]:
    """The face line/value rows of the companies, per company from the local cache (common/fsn_read_cache) while the
    company's fsn.filing source hashes are unchanged; the missing companies are read in ONE batched query."""
    from scrooner_pipeline.common import fsn_read_cache as rc

    company_ids = list(dict.fromkeys(company_ids))
    shas = rc.company_shas(conn, company_ids) if rc.enabled() else {}
    key_tail = "|".join(FACE_STMTS) + "|precision"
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
                   v.ddate, v.qtrs, v.value, v.dcml, l.plabel,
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
