"""Writer for analytics.cell_display_state (migration 0130, founder approval 2026-11-17).

Input: the coverage export's rows (display and hide_class already set by top100_coverage.apply_display) plus the cells
the resolver puts OUT of a company's template. Output: one table row per (company, data point, period end, grain).
Dry run by default; --write-display-state on the coverage script writes. One transaction per company, a scoped
delete-then-insert by company_id (other companies are untouched), executemany in batches of at most BATCH rows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from scrooner_pipeline.common.cell_contract import base_name_sql
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper import top100_coverage as t100

OUT = "OUT"
BATCH = 5000
COLUMNS = (
    "company_id",
    "data_point",
    "period_end",
    "grain",
    "display",
    "hide_class",
    "evidence_accession",
    "evidence",
    "r_page",
    "resolver_version",
    "run_id",
)
# One-display-path plan 2026-11-22 step 2: a shown cell also carries its badge (metrics/registry.badge_for of the
# resolver step), its value and the canonical_fact row it shows. state_rows appends these after COLUMNS; the table gets
# them with migration 0140 (pending, not applied). The writer inserts COLUMNS only while the table lacks them.
BADGE_COLUMNS = ("badge", "value", "canonical_fact_id")
# True = write the badge columns whenever the table has them (write_display_state asks information_schema), and a SHOWN_VALUE
# cell without a badge is demoted to OPEN (demote_unbadged): the later badge_iff_shown CHECK (0142) requires a badge on every
# shown cell, so a shown cell that cannot name its step is OPEN work, never a row the database would refuse.
WRITE_BADGE_COLUMNS = True
# Reporting-currency decision 2026-12-25: the cell's native ISO currency (USD for a USD reporter), after the badge columns; the table
# gets it with migration 0150 (pending). state_rows always emits it; the writer writes it only while the table has it.
CURRENCY_COLUMNS = ("reporting_currency",)
# 0157 (pending): the filed value behind a re-based or scale-corrected shown value, and the split factor between the cell
# and the latest share basis. Same pattern: state_rows always emits them, the writer writes them only while the table has
# them. usd_value / usd_badge of 0157 belong to the USD layer's writer, not to this one.
EXTRA_COLUMNS = ("as_filed_value", "basis_factor")
NO_BADGE = "no_badge"
BADGE_TABLE_COLUMNS_SQL = (
    "select count(*) from information_schema.columns where table_schema = 'analytics' "
    "and table_name = 'cell_display_state' and column_name = any(%s)"
)
HIDDEN = (t100.HIDDEN_ROW, t100.HIDDEN_YEAR)
# the hide classes apply_display can assign (HIDE_ELIGIBLE's values plus HC_VERIFIED_ABSENT, which apply_display
# assigns directly for VERIFIED_ABSENT_HIDE data points); the table's CHECK holds the same set
HIDE_CLASSES = frozenset(
    {
        t100.HC_STRUCTURAL,
        t100.HC_COMBINED,
        t100.HC_PRE_FILING,
        t100.HC_VERIFIED_ABSENT,
        t100.HC_AFTER_TAX,
        t100.HC_NON_USD,
    }
)


def insert_sql(columns: tuple[str, ...] = COLUMNS) -> str:
    return (
        f"insert into analytics.cell_display_state ({', '.join(columns)}) "
        f"values ({', '.join(['%s'] * len(columns))})"
    )


INSERT_SQL = insert_sql()


def resolver_version(resolver_dir: Path = t100.RESOLVER_DIR) -> str | None:
    """resolver_version of the resolver output's first data row (per-company directory, else the newest single file),
    or None when there is no file."""
    return rf.resolver_version(resolver_dir)


def resolver_versions(resolver_dir: Path = t100.RESOLVER_DIR) -> dict[str, str]:
    """ticker -> resolver_version of that company's own resolver file (a refresh leaves a mixed-version directory)."""
    return rf.resolver_versions(resolver_dir)


def grain_of(data_point: str) -> str:
    return "I" if data_point in t100.INSTANT_DPS else "FY"


def row_grain(r: Mapping[str, Any]) -> str:
    """The cell's grain: a quarter row names its own (_grain 'Q', top100_coverage.build_quarter_rows); an export row is
    FY or I by its data point."""
    return str(r.get("_grain") or grain_of(r["data_point"]))


def _evidence_accession(r: dict[str, Any], disp: str) -> str | None:
    if disp in HIDDEN:
        return (
            r.get("_oc_accession")
            or r.get("_first_presenting")
            or r.get("accession")
            or None
        )
    return r.get("accession") or None


def _shown_fields(r: dict[str, Any], disp: str) -> tuple:
    if disp != t100.SHOWN_VALUE:
        return (None, None, None)
    sv = r.get("shown_value")
    return (
        r.get("_badge") or None,
        Decimal(str(sv)) if sv not in (None, "") else None,
        r.get("_canonical_fact_id"),
    )


# founder rule: every cell is a value or a visible, evidenced reason. An OPEN cell whose route set no evidence or reason
# text (the plain `else: OPEN` of apply_display, a hidden row reopened because a filing prints the line, a REASON left
# open because its row shows a value) used to be written with evidence NULL: 18,873 cells at 1,670 companies on
# 2026-12-21. open_reason names why from the cell's own class, reason code, verdict and value. Pure.
OPEN_REASON_BY_CLASS = {
    "BLANK": "blank",
    "UNCHECKED": "unproven_value",
    "DISAGREE": "proof_disagrees",
    "HELD": "held",
    "REASON": "reason_not_hideable",
    "DERIVED": "derived_not_shown",
    "PROVEN": "proven_not_shown",
}


