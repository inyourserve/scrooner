"""ONE flag module for every value-changing rule (Release Manager procedure,
WO-REVIEW-release-manager step 6; doc 49). It replaces the per-lane copies
(lane 1 here raised on unknown IDs, lane 2's mapper/rule_flags.py ignored them,
so `rules_enabled=ttm.age_guard@1` would have crashed every lane-1 stage).

Modes of a rule (default OFF):
  off      legacy behavior, byte for byte.
  dry_run  the rule is evaluated and its decision logged/recorded, but the legacy
           value is what is written. A rule that has no dry-run path treats
           dry_run exactly like off (documented per rule in RULES below).
  on       the rule's value/blank is written.

Environment (set ONLY by a manual workflow_dispatch input of
pipeline-recompute.yml; never a repository variable, which would reach the
nightly and split the population on the first live run):
  SCROONER_RULES_ENABLED   comma/space separated rule IDs in mode on
  SCROONER_RULES_DRYRUN    comma/space separated rule IDs in mode dry_run
A rule registered default_on (below) is ON when no env names it; the explicit
opt-out is the token `off:<rule id>` in SCROONER_RULES_ENABLED (dispatch text
`off:<rule id>`), kept for rollback. Every other rule stays default OFF.
A rule in both lists is an error (an ambiguous flag stops the run). A
malformed ID is an error. An ID that is well formed but not in RULES is an
error too: that is a typo, and a typo that silently meant "off" would hide a
guard. Registering a new rule is one line in RULES.

Dispatch syntax (single workflow input `rules`): "on:a@1,b@1 dry_run:c@1".
`python -m scrooner_pipeline.common.rule_flags --dispatch "<text>"` validates
it and prints the two KEY=VALUE lines for $GITHUB_ENV, so a typo fails the job
before any stage runs.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass

ENV_ENABLED = "SCROONER_RULES_ENABLED"
ENV_DRYRUN = "SCROONER_RULES_DRYRUN"
ENV_VAR = ENV_ENABLED  # kept: earlier lane-1 code and tests import this name

OFF = "off"
OPT_OUT_PREFIX = "off:"
DRY_RUN = "dry_run"
ON = "on"

# Same pattern as cell_contract.RULE_ID_PATTERN (migration 0100 branch); certify
# detectors cert.I<k>.<rule>@N are not flag-bearing and are not in RULES.
RULE_ID_PATTERN = r"^[a-z][a-z0-9_]*(\.[A-Za-z0-9_]+)+@[0-9]+$"
_RULE_ID_RE = re.compile(RULE_ID_PATTERN)


@dataclass(frozen=True)
class Rule:
    rule_id: str
    rf: str  # freeze register alias, or "-" when none
    lane: str  # who builds it
    dry_run: bool  # does the rule have a real dry-run path (else dry_run == off)
    what: str
    default_on: bool = False  # ON unless `off:<id>` is in SCROONER_RULES_ENABLED


def _r(
    rule_id: str,
    rf: str,
    lane: str,
    what: str,
    dry_run: bool = False,
    default_on: bool = False,
) -> Rule:
    return Rule(rule_id, rf, lane, dry_run, what, default_on)


RULES: dict[str, Rule] = {
    r.rule_id: r
    for r in (
        _r(
            "serve.shown_cell_path@1",
            "-",
            "serve",
            "metric calculators read only SHOWN and PROVEN cells (analytics.shown_cell, draft 0135); an unproven input gives a reasoned null (one-display-path plan step 5; needs 0130/0133/0135 applied). Default ON for every process (M3, durable); rollback = off:serve.shown_cell_path@1",
            default_on=True,
        ),
        # ---- lane 1: authority, identity, state
        _r(
            "source.periodic_form_only@1",
            "RF-03",
            "lane1",
            "Stage 2e + conflict-fill loader ignore non-periodic filings (W3)",
            dry_run=True,
        ),
        _r(
            "dedupe.matching_copies@1",
            "RF-46",
            "lane1",
            "copies equal within inferred rounding are not a conflict (WO-23)",
            dry_run=True,
        ),
        _r(
            "dedupe.sign_only_copies@1",
            "-",
            "lane1",
            "copies that differ only in sign are not a conflict (ruling 6; UNP IncomeTaxesPaidNet FY2022-23): the latest "
            "filed copy is authoritative, polarity is applied downstream",
            dry_run=True,
        ),
        _r(
            "entity.shared_accession_primary_filer@1",
            "RF-21",
            "lane1",
            "combined-filing primary registrant owns the accession (P1)",
        ),
        _r(
            "entity.shared_accession_demote_coregistrant_facts@1",
            "-",
            "engineering",
            "demote a co-registrant's copies of a combined filing's facts and archive the cells they fed",
            dry_run=True,
        ),
        _r(
            "identity.cik_name_ticker@1",
            "RF-20",
            "lane1",
            "audited identity fixes (script-applied; the override READ is data-driven, not flag-driven)",
        ),
        # ---- income-statement slot records: blank-reason write path (package 2)
        _r(
            "slot.is_operating_income_not_presented@1",
            "-",
            "income_statement",
            "operating income not printed on the filing's face: blank reason + hide of the derived value "
            "(mapper/slot_is_not_presented.py)",
            dry_run=True,
        ),
        # ---- per-company tag map (migration 0122): the only tag route for companies with rows
        _r(
            "company_tag_map.select@1",
            "-",
            "mapper",
            "resolve-facts selects facts for companies that have analytics.company_tag_map rows only "
            "through that map (no concept_mapping, no preference, no fallback); others keep the old path "
            "(mapper/company_tag_map.py)",
        ),
        # ---- lane 2: metric-stage guards
        _r(
            "ttm.consecutive_window@1",
            "RF-01",
            "lane2",
            "date-based contiguous TTM windows (W1)",
            dry_run=True,
        ),
        _r("ttm.age_guard@1", "RF-02", "lane2", "TTM age guard (W2)", dry_run=True),
        _r(
            "ttm.age_guard@2",
            "RF-02",
            "lane2",
            "TTM age guard, second threshold version",
            dry_run=True,
        ),
        _r(
            "pershare.balance_sheet_date_anchor@1",
            "RF-10",
            "lane2",
            "per-share pairing on the balance-sheet date (W10)",
            dry_run=True,
        ),
        _r(
            "tsy.stale_component@1",
            "RF-02",
            "lane2",
            "total_shareholder_yield hidden when a component is stale or the windows do not end together",
            dry_run=True,
        ),
        # ---- lane 3: concept-level guards and fallbacks
        _r(
            "employee_count.no_yfinance_tier@1",
            "-",
            "lane3",
            "D-4: yfinance tier of employee_count_resolved off",
        ),
        _r(
            "debt.total_debt_consistency@1",
            "RF-11",
            "lane3",
            "held total-debt guards R1/R4/R5",
        ),
        _r(
            "revenue.total_disagreement@1",
            "RF-13",
            "lane3",
            "revenue total-disagreement guard (NA-8)",
        ),
        _r(
            "oi.derived_not_face@1",
            "RF-14",
            "lane3",
            "operating income derived-not-face guard (WO-14)",
        ),
        _r(
            "mcap.share_basis_guard@1",
            "RF-15",
            "lane3",
            "market cap publish guard at the share basis (WO-21)",
        ),
        _r(
            "holds.blank_writer@1",
            "-",
            "lane3",
            "shared hold writer: a planner's hold rows get a reason (cell_blank_reason) and the stored value is archived and removed",
            dry_run=True,
        ),
        _r(
            "quick_ratio.inventory_evidence@1",
            "-",
            "lane3",
            "quick_ratio: a missing inventory is zero only where the filing-line evidence says the line is not presented; else NULL with a reason",
            dry_run=True,
        ),
        _r(
            "scale.unit_plausibility@1",
            "RF-18",
            "lane3",
            "scale and unit publish guard (WO-27)",
        ),
        _r(
            "currency.non_usd_price_ratio@1",
            "RF-19",
            "lane3",
            "non-USD reporter price ratios (WO-28)",
        ),
        _r(
            "balance.identity_equity_basis@1",
            "-",
            "lane3",
            "balance-sheet identity fallback: liabilities = assets - total equity (incl NCI) - temporary equity (sign and NCI double count)",
            dry_run=True,
        ),
        _r(
            "revenue.structure_total@1",
            "RF-48",
            "lane3",
            "structure-based revenue total (Tier 2)",
        ),
        # ---- Period Engineer / other register families, registered so a dispatch naming them cannot crash a stage
        _r(
            "period.same_vintage_derivation@1",
            "RF-04",
            "period_engineer",
            "same-vintage Q4 derivation",
        ),
        _r(
            "period.fiscal_label_from_dates@1",
            "RF-05",
            "period_engineer",
            "fiscal label from dates (W5)",
        ),
        _r(
            "math.growth_nonpositive_base@1",
            "RF-06",
            "lane2",
            "growth over a non-positive base is not meaningful",
        ),
        _r(
            "math.ratio_nonpositive_denominator@1",
            "RF-07",
            "lane2",
            "ratio over a non-positive denominator is not meaningful",
        ),
        _r(
            "composite.unknown_not_zero@1",
            "RF-08",
            "lane1",
            "unknown component is not zero (W8); also the rule behind lane 2's total_shareholder_yield unevidenced-zero guard (Chief ruling 2026-10-22: no separate tsy.unevidenced_zero id)",
            dry_run=True,
        ),
        _r(
            "reason.no_sic_only_reason@1",
            "RF-09",
            "lane1",
            "no reason from SIC alone (W9)",
        ),
        _r(
            "pershare.never_derive@1",
            "RF-12",
            "period_engineer",
            "no derived Q4 EPS/DPS (RU-1)",
        ),
        _r(
            "pershare.fy_rate_guard@1",
            "RF-28",
            "period_engineer",
            "FY DPS must be at least the sum of Q1-Q3",
        ),
        _r(
            "derive.additive_allowlist@1",
            "RF-27",
            "period_engineer",
            "Q4 derivation only for the additive allowlist",
        ),
        _r(
            "cost.partial_cost_line@1",
            "RF-16",
            "lane3",
            "partial cost line guard (WO-20)",
        ),
        _r(
            "ni.profitloss_with_nci@1",
            "RF-17",
            "lane3",
            "ProfitLoss with NCI guard (WO-24)",
        ),
        _r(
            "split.event_basis@1",
            "RF-22",
            "period_engineer",
            "split re-base pass: per-share and share counts on one basis by source filing date (WO-22, corporate_actions/share_basis.py)",
            dry_run=True,
        ),
        _r(
            "stale.non_ttm_latest_period@1",
            "RF-23",
            "lane1",
            "_resolved obey the latest-period rule",
        ),
        _r(
            "lineage.required_for_display@1",
            "RF-24",
            "lane2",
            "lineage required for display",
        ),
        _r(
            "population.status_scan@1",
            "RF-25",
            "lane2",
            "population status scan (WO-26)",
        ),
        _r(
            "ingest.transition_10kt@1",
            "RF-42",
            "lane2",
            "10-KT transition filings (WO-19)",
        ),
        # ---- Data Engineer: retirement of stored rows (RU-1 family; default OFF)
        _r(
            "retire.derived_ratio_cells@1",
            "-",
            "data_engineer",
            "retire stored derived ratio-unit facts (effective tax rate by subtraction) and their cells",
            dry_run=True,
        ),
        _r(
            "retire.proxy_form_cells@1",
            "-",
            "data_engineer",
            "retire proxy-statement (DEF 14A family) facts as authoritative/displayed sources",
            dry_run=True,
        ),
        _r(
            "interest_expense.era_tag_fill@1",
            "B6",
            "data_engineer",
            "fill blank interest_expense from InterestExpenseNonoperating (non-banks) / InterestExpenseOperating (banks), 2024+ taxonomy, guarded",
            dry_run=True,
        ),
        # ---- visible-reason rules (root fix #3, reasons/ package); all have a real dry-run path
        _r(
            "template.membership@1",
            "RF-32",
            "lane1",
            "cell outside the company's group template (+overlays) gets state not_in_template (pending group audit: defect/evidence_pending)",
            dry_run=True,
        ),
        _r(
            "evidence.not_presented@1",
            "RF-35",
            "lane1",
            "filing-line presentation evidence (migration 0093): not presented, presented combined, or presented-but-not-extracted",
            dry_run=True,
        ),
        _r(
            "evidence.not_presented_tag_absent@1",
            "RF-35",
            "lane1",
            "line allowed to be absent by the template (COND) and no signal tag in anything the company ever filed",
            dry_run=True,
        ),
        _r(
            "evidence.evidenced_zero@1",
            "RF-36",
            "lane1",
            "activity (dividends, buybacks, interest) with no signal tag in anything the company ever filed",
            dry_run=True,
        ),
        _r(
            "reason.twin_inherit@1",
            "-",
            "lane1",
            "F-1 base row inherits the state of its displayed _resolved twin",
            dry_run=True,
        ),
        _r(
            "reason.passthrough@1",
            "RF-33",
            "lane1",
            "metric blank carries its required input's state (S3 P1/P2)",
            dry_run=True,
        ),
        _r(
            "pershare.never_derive_ttm@1",
            "-",
            "data_engineer",
            "per-share TTM and growth never use a derived or YTD-subtracted quarter; TTM EPS = filed FY at a Q4 anchor",
        ),
        _r(
            "retire.derived_per_share_cells@1",
            "-",
            "data_engineer",
            "retire stored derived EPS facts (quarters by subtraction) and their cells",
        ),
        _r(
            "ingest.instance_fallback@1",
            "-",
            "engineering",
            "B9: facts for a periodic filing the companyfacts API never carried, from the FSN set (or the instance), through facts.py",
            dry_run=True,
        ),
        _r(
            "ingest.instance_fallback@1",
            "-",
            "engineering",
            "B9: facts for a periodic filing the companyfacts API never carried, from the FSN set (or the instance), through facts.py",
            dry_run=True,
        ),
        _r(
            "ownership.institutional_share_base@1",
            "RF-47",
            "lane2",
            "institutional ownership share base (WO-16)",
        ),
        # ---- cash-flow slot records (scrooner-28): the release package's
        # compare-and-swap apply is written only when the rule is ON
        _r(
            "slot.cf_cfo@1",
            "-",
            "cashflow",
            "cfo_resolved from the printed operating-activities total (release_cfo_1)",
        ),
        _r(
            "slot.cf_buybacks@1",
            "-",
            "cashflow",
            "share_buybacks_resolved from the printed common-repurchase line (release_buybacks_1)",
        ),
        # ---- slot-record release packages (scrooner-15): flags for the capex, D&A,
        # cash and total-debt packages. Registered default OFF so the flag in each
        # manifest is a real, checkable rule id (before this, rule_enabled() raised
        # 'unregistered rule' and the manifests' 'registered OFF' was only a label).
        _r(
            "slot.capex@1",
            "-",
            "cashflow",
            "capex_resolved from the printed capital-expenditure line (release_capex_1)",
        ),
        _r(
            "slot.d_and_a@1",
            "-",
            "cashflow",
            "depreciation_and_amortization_resolved from the printed line (release_da_1)",
        ),
        _r(
            "slot.cash_and_equivalents@1",
            "-",
            "balance_sheet",
            "cash_and_equivalents_resolved from the printed balance-sheet line (release_cash_1)",
        ),
        _r(
            "slot.total_debt@1",
            "-",
            "balance_sheet",
            "total_debt_resolved from borrowings plus note finance leases (release_debt_1)",
        ),
        _r(
            "slot.bs_total_liabilities@1",
            "-",
            "balance_sheet",
            "total_liabilities_resolved from the printed balance-sheet total (release_bs_total_liabilities_1)",
        ),
        _r(
            "slot.is_net_income@1",
            "-",
            "income_statement",
            "net_income_resolved from the printed income-statement line (release_is_net_income_1 and utilities add-on)",
        ),
        _r(
            "slot.is_operating_income@1",
            "-",
            "income_statement",
            "operating_income_resolved from the printed income-statement line (release_is_operating_income_1)",
        ),
        _r(
            "slot.is_revenue@1",
            "-",
            "income_statement",
            "revenue_resolved from the printed income-statement line (release_is_revenue_1 and utilities add-on)",
        ),
        _r(
            "slot.is_revenue_tagged_total_sum@1",
            "-",
            "income_statement",
            "revenue_resolved where printed revenue lines sum to the filer's tagged total (release_is_revenue_2)",
        ),
    )
}

# Names earlier lane-1 code imports.
RULE_PERIODIC_FORM_ONLY = "source.periodic_form_only@1"
RULE_MATCHING_COPIES = "dedupe.matching_copies@1"
RULE_SIGN_ONLY_COPIES = "dedupe.sign_only_copies@1"
RULE_SHARED_ACCESSION_PRIMARY = "entity.shared_accession_primary_filer@1"
RULE_SHARED_ACCESSION_DEMOTE_COREGISTRANT = (
    "entity.shared_accession_demote_coregistrant_facts@1"
)
RULE_IDENTITY = "identity.cik_name_ticker@1"
RULE_INSTANCE_FALLBACK = "ingest.instance_fallback@1"
KNOWN_RULES = frozenset(RULES)


def parse_rule_ids(raw: str | None) -> frozenset[str]:
    """Comma/space separated IDs. Malformed or unregistered IDs raise."""
    ids: list[str] = []
    for token in re.split(r"[,\s]+", (raw or "").strip()):
        if not token:
            continue
        if not _RULE_ID_RE.match(token):
            raise ValueError(f"malformed rule id {token!r}; expected family.rule@N")
        if token not in RULES:
            raise ValueError(
                f"unregistered rule id {token!r}; register it in common/rule_flags.RULES "
                "(a typo here would silently mean 'off')"
            )
        ids.append(token)
    return frozenset(ids)


def _split_opt_out(raw: str | None) -> tuple[str, frozenset[str]]:
    """Split `off:<id>` opt-out tokens from a SCROONER_RULES_ENABLED value."""
    keep: list[str] = []
    off: list[str] = []
    for token in re.split(r"[,\s]+", (raw or "").strip()):
        if token.startswith(OPT_OUT_PREFIX):
            off.append(token[len(OPT_OUT_PREFIX) :])
        elif token:
            keep.append(token)
    return ",".join(keep), parse_rule_ids(",".join(off))


def _lists(
    environ: Mapping[str, str] | None,
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """(on, dry_run, opted_out). Default-on rules are NOT included in `on` here."""
    env = os.environ if environ is None else environ
    on_raw, off = _split_opt_out(env.get(ENV_ENABLED))
    on, dry = parse_rule_ids(on_raw), parse_rule_ids(env.get(ENV_DRYRUN))
    both = on & dry
    if both:
        raise ValueError(
            f"rule(s) {sorted(both)} are in both {ENV_ENABLED} and {ENV_DRYRUN}"
        )
    clash = off & (on | dry)
    if clash:
        raise ValueError(f"rule(s) {sorted(clash)} are both opted out and on/dry_run")
    return on, dry, off


def enabled_rules(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    on, _dry, off = _lists(environ)
    return on | frozenset(r for r, x in RULES.items() if x.default_on and r not in off)


def rule_mode(rule_id: str, environ: Mapping[str, str] | None = None) -> str:
    if rule_id not in RULES:
        raise ValueError(f"unregistered rule {rule_id!r}")
    on, dry, off = _lists(environ)
    if rule_id in on:
        return ON
    if rule_id in dry:
        return DRY_RUN if RULES[rule_id].dry_run else OFF
    if RULES[rule_id].default_on and rule_id not in off:
        return ON
    return OFF


def rule_enabled(rule_id: str, environ: Mapping[str, str] | None = None) -> bool:
    """True only in mode on."""
    return rule_mode(rule_id, environ) == ON


def rule_dry_run(rule_id: str, environ: Mapping[str, str] | None = None) -> bool:
    return rule_mode(rule_id, environ) == DRY_RUN


SPLIT_BASIS_RULE = "split.event_basis@1"
PER_SHARE_NEVER_DERIVE_RULE = "pershare.never_derive@1"


def per_share_pair_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """True when BOTH split.event_basis@1 and pershare.never_derive@1 are on,
    False when neither is. Exactly one on raises: a half-shipped pair would
    re-base values while derived per-share cells (or the legacy writers)
    still use the old basis."""
    split_on = rule_enabled(SPLIT_BASIS_RULE, environ)
    ru1_on = rule_enabled(PER_SHARE_NEVER_DERIVE_RULE, environ)
    if split_on != ru1_on:
        raise ValueError(
            f"{SPLIT_BASIS_RULE} and {PER_SHARE_NEVER_DERIVE_RULE} ship together: "
            "enable both or neither"
        )
    return split_on


def parse_dispatch_full(
    text: str | None,
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """ "on:a@1,b@1 dry_run:c@1 off:d@1" -> (on, dry_run, off). Empty -> all empty."""
    on: set[str] = set()
    dry: set[str] = set()
    off: set[str] = set()
    for part in (text or "").split():
        mode, sep, ids = part.partition(":")
        if not sep or mode not in (ON, DRY_RUN, OFF):
            raise ValueError(
                f"bad rules input {part!r}; use 'on:id,id dry_run:id off:id'"
            )
        {ON: on, DRY_RUN: dry, OFF: off}[mode].update(parse_rule_ids(ids))
    if on & dry:
        raise ValueError(f"rule(s) {sorted(on & dry)} are both on and dry_run")
    if off & (on | dry):
        raise ValueError(
            f"rule(s) {sorted(off & (on | dry))} are both off and on/dry_run"
        )
    return frozenset(on), frozenset(dry), frozenset(off)


def parse_dispatch(text: str | None) -> tuple[frozenset[str], frozenset[str]]:
    """(on, dry_run) of the dispatch text; opt-outs are in parse_dispatch_full."""
    on, dry, _off = parse_dispatch_full(text)
    return on, dry


def env_lines(text: str | None) -> list[str]:
    on, dry, off = parse_dispatch_full(text)
    lines = []
    enabled = sorted(on) + [OPT_OUT_PREFIX + r for r in sorted(off)]
    if enabled:
        lines.append(f"{ENV_ENABLED}={','.join(enabled)}")
    if dry:
        lines.append(f"{ENV_DRYRUN}={','.join(sorted(dry))}")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--dispatch", default="", help="'on:a@1,b@1 dry_run:c@1' (workflow input)"
    )
    ap.add_argument("--list", action="store_true", help="print the registered rules")
    args = ap.parse_args(argv)
    if args.list:
        for r in RULES.values():
            print(
                f"{r.rule_id}\t{r.rf}\t{r.lane}\tdry_run={'yes' if r.dry_run else 'no'}\t{r.what}"
            )
        return 0
    try:
        for line in env_lines(args.dispatch):
            print(line)
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
