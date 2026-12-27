"""Stage 2e-b -- "latest filing wins" for annual and quarterly flow facts Stage 2e
left unresolved (2026-10-04).

Stage 2e (dedupe.py) marks EVERY row of a (company, concept, unit, period)
group non-authoritative when the filings disagree on the value, on the
reasoning that picking even the most recent filing would be a guess. That
leaves the period with no authoritative fact, so resolve() has nothing to
pick and derive_q4 cannot subtract from a missing full year. It was the
largest single cause of the open q4_not_derived findings (~40% of them).

The guess turned out to be a good one, checked rather than assumed. For
2,952 affected companies, every FY period whose filings disagreed was
compared with SEC's own XBRL Frames value (the figure SEC currently
publishes for that company and period):

    tag                                       holes   latest   majority  earliest
    NetIncomeLoss                             4,231   99.8%    73.7%     47.8%
    NetCashProvidedByUsedInOperatingActivities 3,269  99.9%    80.2%     38.3%
    Revenues                                  1,501  100.0%    74.6%     31.6%
    RevenueFromContractWithCustomerExcluding..  1,089  99.7%    74.7%     34.1%
    OperatingIncomeLoss                       3,534   99.9%    71.6%     24.5%
    GrossProfit                               1,687  100.0%    74.2%     30.8%

"Latest filed" held even where the filings differ by more than 2%, i.e. a
real restatement rather than rounding. Majority vote (what
mapper/dedup_majority_resolver.py uses for balance-sheet concepts) was wrong
roughly a quarter of the time on these flow concepts and earliest-filed far
more often, which is why neither is used here.

Quarters were validated the same way on a 400-company sample (2026-10-04),
discrete Q1-Q3 spans of 80-100 days against Frames' CY{year}Q{n} values:

    tag                 holes   latest   earliest
    NetIncomeLoss         823   100.0%    32.9%
    Revenues              440   100.0%    35.0%
    OperatingIncomeLoss 1,131   100.0%    21.4%
    GrossProfit           625   100.0%    27.8%

Deliberately narrow, because Stage 2e's caution was reasonable and only these
cases were measured:
  * annual: the six tags above; quarterly: only the four tags just above
    (cash flow's raw quarterly facts are year-to-date, so it was not measured
    and is not included, nor is RevenueFromContract...);
  * FY (340-380 days) and discrete Q1-Q3 (80-100 days) durations only;
  * only groups where NO row is authoritative and the values genuinely differ;
  * derived facts are never competitors.
It never overrides a fact Stage 2e already marked authoritative.

Every fact it promotes is recorded in core.fact_conflict_resolution (rule,
group size, value spread), so the change is auditable and reversible. Safe to
rerun: a rerun of dedupe.py resets these groups to all-non-authoritative, and
this stage then promotes the same facts again. Run it after dedupe and
restatements, before the derive stages.
"""

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import psycopg
import structlog

from scrooner_pipeline.normalizer.authority_events import emit_authority_flips
from scrooner_pipeline.common.errors import log_error, safe_rollback
from scrooner_pipeline.common.authority import (
    FaceIndex,
    face_column_eligible,
    load_face_indexes,
)
from scrooner_pipeline.common.periodic_forms import ANNUAL_FORMS_ALL, QUARTERLY_FORMS
from scrooner_pipeline.common.rule_flags import RULE_PERIODIC_FORM_ONLY, rule_enabled

logger = structlog.get_logger()

RULE = "latest_filed_fy_v1"
RULE_QUARTER = "latest_filed_quarter_v1"
RULE_TAGMAP = "latest_filed_tagmap_v2"
# Same flag as the mapper (mapper/company_tag_map.py): off by default, so the old mapper never sees
# is_authoritative flips for tag-map companies before the switch-over.
RULE_COMPANY_TAG_MAP = "company_tag_map.select@1"

# The tags the rule was validated against (taxonomy, tag).
VALIDATED_TAGS: list[tuple[str, str]] = [
    ("us-gaap", "NetIncomeLoss"),
    ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
    ("us-gaap", "Revenues"),
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    ("us-gaap", "OperatingIncomeLoss"),
    ("us-gaap", "GrossProfit"),
    # Added 2026-10-17 after scripts/validate_latest_filed_vs_frames.py
    # (--kind fy, 600-company sample, latest-filed vs SEC Frames CY values):
    #   IncomeTaxExpenseBenefit            548/548 = 100.0%  (earliest 18.1%)
    #   IncomeLossFromContinuingOps...BeforeIncomeTaxes...  445/445 = 100.0%  (earliest 20.9%)
    #   NetCashProvidedByUsedInInvestingActivities  400/401 = 99.8%  (earliest 34.4%)
    #   NetCashProvidedByUsedInFinancingActivities  394/394 = 100.0% (earliest 33.5%)
    # The Q4-gap census found these four were the biggest non-authoritative
    # full-year holes outside the original six. Annual only: raw quarterly
    # cash-flow facts are year-to-date and were not measured.
    ("us-gaap", "IncomeTaxExpenseBenefit"),
    (
        "us-gaap",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    ),
    ("us-gaap", "NetCashProvidedByUsedInInvestingActivities"),
    ("us-gaap", "NetCashProvidedByUsedInFinancingActivities"),
]