def open_reason(r: Mapping[str, Any]) -> str:
    """The specific reason an OPEN cell is open, never empty: '<kind>[:<reason_code>]: <why>'. Pure."""
    cls = str(r.get("class") or "")
    code = str(r.get("reason_code") or "")
    kind = OPEN_REASON_BY_CLASS.get(cls, "open")
    head = f"{kind}:{code}" if code else kind
    val = str(r.get("shown_value") or "")
    verdict = str(r.get("proof_verdict") or r.get("verdict") or "")
    acc = str(r.get("accession") or "")
    if cls == "UNCHECKED":
        why = (
            f"value {val or '(none served)'} has no PROVEN verdict at the current rule version "
            f"(latest verdict {verdict or 'none: no proof row'})"
        )
    elif cls == "DISAGREE":
        why = f"the proof's verdict is DISAGREE on value {val or '(none served)'}; shown only once the proof agrees"
    elif cls == "BLANK":
        why = (
            "nothing served and no evidenced reason"
            + (f" (docmap {r.get('docmap_status')})" if r.get("docmap_status") else "")
            + (
                "; a filing presenting the period prints the line"
                if r.get("_family_hit")
                else ""
            )
        )
    elif cls == "REASON":
        why = (
            f"the stored reason {code or '(no code)'} is not a hide class for this cell"
            + (
                "; a filing presenting the period prints the line"
                if r.get("_family_hit")
                else ""
            )
            + (
                "; the row shows a value in another year"
                if code in t100.NOT_PRESENTED_CODES
                else ""
            )
        )
    elif cls == "HELD":
        why = "the value is held back by a pipeline check"
    else:
        why = f"class {cls or '(none)'} value {val or '(none)'} has no shown route"
    return f"{head}: {why}" + (f" [{acc}]" if acc else "")


def _extra_fields(r: dict[str, Any], disp: str) -> tuple:
    if disp != t100.SHOWN_VALUE:
        return (None, None)
    filed = r.get("_filed_value")
    return (
        Decimal(str(filed)) if filed not in (None, "") else None,
        r.get("_basis_factor"),
    )


def state_rows(
    rows: Iterable[dict[str, Any]],
    out_rows: Iterable[dict[str, Any]],
    run_id: str,
    version: str | Mapping[str, str] | None,
) -> list[tuple]:
    """Table rows (tuples in COLUMNS + BADGE_COLUMNS + CURRENCY_COLUMNS + EXTRA_COLUMNS order). A cell present twice for one key keeps the last (the key is
    the PK). hide_class is set exactly for hidden cells; a hidden cell whose class is outside HIDE_ELIGIBLE raises.
    badge, value and canonical_fact_id are set only on a SHOWN_VALUE cell (badge None when attach_badges could not
    name one step: recorded, not enforced, until the shown_cell switch)."""
    eligible = HIDE_CLASSES
    out: dict[tuple, tuple] = {}
    pairs = [(r, r["display"]) for r in rows] + [(r, OUT) for r in out_rows]
    for r, disp in pairs:
        hc = (r.get("hide_class") or None) if disp in HIDDEN else None
        if disp in HIDDEN and hc not in eligible:
            raise ValueError(
                f"hidden cell without an eligible hide class: {r['ticker']} {r['data_point']} {r['period_end']} {hc!r}"
            )
        key = (
            r["company_id"],
            r["data_point"],
            r["period_end"],
            row_grain(r),
        )
        evidence = (
            # a shown cell carries no evidence text, except the parts of a quarter derived by subtraction
            (r.get("_shown_evidence") or "" if disp == t100.SHOWN_VALUE else "")
            if disp in (t100.SHOWN_VALUE, OUT)
            else (
                r.get("evidence")
                or r.get("reason")
                or (open_reason(r) if disp == t100.OPEN else "")
            )
        )
        out[key] = (
            *key,
            disp,
            hc,
            None if disp == OUT else _evidence_accession(r, disp),
            evidence or None,
            None if disp == OUT else (r.get("r_page") or None),
            version.get(r["ticker"]) or version.get("")
            if isinstance(version, Mapping)
            else version,
            run_id,
            *_shown_fields(r, disp),
            r.get("_native_currency") or None,
            *_extra_fields(r, disp),
        )
    return list(out.values())


def demote_unbadged(table_rows: list[tuple]) -> tuple[list[tuple], int]:
    """A SHOWN_VALUE row whose badge is None becomes an OPEN row with the reason `no_badge` (and no badge, value or fact id):
    no SHOWN row is ever written without a badge. Rows are COLUMNS + BADGE_COLUMNS tuples. Returns (rows, demoted count). Pure."""
    i_disp, i_hc, i_ev, i_badge = (
        COLUMNS.index("display"),
        COLUMNS.index("hide_class"),
        COLUMNS.index("evidence"),
        len(COLUMNS),
    )
    out: list[tuple] = []
    n = 0
    for t in table_rows:
        if t[i_disp] == t100.SHOWN_VALUE and t[i_badge] is None:
            r = list(t)
            r[i_disp], r[i_hc] = t100.OPEN, None
            r[i_ev] = (
                f"{NO_BADGE}: the resolver step of the shown value names no badge; the cell is open work, not a shown value"
            )
            r[i_badge : i_badge + len(BADGE_COLUMNS)] = [None] * len(
                BADGE_COLUMNS
            )  # the currency column stays
            t = tuple(r)
            n += 1
        out.append(t)
    return out, n


def currency_column_present(conn: Any) -> bool:
    """True when analytics.cell_display_state has reporting_currency (migration 0150 applied)."""
    with conn.cursor() as cur:
        cur.execute(BADGE_TABLE_COLUMNS_SQL, (list(CURRENCY_COLUMNS),))
        return cur.fetchone()[0] == len(CURRENCY_COLUMNS)


def extra_columns_present(conn: Any) -> bool:
    """True when analytics.cell_display_state has as_filed_value and basis_factor (migration 0157 applied)."""
    with conn.cursor() as cur:
        cur.execute(BADGE_TABLE_COLUMNS_SQL, (list(EXTRA_COLUMNS),))
        return cur.fetchone()[0] == len(EXTRA_COLUMNS)


