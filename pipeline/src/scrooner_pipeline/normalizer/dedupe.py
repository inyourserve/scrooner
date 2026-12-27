"""Stage 2e -- Duplicate/overlap resolution (doc 09). Resolves
core.fact.is_authoritative for every (company, concept, unit, period) group
with more than one row -- no new writes to raw or reads of companyfacts;
this operates entirely on what Stage 2d already wrote.

Verified live 2026-08-15 across the golden-8: 48,360 (company, concept,
unit, period) groups have more than one core.fact row (the same period
reported in an original filing and again as a later comparative), and
3,178 of those (~6.6%) genuinely DISAGREE on value -- not a rare edge case.
Inspected real examples: these are small, non-material revisions companies
make to prior-period comparatives in later filings WITHOUT filing a formal
10-K/A (e.g. JPM's DerivativeNotionalAmount for 2013-12-31 quietly shifts
from $70.430T to $70.413T starting mid-2014, no amendment on file). Real,
expected EDGAR messiness, not a bug in extraction -- and too common to
"flag" with just a log line, so the flagging mechanism has to be something
actually queryable.

Rulings of 2026-12-27 (Dhairya, with a filing read of 20 wrong flips), which replace "earliest filed wins" and, for
filed periodic copies, "disagreeing copies have no authoritative row" below:
- the LATEST print is authoritative (decision 12), whether the copies agree or not: the latest filing that prints the
  column on its face (X87: common/authority.FaceIndex.eligible), an amendment standing in its ORIGINAL's place and any
  later filing beating both (X233);
- there is no separate precision rule: a later, coarser print wins. matching_copies.values_agree (equal, or within the
  coarser copy's own XBRL decimals) says whether a later copy is the same figure;
- a promotion recorded in core.fact_conflict_resolution is honoured (precision_* promotions and demotion markers are
  not promotions), unless an amendment supersedes that copy or a later-placed filing that arrived after the promotion
  prints another figure.
No authoritative copy is left only where no filed copy is face-eligible and the copies differ, or where only derived
rows differ.

Rule, per doc 09's "deterministic when they agree, flag when they don't":

- Singleton group (1 row): untouched, stays is_authoritative=true (the
  column's default from Stage 2d).
- Duplicate group, all rows agree on value: the EARLIEST-FILED row becomes
  is_authoritative=true, every later repeat becomes false. Earliest-filed
  is the most defensible choice of "primary source" -- it's where the
  value was first disclosed, and it's independent of how many times a
  later filing happens to repeat it as a comparative.
- Duplicate group, rows DISAGREE on value: every row in the group becomes
  is_authoritative=false. This is the "flag, don't silently resolve" case
  -- picking any single value here (even "most recent") would be a guess
  the Mapper shouldn't inherit as settled fact. No new table needed to
  surface this: a group where more than one row exists and NONE is
  authoritative is a genuine unresolved conflict, fully queryable directly
  against core.fact (see conflict_summary below).

Formal restatements (10-K/A) are Stage 2f's job, not this one's -- 2e only
handles same-form-type disagreement (a 10-Q quietly repeating a slightly
different number than the original 10-K), not amendment supersession.

W3 -- rule source.periodic_form_only@1 (RF-03), flag OFF by default
------------------------------------------------------------------
Until 2026-10-22 this stage grouped EVERY fact of a company with no form
filter, so one rounded DEF 14A pay-versus-performance copy (JPM 57,000M vs the
10-K's 57,048M) disagreed with the precise 10-K copies and de-authorized all of
them, and a derived Q4 built on the proxy FY (12,977M) conflicted with the
10-K-derived Q4 (13,025M) so both lost authority and the priority-3
"available to common" tag (12,691M) was displayed (ledger 2026-10-22). With the
flag on (SCROONER_RULES_ENABLED contains the rule ID, common/rule_flags.py):
- facts and derived rows whose filing is not a periodic report
  (common/periodic_forms.PERIODIC_FORMS_ALL) never join a group and are never
  authoritative;
- a group that SHRANK because non-periodic copies left it and now has exactly
  one periodic copy makes that copy authoritative (this is what repairs a cell
  an earlier run had left with no authoritative copy; the derive stages that
  run after this one re-assert their own demotions, so nothing they decided is
  lost);
- a group with no periodic copy has no authoritative fact (a visible blank).
Flag off: byte-for-byte the previous behavior. Unchanged rows are not written
(core.fact is already bloated with dead tuples, plan 2026-10-22).

WO-23 -- rule dedupe.matching_copies@1 (RF-46), flag OFF by default: copies
that differ only by rounding are not a conflict (normalizer/matching_copies.py);
the most precise copy (fewest trailing zeros, then earliest filed) wins.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg
import structlog

from scrooner_pipeline.common.authority import (
    FaceIndex,
    face_column_eligible,
    load_face_indexes,
)
from scrooner_pipeline.common.errors import log_error, safe_rollback
from scrooner_pipeline.common.periodic_forms import PERIODIC_FORMS_ALL
from scrooner_pipeline.common.rule_flags import (
    RULE_MATCHING_COPIES,
    RULE_PERIODIC_FORM_ONLY,
    RULE_SIGN_ONLY_COPIES,
    rule_dry_run,
    rule_enabled,
)
from scrooner_pipeline.normalizer.authority_events import emit_authority_flips
from scrooner_pipeline.normalizer.conflict_latest_filed import (
    DEMOTED_RULE,
    _tag_map_dcml,
)
from scrooner_pipeline.normalizer.matching_copies import (
    MAX_GROUP_SIZE,
    all_consistent,
    values_agree,
)

logger = structlog.get_logger()


def _load_fact_rows(conn: psycopg.Connection, company_id: int) -> list[tuple]:
    """(fact_id, concept_id, unit_id, period_id, value, filing_date, filing_id,
    form, is_authoritative, is_derived, period_of_report, accession, created_at, supersedes_fact_id, place_date,
    end_date, period_type, start_date, tag) for every fact belonging to this
    company, pre-sorted so the first row in each (concept_id, unit_id,
    period_id) group is the earliest-filed (ties broken by fact_id, i.e.
    insertion order) -- makes "earliest wins" a matter of taking members[0],
    not a separate min() pass."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select f.id, f.concept_id, f.unit_id, f.period_id, f.value, fl.filing_date, f.filing_id,
                   fl.form, f.is_authoritative, f.is_derived,
                   fl.period_of_report, fl.accession_number, f.created_at, f.supersedes_fact_id,
                   coalesce((select min(o.filing_date) from core.filing o
                             where right(fl.form, 2) = '/A' and o.company_id = fl.company_id
                               and o.form = left(fl.form, -2) and o.period_of_report = fl.period_of_report),
                            fl.filing_date),
                   p.end_date, p.period_type, p.start_date, c.tag
            from core.fact f
            join core.filing fl on fl.id = f.filing_id
            join core.period p on p.id = f.period_id
            join core.concept c on c.id = f.concept_id
            where f.company_id = %s
            order by f.concept_id, f.unit_id, f.period_id, fl.filing_date, f.id
            """,
            (company_id,),
        )
        return cur.fetchall()


def _load_promotions(conn: psycopg.Connection, company_id: int) -> dict[int, datetime]:
    """fact id -> when it was promoted, for every promotion on record (demotion markers are not promotions)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select r.fact_id, r.resolved_at
            from core.fact_conflict_resolution r
            join core.fact f on f.id = r.fact_id
            where f.company_id = %s and r.rule not like %s and r.rule not like 'precision%%'
            """,
            (company_id, DEMOTED_RULE + "%"),
        )
        return dict(cur.fetchall())


def _load_faces(
    conn: psycopg.Connection, company_id: int, rows: list[tuple]
) -> FaceIndex | None:
    """What the company's filings print on their face statements; read only when some group has two copies."""
    if len({r[1:4] for r in rows}) == len(rows):
        return None
    return load_face_indexes(conn, [company_id])[company_id]