# Quarterly validation covered only these four (see the docstring table).
VALIDATED_QUARTER_TAGS: list[tuple[str, str]] = [
    ("us-gaap", "NetIncomeLoss"),
    ("us-gaap", "Revenues"),
    ("us-gaap", "OperatingIncomeLoss"),
    ("us-gaap", "GrossProfit"),
]

FULL_YEAR_MIN_DAYS, FULL_YEAR_MAX_DAYS = 340, 380
QUARTER_MIN_DAYS, QUARTER_MAX_DAYS = 80, 100

# Which filings may WIN a period (2026-10-18). A Data Verifier check against the
# original filings of 47 promoted facts found: (1) proxy statements (DEF 14A and
# variants) and 10-Qs won annual values -- 2,798 DEF 14A + ~340 10-Q promotions --
# and a proxy's rounded pay-versus-performance footnote or a 10-Q's AOCI balance
# is not the annual figure; (2) when the copies differ only by sign, the latest
# filing is wrong about half the time (5 of 10), because Frames, the earlier
# validation, publishes the latest filing's own value and so cannot catch a sign
# error in it. Ineligible filings still count as copies of the period (so a lone
# 10-K can win when a proxy disagrees) but can never be the winner.
FY_ELIGIBLE_FORMS = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-KT/A",
    "8-K",
    "8-K/A",  # recast of prior years after a restatement or discontinued operation
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)
QUARTER_ELIGIBLE_FORMS = (
    "10-Q",
    "10-Q/A",
    "10-QT",
    "10-K",
    "10-K/A",
    "10-KT",
    "10-KT/A",
    "8-K",
    "8-K/A",
    "6-K",
    "6-K/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)


def eligible_forms(
    periodic_only: bool | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(annual winner forms, quarter winner forms). With rule
    source.periodic_form_only@1 on, 8-K, 8-K/A and 6-K are no longer eligible
    winners (WTRG: an 8-K furnishing American Water's statements beat WTRG's
    own 10-K; ledger 2026-10-22) and the lists are built from
    common/periodic_forms.py; flag off keeps the historical lists."""
    if periodic_only is None:
        periodic_only = rule_enabled(RULE_PERIODIC_FORM_ONLY)
    if not periodic_only:
        return FY_ELIGIBLE_FORMS, QUARTER_ELIGIBLE_FORMS
    quarter = tuple(dict.fromkeys(QUARTERLY_FORMS + ANNUAL_FORMS_ALL))
    return ANNUAL_FORMS_ALL, quarter


# Picks the latest-filed row of each unresolved group (ties go to the highest
# fact id, i.e. the one inserted last) and records it in the audit table in
# the same statement, so a promoted fact can never be missing its audit row.
PROMOTE_SQL = """
with candidates as (
    select f.id, f.company_id, f.concept_id, f.unit_id, f.period_id, f.value,
           fl.filing_date, f.is_authoritative, f.is_derived,
           case when p.fiscal_period = 'FY' then %(rule)s else %(rule_quarter)s end as rule,
           (   (p.fiscal_period = 'FY' and fl.form = any(%(fy_forms)s))
            or (p.fiscal_period in ('Q1', 'Q2', 'Q3') and fl.form = any(%(quarter_forms)s))
           ) as eligible,
           row_number() over w as rn,
           count(*) over w as n,
           bool_or(f.is_authoritative) over w as any_auth,
           min(f.value) over w as vmin,
           max(f.value) over w as vmax,
           bool_or(f.value > 0) over w as has_pos,
           bool_or(f.value < 0) over w as has_neg,
           min(abs(f.value)) over w as amin,
           max(abs(f.value)) over w as amax
    from core.fact f
    join core.period p on p.id = f.period_id
    join core.filing fl on fl.id = f.filing_id
    where f.company_id = any(%(company_ids)s)
      and not f.is_derived
      and p.period_type = 'duration'
      and (
          (p.fiscal_period = 'FY'
           and f.concept_id = any(%(concept_ids)s)
           and (p.end_date - p.start_date) between %(min_days)s and %(max_days)s)
          or (p.fiscal_period in ('Q1', 'Q2', 'Q3')
              and f.concept_id = any(%(quarter_concept_ids)s)
              and (p.end_date - p.start_date) between %(q_min_days)s and %(q_max_days)s)
      )
    window w as (partition by f.company_id, f.concept_id, f.unit_id, f.period_id
                 order by (   (p.fiscal_period = 'FY' and fl.form = any(%(fy_forms)s))
                           or (p.fiscal_period in ('Q1', 'Q2', 'Q3') and fl.form = any(%(quarter_forms)s))
                          ) desc,
                          fl.filing_date desc, f.id desc
                 rows between unbounded preceding and unbounded following)
),
winners as (
    select id, n, vmin, vmax, rule from candidates
    where rn = 1 and eligible and n > 1 and not any_auth and vmin <> vmax
      -- copies that differ only by sign (same magnitude, both signs present) are
      -- quarantined: no filing can be trusted over another without its own
      -- arithmetic (pre-tax - tax = net income), which this stage does not do
      and not (has_pos and has_neg and amin = amax)
),
promoted as (
    update core.fact f set is_authoritative = true
    from winners w
    where f.id = w.id and not f.is_authoritative
    returning f.id, w.n, w.vmin, w.vmax, w.rule
)
insert into core.fact_conflict_resolution (fact_id, rule, group_size, value_min, value_max)
select id, rule, n, vmin, vmax from promoted
on conflict (fact_id) do update
    set rule = excluded.rule, group_size = excluded.group_size,
        value_min = excluded.value_min, value_max = excluded.value_max,
        resolved_at = now()
returning fact_id
"""


# Tag-map companies (analytics.company_tag_map rows): EVERY tag, every period type, one authoritative copy per
# (company, concept, unit, period) whose copies disagree and none is authoritative (Dhairya ruling 2026-11-12, doc 02
# decision 2026-11-01 item 3 applied to core.fact):
#   rounding class    every copy equals the most precise copy at its own stated precision (fsn.value dcml; PANW G&A
#                     27,000,000 at -6 vs 27,023,000 at -3): the most precise copy wins, whichever filing printed it
#                     (rule precision_tagmap_v2);
#   restatement class otherwise the latest ACCEPTED filing's copy wins (MSFT S&M FY2016 14,697 -> 14,635 in the
#                     FY2018 10-K; rule latest_filed_tagmap_v2); never an older vintage.
# The winner must be a periodic filing and never an amendment that prints no IS/BS/CF/CI line. Ties: lower
# accession. The losing copies stay non-authoritative; the winner's core.fact_conflict_resolution rule names the
# class, so a loser's reason is superseded_precision (precision rule) or superseded_restated (latest rule). Same
# sign-only quarantine as above.
RULE_TAGMAP_PRECISION = "precision_tagmap_v2"
# Statement coherence (common/authority.FaceIndex.statement_filing): every member of one statement and period is read
# from the one latest face-eligible filing that prints the column, never a restated member next to original ones.
RULE_TAGMAP_STATEMENT = "statement_filing_tagmap_v2"
DEMOTED_RULE = "latest_filed_tagmap_v2:demoted_not_face_column_eligible"

TAGMAP_CANDIDATES_SQL = """
with candidates as (
    select f.id, f.company_id, f.value, f.is_authoritative,
           fl.filing_date, fl.accession_number,
           coalesce(ff.accepted, fl.filing_date::timestamptz) as accepted_at,
           fl.is_amendment,
           (   fl.form = any(%(forms)s)
           and not (fl.is_amendment and not exists (
                   select 1 from fsn.filing ff2 join fsn.line l on l.filing_id = ff2.id
                   where ff2.accession = fl.accession_number and l.stmt in ('IS', 'BS', 'CF', 'CI')))
           ) as eligible,
           f.concept_id, f.unit_id, f.period_id, c.tag, p.start_date, p.end_date, p.period_type,
           fl.form, fl.period_of_report
    from core.fact f
    join core.filing fl on fl.id = f.filing_id
    join core.concept c on c.id = f.concept_id
    join core.period p on p.id = f.period_id
    left join fsn.filing ff on ff.accession = fl.accession_number
    where f.company_id = any(%(company_ids)s)
      and not f.is_derived
),
grouped as (
    select c.*,
           count(*) over w as n,
           bool_or(c.is_authoritative) over w as any_auth,
           min(c.value) over w as vmin,
           max(c.value) over w as vmax,
           bool_or(c.value > 0) over w as has_pos,
           bool_or(c.value < 0) over w as has_neg,
           min(abs(c.value)) over w as amin,
           max(abs(c.value)) over w as amax
    from candidates c
    window w as (partition by c.company_id, c.concept_id, c.unit_id, c.period_id)
)
select id, company_id, concept_id, unit_id, period_id, value, accession_number, accepted_at, filing_date,
       is_amendment, eligible, tag, start_date, end_date, period_type, form, period_of_report, is_authoritative
from grouped
where n > 1 and vmin <> vmax
  and not (has_pos and has_neg and amin = amax)
order by company_id, concept_id, unit_id, period_id, id
"""


@dataclass(frozen=True)
class TagMapCopy:
    fact_id: int
    value: Decimal
    accession: str
    accepted_at: object
    filing_date: object
    is_amendment: bool
    eligible: bool
    dcml: int | None = (
        None  # decimals the filing printed for this value (fsn.value); None = unknown
    )
    authoritative: bool = False


def choose_tag_map_winner(
    copies: Sequence[TagMapCopy], statement_accession: str | None = None
) -> tuple[int, str] | None:
    """(winner fact id, rule) for one disagreeing group, or None when no copy may win. Pure.
    statement_accession: the statement filing of the group's column (FaceIndex.statement_filing); its copy wins the
    restatement class when it is eligible (the precision class keeps its own rule)."""
    eligible = [c for c in copies if c.eligible]
    if not eligible:
        return None
    if all(c.dcml is not None for c in copies):
        best_d = max(c.dcml for c in copies)  # type: ignore[type-var]
        best_values = {c.value for c in copies if c.dcml == best_d}
        if len(best_values) == 1:
            (best,) = best_values
            if all(
                abs(c.value - best) <= Decimal(5) * Decimal(10) ** (-c.dcml - 1)  # type: ignore[operator]
                for c in copies
            ):
                winners = [c for c in eligible if c.dcml == best_d and c.value == best]
                if winners:
                    w = sorted(winners, key=lambda c: c.accession)
                    w.sort(key=lambda c: (c.accepted_at, c.filing_date), reverse=True)
                    return w[0].fact_id, RULE_TAGMAP_PRECISION
    if statement_accession is not None:
        sc = [c for c in eligible if c.accession == statement_accession]
        if sc:
            return sorted(sc, key=lambda c: c.fact_id)[0].fact_id, RULE_TAGMAP_STATEMENT
    w = sorted(eligible, key=lambda c: (c.is_amendment, c.accession))
    w.sort(key=lambda c: (c.accepted_at, c.filing_date), reverse=True)
    return w[0].fact_id, RULE_TAGMAP


def overrides_authoritative(chosen: tuple[int, str] | None, auth_ids: set[int]) -> bool:
    """True when the chosen copy must replace an eligible authoritative copy of the group. Pure.

    - statement coherence: the statement filing's copy beats an eligible authoritative copy of another filing;
    - precision (ruling 15, Dhairya 2026-11-22): a rounded reprint never replaces the finer figure. When the group is
      the rounding class and the authoritative copy is a coarser reprint (set by an earlier stage, e.g. Stage 2e-b
      latest_filed_fy_v1 for Revenues), the most precise copy takes over. LLY revenue FY2023-24: the FY2025 10-K's
      34,124M / 45,043M was authoritative over the own-10-K 34,124.1M / 45,042.7M while cost of revenue kept its
      precise print, so the served gross profit identity was off by 0.1-0.3M."""
    return (
        chosen is not None
        and bool(auth_ids)
        and chosen[0] not in auth_ids
        and chosen[1] in (RULE_TAGMAP_STATEMENT, RULE_TAGMAP_PRECISION)
    )


def _tag_map_dcml(conn: psycopg.Connection, rows) -> dict[int, int]:
    """fact id -> smallest decimals the copy's own filing printed for that tag and period (fsn.value,
    non-dimensional; period matched by the SEC month-end ddate and the quarter count)."""
    from scrooner_pipeline.common.fsn_dates import fsn_end_matches

    accs = sorted({r[6] for r in rows})
    tags = sorted({r[11] for r in rows})
    if not accs:
        return {}
    prints: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    for acc, tag, ddate, qtrs, d in conn.execute(
        """
        select f.accession, t.tag, v.ddate, v.qtrs, v.dcml
        from fsn.value v
        join fsn.filing f on f.id = v.filing_id
        join fsn.tag t on t.id = v.tag_id
        where f.accession = any(%s) and t.tag = any(%s)
          and v.dim_id = 0 and v.coreg = '' and v.iprx = 0 and v.dcml is not null
        """,
        (accs, tags),
    ).fetchall():
        prints[(acc, tag)].append((ddate, qtrs, d))
    out: dict[int, int] = {}
    for r in rows:
        start, end, ptype = r[12], r[13], r[14]
        ds = [
            d
            for ddate, qtrs, d in prints.get((r[6], r[11]), [])
            if fsn_end_matches(ddate, end)
            and (
                qtrs == 0
                if ptype == "instant"
                else qtrs > 0 and qtrs * 91 - 20 <= (end - start).days <= qtrs * 91 + 20
            )
        ]
        if ds:
            out[r[0]] = min(ds)
    return out


def _row_copy(r, dcml: dict[int, int], face: FaceIndex | None = None) -> TagMapCopy:
    """One candidate row -> TagMapCopy. Eligible = periodic form (and no statement-less amendment) AND the filing
    prints the period as a face column (common/authority.face_column_eligible; rule v2) AND, where the FSN store
    holds the filing, its face statement prints this tag for the column (FaceIndex.eligible)."""
    eligible = bool(r[10]) and face_column_eligible(r[15], r[16], r[13], r[14])
    if eligible and face is not None:
        eligible = face.eligible(r[15], r[16], r[6], r[11], r[12], r[13], r[14])
    return TagMapCopy(
        r[0],
        Decimal(r[5]),
        r[6],
        r[7],
        r[8],
        r[9],
        eligible,
        dcml.get(r[0]),
        authoritative=bool(r[17]) if len(r) > 17 else True,
    )


def _group_statement_filing(rs: list, face: FaceIndex) -> str | None:
    """The statement filing of one group's column: the statement the tag prints on (in any copy's filing), then
    FaceIndex.statement_filing for that column. None when the FSN store cannot say."""
    r0 = rs[0]
    start, end, ptype = r0[12], r0[13], r0[14]
    for r in rs:
        stmt = face.stmt_of(r[6], r[11], end, ptype, start)
        if stmt in ("BS", "IS", "CF"):
            return face.statement_filing(stmt, start, end, ptype)
    return None


def plan_tag_map_promotions(
    conn: psycopg.Connection, company_ids: list[int]
) -> list[dict]:
    """Authority plan for the disagreeing groups of the tag-map companies (read only), rule v2.

    A group with no authoritative copy: the winner is promoted. A group whose authoritative copy is NOT
    face-column eligible (a far-later filing's note or rollforward copy): that copy is demoted and the latest
    eligible copy promoted (or, when an eligible copy is already authoritative, only the ineligible ones are
    demoted). A group whose authoritative copy is eligible is left alone, so a re-run is a no-op.
    Each entry: fact_id (winner, None when only demoting), rule, company_id, group_size, value_min, value_max,
    demote (fact ids to demote)."""
    if not company_ids:
        return []
    rows = conn.execute(
        TAGMAP_CANDIDATES_SQL,
        {"company_ids": company_ids, "forms": list(AUTHORITATIVE_FORMS)},
    ).fetchall()
    dcml = _tag_map_dcml(conn, rows)
    faces = load_face_indexes(conn, sorted({r[1] for r in rows}))
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        groups[(r[1], r[2], r[3], r[4])].append(r)
    out = []
    for key, rs in groups.items():
        face = faces[key[0]]
        copies = [_row_copy(r, dcml, face) for r in rs]
        auth = [c for c in copies if c.authoritative]
        bad = [c.fact_id for c in auth if not c.eligible]
        sf = _group_statement_filing(rs, face)
        chosen = choose_tag_map_winner(copies, sf)
        auth_ids = {c.fact_id for c in auth}
        override = overrides_authoritative(chosen, auth_ids)
        if auth and not bad and not override:
            continue  # resolved by an eligible copy: leave it
        if override:
            bad = sorted(auth_ids)
        values = [c.value for c in copies]
        base = {
            "company_id": key[0],
            "group_size": len(copies),
            "value_min": min(values),
            "value_max": max(values),
            "demote": bad,
        }
        if not override and any(c.eligible for c in auth):
            out.append({**base, "fact_id": None, "rule": None})
            continue
        if chosen is None:
            continue  # no eligible copy at all: never blank a cell here
        out.append({**base, "fact_id": chosen[0], "rule": chosen[1]})
    return out


def apply_tag_map_promotions(conn: psycopg.Connection, plan: list[dict]) -> int:
    """Demote the planned ineligible authoritative copies (and their audit rows), then promote the planned winners
    (only rows still non-authoritative) with an audit row each, in the caller's transaction. Returns promotions."""
    if not plan:
        return 0
    demote = [i for p in plan for i in p.get("demote", [])]
    winners = [p for p in plan if p["fact_id"] is not None]
    with conn.cursor() as cur:
        if demote:
            cur.execute(
                "update core.fact set is_authoritative = false "
                "where id = any(%s) and is_authoritative returning id",
                (demote,),
            )
            emit_authority_flips(cur, [r[0] for r in cur.fetchall()])
            # Audit history stays (the table has one row per fact and no reason column): the old row is kept
            # with its numbers and its old rule wrapped into the demotion marker; a demoted fact with no row
            # gets one. Idempotent: an already-marked row is not wrapped twice.
            dem = [(i, p) for p in plan for i in p.get("demote", [])]
            cur.execute(
                """
                insert into core.fact_conflict_resolution (fact_id, rule, group_size, value_min, value_max)
                select * from unnest(%s::bigint[], %s::text[], %s::int[], %s::numeric[], %s::numeric[])
                on conflict (fact_id) do update
                    set rule = %s || ' (was ' || core.fact_conflict_resolution.rule || ')',
                        resolved_at = now()
                    where core.fact_conflict_resolution.rule not like %s
                """,
                (
                    [i for i, _ in dem],
                    [DEMOTED_RULE] * len(dem),
                    [p["group_size"] for _, p in dem],
                    [p["value_min"] for _, p in dem],
                    [p["value_max"] for _, p in dem],
                    DEMOTED_RULE,
                    DEMOTED_RULE + "%",
                ),
            )
        if not winners:
            return 0
        cur.execute(
            """
            with w as (
                select * from unnest(%s::bigint[], %s::text[], %s::int[], %s::numeric[], %s::numeric[])
                    as t(fact_id, rule, group_size, value_min, value_max)
            ),
            promoted as (
                update core.fact f set is_authoritative = true
                from w where f.id = w.fact_id and not f.is_authoritative
                returning f.id
            )
            insert into core.fact_conflict_resolution (fact_id, rule, group_size, value_min, value_max)
            select w.fact_id, w.rule, w.group_size, w.value_min, w.value_max
            from w join promoted p on p.id = w.fact_id
            on conflict (fact_id) do update
                set rule = excluded.rule, group_size = excluded.group_size,
                    value_min = excluded.value_min, value_max = excluded.value_max,
                    resolved_at = now()
            returning fact_id
            """,
            (
                [p["fact_id"] for p in winners],
                [p["rule"] for p in winners],
                [p["group_size"] for p in winners],
                [p["value_min"] for p in winners],
                [p["value_max"] for p in winners],
            ),
        )
        ids = [r[0] for r in cur.fetchall()]
        emit_authority_flips(cur, ids)
        return len(ids)


def tag_map_company_ids(conn: psycopg.Connection, company_ids: list[int]) -> list[int]:
    """The subset of company_ids with analytics.company_tag_map rows. [] unless rule company_tag_map.select@1
    is ON (SCROONER_RULES_ENABLED), and [] when the table is absent."""
    if not rule_enabled(RULE_COMPANY_TAG_MAP):
        return []
    if (
        conn.execute("select to_regclass('analytics.company_tag_map')").fetchone()[0]
        is None
    ):
        return []
    rows = conn.execute(
        "select distinct company_id from analytics.company_tag_map where company_id = any(%s)",
        (company_ids,),
    ).fetchall()
    return sorted(r[0] for r in rows)


def promote_tag_map_companies(conn: psycopg.Connection, company_ids: list[int]) -> int:
    if not company_ids:
        return 0
    promoted = apply_tag_map_promotions(
        conn, plan_tag_map_promotions(conn, company_ids)
    )
    conn.commit()
    return promoted


def _concept_ids(conn: psycopg.Connection, tags: list[tuple[str, str]]) -> list[int]:
    with conn.cursor() as cur:
        ids = []
        for taxonomy, tag in tags:
            cur.execute(
                "select id from core.concept where taxonomy = %s and tag = %s",
                (taxonomy, tag),
            )
            row = cur.fetchone()
            if row:
                ids.append(row[0])
        return ids


def promote_for_companies(
    conn: psycopg.Connection,
    company_ids: list[int],
    concept_ids: list[int],
    quarter_concept_ids: list[int],
) -> int:
    # Tag-map companies get the every-tag rule; the rest keep the six-tag rule below.
    tm_ids = tag_map_company_ids(conn, company_ids)
    promoted_tm = promote_tag_map_companies(conn, tm_ids)
    company_ids = [c for c in company_ids if c not in set(tm_ids)]
    if not company_ids:
        return promoted_tm
    with conn.cursor() as cur:
        cur.execute(
            PROMOTE_SQL,
            {
                "company_ids": company_ids,
                "concept_ids": concept_ids,
                "quarter_concept_ids": quarter_concept_ids,
                "min_days": FULL_YEAR_MIN_DAYS,
                "max_days": FULL_YEAR_MAX_DAYS,
                "q_min_days": QUARTER_MIN_DAYS,
                "q_max_days": QUARTER_MAX_DAYS,
                "rule": RULE,
                "rule_quarter": RULE_QUARTER,
                "fy_forms": list(eligible_forms()[0]),
                "quarter_forms": list(eligible_forms()[1]),
            },
        )
        promoted = cur.rowcount
        emit_authority_flips(cur, [r[0] for r in cur.fetchall()])
    conn.commit()
    return promoted + promoted_tm


def _promote_with_split(
    conn: psycopg.Connection,
    ciks: list[str],
    company_ids: list[int],
    concept_ids: list[int],
    quarter_concept_ids: list[int],
    totals: dict,
) -> psycopg.Connection:
    """Promote one batch; if it hits the pooler's hard statement_timeout
    (2 minutes, not overridable from the client -- see pipeline/CLAUDE.md),
    split the batch in half and retry, down to a single company, which is
    only then recorded as an error. A fixed batch size was wrong both ways:
    25 companies timed out on a busy database once quarters were added (every
    failed batch silently skipped its companies and the audit table stayed
    empty), while a safe-for-the-worst-case size would make the common case
    needlessly slow. Safe to retry: the statement is a single atomic update,
    so a cancelled batch changed nothing."""
    try:
        totals["promoted"] += promote_for_companies(
            conn, company_ids, concept_ids, quarter_concept_ids
        )
        totals["batches"] += 1
        return conn
    except psycopg.errors.QueryCanceled as exc:
        conn = safe_rollback(conn, stage="conflict_latest_filed", cik=ciks[0])
        if len(company_ids) > 1:
            totals["splits"] += 1
            mid = len(company_ids) // 2
            for lo, hi in ((0, mid), (mid, len(company_ids))):
                conn = _promote_with_split(
                    conn,
                    ciks[lo:hi],
                    company_ids[lo:hi],
                    concept_ids,
                    quarter_concept_ids,
                    totals,
                )
            return conn
        totals["errored"] += 1
        log_error(conn, "core.normalizer_error", ciks[0], "conflict_latest_filed", exc)
        return safe_rollback(conn, stage="conflict_latest_filed", cik=ciks[0])
    except Exception as exc:
        totals["errored"] += len(company_ids)
        log_error(conn, "core.normalizer_error", ciks[0], "conflict_latest_filed", exc)
        return safe_rollback(conn, stage="conflict_latest_filed", cik=ciks[0])


def resolve_latest_filed(conn: psycopg.Connection, ciks: set[str]) -> dict:
    """Promote the latest-filed fact for each unresolved group of the
    validated tags. Batched by company (index-backed); a batch that times out
    is split and retried, so a full population is many small statements,
    never one large one."""
    concept_ids = _concept_ids(conn, VALIDATED_TAGS)
    quarter_concept_ids = _concept_ids(conn, VALIDATED_QUARTER_TAGS)
    totals = {"considered": 0, "batches": 0, "splits": 0, "errored": 0, "promoted": 0}
    with conn.cursor() as cur:
        cur.execute(
            "select cik, id from core.company where cik = any(%s)", (sorted(ciks),)
        )
        company_id_by_cik = dict(cur.fetchall())
    # The six-tag rule needs its concepts to exist; tag-map companies (every-tag rule) do not.
    if not concept_ids and not tag_map_company_ids(
        conn, sorted(company_id_by_cik.values())
    ):
        return totals
    ordered = sorted(company_id_by_cik)
    totals["considered"] = len(ordered)
    batch_size = 10
    for i in range(0, len(ordered), batch_size):
        batch_ciks = ordered[i : i + batch_size]
        batch_ids = [company_id_by_cik[c] for c in batch_ciks]
        conn = _promote_with_split(
            conn, batch_ciks, batch_ids, concept_ids, quarter_concept_ids, totals
        )
    logger.info("conflict_latest_filed.done", rules=[RULE, RULE_QUARTER], **totals)
    return totals


# ---------------------------------------------------------------------------
# Retiring winners the ban makes ineligible (rule source.periodic_form_only@1)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Copy:
    fact_id: int
    value: Decimal
    form: str | None
    filing_date: object
    is_authoritative: bool
    is_derived: bool = False


BAN_VALUE_TO_BLANK = "value_to_blank"
BAN_VALUE_CHANGED = "value_changed"
BAN_VALUE_SAME = "value_same"


def new_winner(
    copies: Sequence[Copy], eligible: Sequence[str], old_winner_id: int
) -> Copy | None:
    """What PROMOTE_SQL would promote for this group once `old_winner_id` is
    demoted: the latest-filed ELIGIBLE copy, only if more than one copy exists,
    none is authoritative, the values differ, and the copies do not differ by
    sign alone. None = the group stays blank."""
    rest = [
        Copy(
            c.fact_id,
            c.value,
            c.form,
            c.filing_date,
            False if c.fact_id == old_winner_id else c.is_authoritative,
            c.is_derived,
        )
        for c in copies
        if not c.is_derived
    ]
    if len(rest) < 2 or any(c.is_authoritative for c in rest):
        return None
    values = [c.value for c in rest]
    if min(values) == max(values):
        return None
    mags = [abs(v) for v in values]
    if (
        any(v > 0 for v in values)
        and any(v < 0 for v in values)
        and min(mags) == max(mags)
    ):
        return None
    ordered = sorted(
        rest, key=lambda c: (c.form in eligible, c.filing_date, c.fact_id), reverse=True
    )
    top = ordered[0]
    return top if top.form in eligible else None


def classify_ban(
    copies: Sequence[Copy], eligible: Sequence[str], old_winner_id: int
) -> str:
    old = next(c for c in copies if c.fact_id == old_winner_id)
    new = new_winner(copies, eligible, old_winner_id)
    if new is None:
        return BAN_VALUE_TO_BLANK
    return BAN_VALUE_SAME if new.value == old.value else BAN_VALUE_CHANGED


WINNERS_NOT_ELIGIBLE_SQL = """
select r.fact_id, r.rule, fl.form
from core.fact_conflict_resolution r
join core.fact f on f.id = r.fact_id
join core.filing fl on fl.id = f.filing_id
where f.company_id = any(%(company_ids)s)
  and (   (r.rule = %(rule)s         and fl.form <> all(%(fy_forms)s))
       or (r.rule = %(rule_quarter)s and fl.form <> all(%(quarter_forms)s)))
order by r.fact_id
"""


def find_ineligible_winners(
    conn: psycopg.Connection, company_ids: Sequence[int]
) -> list[tuple[int, str, str]]:
    """Read-only: promotions already stored whose winner form the ban makes
    ineligible (8-K recasts, and the DEF 14A / DEFR14A residue of the 2026-10-18
    form fix). (fact_id, rule, form). Judged against the BAN lists, whatever the flag."""
    fy, quarter = eligible_forms(periodic_only=True)
    with conn.cursor() as cur:
        cur.execute(
            WINNERS_NOT_ELIGIBLE_SQL,
            {
                "company_ids": list(company_ids),
                "rule": RULE,
                "rule_quarter": RULE_QUARTER,
                "fy_forms": list(fy),
                "quarter_forms": list(quarter),
            },
        )
        return cur.fetchall()


def retire_ineligible_winners(
    conn: psycopg.Connection, winners: Sequence[tuple[int, str, str]], backup_path: Path
) -> dict[str, int]:
    """The only writer: demote these promoted facts and delete their audit rows,
    so the next conflict-latest-filed run promotes the best ELIGIBLE copy (or
    leaves the period blank). Needs a backup file that already holds every id;
    scoped by fact id only; does not commit."""
    ids = sorted({w[0] for w in winners})
    if not ids:
        return {"demoted": 0, "audit_rows_deleted": 0}
    if not backup_path.exists():
        raise FileNotFoundError(
            f"backup {backup_path} missing: refusing to retire winners"
        )
    backed = {
        json.loads(x)["fact_id"]
        for x in backup_path.read_text().splitlines()
        if x.strip()
    }
    if set(ids) - backed:
        raise ValueError(f"{len(set(ids) - backed)} winners are not in the backup")
    demoted = deleted = 0
    with conn.cursor() as cur:
        for i in range(0, len(ids), 5000):
            chunk = ids[i : i + 5000]
            cur.execute(
                "update core.fact set is_authoritative = false "
                "where id = any(%s) and is_authoritative returning id",
                (chunk,),
            )
            flipped = [r[0] for r in cur.fetchall()]
            demoted += len(flipped)
            emit_authority_flips(cur, flipped)
            cur.execute(
                "delete from core.fact_conflict_resolution where fact_id = any(%s)",
                (chunk,),
            )
            deleted += cur.rowcount
    return {"demoted": demoted, "audit_rows_deleted": deleted}


def write_winner_backup(
    conn: psycopg.Connection, winners: Sequence[tuple[int, str, str]], path: Path
) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with conn.cursor() as cur, path.open("w", encoding="utf-8") as fh:
        for fact_id, rule, form in winners:
            cur.execute(
                "select r.fact_id, r.rule, r.group_size, r.value_min, r.value_max, f.company_id, f.concept_id, f.unit_id, f.period_id, f.value "
                "from core.fact_conflict_resolution r join core.fact f on f.id = r.fact_id where r.fact_id = %s",
                (fact_id,),
            )
            row = cur.fetchone()
            cols = [c.name for c in cur.description]
            fh.write(
                json.dumps(
                    {**dict(zip(cols, row)), "form": form}, default=str, sort_keys=True
                )
                + "\n"
            )
            n += 1
    return n


# Only periodic reports hold authoritative facts (Dhairya 2026-11-12): a proxy statement's pay-versus-performance
# net income, an 8-K exhibit or a prospectus (424B) is a copy, never the source. 10-K / 10-Q, their amendments and
# transition reports, and the foreign annual forms.
AUTHORITATIVE_FORMS = tuple(sorted(set(ANNUAL_FORMS_ALL) | set(QUARTERLY_FORMS)))

DUPLICATE_AUTHORITATIVE_SQL = """
with g as (
    select company_id, concept_id, unit_id, period_id
    from core.fact
    where company_id = any(%(company_ids)s) and is_authoritative
    group by 1, 2, 3, 4 having count(*) > 1
)
select f.id, f.company_id, f.concept_id, f.unit_id, f.period_id, f.value, fl.accession_number,
       coalesce(ff.accepted, fl.filing_date::timestamptz), fl.filing_date, fl.is_amendment,
       fl.form = any(%(forms)s), c.tag, p.start_date, p.end_date, p.period_type, fl.form, fl.period_of_report
from g
join core.fact f using (company_id, concept_id, unit_id, period_id)
join core.filing fl on fl.id = f.filing_id
join core.concept c on c.id = f.concept_id
join core.period p on p.id = f.period_id
left join fsn.filing ff on ff.accession = fl.accession_number
where f.is_authoritative
order by f.company_id, f.concept_id, f.unit_id, f.period_id, f.id
"""


def demote_non_periodic(conn: psycopg.Connection, company_ids: list[int]) -> int:
    """Authoritative facts whose filing is not a periodic report become non-authoritative ("no authoritative fact"
    is a valid null; the row stays inspectable). Returns the count."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update core.fact f set is_authoritative = false
            from core.filing fl
            where fl.id = f.filing_id and f.company_id = any(%s) and f.is_authoritative
              and not (fl.form = any(%s))
            returning f.id
            """,
            (company_ids, list(AUTHORITATIVE_FORMS)),
        )
        ids = [r[0] for r in cur.fetchall()]
        emit_authority_flips(cur, ids)
        return len(ids)