def badge_columns_present(conn: Any) -> bool:
    """True when analytics.cell_display_state has the badge columns (migration 0140 applied)."""
    with conn.cursor() as cur:
        cur.execute(BADGE_TABLE_COLUMNS_SQL, (list(BADGE_COLUMNS),))
        return cur.fetchone()[0] == len(BADGE_COLUMNS)


NO_REGISTRY_PREFIX = "shown value fits no registry step"
QUEUE_TABLE_SQL = "select to_regclass('ops.exception_queue') is not null"


class Written(dict):
    """{company_id: rows written}, plus .demoted (cell keys demote_unbadged turned OPEN) and .queued (exception rows upserted)."""

    demoted: list[tuple]
    queued: int
    served: int  # analytics.shown_cell_store rows written (0143), 0 while the table does not exist
    quarters_skipped: int  # grain Q rows not written because the grain CHECK lacks 'Q' (0144 not applied)
    cert_invalidated: int  # certificate cells stamped invalid right after their company's rewrite (0141/0146)


QUARTER_GRAIN = "Q"
GRAIN_CHECK_NAME = "cell_display_state_grain_check"
GRAIN_CHECK_SQL = (
    "select pg_get_constraintdef(oid) from pg_constraint "
    "where conrelid = 'analytics.cell_display_state'::regclass and conname = %s"
)


def quarter_grain_allowed(conn: Any) -> bool:
    """True when cell_display_state's grain CHECK admits 'Q' (migration 0144 applied)."""
    with conn.cursor() as cur:
        cur.execute(GRAIN_CHECK_SQL, (GRAIN_CHECK_NAME,))
        row = cur.fetchone()
    return bool(row) and "'Q'" in str(row[0])


def queue_rows(
    table_rows: list[tuple], demoted_keys: set[tuple] | frozenset[tuple] = frozenset()
) -> list[Any]:
    """One OPEN exception_queue Row (exception_queue's own Row, key and cell_key shape as live_open_rows) for every cell the
    writer turned OPEN for want of a badge: a demoted SHOWN cell (family DEMOTED:no_badge) and a no_registry_step cell
    (family DEMOTED:no_registry_step:<badge issue>, from the evidence text attach_badges wrote). Owner resolver. Pure."""
    from scrooner_pipeline.certification.exception_queue import Row

    i = {c: COLUMNS.index(c) for c in COLUMNS}
    out = []
    for t in table_rows:
        if t[i["display"]] != t100.OPEN:
            continue
        key = (
            t[i["company_id"]],
            t[i["data_point"]],
            t[i["period_end"]],
            t[i["grain"]],
        )
        ev = t[i["evidence"]] or ""
        if key in demoted_keys:
            family = f"DEMOTED:{NO_BADGE}"
        elif ev.startswith(NO_REGISTRY_PREFIX):
            issue = ev.split(":", 1)[1].strip() if ":" in ev else ""
            family = f"DEMOTED:no_registry_step:{issue.split(':', 1)[0] or 'none'}"
        else:
            continue
        cid, dp, pend, grain = key
        out.append(
            Row(
                idempotency_key=f"OPEN|{cid}|{dp}|{grain}|{pend}",
                kind="OPEN",
                cell_key=f"{dp}|{grain}|{pend}",
                root_cause_family=family,
                owner_lane="resolver",
                company_id=int(cid),
                data_point=dp,
                period_end=str(pend),
                detail=ev[:500] or None,
                source_path="cell_display_state.write_display_state",
                evidence_locator=t[i["evidence_accession"]],
            )
        )
    return out


def quarter_instant_keys(rows: Iterable[Mapping[str, Any]]) -> frozenset[tuple]:
    """Table keys (company, data point, period end, 'I') of the quarter-end balance-sheet cells (_quarter_instant):
    grain I rows that belong to the quarter view and wait for 0144 with the Q rows. Pure."""
    return frozenset(
        (r["company_id"], r["data_point"], r["period_end"], row_grain(r))
        for r in rows
        if r.get("_quarter_instant")
    )


INVALIDATE_CERTS_SQL = "select analytics.invalidate_display_cell_certificates(%s)"


def invalidate_function_exists(conn: Any) -> bool:
    """True when analytics.invalidate_display_cell_certificates(bigint) exists (0132+; 0141 display/accession, 0146 value)."""
    with conn.cursor() as cur:
        cur.execute(
            "select to_regprocedure('analytics.invalidate_display_cell_certificates(bigint)') is not null"
        )
        return bool(cur.fetchone()[0])


