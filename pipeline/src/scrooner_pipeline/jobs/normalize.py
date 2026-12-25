"""Typer CLI for the Normalizer (doc 09). Day 1: `identity` (Stage 2a) and
`golden` (Stage 2a restricted to the golden-company set -- doc 09's
reconciliation set, reused as-is from the Collector)."""

import json
from pathlib import Path

import structlog
import typer

from scrooner_pipeline.common.blocked_writes import fail_on_blocked_writes
from scrooner_pipeline.db.connection import get_connection
from scrooner_pipeline.normalizer.dedupe import conflict_summary, resolve_authoritative
from scrooner_pipeline.normalizer.derived import derive_interim_quarters, derive_q4
from scrooner_pipeline.normalizer.facts import (
    FACT_EXTRACTION_EXCLUDED_CIKS,
    normalize_facts,
)
from scrooner_pipeline.normalizer.identity import normalize_identity
from scrooner_pipeline.normalizer.periods import normalize_periods
from scrooner_pipeline.normalizer.conflict_latest_filed import resolve_latest_filed
from scrooner_pipeline.normalizer.restatements import resolve_restatements
from scrooner_pipeline.normalizer.units import normalize_units

# HYBRID_NEW_PATH: the writer subcommands leave new-path companies out of --ciks (fsn_store/new_path.py)
from scrooner_pipeline.fsn_store.new_path import guarded_group  # noqa: E402

app = typer.Typer(cls=guarded_group("scrooner-normalize"))
logger = structlog.get_logger()

GOLDEN_COMPANIES_PATH = (
    Path(__file__).resolve().parents[3]
    / "tests"
    / "golden_companies"
    / "companies.json"
)


def _load_golden_ciks() -> set[str]:
    companies = json.loads(GOLDEN_COMPANIES_PATH.read_text())
    return {c["cik"] for c in companies}


def _parse_ciks(ciks: str | None) -> set[str] | None:
    if not ciks:
        return None
    return {c.strip().zfill(10) for c in ciks.split(",") if c.strip()}