def _load_dcml(conn: psycopg.Connection, rows: list[tuple]) -> dict[int, int]:
    """fact id -> XBRL decimals its own filing printed, only for groups whose copies differ (equal copies need none)."""
    values: dict[tuple, set] = {}
    for r in rows:
        values.setdefault(r[1:4], set()).add(r[4])
    ids = [r[0] for r in rows if len(values[r[1:4]]) > 1]
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select f.id, fl.accession_number, c.tag, p.start_date, p.end_date, p.period_type
            from core.fact f
            join core.filing fl on fl.id = f.filing_id
            join core.concept c on c.id = f.concept_id
            join core.period p on p.id = f.period_id
            where f.id = any(%s)
            """,
            (ids,),
        )
        keys = cur.fetchall()
    # _tag_map_dcml reads fact id [0], accession [6], tag [11], start, end, period type [12:15]
    return _tag_map_dcml(
        conn,
        [(k[0], *[None] * 5, k[1], *[None] * 4, k[2], *k[3:]) for k in keys],
    )


# Change classes reported by the population dry-run (collect_changes=True).
CLASS_CONFLICT_CLEARED = (
    "conflict_cleared"  # no authoritative copy -> one (the JPM FY/Q4 cases)
)
CLASS_NON_PERIODIC_DEMOTED_SAME_VALUE = "non_periodic_demoted_same_value"
CLASS_AUTHORITY_VALUE_CHANGED = (
    "authority_value_changed"  # authoritative value differs after
)
CLASS_VALUE_TO_NONE = "value_to_none"  # a cell loses its only authoritative copy
CLASS_PERIODIC_CONFLICT_REMAINS = "periodic_conflict_remains"
CLASS_MATCHING_COPIES_RESOLVED = "matching_copies_resolved"  # WO-23
CLASS_OTHER = "other"


@dataclass
class _Member:
    fact_id: int
    value: Decimal
    form: str | None
    is_auth: bool
    is_derived: bool
    periodic: bool
    filing_date: date | None = None
    period_of_report: date | None = None
    accession: str = ""
    created_at: datetime | None = None
    supersedes: int | None = None
    place_date: date | None = None
    end_date: date | None = None
    period_type: str | None = None
    start_date: date | None = None
    tag: str = ""

    @property
    def place(self) -> tuple[date, date]:
        """X233: (the date whose place it takes, its own filing date). An amendment stands in its original's place
        and beats only that original; any later filing beats both."""
        own = self.filing_date or date.min
        return (self.place_date or own, own)


@dataclass
class AuthorityPlan:
    set_true: list[int] = field(default_factory=list)
    set_false: list[int] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    # Only filled when collect_changes=True:
    # (class, concept_id, unit_id, period_id, before_values, after_values, nonperiodic_forms)
    changes: list[tuple[Any, ...]] = field(default_factory=list)
    class_counts: Counter = field(default_factory=Counter)


def _eligible(m: _Member, faces: FaceIndex | None) -> bool:
    """A copy that may be the latest print: a periodic report that prints the column on its face (decision 12 / X87).
    A row without its period (unit fixtures) is judged on the form alone."""
    if (m.form or "") not in PERIODIC_FORMS_ALL:
        return False
    if m.end_date is None or m.period_type is None:
        return True
    if faces is None:
        return face_column_eligible(
            m.form or "", m.period_of_report, m.end_date, m.period_type
        )
    return faces.eligible(
        m.form or "",
        m.period_of_report,
        m.accession,
        m.tag,
        m.start_date,
        m.end_date,
        m.period_type,
    )


def _latest(members: list[_Member]) -> _Member:
    """The last in place order (X233); a tie goes to the lower accession (decision 12)."""
    top = max(m.place for m in members)
    return min(
        (m for m in members if m.place == top),
        key=lambda m: (m.accession, m.fact_id),
    )


def _latest_print(
    members: list[_Member], agree: bool, faces: FaceIndex | None
) -> _Member | None:
    """The authoritative copy of a group with no standing promotion, or None. Filed copies come before derived ones;
    derived rows that differ among themselves are never picked. With no eligible print, copies that are one figure
    still have one (the latest), copies that differ have none."""
    filed = [m for m in members if not m.is_derived]
    if not filed and not agree:
        return None
    pool = filed or members
    eligible = [m for m in pool if _eligible(m, faces)]
    if eligible:
        return _latest(eligible)
    return _latest(pool) if agree else None


def _agree(
    members: list[_Member], dcml: dict[int, int], matching_copies: bool
) -> tuple[bool, bool]:
    """(the copies are one figure, only by rounding)."""
    if len({m.value for m in members}) == 1:
        return True, False
    if len(members) <= MAX_GROUP_SIZE and all(
        values_agree(a.value, dcml.get(a.fact_id), b.value, dcml.get(b.fact_id))
        for i, a in enumerate(members)
        for b in members[i + 1 :]
    ):
        return True, True
    # dedupe.matching_copies@1 (flag): the inferred rounding, for copies that carry no decimals
    if matching_copies and all_consistent([m.value for m in members]):
        return True, True
    return False, False


def _standing_promotion(
    members: list[_Member],
    promoted: dict[int, datetime],
    dcml: dict[int, int],
    matching_copies: bool,
) -> _Member | None:
    """The copy a recorded promotion keeps authoritative, or None. It stands unless the copy is not a filed periodic
    print, an amendment supersedes it, or a later-placed filing that arrived after the promotion prints another figure."""
    mine = [
        m
        for m in members
        if m.fact_id in promoted and not m.is_derived and m.form in PERIODIC_FORMS_ALL
    ]
    if not mine:
        return None
    pin = max(mine, key=lambda m: (promoted[m.fact_id], m.place))
    if any(m.supersedes == pin.fact_id and m.place > pin.place for m in members):
        return None
    for m in members:
        if (
            m.form in PERIODIC_FORMS_ALL
            and not m.is_derived
            and m.place > pin.place
            and m.created_at is not None
            and m.created_at > promoted[pin.fact_id]
            and not _agree([pin, m], dcml, matching_copies)[0]
        ):
            return None
    return pin


def _final_values(members: list[_Member], desired: dict[int, bool]) -> list[Decimal]:
    return sorted(
        {m.value for m in members if desired.get(m.fact_id, m.is_auth)}, key=Decimal
    )


def plan_authority(
    rows: list[tuple],
    *,
    periodic_only: bool = False,
    matching_copies: bool = False,
    collect_changes: bool = False,
    sign_only_copies: bool = False,
    dcml: dict[int, int] | None = None,
    promoted: dict[int, datetime] | None = None,
    faces: FaceIndex | None = None,
) -> AuthorityPlan:
    """Pure: decide is_authoritative for every group of one company's facts.
    Flags off reproduces the pre-W3 behavior exactly (see module docstring)."""
    dcml, promoted = dcml or {}, promoted or {}
    groups: dict[tuple, list[_Member]] = {}
    for row in rows:
        (
            fact_id,
            concept_id,
            unit_id,
            period_id,
            value,
            filing_date,
            _fid,
            form,
            is_auth,
            is_derived,
            *extra,
        ) = row
        periodic = (
            (form is not None and form in PERIODIC_FORMS_ALL) if periodic_only else True
        )
        groups.setdefault((concept_id, unit_id, period_id), []).append(
            _Member(
                fact_id,
                value,
                form,
                bool(is_auth),
                bool(is_derived),
                periodic,
                filing_date,
                *extra,
            )
        )

    plan = AuthorityPlan()
    agreed = conflicts = non_periodic_demoted = shrunk_promoted = matching_resolved = 0
    honoured = latest_print = 0

    for key, members in groups.items():
        periodic_members = [m for m in members if m.periodic]
        non_periodic = [m for m in members if not m.periodic]
        desired: dict[int, bool] = {}
        matching_used = False

        for m in non_periodic:
            desired[m.fact_id] = False
        non_periodic_demoted += sum(1 for m in non_periodic if m.is_auth)

        pin = _standing_promotion(members, promoted, dcml, matching_copies)
        if pin is not None and len(members) > 1:
            for m in members:
                desired[m.fact_id] = m is pin
            honoured += 1
        elif len(periodic_members) == 1:
            if non_periodic:
                lone = periodic_members[0]
                desired[lone.fact_id] = True
                shrunk_promoted += 0 if lone.is_auth else 1
            # else: singleton group, untouched (Stage 2d default stays)
        elif len(periodic_members) > 1:
            values = [m.value for m in periodic_members]
            agree, matching_used = _agree(periodic_members, dcml, matching_copies)
            # ruling 6 (rule dedupe.sign_only_copies@1): equal magnitudes with opposite signs are one figure stored
            # under the element's two sign conventions
            agree = agree or (
                sign_only_copies
                and len({abs(v) for v in values}) == 1
                and values[0] != 0
            )
            winner = _latest_print(periodic_members, agree, faces)
            for m in periodic_members:
                desired[m.fact_id] = m is winner
            if agree:
                agreed += 1
                matching_resolved += matching_used
            elif winner is not None:
                latest_print += 1
            else:
                conflicts += 1

        for m in members:
            want = desired.get(m.fact_id)
            if want is None or want == m.is_auth:
                continue
            (plan.set_true if want else plan.set_false).append(m.fact_id)

        if collect_changes and (non_periodic or matching_used):
            before = sorted({m.value for m in members if m.is_auth}, key=Decimal)
            after = _final_values(members, desired)
            if not periodic_members:
                klass = CLASS_VALUE_TO_NONE if before else CLASS_OTHER
            elif matching_used and not any(not m.periodic for m in members):
                klass = CLASS_MATCHING_COPIES_RESOLVED
            elif not before and after:
                klass = CLASS_CONFLICT_CLEARED
            elif before and after:
                klass = (
                    CLASS_NON_PERIODIC_DEMOTED_SAME_VALUE
                    if before == after
                    else CLASS_AUTHORITY_VALUE_CHANGED
                )
            elif not before and not after:
                klass = CLASS_PERIODIC_CONFLICT_REMAINS
            else:
                klass = CLASS_VALUE_TO_NONE
            plan.class_counts[klass] += 1
            plan.changes.append(
                (
                    klass,
                    key[0],
                    key[1],
                    key[2],
                    before,
                    after,
                    sorted({m.form for m in non_periodic if m.form}),
                )
            )

    plan.stats = {
        "duplicate_groups": agreed + conflicts + latest_print,
        "agreed_duplicate_groups": agreed,
        "conflict_groups": conflicts,
        "non_periodic_demoted": non_periodic_demoted,
        "shrunk_group_promoted": shrunk_promoted,
        "matching_copy_groups": matching_resolved,
        "promotions_honoured": honoured,
        "latest_print_of_differing_copies": latest_print,
    }
    return plan


def resolve_authoritative_for_company(
    conn: psycopg.Connection,
    company_id: int,
    *,
    periodic_only: bool | None = None,
    matching_copies: bool | None = None,
) -> dict:
    if periodic_only is None:
        periodic_only = rule_enabled(RULE_PERIODIC_FORM_ONLY)
    if matching_copies is None:
        matching_copies = rule_enabled(RULE_MATCHING_COPIES)
    sign_only = rule_enabled(RULE_SIGN_ONLY_COPIES)
    rows = _load_fact_rows(conn, company_id)
    dcml = _load_dcml(conn, rows)
    promoted = _load_promotions(conn, company_id)
    faces = _load_faces(conn, company_id, rows)
    plan = plan_authority(
        rows,
        dcml=dcml,
        promoted=promoted,
        faces=faces,
        periodic_only=periodic_only,
        matching_copies=matching_copies,
        sign_only_copies=sign_only,
    )
    if rule_dry_run(RULE_PERIODIC_FORM_ONLY) or rule_dry_run(RULE_MATCHING_COPIES):
        # dry_run mode: log what the rules WOULD change, write the legacy plan
        would = plan_authority(
            rows,
            periodic_only=periodic_only or rule_dry_run(RULE_PERIODIC_FORM_ONLY),
            matching_copies=matching_copies or rule_dry_run(RULE_MATCHING_COPIES),
            dcml=dcml,
            promoted=promoted,
            faces=faces,
        )
        logger.info(
            "dedupe.dry_run",
            company_id=company_id,
            would_write=len(would.set_true) + len(would.set_false),
            legacy_write=len(plan.set_true) + len(plan.set_false),
            **{f"would_{k}": v for k, v in would.stats.items()},
        )

    with conn.cursor() as cur:
        if plan.set_true:
            cur.execute(
                "update core.fact set is_authoritative = true where id = any(%s)",
                (plan.set_true,),
            )
        if plan.set_false:
            cur.execute(
                "update core.fact set is_authoritative = false where id = any(%s)",
                (plan.set_false,),
            )
        emit_authority_flips(cur, plan.set_true + plan.set_false)
    conn.commit()

    stats = dict(plan.stats)
    logger.info("dedupe.resolved", company_id=company_id, **stats)
    return stats


def resolve_authoritative(conn: psycopg.Connection, ciks: set[str]) -> dict:
    totals = {
        "considered": 0,
        "ok": 0,
        "no_company": 0,
        "errored": 0,
        "duplicate_groups": 0,
        "agreed_duplicate_groups": 0,
        "conflict_groups": 0,
        "non_periodic_demoted": 0,
        "shrunk_group_promoted": 0,
        "matching_copy_groups": 0,
    }
    with conn.cursor() as cur:
        cur.execute(
            "select cik, id from core.company where cik = any(%s)", (sorted(ciks),)
        )
        company_id_by_cik = dict(cur.fetchall())

    for cik in sorted(ciks):
        totals["considered"] += 1
        company_id = company_id_by_cik.get(cik)
        if company_id is None:
            totals["no_company"] += 1
            continue
        try:
            stats = resolve_authoritative_for_company(conn, company_id)
        except Exception as exc:
            totals["errored"] += 1
            log_error(conn, "core.normalizer_error", cik, "dedupe", exc)
            conn = safe_rollback(conn, stage="dedupe", cik=cik)
            continue
        totals["ok"] += 1
        for k in (
            "duplicate_groups",
            "agreed_duplicate_groups",
            "conflict_groups",
            "non_periodic_demoted",
            "shrunk_group_promoted",
            "matching_copy_groups",
        ):
            totals[k] += stats[k]

    logger.info("dedupe.resolve.done", **totals)
    return totals


def conflict_summary(conn: psycopg.Connection, ciks: set[str]) -> list[dict]:
    """Every unresolved conflict group -- for review, not automated
    resolution. A group is a genuine conflict iff it has more than one row
    and none of them is authoritative (see module docstring)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.cik, co.taxonomy, co.tag, u.unit_name, p.start_date, p.end_date, p.period_type,
                   array_agg(f.value order by fl.filing_date) as values,
                   array_agg(fl.form order by fl.filing_date) as forms,
                   array_agg(fl.filing_date order by fl.filing_date) as filing_dates
            from core.fact f
            join core.company c on c.id = f.company_id
            join core.concept co on co.id = f.concept_id
            join core.unit u on u.id = f.unit_id
            join core.period p on p.id = f.period_id
            join core.filing fl on fl.id = f.filing_id
            where c.cik = any(%s)
            group by c.cik, co.taxonomy, co.tag, u.unit_name, p.start_date, p.end_date, p.period_type
            having count(*) > 1 and bool_or(f.is_authoritative) = false
            order by c.cik, co.tag, p.end_date
            """,
            (sorted(ciks),),
        )
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