def write_display_state(
    conn: Any,
    table_rows: list[tuple],
    with_badges: bool | None = None,
    quarter_keys: frozenset[tuple] | set[tuple] = frozenset(),
) -> Written:
    """Scoped delete-then-insert, one transaction per company. Returns {company_id: rows written} (a Written dict).
    The caller passes a connection that is not read-only. Writes COLUMNS, plus BADGE_COLUMNS when with_badges (default:
    WRITE_BADGE_COLUMNS and the table has them, i.e. migration 0140 is applied). With the badge columns a SHOWN cell without
    a badge is demoted to OPEN first (demote_unbadged). Every demoted cell, and every no_registry_step OPEN cell, gets an
    OPEN ops.exception_queue row (exception_queue.UPSERT) in the same company transaction, so no demotion is silent.
    With the badge columns and analytics.shown_cell_store (0143), the company's serving rows are rewritten in that same
    transaction (refresh_store_rows), so a page never reads display rows and serving rows from different writes.
    Quarter rows (grain Q, and the quarter-end instants named by `quarter_keys`, quarter_instant_keys) are written only
    when the grain CHECK admits Q (0144): the quarter view switches on in one step. Otherwise they are dropped and counted
    in .quarters_skipped."""
    from scrooner_pipeline.certification import exception_queue as eq

    if with_badges is None:
        with_badges = WRITE_BADGE_COLUMNS and badge_columns_present(conn)
    # grain Q needs pending 0144 (the grain CHECK admits 'Q'); until it is applied the quarter rows are not written, so the
    # FY and I rows of the same company transaction never fail on the CHECK
    skipped = 0

    def _is_quarter(t: tuple) -> bool:
        return t[3] == QUARTER_GRAIN or tuple(t[:4]) in quarter_keys

    if any(_is_quarter(t) for t in table_rows) and not quarter_grain_allowed(conn):
        kept = [t for t in table_rows if not _is_quarter(t)]
        skipped = len(table_rows) - len(kept)
        table_rows = kept
    demoted: list[tuple] = []
    if with_badges:
        before = table_rows
        table_rows, _n = demote_unbadged(table_rows)
        iD, nk = COLUMNS.index("display"), 4
        demoted = [
            (a[0], a[1], a[2], a[3])
            for a, b in zip(before, table_rows)
            if a[iD] == t100.SHOWN_VALUE and b[iD] == t100.OPEN
        ]
    with conn.cursor() as cur:
        cur.execute(QUEUE_TABLE_SQL)
        has_queue = cur.fetchone()[0]
    # the serving rows (0143) need the badge columns; they move with the display rows in one company transaction
    has_store = with_badges and store_exists(conn)
    qrows = queue_rows(table_rows, set(demoted)) if has_queue else []
    q_by: dict[int, list[Any]] = {}
    for q in qrows:
        q_by.setdefault(q.company_id, []).append(q)
    with_currency = with_badges and currency_column_present(conn)
    cols = (
        COLUMNS
        + (BADGE_COLUMNS if with_badges else ())
        + (CURRENCY_COLUMNS if with_currency else ())
        + (EXTRA_COLUMNS if with_currency and extra_columns_present(conn) else ())
    )
    sql = insert_sql(cols)
    table_rows = [t[: len(cols)] for t in table_rows]
    by_company: dict[int, list[tuple]] = {}
    for t in table_rows:
        by_company.setdefault(t[0], []).append(t)
    written = Written()
    written.demoted, written.queued, written.served = demoted, 0, 0
    written.quarters_skipped = skipped
    written.cert_invalidated = 0
    has_invalidate = invalidate_function_exists(conn)
    for cid, rs in sorted(by_company.items()):
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "delete from analytics.cell_display_state where company_id = %s",
                (cid,),
            )
            for i in range(0, len(rs), BATCH):
                cur.executemany(sql, rs[i : i + BATCH])
            qs = q_by.get(cid, [])
            if qs:
                cur.executemany(eq.UPSERT, [eq._params(q) for q in qs])
                written.queued += len(qs)
            if has_store:
                written.served += refresh_store_rows(cur, cid)
        written[cid] = len(rs)
        if has_invalidate:
            # right after the company's rewrite, in its own transaction: a certified cell whose display, accession or VALUE
            # changed (0146, same accession: MA other income 2026-12-25) stops being certified; never by hand
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(INVALIDATE_CERTS_SQL, (cid,))
                written.cert_invalidated += cur.fetchone()[0] or 0
    return written


# ---- Migration 0135 DRAFT (one-display-path plan 2026-11-22, section 4 and step 3) ----------------------------------
# PROPOSED, NOT CLAIMED in doc 53 and NOT a migration file: 0135 needs the founder's typed words and waits for 0133.
# The SQL is rendered here so the badge CHECK can never drift from metrics/registry.BADGE_KINDS: the 0135 author writes
# `python -c "from scrooner_pipeline.mapper.cell_display_state import proposed_0135_sql; print(proposed_0135_sql())"`
# into pipeline/db/pending/0135_shown_cell_badges.sql, and tests/unit/test_shown_cell_migration_draft.py then holds
# that file's CHECK equal to BADGE_KINDS. The iff CHECK is NOT VALID: rows written before 0135 have no badge until the
# next export rewrites the company.
BADGE_CHECK_NAME = "cell_display_state_badge_kind_check"
# a NOT_PRESENTED proof counts as a zero input only on a row hidden because the line is evidenced absent (never a
# pre-filing year and never a combined line: those are not zeros)
ZERO_HIDE_CLASSES = (t100.HC_STRUCTURAL, t100.HC_VERIFIED_ABSENT)


def badge_check_sql() -> str:
    """CHECK body for cell_display_state.badge rendered from BADGE_KINDS: a plain kind exactly, a `kind:` with text."""
    from scrooner_pipeline.metrics.registry import BADGE_KINDS

    plain = ", ".join(f"'{k}'" for k in BADGE_KINDS if not k.endswith(":"))
    kinds = "|".join(k[:-1] for k in BADGE_KINDS if k.endswith(":"))
    return f"badge is null or badge in ({plain}) or badge ~ '^({kinds}):.*[^[:space:]]'"


def badge_kinds_in_check(sql: str) -> tuple[str, ...] | None:
    """The badge kinds a migration's cell_display_state badge CHECK admits, in BADGE_KINDS form (plain kinds, then
    `kind:` prefixes), or None when the SQL has no such CHECK. The drift test parses every migration with this."""
    import re

    m = re.search(
        rf"{BADGE_CHECK_NAME}\s+check\s*\(\s*badge is null or badge in \(([^)]*)\) or badge ~ '\^\(([^)]*)\):",
        sql,
    )
    if not m:
        return None
    plain = tuple(re.findall(r"'([^']+)'", m.group(1)))
    return plain + tuple(f"{k}:" for k in m.group(2).split("|"))