@app.command()
def identity(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2a: normalize raw.sec_submissions into core.company/listing/filing."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = normalize_identity(conn, target_ciks)
    typer.echo(f"identity: {stats}")


@app.command()
def periods(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2b: resolve every distinct period in raw.sec_companyfacts into
    core.period. Requires Stage 2a (identity) to have already run for these
    CIKs -- core.period.company_id is a hard FK to core.company."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = normalize_periods(conn, target_ciks)
    typer.echo(f"periods: {stats}")


@app.command()
def units(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2c: resolve every distinct unit string in raw.sec_companyfacts
    into core.unit. Independent of identity/periods -- core.unit is a
    global lookup, not scoped per company."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = normalize_units(conn, target_ciks)
    typer.echo(f"units: {stats}")


@app.command()
def facts(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2d: extract every XBRL fact into core.fact. Requires Stages
    2a/2b/2c (identity/periods/units) to have already run for these CIKs.
    CIKs in FACT_EXTRACTION_EXCLUDED_CIKS (TSM, ENB) are silently dropped
    from the target set -- see doc 09's Day-7 scope note."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        result = normalize_facts(conn, target_ciks)
    typer.echo(f"facts: excluded={result['excluded']} totals={result['totals']}")


@app.command()
def dedupe(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2e: resolve core.fact.is_authoritative for every duplicate
    (company, concept, unit, period) group. Requires Stage 2d (facts) to
    have already run for these CIKs."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = resolve_authoritative(conn, target_ciks)
    typer.echo(f"dedupe: {stats}")


@app.command()
def conflicts(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
    limit: int = typer.Option(20, help="Max conflicts to print."),
) -> None:
    """Print unresolved conflict groups (Stage 2e) for manual review --
    read-only, no writes."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        rows = conflict_summary(conn, target_ciks)
    typer.echo(f"{len(rows)} unresolved conflict groups")
    for row in rows[:limit]:
        typer.echo(f"  {row}")


@app.command()
def restatements(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2f: link amendments to what they amend (core.filing.amends_filing_id)
    and supersede the matching core.fact rows. Runs over core.filing for
    every requested CIK (including TSM/ENB -- this is filing-structure
    linkage, not fact interpretation) but only touches core.fact where
    facts actually exist."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = resolve_restatements(conn, target_ciks)
    typer.echo(f"restatements: {stats}")


@app.command("conflict-latest-filed")
def conflict_latest_filed_cmd(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2e-b: where an annual flow fact's filings disagree and Stage 2e
    left none authoritative, promote the latest-filed one (validated 99.7-100%
    against SEC Frames for six tags; see normalizer/conflict_latest_filed.py).
    Run after dedupe/restatements and BEFORE derive-interim-quarters/derive-q4;
    rerun after any dedupe rerun, which resets these groups."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = resolve_latest_filed(conn, target_ciks)
    typer.echo(f"conflict-latest-filed: {stats}")


@app.command()
def errors(
    stage: str = typer.Option(
        None,
        help="Restrict to one stage (identity, periods, units, facts, dedupe, restatements, conflict_latest_filed, derive_interim_quarters, derive_q4).",
    ),
    unresolved_only: bool = typer.Option(
        True, help="Only print rows with resolved=false."
    ),
    limit: int = typer.Option(50, help="Max rows to print."),
) -> None:
    """Dead-letter report over core.normalizer_error (Phase 1 scaling
    foundation) -- read-only, no writes. One row per company whose
    normalization failed with an unhandled exception; the batch itself
    keeps going past a single company's failure."""
    conditions, params = [], []
    if stage:
        conditions.append("stage = %s")
        params.append(stage)
    if unresolved_only:
        conditions.append("not resolved")
    where = f"where {' and '.join(conditions)}" if conditions else ""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"select id, cik, stage, error_type, message, occurred_at, resolved "
                f"from core.normalizer_error {where} order by occurred_at desc limit %s",
                (*params, limit),
            )
            rows = cur.fetchall()
    typer.echo(f"{len(rows)} row(s)")
    for row in rows:
        typer.echo(f"  {row}")


@app.command("tagmap-dedupe")
def tagmap_dedupe_cmd(
    company_ids: str = typer.Option(..., help="Comma-separated core.company ids."),
    apply: bool = typer.Option(False, help="Commit (default: dry run, rolled back)."),
) -> None:
    """Periodic-only guard (proxy, 8-K and prospectus facts are never authoritative), then one authoritative copy
    per group that holds several (tag-map authority rules). One transaction; prints duplicate groups before/after."""
    from scrooner_pipeline.normalizer.conflict_latest_filed import (
        resolve_duplicate_authoritative,
    )

    ids = [int(x) for x in company_ids.split(",") if x.strip()]
    dup = (
        "select count(*) from (select 1 from core.fact where company_id = any(%s) and is_authoritative "
        "group by company_id, concept_id, unit_id, period_id having count(*) > 1) d"
    )
    with get_connection() as conn:
        conn.execute("set statement_timeout = '15min'")
        before = conn.execute(dup, (ids,)).fetchone()[0]
        stats = resolve_duplicate_authoritative(conn, ids)
        after = conn.execute(dup, (ids,)).fetchone()[0]
        if apply:
            conn.commit()
        else:
            conn.rollback()
    typer.echo(
        f"tagmap-dedupe [{'apply' if apply else 'dry run'}]: duplicate groups {before} -> {after} {stats}"
    )


@app.command("tagmap-authority")
def tagmap_authority_cmd(
    company_ids: str = typer.Option(
        ..., help="Comma-separated core.company ids (tag-map companies)."
    ),
    apply: bool = typer.Option(
        False, help="Promote and commit (default: dry run, rolled back)."
    ),
) -> None:
    """One authoritative copy per disagreeing group of a tag-map company: the most precise copy (rounding) or the
    latest accepted filing (restatement). The dry run also re-resolves the tag map with the promotions in place and
    prints the held cells before and after; everything is rolled back."""
    from collections import Counter

    from scrooner_pipeline.common import cell_store as cs
    from scrooner_pipeline.mapper import company_tag_map as ctm
    from scrooner_pipeline.mapper import resolve as resolve_mod
    from scrooner_pipeline.normalizer.conflict_latest_filed import (
        apply_tag_map_promotions,
        plan_tag_map_promotions,
    )

    ids = [int(x) for x in company_ids.split(",") if x.strip()]
    with get_connection() as conn:
        conn.execute("set statement_timeout = '15min'")
        plan = plan_tag_map_promotions(conn, ids)
        by = Counter((p["company_id"], p["rule"]) for p in plan)
        if apply:
            promoted = apply_tag_map_promotions(conn, plan)
            conn.commit()
            typer.echo(
                f"tagmap-authority [apply]: promoted {promoted} of {len(plan)} planned, demoted {sum(len(p['demote']) for p in plan)}"
            )
        else:
            managed = resolve_mod._load_managed_concept_ids(conn)
            concept_info = ctm.load_concept_info(conn)

            def held(cid: int) -> Counter:
                conn.execute("set local scrooner.writer = 'company_tag_map'")
                conn.execute("set local scrooner.slot_writer = 'on'")
                cik = conn.execute(
                    "select cik from core.company where id = %s", (cid,)
                ).fetchone()[0]
                run_id = cs.start_rule_run(conn, ctm.RULE_ID, "dry_run", "on", [cik])
                st = ctm.resolve_for_company(
                    conn, cid, managed, concept_info, run_id, commit=False
                )
                return Counter(h["reason"] for h in st["held"])

            conn.commit()
            typer.echo("tagmap-authority [dry run, rolled back]")
            for cid in ids:  # one transaction per company, always rolled back
                before = {cid: held(cid)}
                apply_tag_map_promotions(
                    conn, [p for p in plan if p["company_id"] == cid]
                )
                after = {cid: held(cid)}
                conn.rollback()
                typer.echo(
                    f"  {cid}: demote {sum(len(p['demote']) for p in plan if p['company_id'] == cid)} promote precision {by[(cid, 'precision_tagmap_v2')]} restated "
                    f"{by[(cid, 'latest_filed_tagmap_v2')]} | held {sum(before[cid].values())} -> "
                    f"{sum(after[cid].values())} {dict(after[cid])}"
                )


@app.command("derive-interim-quarters")
def derive_interim_quarters_cmd(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2g follow-on (doc 24/25): derive discrete Q2/Q3 from
    cumulative half-year/three-quarter YTD spans (common on cash-flow
    lines) via successive subtraction. Run BEFORE derive-q4 -- once Q2/Q3
    exist as authoritative facts, derive-q4's own existing logic picks
    them up automatically, no code change needed there."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = derive_interim_quarters(conn, target_ciks)
    typer.echo(f"derive-interim-quarters: {stats}")


@app.command("derive-q4")
def derive_q4_cmd(
    ciks: str = typer.Option(
        None, help="Comma-separated CIKs to restrict to (default: golden set)."
    ),
) -> None:
    """Stage 2g: derive Q4 = FY - Q1 - Q2 - Q3 for every duration concept
    that has all three authoritative quarters plus an authoritative FY
    value. Requires Stages 2d/2e (and ideally 2f) to have already run."""
    target_ciks = _parse_ciks(ciks) or _load_golden_ciks()
    with get_connection() as conn:
        stats = derive_q4(conn, target_ciks)
    typer.echo(f"derive-q4: {stats}")


@app.command()
def golden() -> None:
    """Stages 2a+2b+2c+2d+2e+2f+2g over the fixed golden-company set
    (tests/golden_companies/companies.json). Fact extraction (2d), dedupe
    (2e) and Q4 derivation (2g) skip TSM/ENB per doc 09's Day-7 scope note
    -- identity/periods/units/restatement-linking still run for them."""
    golden_ciks = _load_golden_ciks()
    typer.echo(
        f"golden set: {len(golden_ciks)} companies ({len(golden_ciks - FACT_EXTRACTION_EXCLUDED_CIKS)} get fact extraction)"
    )
    with get_connection() as conn:
        identity_stats = normalize_identity(conn, golden_ciks)
        typer.echo(f"identity: {identity_stats}")
        period_stats = normalize_periods(conn, golden_ciks)
        typer.echo(f"periods: {period_stats}")
        unit_stats = normalize_units(conn, golden_ciks)
        typer.echo(f"units: {unit_stats}")
        fact_result = normalize_facts(conn, golden_ciks)
        typer.echo(
            f"facts: excluded={fact_result['excluded']} totals={fact_result['totals']}"
        )
        dedupe_stats = resolve_authoritative(conn, golden_ciks)
        typer.echo(f"dedupe: {dedupe_stats}")
        restatement_stats = resolve_restatements(conn, golden_ciks)
        typer.echo(f"restatements: {restatement_stats}")
        interim_stats = derive_interim_quarters(conn, golden_ciks)
        typer.echo(f"derive-interim-quarters: {interim_stats}")
        q4_stats = derive_q4(conn, golden_ciks)
        typer.echo(f"derive-q4: {q4_stats}")


if __name__ == "__main__":
    app()


@app.command("demote-coregistrant-facts")
@fail_on_blocked_writes
def demote_coregistrant_facts_cmd(
    ciks: str = typer.Option(
        ..., help="Comma-separated CIKs of the co-registrants to clean."
    ),
    backup_dir: str = typer.Option(
        None, help="Before-image directory, required when the rule is ON."
    ),
    rollback: str = typer.Option(
        None, "--rollback", help="Restore from this before-image directory instead."
    ),
) -> None:
    """Rule entity.shared_accession_demote_coregistrant_facts@1 (flag OFF by default):
    a co-registrant's authoritative copies of a combined filing that the
    shared-accession rule moved to its primary are demoted (never deleted) and
    the canonical cells they fed are archived with a reason. Off/dry_run plans
    only; ON applies with a before-image per company; --rollback restores."""
    from pathlib import Path

    from scrooner_pipeline.normalizer import shared_accession_cleanup as sc

    with get_connection() as conn:
        if rollback:
            typer.echo(
                f"demote-coregistrant-facts rollback: {sc.rollback_run_dir(conn, Path(rollback))}"
            )
            return
        stats = sc.run(
            conn,
            _parse_ciks(ciks) or set(),
            backup_dir=Path(backup_dir) if backup_dir else None,
        )
    per = stats.pop("per_company")
    typer.echo(f"demote-coregistrant-facts: {stats}")
    for cik, v in sorted(per.items()):
        typer.echo(f"  {cik}: {v}")


@app.command("instance-fallback")
def instance_fallback_cmd(
    ciks: str = typer.Option(..., help="Comma-separated CIKs."),
    fsn_root: str = typer.Option(
        ".cache/fsn",
        help="Local cache of FSN periods (downloaded from the fsn-notes bucket on first use).",
    ),
    report: str = typer.Option(None, help="JSONL report, one row per missing filing."),
    backup_dir: str = typer.Option(
        None, help="Before-image directory, required when the rule is ON."
    ),
    rollback: str = typer.Option(
        None, "--rollback", help="Roll back from this before-image directory instead."
    ),
) -> None:
    """B9, rule ingest.instance_fallback@1 (flag OFF by default): facts for a
    periodic filing the companyfacts API never carried, built from the filing's
    FSN rows (current columns only) and written through facts.py with a raw
    lineage row. Off/dry_run plans and reports; ON applies; --rollback restores."""
    from pathlib import Path

    from scrooner_pipeline.normalizer import instance_fallback as ib

    import subprocess

    from scrooner_pipeline.collector.storage import SupabaseStorageClient

    git_commit = (
        subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
        or None
    )
    with get_connection() as conn, SupabaseStorageClient() as storage:
        if rollback:
            typer.echo(
                f"instance-fallback rollback: {ib.rollback_run_dir(conn, Path(rollback))}"
            )
            return
        stats = ib.run(
            conn,
            _parse_ciks(ciks) or set(),
            fsn_root=Path(fsn_root),
            backup_dir=Path(backup_dir) if backup_dir else None,
            report_path=Path(report) if report else None,
            storage=storage,
            git_commit=git_commit,
        )
    typer.echo(f"instance-fallback: {stats}")
