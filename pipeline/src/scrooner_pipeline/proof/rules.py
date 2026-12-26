"""Rule registry for the cell proof: which rules a verdict used, and at what version (ONE-PATH step 1, founder
decision 2026-11-16, data-team/strategy/ONE-PATH-DESIGN-2026-11-16.md).

Why: any change to the proof used to bump the one global DETECTOR_VERSION, and coverage reads only rows of the current
version, so every change re-proved every cell (92% of open cells were `no_proof_row`). Now:

  * every verdict records the rules it used in analytics.cell_proof.checks['rules'] = {rule_id: version}
    (no migration). The record is built by `rules_used` from what ACTUALLY ran: a check key written into `checks`, or
    a Shown predicate for a rule that judges without writing a key. It is never declared by hand per cell;
  * a rule change bumps ONLY that rule's `version` here. A cell is re-proved when a rule it used is no longer at the
    version it ran (`reproof_rules`); every other cell keeps its verdict;
  * a row is current (`row_is_current`) when it is at the global floor DETECTOR_VERSION (prove.py) and every rule in
    its record is at its current version. The floor is for breaking changes: logic no rule owns, or a change that
    must re-prove everything. Bumping it makes every older row history, as before.

Adding a rule = adding one `Rule(...)` to RULES below. `owners` are the functions that implement it; the pin test
(tests/unit/test_detector_version_pin.py) fingerprints them per rule, so editing an owner without bumping that rule's
version fails, and all code NOT owned by a rule stays under the floor pin.

legacy_version: rows written before this registry carry no record. A legacy row ran the rule at `legacy_version`
(0 = the rule did not exist yet, so every cell that would use it is selected). The scoped run (proof/runner.py)
stamps legacy rows whose rules are all unchanged and re-proves the rest. Retire legacy_version at the next floor bump.

After a rule bump: coverage reports each cell whose newest row used the bumped rule as UNCHECKED proof_stale (never
no_proof_row; stale_rules says which rule moved) until `scrooner-proof run --ciks <...> --write --only-stale` (or the
top100_flow.sh proof step) re-proves it. The pin test also pins every rule's version (RULE_VERSIONS) so a bump is seen.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

# the key inside analytics.cell_proof.checks that carries the record
RULES_KEY = "rules"
# why a stated_zero / text_stated claim stays UNCHECKED: no filing text is stored to find its quote in (audit row 27)
TEXT_NOT_STORED = "filing_text_not_stored"


@dataclass(frozen=True)
class Rule:
    id: str
    version: int
    legacy_version: int = 1
    # a rule that runs writes one of these keys into the proof's checks
    check_keys: tuple[str, ...] = ()
    # a rule that judges without writing a key (or whose use is knowable from the cell alone): predicate on Shown
    applies: Callable[[Any], bool] | None = None
    # "module/path.py:function" implementing the rule, fingerprinted per rule by the pin test
    owners: tuple[str, ...] = ()
    note: str = ""
    # stored-cell selector: the data points (base names, no _resolved suffix) whose STORED cells the rule can change. A
    # rule_version re-prove targets the companies holding cells of these data points (orchestrator ProofRuleUsage), not
    # every company with an open verdict. A check-key-only rule (no `applies`) is recorded on a row only after it ran, so
    # without this it cannot reach cells judged before it existed. Empty = no selector.
    data_points: tuple[str, ...] = ()

    def selects(self, data_point_name: str) -> bool:
        """The stored cell `data_point_name` (e.g. cost_of_revenue_resolved) is one this rule can change. Pure."""
        base = data_point_name
        for suffix in ("_sanity_resolved", "_resolved"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        return base in self.data_points


def has_stored_cell_selector(rule: Rule) -> bool:
    """A rule whose affected stored cells are knowable before it runs: an `applies` predicate or a data-point selector."""
    return rule.applies is not None or bool(rule.data_points)


def _component_sum(shown: Any) -> bool:
    c = getattr(shown, "claim", None)
    return c is not None and c.kind == "component" and len(c.parts) > 1


def _has_splits(shown: Any) -> bool:
    return bool(getattr(shown, "combined_splits", ()))


def _stated_zero(shown: Any) -> bool:
    return bool(getattr(shown, "stated_zero", False))


def _text_stated(shown: Any) -> bool:
    return bool(getattr(shown, "text_stated", False))


def _never(_shown: Any) -> bool:
    # a flag-gated check: no stored row is ever selected by it, so registering it re-proves nothing (orchestrator
    # ProofRuleUsage treats a rule without a selector as "every company with an open verdict")
    return False


def _always(_shown: Any) -> bool:
    return True


def _authority_skips(shown: Any) -> bool:
    return bool(getattr(shown, "authority_skips", ()))


def _computed_source(shown: Any) -> bool:
    return bool(getattr(shown, "computed_source", False))


def _amendment_place(shown: Any) -> bool:
    return bool(getattr(shown, "amendment_reordered", False))


def _rounding_reprint(shown: Any) -> bool:
    return bool(getattr(shown, "rounding_reprint", False))


def _tag_sum(shown: Any) -> bool:
    return len(getattr(shown, "tags", ()) or ()) > 1 and not _component_sum(shown)


def _printed_zero_cell(shown: Any) -> bool:
    return (
        bool(getattr(shown, "printed_zero", False))
        and getattr(shown, "value", None) == 0
    )


def _derived_parts_cell(shown: Any) -> bool:
    from scrooner_pipeline.proof.derived_parts import selects

    return selects(shown)


def _element_family_dp(shown: Any) -> bool:
    from scrooner_pipeline.proof.prove import ELEMENT_FAMILY

    return getattr(shown, "data_point_name", "") in ELEMENT_FAMILY


RULES: dict[str, Rule] = {
    r.id: r
    for r in (
        # per-cell checks written into `checks` by prove.py (their key is the rule)
        Rule("claim", 1, check_keys=("claim",)),
        Rule("period_length", 1, check_keys=("period_length",)),
        Rule("statement_face", 1, check_keys=("statement_face",)),
        # the filing re-read by a route that never uses the resolver's line (proof/independent.py); runs only under
        # the flag proof.independent_reading@1. Its version is recorded only where it decided a verdict (mode on): the
        # reading itself is compared by content (runner.result_moved), so a dry run is not rewritten by a version bump
        Rule(
            "independent_reading",
            5,
            legacy_version=0,
            check_keys=("independent_reading_decided",),
            applies=_never,
        ),
        Rule(
            "identity_tie",
            1,
            check_keys=("identity_tie",),
            owners=("proof/prove.py:_check_identity_tie",),
        ),
        Rule(
            "components_sum",
            1,
            check_keys=("components_sum",),
            owners=("proof/prove.py:_check_components_sum",),
        ),
        Rule("unit_scale", 1, check_keys=("unit_scale",)),
        Rule(
            "component_parts",
            6,  # 6: guard A reason split, calc_child_missing / calc_does_not_tie (Ritwik 2026-12-26)
            check_keys=("component_parts",),
            owners=(
                "proof/prove.py:prove_component",
                "proof/prove.py:sign_judged_elsewhere",
                "proof/prove.py:untied_parents",
                "proof/prove.py:_arcs_add_up",
                "proof/filing_signs.py:base_name",
                "proof/filing_signs.py:_is_interest",
                "proof/filing_signs.py:_paths",
                "proof/filing_signs.py:_nearest_anchor_signs",
                "proof/filing_signs.py:_face_signs",
                "proof/filing_signs.py:_unrelated_totals",
                "proof/filing_signs.py:filing_signs",
                "proof/filing_signs.py:printed_total",
            ),
            note="v2 (2026-11-22): every part is read from the filing the shown value comes from; a structure of "
            "another accession leaves the cell UNCHECKED (parts_not_in_the_shown_filing), never a cross-vintage "
            "mismatch (GOOG G&A FY2017 6,872 own-year vs 6,840 latest print). v3 (2026-11-22): handed another "
            "accession's structure, the parts are fetched from the shown filing's own structure (same accession) and "
            "proved there; UNCHECKED parts_not_in_the_shown_filing only when that filing is not held or prints none "
            "of the parts. v4 (X244, 2026-12-26, MAN other_income_expense_net -163.8M for -4.4M): a part's sign is read "
            "from the filing (calc weight, else explicit face presentation; proof/filing_signs.py), never from the map; a "
            "part without one leaves the sum UNCHECKED, and a printed calc total of exactly these parts wins",
        ),
        Rule("printed_zero", 1, check_keys=("printed_zero",)),
        Rule(
            "face_label_count",
            2,
            legacy_version=0,
            check_keys=("face_label_count",),
            owners=("proof/prove.py:face_label_value",),
            data_points=("shares_outstanding",),
            note="2026-12-26: a redeemable common share count printed only in the face line's label is re-read from that "
            "label (accession, R page, exact string)",
        ),
        Rule("restated_history", 1, check_keys=("restated_history",)),
        Rule(
            "pre_filing",
            2,
            check_keys=("pre_filing",),
            note="v2 (2026-11-29): a date the filing's cash-flow statement prints is no pre-filing period (rule "
            "cf_period_column), so every earlier pre_filing verdict is re-proved",
        ),
        Rule(
            "cf_period_column",
            1,
            legacy_version=0,
            check_keys=("cf_period_column",),
            owners=(
                "proof/prove.py:cf_instant_line",
                "proof/prove.py:prove_on_cf_column",
            ),
            note="2026-11-29 (CRWD cash 2018-01-31): a filing whose balance sheet starts later but whose cash-flow "
            "statement prints the date (end or beginning of period) presents the period; proven on that CF line, "
            "never hidden as pre_filing_period",
        ),
        Rule("derivation", 1, check_keys=("derivation", "derivation_attempt")),
        Rule(
            "non_interest_band",
            1,
            check_keys=("non_interest_band",),
            owners=("proof/prove.py:non_interest_band",),
        ),
        Rule("filer_xbrl_correction", 1, check_keys=("filer_xbrl_correction",)),
        Rule(
            "role_label_fit",
            1,
            legacy_version=0,
            check_keys=("role_label_fit",),
            owners=("proof/prove.py:_role_label_misfit",),
            data_points=("cost_of_revenue",),
            note="v1 (X145, C cost_of_revenue FY2017-20): the located line's own label must fit the role "
            "(roles.csv fallback_label / fallback_label_not, common/role_label.py, the resolver's function); "
            "a tag match alone never proves",
        ),
        Rule("quarantine_lifted", 1, check_keys=("quarantine_lifted",)),
        Rule(
            "filer_calc_omits_face_line",
            1,
            legacy_version=0,
            check_keys=("filer_calc_omits_face_line",),
            owners=(
                "common/filer_calc_lift.py:face_gap_tie",
                "proof/identities.py:apply_face_gaps",
                "proof/identities.py:mark_face_gaps",
            ),
        ),
        # v2 (2026-12-22): one decision with the resolver (common/debt_perimeter): a note finance lease is inside a claimed
        # debt line only by the evidence note_lease_inside names (location list read back from the resolver row, calc
        # arc, LTD tie, equal claimed line, debt-and-lease total), else owed; a face current line inside a claimed figure
        # including current maturities (current_inside_total, VST FY2022) is not owed
        Rule(
            "perimeter",
            3,  # v3: + the company location list kind (2026-12-22 sample)
            check_keys=("perimeter",),
            owners=(
                "proof/perimeter.py:apply_perimeter",
                "proof/perimeter.py:_current_inside_claimed_total",
                "proof/perimeter.py:_note_lease_inside",
                "common/debt_perimeter.py:note_lease_inside",
                "common/debt_perimeter.py:extensible_list_in_flags",
                "common/debt_perimeter.py:current_inside_total",
            ),
            data_points=("total_debt",),
        ),
        # the cross-cell identities run over every served cell of a period (apply_identities)
        Rule("identities", 1, check_keys=("identity",), applies=_always),
        # M1 review 2026-11-29: narrow rules, so the rule-scoped re-prove selects only the cells they judged (a bump of
        # identities or perimeter would mark every cell that ran them stale)
        Rule(
            "identity_costs_and_expenses",
            1,
            legacy_version=0,
            check_keys=("identity_costs_and_expenses",),
            owners=("proof/identities.py:opex_includes_cost_of_revenue",),
            data_points=(
                "revenue",
                "cost_of_revenue",
                "operating_expenses",
                "operating_income",
            ),
            note="v1 (ORCL FY2024): with no gross profit cell and the served opex the single CostsAndExpenses total, the "
            "hand fallback is revenue - opex = OI; cost of revenue is inside opex, never a second operand",
        ),
        Rule(
            "identity_face_operating_items",
            1,
            legacy_version=0,
            check_keys=("identity_face_operating_items",),
            owners=(
                "proof/identities.py:face_operating_items",
                "proof/identities.py:_calc_descendants",
            ),
            data_points=(
                "revenue",
                "cost_of_revenue",
                "gross_profit",
                "operating_expenses",
                "operating_income",
            ),
            note="v1 (UDR FY2024, 2026-12-21): the operating-income hand fallback counts the lines the income statement "
            "prints after the served expense total (a calc parent) and before operating income, outside every "
            "operand's calc tree (gains on sale, equity income, impairment, litigation): their signed sum must equal "
            "the residual, all of them, within the operands' rounding",
        ),
        Rule(
            "component_part_not_presented",
            1,
            legacy_version=0,
            check_keys=("component_part_not_presented",),
            owners=(
                "proof/absent_parts.py:not_presented_parts",
                "proof/absent_parts.py:apply_absent_parts",
            ),
            data_points=(
                "operating_expenses",
                "other_income_expense_net",
                "total_debt",
                "depreciation_and_amortization",
                "capex",
                "cost_of_revenue",
                "accounts_payable",
                "sga_expense",
                "net_income",
            ),
            note="v1 (2026-12-22): an UNCHECKED component sum whose missing parts the shown filing prints on no face "
            "statement (aliases included) is re-proved with those parts absent; taken only when PROVEN (the shown "
            "value is the signed sum of the parts the filing prints, within their rounding)",
        ),
        Rule(
            "perimeter_family_total",
            3,  # v3 with perimeter v3; v2 (2026-12-22): missing_parts calls the shared note-lease decision (rule perimeter v2)
            legacy_version=0,
            check_keys=("perimeter_family_total",),
            owners=(
                "proof/perimeter.py:missing_parts",
                "proof/perimeter.py:stated_tags",
            ),
            data_points=("total_debt",),
            note="v1 (CRM total_debt FY2018): a text_stated cell is judged on the elements its locator names, and a "
            "claim naming a lease family's total carries the parts printed beside it",
        ),
        # Ritwik 2026-12-26: debt printed in no balance sheet line is not PROVEN while the note's print is not read
        Rule(
            "note_only_debt",
            1,
            legacy_version=0,
            check_keys=("note_only_debt",),
            owners=(
                "proof/note_debt.py:_member_line_is_the_face_line",
                "proof/note_debt.py:note_only_amounts",
                "proof/note_debt.py:apply_note_only_debt",
            ),
            data_points=("total_debt",),
        ),
        # X252 (2026-12-26): a total is never PROVEN while a line of it is left out without a recorded reason
        Rule(
            "omitted_lines",
            1,
            legacy_version=0,
            check_keys=("omitted_lines",),
            owners=(
                "proof/omitted_lines.py:claimed_tags",
                "proof/omitted_lines.py:_value",
                "proof/omitted_lines.py:_below",
                "proof/omitted_lines.py:_above",
                "proof/omitted_lines.py:_liability_line",
                "proof/omitted_lines.py:_why_left_out",
                "proof/omitted_lines.py:omitted_lines",
                "proof/omitted_lines.py:apply_omitted_lines",
            ),
            data_points=(
                "total_debt",
                "operating_expenses",
                "cost_of_revenue",
                "sga_expense",
                "depreciation_and_amortization",
                "accounts_payable",
                "revenue",
            ),
            note="v1 (X252; CACC total_debt 2017-12-31 without the face senior notes, DKS 2018-05-05 without the "
            "revolver, both PROVEN): a balance sheet debt line, or a calc child of the data point's printed total, "
            "outside the claim without an exclusion reason leaves the cell UNCHECKED",
        ),
        # v22 (2026-11-16): the FIRST rule-scoped changes
        Rule(
            "component_sum_authority",
            4,
            legacy_version=1,
            applies=_component_sum,
            owners=(
                "proof/shown.py:component_sum_authority_by_era",
                "proof/shown.py:component_sum_authority",
                "proof/shown.py:renamed_part_printed",
            ),
            note="v2: a filing's column is read with the cell's own parts when the filing's era part is not printed "
            "there (TMO total_debt Dec-2020). v3 (2026-11-29): a part absent from a filing's column is no zero when the "
            "column prints the line under another tag the map names a component of the concept in some era (IBM Q3-2020 "
            "10-Q prints Dec-2019 long-term debt as LongTermDebtNoncurrent; its 8,797M ST borrowings was judged the total). "
            "v4 (2026-12-26): the filings are ordered by the shared selector (an amendment in its original's place, X233) and a "
            "sum that only re-rounds an earlier print is read from that print (X237)",
        ),
        # 2026-12-25 (AES / MKTX quarter cells, floor unchanged): four new rules own the new verdict paths
        Rule(
            "computed_quarter_source",
            1,
            legacy_version=0,
            applies=_computed_source,
            owners=("proof/shown.py:derived_and_source",),
            note="v1: a quarter with several source facts of which none states it is computed, and a computed quarter "
            "comes from the filing of its longer year-to-date (AES dividends Q2, MKTX Q4 2016)",
        ),
        Rule(
            "amendment_place",
            1,
            legacy_version=0,
            applies=_amendment_place,
            owners=("common/authority.py:filing_places",),
            note="v1 (X233, AIFC inventory and PPE 2016): an amendment takes its original filing's place in the order, "
            "not its own filing date",
        ),
        Rule(
            "rounding_reprint",
            1,
            legacy_version=0,
            applies=_rounding_reprint,
            owners=(
                "common/authority.py:precise_print",
                "common/authority.py:rounding_tolerance",
                "common/authority.py:same_print",
            ),
            note="v1 (decision 12 precision, XXI total_liabilities 2025-12-31): a later print that differs only within "
            "its own XBRL decimals (footed total: up to 1.5 units) does not replace the finer earlier print",
        ),
        Rule(
            "quarter_from_ytd",
            1,
            legacy_version=0,
            check_keys=("quarter_from_ytd",),
            owners=("proof/prove.py:prove_quarter_from_ytd",),
            note="v1: a face with only year-to-date columns gives the quarter by subtraction (buyback year-to-date 0)",
        ),
        Rule(
            "equity_statement_column",
            1,
            legacy_version=0,
            check_keys=("equity_statement_column",),
            owners=("proof/prove.py:prove_on_equity_column",),
            data_points=("stockholders_equity",),
            note="v1: an opening parent-equity balance the statement of changes in equity prints is presented",
        ),
        Rule(
            "prior_quarter_vintage",
            1,
            legacy_version=0,
            check_keys=("prior_vintage",),
            owners=(
                "proof/runner.py:_other_prior",
                "proof/runner.py:_with_total_element",
                "proof/runner.py:_nearest_filing",
            ),
            note="v1: the prior year-to-date of a comparative quarter comes from the filing one year after the prior "
            "quarter, else from the original prior filing's total cash-flow line (MKTX 2016)",
        ),
        Rule(
            "resolver_beats_combined",
            8,
            legacy_version=0,
            applies=_has_splits,
            owners=(
                "proof/shown.py:resolver_decision_beats_combined",
                "proof/shown.py:load_shown",
            ),
            note="v1 (ONE-PATH, founder 2026-11-16): a structural (resolver) concept/component row of the cell beats an "
            "older company_tag_map combined row; the combined veto no longer fires. Selects the cells a combined row "
            "spans (the cells whose verdict can change). v2 (2026-11-22): load_shown also loads the concepts of served "
            "stated_zero/text_stated/printed_zero values (no map claim row), so such a cell gets a proof row instead of "
            "surfacing as UNCHECKED no_proof_row (GILD interest_income FY2024); existing verdicts do not change. v3 "
            "(2026-11-23, resolver .90): load_shown calls the authority_tag_sum and authority_copy_role helpers; the cells "
            "whose verdict can change are selected by those two rules. v4 (2026-11-28): load_shown applies rule "
            "authority_tag_sum only when the source tags sum to the shown value (authority_tag_sum v2 selects the cells). v5 (2026-11-29): load_shown vetoes an absent-part zero when the "
            "column prints the part's line under a renamed component tag (component_sum_authority v3 selects the cells). v6 (2026-12-05): load_shown passes the period's NCI parts to authority_skips (authority_copy_role v3 selects the cells). v7 (2026-12-25): load_shown reads source fact periods and takes derived / accession from derived_and_source (computed_quarter_source v1 selects the cells). v8 (2026-12-26): load_shown sets Shown.amendment_reordered "
            "(amendment_place v1 selects the cells) and Shown.rounding_reprint (rounding_reprint v1)",
        ),
        # close-out 2026-11-23 (resolver .90): cells decided by a filing read but left open by the proof
        Rule(
            "authority_tag_sum",
            2,
            legacy_version=0,
            applies=_tag_sum,
            owners=("proof/shown.py:tag_sum_parts",),
            note="v1: a cell served from several tags without a component claim is judged as the signed sum of its own "
            "source tags in the latest filing printing every part, never one tag's copy against the total (TMO total_debt "
            "FY2018/2020 judged against DebtCurrent alone, IBM FY2019-21 against ShortTermBorrowings). v2 (2026-11-28): only when the "
            "source tags DO sum to the shown value; tags that are alternatives (shown = one tag's value, MSFT SG&A) are no "
            "sum and keep the per-copy authority and disagreement history (v1 dropped both: test_cell_proof_same_filing_db)",
        ),
        Rule(
            "authority_copy_role",
            3,
            legacy_version=0,
            applies=_authority_skips,
            owners=(
                "proof/shown.py:authority_skips",
                "proof/shown.py:_print_unit",
                "proof/shown.py:load_nci_parts",
            ),
            note="v1: a disagreeing copy is no authority when it is a coarser print of the shown figure (ruling 15: LRCX "
            "goodwill FY2024, MRK amortization FY2021-22), a per-share copy at the filer's monetary scale (STX DPS), or a "
            "part line of its filing (its tag a calc child of another copy of the cell there: PFE 'Product revenues' FY2021). v2 "
            "(2026-11-29): a copy equal to minus the shown value is no disagreement (sign_only; QCOM cf_inventory_change FY2017-19, "
            "DIS interest_expense FY2021-22); the printed-line check judges the value and sign. v3 (2026-12-05): a copy tagged with the including-NCI variant of a parent measure (equity incl NCI, ProfitLoss, comprehensive income incl NCI) that equals the shown value plus an NCI part of the same filing and period is the consolidated total, no authority (nci_inclusive_total; VZ/PG/T parent equity, ruling 2026-11-21 pm)",
        ),
        Rule(
            "printed_zero_note",
            1,
            legacy_version=0,
            check_keys=("printed_zero_note",),
            applies=_printed_zero_cell,
            owners=("proof/prove.py:printed_zero_note",),
            note="v1: a printed_zero cell on the note path is proven when the filing presents the claim's tag with no value "
            "for the column (a printed dash; BA DPS FY2020-21)",
        ),
        Rule(
            "element_family",
            1,
            legacy_version=0,
            applies=_element_family_dp,
            owners=("proof/prove.py:element_family_claim",),
            note="v1: where the company's claim locates no line, the data point's element family (prove.ELEMENT_FAMILY: "
            "interest_income incl. InvestmentIncomeInterest and InterestIncomeOperating) is searched on the statement "
            "(CRWD FY2023-24)",
        ),
        Rule(
            "split_parts",
            2,
            legacy_version=0,
            check_keys=("split_parts",),
            applies=_has_splits,
            owners=(
                "proof/identities.py:_check_splits",
                "proof/shown.py:combined_splits_for",
            ),
            note="v1: split parts of a combined face line must sum to it (founder decision 2026-11-16). v2 "
            "(2026-11-22): the sum is SIGNED (calc weight, else polarity: an expense part enters a net line "
            "negatively); v1 added interest expense to MRK's 'Other (income) expense, net' and failed it",
        ),
        # Stage 4 Prove, M1 (2026-11-29): total_debt_resolved had no proof path without a company_tag_map claim
        Rule(
            "debt_composition",
            1,
            legacy_version=0,
            check_keys=("debt_composition",),
            owners=("proof/prove.py:prove_debt_composition",),
            note="v1: a total_debt_resolved cell with no company_tag_map claim is proven as the sum of its own source "
            "tags when every one is a composition tag (prove.DEBT_COMPOSITION_TAGS, mapper/concept_fallback), each "
            "part read from the shown value's own filing (prove_component), then the perimeter post-pass requires the "
            "face short-term debt lines and the finance-lease liability (founder 2026-11-04); a tag outside the "
            "composition stays UNCHECKED",
        ),
        # Stage 4 Prove (2026-12-22): 13,302 badged derived FY/instant cells had no proof path (prove_derived reaches
        # quarters only)
        Rule(
            "derived_parts",
            1,
            legacy_version=0,
            check_keys=("derived_parts",),
            applies=_derived_parts_cell,
            owners=(
                "proof/derived_parts.py:base",
                "proof/derived_parts.py:selects",
                "proof/derived_parts.py:_uom",
                "proof/derived_parts.py:total",
                "proof/derived_parts.py:element_value",
                "proof/derived_parts.py:_cell_part",
                "proof/derived_parts.py:gross_profit_parts",
                "proof/derived_parts.py:total_liabilities_parts",
                "proof/derived_parts.py:pair_parts",
                "proof/derived_parts.py:candidates",
                "proof/derived_parts.py:prove_derived_parts",
                "proof/derived_parts.py:apply_derived_parts",
                "mapper/derived_cells.py:_total_liabilities",
                "proof/shown.py:stated_family_concepts",
            ),
            data_points=(
                "gross_profit",
                "total_liabilities",
                "shares_outstanding",
                "stockholders_equity",
                "comprehensive_income",
            ),
            note="v1: a derived-not-printed FY or instant cell (no source fact; gross profit C1, total liabilities C2, "
            "the DERIVED_DIRECT pairs) is PROVEN when ONE filing proves every part (a PROVEN cell located in it, or an "
            "undimensioned face value of it at the column) and the signed sum equals the shown value exactly; else "
            "UNCHECKED derived_parts_unproven / derived_parts_differ. shown.stated_family_concepts loads the "
            "derived-not-printed family (2,135 shares_outstanding cells had no proof row)",
        ),
        # stated zero (ruling 2026-11-16): a cell served from a zero the filing states, value_source stated_zero
        Rule(
            "stated_zero",
            2,
            legacy_version=0,
            check_keys=("stated_zero",),
            applies=_stated_zero,
            owners=(
                "proof/prove.py:stated_zero_problem",
                "proof/prove.py:prove_stated_zero",
                "proof/prove.py:_unchecked_stated",
            ),
            note="v2 (audit row 27): never PROVEN from the claim's own fields; a complete claim is UNCHECKED "
            "filing_text_not_stored until the quote can be located in stored filing text",
        ),
        # text stated (Dhairya 2026-11-16): a NONZERO value stated in filing text, value_source text_stated
        Rule(
            "text_stated",
            2,
            legacy_version=0,
            check_keys=("text_stated",),
            applies=_text_stated,
            owners=(
                "proof/prove.py:text_stated_problem",
                "proof/prove.py:prove_text_stated",
                "proof/prove.py:_unchecked_stated",
            ),
            note="v2 (audit row 27): never PROVEN from the claim's own fields; a complete claim is UNCHECKED "
            "filing_text_not_stored until the quote can be located in stored filing text",
        ),
    )
}


def rules_used(shown: Any, checks: Mapping[str, Any]) -> dict[str, int]:
    """{rule_id: version} of the rules this cell's proof used: a rule whose check key is in `checks`, or whose Shown
    predicate holds. Pure; the record written at proof time and the selection for a stored row use this one function."""
    out: dict[str, int] = {}
    for r in RULES.values():
        if any(k in checks for k in r.check_keys) or (
            r.applies is not None and shown is not None and r.applies(shown)
        ):
            out[r.id] = r.version
    return dict(sorted(out.items()))


def stored_rules(checks: Mapping[str, Any] | None) -> dict[str, int] | None:
    """The record of a stored row (None = a legacy row without one)."""
    rec = (checks or {}).get(RULES_KEY)
    return dict(rec) if isinstance(rec, dict) else None


def rules_current(rec: Mapping[str, int] | None) -> bool:
    """True when `rec` exists and every rule in it is a registered rule at its current version."""
    if rec is None:
        return False
    return all(rid in RULES and RULES[rid].version == v for rid, v in rec.items())


def row_is_current(
    detector_version: str | None, checks: Mapping[str, Any] | None, floor: str
) -> bool:
    """A proof row is the cell's verdict when it is at the floor version AND every rule it used is at its current
    version. A row without a record (legacy, not yet stamped) is not current: it cannot show which rules it ran."""
    return detector_version == floor and rules_current(stored_rules(checks))


def stale_rules(checks: Mapping[str, Any] | None) -> list[str]:
    """Why a floor-version row is not current, as 'rule:v<stored>->v<current>' (a rule no longer registered:
    'rule:v<stored>->gone'; a row without a record: 'unrecorded'). Empty = the row is current. Pure. Coverage reports
    such a cell as proof_stale (a verdict exists but a rule it used moved), never no_proof_row."""
    rec = stored_rules(checks)
    if rec is None:
        return ["unrecorded"]
    return [
        f"{rid}:v{v}->" + (f"v{RULES[rid].version}" if rid in RULES else "gone")
        for rid, v in sorted(rec.items())
        if rid not in RULES or RULES[rid].version != v
    ]


def row_holds_disagree(
    detector_version: str | None, checks: Mapping[str, Any] | None, floor: str
) -> bool:
    """The mapper's proof guard keeps a wrong value held. Same as row_is_current, except an UNSTAMPED floor row still
    holds (the transition: a hold must not silently drop before the scoped run has judged the row)."""
    if detector_version != floor:
        return False
    rec = stored_rules(checks)
    return True if rec is None else rules_current(rec)


def reproof_rules(
    stored: Mapping[str, int] | None, shown: Any, checks: Mapping[str, Any]
) -> list[str]:
    """Why a stored row at the floor must be proved again: the rules it used (or that the cell would use now) whose
    version moved. Empty = the verdict stands. A legacy row (stored None) ran each rule at its legacy_version."""
    used = rules_used(shown, checks)
    eff = (
        dict(stored)
        if stored is not None
        else {rid: RULES[rid].legacy_version for rid in used}
    )
    out = {rid for rid, v in used.items() if eff.get(rid) != v}
    out |= {
        rid for rid, v in eff.items() if rid not in RULES or RULES[rid].version != v
    }
    return sorted(out)