SHOWN_CELL_VIEW_SQL = f"""create or replace view analytics.shown_cell as
with latest_proof as (
    select distinct on (company_id, data_point_name, period_grain, period_start, period_end)
           id as proof_id, company_id, data_point_name, period_grain, period_start, period_end, verdict, shown_value
    from analytics.cell_proof
    where basis = 'latest'
    order by company_id, data_point_name, period_grain, period_start, period_end, proved_at desc, id desc
), latest_base_proof as (
    -- a base row and its `<dp>_resolved` row are ONE cell (the exceptions queue's rule, common/cell_contract.base_name_sql):
    -- most NOT_PRESENTED proofs are named <dp>_resolved (MRK, BMY: 67 of 80)
    select distinct on (company_id, {base_name_sql("data_point_name")}, period_grain, period_start, period_end)
           id as proof_id, company_id, {base_name_sql("data_point_name")} as data_point_name, period_grain, period_start,
           period_end, verdict, shown_value
    from analytics.cell_proof
    where basis = 'latest'
    order by company_id, {base_name_sql("data_point_name")}, period_grain, period_start, period_end, proved_at desc, id desc
)
select d.company_id, d.data_point, d.period_end, d.grain, 'value'::text as cell_state,
       f.canonical_concept_id, c.name as concept_name, f.period_id, p.start_date, p.fiscal_period, p.period_type,
       f.value, f.source_fact_ids, d.badge, d.evidence_accession, d.r_page, lp.proof_id, lp.verdict
from analytics.cell_display_state d
join analytics.canonical_fact f
  on f.id = d.canonical_fact_id and f.company_id = d.company_id and f.value = d.value
join analytics.canonical_concept c on c.id = f.canonical_concept_id
join core.period p on p.id = f.period_id
join latest_proof lp
  on lp.company_id = d.company_id and lp.data_point_name = c.name and lp.period_grain = d.grain
 and lp.period_start = p.start_date and lp.period_end = p.end_date
where d.display = 'SHOWN_VALUE' and lp.verdict = 'PROVEN' and lp.shown_value = f.value
union all
select d.company_id, d.data_point, d.period_end, d.grain, 'not_presented'::text as cell_state,
       c.id, c.name, p.id, p.start_date, p.fiscal_period, p.period_type,
       null::numeric, '{{}}'::bigint[], null::text, d.evidence_accession, d.r_page, lp.proof_id, lp.verdict
from analytics.cell_display_state d
join analytics.canonical_concept c on c.name = d.data_point
join latest_base_proof lp
  on lp.company_id = d.company_id and lp.data_point_name = d.data_point and lp.period_grain = d.grain
 and lp.period_end = d.period_end
join core.period p
  on p.company_id = d.company_id and p.start_date = lp.period_start and p.end_date = lp.period_end
 and p.period_type = case d.grain when 'I' then 'instant' else 'duration' end
where d.display = 'HIDDEN_ROW' and d.hide_class in ({", ".join(f"'{h}'" for h in ZERO_HIDE_CLASSES)})
  and lp.verdict = 'NOT_PRESENTED'"""


def proposed_0135_sql() -> str:
    """The full proposed 0135 (plan section 4): badge/value/canonical_fact_id on cell_display_state with their CHECKs,
    metric_value.badge, and the analytics.shown_cell view. Rollback: drop view analytics.shown_cell; drop the four
    columns."""
    return f"""-- 0140_shown_cell_badges (rendered by cell_display_state.proposed_0135_sql(); depends on 0130 and 0133; adds the `restated` kind, decision 12)
-- Apply order: this file is safe beside the current writer (no badge_iff_shown here; that CHECK is 0142, applied only after
-- the writer, which writes the badge columns and demotes an unbadged SHOWN cell to OPEN, has run clean).
-- ROLLBACK: drop view analytics.shown_cell; alter table analytics.metric_value drop column badge;
--           alter table analytics.cell_display_state drop column badge, drop column value, drop column canonical_fact_id;
-- canonical_fact_id has no foreign key on purpose: the loader replaces analytics.canonical_fact rows per company (delete then
-- insert), so a FK would block every reload or force cascading deletes of display rows. analytics.shown_cell joins
-- f.id = d.canonical_fact_id and f.value = d.value, so a stale id or a changed value drops the cell from the view (fail closed).
alter table analytics.cell_display_state
    add column if not exists badge text,
    add column if not exists value numeric,
    add column if not exists canonical_fact_id bigint;
alter table analytics.cell_display_state add constraint {BADGE_CHECK_NAME}
    check ({badge_check_sql()});
alter table analytics.cell_display_state add constraint cell_display_state_value_only_shown
    check (display = 'SHOWN_VALUE' or (value is null and canonical_fact_id is null));
alter table analytics.metric_value add column if not exists badge text;
{SHOWN_CELL_VIEW_SQL};
"""


def proposed_0142_sql() -> str:
    """0142: the badge-iff-shown CHECK, applied only after the writer has run clean on 0140 (every SHOWN cell badged, an unbadged
    one demoted to OPEN). NOT VALID: existing rows are skipped, every new write is checked."""
    return """-- 0142_badge_iff_shown (rendered by cell_display_state.proposed_0142_sql(); depends on 0140 and a clean writer run)
-- ROLLBACK: alter table analytics.cell_display_state drop constraint cell_display_state_badge_iff_shown;
alter table analytics.cell_display_state add constraint cell_display_state_badge_iff_shown
    check ((badge is not null) = (display = 'SHOWN_VALUE')) not valid;
"""