def plan_duplicate_authoritative(
    conn: psycopg.Connection, company_ids: list[int]
) -> tuple[list[dict], list[int]]:
    """Groups holding MORE than one authoritative copy: one winner by the tag-map authority rules (precision class,
    else latest accepted; only periodic forms may win), every other copy demoted. A group with no eligible copy is
    demoted whole. Returns (winners to audit, fact ids to demote). Read only."""
    rows = conn.execute(
        DUPLICATE_AUTHORITATIVE_SQL,
        {"company_ids": company_ids, "forms": list(AUTHORITATIVE_FORMS)},
    ).fetchall()
    dcml = _tag_map_dcml(conn, rows)
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        groups[(r[1], r[2], r[3], r[4])].append(r)
    winners: list[dict] = []
    demote: list[int] = []
    for key, rs in groups.items():
        copies = [_row_copy(r, dcml) for r in rs]
        chosen = choose_tag_map_winner(copies)
        winner = chosen[0] if chosen else None
        demote += [c.fact_id for c in copies if c.fact_id != winner]
        if chosen:
            values = [c.value for c in copies]
            winners.append(
                {
                    "fact_id": winner,
                    "rule": chosen[1],
                    "company_id": key[0],
                    "group_size": len(copies),
                    "value_min": min(values),
                    "value_max": max(values),
                }
            )
    return winners, demote


