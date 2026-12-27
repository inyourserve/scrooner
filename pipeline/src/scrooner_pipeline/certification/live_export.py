"""The display export's rows, read from the LIVE database: analytics.cell_display_state with the latest cell_proof verdict.

Replaces the committed data-team/strategy/top100-coverage.csv (last rebuilt into git 2026-11-16) for the tools that read
it: pattern_detectors.py, error_injection.py and redcells.py. Same column names (top100_coverage.CSV_COLUMNS), one dict of
strings per FY cell and year-end balance-sheet cell. Read-only SELECTs, a few companies per statement.

The display state stores less than the export did, so three columns are rebuilt: `class` from display, badge and the
stored open-reason; `parts` with the export's own functions (top100_coverage.parts_locator for a component sum,
resolve_derived for a derived cell); locator_source and docmap_status are not stored and stay empty.
"""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path

from scrooner_pipeline.common.hidden_reason import hidden_reason
from scrooner_pipeline.certification.exception_queue import (
    NOT_QUARTER_CELL_SQL,
    ROOT,
    STATEMENT_TIMEOUT_MS,
    _per_company_batch,
)
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.orchestrator.cohort import rank_source_path
from scrooner_pipeline.mapper.cell_display_state import OPEN_REASON_BY_CLASS
from scrooner_pipeline.mapper.note_report_lookup import load_lookup

BATCH = 5  # every cell probes its latest proof: 50 companies in one statement passed the statement timeout (2026-12-25)
SOURCE = "analytics.cell_display_state x latest analytics.cell_proof"
_CLASS_BY_KIND = {kind: cls for cls, kind in OPEN_REASON_BY_CLASS.items()}

SQL = f"""
select ds.company_id, c.primary_ticker, ds.data_point, ds.period_end, ds.display, ds.hide_class, ds.evidence_accession,
       ds.evidence, ds.r_page, ds.badge, ds.value, cf.family, p.verdict, p.shown_value, p.shown_tag, p.shown_accession,
       p.position_source, p.claim, p.component_parts
from analytics.cell_display_state ds
join core.company c on c.id = ds.company_id
left join analytics.canonical_fact cf on cf.id = ds.canonical_fact_id
left join lateral (
    select x.verdict, x.shown_value, x.shown_tag, x.shown_accession, x.position_source, x.checks->'claim' as claim,
           x.checks->'component_parts' as component_parts
    from analytics.cell_proof x
    where x.company_id = ds.company_id and x.data_point_name in (ds.data_point, ds.data_point || '_resolved')
      and x.period_grain = ds.grain and x.period_end = ds.period_end
    order by x.proved_at desc, x.id desc limit 1
) p on true
where ds.company_id = any(%s::bigint[]) and ds.display <> 'OUT' and {NOT_QUARTER_CELL_SQL}
order by ds.company_id, ds.data_point, ds.period_end
"""
YEARS_SQL = """
select distinct company_id, end_date, fiscal_year from core.period
where company_id = any(%s::bigint[]) and fiscal_period = 'FY'
"""


def _class(display: str, badge: str, family: str, evidence: str, verdict: str) -> str:
    if display == t100.SHOWN_VALUE:
        return "DERIVED" if family == t100.DERIVED_FAMILY else "PROVEN"
    if display in (t100.HIDDEN_ROW, t100.HIDDEN_YEAR):
        return "REASON"
    kind = evidence.split(":", 1)[0]
    if kind in _CLASS_BY_KIND:
        return _CLASS_BY_KIND[kind]
    if kind.startswith("held"):
        return "HELD"
    # an open reason written by another route carries no class: the proof verdict decides, as top100_coverage.classify does
    return {
        "DISAGREE": "DISAGREE",
        "UNCHECKED": "UNCHECKED",
        "PROVEN": "UNCHECKED",
        "NOT_PRESENTED": "REASON",
    }.get(verdict, "BLANK")


def _reason_code(display: str, hide_class: str, evidence: str) -> str:
    if display in (t100.HIDDEN_ROW, t100.HIDDEN_YEAR):
        # the row's own reason: both currency reasons share one hide class
        return hidden_reason(hide_class, evidence)[0]
    head = evidence.split(": ", 1)[0]
    kind, _, code = head.partition(":")
    return code if kind in _CLASS_BY_KIND else ""