# ---- Migration 0143: analytics.shown_cell_store, the serving table (launch item 4, 2026-12-21) ----------------------
# The 0140 view computed every read live: a DISTINCT ON over analytics.cell_proof (6M rows, 8 GB) plus nested-loop joins
# to canonical_fact, core.period and cell_display_state. One company took 340-625 ms (EXPLAIN ANALYZE, 2026-12-21:
# 440k buffer hits, 340k of them in cell_display_state probed by (company_id, grain) only, 2,541 loops); count(*) over
# all companies sorted all of cell_proof and ran past 170 s. The writer now fills this table in the SAME company
# transaction as cell_display_state (SHOWN_CELL_STORE_REFRESH_SQL: the 0140 view's logic scoped to one company, proofs
# read once into a materialized CTE: 50-110 ms per company at write time), and the proof runner refreshes a company
# after it writes its proofs. analytics.shown_cell becomes a thin view over the table with a fail-closed guard per row:
# the proof row it was built from is unchanged (id, proved_at, verdict, shown value), no newer latest proof exists for
# the same cell key, and the canonical_fact row still has the shown id and value. A stale row drops out, never serves.
SHOWN_CELL_STORE = "analytics.shown_cell_store"
STORE_TABLE_SQL = f"select to_regclass('{SHOWN_CELL_STORE}') is not null"
# the view's 18 columns, in the 0140 order (create or replace view keeps them), then the store's own guard columns
VIEW_COLUMNS = (
    "company_id",
    "data_point",
    "period_end",
    "grain",
    "cell_state",
    "canonical_concept_id",
    "concept_name",
    "period_id",
    "start_date",
    "fiscal_period",
    "period_type",
    "value",
    "source_fact_ids",
    "badge",
    "evidence_accession",
    "r_page",
    "proof_id",
    "verdict",
)
STORE_GUARD_COLUMNS = (
    "canonical_fact_id",
    "proof_names",
    "proof_proved_at",
    "proof_shown_value",
)
STORE_COLUMNS = VIEW_COLUMNS + STORE_GUARD_COLUMNS


def base_group_sql(col: str) -> str:
    """SQL text[] of every proof data_point_name whose base_name_sql is the base name in `col` (its exact inverse): the
    base itself unless it ends in `_resolved` (that name's base is shorter), `<base>_resolved` unless that is
    revenue_sanity_resolved (whose base is revenue), and revenue_sanity_resolved for revenue."""
    return (
        f"array_remove(array[case when {col} !~ '_resolved$' then {col} end, "
        f"case when {col} <> 'revenue_sanity' then {col} || '_resolved' end, "
        f"case when {col} = 'revenue' then 'revenue_sanity_resolved' end], null)"
    )


# The 0140 view's two branches for ONE company (%(cid)s), plus the guard columns. Proofs are read once (company index)
# into a materialized CTE; the planner then hash-joins ~2.5k proof rows instead of nested-looping over them.
SHOWN_CELL_COMPUTE_SQL = f"""with proofs as materialized (
    select id, data_point_name, {base_name_sql("data_point_name")} as base_name, period_grain, period_start, period_end,
           verdict, shown_value, proved_at
    from analytics.cell_proof
    where company_id = %(cid)s and basis = 'latest'
), latest_proof as (
    select distinct on (data_point_name, period_grain, period_start, period_end) *
    from proofs
    order by data_point_name, period_grain, period_start, period_end, proved_at desc, id desc
), latest_base_proof as (
    select distinct on (base_name, period_grain, period_start, period_end) *
    from proofs
    order by base_name, period_grain, period_start, period_end, proved_at desc, id desc
), d as materialized (
    select * from analytics.cell_display_state where company_id = %(cid)s
)
select d.company_id, d.data_point, d.period_end, d.grain, 'value'::text as cell_state,
       f.canonical_concept_id, c.name as concept_name, f.period_id, p.start_date, p.fiscal_period, p.period_type,
       f.value, f.source_fact_ids, d.badge, d.evidence_accession, d.r_page, lp.id as proof_id, lp.verdict,
       f.id as canonical_fact_id, array[lp.data_point_name] as proof_names, lp.proved_at as proof_proved_at,
       lp.shown_value as proof_shown_value
from d
join analytics.canonical_fact f
  on f.id = d.canonical_fact_id and f.company_id = d.company_id and f.value = d.value
join analytics.canonical_concept c on c.id = f.canonical_concept_id
join core.period p on p.id = f.period_id
join latest_proof lp
  on lp.data_point_name = c.name and lp.period_grain = d.grain
 and lp.period_start = p.start_date and lp.period_end = p.end_date
where d.display = 'SHOWN_VALUE' and lp.verdict = 'PROVEN' and lp.shown_value = f.value
union all
select d.company_id, d.data_point, d.period_end, d.grain, 'not_presented'::text as cell_state,
       c.id, c.name, p.id, p.start_date, p.fiscal_period, p.period_type,
       null::numeric, '{{}}'::bigint[], null::text, d.evidence_accession, d.r_page, lp.id, lp.verdict,
       null::bigint, {base_group_sql("d.data_point")}, lp.proved_at, lp.shown_value
from d
join analytics.canonical_concept c on c.name = d.data_point
join latest_base_proof lp
  on lp.base_name = d.data_point and lp.period_grain = d.grain and lp.period_end = d.period_end
join core.period p
  on p.company_id = d.company_id and p.start_date = lp.period_start and p.end_date = lp.period_end
 and p.period_type = case d.grain when 'I' then 'instant' else 'duration' end
where d.display = 'HIDDEN_ROW' and d.hide_class in ({", ".join(f"'{h}'" for h in ZERO_HIDE_CLASSES)})
  and lp.verdict = 'NOT_PRESENTED'"""

SHOWN_CELL_STORE_DELETE_SQL = (
    f"delete from {SHOWN_CELL_STORE} where company_id = %(cid)s"
)
SHOWN_CELL_STORE_REFRESH_SQL = f"insert into {SHOWN_CELL_STORE} ({', '.join(STORE_COLUMNS)})\n{SHOWN_CELL_COMPUTE_SQL}"

# The serving view: the store's rows that still match the live proof and fact (fail closed). Every probe is an index
# lookup: cell_proof_pkey, the cell_proof unique key (company, name, grain, start, end, basis, rule_id) and
# canonical_fact's primary key, so a one-company read touches only that company's store rows.
SHOWN_CELL_STORE_VIEW_SQL = f"""create or replace view analytics.shown_cell as
select {", ".join(f"s.{c}" for c in VIEW_COLUMNS)}
from {SHOWN_CELL_STORE} s
join analytics.cell_proof q
  on q.id = s.proof_id and q.proved_at = s.proof_proved_at and q.verdict = s.verdict and q.basis = 'latest'
 and q.shown_value is not distinct from s.proof_shown_value
where (s.cell_state <> 'value'
       or exists (select 1 from analytics.canonical_fact f
                  where f.id = s.canonical_fact_id and f.company_id = s.company_id and f.value = s.value))
  and not exists (select 1 from analytics.cell_proof n
                  where n.company_id = s.company_id and n.data_point_name = any(s.proof_names)
                    and n.period_grain = s.grain and n.period_start = s.start_date and n.period_end = s.period_end
                    and n.basis = 'latest' and (n.proved_at, n.id) > (s.proof_proved_at, s.proof_id))"""


