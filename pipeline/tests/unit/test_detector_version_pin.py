"""Guard rail: a change to the proof's verdict logic must bump a version (ONE-PATH step 1, 2026-11-16).

Two pins. (1) Code a rule OWNS (proof/rules.py Rule.owners) is fingerprinted per rule: editing an owner function
fails until that rule's `version` is bumped and its pin here is re-set. Only the cells that used the rule are
re-proved. (2) Everything else in the verdict sources is pinned together with the global floor DETECTOR_VERSION
(proof/prove.py): a change there bumps the floor and re-proves every cell, exactly as before.

Original rationale of the floor:

The mapper's proof guard (company_tag_map._load_proof_disagree) reads only proof rows of the CURRENT detector
version. If prove.py / shown.py change what a verdict means but the version stays, old DISAGREE rows keep
holding cells the fixed proof never re-judges (MSFT sga_expense FY2016-17, 2026-11-13).

How: a sha256 of the AST (comments and formatting do not count) of every verdict-relevant source is pinned next
to the version it belongs with. Editing any of them fails this test until the pin is updated TOGETHER with a
DETECTOR_VERSION bump (a pure refactor that keeps verdicts the same may re-pin the hash with the same version,
said so in the commit message).
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from scrooner_pipeline.proof.prove import DETECTOR_VERSION
from scrooner_pipeline.proof.rules import RULES

SRC = Path(__file__).resolve().parents[2] / "src" / "scrooner_pipeline"
VERDICT_SOURCES = (
    "proof/prove.py",
    "proof/shown.py",
    "proof/dims.py",
    "proof/identities.py",
    "proof/perimeter.py",
    "common/debt_perimeter.py",
    "proof/absent_parts.py",
    "proof/fsn_db.py",
    "common/filer_xbrl_errors.py",
    "common/filer_calc_lift.py",
    "common/fsn_dropped_facts.py",
    "common/authority.py",
    "common/presentation_scale.py",
    "common/tag_aliases.py",
    "common/instance_facts.py",
    "common/polarity.py",
    "proof/filing_signs.py",
    "proof/omitted_lines.py",
    "proof/note_debt.py",
)

PINNED_VERSION = "cell_proof_v21_2026-11-16"
# 2026-12-27: re-pinned at the same floor; fsn_db.filing_currency calls convertible_currency, which is the old one-currency
# rule that reporting_currency had before it became fail closed: the same filings are read in the same currency.
# 2026-11-29: same floor; authority_skips sign_only (authority_copy_role v2: QCOM cf_inventory_change, DIS interest_expense); renamed_part_printed (rule component_sum_authority v3, resolver_beats_combined v5): an absent-part zero is vetoed when the column prints the line under a renamed component tag (IBM total_debt FY2019-21)
# 2026-11-28: re-pinned at the same floor; common/authority.py reads face rows through the local FSN read cache (egress fix), same rows, no verdict change
# 2026-11-22: re-pinned at the same floor; prove_component moved under rule component_parts (v2), no floor change
# 2026-11-22: re-pinned at the same floor; stated_family_concepts added to shown.py (loads cells that had no proof row), no verdict changes; rule resolver_beats_combined v2 (load_shown)
# 2026-11-23 (resolver .90): re-pinned at the same floor; the verdict changes live in the new rules authority_tag_sum,
# authority_copy_role, printed_zero_note and element_family (their call sites in locate/prove_note/load_shown and the
# Shown.authority_skips field change no verdict a rule does not select); resolver_beats_combined v3 (load_shown)
# 2026-11-28: same floor and hash; the identity web (3b15184b7) moved out of proof/identities.py into
# proof/identity_web.py (certification only, no verdict caller). Rule pins: e5f031779 authority_tag_sum v2,
# resolver_beats_combined v4 (load_shown).
# 2026-11-29 (Stage 4 Prove, M1): re-pinned at the same floor; prove.py gains the DEBT_COMPOSITION_TAGS constant and the
# call site of the new rule debt_composition in _prove_cell. The call returns None (old path unchanged) for every cell
# the rule does not select (total_debt_resolved without a claim, composition tags only); the verdicts that change are
# the rule's (legacy_version 0, so the rule-scoped re-prove selects exactly them).
# 2026-11-29 (Stage 3 Resolve, M1 review): re-pinned at the same floor; two new rules own the changed verdicts:
# identity_costs_and_expenses v1 (its branch in _check_period records the key on the period's cells, ORCL FY2024) and
# perimeter_family_total v1 (apply_perimeter records the key, CRM total_debt FY2018); legacy_version 0, so the
# rule-scoped re-prove selects exactly the cells that ran them.
# 2026-11-29 (Stage 3 Resolve, M3-cert): re-pinned at the same floor; the call sites of the new rule cf_period_column in
# _prove_cell (pre-filing branch and statement-face failure of an instant cell). The rule changes only cells whose old
# verdict was NOT_PRESENTED pre_filing_period / value_in_note_not_on_statement_face while the filing's cash flow prints the
# date (CRWD cash 2018-01-31); pre_filing is bumped to v2 so those rows are re-proved; the rule's legacy_version is 0.
# 2026-12-05: re-pinned at the same floor; shown.py gains load_nci_parts (owned by authority_copy_role v3) and its call in
# load_shown, which passes the cell period's NCI parts to authority_skips: only cells whose authoritative copy is an
# including-NCI total equal to shown + NCI change verdict (rule-scoped re-prove: VZ/PG/T parent equity).
# 2026-12-05 (X145): re-pinned at the same floor; prove.py gains the call sites of the new rule role_label_fit (owner
# _role_label_misfit) in _prove_cell and prove_derived. The call is a no-op for every data point without a roles.csv label
# rule (only cost_of_revenue has one); the verdicts that change are the rule's (legacy_version 0: rule-scoped re-prove).
# 2026-12-21: re-pinned at the same floor; identities.py gains the call site (add_oi in _check_period) of the new rule
# identity_face_operating_items v1 (UDR FY2024: printed operating items below the expense total). The call changes only
# operating-income hand-fallback breaks the filing's face explains; legacy_version 0, so the rule-scoped re-prove selects them.
# 2026-12-22: re-pinned at the same floor; proof/absent_parts.py (new verdict source, every function owned by the new rule
# component_part_not_presented v1, legacy_version 0: the rule-scoped re-prove selects exactly the cells it lifts).
# 2026-12-22: re-pinned at the same floor; b807a539c reverted (perimeter.complete_claim and the DEBT_COMPOSITION_TAGS
# perimeter parts out, debt_composition back to v1): one total_debt writer, the line_map resolver.
# 2026-12-22: re-pinned at the same floor; the perimeter rule (v2) owns its decision functions and the shared resolver/proof
# decision common/debt_perimeter.py (now a verdict source): one note-finance-lease location decision with total_debt.py.
# Same day: v3, the company's own location list (other filings 'in') is an evidence kind (32-filing sample, seed 20261222).
# 2026-12-22 (Stage 4 Prove): re-pinned at the same floor; shown.stated_family_concepts moved under the new rule
# derived_parts (its owner; it also loads the derived-not-printed family's concepts). Its body leaves the floor hash; the
# verdicts that change are the rule's (cells with no proof row before, and the derived FY/instant cells it selects;
# legacy_version 0, so the rule-scoped re-prove selects exactly them).
# 2026-12-25 (reporting currency, work/reporting-currency-2): re-pinned at the same floor and the same rule versions (component_parts
# stays v3, cf_period_column v1). The proof now reads the filing's ONE currency (FilingStructure.currency, set by fsn_db.filing_currency) instead of the
# literal "USD" in find_value / uom_matches / _finish / dims; while common/reporting_currency.USD_LAYER_SERVES is False that currency
# is always "USD", so every verdict is unchanged (test_proof_native_currency pins the switch-off path). When the switch is flipped,
# non-USD filings are proved for the first time: bump DETECTOR_VERSION in that same change (re-proves every cell).
# 2026-12-25 (RULEBOOK D21, VIAV): re-pinned at the same floor; common/instance_facts.py also reads the committed
# sale-leaseback evidence (SaleLeasebackTransactionDescriptionAxis members) and perimeter.instance_missing skips any axis but
# BalanceSheetLocation. No existing verdict changes: a lookup hits the new rows only for a part naming their segments (no
# claim carried one before), and no transaction member ever read as an outside-debt location (names hold no 'Liabilit').
# 2026-12-25 (throughput, audit row 18): re-pinned at the same floor; proof/runner.py and proof/shown.py read one company's
# resolver files (structural_direct.claims_for) instead of parsing the whole directory. Same claims, no verdict changes
# (test_resolver_per_company_read.py).
# 2026-12-25 (merge of the two re-pins above: reporting currency + audit row 18): the combined tree of both; same floor.
# 2026-12-25 (merge): also common/authority.py FaceIndex.statement_filing answers from a column index instead of walking
# every print (speed only). Same filing: tests/unit/test_statement_filing_index.py compares it with the walk, and one
# company's 1,707 proof rows (CIK 0000882184) came out identical before and after.
# 2026-12-25 (audit row 27): re-pinned at the same floor; prove.py imports TEXT_NOT_STORED. The verdicts that change are
# rules stated_zero and text_stated (v2), which own the changed code and select exactly their own cells.
# 2026-12-25 (rule filer_calc_omits_face_line): re-pinned at the same floor. The verdicts that change are the new rule's
# (legacy_version 0; it owns face_gap_tie, apply_face_gaps and mark_face_gaps); outside those, the change is its
# constants, the CheckRow.face_gap slot and the two calls into it.
# 2026-12-25 (face_gap_tie review fix: lines count only after the liabilities section): re-pinned at the same floor;
# outside the rule's owners the change is its _EQUITY_SIDE constant.
# 2026-12-25 (AES / MKTX quarter cells): re-pinned at the same floor. The changed verdicts are owned by four new rules
# (computed_quarter_source, quarter_from_ytd, equity_statement_column, prior_quarter_vintage; all legacy_version 0) and by
# resolver_beats_combined v7 (load_shown reads source fact periods). Outside their owners only the call sites and the
# Shown.computed_source field changed; no verdict a rule does not select.
# 2026-12-26 (merge of the two re-pins above): the combined tree of both; same floor, no new rule.
# 2026-12-26 (temporary equity, Dhairya and Ritwik): re-pinned at the same floor and component_parts v3. prove_component
# gains one branch for the part TemporaryEquitySharesFaceLabel (new rule face_label_count v1, legacy_version 0), which no
# stored claim names yet, so no existing verdict changes.
# 2026-12-26 (face-label cross-check, Ritwik): same floor. face_label_count v2 reads a label count only when an
# independent source says it; the one changed line in prove_component is inside the FACE_LABEL_PART branch, so component_parts
# keeps its version (only claims naming that part can differ, and face_label_count v2 re-proves them).
# 2026-12-26 (X244): re-pinned at the same floor; new verdict source proof/filing_signs.py and prove.sign_judged_elsewhere,
# both owned by rule component_parts v4 (the rule-scoped re-prove selects every cell judged as a component sum); outside
# the owners only the Shown.own_filing field, the import and filing_signs' constant tables changed.
# 2026-12-26 (X252): re-pinned at the same floor; new verdict source proof/omitted_lines.py, its functions owned by rule
# omitted_lines v1 (legacy_version 0); outside them only its constant tables.
# 2026-12-26 (Ritwik ruling on X244/X252): re-pinned at the same floor; new verdict source proof/note_debt.py, owned by
# rule note_only_debt v1 (legacy_version 0); it only lowers PROVEN.
# 2026-12-26 (merge of the temporary-equity branch with X244/X252): the combined tree; same floor. prove_component is main's
# v6 plus the FACE_LABEL_PART branch, which only face_label_count claims reach, so component_parts stays v6.
# 2026-12-26 (merge of the temporary-equity branch with X244/X252): the combined tree; same floor. prove_component is main's
# v6 plus the FACE_LABEL_PART branch, which only face_label_count claims reach, so component_parts stays v6.
# 2026-12-26 (merge of the temporary-equity branch with X244/X252): the combined tree; same floor. prove_component is main's
# v6 plus the FACE_LABEL_PART branch, which only face_label_count claims reach, so component_parts stays v6.
# 2026-12-26 (segment lines ruling): re-pinned at the same floor; prove.py gains the SEGMENT_AXES constant and the call site of
# the new rule segment_parts_tie in _prove_cell. It changes only PROVEN business-segment sums with no printed total to tie to
# (legacy_version 0: the rule-scoped re-prove selects exactly the segment claims).
# 2026-12-26 (merge of main into the total_debt classes branch): main's tree (temporary equity, X244/X252, note_only_debt) plus
# that branch's SEGMENT_AXES constant and segment_parts_tie call in _prove_cell; same floor, no rule version changed by the merge.
# 2026-12-27 (X262): re-pinned at the same floor; prove.py gains the call site of the new rule member_filed_revenue and
# the Shown.member_line field. Only revenue cells citing a member-filed value select it (legacy_version 0).
# 2026-12-27 (merge of main into X262): main's tree plus the member_filed_revenue call site; same floor, no rule version changed.
PINNED_HASH = "bdf5332a4cbee7f3faaf3b20c255f4b45c59a36c20de6f11cd477f3ee5b22279"
# rule id -> (rule version, fingerprint of its owner functions); only rules that own code are listed
RULE_PINS = {
    "member_filed_revenue": (
        1,
        "fcad142f9a38ef826d43df2c380f3175a8e253083c01323679e6e20328d2cab0",
    ),
    "face_label_count": (
        2,
        "61641688c995c04e42346474158ddaf383e0c8573dcb6809607a95755725928b",
    ),
    "note_only_debt": (
        1,
        "d9f2748c0492f5dc5e73947523673c7459c2b0b73f77f928653d662795e3fc0e",
    ),
    "omitted_lines": (
        1,
        "1ed1e205a5746cca4b605a11bb87b6080b9f0f835a80dda44552367f16ed0413",
    ),
    "segment_parts_tie": (
        1,
        "c68607486bc9bfc2a1effa9cb23893fec50412e96f50b2388e5d5cf7654934b2",
    ),
    "filer_calc_omits_face_line": (
        1,
        "ee71d801e8893272f9f05556654ffba49978c9acc25942080131d5aaaea0b725",
    ),
    "prior_quarter_vintage": (
        1,
        "bb8656b07c09999cecaa21ea270235020da06cd3b93f295b76c99f1b9b0f6599",
    ),
    "equity_statement_column": (
        1,
        "29d3267b746729670b4d2eae1d2527b99eae8eb023547a8c25d8c266f24e4ab5",
    ),
    "quarter_from_ytd": (
        1,
        "9d41e2241036edf8ae346b68804a036a8f4116b1349cc31efefad032c5c368de",
    ),
    "computed_quarter_source": (
        1,
        "5353ccf7ebc629d4733cc03a3f4731764a9e2ae6a3196ef2af1f9b5e2e39a918",
    ),
    "perimeter": (
        3,
        "7e177e3fa2d7ff34d44edbf1f530362d4e0107f36d659a57131c8b48acff9e3a",
    ),
    "component_part_not_presented": (
        1,
        "d82c18e71d271c08bf747ebdcaa6de1d0ccde3789e0c0c98e1b05c819ccaf9ce",
    ),
    "role_label_fit": (
        1,
        "dd7817ee82dd21ce700d544020b373eeb9cf5a9c3f2111e9f3d6d87ec060c112",
    ),
    "identity_costs_and_expenses": (
        1,
        "eea6416c29998f9bffd18687f809ae125ac00ff74d4d6fc9d37951da627347cd",
    ),
    "identity_face_operating_items": (
        1,
        "6fee3a6e33de6828137187c573e4f2b4a41866e38275686b5b5814d2a82285b2",
    ),
    "perimeter_family_total": (
        3,
        "d874590192f5f1e9fff433027871afbee41160a79d66949eb64855807853ce88",
    ),
    "identity_tie": (
        1,
        "b94e6b59a25fcc2327c812959fa1e8f4711efac36d91e3b7af754131cde88734",
    ),
    "components_sum": (
        1,
        "80c19adb6ce597f70cc7d8e1eab8ab4f35fcce2a4da2c1ea6adf43a35ed69587",
    ),
    "component_parts": (
        6,
        "04cb74811d10b455aff13092c4fd44531b491a29e4c88ea9e7673572b297738b",
    ),
    "non_interest_band": (
        1,
        "4ac1940ff6c942d8b4227374b56001d624883f5dc3a62704a2b9da9ee5fed0e0",
    ),
    "component_sum_authority": (
        3,
        "749f4d585ca3f87988255c6e2fc9720f404403f8192015a983e7480ea6eef2f7",
    ),
    "resolver_beats_combined": (
        8,
        "d9480e9f371886100586c5748d05c800f9f1a0444bd3a656739598082fd23291",
    ),
    "authority_tag_sum": (
        2,
        "ef75b7c7fa50f6417eca3ad6d71c4a319188d1e8caaeb91b26a9e0c5ded4a1ba",
    ),
    "authority_copy_role": (
        3,
        "103c04c276612aeb9a2e29e864f109925f4bcf20708c859258ef729e8d1c7725",
    ),
    "printed_zero_note": (
        1,
        "80221d028b398be5c526669337babeb7394dc7bf2e9b15c52b5c01364314d47c",
    ),
    "element_family": (
        1,
        "33c822dfcc25cd85d35d8a0673f4648f39e433ed0c7de5b3855407d4a613393b",
    ),
    "split_parts": (
        2,
        "a0680a9dd345c1e43f261f5a685ac97466d047564527d875e30ff4e55918d364",
    ),
    "stated_zero": (
        2,
        "5dc5bf96d902ea01c6c04d749e32e143108baa75e1e80012cb5d758b9681eb80",
    ),
    "text_stated": (
        2,
        "9baefb34e5e3fd4bca1204e7a2bbafe0f043ce2a506d40c931cb8ed60d091d6d",
    ),
    "cf_period_column": (
        1,
        "d4b9fc61c6d1c744d50aca90d7a026c34602bd4bd29187f88f41f474f9a46483",
    ),
    "debt_composition": (
        1,
        "ce3fc78c8168e0f76a0d48d45e3c3d398a96879fd32916ce905fe11d16ab8c7b",
    ),
    "derived_parts": (
        1,
        "80b7cce95c7d404db69a73ae9ca81eb8055a0abd49b361c8f45bdeef784d0dc4",
    ),
}


# EVERY rule's version, owner or not (2026-11-22). A version bump makes every proof row that used the rule NOT current:
# coverage shows those cells as UNCHECKED proof_stale (mapper/top100_coverage.py) until a rule-scoped
# `scrooner-proof run --write` re-proves them (the top100_flow.sh proof step, or for every affected company at once
# `scrooner-proof run --ciks <top-100> --write --only-stale`). The hourly export is read-only and only reports them.
# So a bump is not done when this pin is re-set: it is done when the re-prove has run (the component_parts v1->v3 bumps
# left ~460 PROVEN cells reported as missing proof, open shown 1,485 -> 1,648, values unchanged).
RULE_VERSIONS = {
    "face_label_count": 2,
    "prior_quarter_vintage": 1,
    "equity_statement_column": 1,
    "quarter_from_ytd": 1,
    "computed_quarter_source": 1,
    "role_label_fit": 1,
    "independent_reading": 5,
    "claim": 1,
    "period_length": 1,
    "statement_face": 1,
    "identity_tie": 1,
    "components_sum": 1,
    "unit_scale": 1,
    "component_parts": 6,
    "printed_zero": 1,
    "restated_history": 1,
    "pre_filing": 2,
    "cf_period_column": 1,
    "derivation": 1,
    "non_interest_band": 1,
    "filer_xbrl_correction": 1,
    "quarantine_lifted": 1,
    "filer_calc_omits_face_line": 1,
    "perimeter": 3,
    "identities": 1,
    "component_sum_authority": 3,
    "resolver_beats_combined": 8,
    "authority_tag_sum": 2,
    "authority_copy_role": 3,
    "printed_zero_note": 1,
    "element_family": 1,
    "split_parts": 2,
    "stated_zero": 2,
    "text_stated": 2,
    "debt_composition": 1,
    "identity_costs_and_expenses": 1,
    "perimeter_family_total": 3,
    "identity_face_operating_items": 1,
    "component_part_not_presented": 1,
    "derived_parts": 1,
    "omitted_lines": 1,
    "note_only_debt": 1,
    "segment_parts_tie": 1,
    "member_filed_revenue": 1,
}


def _owner_nodes(tree: ast.Module, rel: str) -> dict[str, ast.FunctionDef]:
    wanted = {
        o.split(":")[1]
        for r in RULES.values()
        for o in r.owners
        if o.split(":")[0] == rel
    }
    return {
        n.name: n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name in wanted
    }


def source_hash() -> str:
    """Floor pin: every verdict source with the owner functions of every rule blanked (their bodies are pinned per rule)."""
    h = hashlib.sha256()
    for rel in VERDICT_SOURCES:
        tree = ast.parse((SRC / rel).read_text())
        for fn in _owner_nodes(tree, rel).values():
            fn.body = [ast.Pass()]
        for node in ast.walk(tree):  # DETECTOR_VERSION's own value is pinned separately
            if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "DETECTOR_VERSION" for t in node.targets
            ):
                node.value = ast.Constant("")
        h.update(rel.encode() + ast.dump(tree).encode())
    return h.hexdigest()


def rule_hash(rule_id: str) -> str:
    h = hashlib.sha256()
    for owner in RULES[rule_id].owners:
        rel, name = owner.split(":")
        tree = ast.parse((SRC / rel).read_text())
        fn = _owner_nodes(tree, rel)[
            name
        ]  # KeyError = the registry names a function that is gone
        h.update(owner.encode() + ast.dump(fn).encode())
    return h.hexdigest()


def test_verdict_logic_change_needs_detector_version_bump():
    assert PINNED_VERSION == DETECTOR_VERSION, (
        "DETECTOR_VERSION changed: set PINNED_VERSION and PINNED_HASH here to match"
    )
    assert source_hash() == PINNED_HASH, (
        "a verdict-relevant proof source NOT owned by a rule changed. If verdicts can differ, bump the floor "
        "DETECTOR_VERSION in proof/prove.py (re-proves every cell) or move the code under a rule's owners in "
        "proof/rules.py; then set PINNED_VERSION and PINNED_HASH here to "
        f"{source_hash()}"
    )


def test_rule_owner_change_needs_rule_version_bump():
    owned = {rid for rid, r in RULES.items() if r.owners}
    assert owned == set(RULE_PINS), (
        "every rule with owners needs a pin here, and no pin without a rule"
    )
    for rid, (version, fp) in RULE_PINS.items():
        assert RULES[rid].version == version, (
            f"rule {rid} is at version {RULES[rid].version}, pin says {version}: re-set the pin together"
        )
        assert rule_hash(rid) == fp, (
            f"the code rule {rid} owns changed. Bump its version in proof/rules.py (only cells that used it are "
            f"re-proved), then set RULE_PINS[{rid!r}] to ({RULES[rid].version}, {rule_hash(rid)!r})"
        )


def test_every_rule_version_is_pinned_and_a_bump_names_the_reprove():
    current = {rid: r.version for rid, r in RULES.items()}
    assert current == RULE_VERSIONS, (
        "a rule version in proof/rules.py changed (or a rule was added/removed). Every proof row that used a bumped "
        "rule is now proof_stale in coverage until re-proved: run `scrooner-proof run --ciks <top-100> --write "
        "--only-stale` (rule-scoped, writes only the stale cells) or the top100_flow.sh proof step per company, then "
        f"set RULE_VERSIONS here to {current}"
    )