def top_company_ids(root: Path = ROOT, n: int = t100.DEFAULT_TOP) -> list[int]:
    return [c.company_id for c in t100.load_top(rank_source_path(root), n)]


def live_rows(
    conn, company_ids: Sequence[int] | None = None, root: Path = ROOT
) -> list[dict[str, str]]:
    """Export-shaped rows of `company_ids` (default: ranks 1-100 of the rank source), in rank order."""
    top = {c.company_id: c.rank for c in t100.load_top(rank_source_path(root), 10**9)}
    ids = list(company_ids) if company_ids is not None else top_company_ids(root)
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        years = {(c, e): fy for c, e, fy in _per_company_batch(cur, YEARS_SQL, ids)}
        got = _per_company_batch(cur, SQL, ids, size=BATCH)
    sectors = t100.load_sectors(conn, ids)

    out: list[dict] = []
    component: list[tuple[dict, dict, str]] = []  # (row, checks, proof accession)
    for g in got:
        cid, ticker, dp, end, display, hide, acc, evidence, r_page, badge = g[:10]
        value, family, verdict, pval, ptag, pacc, psrc, claim, cparts = g[10:]
        evidence, badge, verdict = evidence or "", badge or "", verdict or ""
        shown = value if display == t100.SHOWN_VALUE else None
        if display == t100.OPEN and verdict:
            shown = pval
        r = {c: "" for c in t100.CSV_COLUMNS}
        r.update(
            rank=str(top.get(cid, "")),
            ticker=ticker or "",
            company_id=str(cid),
            data_point=dp,
            fiscal_year=str(years.get((cid, end), end.year)),
            period_end=end.isoformat(),
            display=display,
            hide_class=hide or "",
            badge=badge,
            sector=sectors.get(cid, "general"),
            shown_value="" if shown is None else t100._num(shown),
            tag=(ptag or "") if shown is not None else "",
            accession=acc or "",
            r_page=r_page or "",
            evidence=evidence,
            reason="" if display == t100.SHOWN_VALUE else evidence,
            reason_code=_reason_code(display, hide or "", evidence),
            proof_verdict=verdict,
            verdict=verdict,
            value_source=(psrc or "canonical_fact") if shown is not None else "",
            stated_zero="Y" if badge == "stated_zero" else "",
            text_stated="Y" if badge == "text_stated" else "",
        )
        r["class"] = _class(display, badge, family or "", evidence, verdict)
        r["_family"], r["_shown_acc"] = family, pacc or acc
        out.append(r)
        if shown is not None and (claim or {}).get("kind") == "component":
            component.append(
                (r, {"claim": claim, "component_parts": cparts or {}}, pacc or "")
            )

    if component:
        found = [
            x
            for _, ch, _ in component
            for x in ch["component_parts"].get("found") or []
        ]
        idx = t100._locator_index(
            conn,
            {acc for _, _, acc in component if acc},
            {(x.get("tag") or "").split("[", 1)[0] for x in found if x.get("tag")},
        )
        notes = load_lookup()
        for r, checks, acc in component:
            r["parts"] = t100.parts_locator(checks, acc, idx, notes, None)[0]

    # a derived cell lists its inputs (dp=value@accession), built by the export's own rule on a copy
    copies = [{**r, "company_id": int(r["company_id"])} for r in out]
    t100.resolve_derived(
        copies,
        t100.load_input_prints(conn, copies),
        t100.load_direct_derived(conn, copies),
    )
    for c, r in zip(copies, out, strict=True):
        if (
            r["_family"] == t100.DERIVED_FAMILY
            and r["display"] == t100.SHOWN_VALUE
            and c["reason_code"] == t100.DERIVED_CODE
        ):
            r["parts"], r["evidence"] = c["parts"], c["evidence"]
    for r in out:
        del r["_family"], r["_shown_acc"]
    out.sort(key=lambda r: (int(r["rank"] or 10**9), r["data_point"], r["period_end"]))
    return out


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    """A scratch copy for a tool that wants a file; never the repo."""
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=t100.CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