def store_exists(conn: Any) -> bool:
    """True when analytics.shown_cell_store exists (migration 0143 applied)."""
    with conn.cursor() as cur:
        cur.execute(STORE_TABLE_SQL)
        return bool(cur.fetchone()[0])


def _with_0157(sql: str, old: str, new: str) -> str:
    assert sql.count(old) == 1, old
    return sql.replace(old, new)


# 0157: the served value is the shown one (re-based / scale corrected) and the fact must still hold the filed value
STORE_0157_COLUMNS = (
    "usd_value",
    "usd_badge",
    "basis_factor",
    "reporting_currency",
    "as_filed_value",
)
_compute_0157 = _with_0157(
    SHOWN_CELL_COMPUTE_SQL,
    "f.value, f.source_fact_ids, d.badge",
    "d.value, f.source_fact_ids, d.badge",
)
_compute_0157 = _with_0157(
    _compute_0157,
    "f.company_id = d.company_id and f.value = d.value\n",
    "f.company_id = d.company_id and f.value = coalesce(d.as_filed_value, d.value)\n",
)
_compute_0157 = _with_0157(
    _compute_0157,
    "lp.shown_value as proof_shown_value\n",
    "lp.shown_value as proof_shown_value, "
    + ", ".join(f"d.{c}" for c in STORE_0157_COLUMNS)
    + "\n",
)
_compute_0157 = _with_0157(
    _compute_0157,
    "lp.proved_at, lp.shown_value\n",
    "lp.proved_at, lp.shown_value, null::numeric, null::text, null::numeric, null::text, null::numeric\n",
)
SHOWN_CELL_STORE_REFRESH_0157_SQL = f"insert into {SHOWN_CELL_STORE} ({', '.join(STORE_COLUMNS + STORE_0157_COLUMNS)})\n{_compute_0157}"
STORE_0157_PRESENT_SQL = (
    "select count(*) from information_schema.columns where table_schema = 'analytics' "
    "and table_name = 'shown_cell_store' and column_name = 'as_filed_value'"
)


def refresh_store_rows(cur: Any, company_id: int) -> int:
    """Rewrite one company's serving rows inside the caller's transaction (delete then one insert-select). Returns the
    rows written. The caller owns the transaction, so the store moves with cell_display_state or with the proofs."""
    cur.execute(STORE_0157_PRESENT_SQL)
    row = cur.fetchone()
    sql = (
        SHOWN_CELL_STORE_REFRESH_0157_SQL
        if row and row[0] == 1
        else SHOWN_CELL_STORE_REFRESH_SQL
    )
    cur.execute(SHOWN_CELL_STORE_DELETE_SQL, {"cid": company_id})
    cur.execute(sql, {"cid": company_id})
    return int(cur.rowcount)


def refresh_shown_cell_store(conn: Any, company_ids: Iterable[int]) -> dict[int, int]:
    """One transaction per company: the backfill after 0143 and the proof runner's refresh after it writes proofs.
    No-op (empty dict) while the table does not exist."""
    if not store_exists(conn):
        return {}
    out: dict[int, int] = {}
    for cid in sorted(set(company_ids)):
        with conn.transaction(), conn.cursor() as cur:
            out[cid] = refresh_store_rows(cur, cid)
    return out


def proposed_0143_sql() -> str:
    """0143: the serving table analytics.shown_cell_store and analytics.shown_cell redefined over it. The table starts
    empty; run the backfill (refresh_shown_cell_store over every company in cell_display_state) right after apply."""
    return f"""-- 0143_shown_cell_store (rendered by cell_display_state.proposed_0143_sql(); depends on 0140; launch item 4)
-- The 0140 view analytics.shown_cell computed every read live (DISTINCT ON over all of analytics.cell_proof): 340-625 ms
-- for one company, past 170 s for count(*). This adds a serving table the display writer fills in the same company
-- transaction as analytics.cell_display_state (and the proof runner refreshes after a company's proofs), and redefines
-- the view over it with the same 18 columns plus a fail-closed guard (proof row unchanged, no newer proof for the key,
-- canonical_fact id and value unchanged). The table is empty after apply until the backfill runs:
--   python -m scrooner_pipeline.mapper.cell_display_state --refresh-store
-- ROLLBACK: re-run the view statement of pending/0140_shown_cell_badges.sql (create or replace view analytics.shown_cell
--           ..., the live-join definition), then: drop table analytics.shown_cell_store;
create table if not exists {SHOWN_CELL_STORE} (
    company_id           bigint      not null references core.company (id),
    data_point           text        not null,
    period_end           date        not null,
    grain                text        not null,
    cell_state           text        not null check (cell_state in ('value', 'not_presented')),
    canonical_concept_id bigint,
    concept_name         text,
    period_id            bigint,
    start_date           date,
    fiscal_period        text,
    period_type          text,
    value                numeric,
    source_fact_ids      bigint[],
    badge                text,
    evidence_accession   text,
    r_page               text,
    proof_id             bigint      not null,
    verdict              text        not null,
    canonical_fact_id    bigint,
    proof_names          text[]      not null,
    proof_proved_at      timestamptz not null,
    proof_shown_value    numeric,
    written_at           timestamptz not null default now(),
    constraint shown_cell_store_value_has_fact
        check ((cell_state = 'value') = (canonical_fact_id is not null and value is not null))
);
create index if not exists shown_cell_store_company_idx on {SHOWN_CELL_STORE} (company_id);
comment on table {SHOWN_CELL_STORE} is
    'Serving rows behind analytics.shown_cell: written per company by the display writer (same transaction as cell_display_state) and the proof runner; never by hand.';
{SHOWN_CELL_STORE_VIEW_SQL};
"""