def resolve_duplicate_authoritative(
    conn: psycopg.Connection, company_ids: list[int]
) -> dict[str, int]:
    """In the caller's transaction: periodic-only guard, then one authoritative copy per group (audited)."""
    non_periodic = demote_non_periodic(conn, company_ids)
    winners, demote = plan_duplicate_authoritative(conn, company_ids)
    if demote:
        with conn.cursor() as cur:
            cur.execute(
                "update core.fact set is_authoritative = false "
                "where id = any(%s) and is_authoritative returning id",
                (demote,),
            )
            emit_authority_flips(cur, [r[0] for r in cur.fetchall()])
    if winners:
        conn.execute(
            """
            insert into core.fact_conflict_resolution (fact_id, rule, group_size, value_min, value_max)
            select * from unnest(%s::bigint[], %s::text[], %s::int[], %s::numeric[], %s::numeric[])
            on conflict (fact_id) do update
                set rule = excluded.rule, group_size = excluded.group_size, value_min = excluded.value_min,
                    value_max = excluded.value_max, resolved_at = now()
            """,
            (
                [w["fact_id"] for w in winners],
                [w["rule"] for w in winners],
                [w["group_size"] for w in winners],
                [w["value_min"] for w in winners],
                [w["value_max"] for w in winners],
            ),
        )
    return {
        "non_periodic_demoted": non_periodic,
        "groups_resolved": len(winners),
        "duplicates_demoted": len(demote),
    }