# ---- Migration 0144: the quarter grain (launch item 2026-12-22: the app shows proven quarterly figures) -------------
# 0130 allowed grain FY and I only, so the app showed every quarterly table as not verified (390ac9846). The quarter rows
# (top100_coverage.build_quarter_rows) are written under grain Q; write_display_state drops them until this CHECK admits Q.
# analytics.shown_cell_store / shown_cell are grain-generic (0143): a shown Q cell serves once its Q proof is PROVEN.
QUARTER_GRAINS = ("FY", "I", QUARTER_GRAIN)


def proposed_0144_sql() -> str:
    """0144: widen cell_display_state's grain CHECK to FY, I and Q. Checked under a short lock (the table is small)."""
    grains = ", ".join(f"'{g}'" for g in QUARTER_GRAINS)
    return f"""-- 0144_cell_display_state_quarter_grain (rendered by cell_display_state.proposed_0144_sql(); depends on 0130)
-- Launch item: the app shows proven quarterly figures. analytics.cell_display_state gains grain 'Q' (one row per company,
-- template duration data point and fiscal quarter, written by top100_coverage.build_quarter_rows through the display
-- writer). Until this is applied the writer drops its Q rows (quarter_grain_allowed), so FY and I writes are unaffected.
-- After apply, the next display-state write of a company (top100_flow.sh, --write-display-state) fills its Q rows and
-- its analytics.shown_cell_store rows (0143, grain-generic).
-- ROLLBACK: delete from analytics.cell_display_state where grain = '{QUARTER_GRAIN}';
--           alter table analytics.cell_display_state drop constraint {GRAIN_CHECK_NAME},
--               add constraint {GRAIN_CHECK_NAME} check (grain in ('FY', 'I'));
set lock_timeout = '10s';
alter table analytics.cell_display_state
    drop constraint if exists {GRAIN_CHECK_NAME},
    add constraint {GRAIN_CHECK_NAME} check (grain in ({grains}));
"""


def main(argv: list[str] | None = None) -> int:
    """--refresh-store [--company-id N ...]: rewrite the serving rows of the given companies, else of every company in
    cell_display_state, one transaction per company. The backfill after 0143 (a production write)."""
    import argparse

    import psycopg

    from scrooner_pipeline.common.config import settings

    ap = argparse.ArgumentParser(prog="cell_display_state")
    ap.add_argument("--refresh-store", action="store_true", required=True)
    ap.add_argument("--company-id", type=int, action="append", default=[])
    a = ap.parse_args(argv)
    with psycopg.connect(settings.database_url, connect_timeout=10) as conn:
        conn.execute("set statement_timeout = '60s'")
        ids = a.company_id or [
            r[0]
            for r in conn.execute(
                "select distinct company_id from analytics.cell_display_state"
            ).fetchall()
        ]
        conn.commit()
        done = refresh_shown_cell_store(conn, ids)
    print(f"shown_cell_store: {len(done)} companies, {sum(done.values())} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def proposed_0157_sql() -> str:
    """0157: metric inputs come from the shown cell (design .runs/2026-12-26-metric-input-from-shown.md). Absorbs the USD
    layer draft once numbered 0155. Appends to analytics.shown_cell, never reorders it."""
    view = _with_0157(
        SHOWN_CELL_STORE_VIEW_SQL,
        f"select {', '.join(f's.{c}' for c in VIEW_COLUMNS)}\n",
        f"select {', '.join(f's.{c}' for c in VIEW_COLUMNS + STORE_0157_COLUMNS[:-1])}\n",
    )
    view = _with_0157(
        view, "f.value = s.value))", "f.value = coalesce(s.as_filed_value, s.value)))"
    )
    old_view = SHOWN_CELL_STORE_VIEW_SQL.replace("\n", "\n--   ")
    return f"""-- 0157_metric_input_from_shown (rendered by cell_display_state.proposed_0157_sql(); depends on 0140, 0143, 0150)
-- PENDING: not applied. Needs Dhairya's review and the founder's typed approval.
-- as_filed_value = the filed value when the shown value differs from it; basis_factor = splits reported after the source
-- filing (null = 1); usd_value / usd_badge = the derived USD layer of a non-USD reporter; metric_value.native_value = the
-- filing-currency figure of a converted metric. All nullable, no backfill: null means "value is as filed".
-- ROLLBACK: update analytics.metric_value set value = null, badge = null, is_null_reason = 'non_usd_reporting'
--             where native_value is not null;
--           drop view analytics.shown_cell; recreate it with the statement below;
--           alter table analytics.cell_display_state drop constraint cell_display_state_shown_extras,
--             drop column as_filed_value, drop column basis_factor, drop column usd_value, drop column usd_badge;
--           alter table analytics.shown_cell_store drop column as_filed_value, drop column basis_factor,
--             drop column usd_value, drop column usd_badge, drop column reporting_currency;
--           alter table analytics.metric_value drop column native_value;
--   {old_view};
alter table analytics.cell_display_state
    add column if not exists as_filed_value numeric,
    add column if not exists basis_factor numeric,
    add column if not exists usd_value numeric,
    add column if not exists usd_badge text;
alter table analytics.cell_display_state add constraint cell_display_state_shown_extras
    check (display = 'SHOWN_VALUE'
           or (as_filed_value is null and basis_factor is null and usd_value is null and usd_badge is null)) not valid;
alter table analytics.shown_cell_store
    add column if not exists as_filed_value numeric,
    add column if not exists basis_factor numeric,
    add column if not exists usd_value numeric,
    add column if not exists usd_badge text,
    add column if not exists reporting_currency text;
alter table analytics.metric_value add column if not exists native_value numeric;
{view};
"""
